# not Bend: pytest drives Freehand's real Python worker, cancellation and temporary transcript I/O offline.
import json
import os
from pathlib import Path
import sys
import threading

import pytest

from freehand import btw, claude_bridge, claude_side_policy, session, suggestions
from freehand.runtime import claude
from repl_driver import wait_until
from test_claude_agent import claude_session
from test_next_question import finished


@pytest.fixture
def parent(isolated_home, monkeypatch):
    tests = Path(__file__).resolve().parent
    record = isolated_home / "peer.jsonl"
    session.save_setting("next_question", True)
    agent = claude_session(isolated_home)
    agent.prompt = "Original system prompt"
    agent.log_to_stderr = False
    agent.events = lambda: [json.loads(line) for line in record.read_text(encoding="utf-8").splitlines()]
    env = dict(os.environ, SIDE_RECORD=str(record), PYTHONPATH=os.pathsep.join(map(str, [tests, tests.parent / "src"])))
    monkeypatch.setattr(claude.Bridge, "launch", lambda self: (sys.executable, env))
    monkeypatch.setattr(claude.Bridge, "module", "fake_claude_side")
    try:
        yield agent
    finally:
        agent.provider.close()


def send(agent, text):
    agent.items = [agent.provider.note(text)]
    response = agent._send_once(*agent.credentials())
    agent.items.extend(agent.provider.digest(response)[0])
    agent.save_transcript()


def test_policy_and_cli_meter():
    cases = Path(__file__).resolve().parents[1] / "policy" / "claude_side" / "cases.json"
    for row in json.loads(cases.read_text(encoding="utf-8")):
        assert claude_side_policy.FUNCTIONS[row["fn"]](*row["args"]) is row["expected"]
    assert claude_bridge.cache_reads("No data") is None
    assert claude_bridge.cache_reads("a, 10.3k cache read, 2 cache write\nb, 99 cache read, 1k cache write") == 10399


def test_native_then_edited_replay_is_isolated(parent):
    send(parent, "first")
    proc = parent.provider.bridge.process
    before = json.dumps([parent.items, parent.meta]), parent.trace.n
    parts = []
    q = btw.Question(parent, "Why?", [("Color?", "Blue")])
    assert q.answer(parts.append) == "native answer" and parts == ["native answer"] and not q.note
    assert before == (json.dumps([parent.items, parent.meta]), parent.trace.n)
    main, native = parent.events()
    assert native["pid"] == main["pid"] == proc.pid and native["event"] == "side"
    assert "Answer: Blue" in native["question"] and "Why?" in native["question"]
    assert "first" not in native["question"] and "main answer" not in native["question"]
    parent.items[0] = parent.provider.note("edited")
    parent.items.append({"role": "assistant", "content": "", "tool_calls": [{"id": "waiting"}]})
    q = btw.Question(parent, "Progress?")
    parent.items[0]["content"] = "later"
    parts = []
    assert q.answer(parts.append) == "snapshot answer" and parts == ["snapshot answer"]
    replay = parent.events()[-1]
    assert replay["event"] == "replay" and replay["pid"] != proc.pid
    assert all(t in replay["message"] for t in ("edited", "still pending", "Progress?"))
    assert "later" not in replay["message"] and len(parent.items) == 3
    assert parent.provider.bridge.process is proc and proc.poll() is None


def test_cancel_during_main_does_not_steal_response_or_stop_worker(parent):
    started = threading.Event()
    parent.stream_listener = lambda kind, data: started.set() if kind == "response.status" else None
    main = threading.Thread(target=send, args=(parent, "busy"), daemon=True)
    main.start()
    assert started.wait(5)
    hold = btw.Question(parent, "hold")
    side = threading.Thread(target=hold.answer, daemon=True)
    side.start()
    wait_until(lambda: len(parent.events()) == 2, timeout=5)
    hold.cancel()
    side.join(5)
    assert not side.is_alive() and hold.note == btw.CUT_OFF and main.is_alive()
    wait_until(lambda: len(parent.events()) >= 3)
    first, pending, cancel = parent.events()
    assert cancel["event"] == "cancel" and pending["key"] == cancel["key"]
    assert btw.Question(parent, "release").answer() == "native answer"
    main.join(5)
    assert not main.is_alive() and parent.items[-1]["content"] == "main answer"
    assert len(parent.events()) == 4 and {x["pid"] for x in parent.events()} == {first["pid"]}
    assert parent.trace.n == 1 and not parent._cancel.is_set()


def test_cold_snapshot_with_image_and_invalid_subscription_overrides(parent, monkeypatch):
    parent.items = [parent.provider.user([{"type": "input_image", "image_url": "data:image/png;base64,aGVsbG8="}])]
    assert btw.Question(parent, "What color?").answer() == "snapshot answer"
    replay, = parent.events()
    assert replay["event"] == "replay" and '"type": "image"' in json.dumps(replay["message"])
    parent.cfg["request_extra"] = {"tool_choice": "auto"}
    assert not btw.Question(parent, "invalid").answer() and len(parent.events()) == 1
    parent.cfg["request_extra"] = {}
    monkeypatch.setattr(claude_side_policy, "replay", lambda *_: False)
    assert not btw.Question(parent, "blocked").answer() and len(parent.events()) == 1


@pytest.mark.parametrize("kind,expected", [("synthetic", ""), ("partial", "native answer")])
def test_no_retry_on_incomplete_native_result(parent, kind, expected):
    send(parent, "first")
    question = btw.Question(parent, kind)
    assert question.answer() == expected and question.note == btw.CUT_OFF
    assert [row["event"] for row in parent.events()] == ["main", "side"]


@pytest.mark.parametrize("start", ["warm", "miss", "unmetered", "edited", "closed"])
def test_suggestions_only_on_matching_metered_session(parent, start):
    send(parent, start)
    if start == "edited":
        parent.items[0] = parent.provider.note("replacement")
    if start == "closed":
        parent.provider.close()
    manager = suggestions.Suggestions(parent.state_dir / "suggestion.json", lambda _: None)
    try:
        manager.request("one", parent)
        answer = finished(manager)
        if start not in ("warm", "miss"):
            assert answer["status"] == "skipped" and len(parent.events()) == 1
            return
        assert answer["text"] == "Run the tests"
        assert manager.request("one", parent) == answer
        assert [row["event"] for row in parent.events()] == ["main", "side"]
        send(parent, "second")
        manager.request("two", parent)
        assert finished(manager)["status"] == ("ready" if start == "warm" else "skipped")
        assert len(parent.events()) == (4 if start == "warm" else 3)
    finally:
        manager.cancel()


def test_submitted_turn_uses_live_session_despite_final_status_line(parent):
    parent.items = []
    assert parent.submit("first") == ("replied", "main answer")
    assert parent.items[-1]["content"].startswith("[harness] turn ")
    before = (parent.h / "transcript.json").read_bytes()
    assert btw.Question(parent, "Still there?").answer() == "native answer"
    manager = suggestions.Suggestions(parent.state_dir / "suggestion.json", lambda _: None)
    try:
        manager.request(suggestions.turn_id(parent), parent)
        assert finished(manager)["text"] == "Run the tests"
    finally:
        manager.cancel()
    assert [row["event"] for row in parent.events()] == ["main", "side", "side"]
    assert before == (parent.h / "transcript.json").read_bytes()
    parent.items[-1]["content"] += " changed"
    assert btw.Question(parent, "Edited?").answer() == "snapshot answer"
