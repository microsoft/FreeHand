"""The Responses WebSocket kept open across the model calls of a session, against a scripted fake service."""
from __future__ import annotations

import base64
import hashlib
import json
import socket
import threading
import time

import pytest

from fake_ws import GUID, FakeResponsesWS, _frame, _read_frame
from fakes import call, load_runtime, make_session, say


def ws_agent(tmp_path, url, **config):
    h = make_session(tmp_path, url, mid_turn_steering=True, **config)
    mod = load_runtime(h)
    mod.RETRY_DELAY_S = 0.01
    agent = mod.Agent(h)
    agent.start()
    agent.steerable = True
    return mod, agent


def kept(agent):
    """The sockets each call handed back for the next one."""
    out = []
    keep = agent.provider._keep_ws
    agent.provider._keep_ws = lambda ws, *a: (out.append(ws), keep(ws, *a))
    return out


def opened(mod, monkeypatch):
    """Every WebSocket the runtime opens."""
    ws_mod, made = mod._providers._wsclient(), []

    class Recorded(ws_mod.WebSocket):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            made.append(self)
    monkeypatch.setattr(ws_mod, "WebSocket", Recorded)
    return made


def only_kept_open(agent, made):
    idle = agent.provider._idle[0] if agent.provider._idle else None
    return all(ws.closed for ws in made if ws is not idle)


def connections(agent):
    """"new" or "reused", per WebSocket each call used, from the call trace."""
    lines = agent.trace.requests.read_text(encoding="utf-8").splitlines()
    return [r["connection"] for r in map(json.loads, lines) if r.get("kind") == "websocket"]


def test_the_calls_of_a_session_share_one_connection_and_send_what_they_did(tmp_path):
    srv = FakeResponsesWS([[call("bash", 1, command="echo hi")], [say("Done.")], [say("Again.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        assert agent.submit("run it") == ("replied", "Done.")
        assert agent.submit("once more") == ("replied", "Again.")
    finally:
        srv.close()
    assert srv.handshakes == 1 and len(srv.creates) == 3 and not srv.http
    for before, after in zip(srv.creates, srv.creates[1:]):
        assert after["input"][:len(before["input"])] == before["input"]        # the whole transcript, every time
    assert all(c["store"] is False and "previous_response_id" not in c for c in srv.creates)
    trace = [json.loads(line) for line in agent.trace.requests.read_text(encoding="utf-8").splitlines()]
    notes = [r for r in trace if r.get("kind") == "websocket"]
    assert [r["connection"] for r in notes] == ["new", "reused", "reused"]
    assert notes[0]["handshake_s"] >= 0 and set(notes[0]) == {"n", "kind", "ts", "connection", "handshake_s"}


@pytest.mark.parametrize("limit", ["WS_MAX_IDLE_S", "WS_MAX_AGE_S"])
def test_a_connection_idle_or_open_too_long_is_replaced(tmp_path, monkeypatch, limit):
    srv = FakeResponsesWS([[say("One.")], [say("Two.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        monkeypatch.setattr(mod._providers, limit, 0)
        agent.submit("one")
        old = agent.provider._idle[0]
        assert agent.submit("two") == ("replied", "Two.")
    finally:
        srv.close()
    assert srv.handshakes == 2 and old.closed and connections(agent) == ["new", "new"]


def test_a_connection_the_server_closed_while_idle_is_replaced(tmp_path):
    srv = FakeResponsesWS([[say("One.")], [say("Two.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        agent.submit("one")
        srv.drop()
        idle = agent.provider._idle[0]
        end = time.monotonic() + 5
        while not mod._providers._ws_readable(idle) and time.monotonic() < end:
            time.sleep(0.01)
        assert agent.submit("two") == ("replied", "Two.")
    finally:
        srv.close()
    assert srv.handshakes == 2 and not srv.dropped and connections(agent) == ["new", "new"]


def test_a_new_token_opens_a_new_connection(tmp_path, monkeypatch):
    srv = FakeResponsesWS([[say("One.")], [say("Two.")], [say("Three.")]])
    monkeypatch.setenv("FH_WS_REUSE_KEY", "sk-one")
    try:
        mod, agent = ws_agent(tmp_path, srv.url, api_key_env="FH_WS_REUSE_KEY")
        agent.submit("one")
        monkeypatch.setenv("FH_WS_REUSE_KEY", "sk-two")
        agent.submit("two")
        agent.submit("three")
    finally:
        srv.close()
    assert srv.handshakes == 2 and connections(agent) == ["new", "new", "reused"]


def test_a_cancelled_call_does_not_keep_its_connection(tmp_path, monkeypatch):
    srv = FakeResponsesWS([{"output": [say("Half.")], "hold": True, "continue": [say("x")]}, [say("After.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        saved, made = kept(agent), opened(mod, monkeypatch)

        def cancel():
            srv.holding.wait(10)
            agent.cancel()
        threading.Thread(target=cancel, daemon=True).start()
        with pytest.raises(mod.Cancelled):
            agent.submit("write")
        assert saved == [] and agent.provider._idle is None and only_kept_open(agent, made)
        assert agent.submit("again") == ("replied", "After.")
    finally:
        srv.close()
    assert srv.handshakes == 2


def test_a_stalled_call_does_not_keep_its_connection(tmp_path, monkeypatch):
    srv = FakeResponsesWS([[say("Done.")]])
    handler = srv.httpd.RequestHandlerClass
    scripted = handler.do_GET

    def do_GET(self):
        if srv.handshakes:
            return scripted(self)
        srv.handshakes += 1
        accept = base64.b64encode(hashlib.sha1((self.headers["Sec-WebSocket-Key"] + GUID).encode()).digest())
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept.decode())
        self.end_headers()
        _read_frame(self.rfile)
        self.wfile.write(_frame({"type": "response.created", "response": {"id": "resp0"}}))
        try:
            for _ in range(250):                                  # pings only, until the client hangs up
                self.wfile.write(b"\x89\x00")
                self.wfile.flush()
                time.sleep(0.02)
        except OSError:
            pass

    handler.do_GET = do_GET
    try:
        mod, agent = ws_agent(tmp_path, srv.url, stream_idle_timeout_ms=300)
        mod._providers.KEEPALIVE_GRACE = 1
        saved, made = kept(agent), opened(mod, monkeypatch)
        assert agent.submit("hi") == ("replied", "Done.")
    finally:
        srv.close()
    assert srv.handshakes == 2 and len(saved) == 1 and saved[0] is agent.provider._idle[0]
    assert len(made) == 2 and only_kept_open(agent, made)


def test_an_error_event_does_not_keep_the_connection(tmp_path, monkeypatch):
    srv = FakeResponsesWS([{"error": "server_error"}, [say("Retried.")], [say("Next.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        made = opened(mod, monkeypatch)
        assert agent.submit("hi") == ("replied", "Retried.")
        assert len(made) == 2 and only_kept_open(agent, made)
        assert agent.submit("next") == ("replied", "Next.")
    finally:
        srv.close()
    assert srv.handshakes == 2 and connections(agent) == ["new", "new", "reused"]


def test_a_steer_left_unanswered_does_not_keep_the_connection(tmp_path, monkeypatch):
    srv = FakeResponsesWS([{"output": [call("bash", 1, command="echo hi")], "hold": True, "continue": None,
                            "accept": False}, [say("Done, and noted.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        saved, made = kept(agent), opened(mod, monkeypatch)

        def steer():
            srv.holding.wait(10)
            agent.queue_message("also note this")
        threading.Thread(target=steer, daemon=True).start()
        assert agent.submit("run it") == ("replied", "Done, and noted.")
    finally:
        srv.close()
    assert srv.handshakes == 2 and len(saved) == 1 and len(srv.steers) == 1 and only_kept_open(agent, made)
    assert "also note this" in json.dumps(srv.creates[1]["input"]) and agent.take_inbox() == []


def test_a_kept_connection_found_dead_is_replaced_without_a_retry_or_https(tmp_path, monkeypatch, capsys):
    srv = FakeResponsesWS([[say("One.")], {"drop": True}, [say("Two.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        monkeypatch.setattr(mod._providers, "_ws_readable", lambda ws: False)   # dies only once the request is out
        made = opened(mod, monkeypatch)
        agent.submit("one")
        assert agent.submit("two") == ("replied", "Two.")
        assert len(made) == 2 and only_kept_open(agent, made)
    finally:
        srv.close()
    assert srv.handshakes == 2 and srv.dropped == [srv.creates[1]]
    assert not agent._ws_off and not srv.http and agent.meta["model_calls"] == 2
    assert connections(agent) == ["new", "reused", "new"] and "retry" not in capsys.readouterr().err


def test_the_connection_limit_opens_a_new_connection_for_the_same_request(tmp_path, monkeypatch, capsys):
    srv = FakeResponsesWS([[say("One.")], {"error": "websocket_connection_limit_reached"}, [say("Two.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        made = opened(mod, monkeypatch)
        agent.submit("one")
        assert agent.submit("two") == ("replied", "Two.")
        assert len(made) == 2 and only_kept_open(agent, made)
    finally:
        srv.close()
    assert srv.handshakes == 2 and srv.creates[1] == srv.creates[2]
    assert not agent._ws_off and not srv.http and "retry" not in capsys.readouterr().err


def test_close_closes_the_kept_connection(tmp_path):
    from freehand.runtime import providers
    providers.Responses().close()                                 # never opened
    srv = FakeResponsesWS([[say("One.")], [say("Two.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        agent.submit("one")
        idle = agent.provider._idle[0]
        agent.provider.close()
        agent.provider.close()
        assert idle.closed and agent.provider._idle is None
        agent.submit("two")
        idle = agent.provider._idle[0]
        agent.start()                                             # resuming replaces the provider: its socket goes
        assert idle.closed
    finally:
        srv.close()
    assert srv.handshakes == 2


def test_a_steer_accepted_but_not_continued_does_not_keep_the_connection(tmp_path, monkeypatch):
    srv = FakeResponsesWS([{"output": [call("bash", 1, command="echo hi")], "hold": True, "continue": None},
                           [say("Done, and noted.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        saved, made = kept(agent), opened(mod, monkeypatch)

        def steer():
            srv.holding.wait(10)
            agent.queue_message("also note this")
        threading.Thread(target=steer, daemon=True).start()
        assert agent.submit("run it") == ("replied", "Done, and noted.")
    finally:
        srv.close()
    assert srv.handshakes == 2 and len(saved) == 1 and only_kept_open(agent, made)


def test_a_steer_that_failed_to_send_does_not_keep_the_connection(tmp_path, monkeypatch):
    srv = FakeResponsesWS([{"output": [say("Half.")], "hold": True, "continue": None}])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        ws_mod = mod._providers._wsclient()

        class Torn(ws_mod.WebSocket):
            def send_json(self, obj):
                super().send_json(obj)
                if obj.get("type") == "response.steer":           # out, but reported as failed partway
                    raise OSError("broken pipe")
        monkeypatch.setattr(ws_mod, "WebSocket", Torn)

        def steer():
            srv.holding.wait(10)
            agent.queue_message("stop")
        threading.Thread(target=steer, daemon=True).start()
        agent.submit("write")
        agent.submit("next")
    finally:
        srv.close()
    assert srv.handshakes == 2 and connections(agent) == ["new", "new"]


def test_a_kept_connection_that_cannot_send_is_replaced_without_https(tmp_path, monkeypatch):
    srv = FakeResponsesWS([[say("One.")], [say("Two.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        monkeypatch.setattr(mod._providers, "_ws_readable", lambda ws: False)
        agent.submit("one")
        agent.provider._idle[0].sock.shutdown(socket.SHUT_WR)        # the next send fails at once
        assert agent.submit("two") == ("replied", "Two.")
    finally:
        srv.close()
    assert srv.handshakes == 2 and len(srv.creates) == 2 and not srv.dropped
    assert not agent._ws_off and not srv.http and connections(agent) == ["new", "reused", "new"]


def test_a_call_over_https_closes_the_kept_connection(tmp_path):
    srv = FakeResponsesWS([[say("One.")], [say("Two.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        agent.submit("one")
        idle = agent.provider._idle[0]
        agent.steerable = False
        assert agent.submit("two") == ("replied", "Two.")
    finally:
        srv.close()
    assert len(srv.http) == 1 and idle.closed and agent.provider._idle is None


def test_a_stall_on_a_kept_connection_is_a_stall_not_a_dead_connection(tmp_path, monkeypatch, capsys):
    srv = FakeResponsesWS([[say("One.")], {"stall": True}, [say("Two.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url, stream_idle_timeout_ms=300)
        mod._providers.KEEPALIVE_GRACE = 1
        agent.submit("one")
        reused = agent.provider._idle[0]
        assert agent.submit("two") == ("replied", "Two.")
    finally:
        srv.close()
    assert srv.handshakes == 2 and reused.closed and connections(agent) == ["new", "reused", "new"]
    assert "stream retry 1" in capsys.readouterr().err and not agent._ws_off


def test_a_cancel_just_after_the_reply_does_not_keep_the_connection(tmp_path):
    srv = FakeResponsesWS([[say("One.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        agent.stream_listener = lambda kind, data: agent.cancel() if kind == "response.completed" else None
        try:
            agent.submit("one")
        except mod.Cancelled:
            pass
    finally:
        srv.close()
    assert agent._cancel.is_set() and agent.provider._idle is None
