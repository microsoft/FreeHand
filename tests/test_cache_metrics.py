"""Cache reports must describe recorded attempts, not assume the provider cached a common prefix."""
from __future__ import annotations

import json
import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from fakes import say
from freehand import cli, session
from freehand.runtime import cache_metrics, calltrace, providers, wsclient
from freehand.runtime.agent import Agent


def response():
    usage = {"input_tokens": 1234, "input_tokens_details": {"cached_tokens": 1000, "cache_write_tokens": 17},
             "output_tokens": 7}
    return {"status": "completed", "output": [say("not in the report")], "usage": usage}


def test_trace_cache_retry_and_resume(tmp_path, capsys):
    path = session.create(tmp_path, interactive=True, overrides={"auth": "none", "model": "fake", "status_line": False})
    a = Agent(path)
    a.start()
    fail = providers.HTTPStatusError(503, "private error body", 0)
    with patch.object(providers, "_post", side_effect=[fail, response(), response()]):
        assert a.submit("private question")[0] == "replied"
        b = Agent(path)
        assert b.start()
        assert b.submit("follow-up")[0] == "replied"
    capsys.readouterr()
    assert cli.main(["trace", path.name, "--cache"]) == 0
    text = capsys.readouterr().out
    for private in ("private", "not in the report", a.meta["session_id"]):
        assert private not in text
    failed, retry, resumed = map(json.loads, text.splitlines())
    assert not failed["ok"] and failed["fresh_tokens"] is None
    assert retry["previous_failed"] and retry["repeated_request"]
    assert resumed["resumed"] and resumed["frame_unchanged"]
    assert resumed["prefix_items"] == retry["input_items"]
    assert resumed["fresh_tokens"] == 234 and resumed["cache_write_tokens"] == 17
    assert resumed["estimated_cost_usd"] is None and resumed["reported_cost_usd"] is None
    target = tmp_path / "rows.jsonl"
    assert cli.main(["trace", path.name, "--cache", "-o", str(target)]) == 0
    assert target.read_text() == text
    reader = calltrace.Reader(b.trace.dir)
    assert all(reader.check(n) for n in reader.requests)


def test_fallback_and_reported_cost(tmp_path):
    rates = {"input": 1e-6, "cached_input": 1e-7, "cache_write": 1.25e-6, "output": 4e-6}
    path = session.create(tmp_path, interactive=True, overrides={"auth": "none", "pricing_per_token": rates})
    a = Agent(path)
    a.start()
    reply = response()
    reply["usage"]["cost_usd"] = 0.25
    with patch.object(a.provider, "steerable", return_value=True), \
            patch.object(a.provider, "send_ws", side_effect=wsclient.Closed("lost")), \
            patch.object(providers, "_post", return_value=reply):
        assert a.submit("read")[0] == "replied"
    row, = cache_metrics.rows(calltrace.Reader(a.trace.dir))
    assert row["transport"] == "http" and row["ws_fallback"]
    assert row["reported_cost_usd"] == a.meta["cost_usd"] == 0.25
    expected = 217e-6 + 1000e-7 + 17 * 1.25e-6 + 7 * 4e-6
    assert row["estimated_cost_usd"] == pytest.approx(expected)
    rates.update(long_above=500, long={k: 2 * v for k, v in rates.items()})
    assert cache_metrics.numbers(reply["usage"], rates)["estimated_cost_usd"] == pytest.approx(2 * expected)


@pytest.mark.parametrize("details", [None, [], {}, {"cached_tokens": 12}, {"cached_tokens": True},
                                     {"cached_tokens": 9, "cache_write_tokens": 2}, {"cached_tokens": -1}])
def test_missing_or_inconsistent_counts(details):
    result = cache_metrics.numbers({"input_tokens": 10, "input_tokens_details": details})
    assert result["fresh_tokens"] is None and result["usage_valid"] is False
    assert result["estimated_cost_usd"] is None


def test_older_trace_with_changed_frame_and_steering(tmp_path):
    trace = calltrace.Trace(tmp_path)
    for model in ("first", "second"):
        items = [{"type": "function_call_output", "output": "content"}]
        n = trace.request({"model": model, "input": items}, "input", 1)
        if n == 1:
            trace.note(n, "steer_usage", usage=response()["usage"])
            trace.response(n, True, usage={})
    first, pending = cache_metrics.rows(calltrace.Reader(tmp_path))
    assert first["after_tool"] and first["transport"] is None
    assert first["earlier_steered_segments"][0]["cached_tokens"] == 1000
    assert pending["ok"] is None and pending["cached_tokens"] is None
    assert pending["lcp_items"] == 1 and pending["prefix_items"] == 0


def test_compact_input_prefix_in_bytes():
    reader = SimpleNamespace(blobs={"a": say("olá"), "b": say("olé"), "c": say("olá\n")})

    def raw(xs):
        return json.dumps([reader.blobs[k] for k in xs], ensure_ascii=False, separators=(",", ":")).encode()

    pairs = [("", "", 0), ("", "a", 0), ("a", "b", 0), ("aa", "ab", 1), ("ab", "a", 1), ("ab", "ab", 2)]
    for left, right, keep in pairs:
        expected = len(os.path.commonprefix([raw(left), raw(right)]))
        assert cache_metrics.common_input_bytes(reader, left, right, keep, {}) == expected


def test_summary_and_first_follow_up_are_distinct(tmp_path):
    cfg = {"auth": "none", "context_window": 8000, "status_line": False,
           "compaction": {"enabled": True, "threshold_tokens": 1000, "reserve_tokens": 800,
                          "keep_recent_tokens": 100}}
    directory = session.create(tmp_path, interactive=True, overrides=cfg)
    agent = Agent(directory)
    agent.start()
    agent.items = [agent.provider.user([{"type": "input_text", "text": "context " * 200}]) for _ in range(8)]
    agent.save_transcript()
    with patch.object(providers, "_post", side_effect=[response(), response(), response()]):
        assert agent.compact_context()
        assert agent.submit("first")[0] == "replied"
        assert agent.submit("next")[0] == "replied"
    summary, first, next_call = cache_metrics.rows(calltrace.Reader(agent.trace.dir))
    assert summary["compaction"] and not summary["after_compaction"]
    assert first["after_compaction"] and not first["compaction"]
    assert not next_call["after_compaction"]
