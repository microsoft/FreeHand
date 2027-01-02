"""Grok Build provider against a scripted ACP peer and Freehand's real private MCP bridge."""
from __future__ import annotations

import json
import subprocess
import threading
import time
import sys
from pathlib import Path

import pytest

from freehand.runtime import grok, providers
from fakes import load_runtime, make_session, transcript

PEER = r'''
import json, os, socket, sys, time

scenario = os.environ.get("GROK_FAKE_SCENARIO", "text")
journal = os.environ["GROK_FAKE_LOG"]

def emit(**message):
    print(json.dumps({"jsonrpc": "2.0", **message}), flush=True)

def note(method, **params):
    emit(method=method, params=params)

def mcp(path, nonce, ident):
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.connect(path)
    stream = sock.makefile("r", encoding="utf-8", newline="\n")
    sock.sendall((json.dumps({"nonce": nonce}) + "\n").encode())

    def call(message):
        sock.sendall((json.dumps(message) + "\n").encode())
        return json.loads(stream.readline())

    assert "result" in call({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                             "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                        "clientInfo": {"name": "peer", "version": "1"}}})
    tools = call({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})["result"]["tools"]
    assert [t["name"] for t in tools] == ["bash"]
    args = {"command": "printf x >> count; printf result", "description": "Run one command"}
    first = call({"jsonrpc": "2.0", "id": ident, "method": "tools/call",
                  "params": {"name": "bash", "arguments": args}})
    if scenario == "duplicate":
        again = call({"jsonrpc": "2.0", "id": ident, "method": "tools/call",
                      "params": {"name": "bash", "arguments": args}})
        assert again == first
    sock.close()
    return first

sid = "session-1"
model = "grok-4.7"
mcp_spec = None
for raw in sys.stdin:
    packet = json.loads(raw)
    method, p = packet.get("method"), packet.get("params") or {}
    if "id" not in packet:
        continue
    with open(journal, "a", encoding="utf-8") as f:
        print(json.dumps([method, p]), file=f)
    if method == "initialize":
        data = {"protocolVersion": 1, "agentCapabilities": {"promptCapabilities": {"embeddedContext": True}},
                "_meta": {"defaultAuthMethodId": "cached_token", "agentVersion": "1.0.106",
                          "modelState": {"currentModelId": model,
                                         "availableModels": [{"modelId": model}, {"modelId": "grok-next"}]}}}
        emit(id=packet["id"], result=data)
    elif method == "_x.ai/auth/check_subscription":
        emit(id=packet["id"], result={"authenticated": True, "meta": {
            "auth_mode": "Oidc", "subscription_tier": "SuperGrok", "backend_billed": False, "gate": None}})
    elif method == "session/new":
        assert p["_meta"]["agentProfile"]["injectDefaultTools"] is False
        assert "read_file" in p["_meta"]["agentProfile"]["disallowedTools"]
        if p["mcpServers"]:
            mcp_spec = p["mcpServers"][0]
            assert p["_meta"]["modelId"] == model
            note("_x.ai/mcp_initialized", sessionId=sid, mcpToolCount=1)
        else:
            assert p["_meta"]["modelId"] in ("default", model)
        available = [{"modelId": model}] + ([] if p["mcpServers"] else [{"modelId": "grok-next"}])
        emit(id=packet["id"], result={"sessionId": sid,
             "models": {"currentModelId": model, "availableModels": available},
             "configOptions": [{"id": "model", "currentValue": model, "options": [{"value": model}]}],
             "_meta": {"x.ai/sessionDetail": {"sessionId": sid, "currentModelId": model}}})
    elif method == "session/prompt":
        assert p["sessionId"] == sid and len(p["prompt"]) == 1
        block = p["prompt"][0]
        assert block["type"] == "resource" and block["resource"]["text"].startswith("The following is Freehand")
        if scenario in ("tool", "duplicate", "mcp_permission"):
            if scenario == "mcp_permission":
                args = {"command": "printf x >> count; printf result", "description": "Run one command"}
                emit(id=78, method="session/request_permission", params={
                    "sessionId": sid, "toolCall": {"title": "freehand__bash", "rawInput": {
                        "variant": "MCPTool", "tool_name": "freehand__bash", "tool_input": args}},
                    "options": [{"optionId": "always-allow", "kind": "allow_always"},
                                {"optionId": "allow-once", "kind": "allow_once"}]})
                reply = json.loads(sys.stdin.readline())
                assert reply["result"]["outcome"] == {"outcome": "selected", "optionId": "allow-once"}
                note("session/update", sessionId=sid, update={
                    "sessionUpdate": "tool_call", "toolCallId": "s1", "title": "search_tool",
                    "rawInput": {"query": "freehand__bash"}})
                note("session/update", sessionId=sid, update={
                    "sessionUpdate": "tool_call", "toolCallId": "t1", "title": "use_tool",
                    "rawInput": {"tool_name": "freehand__bash", "tool_input": args}})
            result = mcp(mcp_spec["args"][-2], mcp_spec["args"][-1], 9)
            assert "result" in result
            if scenario != "mcp_permission":
                note("session/update", sessionId=sid, update={
                    "sessionUpdate": "tool_call", "toolCallId": "t1", "title": "bash",
                    "rawInput": {"command": "printf x >> count; printf result"}})
            note("session/update", sessionId=sid, update={
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "done"}})
        elif scenario == "native":
            note("session/update", sessionId=sid, update={
                "sessionUpdate": "tool_call", "toolCallId": "n1", "title": "run_terminal_cmd",
                "rawInput": {"command": "echo native"}})
            note("session/update", sessionId=sid, update={
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "native"}})
        elif scenario == "permission":
            emit(id=77, method="session/request_permission", params={"sessionId": sid, "options": []})
            reply = json.loads(sys.stdin.readline())
            assert reply["result"]["outcome"] == {"outcome": "cancelled"}
        elif scenario == "native_hang":
            note("session/update", sessionId=sid, update={
                "sessionUpdate": "tool_call", "toolCallId": "n1", "title": "run_terminal_cmd",
                "rawInput": {"command": "echo native"}})
            time.sleep(30)
        elif scenario == "unsupported_hang":
            emit(id=79, method="sampling/createMessage", params={})
            reply = json.loads(sys.stdin.readline())
            assert "error" in reply
            time.sleep(30)
        elif scenario == "late_tool":
            note("session/update", sessionId=sid, update={
                "sessionUpdate": "tool_call", "toolCallId": "n1", "title": "run_terminal_cmd",
                "rawInput": {"command": "echo native"}})
            emit(id=79, method="sampling/createMessage", params={})
            reply = json.loads(sys.stdin.readline())
            assert "error" in reply
            result = mcp(mcp_spec["args"][-2], mcp_spec["args"][-1], 9)
            assert result["result"]["isError"] is True
        elif scenario == "slow":
            note("session/update", sessionId=sid, update={
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "part"}})
            time.sleep(5)
        elif scenario == "max_tokens":
            note("session/update", sessionId=sid, update={
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "cut"}})
        else:
            note("session/update", sessionId=sid, update={
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "hello"}})
        stop = "max_tokens" if scenario == "max_tokens" else "end_turn"
        meta = {"sessionId": sid, "modelId": "other" if scenario == "changed" else model,
                "requestTrimmedTokens": 0}
        emit(id=packet["id"], result={"stopReason": stop, "_meta": meta})
'''


class FakeAgent:
    def __init__(self, tmp_path, items=None):
        self.cfg = {"model": "grok-4.7", "workdir": str(tmp_path)}
        self.items = items or [{"role": "user", "content": "say hello"}]
        self.prompt = "You are the Freehand test prompt."
        self.tools = [{"type": "function", "name": "bash", "description": "Run a command",
                       "parameters": {"type": "object", "properties": {
                           "command": {"type": "string"}, "timeout_s": {"type": "integer"},
                           "description": {"type": "string"}}, "required": ["command"]}}]
        self.tmp = tmp_path
        self.events, self.log, self.stream, self.sent = [], [], [], []
        self._last_transport = None
        self.cancelled = threading.Event()
        self.meta = {"tool_calls": 0}

    def _check_cancel(self):
        if self.cancelled.is_set():
            from freehand.runtime.agent import Cancelled
            raise Cancelled()

    def tool_bash(self, args, k):
        done = subprocess.run(["bash", "-lc", args["command"]], cwd=self.tmp, text=True, capture_output=True)
        return done.stdout + done.stderr

    def out_path(self, k):
        return self.tmp / f"out-{k}"

    def observe(self, kind, **data):
        self.events.append((kind, data))

    def journal(self, kind, **fields):
        self.log.append((kind, fields))

    def _on_stream(self, kind, data):
        self.stream.append((kind, data))

    def sending(self, body, key):
        self.sent.append(body)


@pytest.fixture
def fake(tmp_path, monkeypatch):
    script = tmp_path / "grok-fake"
    script.write_text(f"#!{sys.executable}\n{PEER}")
    script.chmod(0o755)
    log = tmp_path / "peer.jsonl"
    monkeypatch.setenv("FREEHAND_GROK_BIN", str(script))
    monkeypatch.setenv("GROK_FAKE_LOG", str(log))
    monkeypatch.setenv("GROK_FAKE_SCENARIO", "text")

    def call(scenario="text", agent=None):
        monkeypatch.setenv("GROK_FAKE_SCENARIO", scenario)
        agent = agent or FakeAgent(tmp_path)
        provider = providers.get(providers.GROK_BUILD)
        resp = provider.send(agent, None, "call")
        items, calls, reply = provider.digest(resp)
        records = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        return agent, items, calls, reply, records

    return call


def test_list_models_uses_the_reported_catalogue(fake):
    assert grok.list_models() == ["grok-4.7", "grok-next"]


def test_text_turn_records_exact_model_and_no_title_request(fake):
    agent, items, calls, reply, records = fake()
    assert reply == "hello" and calls == [] and items[-1] == {"role": "assistant", "content": "hello"}
    methods = [m for m, _ in records]
    assert methods == ["initialize", "_x.ai/auth/check_subscription", "session/new", "session/prompt"]
    created = next(p for m, p in records if m == "session/new")
    assert created["mcpServers"][0]["name"] == "freehand"
    assert created["_meta"]["systemPromptOverride"] == agent.prompt
    assert "say hello" in next(p for m, p in records if m == "session/prompt")["prompt"][0]["resource"]["text"]


@pytest.mark.parametrize("scenario", ["tool", "duplicate", "mcp_permission"])
def test_freehand_bash_runs_once_and_result_is_recorded(fake, scenario):
    agent, items, calls, reply, records = fake(scenario)
    assert calls == [] and reply == "done"
    count = (agent.tmp / "count").read_text()
    assert count == ("x" if scenario == "tool" else "x"), "a duplicate tool request must return the recorded result"
    assert items[0]["role"] == "assistant" and items[0]["tool_calls"][0]["function"]["name"] == "bash"
    assert items[1]["role"] == "tool" and items[1]["content"] == "result"
    assert items[-1] == {"role": "assistant", "content": "done"}


@pytest.mark.parametrize("scenario, message", [
    ("native", "did not come through"), ("permission", "native tool permission"),
    ("changed", "changed the selected model"),
])
def test_native_tools_permission_and_model_changes_stop_the_turn(fake, scenario, message):
    with pytest.raises(providers.HTTPStatusError) as raised:
        fake(scenario)
    assert message in str(raised.value.body)


@pytest.mark.parametrize("scenario, message", [
    ("native_hang", "did not come through"), ("unsupported_hang", "unsupported client method"),
    ("late_tool", "did not come through"),
])
def test_violation_stops_the_prompt_promptly_and_blocks_late_tools(fake, scenario, message, tmp_path):
    agent = FakeAgent(tmp_path)
    started = time.monotonic()
    with pytest.raises(providers.HTTPStatusError) as raised:
        fake(scenario, agent)
    assert time.monotonic() - started < 5
    assert message in str(raised.value.body)
    assert not (agent.tmp / "count").exists()


def test_truncation_is_kept_but_not_resumed(fake):
    agent, items, calls, reply, records = fake("max_tokens")
    assert reply.startswith("cut") and "not resumed" in reply
    assert [m for m, _ in records].count("session/prompt") == 1


def test_edited_transcript_starts_a_new_session_without_the_old_text(fake):
    fake("text", FakeAgent(Path("/tmp"), [{"role": "user", "content": "OLD-SECRET"}]))
    _, _, _, _, records = fake("text", FakeAgent(Path("/tmp"), [{"role": "user", "content": "NEW-TEXT"}]))
    prompt = [p for m, p in records if m == "session/prompt"][-1]["prompt"][0]["resource"]["text"]
    assert "NEW-TEXT" in prompt and "OLD-SECRET" not in prompt


def test_cancellation_stops_one_prompt_without_a_retry(fake):
    agent = FakeAgent(Path("/tmp"))
    outcome = []
    thread = threading.Thread(target=lambda: outcome.append(_cancelled(fake, agent, "slow")))
    thread.start()
    deadline = time.monotonic() + 5
    while not agent.stream and time.monotonic() < deadline:
        time.sleep(.01)
    assert agent.stream, "the peer did not stream before cancellation"
    agent.cancelled.set()
    thread.join(5)
    assert outcome == [True]


def _cancelled(fake, agent, scenario):
    from freehand.runtime.agent import Cancelled
    try:
        fake(scenario, agent)
    except Cancelled:
        return True
    return False


def test_full_agent_turn_defaults_to_freehand_config_and_counts_its_tool(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("GROK_FAKE_SCENARIO", "tool")
    h = make_session(tmp_path, "http://unused", provider="grok-build", model="grok-4.7")
    cfg = json.loads((h / "config.json").read_text())
    cfg.pop("api_base", None)
    cfg["auth"] = "auto"
    (h / "config.json").write_text(json.dumps(cfg))
    assert load_runtime(h).Agent(h).run() == 0
    assert (tmp_path / "work" / "count").read_text() == "x"
    items = transcript(h)
    assert any(i.get("role") == "tool" and "result" in i.get("content", "") for i in items)
    assert json.loads((h / ".state" / "meta.json").read_text())["tool_calls"] == 1


def test_missing_cli_is_a_provider_error(tmp_path, monkeypatch):
    monkeypatch.setenv("FREEHAND_GROK_BIN", str(tmp_path / "not-installed"))
    with pytest.raises(grok.GrokError, match="Could not start"):
        grok.list_models()


def test_grok_is_opt_in_and_refuses_custom_endpoints(fake):
    assert providers.GROK_BUILD in providers.PROVIDERS
    agent = FakeAgent(Path("/tmp"))
    agent.cfg.update(api_base="http://127.0.0.1:9")
    with pytest.raises(providers.HTTPStatusError):
        providers.get(providers.GROK_BUILD).send(agent, None, "call")
