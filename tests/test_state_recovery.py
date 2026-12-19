"""Restart a headless session without using the counter file as proof of a conversation."""
from __future__ import annotations

import json

import pytest

from fakes import FakeResponses, load_runtime, make_session, meta, say, transcript


@pytest.mark.parametrize("counters", [None, {}, [], [1], {"turn": 2}])
def test_recover_history_without_counters(tmp_path, counters):
    server = FakeResponses([[say("continued")]])
    try:
        h = make_session(tmp_path, server.url)
        runtime = load_runtime(h)
        first = runtime.Agent(h)
        assert not first.start()
        first.items = [first.provider.user([{"type": "input_text", "text": "original question"}]), say("prior work")]
        first.save_transcript()
        if counters is not None:
            (first.state_dir / "meta.json").write_text(json.dumps(counters))
        assert runtime.Agent(h).run() == 0
        assert transcript(h)[:2] == first.items
        assert "prior work" in str(server.requests[0]["input"])
        assert "Create hello.txt" not in str(server.requests[0]["input"])
        assert meta(h)["cost_known"] is False
    finally:
        server.close()


@pytest.mark.parametrize("wrapped", [True, False])
def test_recovery_accepts_an_edited_list_but_never_overwrites_invalid_history(tmp_path, wrapped):
    h = make_session(tmp_path, "http://127.0.0.1:1")
    runtime = load_runtime(h)
    path = h / "transcript.json"
    items = [say("kept")]
    path.write_text(json.dumps({"items": items} if wrapped else items))
    agent = runtime.Agent(h)
    assert agent.start() and agent.items == items
    invalid = json.dumps({"items": [1]} if wrapped else [1])
    path.write_text(invalid)
    assert runtime.main() == 1
    assert path.read_text() == invalid


def test_last_good_copy_is_validated_when_counters_are_missing(tmp_path):
    h = make_session(tmp_path, "http://127.0.0.1:1")
    runtime = load_runtime(h)
    original = runtime.Agent(h)
    original.items = [say("last accepted")]
    original.save_transcript()
    (h / "transcript.json").write_text("{")
    resumed = runtime.Agent(h)
    assert resumed.start() and resumed.items == original.items
    assert resumed.meta["cost_known"] is False
