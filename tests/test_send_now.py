"""Send now: stop the running turn and go on at once with the messages waiting for its next step."""
from __future__ import annotations

import json
import threading

import pytest

from fakes import FakeResponses, call, say
from freehand import session
from repl_driver import wait_until
from test_anthropic_images import PNG
import test_server as api

client = api.client


@pytest.fixture()
def running(client, tmp_path):
    """A conversation whose first turn is in a command that would take half a minute."""
    srv = FakeResponses([[call("bash", 1, command="echo begun; sleep 30")], [say("redirected")], [say("followed up")]])
    session.save_setting("api_base", srv.url)
    session.set_trust(tmp_path, True)
    sid = client.request("/api/sessions", {"cwd": str(tmp_path)})[1]["id"]
    c = client.hub.controller(sid)
    seen: list[dict] = []
    c.listeners.append(seen.append)
    c.send("wait for it")
    wait_until(lambda: c.agent._proc is not None, what="the command to start")
    try:
        yield srv, c, seen, f"/api/sessions/{sid}"
    finally:
        c.interrupt()
        wait_until(lambda: not c.busy, what="the turn to stop")
        srv.close()


def asked(request):
    """What the person said, in order, without the notes around it."""
    text = json.dumps(request["input"])
    return sorted((t for t in ("wait for it", "first", "second", "later") if f'"{t}"' in text), key=text.index)


def kinds(seen, *types):
    return [e["type"] for e in seen if e["type"] in types]


def test_waiting_messages_go_in_order_and_the_separate_follow_up_keeps_its_turn(client, running):
    srv, c, seen, at = running
    c.send("first")
    c.send("later", mode="queue")
    c.send("second", [("shot.png", PNG)])
    assert client.request(at + "/send-now", {}) == (200, {"ok": True})
    wait_until(lambda: kinds(seen, "idle"), timeout=15, what="all the turns")
    assert len(srv.requests) == 3
    assert asked(srv.requests[1])[-2:] == ["first", "second"] and "later" not in asked(srv.requests[1])
    assert json.dumps(srv.requests[1]["input"]).count("data:image/png") == 1
    assert "[interrupted by the user before this finished]" in json.dumps(srv.requests[1]["input"])
    assert asked(srv.requests[2])[-1] == "later"
    # Nothing came back to the input, and no other window could start a turn in between.
    assert kinds(seen, "returned", "idle") == ["idle"]
    ends = [e for e in seen if e["type"] == "turn_end"]
    assert [e["status"] for e in ends] == ["interrupted", "replied", "replied"]
    assert ends[0]["not_sent"] == ends[0]["give_back"] == []
    assert ends[0]["state"]["busy"] and not ends[0]["state"]["stopping"] and not ends[0]["state"]["sending_now"]
    assert c.waiting == [] and c.queued == [] and c.deferred == []


def test_stop_overrules_a_send_now_that_has_not_stopped_the_turn_yet(client, running, monkeypatch):
    srv, c, seen, at = running
    c.send("first")
    c.send("later", mode="queue")
    with monkeypatch.context() as patch:
        patch.setattr(c.agent, "cancel", lambda: None)          # the command is slow to die
        assert client.request(at + "/send-now", {})[0] == 200
    assert c.state()["stopping"] and c.state()["sending_now"]
    assert client.request(at + "/interrupt", {})[0] == 200
    wait_until(lambda: kinds(seen, "idle"), what="the turn to stop")
    assert len(srv.requests) == 1
    back = [t for e in seen for t in (e.get("give_back") or []) + (e.get("texts") or [])]
    assert sorted(back) == ["first", "later"]
    assert not c.state()["sending_now"]


def test_send_now_as_the_turn_ends_by_itself_does_not_stop_the_next_one(client, tmp_path, monkeypatch):
    srv = FakeResponses([[say("done already")], [say("answered")]])
    session.save_setting("api_base", srv.url)
    session.set_trust(tmp_path, True)
    c = client.hub.controller(client.request("/api/sessions", {"cwd": str(tmp_path)})[1]["id"])
    seen: list[dict] = []
    c.listeners.append(seen.append)
    turn, late = c._turn_with_effort, threading.Event()

    def ends_first(*args):
        done = turn(*args)
        if not late.is_set():
            late.set()
            c.send("first")
            c.send_now()
        return done

    monkeypatch.setattr(c, "_turn_with_effort", ends_first)
    try:
        c.send("wait for it")
        wait_until(lambda: kinds(seen, "idle"), what="both turns")
        assert [e["status"] for e in seen if e["type"] == "turn_end"] == ["replied", "replied"]
        assert len(srv.requests) == 2 and asked(srv.requests[1])[-1] == "first"
    finally:
        srv.close()


def test_send_now_leaves_the_turn_alone_when_nothing_waits_for_its_next_step(client, running):
    srv, c, seen, at = running
    c.send("later", mode="queue")
    status, data = client.request(at + "/send-now", {})
    assert status == 409 and "read it already" in json.dumps(data)
    assert c.busy and not c.stopping and c.agent._proc is not None
    assert [e["text"] for e in c.waiting] == ["later"]
