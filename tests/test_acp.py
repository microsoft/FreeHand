"""ACP is tested through its real stdio entry point, with offline providers and MCP servers."""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time

import pytest

from fakes import FakeResponses, call, say
from freehand import session


class Peer:
    def __init__(self, *args, extra_env=None):
        env = {k: v for k, v in os.environ.items()
               if not any(s in k for s in ("TOKEN", "API_KEY", "SECRET", "FREEHAND_SESSION"))}
        env["ACP_TEST_KEY"] = "offline-test"
        if extra_env:
            env.update(extra_env)
        self.proc = subprocess.Popen([sys.executable, "-m", "freehand", *args, "acp"], env=env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.inbox = queue.Queue()
        self.seen = []
        self.n = 0
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        for line in self.proc.stdout:
            try:
                self.inbox.put(json.loads(line))
            except ValueError:
                self.inbox.put({"invalid_stdout": line.decode(errors="replace")})
        self.inbox.put({"eof": True})

    def send(self, method, params=None, *, notification=False):
        self.n += 1
        msg = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notification:
            msg["id"] = self.n
        self.proc.stdin.write((json.dumps(msg) + "\n").encode())
        self.proc.stdin.flush()
        return self.n

    def until(self, predicate, timeout=15):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            msg = self.inbox.get(timeout=max(.01, deadline - time.monotonic()))
            self.seen.append(msg)
            assert not msg.get("invalid_stdout"), msg
            assert not msg.get("eof"), self.proc.stderr.read().decode()
            if predicate(msg):
                return msg
        raise AssertionError("ACP response did not arrive")

    def response(self, rid):
        return self.until(lambda m: m.get("id") == rid)

    def request(self, method, params=None):
        msg = self.response(self.send(method, params))
        assert "error" not in msg, msg
        return msg["result"]

    def initialize(self):
        return self.request("initialize", {"protocolVersion": 1, "clientCapabilities": {}})

    def new(self, cwd, servers=None):
        return self.request("session/new", {"cwd": str(cwd), "mcpServers": servers or []})["sessionId"]

    def prompt(self, sid, text):
        return self.send("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": text}]})

    def close(self):
        if self.proc.poll() is None:
            self.proc.stdin.close()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
                raise AssertionError("ACP did not stop on EOF")
        err = self.proc.stderr.read().decode()
        assert "Traceback" not in err, err
        assert self.proc.returncode == 0, err


@pytest.fixture
def peers():
    made = []

    def make(*args, **kwargs):
        peer = Peer(*args, **kwargs)
        made.append(peer)
        return peer

    yield make
    for peer in made:
        peer.close()


def configure(srv):
    session.write_settings({"api_base": srv.url, "provider": "openai-responses", "api_key_env": "ACP_TEST_KEY",
                            "model": "offline", "session_titles": "off"})


def updates(peer, kind):
    return [m["params"]["update"] for m in peer.seen if m.get("method") == "session/update"
            and m["params"]["update"]["sessionUpdate"] == kind]


def test_initialize_validation_and_stdout(peers, tmp_path):
    peer = peers()
    early = peer.response(peer.send("session/new", {"cwd": str(tmp_path), "mcpServers": []}))
    assert early["error"]["code"] == -32600
    hello = peer.initialize()
    assert hello["protocolVersion"] == 1
    assert hello["agentCapabilities"]["loadSession"]
    assert hello["agentCapabilities"]["mcpCapabilities"] == {"http": True, "sse": False}
    assert peer.response(peer.send("not/a/method"))["error"]["code"] == -32601
    for params in ({"cwd": ".", "mcpServers": []}, {"cwd": str(tmp_path), "mcpServers": [{}]}):
        assert peer.response(peer.send("session/new", params))["error"]["code"] == -32602
    sid = peer.new(tmp_path)
    assert (session.sessions_dir() / sid / "config.json").is_file()
    assert not json.loads((session.sessions_dir() / sid / "config.json").read_text())["project_instructions"]


def test_prompt_bash_stream_and_reload(peers, tmp_path):
    srv = FakeResponses([[call("bash", 1, command="printf acp-demo > result.txt; printf running")],
                         [say("Done ✓")], [say("Resumed")]])
    configure(srv)
    try:
        peer = peers()
        peer.initialize()
        sid = peer.new(tmp_path)
        assert peer.response(peer.prompt(sid, "write a file"))["result"] == {"stopReason": "end_turn"}
        assert (tmp_path / "result.txt").read_text() == "acp-demo"
        assert "Done ✓" in "".join(u["content"]["text"] for u in updates(peer, "agent_message_chunk"))
        starts = updates(peer, "tool_call")
        ends = updates(peer, "tool_call_update")
        assert starts[0]["kind"] == "execute"
        assert ends[-1]["toolCallId"] == starts[0]["toolCallId"] and ends[-1]["status"] == "completed"
        peer.close()
        resumed = peers()
        resumed.initialize()
        resumed.request("session/load", {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []})
        assert updates(resumed, "user_message_chunk") and updates(resumed, "tool_call")
        assert len(srv.requests) == 2
        assert resumed.response(resumed.prompt(sid, "continue"))["result"]["stopReason"] == "end_turn"
        assert len(srv.requests) == 3
    finally:
        srv.close()


def test_cancel_running_command_and_continue(peers, tmp_path):
    command = "echo $$ > command.pid; printf started; sleep 20; touch should-not-exist"
    srv = FakeResponses([[call("bash", 1, command=command)], [say("Again")]])
    configure(srv)
    try:
        peer = peers()
        peer.initialize()
        sid = peer.new(tmp_path)
        rid = peer.prompt(sid, "wait")
        peer.until(lambda m: m.get("params", {}).get("update", {}).get("sessionUpdate") == "tool_call")
        peer.until(lambda m: any(c.get("content", {}).get("text") == "started"
                                 for c in m.get("params", {}).get("update", {}).get("content", [])
                                 if isinstance(c, dict)))
        pid = int((tmp_path / "command.pid").read_text())
        os.kill(pid, 0)
        busy = peer.response(peer.prompt(sid, "must not steer"))
        assert busy["error"]["code"] == -32003
        peer.send("session/cancel", {"sessionId": sid}, notification=True)
        assert peer.response(rid)["result"] == {"stopReason": "cancelled"}
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
        assert not (tmp_path / "should-not-exist").exists()
        assert peer.response(peer.prompt(sid, "continue"))["result"]["stopReason"] == "end_turn"
    finally:
        srv.close()


def test_session_mcp_stdio_is_real_private_and_literal(peers, tmp_path, monkeypatch):
    import shlex
    from test_mcp import STDIO_SERVER
    script = tmp_path / "mcp.py"
    script.write_text(STDIO_SERVER)
    # The host's literal ${...} must not be expanded using the agent's environment.
    monkeypatch.setenv("LOCAL_VALUE", "must-not-expand")
    command = session.own_command() + ' mcp call host echo ' + shlex.quote('{"text": "from ACP"}')
    srv = FakeResponses([[call("bash", 1, command=command)], [say("Called host")]])
    configure(srv)
    try:
        peer = peers()
        peer.initialize()
        sid = peer.new(tmp_path, [{"name": "host", "command": sys.executable, "args": [str(script)],
                                   "env": [{"name": "FAKE_TOKEN", "value": "${LOCAL_VALUE}"}]}])
        assert peer.response(peer.prompt(sid, "use host"))["result"]["stopReason"] == "end_turn"
        output = next(i["output"] for i in srv.requests[1]["input"] if i.get("type") == "function_call_output")
        assert "from ACP | roots: -32601 | token: ${LOCAL_VALUE}" in output
        initial = srv.requests[0]["input"][0]["content"][0]["text"]
        assert "\n- host\n" in initial and "FAKE_TOKEN" not in initial
        assert [t["name"] for t in srv.requests[0]["tools"]] == ["bash"]
        directory = session.sessions_dir() / sid
        assert "FAKE_TOKEN" not in (directory / "config.json").read_text()
        assert "FAKE_TOKEN" not in (directory / ".state/acp-mcp.json").read_text()
        assert "mcp_servers" not in session.load_settings()
        peer.close()
        env = {**os.environ, "FREEHAND_SESSION": str(directory)}
        result = subprocess.run([sys.executable, "-m", "freehand", "mcp", "tools", "host"],
                                env=env, capture_output=True, timeout=5)
        assert result.returncode == 1 and b"reconnect" in result.stderr
    finally:
        srv.close()


def test_image_and_embedded_context_survive_reload(peers, tmp_path):
    png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
    srv = FakeResponses([[say("Saw context")]])
    configure(srv)
    try:
        peer = peers()
        peer.initialize()
        sid = peer.new(tmp_path)
        blocks = [{"type": "image", "mimeType": "image/png", "data": png},
                  {"type": "resource", "resource": {"uri": "file:///demo.py", "text": "print('demo')"}},
                  {"type": "resource_link", "uri": "file:///reference.md", "name": "reference"}]
        peer.request("session/prompt", {"sessionId": sid, "prompt": blocks})
        parts = srv.requests[0]["input"][0]["content"]
        assert any(p["type"] == "input_image" for p in parts)
        assert "print('demo')" in parts[0]["text"] and "file:///reference.md" in parts[0]["text"]
        peer.close()
        peer = peers()
        peer.initialize()
        peer.request("session/load", {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []})
        assert any(u["content"].get("data") == png for u in updates(peer, "user_message_chunk"))
    finally:
        srv.close()


def test_load_refreshes_only_session_mcp_names(peers, tmp_path):
    srv = FakeResponses([[say("First")], [say("Second")], [say("Third")]])
    configure(srv)
    before = session.settings_path().read_bytes()
    spec = {"name": "old", "command": sys.executable, "args": ["-c", "pass"], "env": []}
    try:
        peer = peers()
        peer.initialize()
        sid = peer.new(tmp_path, [spec])
        peer.response(peer.prompt(sid, "one"))
        peer.request("session/load", {"sessionId": sid, "cwd": str(tmp_path),
                                      "mcpServers": [{**spec, "name": "new"}]})
        peer.response(peer.prompt(sid, "two"))
        latest = [i for i in srv.requests[1]["input"] if i.get("role") == "user"][-1]["content"][0]["text"]
        assert "\n- new\n" in latest and "\n- old\n" not in latest and latest.endswith("two")
        peer.request("session/load", {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []})
        peer.response(peer.prompt(sid, "three"))
        latest = [i for i in srv.requests[2]["input"] if i.get("role") == "user"][-1]["content"][0]["text"]
        assert "No MCP servers." in latest and latest.endswith("three")
        assert session.settings_path().read_bytes() == before
    finally:
        srv.close()


def test_load_replays_a_history_longer_than_the_output_queue(peers, tmp_path):
    peer = peers()
    peer.initialize()
    sid = peer.new(tmp_path)
    peer.close()
    turns = 150                      # 300 replayed messages, more than the 128 the output queue holds at once
    with open(session.sessions_dir() / sid / "log" / "journal.jsonl", "a", encoding="utf-8") as f:
        for n in range(turns):
            f.write(json.dumps({"kind": "user", "text": f"question {n}"}) + "\n")
            f.write(json.dumps({"kind": "assistant", "text": f"answer {n}"}) + "\n")
    resumed = peers()
    resumed.initialize()
    loaded = resumed.request("session/load", {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []})
    assert isinstance(loaded.get("configOptions"), list)
    asked = [u["content"]["text"] for u in updates(resumed, "user_message_chunk")]
    answered = [u["content"]["text"] for u in updates(resumed, "agent_message_chunk")]
    assert asked == [f"question {n}" for n in range(turns)]
    assert answered == [f"answer {n}" for n in range(turns)]


def test_prompt_rejects_bad_content_and_load_rejects_traversal(peers, tmp_path):
    peer = peers()
    peer.initialize()
    sid = peer.new(tmp_path)
    for blocks in ([], [{"type": "audio", "data": "AA==", "mimeType": "audio/wav"}],
                   [{"type": "image", "data": "not base64", "mimeType": "image/png"}],
                   [{"type": "text", "text": 1}], [{"type": "resource", "resource": {}}]):
        reply = peer.response(peer.send("session/prompt", {"sessionId": sid, "prompt": blocks}))
        assert reply["error"]["code"] == -32602
    for bad in ("../elsewhere", "..", "/tmp", "not-found"):
        reply = peer.response(peer.send("session/load", {"sessionId": bad, "cwd": str(tmp_path), "mcpServers": []}))
        assert reply["error"]["code"] == -32602
    reply = peer.response(peer.send("session/load", {"sessionId": sid, "cwd": "/tmp", "mcpServers": []}))
    assert reply["error"]["code"] == -32602
    assert peer.response(peer.prompt(sid, "no credentials"))["error"]["code"] == -32000


def test_cancel_model_wait_and_stream_then_continue(peers, tmp_path, monkeypatch):
    import fakes
    original = fakes.stream_events
    entered, release = threading.Event(), threading.Event()
    count = 0

    def streaming(resp):
        nonlocal count
        count += 1
        for event in original(resp):
            yield event
            if count == 1 and event["type"] == "response.output_text.delta":
                entered.set()
                release.wait(5)

    monkeypatch.setattr(fakes, "stream_events", streaming)
    srv = FakeResponses([[say("partial")], [say("complete")]])
    configure(srv)
    try:
        peer = peers()
        peer.initialize()
        sid = peer.new(tmp_path)
        rid = peer.prompt(sid, "stream")
        assert entered.wait(3)
        peer.until(lambda m: m.get("params", {}).get("update", {}).get("content", {}).get("text") == "partial")
        peer.send("session/cancel", {"sessionId": sid}, notification=True)
        assert peer.response(rid)["result"]["stopReason"] == "cancelled"
        release.set()
        assert peer.response(peer.prompt(sid, "again"))["result"]["stopReason"] == "end_turn"
    finally:
        release.set()
        srv.close()


def test_eof_during_a_command_stops_it(peers, tmp_path):
    srv = FakeResponses([[call("bash", 1, command="sleep 20; touch should-not-exist")]])
    configure(srv)
    try:
        peer = peers()
        peer.initialize()
        sid = peer.new(tmp_path)
        peer.prompt(sid, "wait")
        peer.until(lambda m: m.get("params", {}).get("update", {}).get("sessionUpdate") == "tool_call")
        peer.close()
        assert not (tmp_path / "should-not-exist").exists()
    finally:
        srv.close()


def test_two_prompts_run_concurrently_with_distinct_cwds_and_mcp(peers, tmp_path):
    from test_acp_mcp import http_server
    barrier = threading.Barrier(2)
    command = session.own_command() + ' mcp call host echo "{}"; pwd > cwd.txt'

    def first(_):
        barrier.wait(4)
        return [call("bash", 1, command=command)]

    left, right = FakeResponses([first, [say("left finished")]]), FakeResponses([first, [say("right finished")]])
    a, b = tmp_path / "left", tmp_path / "right"
    a.mkdir()
    b.mkdir()
    try:
        peer = peers()
        peer.initialize()
        with http_server("left-only") as (spec1, _, _, _), http_server("right-only") as (spec2, _, _, _):
            configure(left)
            sid1 = peer.new(a, [spec1])
            configure(right)
            sid2 = peer.new(b, [spec2])
            r1, r2 = peer.prompt(sid1, "left"), peer.prompt(sid2, "right")
            pending = {r1, r2}
            while pending:
                msg = peer.until(lambda m: m.get("id") in pending)
                assert msg["result"]["stopReason"] == "end_turn"
                pending.remove(msg["id"])
            for provider, word, folder in ((left, "left-only", a), (right, "right-only", b)):
                output = next(i["output"] for i in provider.requests[1]["input"]
                              if i.get("type") == "function_call_output")
                assert word in output
                assert (folder / "cwd.txt").read_text().strip() == str(folder)
            assert {m["params"]["sessionId"] for m in peer.seen if m.get("method") == "session/update"} == {sid1, sid2}
    finally:
        left.close()
        right.close()


def test_bad_json_notifications_and_large_frame(peers):
    peer = peers()
    peer.proc.stdin.write(b'{bad json}\n[]\n')
    peer.proc.stdin.flush()
    assert peer.until(lambda m: m.get("error", {}).get("code") == -32700)["id"] is None
    assert peer.until(lambda m: m.get("error", {}).get("code") == -32600)["id"] is None
    peer.initialize()
    peer.send("unknown/notification", notification=True)
    peer.send("session/cancel", {"sessionId": "not-found"}, notification=True)
    before = len(peer.seen)
    assert peer.response(peer.send("unknown/request"))["error"]["code"] == -32601
    assert len(peer.seen) == before + 1
    peer.proc.stdin.write(b" " * (16 * 1024 * 1024 + 1))
    peer.proc.stdin.flush()
    assert peer.until(lambda m: m.get("error", {}).get("code") == -32600)["id"] is None
    peer.close()


def test_cancel_while_waiting_for_model_response(peers, tmp_path):
    entered, release = threading.Event(), threading.Event()

    def wait(_):
        entered.set()
        release.wait(5)
        return [say("late")]

    srv = FakeResponses([wait, [say("continued")]])
    configure(srv)
    try:
        peer = peers()
        peer.initialize()
        sid = peer.new(tmp_path)
        rid = peer.prompt(sid, "wait for model")
        assert entered.wait(3)
        peer.send("session/cancel", {"sessionId": sid}, notification=True)
        assert peer.response(rid)["result"]["stopReason"] == "cancelled"
        release.set()
        assert peer.response(peer.prompt(sid, "continue"))["result"]["stopReason"] == "end_turn"
    finally:
        release.set()
        srv.close()


def test_a_client_that_does_not_read_stdout_cannot_hold_the_agent_open():
    env = {k: v for k, v in os.environ.items()
           if not any(s in k for s in ("TOKEN", "API_KEY", "SECRET", "FREEHAND_SESSION"))}
    proc = subprocess.Popen([sys.executable, "-m", "freehand", "acp"], env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        payload = b'{"jsonrpc":"2.0","id":1,"method":"unknown"}\n' * 2000
        try:
            proc.stdin.write(payload)
            proc.stdin.flush()
        except BrokenPipeError:
            pass
        assert proc.wait(8) == 0
        assert b"Traceback" not in proc.stderr.read()
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()


def test_a_prompt_another_process_took_first_is_reported_as_not_sent(tmp_path):
    import fcntl
    from freehand import acp, control
    srv = FakeResponses([[say("sent the second time")]])
    configure(srv)
    out = []
    server = acp.Server(out.append)

    def ask(rid, method, params):
        server.receive(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}).encode())
        deadline = time.monotonic() + 10
        while not any(m.get("id") == rid for m in out):
            assert time.monotonic() < deadline, "ACP response did not arrive"
            time.sleep(.01)
        return next(m for m in out if m.get("id") == rid)

    try:
        ask(1, "initialize", {"protocolVersion": 1, "clientCapabilities": {}})
        sid = ask(2, "session/new", {"cwd": str(tmp_path), "mcpServers": []})["result"]["sessionId"]
        ctl = server.sessions[sid].ctl
        work = ctl.work

        def taken_first(*args):
            # another Freehand process takes the session after send() found it free and before the turn locks it
            ctl.work = work
            with open(ctl.dir / ".state" / "session.lock", "a+") as elsewhere:
                fcntl.flock(elsewhere, fcntl.LOCK_EX | fcntl.LOCK_NB)
                work(*args)

        ctl.work = taken_first
        prompt = {"sessionId": sid, "prompt": [{"type": "text", "text": "never recorded"}]}
        error = ask(3, "session/prompt", prompt)["error"]
        assert error["code"] == -32003 and "not sent" in error["message"]
        assert not srv.requests
        assert [e for e in control.history(ctl.dir) if e["type"] == "user"] == []
        ctl.worker.join(5)
        assert ask(4, "session/prompt", prompt)["result"] == {"stopReason": "end_turn"}
        assert [e["text"] for e in control.history(ctl.dir) if e["type"] == "user"] == ["never recorded"]
    finally:
        server.close()
        srv.close()


def test_a_sender_waiting_for_room_is_released_when_the_client_stops_reading(monkeypatch):
    from freehand import acp
    read_end, write_end = os.pipe()                    # a client that never reads: the pipe fills, then nothing moves
    monkeypatch.setattr(sys, "stdout", os.fdopen(write_end, "w"))
    monkeypatch.setattr(acp.Stdio, "STALL_S", .3)
    wire = acp.Stdio()
    # far more than the pipe and the queue hold; in a thread, so that a sender left waiting fails the test, not hangs it
    sender = threading.Thread(target=lambda: [wire.send({"n": n, "text": "x" * 1000}) for n in range(1000)],
                              daemon=True)
    try:
        sender.start()
        sender.join(3)
        assert not sender.is_alive() and wire.stopped.is_set()
    finally:
        wire.done.set()
        wire.thread.join(2)
        os.close(read_end)
        sys.stdout.close()


@pytest.mark.parametrize("event", ["retry", "transport_fallback"])
def test_retry_notice_separates_repeated_partial_text_without_echoing_errors(tmp_path, event):
    from types import SimpleNamespace
    from freehand.acp import Conversation
    messages = []
    ctl = SimpleNamespace(dir=tmp_path, listeners=[])
    conv = Conversation(ctl, None, messages.append)
    conv.active = True
    conv.event({"type": "text", "delta": "partial"})
    conv.event({"type": event, "error": "private-provider-credential", "message": "private-provider-credential"})
    conv.event({"type": "text", "delta": "replacement"})
    text = "".join(m["params"]["update"]["content"]["text"] for m in messages)
    assert "retry" in text.lower() and "private-provider-credential" not in text
    assert text.startswith("partial") and text.endswith("replacement")


def config_by_id(options):
    return {opt["id"]: opt for opt in options}


def test_config_options_switch_model_and_effort_and_persist_without_changing_defaults(peers, tmp_path):
    srv = FakeResponses([[say("Beta")], [say("Toggle")]])
    conn = {"provider": "openai-responses", "api_base": srv.url, "api_key_env": "ACP_TEST_KEY",
            "model": "alpha", "reasoning_effort": "xhigh"}
    session.write_settings({**conn, "active_connection": "local", "session_titles": "off",
                            "connections": {"local": {"name": "Local", "config": conn,
                                                      "models": ["alpha", "beta", "toggle-m", "plain-m"]}}})
    (session.settings_path().parent / "models.json").write_text(json.dumps({
        "efforts": {"127.0.0.1": {"alpha": "low medium high xhigh max", "beta": "low medium high",
                                  "toggle-m": "none high", "plain-m": ""}}
    }))
    before = session.settings_path().read_bytes()
    try:
        peer = peers()
        peer.initialize()
        opened = peer.request("session/new", {"cwd": str(tmp_path), "mcpServers": []})
        sid = opened["sessionId"]
        opts = config_by_id(opened["configOptions"])
        assert opts["model"]["category"] == "model" and opts["model"]["currentValue"] == "alpha"
        assert [o["value"] for o in opts["model"]["options"]] == ["alpha", "beta", "toggle-m", "plain-m"]
        assert opts["reasoning_effort"]["category"] == "thought_level"
        assert opts["reasoning_effort"]["currentValue"] == "xhigh"

        switched = config_by_id(peer.request("session/set_config_option",
                                             {"sessionId": sid, "configId": "model", "value": "beta"})["configOptions"])
        assert switched["model"]["currentValue"] == "beta"
        assert switched["reasoning_effort"]["currentValue"] == "high"
        assert [o["value"] for o in switched["reasoning_effort"]["options"]] == ["low", "medium", "high"]

        low = config_by_id(peer.request("session/set_config_option",
                                        {"sessionId": sid, "configId": "reasoning_effort", "value": "low"})[
                               "configOptions"])
        assert low["reasoning_effort"]["currentValue"] == "low"
        assert peer.response(peer.prompt(sid, "hi"))["result"] == {"stopReason": "end_turn"}
        assert srv.requests[0]["model"] == "beta" and srv.requests[0]["reasoning"]["effort"] == "low"

        toggled = config_by_id(peer.request("session/set_config_option",
                                            {"sessionId": sid, "configId": "model", "value": "toggle-m"})[
                                   "configOptions"])
        assert toggled["reasoning_effort"]["options"] == [{"value": "none", "name": "off"},
                                                          {"value": "high", "name": "on"}]
        peer.request("session/set_config_option", {"sessionId": sid, "configId": "reasoning_effort", "value": "none"})
        assert peer.response(peer.prompt(sid, "off"))["result"] == {"stopReason": "end_turn"}
        assert srv.requests[1]["model"] == "toggle-m" and srv.requests[1]["reasoning"]["effort"] == "none"

        plain = config_by_id(peer.request("session/set_config_option",
                                          {"sessionId": sid, "configId": "model", "value": "plain-m"})["configOptions"])
        assert plain["model"]["currentValue"] == "plain-m" and "reasoning_effort" not in plain
        denied = peer.response(peer.send("session/set_config_option",
                                         {"sessionId": sid, "configId": "reasoning_effort", "value": "high"}))
        assert denied["error"]["code"] == -32602
        peer.close()

        resumed = peers()
        resumed.initialize()
        loaded = config_by_id(resumed.request("session/load",
                                              {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []})[
                                  "configOptions"])
        assert loaded["model"]["currentValue"] == "plain-m" and "reasoning_effort" not in loaded
        resumed.request("session/set_config_option", {"sessionId": sid, "configId": "model", "value": "beta"})
        resumed.request("session/set_config_option",
                        {"sessionId": sid, "configId": "reasoning_effort", "value": "medium"})
        resumed.close()

        again = peers()
        again.initialize()
        reloaded = config_by_id(again.request("session/load",
                                              {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []})[
                                    "configOptions"])
        assert reloaded["model"]["currentValue"] == "beta" and reloaded["reasoning_effort"]["currentValue"] == "medium"
        assert session.settings_path().read_bytes() == before
    finally:
        srv.close()


def test_load_persists_fitted_effort_and_open_session_pins_catalog(peers, tmp_path):
    srv = FakeResponses([[say("Pinned")], [say("Fitted")]])
    conn = {"provider": "openai-responses", "api_base": srv.url, "api_key_env": "ACP_TEST_KEY",
            "model": "beta", "reasoning_effort": "low"}
    session.write_settings({**conn, "active_connection": "local", "session_titles": "off",
                            "connections": {"local": {"name": "Local", "config": conn, "models": ["beta"]}}})
    before = session.settings_path().read_bytes()
    try:
        peer = peers()
        peer.initialize()
        opened = peer.request("session/new", {"cwd": str(tmp_path), "mcpServers": []})
        sid = opened["sessionId"]
        assert "xhigh" in [o["value"] for o in config_by_id(opened["configOptions"])["reasoning_effort"]["options"]]

        # Catalog narrows while the session stays open: every offered choice remains selectable and sent verbatim.
        (session.settings_path().parent / "models.json").write_text(json.dumps({
            "efforts": {"127.0.0.1": {"beta": "low medium high"}}
        }))
        picked = config_by_id(peer.request("session/set_config_option",
                                           {"sessionId": sid, "configId": "reasoning_effort", "value": "xhigh"})[
                                  "configOptions"])
        assert picked["reasoning_effort"]["currentValue"] == "xhigh"
        same = config_by_id(peer.request("session/set_config_option",
                                         {"sessionId": sid, "configId": "model", "value": "beta"})["configOptions"])
        assert same["reasoning_effort"]["currentValue"] == "xhigh"
        assert peer.response(peer.prompt(sid, "still xhigh"))["result"] == {"stopReason": "end_turn"}
        assert srv.requests[0]["reasoning"]["effort"] == "xhigh"
        peer.close()

        # On reload, the narrower catalog is fitted, persisted to the session, and used by the next prompt.
        resumed = peers()
        resumed.initialize()
        loaded = config_by_id(resumed.request("session/load",
                                              {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []})[
                                  "configOptions"])
        assert loaded["reasoning_effort"]["currentValue"] == "high"
        assert resumed.response(resumed.prompt(sid, "now fitted"))["result"] == {"stopReason": "end_turn"}
        assert srv.requests[1]["reasoning"]["effort"] == "high"
        resumed.close()

        again = peers()
        again.initialize()
        reloaded = config_by_id(again.request("session/load",
                                              {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []})[
                                    "configOptions"])
        assert reloaded["reasoning_effort"]["currentValue"] == "high"
        assert session.settings_path().read_bytes() == before
    finally:
        srv.close()


def test_set_config_option_detects_external_config_change_and_shared_lock(peers, tmp_path):
    from freehand import control
    srv = FakeResponses([[say("ok")]])
    conn = {"provider": "openai-responses", "api_base": srv.url, "api_key_env": "ACP_TEST_KEY",
            "model": "alpha", "reasoning_effort": "high"}
    session.write_settings({**conn, "active_connection": "local", "session_titles": "off",
                            "connections": {"local": {"name": "Local", "config": conn,
                                                      "models": ["alpha", "beta"]}}})
    try:
        peer = peers()
        peer.initialize()
        sid = peer.new(tmp_path)
        sdir = session.sessions_dir() / sid

        # Another Freehand process switches the session to beta behind ACP's back.
        other = control.Controller(sdir, tmp_path)
        try:
            other.configure("model", "beta", save_default=False)
        finally:
            other.closed = True
            other.suggestions.cancel()
        assert json.loads((sdir / "config.json").read_text())["model"] == "beta"

        stale = peer.response(peer.send("session/set_config_option",
                                        {"sessionId": sid, "configId": "model", "value": "alpha"}))
        assert stale["error"]["code"] == -32004
        assert json.loads((sdir / "config.json").read_text())["model"] == "beta"

        loaded = config_by_id(peer.request("session/load",
                                           {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []})["configOptions"])
        assert loaded["model"]["currentValue"] == "beta"
        switched = config_by_id(peer.request("session/set_config_option",
                                             {"sessionId": sid, "configId": "model", "value": "alpha"})[
                                    "configOptions"])
        assert switched["model"]["currentValue"] == "alpha"
        assert json.loads((sdir / "config.json").read_text())["model"] == "alpha"

        try:
            import fcntl
        except ImportError:
            fcntl = None
        if fcntl is not None:
            with open(sdir / ".state" / "session.lock", "a+") as f:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                try:
                    # Even a same-value set and a session/load must fail with ERR_BUSY while locked elsewhere.
                    locked = peer.response(peer.send("session/set_config_option",
                                                     {"sessionId": sid, "configId": "model", "value": "alpha"}))
                    assert locked["error"]["code"] == -32003
                    load_locked = peer.response(peer.send("session/load",
                                                          {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []}))
                    assert load_locked["error"]["code"] == -32003
                    # Web Controller.configure and CLI Session config writes share the same session lock.
                    from freehand import ui
                    from freehand.runtime.agent import Agent, SessionBusy
                    web_ctl = control.Controller(sdir, tmp_path)
                    try:
                        with pytest.raises(control.ControlError):
                            web_ctl.configure("model", "beta", save_default=False)
                    finally:
                        web_ctl.closed = True
                        web_ctl.suggestions.cancel()
                    cli_sess = ui.Interactive.__new__(ui.Interactive)
                    cli_sess.dir = sdir
                    cli_sess.agent = Agent(sdir)
                    with pytest.raises(SessionBusy):
                        cli_sess.set_session_config("model", "beta")
                finally:
                    fcntl.flock(f, fcntl.LOCK_UN)
    finally:
        srv.close()


def test_busy_load_preserves_unpaired_transcript_and_existing_acp_session(peers, tmp_path):
    try:
        import fcntl
    except ImportError:
        pytest.skip("session.lock requires fcntl")
    srv = FakeResponses([[say("Initial")], [say("Still alive")]])
    conn = {"provider": "openai-responses", "api_base": srv.url, "api_key_env": "ACP_TEST_KEY",
            "model": "alpha", "reasoning_effort": "high"}
    session.write_settings({**conn, "active_connection": "local", "session_titles": "off",
                            "connections": {"local": {"name": "Local", "config": conn,
                                                      "models": ["alpha", "beta"]}}})
    spec = {"name": "host", "command": sys.executable, "args": ["-c", "pass"], "env": []}
    try:
        peer = peers()
        peer.initialize()
        sid = peer.new(tmp_path, [spec])
        assert peer.response(peer.prompt(sid, "hi"))["result"] == {"stopReason": "end_turn"}
        sdir = session.sessions_dir() / sid
        tpath = sdir / "transcript.json"
        mpath = sdir / ".state" / "acp-mcp.json"
        original_transcript = tpath.read_bytes()
        original_mcp = mpath.read_bytes()

        # Simulate another process holding session.lock mid-tool-call (unpaired function_call on disk).
        in_flight = json.loads(original_transcript)
        in_flight["items"].append(call("bash", 99, command="echo running"))
        tpath.write_text(json.dumps(in_flight))
        locked_transcript = tpath.read_bytes()

        with open(sdir / ".state" / "session.lock", "a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                busy = peer.response(peer.send("session/load",
                                               {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []}))
                assert busy["error"]["code"] == -32003
                # Neither transcript repair nor MCP rebind may run while the session is locked.
                assert tpath.read_bytes() == locked_transcript
                assert mpath.read_bytes() == original_mcp
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

        # Restore transcript and confirm the existing ACP session was NOT closed by the rejected load.
        tpath.write_bytes(original_transcript)
        switched = config_by_id(peer.request("session/set_config_option",
                                             {"sessionId": sid, "configId": "model", "value": "beta"})[
                                    "configOptions"])
        assert switched["model"]["currentValue"] == "beta"
        assert peer.response(peer.prompt(sid, "still here"))["result"] == {"stopReason": "end_turn"}
        assert srv.requests[1]["model"] == "beta"
    finally:
        srv.close()


def test_second_acp_client_load_returns_busy_not_invalid_params(peers, tmp_path):
    pytest.importorskip("fcntl")
    srv = FakeResponses([[say("one")]])
    configure(srv)
    try:
        first, second = peers(), peers()
        first.initialize()
        second.initialize()
        sid = first.new(tmp_path)
        busy = second.response(second.send("session/load",
                                           {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []}))
        assert busy["error"]["code"] == -32003
        bad = second.response(second.send("session/new", {"cwd": str(tmp_path), "mcpServers": [{}]}))
        assert bad["error"]["code"] == -32602
    finally:
        srv.close()


def test_stale_web_and_cli_switches_sync_provider_and_preserve_tool_history(peers, tmp_path):
    from freehand import control, ui
    from freehand.runtime.agent import Agent
    gpt = FakeResponses([[call("bash", 1, command="printf keep-tool-output")], [say("Ran tool")]])
    gw = {"api_base": gpt.url + "/v1", "api_key_env": "ACP_TEST_KEY"}
    session.write_settings({
        "gateway": gw, "model": "gpt-6-astra", "reasoning_effort": "high", "session_titles": "off",
        "model_options": {"gpt-6-astra": {}, "claude-opus-5-5": {}, "gemini-4-carbon": {}, "gpt-z": {}},
    })
    try:
        peer = peers()
        peer.initialize()
        sid = peer.new(tmp_path)
        assert peer.response(peer.prompt(sid, "run tool"))["result"] == {"stopReason": "end_turn"}
        sdir = session.sessions_dir() / sid

        # Stale Web controller opened while session was still on GPT (openai-responses).
        stale_web = control.Controller(sdir, tmp_path)
        try:
            assert stale_web.agent.provider.name == "openai-responses"
            # ACP switches the session to Claude (anthropic) and converts transcript.json on disk.
            peer.request("session/set_config_option",
                         {"sessionId": sid, "configId": "model", "value": "claude-opus-5-5"})
            assert json.loads((sdir / "config.json").read_text())["provider"] == "anthropic"

            # Stale Web window switches to Gemini (openai-chat): must sync to anthropic first and keep tools.
            stale_web.configure("model", "gemini-4-carbon", save_default=False)
            cfg_disk = json.loads((sdir / "config.json").read_text())
            assert cfg_disk["model"] == "gemini-4-carbon" and cfg_disk["provider"] == "openai-chat"
            raw_chat = (sdir / "transcript.json").read_text()
            assert "call_bash_1" in raw_chat and "keep-tool-output" in raw_chat

            # Stale controller held openai-chat while ACP moves back to Claude, then stale switches to gpt-z.
            peer.request("session/load", {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []})
            peer.request("session/set_config_option",
                         {"sessionId": sid, "configId": "model", "value": "claude-opus-5-5"})
            stale_web.configure("model", "gpt-z", save_default=False)
            cfg_disk = json.loads((sdir / "config.json").read_text())
            assert cfg_disk["model"] == "gpt-z" and cfg_disk["provider"] == "openai-responses"
            raw_resp = (sdir / "transcript.json").read_text()
            assert "call_bash_1" in raw_resp and "keep-tool-output" in raw_resp
        finally:
            stale_web.closed = True
            stale_web.suggestions.cancel()

        # Stale CLI Interactive session opened on GPT while ACP switches to Claude, then CLI runs /model Gemini.
        from types import SimpleNamespace
        stale_cli = ui.Interactive.__new__(ui.Interactive)
        stale_cli.dir = sdir
        stale_cli.agent = Agent(sdir)
        stale_cli.agent.start()
        stale_cli.overrides = {}
        stale_cli.renderer = SimpleNamespace(server="")
        stale_cli.models = lambda: []
        stale_cli.say = lambda *_a, **_kw: None
        assert stale_cli.agent.provider.name == "openai-responses"
        peer.request("session/load", {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []})
        peer.request("session/set_config_option",
                     {"sessionId": sid, "configId": "model", "value": "claude-opus-5-5"})
        stale_cli.command("/model gemini-4-carbon")
        cfg_disk = json.loads((sdir / "config.json").read_text())
        assert cfg_disk["model"] == "gemini-4-carbon" and cfg_disk["provider"] == "openai-chat"
        raw_cli = (sdir / "transcript.json").read_text()
        assert "call_bash_1" in raw_cli and "keep-tool-output" in raw_cli
    finally:
        gpt.close()


def test_config_options_discover_models_without_blocking_cancel(peers, tmp_path):
    from fakes import send_json
    a_dir, b_dir = tmp_path / "a", tmp_path / "b"
    a_dir.mkdir()
    b_dir.mkdir()
    cmd = "printf started; sleep 20; touch should-not-exist"
    srv_a = FakeResponses([[call("bash", 1, command=cmd)]])
    srv_b = FakeResponses([[say("Discovered")]])
    models_entered, release_models, models_finished = threading.Event(), threading.Event(), threading.Event()
    cls = srv_b.httpd.RequestHandlerClass

    def do_GET(self):
        if self.path == "/models":
            models_entered.set()
            release_models.wait(5)
            models_finished.set()
            send_json(self, 200, {"data": [{"id": "svc-one"}, {"id": "svc-two"}]})
        else:
            send_json(self, 404, {"error": "not found"})

    cls.do_GET = do_GET
    try:
        peer = peers()
        peer.initialize()
        configure(srv_a)
        sid_a = peer.new(a_dir)
        rid_a = peer.prompt(sid_a, "wait")
        peer.until(lambda m: any(c.get("content", {}).get("text") == "started"
                                 for c in m.get("params", {}).get("update", {}).get("content", [])
                                 if isinstance(c, dict)))

        configure(srv_b)
        opened_b = peer.request("session/new", {"cwd": str(b_dir), "mcpServers": []})
        sid_b = opened_b["sessionId"]
        assert [o["value"] for o in config_by_id(opened_b["configOptions"])["model"]["options"]] == ["offline"]
        assert models_entered.wait(3)

        # While session B's /models discovery is still blocked, session A cancels without delay.
        peer.send("session/cancel", {"sessionId": sid_a}, notification=True)
        assert peer.response(rid_a)["result"] == {"stopReason": "cancelled"}
        assert not models_finished.is_set()
        assert not (a_dir / "should-not-exist").exists()

        release_models.set()
        update_msg = peer.until(lambda m: m.get("method") == "session/update"
                                and m["params"].get("sessionId") == sid_b
                                and m["params"]["update"].get("sessionUpdate") == "config_option_update")
        updated = config_by_id(update_msg["params"]["update"]["configOptions"])
        assert [o["value"] for o in updated["model"]["options"]] == ["offline", "svc-one", "svc-two"]

        peer.request("session/set_config_option", {"sessionId": sid_b, "configId": "model", "value": "svc-two"})
        assert peer.response(peer.prompt(sid_b, "go"))["result"] == {"stopReason": "end_turn"}
        assert srv_b.requests[0]["model"] == "svc-two"

        # A later session on the same service receives the cached list immediately in session/new.
        opened_c = peer.request("session/new", {"cwd": str(b_dir), "mcpServers": []})
        assert [o["value"] for o in config_by_id(opened_c["configOptions"])["model"]["options"]] == [
            "offline", "svc-one", "svc-two"]
    finally:
        release_models.set()
        srv_a.close()
        srv_b.close()


def test_discovery_update_serializes_with_set_reload_and_close(tmp_path):
    from freehand import acp
    session.write_settings({"api_base": "http://127.0.0.1:9", "provider": "openai-responses", "auth": "none",
                            "model": "alpha", "reasoning_effort": "high", "session_titles": "off"})
    messages = []
    lock = threading.Lock()

    def record(msg):
        with lock:
            messages.append(msg)

    server = acp.Server(record)
    try:
        server.receive(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                   "params": {"protocolVersion": 1, "clientCapabilities": {}}}).encode())
        server.receive(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "session/new",
                                   "params": {"cwd": str(tmp_path), "mcpServers": []}}).encode())
        sid = next(m for m in messages if m.get("id") == 2)["result"]["sessionId"]
        conv = server.sessions[sid]
        key = conv.discover_key
        assert key is not None

        # Race set_config_option against _apply_discovered: final configOptions seen by client must retain beta.
        barrier = threading.Barrier(2)

        def run_set():
            barrier.wait(3)
            server.receive(json.dumps({"jsonrpc": "2.0", "id": 3, "method": "session/set_config_option",
                                       "params": {"sessionId": sid, "configId": "reasoning_effort",
                                                  "value": "low"}}).encode())

        def run_discover():
            barrier.wait(3)
            server._apply_discovered(conv, key, ["alpha", "beta"])

        t1, t2 = threading.Thread(target=run_set), threading.Thread(target=run_discover)
        t1.start()
        t2.start()
        t1.join(5)
        t2.join(5)
        frames = [m["result"]["configOptions"] if m.get("id") == 3 else m["params"]["update"]["configOptions"]
                  for m in messages
                  if m.get("id") == 3 or (m.get("method") == "session/update"
                                          and m["params"]["update"].get("sessionUpdate") == "config_option_update")]
        assert len(frames) == 2
        assert [o["value"] for o in config_by_id(frames[-1])["model"]["options"]] == ["alpha", "beta"]
        assert config_by_id(frames[-1])["reasoning_effort"]["currentValue"] == "low"

        # After reload replaces the old conversation, stale discovery on the old object emits nothing.
        old_conv = server.sessions[sid]
        server.receive(json.dumps({"jsonrpc": "2.0", "id": 4, "method": "session/load",
                                   "params": {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []}}).encode())
        count_before = len(messages)
        server._apply_discovered(old_conv, key, ["alpha", "beta", "stale"])
        assert len(messages) == count_before

        # After close, late discovery emits nothing.
        live_conv = server.sessions[sid]
        server.close()
        count_after_close = len(messages)
        server._apply_discovered(live_conv, key, ["alpha", "beta", "after-close"])
        assert len(messages) == count_after_close
    finally:
        server.close()


def test_api_base_override_keeps_gateway_route_and_credentials(peers, tmp_path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from fake_providers import FakeAnthropic, text
    from fakes import SERVER_POLL_INTERVAL, send_json, send_sse, stream_events

    old_srv = FakeResponses([[say("wrong")]])
    old_anth = FakeAnthropic([[text("wrong claude")]])
    old_gets = []
    old_srv.httpd.RequestHandlerClass.do_GET = lambda self: (
        old_gets.append(self.path), send_json(self, 200, {"data": [{"id": "old-discovered"}]}))

    new_gets, new_posts = [], []

    class NewGatewayHandler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            new_gets.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
            if self.path == "/v1/models":
                send_json(self, 200, {"data": [{"id": "claude-opus-5-5"}, {"id": "gpt-6-astra"}]})
            else:
                send_json(self, 404, {"error": "not found"})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            new_posts.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
            if self.path.startswith("/v1/messages"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                events = [
                    ("message_start", {"type": "message_start", "message": {
                        "id": "m1", "type": "message", "role": "assistant", "model": body["model"], "content": [],
                        "stop_reason": None, "stop_sequence": None,
                        "usage": {"input_tokens": 50, "output_tokens": 1}}}),
                    ("content_block_start", {"type": "content_block_start", "index": 0,
                                             "content_block": {"type": "text", "text": ""}}),
                    ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                             "delta": {"type": "text_delta", "text": "Claude on new gw"}}),
                    ("content_block_stop", {"type": "content_block_stop", "index": 0}),
                    ("message_delta", {"type": "message_delta",
                                       "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                                       "usage": {"output_tokens": 10}}),
                    ("message_stop", {"type": "message_stop"}),
                ]
                for name, ev in events:
                    self.wfile.write(f"event: {name}\ndata: {json.dumps(ev)}\n\n".encode())
                self.wfile.flush()
            elif self.path == "/v1/responses":
                resp = {"id": "r1", "status": "completed", "model": body["model"],
                        "output": [{"type": "reasoning", "id": "rs1", "summary": [], "encrypted_content": "e1"},
                                   say("GPT on new gw")],
                        "usage": {"input_tokens": 50, "input_tokens_details": {"cached_tokens": 0},
                                  "output_tokens": 10, "output_tokens_details": {"reasoning_tokens": 0}}}
                send_sse(self, stream_events(resp))
            else:
                send_json(self, 404, {"error": "not found"})

    new_httpd = ThreadingHTTPServer(("127.0.0.1", 0), NewGatewayHandler)
    new_url = f"http://127.0.0.1:{new_httpd.server_address[1]}"
    threading.Thread(target=new_httpd.serve_forever, kwargs={"poll_interval": SERVER_POLL_INTERVAL},
                     daemon=True).start()

    # Gateway-only credentials (no top-level provider or api_key_env), plus a distinct OPENAI_API_KEY in env.
    gw = {"api_base": old_srv.url + "/v1", "api_key_env": "GW_KEY", "anthropic_api_base": old_anth.url}
    session.write_settings({"gateway": gw, "model": "claude-opus-5-5", "active_connection": "gw",
                            "session_titles": "off",
                            "connections": {"gw": {"name": "Old GW", "config": {"gateway": gw,
                                                                                "model": "claude-opus-5-5"},
                                                   "models": ["old-only"]}}})
    try:
        peer = peers("--api-base", new_url + "/v1",
                     extra_env={"GW_KEY": "right-gw-key", "OPENAI_API_KEY": "wrong-openai-key"})
        peer.initialize()
        opened = peer.request("session/new", {"cwd": str(tmp_path), "mcpServers": []})
        sid = opened["sessionId"]
        assert "old-only" not in [o["value"] for o in config_by_id(opened["configOptions"])["model"]["options"]]
        update_msg = peer.until(lambda m: m.get("method") == "session/update"
                                and m["params"].get("sessionId") == sid
                                and m["params"]["update"].get("sessionUpdate") == "config_option_update")
        opts = config_by_id(update_msg["params"]["update"]["configOptions"])
        assert [o["value"] for o in opts["model"]["options"]] == ["claude-opus-5-5", "gpt-6-astra"]

        assert peer.response(peer.prompt(sid, "hello claude"))["result"] == {"stopReason": "end_turn"}
        peer.request("session/set_config_option", {"sessionId": sid, "configId": "model", "value": "gpt-6-astra"})
        assert peer.response(peer.prompt(sid, "hello gpt"))["result"] == {"stopReason": "end_turn"}

        assert new_gets and new_gets[0][0] == "/v1/models"
        assert new_gets[0][1].get("authorization") == "Bearer right-gw-key"
        assert new_posts[0][0].startswith("/v1/messages")
        assert new_posts[0][1].get("x-api-key") == "right-gw-key"
        assert new_posts[1][0] == "/v1/responses"
        assert new_posts[1][1].get("authorization") == "Bearer right-gw-key"
        assert "wrong-openai-key" not in json.dumps(new_gets + new_posts)
        assert old_gets == [] and old_srv.requests == [] and old_anth.requests == []
    finally:
        new_httpd.shutdown()
        new_httpd.server_close()
        old_srv.close()
        old_anth.close()


def test_config_options_gateway_switches_all_three_apis_with_model_options(peers, tmp_path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from fake_providers import FakeAnthropic, text
    from fakes import SERVER_POLL_INTERVAL, send_sse, stream_events

    responses_reqs, chat_reqs = [], []

    class GatewayHandler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            if self.path == "/v1/responses":
                k = len(responses_reqs)
                responses_reqs.append(body)
                resp = {"id": f"r{k}", "status": "completed", "model": body["model"],
                        "output": [{"type": "reasoning", "id": f"rs{k}", "summary": [], "encrypted_content": f"e{k}"},
                                   say(f"GPT {k}")],
                        "usage": {"input_tokens": 100, "input_tokens_details": {"cached_tokens": 0},
                                  "output_tokens": 10, "output_tokens_details": {"reasoning_tokens": 0}}}
                send_sse(self, stream_events(resp))
            elif self.path == "/v1/chat/completions":
                chat_reqs.append(body)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunks = [
                    {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "Gemini middle"}}]},
                    {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                    {"choices": [], "model": body["model"],
                     "usage": {"prompt_tokens": 100, "completion_tokens": 10}},
                ]
                for c in chunks:
                    self.wfile.write(f"data: {json.dumps(c)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            else:
                self.send_response(404)
                self.end_headers()

    gw_httpd = ThreadingHTTPServer(("127.0.0.1", 0), GatewayHandler)
    gw_url = f"http://127.0.0.1:{gw_httpd.server_address[1]}"
    threading.Thread(target=gw_httpd.serve_forever, kwargs={"poll_interval": SERVER_POLL_INTERVAL},
                     daemon=True).start()
    claude = FakeAnthropic([[text("Claude middle")]])
    try:
        session.write_settings({
            "gateway": {"api_base": gw_url + "/v1", "api_key_env": "ACP_TEST_KEY", "anthropic_api_base": claude.url},
            "model": "gpt-6-astra", "reasoning_effort": "high", "session_titles": "off",
            "model_options": {
                "gpt-6-astra": {"max_output_tokens": 512, "reasoning_effort": "high"},
                "claude-opus-5-5": {"max_output_tokens": 768, "reasoning_effort": "low"},
                "gemini-4-carbon": {"max_output_tokens": 640, "reasoning_effort": "medium"},
            },
        })
        before = session.settings_path().read_bytes()
        peer = peers()
        peer.initialize()
        opened = peer.request("session/new", {"cwd": str(tmp_path), "mcpServers": []})
        sid = opened["sessionId"]
        assert [o["value"] for o in config_by_id(opened["configOptions"])["model"]["options"]] == [
            "gpt-6-astra", "claude-opus-5-5", "gemini-4-carbon"]

        assert peer.response(peer.prompt(sid, "one"))["result"] == {"stopReason": "end_turn"}
        assert responses_reqs[0]["model"] == "gpt-6-astra" and responses_reqs[0]["max_output_tokens"] == 512
        assert responses_reqs[0]["reasoning"]["effort"] == "high"

        switched = config_by_id(peer.request("session/set_config_option",
                                             {"sessionId": sid, "configId": "model", "value": "claude-opus-5-5"})[
                                    "configOptions"])
        assert switched["model"]["currentValue"] == "claude-opus-5-5"
        assert switched["reasoning_effort"]["currentValue"] == "low"
        assert peer.response(peer.prompt(sid, "two"))["result"] == {"stopReason": "end_turn"}
        assert claude.requests[0]["model"] == "claude-opus-5-5" and claude.requests[0]["max_tokens"] == 768
        assert claude.requests[0]["output_config"]["effort"] == "low"

        gemini = config_by_id(peer.request("session/set_config_option",
                                           {"sessionId": sid, "configId": "model", "value": "gemini-4-carbon"})[
                                  "configOptions"])
        assert gemini["model"]["currentValue"] == "gemini-4-carbon"
        assert gemini["reasoning_effort"]["currentValue"] == "medium"
        assert peer.response(peer.prompt(sid, "three"))["result"] == {"stopReason": "end_turn"}
        assert chat_reqs[0]["model"] == "gemini-4-carbon" and chat_reqs[0]["max_tokens"] == 640
        assert chat_reqs[0]["reasoning_effort"] == "medium"

        back = config_by_id(peer.request("session/set_config_option",
                                         {"sessionId": sid, "configId": "model", "value": "gpt-6-astra"})[
                                "configOptions"])
        assert back["model"]["currentValue"] == "gpt-6-astra" and back["reasoning_effort"]["currentValue"] == "high"
        assert peer.response(peer.prompt(sid, "four"))["result"] == {"stopReason": "end_turn"}
        assert responses_reqs[1]["model"] == "gpt-6-astra" and responses_reqs[1]["max_output_tokens"] == 512
        assert responses_reqs[1]["reasoning"]["effort"] == "high"
        peer.close()

        resumed = peers()
        resumed.initialize()
        loaded = config_by_id(resumed.request("session/load",
                                              {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []})[
                                  "configOptions"])
        assert loaded["model"]["currentValue"] == "gpt-6-astra"
        assert session.settings_path().read_bytes() == before
    finally:
        gw_httpd.shutdown()
        gw_httpd.server_close()
        claude.close()


def test_set_config_option_validation_busy_and_sanitized_errors(peers, tmp_path):
    import contextlib
    from types import SimpleNamespace
    from freehand import control
    from freehand.acp import Conversation, RpcError

    entered, release = threading.Event(), threading.Event()

    def wait(_):
        entered.set()
        release.wait(5)
        return [say("done")]

    srv = FakeResponses([wait])
    conn = {"provider": "openai-responses", "api_base": srv.url, "api_key_env": "ACP_TEST_KEY",
            "model": "alpha", "reasoning_effort": "high"}
    session.write_settings({**conn, "active_connection": "local", "session_titles": "off",
                            "connections": {"local": {"name": "Local", "config": conn,
                                                      "models": ["alpha", "beta"]}}})
    try:
        peer = peers()
        peer.initialize()
        sid = peer.new(tmp_path)
        for bad in ({"sessionId": "missing", "configId": "model", "value": "beta"},
                    {"sessionId": sid, "configId": "unknown", "value": "beta"},
                    {"sessionId": sid, "configId": "model", "value": "not-listed"},
                    {"sessionId": sid, "configId": "reasoning_effort", "value": "turbo"},
                    {"sessionId": sid, "configId": "model", "value": 123},
                    {"sessionId": sid, "configId": "model", "type": "boolean", "value": "beta"}):
            assert peer.response(peer.send("session/set_config_option", bad))["error"]["code"] == -32602

        rid = peer.prompt(sid, "hold")
        assert entered.wait(3)
        busy = peer.response(peer.send("session/set_config_option",
                                       {"sessionId": sid, "configId": "model", "value": "beta"}))
        assert busy["error"]["code"] == -32003
        busy_load = peer.response(peer.send("session/load",
                                            {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []}))
        assert busy_load["error"]["code"] == -32003
        release.set()
        assert peer.response(rid)["result"] == {"stopReason": "end_turn"}
        assert json.loads((session.sessions_dir() / sid / "config.json").read_text())["model"] == "alpha"
    finally:
        release.set()
        srv.close()

    # ControlError detail must never leak into the JSON-RPC error message.
    def fail_configure(*_a, **_kw):
        raise control.ControlError("https://secret-token@private.internal/v1 failed")

    fake_agent = SimpleNamespace(cfg={"model": "alpha", "reasoning_effort": "high"},
                                 _session_lock=contextlib.nullcontext, sync=lambda: False)
    fake_ctl = SimpleNamespace(dir=tmp_path, listeners=[], lock=threading.RLock(), busy=False,
                               agent=fake_agent, configure=fail_configure)
    (tmp_path / "config.json").write_text('{"model": "alpha"}')
    conv = Conversation(fake_ctl, None, lambda _m: None)
    conv.models = ["alpha", "beta"]
    conv.efforts = ["low", "high"]
    conv.snapshot_config()
    with pytest.raises(RpcError) as exc:
        conv.set_config_option("model", "beta", 99, lambda *_a: None)
    assert exc.value.code == -32004
    assert "secret-token" not in exc.value.message and "private.internal" not in exc.value.message


def test_stale_web_submit_and_cli_effort_follow_acp_model_switch(peers, tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setenv("ACP_TEST_KEY", "offline-test")
    from fake_providers import FakeAnthropic, text
    from freehand import control, ui
    from freehand.runtime.agent import Agent

    gpt = FakeResponses([[say("GPT turn 1")]])
    claude = FakeAnthropic([[text("Claude from stale web")]])
    gw = {"api_base": gpt.url + "/v1", "api_key_env": "ACP_TEST_KEY", "anthropic_api_base": claude.url}
    session.write_settings({
        "gateway": gw, "model": "gpt-6-astra", "reasoning_effort": "high", "session_titles": "off",
        "model_options": {"gpt-6-astra": {}, "claude-demo": {}},
    })
    (session.settings_path().parent / "models.json").write_text(json.dumps({
        "efforts": {"127.0.0.1": {"gpt-6-astra": "low medium high xhigh", "claude-demo": "low medium high"}}
    }))
    before = session.settings_path().read_bytes()
    try:
        peer = peers()
        peer.initialize()
        sid = peer.new(tmp_path)
        assert peer.response(peer.prompt(sid, "hello gpt"))["result"] == {"stopReason": "end_turn"}
        assert len(gpt.requests) == 1
        sdir = session.sessions_dir() / sid

        # Open stale Web controller and stale CLI Interactive session while session is still on GPT.
        stale_web = control.Controller(sdir, tmp_path)
        stale_cli = ui.Interactive.__new__(ui.Interactive)
        stale_cli.dir = sdir
        stale_cli.agent = Agent(sdir)
        stale_cli.agent.start()
        stale_cli.overrides = {}
        stale_cli.renderer = SimpleNamespace(server="")
        said = []
        stale_cli.say = lambda msg, style="": said.append((msg, style))
        try:
            assert stale_web.agent.provider.name == "openai-responses"
            assert stale_cli.agent.provider.name == "openai-responses"

            # ACP switches the session to claude-demo (Anthropic, max effort = high).
            peer.request("session/set_config_option",
                         {"sessionId": sid, "configId": "model", "value": "claude-demo"})

            # Stale CLI tries /effort xhigh (valid for GPT, unsupported for claude-demo): must reject & leave unchanged.
            stale_cli.command("/effort xhigh")
            assert json.loads((sdir / "config.json").read_text())["reasoning_effort"] == "high"
            assert session.settings_path().read_bytes() == before
            assert any("low, medium or high" in msg for msg, _ in said)

            # Stale Web window sends a message directly: must route to Claude and keep pure Anthropic transcript items.
            stale_web.send("follow up from web", [])
            stale_web.worker.join(10)
            assert len(gpt.requests) == 1 and len(claude.requests) == 1
            assert claude.requests[0]["model"] == "claude-demo"
            items = json.loads((sdir / "transcript.json").read_text())["items"]
            assert all(it.get("type") not in ("message", "reasoning", "function_call", "function_call_output")
                       for it in items)
            assert any("Claude from stale web" in json.dumps(it) for it in items)
        finally:
            stale_web.closed = True
            stale_web.suggestions.cancel()
    finally:
        gpt.close()
        claude.close()


def test_background_model_refresh_syncs_before_updating_context_window(peers, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from fake_providers import FakeAnthropic, text
    from freehand import ui
    from freehand.runtime import auth
    from freehand.runtime.agent import Agent

    monkeypatch.setenv("ACP_TEST_KEY", "offline-test")
    gpt = FakeResponses([[say("GPT turn 1")]])
    claude = FakeAnthropic([[text("Claude after refresh")]])
    gw = {"api_base": gpt.url + "/v1", "api_key_env": "ACP_TEST_KEY", "anthropic_api_base": claude.url}
    session.write_settings({
        "gateway": gw, "model": "gpt-6-astra", "reasoning_effort": "high", "session_titles": "off",
        "model_options": {"gpt-6-astra": {}, "claude-demo": {}},
    })
    (session.settings_path().parent / "models.json").write_text(json.dumps({
        "efforts": {"127.0.0.1": {"gpt-6-astra": "low medium high xhigh", "claude-demo": "low medium high"}},
        "models": {"gpt-6-astra": {"context_window": 128000}, "claude-demo": {"context_window": 180000}},
    }))
    try:
        peer = peers()
        peer.initialize()
        sid = peer.new(tmp_path)
        assert peer.response(peer.prompt(sid, "hello"))["result"] == {"stopReason": "end_turn"}
        sdir = session.sessions_dir() / sid

        stale_cli = ui.Interactive.__new__(ui.Interactive)
        stale_cli.dir = sdir
        stale_cli.agent = Agent(sdir)
        stale_cli.agent.start()
        stale_cli.overrides = {}
        stale_cli.renderer = SimpleNamespace(server="")
        said = []
        stale_cli.say = lambda msg, style="": said.append((msg, style))
        assert stale_cli.agent.provider.name == "openai-responses"

        # ACP switches to claude-demo while the old CLI's background model refresh finishes.
        peer.request("session/set_config_option",
                     {"sessionId": sid, "configId": "model", "value": "claude-demo"})
        done = threading.Event()
        monkeypatch.setattr(session, "models_stale", lambda: True)
        monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
        monkeypatch.setattr(auth.Store, "access_token", lambda self: "tok")
        monkeypatch.setattr(session, "refresh_models", lambda *_a, **_kw: [])
        monkeypatch.setattr(session, "context_window",
                            lambda model, **_kw: 256000 if model == "claude-demo" else 128000)
        # Simulate /resume switching stale_cli to session B while session A's refresh is in flight.
        sdir_b = session.create(tmp_path, interactive=True)
        before_b = (sdir_b / "config.json").read_bytes()
        in_refresh, allow_finish = threading.Event(), threading.Event()
        monkeypatch.setattr(session, "refresh_models",
                            lambda *_a, **_kw: (in_refresh.set(), allow_finish.wait(5), [])[-1])
        orig_update = stale_cli.update_session_config

        def track_update(changes, *, locked=False, agent=None):
            orig_update(changes, locked=locked, agent=agent)
            done.set()

        stale_cli.update_session_config = track_update
        agent_a = stale_cli.agent
        stale_cli.refresh_models_later()
        assert in_refresh.wait(5)
        stale_cli.dir = sdir_b
        stale_cli.agent = Agent(sdir_b)
        stale_cli.agent.start()
        allow_finish.set()
        assert done.wait(5)

        # Session B is untouched; session A received the synced Claude window.
        assert (sdir_b / "config.json").read_bytes() == before_b
        cfg_disk = json.loads((sdir / "config.json").read_text())
        assert cfg_disk["model"] == "claude-demo" and cfg_disk["provider"] == "anthropic"
        assert cfg_disk["context_window"] == 256000
        assert agent_a.cfg["model"] == "claude-demo" and agent_a.provider.name == "anthropic"

        # Explicit model_options context_window (64000) must not be overwritten by catalog refresh (256000).
        sdir_exp = session.create(tmp_path, interactive=True, overrides={"model": "claude-demo"})
        exp_cfg = json.loads((sdir_exp / "config.json").read_text())
        exp_cfg["model_options"] = {"claude-demo": {"context_window": 64000}}
        exp_cfg["context_window"] = 64000
        session._atomic_write_json(sdir_exp / "config.json", exp_cfg)
        exp_cli = ui.Interactive.__new__(ui.Interactive)
        exp_cli.dir = sdir_exp
        exp_cli.agent = Agent(sdir_exp)
        exp_cli.agent.start()
        spawned = []
        real_thread = threading.Thread

        def capture_thread(*args, **kwargs):
            t = real_thread(*args, **kwargs)
            spawned.append(t)
            return t

        monkeypatch.setattr(session, "refresh_models", lambda *_a, **_kw: [])
        monkeypatch.setattr(ui.threading, "Thread", capture_thread)
        exp_cli.refresh_models_later()
        assert len(spawned) == 1
        spawned[0].join(5)
        assert not spawned[0].is_alive()
        assert json.loads((sdir_exp / "config.json").read_text())["context_window"] == 64000

        stale_cli.dir = sdir
        stale_cli.agent = agent_a
        stale_cli.command("/effort xhigh")
        assert json.loads((sdir / "config.json").read_text())["reasoning_effort"] == "high"
        assert any("low, medium or high" in msg for msg, _ in said)

        status, _ = agent_a.submit("follow up after refresh")
        assert status == "replied" and len(gpt.requests) == 1 and len(claude.requests) == 1
    finally:
        gpt.close()
        claude.close()


def test_stale_shell_share_syncs_provider_and_respects_session_lock(peers, tmp_path):
    from freehand import control, ui
    from freehand.runtime.agent import Agent, SessionBusy

    gpt = FakeResponses([[say("GPT turn 1")]])
    gw = {"api_base": gpt.url + "/v1", "api_key_env": "ACP_TEST_KEY"}
    session.write_settings({
        "gateway": gw, "model": "gpt-6-astra", "reasoning_effort": "high", "session_titles": "off",
        "model_options": {"gpt-6-astra": {}, "claude-demo": {}},
    })
    try:
        peer = peers()
        peer.initialize()
        sid = peer.new(tmp_path)
        assert peer.response(peer.prompt(sid, "hello"))["result"] == {"stopReason": "end_turn"}
        sdir = session.sessions_dir() / sid

        stale_web = control.Controller(sdir, tmp_path)
        stale_cli = ui.Interactive.__new__(ui.Interactive)
        stale_cli.dir = sdir
        stale_cli.agent = Agent(sdir)
        stale_cli.agent.start()
        try:
            assert stale_web.agent.provider.name == "openai-responses"
            assert stale_cli.agent.provider.name == "openai-responses"

            # ACP switches the session to Claude (Anthropic format).
            peer.request("session/set_config_option",
                         {"sessionId": sid, "configId": "model", "value": "claude-demo"})

            # Both stale Web !command and stale CLI add_user_context must sync to Anthropic first.
            ev = stale_web.shell("printf shared-from-web", share=True)
            assert ev["shared"] is True
            stale_cli.agent.add_user_context("shared-from-cli")

            items = json.loads((sdir / "transcript.json").read_text())["items"]
            assert all(it.get("type") != "message" for it in items)
            assert all(not (isinstance(it.get("content"), list)
                            and any(isinstance(b, dict) and b.get("type") == "input_text" for b in it["content"]))
                       for it in items)
            raw = json.dumps(items)
            assert "shared-from-web" in raw and "shared-from-cli" in raw

            try:
                import fcntl
            except ImportError:
                fcntl = None
            if fcntl is not None:
                before_bytes = (sdir / "transcript.json").read_bytes()
                events = []
                stale_web.listeners.append(events.append)
                with open(sdir / ".state" / "session.lock", "a+") as f:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    try:
                        blocked_ev = stale_web.shell("printf blocked-web", share=True)
                        assert blocked_ev["shared"] is False and stale_web.elsewhere
                        with pytest.raises(SessionBusy):
                            stale_cli.agent.add_user_context("blocked-cli")
                        assert (sdir / "transcript.json").read_bytes() == before_bytes
                    finally:
                        fcntl.flock(f, fcntl.LOCK_UN)
                shell_ev = next(e for e in events if e.get("type") == "shell")
                assert shell_ev["shared"] is False
        finally:
            stale_web.closed = True
            stale_web.suggestions.cancel()
    finally:
        gpt.close()
