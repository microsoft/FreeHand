"""ACP is tested through its real stdio entry point, with offline providers and MCP servers."""
from __future__ import annotations

import base64
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from fakes import FakeResponses, call, say
from freehand import export, session
from freehand.runtime.agent import Agent

pytestmark = pytest.mark.skipif(os.name == "nt", reason="ACP is not available on Windows yet")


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


def test_load_replays_original_images_with_each_message(peers, tmp_path):
    d = session.create(tmp_path, interactive=True)
    agent = Agent(d)
    images = [b"\x89PNG\r\n\x1a\n" + bytes([i]) * 32 for i in range(4)]
    for data in images:
        export.store_image(d, data)
    (d / "images" / "0001.png").unlink()
    agent.journal("user", text="First", images=2, ts=1)
    agent.journal("user", text="Discarded", images=1, ts=1)
    agent.journal("rewind", users=1)
    agent.journal("user", text="Replacement", images=1, ts=1)

    peer = peers()
    peer.initialize()
    peer.request("session/load", {"sessionId": d.name, "cwd": str(tmp_path), "mcpServers": []})
    chunks = [u["content"] for u in updates(peer, "user_message_chunk")]
    assert [c["text"] if c["type"] == "text" else base64.b64decode(c["data"]) for c in chunks] == [
        "First", images[1], "Replacement", images[3]]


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


def _set_wsl_env(monkeypatch, tmp_path, *, platform="linux", distro=None, interop=None, proc_version=None):
    from freehand import acp
    monkeypatch.setattr(acp.sys, "platform", platform)
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    monkeypatch.delenv("WSL_INTEROP", raising=False)
    if distro is not None:
        monkeypatch.setenv("WSL_DISTRO_NAME", distro)
    if interop is not None:
        monkeypatch.setenv("WSL_INTEROP", interop)
    fake_proc = tmp_path / "proc_version"
    if proc_version is not None:
        fake_proc.write_text(proc_version, encoding="utf-8")
    elif fake_proc.exists():
        fake_proc.unlink()
    monkeypatch.setattr(acp, "_PROC_VERSION", fake_proc)


def test_in_wsl_detection(tmp_path, monkeypatch):
    from freehand import acp
    _set_wsl_env(monkeypatch, tmp_path, platform="darwin", distro="Ubuntu", proc_version="microsoft")
    assert not acp.in_wsl()
    _set_wsl_env(monkeypatch, tmp_path, platform="win32", distro="Ubuntu", proc_version="microsoft")
    assert not acp.in_wsl()
    _set_wsl_env(monkeypatch, tmp_path, platform="linux", proc_version="Linux version 6.8.0-generic")
    assert not acp.in_wsl()
    _set_wsl_env(monkeypatch, tmp_path, platform="linux", proc_version=None)
    assert not acp.in_wsl()
    _set_wsl_env(monkeypatch, tmp_path, platform="linux", distro="Ubuntu", proc_version="Linux version 6.8.0")
    assert acp.in_wsl()
    _set_wsl_env(monkeypatch, tmp_path, platform="linux", interop="/run/WSL/1_interop", proc_version="Linux 6.8")
    assert acp.in_wsl()
    _set_wsl_env(monkeypatch, tmp_path, platform="linux", proc_version="Linux 5.15.153.1-microsoft-standard-WSL2")
    assert acp.in_wsl()
    _set_wsl_env(monkeypatch, tmp_path, platform="linux", proc_version="Linux version 4.4.0-19041-Microsoft")
    assert acp.in_wsl()


@pytest.mark.parametrize("platform", ["darwin", "win32", "linux"])
def test_wsl_path_translation_outside_wsl_is_noop(tmp_path, monkeypatch, platform):
    from freehand import acp
    _set_wsl_env(monkeypatch, tmp_path, platform=platform, proc_version="Linux version 6.8.0-generic")
    real_run = subprocess.run

    def guard(args, **kwargs):
        if args and args[0] == "wslpath":
            pytest.fail("wslpath must never run outside WSL")
        return real_run(args, **kwargs)

    monkeypatch.setattr(acp.subprocess, "run", guard)
    samples = [
        r"D:\work\app",
        "D:/work/app",
        "file:///C:/Windows",
        "file://wsl.localhost/Ubuntu/tmp",
        r"\\wsl.localhost\Ubuntu\tmp",
        r"\\wsl$\Ubuntu\tmp",
        "//wsl.localhost/Ubuntu/tmp",
    ]
    for sample in samples:
        assert acp.translate_wsl_path(sample) == sample
        assert acp.translate_wsl_uri(sample) == sample

    if platform != "win32":
        out = []
        server = acp.Server(out.append)
        try:
            server.receive(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                       "params": {"protocolVersion": 1}}).encode())
            rel = str(tmp_path.resolve()).lstrip("/").replace("/", "\\")
            for rid, bad_cwd in enumerate((r"D:\work\app", f"\\\\wsl.localhost\\Ubuntu\\{rel}"), start=2):
                server.receive(json.dumps({"jsonrpc": "2.0", "id": rid, "method": "session/new",
                                           "params": {"cwd": bad_cwd, "mcpServers": []}}).encode())
                reply = next(m for m in out if m.get("id") == rid)
                assert reply["error"]["code"] == -32602
        finally:
            server.close()


def test_wsl_drive_paths_file_uris_and_fallback(tmp_path, monkeypatch):
    from freehand import acp
    _set_wsl_env(monkeypatch, tmp_path, platform="linux", distro="Ubuntu")
    calls = []
    real_run = subprocess.run

    def missing_wslpath(args, **kwargs):
        if not args or args[0] != "wslpath":
            return real_run(args, **kwargs)
        assert args[:2] == ["wslpath", "-u"] and len(args) == 3
        calls.append(args[2])
        raise FileNotFoundError("wslpath")

    monkeypatch.setattr(acp.subprocess, "run", missing_wslpath)
    cases = [
        (r"D:\work\app", "/mnt/d/work/app"),
        ("D:/work/app", "/mnt/d/work/app"),
        ("d:\\work\\app\\", "/mnt/d/work/app"),
        ("D:\\", "/mnt/d"),
        ("D:/", "/mnt/d"),
        (r"C:\Windows", "/mnt/c/Windows"),
        (r"C:\Users\My Name\repo", "/mnt/c/Users/My Name/repo"),
        (r"C:\Users\Иван\проект", "/mnt/c/Users/Иван/проект"),
        (r"\\?\D:\work\app", "/mnt/d/work/app"),
        ("file:///D:/work/app", "/mnt/d/work/app"),
        ("file:///D%3A/work/app", "/mnt/d/work/app"),
        ("file:///C:/Users/My%20Name/%D0%9F%D1%80%D0%BE%D0%B5%D0%BA%D1%82", "/mnt/c/Users/My Name/Проект"),
        ("file://localhost/D:/work/app", "/mnt/d/work/app"),
        ("file:/D:/work/app", "/mnt/d/work/app"),
        ("file:///D:/", "/mnt/d"),
        ("file:///D:", "/mnt/d"),
    ]
    for raw, expected in cases:
        assert acp.translate_wsl_path(raw) == expected
        assert acp.translate_wsl_uri(raw) == expected
    assert r"D:\work\app" in calls and r"C:\Users\My Name\repo" in calls

    # POSIX paths, POSIX file URIs, HTTP URLs, and malformed inputs stay untouched without invoking wslpath.
    calls.clear()
    untouched = [
        "/mnt/d/work/app",
        "/home/me/app",
        "file:///reference.md",
        "https://example.com/D:/work/app",
        r"D:relative\path",
        "file:///C:/bad%00dir",
        "file:///C:/bad%FFdir",
        "file://[::1/bad",
    ]
    for raw in untouched:
        assert acp.translate_wsl_path(raw) == raw
        assert acp.translate_wsl_uri(raw) == raw
    assert calls == []

    # Query/fragment on file: URIs are rejected for cwd translation but preserved for prompt resource URIs.
    assert acp.translate_wsl_path("file:///D:/work/app/foo.py#L10-L20") == "file:///D:/work/app/foo.py#L10-L20"
    assert acp.translate_wsl_path("file:///D:/work/app?x=1") == "file:///D:/work/app?x=1"
    assert acp.translate_wsl_uri("file:///D:/work/app/foo.py#L10-L20") == "/mnt/d/work/app/foo.py#L10-L20"

    # Non-zero exit or timeout from wslpath also falls back cleanly for drive paths.
    for outcome in ("exit", "timeout"):
        def failing_wslpath(args, **kwargs):
            if not args or args[0] != "wslpath":
                return real_run(args, **kwargs)
            if outcome == "timeout":
                raise subprocess.TimeoutExpired(args, kwargs["timeout"])
            return subprocess.CompletedProcess(args, 1, "", "wslpath: failed\n")

        monkeypatch.setattr(acp.subprocess, "run", failing_wslpath)
        assert acp.translate_wsl_path(r"D:\work\app") == "/mnt/d/work/app"


def test_wsl_custom_automount_via_wslpath(tmp_path, monkeypatch):
    from freehand import acp
    _set_wsl_env(monkeypatch, tmp_path, platform="linux", distro="Ubuntu")
    calls = []
    real_run = subprocess.run

    def custom_wslpath(args, **kwargs):
        if not args or args[0] != "wslpath":
            return real_run(args, **kwargs)
        assert args[:2] == ["wslpath", "-u"] and len(args) == 3
        calls.append(args[2])
        win = args[2]
        drive = win[0].lower()
        rest = win[2:].replace("\\", "/").strip("/")
        out = f"/win/{drive}/{rest}" if rest else f"/win/{drive}/"
        return subprocess.CompletedProcess(args, 0, out + "\n", "")

    monkeypatch.setattr(acp.subprocess, "run", custom_wslpath)
    assert acp.translate_wsl_path(r"D:\work\app") == "/win/d/work/app"
    assert acp.translate_wsl_path("D:/work/app") == "/win/d/work/app"
    assert acp.translate_wsl_path("file:///D:/work/My%20App") == "/win/d/work/My App"
    assert acp.translate_wsl_path("D:\\") == "/win/d"
    assert calls == [r"D:\work\app", r"D:\work\app", r"D:\work\My App", "D:\\"]

    # Corrupt wslpath output falls back instead of accepting a relative or NUL-bearing path.
    for bad_out in ("", "relative/path", "/win/d\x00bad", "/win/d\nextra"):
        def corrupt(args, **kwargs):
            if not args or args[0] != "wslpath":
                return real_run(args, **kwargs)
            return subprocess.CompletedProcess(args, 0, bad_out + "\n", "")

        monkeypatch.setattr(acp.subprocess, "run", corrupt)
        assert acp.translate_wsl_path(r"D:\work\app") == "/mnt/d/work/app"


def test_wsl_unc_paths_and_distro_matching(tmp_path, monkeypatch):
    from freehand import acp
    _set_wsl_env(monkeypatch, tmp_path, platform="linux", distro="Ubuntu")
    real_run = subprocess.run

    def reject_wslpath(args, **kwargs):
        if not args or args[0] != "wslpath":
            return real_run(args, **kwargs)
        return subprocess.CompletedProcess(args, 1, "", "not representable\n")

    monkeypatch.setattr(acp.subprocess, "run", reject_wslpath)
    same_distro = [
        (r"\\wsl.localhost\Ubuntu\home\me\app", "/home/me/app"),
        (r"\\wsl$\Ubuntu\home\me\app", "/home/me/app"),
        ("\\\\WSL.LOCALHOST\\ubuntu\\home\\My User\\Проект\\", "/home/My User/Проект"),
        ("//wsl.localhost/Ubuntu/home/me/app", "/home/me/app"),
        ("//wsl$/Ubuntu/home/me/app", "/home/me/app"),
        (r"\\?\UNC\wsl.localhost\Ubuntu\home\me\app", "/home/me/app"),
        (r"\\wsl.localhost\Ubuntu", "/"),
        ("\\\\wsl.localhost\\Ubuntu\\", "/"),
        ("file://wsl.localhost/Ubuntu/home/me/foo.py", "/home/me/foo.py"),
        ("file://wsl$/Ubuntu/home/me/foo.py", "/home/me/foo.py"),
        ("file://wsl%24/Ubuntu/home/My%20User/foo.py", "/home/My User/foo.py"),
        ("file:////wsl.localhost/Ubuntu/home/me/foo.py", "/home/me/foo.py"),
    ]
    for raw, expected in same_distro:
        assert acp.translate_wsl_path(raw) == expected
        assert acp.translate_wsl_uri(raw) == expected

    # Another distro, device paths, and malformed authorities must not be rewritten to the current distro's root.
    for other in (r"\\wsl.localhost\Debian\home\me\app", "file://wsl.localhost/Debian/home/me/app",
                  r"\\wsl.localhost\..\etc", "\\\\wsl.localhost\\", r"\\.\pipe\demo", r"\\?\Volume{1}\work",
                  "file://user@wsl.localhost/Ubuntu/tmp", "file://wsl.localhost:8080/Ubuntu/tmp"):
        assert acp.translate_wsl_path(other) == other

    # When wslpath resolves another distro or SMB share, its path is used.
    def accept_other(args, **kwargs):
        if not args or args[0] != "wslpath":
            return real_run(args, **kwargs)
        return subprocess.CompletedProcess(args, 0, "/mnt/wsl/Debian/home/me/app\n", "")

    monkeypatch.setattr(acp.subprocess, "run", accept_other)
    assert acp.translate_wsl_path(r"\\wsl.localhost\Debian\home\me\app") == "/mnt/wsl/Debian/home/me/app"

    # Without WSL_DISTRO_NAME: trust wslpath result/rejection, fall back only if wslpath is absent.
    _set_wsl_env(monkeypatch, tmp_path, platform="linux", interop="/run/WSL/1_interop")
    monkeypatch.setattr(acp.subprocess, "run", accept_other)
    assert acp.translate_wsl_path(r"\\wsl.localhost\Debian\home\me\app") == "/mnt/wsl/Debian/home/me/app"
    monkeypatch.setattr(acp.subprocess, "run", reject_wslpath)
    assert acp.translate_wsl_path(r"\\wsl.localhost\Other\tmp") == r"\\wsl.localhost\Other\tmp"

    def absent_wslpath(args, **kwargs):
        if not args or args[0] != "wslpath":
            return real_run(args, **kwargs)
        raise FileNotFoundError("wslpath")

    monkeypatch.setattr(acp.subprocess, "run", absent_wslpath)
    assert acp.translate_wsl_path(r"\\wsl.localhost\Ubuntu\home\me\app") == "/home/me/app"


def test_wsl_session_new_load_and_prompt_resources(tmp_path, monkeypatch):
    import base64
    from urllib.parse import quote
    from freehand import acp
    _set_wsl_env(monkeypatch, tmp_path, platform="linux", distro="Ubuntu")

    repo = (tmp_path / "My Repo" / "Проект").resolve()
    repo.mkdir(parents=True)
    other = (tmp_path / "Other").resolve()
    other.mkdir()
    missing = tmp_path / "missing-dir"
    repo_rel = str(repo).lstrip("/")
    repo_rel_win = repo_rel.replace("/", "\\")
    repo_rel_url = quote(repo_rel, safe="/")

    mapping = {
        r"D:\My Repo\Проект": str(repo),
        r"D:\Other": str(other),
        r"D:\Missing": str(missing),
        r"D:\work\app\foo.py": "/custom/d/work/app/foo.py",
        r"C:\Users\My Name\note.md": "/mnt/c/Users/My Name/note.md",
    }
    real_run = subprocess.run

    def fake_wslpath(args, **kwargs):
        if not args or args[0] != "wslpath":
            return real_run(args, **kwargs)
        assert args[:2] == ["wslpath", "-u"] and len(args) == 3
        if args[2] in mapping:
            return subprocess.CompletedProcess(args, 0, mapping[args[2]] + "\n", "")
        return subprocess.CompletedProcess(args, 1, "", "not found\n")

    monkeypatch.setattr(acp.subprocess, "run", fake_wslpath)
    srv = FakeResponses([[say("ok")], [say("fallback ok")]])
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
        assert "result" in ask(1, "initialize", {"protocolVersion": 1, "clientCapabilities": {}})
        # session/new accepts Windows drive path with spaces & Cyrillic and passes the WSL cwd to session MCP.
        mcp_spec = {"name": "demo", "command": sys.executable, "args": ["-c", "pass"], "env": []}
        new_reply = ask(2, "session/new", {"cwd": r"D:\My Repo\Проект", "mcpServers": [mcp_spec]})
        assert "result" in new_reply, new_reply
        sid = new_reply["result"]["sessionId"]
        saved = json.loads((session.sessions_dir() / sid / "config.json").read_text())
        assert Path(saved["workdir"]).resolve() == repo
        assert server.sessions[sid].broker.slots["demo"].spec["cwd"] == str(repo)

        # session/load accepts every equivalent Windows, file: URI, WSL UNC, and POSIX spelling.
        load_cwds = [
            "D:/My Repo/Проект",
            "file:///D:/My%20Repo/%D0%9F%D1%80%D0%BE%D0%B5%D0%BA%D1%82",
            f"\\\\wsl.localhost\\Ubuntu\\{repo_rel_win}",
            f"\\\\wsl$\\Ubuntu\\{repo_rel_win}",
            f"//wsl.localhost/Ubuntu/{repo_rel}",
            f"file://wsl.localhost/Ubuntu/{repo_rel_url}",
            f"file://wsl$/Ubuntu/{repo_rel_url}",
            str(repo),
        ]
        rid = 10
        for cwd_value in load_cwds:
            reply = ask(rid, "session/load", {"sessionId": sid, "cwd": cwd_value, "mcpServers": []})
            assert reply.get("result") == {}, (cwd_value, reply)
            rid += 1

        # Mismatched, non-existent, malformed, and other-distro cwds are rejected with -32602.
        mismatch = ask(rid, "session/load", {"sessionId": sid, "cwd": r"D:\Other", "mcpServers": []})
        assert mismatch["error"]["code"] == -32602
        rid += 1
        for bad_cwd in (r"D:\Missing", r"D:relative", "file:///D:/My%20Repo/%D0%9F%D1%80%D0%BE%D0%B5%D0%BA%D1%82?a=1",
                        f"\\\\wsl.localhost\\Debian\\{repo_rel_win}"):
            bad = ask(rid, "session/new", {"cwd": bad_cwd, "mcpServers": []})
            assert bad["error"]["code"] == -32602, (bad_cwd, bad)
            rid += 1

        # Prompt resource_link and resource URIs are translated into WSL paths while POSIX/HTTP URIs stay intact.
        blocks = [
            {"type": "resource_link", "name": "foo.py", "uri": "file:///D:/work/app/foo.py"},
            {"type": "resource_link", "name": "note.md", "uri": "file:///C:/Users/My%20Name/note.md#L10-L20"},
            {"type": "resource_link", "name": "bar.py", "uri": "file://wsl.localhost/Ubuntu/home/me/bar.py"},
            {"type": "resource_link", "name": "baz.py", "uri": "file://wsl$/Ubuntu/home/me/baz.py"},
            {"type": "resource_link", "name": "ref", "uri": "file:///reference.md"},
            {"type": "resource_link", "name": "web", "uri": "https://example.com/doc"},
            {"type": "resource", "resource": {"uri": "file:///D:/work/app/foo.py", "text": "print(1)"}},
            {"type": "resource", "resource": {"uri": "file://wsl.localhost/Ubuntu/home/me/blob.txt",
                                              "blob": base64.b64encode(b"hello").decode()}},
        ]
        prompt_reply = ask(rid, "session/prompt", {"sessionId": sid, "prompt": blocks})
        assert prompt_reply["result"] == {"stopReason": "end_turn"}
        sent = srv.requests[0]["input"][0]["content"][0]["text"]
        assert "foo.py: /custom/d/work/app/foo.py" in sent
        assert "note.md: /mnt/c/Users/My Name/note.md#L10-L20" in sent
        assert "bar.py: /home/me/bar.py" in sent
        assert "baz.py: /home/me/baz.py" in sent
        assert "ref: file:///reference.md" in sent
        assert "web: https://example.com/doc" in sent
        assert "/custom/d/work/app/foo.py:\nprint(1)" in sent
        assert "/home/me/blob.txt:\nhello" in sent

        # When wslpath is unavailable, prompt resource translation still falls back to /mnt/<drive>/...
        def missing_wslpath(args, **kwargs):
            if not args or args[0] != "wslpath":
                return real_run(args, **kwargs)
            raise FileNotFoundError("wslpath")

        monkeypatch.setattr(acp.subprocess, "run", missing_wslpath)
        rid += 1
        fallback_reply = ask(rid, "session/prompt", {"sessionId": sid, "prompt": [
            {"type": "resource_link", "name": "foo.py", "uri": "file:///D:/work/app/foo.py"},
        ]})
        assert fallback_reply["result"] == {"stopReason": "end_turn"}
        latest = [i for i in srv.requests[1]["input"] if i.get("role") == "user"][-1]["content"][0]["text"]
        assert "foo.py: /mnt/d/work/app/foo.py" in latest
    finally:
        server.close()
        srv.close()
