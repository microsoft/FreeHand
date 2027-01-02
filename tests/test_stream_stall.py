"""A stream that carries only keep-alives is as stalled as a silent one.

The socket timeout counts bytes, and a service (or a proxy in front of it) that has stopped producing a reply can go
on sending SSE comments or ping events for hours. Each one used to reset the timeout, so the call neither failed nor
was retried and the session waited until the person stopped it."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import threading
import time
from types import SimpleNamespace

import pytest

from fake_providers import FakeAnthropic, FakeChat, text
from fake_ws import GUID, FakeResponsesWS, _frame, _read_frame
from fakes import FakeResponses, load_runtime, make_session, meta, say, transcript
from freehand.runtime import providers

PING = b'event: ping\ndata: {"type": "ping"}\n\n'
COMMENT = b": keep-alive\n\n"
SERVER_GIVES_UP_S = 8


def _event(name, payload):
    return f"event: {name}\ndata: {json.dumps(payload)}\n\n".encode()


class Stall:
    """What the server saw of the request it answered with keep-alives only."""

    def __init__(self):
        self.calls = 0
        self.over = threading.Event()
        self.hung_up = False

    def beat(self, handler, beat):
        """*beat* every 20 ms until the client hangs up or, when it never does, for SERVER_GIVES_UP_S."""
        end = time.monotonic() + SERVER_GIVES_UP_S
        try:
            while time.monotonic() < end:
                handler.wfile.write(beat)
                handler.wfile.flush()
                time.sleep(0.02)
        except OSError:
            self.hung_up = True
        self.over.set()

    def client_gave_up(self):
        return self.over.wait(SERVER_GIVES_UP_S + 2) and self.hung_up


def stall_first(srv, head, beat):
    """The first request is answered with *head* and then only *beat*; the ones after it get the server's script."""
    handler = srv.httpd.RequestHandlerClass
    scripted = handler.do_POST
    stall = Stall()

    def do_POST(self):
        stall.calls += 1
        if stall.calls > 1:
            return scripted(self)
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(head)
        stall.beat(self, beat)

    handler.do_POST = do_POST
    return stall


def quick(mod):
    """The runtime with the keep-alive limit at the silent one's (0.3 s here) and no wait before a retry."""
    mod.RETRY_DELAY_S = 0.01
    mod._providers.KEEPALIVE_GRACE = 1
    return mod


def anthropic(tmp_path, monkeypatch):
    srv = FakeAnthropic([[text("done")]])
    monkeypatch.setenv("FH_ANTHROPIC_KEY", "sk-ant-test")
    h = make_session(tmp_path, srv.url, provider="anthropic", api_key_env="FH_ANTHROPIC_KEY", model="claude-opus-5-5",
                     pricing_per_token=None, stream_idle_timeout_ms=300)
    head = _event("message_start", {"type": "message_start", "message": {
        "id": "msg_0", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": [],
        "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}})
    return srv, h, head


def chat(tmp_path, monkeypatch):
    srv = FakeChat([{"content": "done"}])
    h = make_session(tmp_path, srv.url + "/v1", provider="openai-chat", model="some/model", pricing_per_token=None,
                     stream_idle_timeout_ms=300)
    return srv, h, b'data: {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "half a "}}]}\n\n'


def responses(tmp_path, monkeypatch):
    srv = FakeResponses([[say("done")]])
    h = make_session(tmp_path, srv.url, stream_idle_timeout_ms=300)
    return srv, h, _event("response.created", {"type": "response.created", "response": {"id": "resp_0"}})


@pytest.mark.parametrize("service, beat", [
    (anthropic, PING), (anthropic, COMMENT), (chat, COMMENT), (responses, COMMENT),
    (responses, _event("keepalive", {"type": "keepalive", "sequence_number": 7})),
], ids=["anthropic-ping", "anthropic-comment", "chat-comment", "responses-comment", "responses-keepalive"])
def test_a_stream_of_only_keepalives_times_out_and_is_retried(tmp_path, monkeypatch, capsys, service, beat):
    srv, h, head = service(tmp_path, monkeypatch)
    stall = stall_first(srv, head, beat)
    try:
        mod = quick(load_runtime(h))
        assert mod.Agent(h).run() == 0
        assert stall.client_gave_up(), "the client waited on keep-alives until the server stopped sending them"
    finally:
        srv.close()
    assert stall.calls == 2
    assert "done" in json.dumps(transcript(h)) and "half a " not in json.dumps(transcript(h))
    assert "stream retry 1" in capsys.readouterr().err


def test_a_websocket_that_only_pings_times_out_and_is_retried(tmp_path):
    srv = FakeResponsesWS([[say("done")]])
    handler = srv.httpd.RequestHandlerClass
    scripted = handler.do_GET
    stall = Stall()

    def do_GET(self):
        stall.calls += 1
        if stall.calls > 1:
            return scripted(self)
        accept = base64.b64encode(hashlib.sha1((self.headers["Sec-WebSocket-Key"] + GUID).encode()).digest())
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept.decode())
        self.end_headers()
        _read_frame(self.rfile)                                   # the response.create
        self.wfile.write(_frame({"type": "response.created", "response": {"id": "resp0"}}))
        stall.beat(self, b"\x89\x00")                             # a ping frame without a payload

    handler.do_GET = do_GET
    try:
        h = make_session(tmp_path, srv.url, mid_turn_steering=True, stream_idle_timeout_ms=300)
        agent = quick(load_runtime(h)).Agent(h)
        agent.start()
        agent.steerable = True
        assert agent.submit("hi") == ("replied", "done")
        assert stall.client_gave_up(), "the client answered pings until the server stopped sending them"
    finally:
        srv.close()
    assert stall.calls == 2 and len(srv.creates) == 1 and not srv.http


def test_a_slow_reply_between_keepalives_is_not_cut(tmp_path, monkeypatch):
    """Each part of the reply comes well within the limit; the whole of it takes longer than the limit."""
    srv, h, _head = anthropic(tmp_path, monkeypatch)
    handler = srv.httpd.RequestHandlerClass
    took = []

    def do_POST(self):
        srv.requests.append(json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0))))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        began = time.monotonic()
        for name, payload in srv.events([text("slow "), text("but "), text("all "), text("there")], "end_turn",
                                        "claude-opus-5-5"):
            self.wfile.write(_event(name, payload))
            for _ in range(2):
                self.wfile.write(PING + COMMENT)
                self.wfile.flush()
                time.sleep(0.05)
        took.append(time.monotonic() - began)

    handler.do_POST = do_POST
    try:
        mod = quick(load_runtime(h))
        # A twelfth of the limit between two parts: a loaded machine that stretches the sleeps does not reach it.
        mod._providers.KEEPALIVE_GRACE = 4
        limit = mod._providers.stall_timeout(SimpleNamespace(cfg={"stream_idle_timeout_ms": 300}))
        assert mod.Agent(h).run() == 0
    finally:
        srv.close()
    assert limit == 1.2 and took[0] > limit, "the reply has to outlast the limit for this to show anything"
    assert len(srv.requests) == 1 and "there" in json.dumps(transcript(h))


def test_only_reply_data_resets_the_stall_watch():
    idle = SimpleNamespace(cfg={"stream_idle_timeout_ms": 300000})
    assert providers.response_timeout(idle) == 300 and providers.stall_timeout(idle) == 1200
    seen = []
    watch = providers._StallWatch(None, 60)
    watch.data = lambda: seen.append(True)
    body = (COMMENT + PING + _event("keepalive", {"type": "keepalive", "sequence_number": 1})
            + b"event: message\n" + b"retry: 5\n\n" + b'data: {"type": "response.created"}\n\n' + b"data: [DONE]\n\n")
    assert b"".join(watch.lines(io.BytesIO(body))) == body and len(seen) == 2
    watch.fired = True
    with pytest.raises(providers.StreamStalled, match="only keep-alives and no reply data for 60 s"):
        list(watch.lines(io.BytesIO(body)))


def _fail_first(srv, send_fault, times=1):
    """Serve *send_fault(handler)* on the first *times* POSTs, then hand later POSTs to the scripted server."""
    srv.script.insert(0, [text("unused")])
    handler = srv.httpd.RequestHandlerClass
    scripted = handler.do_POST
    seen = [0]

    def do_POST(self):
        seen[0] += 1
        if seen[0] > times:
            return scripted(self)
        srv.requests.append(json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0))))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        send_fault(self)

    handler.do_POST = do_POST


def _partial(head):
    return (head + _event("content_block_start", {"type": "content_block_start", "index": 0,
                                                  "content_block": {"type": "text", "text": ""}})
            + _event("content_block_delta", {"type": "content_block_delta", "index": 0,
                                             "delta": {"type": "text_delta", "text": "half a reply"}}))


@pytest.mark.parametrize("error", [
    {"type": "overloaded_error", "message": "Fake failure."},
    {"type": "api_error", "message": "Fake failure."},
    {"type": "rate_limit_error", "message": "Fake failure."},
    {"type": "internal_server_error", "message": "Fake failure."},      # a gateway's own name for it
    {"type": None, "code": "500", "message": "Fake failure."},
    "Fake failure.",
], ids=["overloaded", "api", "rate-limit", "gateway-type", "code-only", "string"])
def test_anthropic_in_stream_error_is_retried(tmp_path, monkeypatch, capsys, error):
    srv, h, head = anthropic(tmp_path, monkeypatch)
    fault = _partial(head) + _event("error", {"type": "error", "error": error})
    _fail_first(srv, lambda handler: (handler.wfile.write(fault), handler.wfile.flush()))
    try:
        assert quick(load_runtime(h)).Agent(h).run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 2 and srv.requests[0] == srv.requests[1]
    assert meta(h)["status"] == "done"
    assert "stream retry 1" in capsys.readouterr().err
    body = json.dumps(transcript(h))
    assert "done" in body and "half a reply" not in body and "Fake failure" not in body


def test_anthropic_in_stream_plain_text_error_is_retried(tmp_path, monkeypatch):
    srv, h, head = anthropic(tmp_path, monkeypatch)
    fault = _partial(head) + b"event: error\ndata: upstream died\n\n"
    _fail_first(srv, lambda handler: (handler.wfile.write(fault), handler.wfile.flush()))
    try:
        assert quick(load_runtime(h)).Agent(h).run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 2


@pytest.mark.parametrize("kind", ["invalid_request_error", "authentication_error", "permission_error"])
def test_anthropic_in_stream_permanent_error_is_not_retried(tmp_path, monkeypatch, kind):
    srv, h, head = anthropic(tmp_path, monkeypatch)
    err = _event("error", {"type": "error", "error": {"type": kind, "message": "Bad param."}})
    _fail_first(srv, lambda handler: (handler.wfile.write(head + err), handler.wfile.flush()))
    try:
        assert quick(load_runtime(h)).Agent(h).run() != 0
    finally:
        srv.close()
    assert len(srv.requests) == 1


def test_responses_stream_failure_shows_request_id_and_can_resume(tmp_path, monkeypatch):
    srv, h, _head = responses(tmp_path, monkeypatch)
    srv.script.append([say("Recovered.")])
    handler = srv.httpd.RequestHandlerClass
    scripted = handler.do_POST
    seen = [0]

    def do_POST(self):
        seen[0] += 1
        if seen[0] == 1:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            srv.requests.append(body)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("x-request-id", "req_blocked_123")
            self.end_headers()
            failure = {"type": "response.failed", "response": {"status": "failed", "error": {
                "code": "invalid_request_error", "message": "Request blocked"}}}
            self.wfile.write(_event("response.failed", failure))
            self.wfile.flush()
            return
        scripted(self)

    handler.do_POST = do_POST
    try:
        runtime = load_runtime(h)
        agent = runtime.Agent(h)
        agent.start()
        status, summary = agent.submit("Continue the saved task.")
        assert status == "error"
        assert "Request blocked" in summary and "req_blocked_123" in summary
        assert seen[0] == 1 and len(srv.requests) == 1

        resumed = runtime.Agent(h)
        assert resumed.start()
        assert resumed.submit(runtime.Resume(resumed.meta["turn"])) == ("replied", "Recovered.")
        assert len(srv.requests) == 2
    finally:
        srv.close()


def test_anthropic_in_stream_errors_stop_at_the_stream_retry_limit(tmp_path, monkeypatch):
    srv, h, head = anthropic(tmp_path, monkeypatch)
    config = json.loads((h / "config.json").read_text())
    (h / "config.json").write_text(json.dumps({**config, "stream_max_retries": 2}))
    err = _event("error", {"type": "error", "error": {"type": "api_error", "message": "Fake failure."}})
    _fail_first(srv, lambda handler: (handler.wfile.write(head + err), handler.wfile.flush()), times=9)
    try:
        assert quick(load_runtime(h)).Agent(h).run() != 0
    finally:
        srv.close()
    assert len(srv.requests) == 3
    assert "Fake failure." in meta(h)["finish_summary"]


def test_anthropic_silent_stream_times_out_and_is_retried(tmp_path, monkeypatch, capsys):
    srv, h, head = anthropic(tmp_path, monkeypatch)

    def silent(handler):
        handler.wfile.write(head)
        handler.wfile.flush()
        time.sleep(0.6)

    _fail_first(srv, silent)
    try:
        mod = quick(load_runtime(h))
        mod._providers.KEEPALIVE_GRACE = 4
        assert mod.Agent(h).run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 2
    assert "done" in json.dumps(transcript(h))
    assert "stream retry 1" in capsys.readouterr().err
