"""Local usage counters must neither send requests nor expose prompt and result text."""
from __future__ import annotations

import io
import json
from unittest.mock import patch

import pytest
from rich.console import Console

from fakes import FakeResponses, say
from freehand import cli, history, session, ui, usage
from freehand.runtime import providers
from freehand.runtime.agent import Agent, PRICING, usage_cost
from repl_driver import Driver, wait_until


def test_usage_keeps_cache_and_reasoning_within_input_and_output(tmp_path, capsys):
    path = session.create(tmp_path, interactive=True, overrides={"auth": "none", "model": "fake"})
    a = Agent(path)
    a.start()
    response = {"output": [say("private reply")], "status": "completed", "usage": {
        "input_tokens": 120, "output_tokens": 30, "cost_usd": .25,
        "input_tokens_details": {"cached_tokens": 60, "cache_write_tokens": 10, "image_tokens": 5},
        "output_tokens_details": {"reasoning_tokens": 12, "audio_tokens": 4}}}
    with patch.object(providers, "_post", return_value=response):
        assert a.submit("private prompt")[0] == "replied"
    capsys.readouterr()
    for args in (["usage", path.name], ["ai-history", "--source", "freehand", "--session", path.name]):
        assert cli.main([*args, "--json"]) == 0
        text = capsys.readouterr().out
        assert "private" not in text and a.meta["session_id"] not in text
        report = json.loads(text)
        row = report.get("total", report)
        assert row["total_tokens"] == 150 and row["fresh_tokens"] == 50 and row["cache_read_percent"] == 50
        assert row["reasoning_tokens"] == 12 and row["other_output_tokens"] == 18 and row["cost_usd"] == .25
        details = row.get("usage_details", row.get("details"))
        assert details["input_image_tokens"] == 5 and details["output_audio_tokens"] == 4
        assert details["reported_usd"] == .25


def test_visible_token_row_is_opt_in_and_never_makes_a_request(tmp_path):
    srv = FakeResponses([])
    try:
        session.save_setting("api_base", srv.url)
        d = Driver(session.create(tmp_path, interactive=True), tmp_path)
        try:
            assert not d.app.live_usage
            d.send("/usage on\r")
            wait_until(lambda: d.app.live_usage, timeout=5, what="live counters")
            assert "ctx " in d.app.prompt._usage()[0][1]
            assert session.load_settings()["live_usage"]
            d.send("/usage off\r")
            wait_until(lambda: not d.app.live_usage, timeout=5, what="hide counters")
            assert not session.load_settings()["live_usage"] and not srv.requests
        finally:
            d.quit()
    finally:
        srv.close()


def test_context_is_not_cumulative_or_clipped_to_session_tokens(tmp_path):
    path = session.create(tmp_path, interactive=True)
    app = ui.Interactive(path, tmp_path, console=Console(file=io.StringIO()))
    app.agent.meta.update(model_calls=3, input_tokens=8000, output_tokens=250, last_context_tokens=500)
    app.agent.cfg["context_window"] = 2000
    app.context_estimate = (.125, 500)
    line = app.usage_line(120)
    assert "~250/2.0K" in line and "8.2K tokens" in line
    assert len(app.usage_line(16)) <= 16
    data = usage.report(app.agent.meta, app.agent.cfg)
    assert data["context_remaining"] == 1500 and data["context_percent"] == 25
    assert "Earlier calls" in "\n".join(usage.lines(data))


def test_history_deduplicates_snapshots_and_claude_messages(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    for name in ("projects", "sessions"):
        (tmp_path / name).mkdir()
    counters = {"input_tokens": 100, "cached_input_tokens": 60, "output_tokens": 9, "reasoning_output_tokens": 4}
    event = {"type": "event_msg", "timestamp": "2026-01-02T10:00:00Z", "payload": {
        "type": "token_count", "info": {"total_token_usage": counters},
        "rate_limits": {"primary": {"used_percent": 20, "window_minutes": 300}}}}
    request = {"type": "token_usage_record", "payload": {"usage": counters, "response_id": "first",
                                                        "model": "gpt-6.2-sol"}}
    (tmp_path / "sessions/rollout-abc.jsonl").write_text("\n".join(map(json.dumps, [event, request, request, event])))
    msg = {"type": "assistant", "requestId": "second", "message": {"model": "claude-opus-5-5", "usage": {
        "input_tokens": 10, "cache_read_input_tokens": 40, "cache_creation_input_tokens": 5, "output_tokens": 6,
        "cache_creation": {"ephemeral_1h_input_tokens": 3, "ephemeral_5m_input_tokens": 2},
        "output_tokens_details": {"thinking_tokens": 5}, "server_tool_use": {"web_search_requests": 1}}}}
    (tmp_path / "projects/other.jsonl").write_text((json.dumps(msg) + "\n") * 2)
    assert cli.main(["ai-history", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["total"]["total_tokens"] == 170 and result["total"]["calls"] == 2
    assert result["total"]["reasoning_tokens"] == 9 and result["total"]["details"]["web_search_requests"] == 1
    assert result["limits"]["codex:default:primary"]["used_percent"] == 20
    assert result["providers"]["anthropic"]["cost_usd"] == pytest.approx((10*4 + 40*.2 + 3*8 + 2*5 + 6*20) / 1e6)
    assert cli.main(["ai-history", "--provider", "openai", "--model", "sol", "--days", "2", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["total"]["total_tokens"] == 109 and len(result["models"]) == 1


def test_unknown_cost_and_partial_aggregate_never_count_a_snapshot_twice(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    (tmp_path / "sessions").mkdir()
    rows = [{"type": "token_usage_record", "payload": {"model": "unknown", "usage": {"input_tokens": 12}}},
            {"type": "event_msg", "payload": {"type": "token_count", "info": {
                "total_token_usage": {"input_tokens": 20, "output_tokens": 3}}}}]
    (tmp_path / "sessions/rollout-only.jsonl").write_text("\n".join(map(json.dumps, rows)))
    assert cli.main(["ai-history", "--source", "codex", "--json"]) == 0
    d = json.loads(capsys.readouterr().out)["total"]
    assert d["cost_usd"] is None and d["total_tokens"] == 23 and d["calls"] == 1
    assert d["mean_input"] == 12 and d["details"]["aggregate_records"] == 1


def test_long_context_and_priority_apply_to_one_call_only():
    model = "gpt-6.3-astra"
    pr = PRICING[model]
    assert usage_cost(model, pr, 271999, 0, 0, 0, {}) == pytest.approx(271999 * 8e-6)
    assert usage_cost(model, pr, 272000, 0, 0, 0, {}, "priority") == pytest.approx(272000 * 32e-6)
    assert usage_cost(model, pr, 272000, 0, 0, 0, {}, "priority", True) == pytest.approx(272000 * 16e-6)


def test_history_counts_paid_refreshes_and_skips_failed_attempts(tmp_path):
    log = tmp_path / "log" / "journal.jsonl"
    log.parent.mkdir()
    rows = [dict(kind="model_call", model="claude-test", input_tokens=80),
            dict(kind="cache_keepalive", ok=True, cached_tokens=70, input_tokens=75, cost_usd=0.02),
            dict(kind="cache_keepalive", ok=False)]
    log.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    calls = list(history._records("freehand", log, {}))
    assert len(calls) == 2 and calls[1] == ("claude-test", rows[1], False)
    counts, details = history._tokens(calls[1][1], "freehand")
    assert counts["input_tokens"] == 75 and counts["cached_tokens"] == 70
    assert details["cache_keepalives"] == 1
