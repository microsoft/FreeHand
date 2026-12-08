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
    def __init__(self):
        env = {k: v for k, v in os.environ.items()
               if not any(s in k for s in ("TOKEN", "API_KEY", "SECRET", "FREEHAND_SESSION"))}
        env["ACP_TEST_KEY"] = "offline-test"
        self.proc = subprocess.Popen([sys.executable, "-m", "freehand", "acp"], env=env,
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

    def make():
        peer = Peer()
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
        assert "error" in busy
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
    assert resumed.request("session/load", {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []}) == {}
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
        assert error["code"] == -32000 and "not sent" in error["message"]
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


def _next_available_commands(peer, sid):
    msg = peer.until(lambda m: m.get("method") == "session/update"
                     and m["params"]["sessionId"] == sid
                     and m["params"]["update"]["sessionUpdate"] == "available_commands_update")
    return msg["params"]["update"]["availableCommands"]


def test_available_commands_update_order_and_schema_on_new_and_load(peers, tmp_path):
    srv = FakeResponses([[say("ok")]])
    configure(srv)
    try:
        peer = peers()
        peer.initialize()
        bad = peer.response(peer.send("session/new", {"cwd": ".", "mcpServers": []}))
        assert bad["error"]["code"] == -32602
        bad_load = peer.response(peer.send("session/load", {"sessionId": "missing", "cwd": str(tmp_path),
                                                            "mcpServers": []}))
        assert bad_load["error"]["code"] == -32602
        assert not updates(peer, "available_commands_update")

        new_rid = peer.send("session/new", {"cwd": str(tmp_path), "mcpServers": []})
        sid = peer.response(new_rid)["result"]["sessionId"]
        cmds = _next_available_commands(peer, sid)
        new_resp_i = next(i for i, m in enumerate(peer.seen) if m.get("id") == new_rid)
        new_cmd_i = next(i for i, m in enumerate(peer.seen)
                         if m.get("method") == "session/update"
                         and m["params"]["update"]["sessionUpdate"] == "available_commands_update")
        assert new_resp_i < new_cmd_i
        assert [c["name"] for c in cmds] == ["init", "review"]
        assert all(set(c) == {"name", "description"} for c in cmds)
        assert all(not c["name"].startswith(("/", "$")) for c in cmds)

        assert peer.response(peer.prompt(sid, "hello"))["result"]["stopReason"] == "end_turn"
        peer.close()

        resumed = peers()
        resumed.initialize()
        load_rid = resumed.send("session/load", {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []})
        assert resumed.response(load_rid)["result"] == {}
        loaded_cmds = _next_available_commands(resumed, sid)
        replay_indices = [i for i, m in enumerate(resumed.seen)
                          if m.get("method") == "session/update"
                          and m["params"]["update"]["sessionUpdate"] != "available_commands_update"]
        load_resp_i = next(i for i, m in enumerate(resumed.seen) if m.get("id") == load_rid)
        load_cmd_i = next(i for i, m in enumerate(resumed.seen)
                          if m.get("method") == "session/update"
                          and m["params"]["update"]["sessionUpdate"] == "available_commands_update")
        assert replay_indices and max(replay_indices) < load_resp_i < load_cmd_i
        assert loaded_cmds == cmds
    finally:
        srv.close()


def test_available_commands_and_expansion_respect_project_trust_boundary(peers, tmp_path):
    from freehand.runtime import auth
    (auth.home() / "commands").mkdir(parents=True)
    (auth.home() / "commands" / "user-cmd.md").write_text(
        "---\ndescription: user helper\n---\nUser helper: $ARGUMENTS\n")
    (auth.home() / "commands" / "shared.md").write_text(
        "---\ndescription: user shared\n---\nFrom user: $ARGUMENTS\n")
    (auth.home() / "skills" / "user-skill").mkdir(parents=True)
    (auth.home() / "skills" / "user-skill" / "SKILL.md").write_text(
        "---\nname: user-skill\ndescription: user skill desc\n---\nsteps\n")

    proj = tmp_path / "proj"
    (proj / ".freehand" / "commands").mkdir(parents=True)
    (proj / ".freehand" / "commands" / "proj-cmd.md").write_text(
        "---\ndescription: project helper\n---\nProject helper: $ARGUMENTS\n")
    (proj / ".freehand" / "commands" / "shared.md").write_text(
        "---\ndescription: project shared\n---\nFrom project: $ARGUMENTS\n")
    (proj / ".agents" / "skills" / "agent-skill").mkdir(parents=True)
    (proj / ".agents" / "skills" / "agent-skill" / "SKILL.md").write_text(
        "---\nname: agent-skill\ndescription: agents dir skill\n---\nsteps\n")
    (proj / ".freehand" / "skills" / "fh-skill").mkdir(parents=True)
    (proj / ".freehand" / "skills" / "fh-skill" / "SKILL.md").write_text(
        "---\nname: fh-skill\ndescription: freehand dir skill\n---\nsteps\n")
    (proj / ".freehand" / "skills" / "manual-only").mkdir(parents=True)
    (proj / ".freehand" / "skills" / "manual-only" / "SKILL.md").write_text(
        "---\nname: manual-only\ndescription: manual skill\ndisable-model-invocation: true\n---\nsteps\n")

    srv = FakeResponses([[say("ok")]] * 12)
    configure(srv)
    try:
        # Untrusted directory: opening ACP must not trust it, and project commands/skills stay hidden.
        peer = peers()
        peer.initialize()
        untrusted_sid = peer.new(proj)
        assert session.trust(proj) is None
        untrusted_cmds = {c["name"]: c["description"] for c in _next_available_commands(peer, untrusted_sid)}
        assert {"init", "review", "user-cmd", "user-skill", "shared"} == set(untrusted_cmds)
        assert untrusted_cmds["shared"] == "user shared"
        for hidden in ("proj-cmd", "agent-skill", "fh-skill", "manual-only"):
            assert hidden not in untrusted_cmds

        for text in ("/proj-cmd secret", "/agent-skill go", "/fh-skill go", "/shared x", "/user-skill y"):
            assert peer.response(peer.prompt(untrusted_sid, text))["result"]["stopReason"] == "end_turn"
        msgs = [i["content"][0]["text"] for i in srv.requests[4]["input"] if i.get("role") == "user"]
        assert msgs[0].endswith("\n\n/proj-cmd secret")
        assert msgs[1] == "/agent-skill go"
        assert msgs[2] == "/fh-skill go"
        assert msgs[3] == "From user: x"
        assert "user-skill/SKILL.md first and follow it.\n\ny" in msgs[4]

        # Trusting the folder later must not widen an already-untrusted session on session/load.
        session.set_trust(proj, True)
        peer.request("session/load", {"sessionId": untrusted_sid, "cwd": str(proj), "mcpServers": []})
        reloaded_untrusted = {c["name"] for c in _next_available_commands(peer, untrusted_sid)}
        assert reloaded_untrusted == {"init", "review", "user-cmd", "user-skill", "shared"}
        reply = peer.response(peer.prompt(untrusted_sid, "/proj-cmd still-blocked"))
        assert reply["result"]["stopReason"] == "end_turn"
        latest = [i["content"][0]["text"] for i in srv.requests[5]["input"] if i.get("role") == "user"][-1]
        assert latest.endswith("\n\n/proj-cmd still-blocked")

        # A new session opened after trusting the folder sees and expands project commands and skills.
        trusted_sid = peer.new(proj)
        trusted_cmds = {c["name"]: c["description"] for c in _next_available_commands(peer, trusted_sid)}
        assert {"init", "review", "user-cmd", "user-skill", "shared",
                "proj-cmd", "agent-skill", "fh-skill", "manual-only"} == set(trusted_cmds)
        assert trusted_cmds["shared"] == "project shared"

        for text in ("/proj-cmd alpha", "/agent-skill beta", "/fh-skill gamma", "/manual-only delta", "/shared eps"):
            assert peer.response(peer.prompt(trusted_sid, text))["result"]["stopReason"] == "end_turn"
        trusted_msgs = [i["content"][0]["text"] for i in srv.requests[10]["input"] if i.get("role") == "user"]
        assert trusted_msgs[0].endswith("\n\nProject helper: alpha")
        assert "manual-only" not in trusted_msgs[0].split("</context>")[0]
        assert "agent-skill/SKILL.md first and follow it.\n\nbeta" in trusted_msgs[1]
        assert "fh-skill/SKILL.md first and follow it.\n\ngamma" in trusted_msgs[2]
        assert "manual-only/SKILL.md first and follow it.\n\ndelta" in trusted_msgs[3]
        assert trusted_msgs[4] == "From project: eps"

        (auth.home() / "commands" / "added-later.md").write_text("---\ndescription: added\n---\nLater: $ARGUMENTS\n")
        peer.request("session/load", {"sessionId": trusted_sid, "cwd": str(proj), "mcpServers": []})
        reloaded_trusted = {c["name"] for c in _next_available_commands(peer, trusted_sid)}
        assert {"proj-cmd", "agent-skill", "fh-skill", "manual-only", "added-later"} <= reloaded_trusted
        reply = peer.response(peer.prompt(trusted_sid, "/proj-cmd after-load"))
        assert reply["result"]["stopReason"] == "end_turn"
        latest = [i["content"][0]["text"] for i in srv.requests[11]["input"] if i.get("role") == "user"][-1]
        assert latest.endswith("\n\nProject helper: after-load")
    finally:
        srv.close()


def test_prompt_command_expansion_edge_cases_and_multiblock_prompts(peers, tmp_path):
    from freehand.runtime import auth
    png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
    (auth.home() / "commands").mkdir(parents=True)
    (auth.home() / "commands" / "fix-issue.md").write_text(
        "---\ndescription: fix an issue\n---\nFix issue $ARGUMENTS, with a test.\n")
    (auth.home() / "commands" / "plain.md").write_text("Run checks carefully.\n")
    (auth.home() / "commands" / "blank.md").write_text("---\ndescription: empty body\n---\n")

    prompts = [
        [{"type": "text", "text": "/init focus on tests"}],
        [{"type": "text", "text": "/REVIEW only acp.py"}],
        [{"type": "text", "text": "/fix-issue\n42"}],
        [{"type": "text", "text": "/plain extra note"}],
        [{"type": "text", "text": "/blank"}],
        [{"type": "text", "text": "/unknown-cmd keep me"}],
        [{"type": "text", "text": "/etc/hosts"}],
        [{"type": "text", "text": "/init/README.md inspect"}],
        [{"type": "image", "mimeType": "image/png", "data": png},
         {"type": "text", "text": "/fix-issue 99"}],
        [{"type": "text", "text": "/fix-issue 100"},
         {"type": "image", "mimeType": "image/png", "data": png}],
        [{"type": "text", "text": "/fix-issue 7"},
         {"type": "resource", "resource": {"uri": "file:///demo.py", "text": "x = 1"}}],
        [{"type": "resource", "resource": {"uri": "file:///demo.py", "text": "x = 1"}},
         {"type": "text", "text": "/review"}],
        [{"type": "resource_link", "uri": "file:///x", "name": "/init foo"}],
        [{"type": "resource", "resource": {"uri": "/review bar", "text": "/init"}}],
        [{"type": "text", "text": "Explain this command:"},
         {"type": "text", "text": "/review"}],
        [{"type": "text", "text": "   "},
         {"type": "text", "text": "/plain"}],
    ]
    srv = FakeResponses([[say("ok")]] * len(prompts))
    configure(srv)
    try:
        peer = peers()
        peer.initialize()
        sid = peer.new(tmp_path)
        _next_available_commands(peer, sid)
        for blocks in prompts:
            reply = peer.request("session/prompt", {"sessionId": sid, "prompt": blocks})
            assert reply["stopReason"] == "end_turn"
    finally:
        srv.close()

    users = [i["content"] for i in srv.requests[-1]["input"] if i.get("role") == "user"]
    assert len(users) == len(prompts)
    assert "Look through this repository and write an AGENTS.md" in users[0][0]["text"]
    assert users[0][0]["text"].endswith("focus on tests")
    assert "Do not change any file.\n\nonly acp.py" in users[1][0]["text"]
    assert users[2][0]["text"] == "Fix issue 42, with a test."
    assert users[3][0]["text"] == "Run checks carefully.\n\nextra note"
    assert users[4][0]["text"] == "/blank"
    assert users[5][0]["text"] == "/unknown-cmd keep me"
    assert users[6][0]["text"] == "/etc/hosts"
    assert users[7][0]["text"] == "/init/README.md inspect"
    assert users[8][0]["text"] == "Fix issue 99, with a test."
    assert any(p["type"] == "input_image" for p in users[8])
    assert users[9][0]["text"] == "Fix issue 100, with a test."
    assert any(p["type"] == "input_image" for p in users[9])
    assert users[10][0]["text"] == "Fix issue 7, with a test.\n\nfile:///demo.py:\nx = 1"
    assert users[11][0]["text"].startswith("file:///demo.py:\nx = 1\n\nReview my uncommitted changes")
    assert users[12][0]["text"] == "/init foo: file:///x"
    assert users[13][0]["text"] == "/review bar:\n/init"
    assert users[14][0]["text"] == "Explain this command:\n\n/review"
    assert users[15][0]["text"] == "Run checks carefully."


def test_load_fails_closed_when_project_instructions_missing_null_or_config_invalid(peers, tmp_path):
    from freehand import acp
    proj = tmp_path / "proj"
    (proj / ".freehand" / "commands").mkdir(parents=True)
    (proj / "AGENTS.md").write_text("SECRET PROJECT INSTRUCTIONS\n")
    (proj / ".freehand" / "commands" / "secret-cmd.md").write_text(
        "---\ndescription: secret project command\n---\nLEAKED PROJECT BODY\n")
    (proj / ".agents" / "skills" / "secret-skill").mkdir(parents=True)
    (proj / ".agents" / "skills" / "secret-skill" / "SKILL.md").write_text(
        "---\nname: secret-skill\ndescription: secret skill desc\n---\nsteps\n")

    srv = FakeResponses([[say("ok")]] * 4)
    configure(srv)
    try:
        peer = peers()
        peer.initialize()

        # Case 1: config.json has project_instructions=false plus invalid progress_updates="off",
        # causing Agent.load_config() to reject config.json and fall back to DEFAULT_CONFIG.
        sid_bad = peer.new(proj)
        _next_available_commands(peer, sid_bad)
        cfg_bad = session.sessions_dir() / sid_bad / "config.json"
        data = json.loads(cfg_bad.read_text(encoding="utf-8"))
        data["project_instructions"] = False
        data["progress_updates"] = "off"
        cfg_bad.write_text(json.dumps(data), encoding="utf-8")
        peer.request("session/load", {"sessionId": sid_bad, "cwd": str(proj), "mcpServers": []})
        cmds = {c["name"] for c in _next_available_commands(peer, sid_bad)}
        assert "secret-cmd" not in cmds and "secret-skill" not in cmds

        # Case 2 & 3: fresh no-history sessions with project_instructions null or omitted.
        # Both command discovery/expansion AND the first model message's context_block must stay untrusted.
        first_messages = []
        for variant in ("null", "missing"):
            sid = peer.new(proj)
            _next_available_commands(peer, sid)
            cfg_path = session.sessions_dir() / sid / "config.json"
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            if variant == "null":
                data["project_instructions"] = None
            else:
                data.pop("project_instructions", None)
            cfg_path.write_text(json.dumps(data), encoding="utf-8")
            peer.request("session/load", {"sessionId": sid, "cwd": str(proj), "mcpServers": []})
            cmds = {c["name"] for c in _next_available_commands(peer, sid)}
            assert "secret-cmd" not in cmds and "secret-skill" not in cmds
            before = len(srv.requests)
            for text in ("/secret-cmd check", "/secret-skill check"):
                assert peer.response(peer.prompt(sid, text))["result"]["stopReason"] == "end_turn"
            first_msg = srv.requests[before]["input"][0]["content"][0]["text"]
            second_msg = [i["content"][0]["text"] for i in srv.requests[before + 1]["input"]
                          if i.get("role") == "user"][-1]
            first_messages.append((first_msg, second_msg))
        peer.close()

        for first_msg, second_msg in first_messages:
            assert "SECRET PROJECT INSTRUCTIONS" not in first_msg
            assert "secret-skill" not in first_msg
            assert "secret skill desc" not in first_msg
            assert "LEAKED PROJECT BODY" not in first_msg
            assert first_msg.endswith("\n\n/secret-cmd check")
            assert second_msg == "/secret-skill check"

        # Also verify in-process that a fresh session with rejected config stays untrusted in both ACP and Controller.
        messages = []
        server = acp.Server(messages.append)
        try:
            server.receive(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                       "params": {"protocolVersion": 1, "clientCapabilities": {}}}).encode())
            server.receive(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "session/load",
                                       "params": {"sessionId": sid_bad, "cwd": str(proj),
                                                  "mcpServers": []}}).encode())
            assert any(m.get("id") == 2 and m.get("result") == {} for m in messages)
            conv = server.sessions[sid_bad]
            assert conv.ctl.fresh is True
            assert conv.ctl.trusted() is False and conv.trusted() is False
            assert conv.expand_command("/secret-cmd arg") is None
            assert conv.expand_command("/secret-skill arg") is None
            ctx = session.context_block(proj, project=conv.ctl.trusted())
            assert "SECRET PROJECT INSTRUCTIONS" not in ctx and "secret-skill" not in ctx
        finally:
            server.close()
    finally:
        srv.close()


def test_command_discovery_failure_degrades_to_builtins_and_keeps_connection_alive(tmp_path, monkeypatch):
    from freehand import acp, usercommands
    srv = FakeResponses([[say("reviewed")]])
    configure(srv)
    monkeypatch.setenv("ACP_TEST_KEY", "offline-test")
    messages = []
    done = threading.Event()

    def write(msg):
        messages.append(msg)
        if msg.get("id") == 4:
            done.set()

    server = acp.Server(write)

    def boom(*_args, **_kwargs):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    try:
        server.receive(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                   "params": {"protocolVersion": 1, "clientCapabilities": {}}}).encode())
        monkeypatch.setattr(usercommands, "available", boom)
        server.receive(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "session/new",
                                   "params": {"cwd": str(tmp_path), "mcpServers": []}}).encode())
        responses = [m for m in messages if m.get("id") == 2]
        assert len(responses) == 1 and "result" in responses[0]
        sid = responses[0]["result"]["sessionId"]
        cmd_updates = [m for m in messages if m.get("method") == "session/update"
                       and m["params"]["sessionId"] == sid
                       and m["params"]["update"]["sessionUpdate"] == "available_commands_update"]
        assert len(cmd_updates) == 1
        assert [c["name"] for c in cmd_updates[0]["params"]["update"]["availableCommands"]] == ["init", "review"]
        assert messages.index(responses[0]) < messages.index(cmd_updates[0])

        # The next request on the same connection still succeeds, and degraded builtins still expand.
        server.receive(json.dumps({"jsonrpc": "2.0", "id": 3, "method": "session/load",
                                   "params": {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []}}).encode())
        load_responses = [m for m in messages if m.get("id") == 3]
        assert len(load_responses) == 1 and load_responses[0]["result"] == {}
        assert sum(1 for m in messages if m.get("method") == "session/update"
                   and m["params"]["update"]["sessionUpdate"] == "available_commands_update") == 2

        server.receive(json.dumps({"jsonrpc": "2.0", "id": 4, "method": "session/prompt",
                                   "params": {"sessionId": sid,
                                              "prompt": [{"type": "text", "text": "/review focus on acp"}]}}).encode())
        assert done.wait(10)
        prompt_resp = next(m for m in messages if m.get("id") == 4)
        assert prompt_resp["result"] == {"stopReason": "end_turn"}
        sent = srv.requests[0]["input"][0]["content"][0]["text"]
        assert "Do not change any file.\n\nfocus on acp" in sent
    finally:
        server.close()
        srv.close()


def test_acp_rejects_oversized_command_file_and_argument_amplification(peers, tmp_path):
    from freehand.runtime import auth
    commands = auth.home() / "commands"
    commands.mkdir(parents=True)
    (commands / "huge.md").write_text("---\ndescription: too large\n---\n" + ("a" * 1_000_050))
    (commands / "amplify.md").write_text("---\ndescription: repeats args\n---\n" + ("$ARGUMENTS\n" * 10_000))
    srv = FakeResponses([[say("still alive")]])
    configure(srv)
    try:
        peer = peers()
        peer.initialize()
        sid = peer.new(tmp_path)
        cmds = {c["name"] for c in _next_available_commands(peer, sid)}
        assert {"huge", "amplify"} <= cmds

        huge_reply = peer.response(peer.prompt(sid, "/huge"))
        assert huge_reply["error"]["code"] == -32602

        amp_reply = peer.response(peer.prompt(sid, "/amplify " + ("x" * 2000)))
        assert amp_reply["error"]["code"] == -32602

        # Neither rejected prompt started a turn or left the session stuck busy.
        assert len(srv.requests) == 0
        assert peer.response(peer.prompt(sid, "normal prompt"))["result"]["stopReason"] == "end_turn"
        assert len(srv.requests) == 1
    finally:
        srv.close()


def test_acp_new_session_does_not_block_on_command_or_skill_fifo(peers, tmp_path):
    if not hasattr(os, "mkfifo"):
        pytest.skip("FIFOs not supported on this platform")
    proj = tmp_path / "proj"
    (proj / ".freehand" / "commands").mkdir(parents=True)
    os.mkfifo(proj / ".freehand" / "commands" / "pipe-cmd.md")
    (proj / ".agents" / "skills" / "pipe-skill").mkdir(parents=True)
    os.mkfifo(proj / ".agents" / "skills" / "pipe-skill" / "SKILL.md")
    session.set_trust(proj, True)
    peer = peers()
    peer.initialize()
    sid = peer.new(proj)
    cmds = {c["name"] for c in _next_available_commands(peer, sid)}
    assert cmds == {"init", "review"}


def test_unreadable_skill_dir_still_allows_first_review_prompt(tmp_path, monkeypatch):
    from pathlib import Path
    from freehand import acp
    srv = FakeResponses([[say("ok")]])
    configure(srv)
    monkeypatch.setenv("ACP_TEST_KEY", "offline-test")
    blocked = session.auth.home() / "skills"
    blocked.mkdir(parents=True)
    orig_glob = Path.glob

    def failing_glob(self, pattern, *args, **kwargs):
        if self == blocked:
            raise PermissionError("denied")
        return orig_glob(self, pattern, *args, **kwargs)

    monkeypatch.setattr(Path, "glob", failing_glob)
    messages = []
    done = threading.Event()

    def write(msg):
        messages.append(msg)
        if msg.get("id") == 3:
            done.set()

    server = acp.Server(write)
    try:
        server.receive(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                   "params": {"protocolVersion": 1, "clientCapabilities": {}}}).encode())
        server.receive(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "session/new",
                                   "params": {"cwd": str(tmp_path), "mcpServers": []}}).encode())
        sid = next(m["result"]["sessionId"] for m in messages if m.get("id") == 2)
        cmds = next(m["params"]["update"]["availableCommands"] for m in messages
                    if m.get("method") == "session/update"
                    and m["params"]["update"]["sessionUpdate"] == "available_commands_update")
        assert [c["name"] for c in cmds] == ["init", "review"]
        server.receive(json.dumps({"jsonrpc": "2.0", "id": 3, "method": "session/prompt",
                                   "params": {"sessionId": sid,
                                              "prompt": [{"type": "text", "text": "/review first turn"}]}}).encode())
        assert done.wait(10)
        assert next(m for m in messages if m.get("id") == 3)["result"] == {"stopReason": "end_turn"}
        assert "Do not change any file.\n\nfirst turn" in srv.requests[0]["input"][0]["content"][0]["text"]
    finally:
        server.close()
        srv.close()
