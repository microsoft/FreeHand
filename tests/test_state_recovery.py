"""Restart a headless session without using the counter file as proof of a conversation."""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

from fakes import FakeResponses, call, load_runtime, make_session, meta, say, transcript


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


@pytest.mark.parametrize("journal", [True, False])
def test_recovery_keeps_previous_command_output(tmp_path, journal):
    server = FakeResponses([[call("bash", 1, command="printf previous")], [say("first reply")],
                            [call("bash", 2, command="printf next")], [say("second reply")]])
    try:
        h = make_session(tmp_path, server.url)
        runtime = load_runtime(h)
        assert runtime.Agent(h).run() == 0
        outputs = h / "log" / "outputs"
        old = outputs / "t001_c1.txt"
        saved = old.read_bytes()
        original = transcript(h)
        (h / ".state" / "meta.json").unlink()
        if journal:
            with (h / "log" / "journal.jsonl").open("ab") as f:
                f.write(b'{"turn":')
        else:
            (h / "log" / "journal.jsonl").unlink()
        assert runtime.Agent(h).run() == 0
        assert transcript(h)[:len(original)] == original
        assert old.read_bytes() == saved
        new = outputs / ("t003_c1.txt" if journal else "t002_c1.txt")
        assert b"next" in new.read_bytes()
        assert meta(h)["cost_known"] is False
    finally:
        server.close()


def test_missing_counters_with_budget_keeps_history_without_spending(tmp_path):
    server = FakeResponses([[say("unexpected")]])
    try:
        h = make_session(tmp_path, server.url, max_cost_usd=1)
        runtime = load_runtime(h)
        original = [say("previous answer")]
        (h / "transcript.json").write_text(json.dumps({"items": original}))
        assert runtime.Agent(h).run() == 0
        assert meta(h)["status"] == "stopped_max_cost"
        assert transcript(h) == original and not server.requests
    finally:
        server.close()


@pytest.mark.parametrize("fallback", [False, True])
def test_recovery_retries_transcript_reads_without_normalizing_bytes(tmp_path, monkeypatch, fallback):
    h = make_session(tmp_path, "http://127.0.0.1:1")
    runtime = load_runtime(h)
    original = runtime.Agent(h)
    original.items = [say("original")]
    original.save_transcript()
    current = h / "transcript.json"
    raw = json.dumps({"items": original.items}, indent=2).replace("\n", "\r\n").encode()
    target = original.state_dir / "transcript.last_good.json" if fallback else current
    target.write_bytes(raw)
    if fallback:
        current.write_bytes(b"{")
    read = type(target).read_bytes
    attempts = []

    def in_use(path):
        if path == target:
            attempts.append(path)
            if len(attempts) == 1:
                raise PermissionError("being replaced")
        return read(path)

    monkeypatch.setattr(runtime._osutil, "WINDOWS", True)
    monkeypatch.setattr(type(target), "read_bytes", in_use)
    agent = runtime.Agent(h)
    assert agent.load_state() and agent.items == original.items
    assert agent.meta["cost_known"] is False
    assert agent.transcript_sha == ("" if fallback else runtime.sha(raw))
    assert len(attempts) == 2


@pytest.mark.parametrize("stop", ["none", "response.created", "tool_start", "cancel"])
def test_usage_survives_restart_before_tools(tmp_path, stop):
    server = FakeResponses([[call("bash", 1, command="printf x >> count")],
                            [call("bash", 2, command="true")], [say("finished")]])
    try:
        h = make_session(tmp_path, server.url, auth="none")
        # Advance a fixed clock per request so the first checkpoint cannot satisfy the second by chance.
        script = """
import os
import sys
from pathlib import Path
import agent

a = agent.Agent(Path.cwd().parent)
a.start()
agent.now = lambda: a.meta["t0"] + 10 * a.meta["turn"]
stop = sys.argv[1]

def observe(kind, data):
    if a.meta["turn"] != 2:
        return
    if kind == stop or data.get("event") == stop:
        os._exit(73)
    if stop == "cancel" and kind == "tool_end":
        a.cancel()

a.observer = observe
try:
    result = a.submit("start")
    assert stop == "none" and result == ("replied", "finished")
except agent.Cancelled:
    assert stop == "cancel"
"""
        result = subprocess.run([sys.executable, "-c", script, stop], cwd=h / "src", capture_output=True, timeout=20)
        assert result.returncode == (73 if stop in ("response.created", "tool_start") else 0), result.stderr
        if stop != "none":
            assert len(server.requests) == 2
            runtime = load_runtime(h)
            resumed = runtime.Agent(h)
            assert resumed.start()
            calls = 1 if stop == "response.created" else 2
            m = resumed.meta
            assert (m["model_calls"], m["turn"], m["elapsed_s"]) == (calls, calls, 10 * calls)
            if stop == "cancel":
                assert m["status"] == "idle"
            runtime.now = lambda: m["t0"] + 30
            assert resumed.submit("continue") == ("replied", "finished")
    finally:
        server.close()
    assert len(server.requests) == 3
    assert (tmp_path / "work" / "count").read_text() == "x"
    for items in (server.requests[-1]["input"], transcript(h)):
        assert [i["type"] for i in items if i.get("call_id") == "call_bash_1"] == [
            "function_call", "function_call_output"]
    records = map(json.loads, (h / "log" / "journal.jsonl").read_text().splitlines())
    received = [r for r in records if r["kind"] == "model_call"]
    m = meta(h)
    assert m["model_calls"] == m["turn"] == len(received) == (2 if stop == "response.created" else 3)
    assert m["elapsed_s"] == 30 and m["cost_known"] and m["cost_usd"] > 0
    for key in ("input_tokens", "cached_tokens", "output_tokens", "reasoning_tokens", "cost_usd"):
        assert m[key] == pytest.approx(sum(r[key] for r in received))
