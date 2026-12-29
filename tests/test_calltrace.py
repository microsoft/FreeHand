"""The call trace: every request rebuilt byte for byte, every attempt's outcome, and what each context edit cut."""
from __future__ import annotations

import json
import shlex
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from fakes import TEST_PRICING, load_runtime, make_session, say, send_json, send_sse, stream_events
from freehand.runtime import calltrace
from test_runtime import serve


def reply(k, output):
    return {"id": f"resp{k}", "status": "completed", "model": "fake",
            "output": [{"type": "reasoning", "id": f"rs{k}", "summary": [], "encrypted_content": f"enc{k}"}] + output,
            "usage": {"input_tokens": 1000, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 10,
                      "output_tokens_details": {"reasoning_tokens": 5}}}


def test_requests_are_rebuilt_exactly_failures_kept_and_edits_name_what_they_cut(tmp_path):
    sent: list[bytes] = []
    # the interpreter and the file by their paths with forward slashes: what Git Bash on Windows also reads
    edit = (shlex.quote(Path(sys.executable).as_posix()) + " -c \"import json,sys; p=sys.argv[1]; "
            "d=json.load(open(p)); d['items']=d['items'][:1]; json.dump(d, open(p, 'w'))\" ")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            sent.append(self.rfile.read(int(self.headers["Content-Length"])))
            k = len(sent)
            if k == 1:
                return send_json(self, 503, {"error": {"message": "overloaded, try again"}})
            if k in (2, 3):                                    # look around, then cut the transcript to its first item
                cmd = "echo hello" if k == 2 else edit + shlex.quote((h / "transcript.json").as_posix())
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
        assert mod.Agent(h).run() == 0
    finally:
        server.shutdown()
        server.server_close()

    assert not [p for p in h.rglob("*.jsonl") if p.name in ("blobs.jsonl", "requests.jsonl")]   # not where the model looks
    r = calltrace.Reader(calltrace.trace_dir(h))
    assert sorted(r.requests) == [1, 2, 3, 4] and len(sent) == 4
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


def test_trace_distinguishes_missing_chat_usage_from_an_explicit_zero(tmp_path, capsys):
    from fake_providers import _Server, _sse
    from freehand import cli, session
    from freehand.runtime.agent import Agent

    def respond(handler, index, body):
        chunk = {"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}
        if index == 0:  # EOF after the final answer, before the requested usage chunk and [DONE]
            _sse(handler, [(None, chunk)])
        elif index == 1:
            usage = {"prompt_tokens": 0, "completion_tokens": 0}
            _sse(handler, [(None, chunk), (None, {"choices": [], "usage": usage}), (None, "[DONE]")])
        else:           # a service that answers with JSON and reports only one count
            send_json(handler, 200, {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                                     "usage": {"completion_tokens": 3}})

    srv = _Server(respond)
    try:
        session.write_settings({"provider": "openai-chat", "api_base": srv.url, "model": "offline"})
        d = session.create(tmp_path, interactive=True)
        agent = Agent(d)
        agent.start()
        agent.cfg["pricing_per_token"] = TEST_PRICING
        for task in ("one", "two", "three"):
            assert agent.submit(task) == ("replied", "ok")
            assert agent.meta["usage_incomplete"]  # Even a complete second call leaves the first unmeasured.
    finally:
        srv.close()
    assert len(srv.requests) == 3 and srv.requests[0]["stream_options"]["include_usage"]
    reader = calltrace.Reader(calltrace.trace_dir(d))
    first, second, third = (reader.responses[i][0] for i in (1, 2, 3))
    assert first["usage"]["input_tokens"] is None and first["usage"]["output_tokens"] is None
    assert first["missing_done"] and not second.get("missing_done") and not third.get("missing_done")
    assert second["usage"]["input_tokens"] == second["usage"]["output_tokens"] == 0
    assert third["usage"]["input_tokens"] is None and third["usage"]["output_tokens"] == 3
    journal = [json.loads(line) for line in (d / "log" / "journal.jsonl").read_text().splitlines()]
    calls = [e for e in journal if e["kind"] == "model_call"]
    assert [e.get("usage_incomplete", False) for e in calls] == [True, False, True]
    assert [e["cost_usd"] for e in calls] == [None, 0.0, None]
    assert agent.meta["cost_usd"] == 0.00015  # The three reported output tokens still count against the budget.
    assert agent.meta["usage_incomplete"] and agent.meta["output_tokens"] == 3
    assert cli.main(["trace", d.name]) == 0
    out = capsys.readouterr().out
    assert "ok · ? in, ? out · no [DONE]" in out and "ok · 0 in, 0 out" in out and "ok · ? in, 3 out" in out


def test_journal_keeps_provider_costs_without_token_counts(tmp_path):
    h = make_session(tmp_path, "http://127.0.0.1", pricing_per_token=None)
    agent = load_runtime(h).Agent(h)
    agent.load_config()
    for price in (0.0, 0.25):
        agent.account({"usage": {"cost_usd": price}})
    journal = [json.loads(line) for line in (h / "log" / "journal.jsonl").read_text().splitlines()]
    assert [e["cost_usd"] for e in journal if e["kind"] == "model_call"] == [0.0, 0.25]
    assert agent.meta["usage_incomplete"] and agent.meta["cost_usd"] == 0.25


def test_removing_a_session_that_is_running_elsewhere_is_refused(tmp_path, capsys):
    from freehand import cli, session
    from freehand.runtime.agent import Agent
    d = session.create(tmp_path, interactive=True)
    trace = calltrace.trace_dir(d)
    calltrace.Trace(trace).put({"x": 1})
    with Agent(d)._session_lock():
        assert cli.main(["sessions", "rm", d.name, "-y"]) == 1
        assert "working in that session" in capsys.readouterr().err
        assert d.is_dir() and trace.is_dir()
    assert cli.main(["sessions", "rm", d.name, "-y"]) == 0
    assert not d.exists() and not trace.exists()


def test_removing_a_session_without_confirmation_keeps_it(tmp_path, monkeypatch, capsys):
    import io
    from freehand import cli, session
    d = session.create(tmp_path, interactive=True)
    monkeypatch.setattr("sys.stdin", io.StringIO())
    assert cli.main(["sessions", "rm", d.name]) == 1
    assert "nothing was deleted" in capsys.readouterr().err
    assert d.is_dir()
