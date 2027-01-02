"""Usage reporting keeps each resumed call with the model that issued it."""
from __future__ import annotations

import json

import pytest

from freehand import session, stats
from fakes import FakeResponses, load_runtime, make_session, meta, say


def test_resume_with_another_model_keeps_per_call_usage_and_cost(tmp_path, monkeypatch):
    rate_a = {"input": 1e-5, "cached_input": 1e-6, "output": 5e-5}
    rate_b = {"input": 2e-5, "cached_input": 2e-6, "output": 1e-4}
    server = FakeResponses([[say("first")], [say("second")], [say("third")]])
    try:
        h = make_session(tmp_path, server.url, model="fixture-A", pricing_per_token=rate_a)
        runtime = load_runtime(h)
        assert runtime.Agent(h).run() == 0

        config_path = h / "config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config.update(model="fixture-B", pricing_per_token=rate_b)
        config_path.write_text(json.dumps(config), encoding="utf-8")
        assert runtime.Agent(h).run() == 0
        assert runtime.Agent(h).run() == 0

        keepalive = runtime.Agent(h)
        assert keepalive.start()
        keepalive.account({"usage": {"input_tokens": 500, "input_tokens_details": {"cached_tokens": 500}}},
                          keepalive=True)
        keepalive.save_meta()

        journal = [json.loads(line) for line in (h / "log" / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
        calls = [event for event in journal if event.get("kind") == "model_call"]
        assert [(event["request_model"], event["input_tokens"], event["cost_usd"]) for event in calls] == [
            ("fixture-A", 1000, 0.0044), ("fixture-B", 1001, 0.00882), ("fixture-B", 1002, 0.00884)]
        keepalives = [event for event in journal if event.get("kind") == "cache_keepalive"]
        assert len(keepalives) == 1 and keepalives[0].get("request_model") == "fixture-B"

        monkeypatch.setattr(session, "all_sessions", lambda: [{
            "id": h.name, "updated": 1, "path": h, "meta": meta(h),
        }])
        by_model = {}
        stats.freehand(0, by_model)

        a = by_model["Freehand|fixture-A"]
        b = by_model["Freehand|fixture-B"]
        assert (a.calls, a.input, a.cached, a.output, a.cost) == (1, 1000, 900, 50, pytest.approx(0.0044))
        assert (b.calls, b.input, b.cached, b.output, b.cost) == (2, 2503, 2300, 100, pytest.approx(0.01866))
        assert "Freehand|fake" not in by_model
        report = "\n".join(stats.report(by_model, by_model=True))
        assert "Freehand · fixture-A" in report and "Freehand · fixture-B" in report
    finally:
        server.close()


def test_stats_does_not_infer_missing_model_identity_from_current_config(tmp_path, monkeypatch):
    h = tmp_path / "legacy-session"
    (h / "log").mkdir(parents=True)
    (h / "config.json").write_text(json.dumps({"model": "fixture-current"}), encoding="utf-8")
    event = {"kind": "model_call", "input_tokens": 20, "cost_usd": 0.0}
    (h / "log" / "journal.jsonl").write_text(json.dumps(event) + "\n", encoding="utf-8")
    metadata = {"model_calls": 1, "input_tokens": 20, "cost_usd": 0.0, "cost_known": True}
    monkeypatch.setattr(session, "all_sessions", lambda: [{"id": h.name, "updated": 1, "path": h, "meta": metadata}])

    by_model = {}
    stats.freehand(0, by_model)

    assert set(by_model) == {"Freehand|unknown"}
    assert by_model["Freehand|unknown"].input == 20


def test_legacy_session_without_call_records_is_reported_as_unknown_model(tmp_path, monkeypatch):
    h = tmp_path / "legacy-session"
    (h / "log").mkdir(parents=True)
    (h / "config.json").write_text(json.dumps({"model": "fixture-current"}), encoding="utf-8")
    metadata = {"model_calls": 2, "input_tokens": 30, "cost_usd": 0.02, "cost_known": True}
    monkeypatch.setattr(session, "all_sessions", lambda: [{"id": h.name, "updated": 1, "path": h, "meta": metadata}])

    by_model = {}
    stats.freehand(0, by_model)

    usage = by_model["Freehand|unknown"]
    assert usage.calls == 2 and usage.input == 30 and usage.cost == 0.02


def test_stats_keeps_a_recorded_unknown_cost_unknown(tmp_path, monkeypatch):
    h = tmp_path / "unpriced-session"
    (h / "log").mkdir(parents=True)
    (h / "config.json").write_text(json.dumps({"model": "fixture-current"}), encoding="utf-8")
    event = {"kind": "model_call", "request_model": "fixture-priced", "input_tokens": 100,
             "output_tokens": 20, "cost_usd": None}
    (h / "log" / "journal.jsonl").write_text(json.dumps(event) + "\n", encoding="utf-8")
    metadata = {"model_calls": 1, "input_tokens": 100, "output_tokens": 20, "cost_usd": 0.0, "cost_known": False}
    monkeypatch.setattr(session, "all_sessions", lambda: [{"id": h.name, "updated": 1, "path": h, "meta": metadata}])
    monkeypatch.setitem(stats.PRICING, "fixture-priced", {"input": 1.0, "cached_input": 0.0, "output": 1.0})

    by_model = {}
    stats.freehand(0, by_model)

    usage = by_model["Freehand|fixture-priced"]
    assert usage.cost == 0 and usage.unpriced == 100
