"""A draft is a what-if, not an edit, model call or change to recorded usage."""
import io
import json

import pytest

from fakes import FakeResponses, say
from freehand import cli, control, session
from freehand.runtime import agent, cache_preview, providers


PRICES = {"input": 1e-6, "cached_input": 1e-7}
CFG = {"model": "test-model", "provider": providers.RESPONSES, "pricing_per_token": PRICES}
ITEMS = [{"content": str(i) * 4000} for i in range(10)]


def preview(draft, *, cfg=CFG, tokens=200_000, items=ITEMS, **meta):
    return cache_preview.estimate(cfg, {"last_context_tokens": tokens, **meta}, items, draft, agent.token_rates)


def test_removing_the_same_amount_at_the_front_or_back_has_different_payback():
    front, back = preview(ITEMS[1:]), preview(ITEMS[:-1])
    assert front["tokens_after"] == back["tokens_after"] == 180_000
    assert front["prefix_tokens"] == back["uncached_tokens"] == 0
    assert back["prefix_tokens"] == front["uncached_tokens"] == 180_000
    assert front["cost"] == {"keep_usd": 0.02, "edit_usd": 0.18, "savings_usd": -0.16,
                             "savings_pct": -800, "additional_calls": 80}
    assert back["cost"]["additional_calls"] == 0 and back["cost"]["savings_pct"] == 10
    # Later matching items aren't reusable, even when the changed entry has the same size.
    middle = preview(ITEMS[:2] + [ITEMS[0]] + ITEMS[3:])
    assert middle["prefix_tokens"] == 40_000 and middle["cost"]["additional_calls"] is None
    assert preview(ITEMS + [ITEMS[0]])["cost"]["additional_calls"] is None


def test_long_rate_recomputed_and_unknown_prices_not_treated_as_free():
    prices = {**PRICES, "long_above": 180_000, "long": {"input": 2e-6, "cached_input": 2e-7}}
    cost = preview(ITEMS[:-1], cfg={**CFG, "pricing_per_token": prices})["cost"]
    assert cost["keep_usd"] == 0.04 and cost["edit_usd"] == 0.018
    for rates in ({"input": 1e-6}, {**PRICES, "cached_input": None}, {**PRICES, "input": "nan"}, None):
        assert preview(ITEMS, cfg={**CFG, "pricing_per_token": rates})["cost"] is None
    free = preview(ITEMS[1:], cfg={**CFG, "pricing_per_token": {**PRICES, "cached_input": 0}})
    assert free["cost"]["savings_pct"] is None and free["cost"]["additional_calls"] is None
    claude = {**CFG, "provider": providers.ANTHROPIC, "pricing_per_token": {**PRICES, "cache_write": 1.25e-6}}
    assert preview(ITEMS[1:], cfg=claude)["cost"]["edit_usd"] == 0.225


def test_prefix_matches_responses_filter_and_partial_tool_result():
    message = {"type": "message", "role": "user", "content": "task"}
    output = {"type": "function_call_output", "call_id": "c", "output": "abcd" * 10_000}
    raw = [{**message, "id": "m"}, {"type": "reasoning"}, {"type": "clock_call"}, output]
    same = preview([message, output], items=raw)
    assert same["uncached_tokens"] == 0 and same["tokens_after"] == same["tokens_before"]
    half = preview([message, {**output, "output": "abcd" * 5000 + "new"}], items=raw)
    assert half["prefix_tokens"] == pytest.approx(100_000, rel=0.01)
    assert 0 < half["uncached_tokens"] < 300
    part = {"type": "input_text", "text": "abcd" * 10_000}
    shortened = {**part, "text": part["text"][:20_000]}
    partial = preview([{**message, "content": [shortened]}], items=[{**message, "content": [part]}])
    assert partial["prefix_tokens"] == pytest.approx(100_000, rel=0.01)
    assert 0 <= partial["uncached_tokens"] < 300
    image = {"type": "input_image", "image_url": "data:image/png;base64," + "a" * 2_000_000}
    assert preview([image], items=[output])["tokens_after"] < 30_000


def test_fixed_prefix_and_unsent_tail_are_distinct():
    meta = {"last_context_tokens": 11_000, "cache_baseline": {**CFG, "items": 10, "fixed": 1000}}
    tail = [{"content": "x" * 4000}]
    for draft in (ITEMS[1:], ITEMS[1:] + tail):
        result = cache_preview.estimate(CFG, meta, ITEMS + tail, draft, agent.token_rates, mid_turn=True)
        assert result["tokens_before"] == 12_000 and result["tokens_after"] == 11_000
        assert result["prefix_tokens"] == 1000 and result["uncached_tokens"] == 10_000
        assert result["uncached_before"] == 1000
        assert result["cost"]["keep_usd"] == 0.0021  # 11K warm and 1K new
    assert preview(ITEMS, tokens=0) is None
    assert preview(ITEMS, transcript_edit_pending=True) is None
    assert preview(ITEMS, cache_baseline={"model": "old"}) is None
    assert preview(ITEMS, cfg={**CFG, "provider": providers.COPILOT}) is None


def test_preview_live_session_then_apply_and_replay_the_same_estimate(tmp_path, monkeypatch, capsys):
    server = FakeResponses([[say("answer")]])
    try:
        d = session.create(tmp_path, interactive=True, overrides={**CFG, "api_base": server.url})
        a = agent.Agent(d)
        a.start()
        assert a.submit("local input " * 1000) == ("replied", "answer")
        assert "context-preview FILE" in server.requests[0]["instructions"]
        original = (d / "transcript.json").read_bytes()
        draft = tmp_path / "draft.json"
        draft.write_text(json.dumps({"items": [{"role": "user", "content": "short" * 100}]}))
        state = d / ".state" / "meta.json"
        usage = state.read_bytes()
        monkeypatch.setenv("FREEHAND_SESSION", str(d))
        with a._session_lock():
            assert cli.main(["context-preview", str(draft), "--json"]) == 0
            expected = json.loads(capsys.readouterr().out)
            assert 0 < expected["prefix_tokens"] < expected["tokens_after"] < expected["tokens_before"]
            monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(json.loads(draft.read_bytes())["items"])))
            assert cli.main(["context-preview", "-", "--session", d.name]) == 0
            out = capsys.readouterr().out
            assert "Matching prefix:" in out and "Break-even:" in out and "local input" not in out
        assert state.read_bytes() == usage and (d / "transcript.json").read_bytes() == original
        assert len(server.requests) == 1
    finally:
        server.close()
    seen = []
    a.observer = lambda kind, data: seen.append(data) if kind == "transcript_edit" else None
    (d / "transcript.json").write_bytes(draft.read_bytes())
    a.load_transcript_if_edited(when="between turns")
    assert seen[0]["cache_preview"] == expected
    event = next(e for e in control.history(d) if e["type"] == "context_edit")
    assert event == control.edit_event(seen[0], True)
    assert "matching prefix" in event["note"] and "next input cost" in event["note"]


def test_missing_session_and_invalid_draft_are_rejected(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("FREEHAND_SESSION", raising=False)
    assert cli.main(["context-preview", "-"]) != 0
    assert "--session ID" in capsys.readouterr().err
    d = session.create(tmp_path, interactive=True)
    a = agent.Agent(d)
    a.save_transcript()
    a.save_meta()
    for text in ('["private draft"]', '{"items": {}}', 'not json', '[]'):
        monkeypatch.setattr("sys.stdin", io.StringIO(text))
        assert cli.main(["context-preview", "-", "--session", d.name]) != 0
        captured = capsys.readouterr()
        assert captured.err and "private draft" not in captured.err and not captured.out
