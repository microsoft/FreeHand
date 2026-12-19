"""The call trace: every request rebuilt byte for byte, every attempt's outcome, and what each context edit cut."""
from __future__ import annotations

import json
import weakref
from http.server import BaseHTTPRequestHandler

from fake_ws import FakeResponsesWS
from fakes import load_runtime, make_session, say, send_json, send_sse, stream_events
from freehand.runtime import calltrace
from test_runtime import serve


def reply(k, output):
    return {"id": f"resp{k}", "status": "completed", "model": "fake",
            "output": [{"type": "reasoning", "id": f"rs{k}", "summary": [], "encrypted_content": f"enc{k}"}] + output,
            "usage": {"input_tokens": 1000, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 10,
                      "output_tokens_details": {"reasoning_tokens": 5}}}


def track_request_encodings(monkeypatch, key):
    encoded: list[bytes] = []
    dumps = json.dumps

    def count_request_encoding(value, *args, **kwargs):
        result = dumps(value, *args, **kwargs)
        if isinstance(value, dict) and isinstance(value.get(key), list) and "model" in value:
            encoded.append(result.encode("utf-8"))
        return result

    monkeypatch.setattr(json, "dumps", count_request_encoding)
    return encoded


def test_requests_are_rebuilt_exactly_failures_kept_and_edits_name_what_they_cut(tmp_path, monkeypatch):
    sent: list[bytes] = []
    edit = ("python3 -c \"import json,sys; p=sys.argv[1]; d=json.load(open(p)); d['items']=d['items'][:1]; "
            "json.dump(d, open(p, 'w'))\" ")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            sent.append(self.rfile.read(int(self.headers["Content-Length"])))
            k = len(sent)
            if k == 1:
                return send_json(self, 503, {"error": {"message": "overloaded, try again"}})
            if k in (2, 3):                                    # look around, then cut the transcript to its first item
                cmd = "echo hello" if k == 2 else edit + str(h / "transcript.json")
                out = [{"type": "function_call", "id": f"fc{k}", "call_id": f"c{k}", "name": "bash",
                        "arguments": json.dumps({"command": cmd})}]
            else:
                out = [say("done " + "很长" * 3000)]
            send_sse(self, stream_events(reply(k, out)))

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url)
        mod = load_runtime(h)
        mod.RETRY_DELAY_S = 0.01
        with monkeypatch.context() as patch:
            encoded = track_request_encodings(patch, "input")
            assert mod.Agent(h).run() == 0
    finally:
        server.shutdown()
        server.server_close()

    assert not [p for p in h.rglob("*.jsonl") if p.name in ("blobs.jsonl", "requests.jsonl")]   # not where the model looks
    r = calltrace.Reader(calltrace.trace_dir(h))
    assert sorted(r.requests) == [1, 2, 3, 4] and len(sent) == 4
    assert encoded == sent
    for n in r.requests:                                       # exactly the bytes that went over the wire
        assert r.check(n) and json.dumps(r.body(n)).encode() == sent[n - 1]
    first = r.responses[1][0]
    assert not first["ok"] and first["status"] == 503 and "overloaded" in first["error"]
    assert r.requests[2]["keep"] == r.requests[2]["items"] and r.requests[2]["add"] == []   # the retry: same list
    assert r.output(4)[1]["content"][0]["text"] == "done " + "很长" * 3000      # nothing cut
    journal = [json.loads(line) for line in (h / "log" / "journal.jsonl").read_text().splitlines()]
    (ed,) = r.edits
    assert ed["after"] == r.requests[4]["list"][:1] and len(ed["removed"]) > 3 and not ed["added"]
    assert all(x in r.blobs for x in ed["removed"])                                         # what was cut is kept
    assert next(e for e in journal if e["kind"] == "model_call")["request"] == 2


def test_responses_websocket_fallback_traces_the_http_body_once(tmp_path, monkeypatch):
    upgrades = []
    sent: list[bytes] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            upgrades.append(self.headers.get("Upgrade"))
            send_json(self, 404, {"error": "WebSocket unavailable"})

        def do_POST(self):
            sent.append(self.rfile.read(int(self.headers["Content-Length"])))
            send_sse(self, stream_events(reply(1, [say("好了")])))

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url, mid_turn_steering=True)
        agent = load_runtime(h).Agent(h)
        agent.start()
        agent.steerable = True
        with monkeypatch.context() as patch:
            encoded = track_request_encodings(patch, "input")
            assert agent.submit("读取结果") == ("replied", "好了")
    finally:
        server.shutdown()
        server.server_close()

    trace = calltrace.Reader(calltrace.trace_dir(h))
    assert upgrades == ["websocket"] and len(sent) == 1
    assert list(trace.requests) == [1] and trace.check(1)
    assert trace.requests[1]["bytes"] == len(sent[0])
    assert json.dumps(trace.body(1)).encode("utf-8") == sent[0]
    assert encoded == sent


def test_websocket_releases_http_body_before_waiting_for_reply(tmp_path, monkeypatch):
    server = FakeResponsesWS([[say("done")]])
    try:
        h = make_session(tmp_path, server.url, mid_turn_steering=True)
        mod = load_runtime(h)
        agent = mod.Agent(h)
        agent.start()
        agent.steerable = True
        encode = mod._providers._encode_and_trace
        websocket = mod._providers._wsclient().WebSocket
        receive = websocket.recv_json
        bodies = []
        retained = []

        def track_body(*args):
            # A memoryview supports weak references without copying the payload.
            body = memoryview(encode(*args))
            bodies.append(weakref.ref(body))
            return body

        def check_before_receive(ws):
            retained.append(any(ref() is not None for ref in bodies))
            return receive(ws)

        monkeypatch.setattr(mod._providers, "_encode_and_trace", track_body)
        monkeypatch.setattr(websocket, "recv_json", check_before_receive)
        assert agent.submit("hi") == ("replied", "done")
    finally:
        server.close()

    assert len(bodies) == 1 and retained and not any(retained)
    assert len(server.creates) == 1 and not server.http


def test_the_trace_command_lists_rebuilds_and_verifies(tmp_path, monkeypatch, capsys):
    from freehand import cli, session
    from freehand.runtime.agent import Agent
    from fakes import FakeResponses, call
    srv = FakeResponses([[call("bash", 1, command="echo hi")], [say("ok")]])
    try:
        session.save_setting("api_base", srv.url)
        d = session.create(tmp_path, interactive=True)
        a = Agent(d)
        a.start()
        a.submit("say hi")
    finally:
        srv.close()
    assert cli.main(["trace", d.name]) == 0
    out = capsys.readouterr().out
    assert "2 requests (0 failed)" in out and "ok · 1,000 in" in out
    assert calltrace.trace_dir(d) == session.sessions_dir().parent / "trace" / d.name and not (d / "log" / "trace").exists()
    assert cli.main(["trace", d.name, "--verify"]) == 0 and "2 of 2 requests rebuild exactly" in capsys.readouterr().out
    assert cli.main(["trace", d.name, "--request", "2"]) == 0
    assert json.loads(capsys.readouterr().out) == srv.requests[1]


def test_removing_a_session_removes_its_trace(tmp_path):
    from freehand import cli, session
    d = session.create(tmp_path, interactive=True)
    calltrace.Trace(calltrace.trace_dir(d)).put({"x": 1})
    assert cli.main(["sessions", "rm", d.name, "-y"]) == 0
    assert not d.exists() and not calltrace.trace_dir(d).exists()


def test_chat_rebuilds_both_bodies_after_stream_options_are_rejected(tmp_path, monkeypatch):
    sent: list[bytes] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            sent.append(raw)
            if json.loads(raw).get("stream_options"):
                return send_json(self, 400, {"error": {"message": "Unknown parameter: stream_options"}})
            return send_json(self, 200, {
                "choices": [{"message": {"role": "assistant", "content": "好了"}, "finish_reason": "stop"}],
            })

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url, provider="openai-chat")
        (h / "task.md").write_text("读取结果", encoding="utf-8")
        with monkeypatch.context() as patch:
            encoded = track_request_encodings(patch, "messages")
            assert load_runtime(h).Agent(h).run() == 0
    finally:
        server.shutdown()
        server.server_close()

    trace = calltrace.Reader(calltrace.trace_dir(h))
    assert len(sent) == 2 and encoded == sent
    assert "stream_options" in trace.body(1) and "stream_options" not in trace.body(2)
    assert all(trace.check(n) and json.dumps(trace.body(n)).encode("utf-8") == sent[n - 1] for n in (1, 2))
