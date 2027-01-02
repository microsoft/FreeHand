"""Grok Build as an opt-in, ACP-backed provider. Standard library only.

Freehand owns the transcript, model choice and tool execution. A Grok ACP session is created for one Freehand model
call from the transcript being sent, so an edited transcript never resumes an older session. Only the Freehand MCP
server is advertised; native Grok tools and permission grants are refused.
"""
from __future__ import annotations

import json
import os
import secrets
import socket
import sys
import tempfile
import threading
from typing import Any, Callable

try:
    from . import acp_client
except ImportError:
    import acp_client

MODEL_MISSING = "Select an exact Grok Build model listed by `grok`; there is no automatic model or fallback."
PROFILE = {
    "name": "freehand-tools", "description": "Use only the tools supplied by Freehand.",
    "injectDefaultTools": False,
    "toolConfig": {"tools": [{"id": "GrokBuild:read_file"}]},
    "tools": ["read_file"],
    "disallowedTools": ["read_file", "write_file", "edit_file", "run_terminal_cmd", "search_files", "list_dir",
                        "Agent", "search_tool", "use_tool", "web_search", "x_search"],
    "discoverSkills": False,
    "agentsMd": False,
}


class GrokError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def command() -> list[str]:
    return [os.environ.get("FREEHAND_GROK_BIN") or "grok", "agent", "stdio"]


def environment() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("FREEHAND_")}
    env.update({
        "GROK_DISABLE_AUTOUPDATER": "1", "GROK_MEMORY": "0", "GROK_SUBAGENTS": "0", "GROK_WORKFLOWS": "0",
        "GROK_MANAGED_MCPS_ENABLED": "0", "GROK_MANAGED_MCP_GATEWAY_TOOLS_ENABLED": "0",
        "GROK_STORAGE_MODE": "local", "GROK_TITLE_REFRESH": "0", "GROK_WEB_FETCH": "0",
    })
    return env


def catalogue(state: Any) -> list[str]:
    if not isinstance(state, dict):
        raise GrokError("Grok Build did not report its model list.")
    available = state.get("availableModels")
    current = state.get("currentModelId")
    if not isinstance(available, list) or not isinstance(current, str) or not current:
        raise GrokError("Grok Build returned an invalid model list.")
    names: list[str] = []
    for item in available:
        name = item.get("modelId") if isinstance(item, dict) else None
        if not isinstance(name, str) or not name or name in names:
            raise GrokError("Grok Build returned an ambiguous model list.")
        names.append(name)
    if current not in names:
        raise GrokError("Grok Build named a current model that is not in its list.")
    return names


def _client(on_request: Callable[[str, dict[str, Any]], Any] | None = None,
            on_notify: Callable[[str, dict[str, Any]], Any] | None = None,
            cwd: str | None = None) -> acp_client.Client:
    client = acp_client.Client(command(), cwd=cwd, env=environment(), on_request=on_request, on_notify=on_notify)
    try:
        client.start()
    except acp_client.AcpError as exc:
        raise GrokError(str(exc)) from None
    return client


def _identify(client: acp_client.Client, check: Callable[[], None] | None = None) -> tuple[list[str], str]:
    result = client.request("initialize", {"protocolVersion": 1, "clientCapabilities": {}}, timeout=30, check=check)
    if not isinstance(result, dict) or result.get("protocolVersion") != 1:
        raise GrokError("Grok Build did not accept ACP v1.")
    meta = result.get("_meta")
    caps = result.get("agentCapabilities") or {}
    if (not isinstance(meta, dict) or not isinstance(caps.get("promptCapabilities"), dict)
            or caps["promptCapabilities"].get("embeddedContext") is not True):
        raise GrokError("This Grok Build build cannot receive embedded text safely.")
    if meta.get("defaultAuthMethodId") != "cached_token":
        raise GrokError("Sign in with `grok` first. Freehand uses Grok's existing login and never reads its files.")
    state = meta.get("modelState")
    names = catalogue(state)
    status = client.request("_x.ai/auth/check_subscription", {}, timeout=30, check=check)
    auth = status.get("meta") if isinstance(status, dict) else None
    if (not isinstance(status, dict) or status.get("authenticated") is not True or not isinstance(auth, dict)
            or auth.get("auth_mode") != "Oidc" or auth.get("gate") is not None):
        raise GrokError("Grok Build must use its existing OIDC sign-in; API-key modes are refused.")
    current = state.get("currentModelId")
    return names, current if isinstance(current, str) else ""


def list_models() -> list[str]:
    with tempfile.TemporaryDirectory(prefix="freehand-grok-list-") as cwd:
        client = _client(cwd=cwd)
        try:
            names, current = _identify(client)
            # Unified Grok Build reports "default" before a session and its real model list after session/new.
            created = client.request("session/new", {
                "cwd": cwd, "mcpServers": [], "_meta": {
                    "askUserQuestion": False, "agentProfile": PROFILE, "modelId": current or names[0],
                    "systemPromptOverride": "List the available models.", "verbatim": True,
                }}, timeout=35)
            if isinstance(created, dict) and isinstance(created.get("models"), dict):
                names = catalogue(created["models"])
            return names
        except acp_client.AcpError as exc:
            raise GrokError(str(exc)) from None
        finally:
            client.close()


def _result_text(result: Any) -> str:
    if isinstance(result, str):
        return result
    if not isinstance(result, list):
        return ""
    parts = []
    for item in result:
        if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
            parts.append(item["text"])
    return "".join(parts)


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(p.get("text") or "") for p in content if isinstance(p, dict)
                       and p.get("type") in ("text", "input_text", "output_text"))
    return ""


def render_transcript(items: list[dict[str, Any]]) -> str:
    lines = ["The following is Freehand's authoritative transcript, ending with the message to answer now.",
             "Only calls to the Freehand MCP tools are permitted. Never claim a tool result that is not below.", ""]
    for item in items:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        role = item.get("role")
        if kind == "function_call":
            lines += [f"ASSISTANT TOOL CALL {item.get('call_id') or ''} {item.get('name')}:",
                      str(item.get("arguments") or "{}"), ""]
        elif kind == "function_call_output":
            lines += [f"TOOL RESULT {item.get('call_id') or ''}:", str(item.get("output") or ""), ""]
        elif kind == "message" or role:
            content = item.get("content")
            text = _content_text(content)
            if role == "user":
                lines += ["USER:", text, ""]
            elif role == "assistant":
                lines += ["ASSISTANT:", text, ""]
                for call in item.get("tool_calls") or []:
                    fn = call.get("function") or {}
                    lines += [f"ASSISTANT TOOL CALL {call.get('id') or ''} {fn.get('name')}:",
                              str(fn.get("arguments") or "{}"), ""]
            elif role == "tool":
                lines += [f"TOOL RESULT {item.get('tool_call_id') or ''}:", text, ""]
            else:
                lines += ["HARNESS NOTE:", text, ""]
    return "\n".join(lines).rstrip() + "\n"


class Bridge:
    """Private per-session MCP server. It exposes Freehand's declared bash tool and records each execution."""

    def __init__(self, agent: Any, tools: list[dict[str, Any]], before: Callable[[str, dict[str, Any], str], None],
                 after: Callable[[str, dict[str, Any], str, str, bool], None]):
        self.agent, self.before, self.after = agent, before, after
        self.tools = [{"name": t["name"], "description": t.get("description", ""),
                       "inputSchema": t.get("parameters") or {"type": "object", "properties": {}}}
                      for t in tools if t.get("type") == "function" and isinstance(t.get("name"), str)]
        self.names = {t["name"] for t in self.tools}
        self.dir = tempfile.TemporaryDirectory(prefix="freehand-grok-")
        os.chmod(self.dir.name, 0o700)
        self.path = os.path.join(self.dir.name, "mcp.sock")
        self.nonce = secrets.token_hex(24)
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(self.path)
        os.chmod(self.path, 0o600)
        self.server.listen(4)
        self.server.settimeout(.2)
        self.stop = threading.Event()
        self.blocked = threading.Event()
        self.lock = threading.Lock()
        self.results: dict[tuple[str, Any], tuple[str, dict[str, Any]]] = {}
        self.executed: list[tuple[str, dict[str, Any], str]] = []
        self.counter = 0
        self.connections: list[socket.socket] = []
        self.thread = threading.Thread(target=self._accept, name="freehand-grok-mcp", daemon=True)
        self.thread.start()

    def block(self) -> None:
        self.blocked.set()

    def spec(self) -> dict[str, Any]:
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "grok_mcp.py")
        return {"name": "freehand", "command": sys.executable, "env": [],
                "args": [script, self.path, self.nonce]}

    def _accept(self) -> None:
        while not self.stop.is_set():
            try:
                conn, _ = self.server.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            self.connections.append(conn)
            threading.Thread(target=self._connection, args=(conn,), name="freehand-grok-mcp-call",
                             daemon=True).start()

    def _connection(self, conn: socket.socket) -> None:
        try:
            stream = conn.makefile("r", encoding="utf-8", newline="\n")
            banner = stream.readline()
            try:
                auth = json.loads(banner) if banner else {}
            except ValueError:
                return
            if not isinstance(auth, dict) or not secrets.compare_digest(str(auth.get("nonce") or ""), self.nonce):
                return
            for raw in stream:
                try:
                    message = json.loads(raw)
                except ValueError:
                    return
                if not isinstance(message, dict):
                    return
                if "id" not in message:
                    continue
                try:
                    result = self._mcp(message)
                    reply = {"jsonrpc": "2.0", "id": message["id"], "result": result}
                except acp_client.RpcError as exc:
                    reply = {"jsonrpc": "2.0", "id": message["id"],
                             "error": {"code": exc.code if isinstance(exc.code, int) else -32602,
                                       "message": str(exc)}}
                conn.sendall((json.dumps(reply, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
        except (OSError, ValueError):
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _mcp(self, message: dict[str, Any]) -> Any:
        method, params = message.get("method"), message.get("params") or {}
        if method == "initialize":
            version = params.get("protocolVersion") if isinstance(params, dict) else None
            return {"protocolVersion": version or "2025-06-18", "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "freehand", "version": "1"}}
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": self.tools}
        if method == "tools/call":
            if not isinstance(params, dict):
                raise acp_client.RpcError("Invalid tool call.", -32602)
            name, args = params.get("name"), params.get("arguments")
            if not isinstance(name, str) or not isinstance(args, dict):
                raise acp_client.RpcError("Invalid tool call.", -32602)
            return self._call(message.get("id"), name, args)
        raise acp_client.RpcError("Method not supported.", -32601)

    def _call(self, ident: Any, name: str, args: dict[str, Any]) -> dict[str, Any]:
        key = (type(ident).__name__, ident)
        encoded = json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        with self.lock:
            if key in self.results:
                old_args, old = self.results[key]
                if old_args != encoded:
                    raise acp_client.RpcError("A tool call ID was reused with different arguments.", -32602)
                return old
            if self.blocked.is_set():
                return {"content": [{"type": "text", "text": "The Freehand turn was stopped."}], "isError": True}
            if name not in self.names or name != "bash":
                result = {"content": [{"type": "text", "text": "Only Freehand's bash tool is available."}],
                          "isError": True}
                self.results[key] = (encoded, result)
                return result
            command = args.get("command")
            timeout = args.get("timeout_s")
            if not isinstance(command, str) or not command.strip():
                result = {"content": [{"type": "text", "text": "bash requires a non-empty command."}], "isError": True}
                self.results[key] = (encoded, result)
                return result
            if timeout is not None and (type(timeout) is not int or timeout <= 0):
                result = {"content": [{"type": "text", "text": "timeout_s must be a positive integer."}],
                          "isError": True}
                self.results[key] = (encoded, result)
                return result
            clean = {"command": command}
            if timeout is not None:
                clean["timeout_s"] = timeout
            if isinstance(args.get("description"), str):
                clean["description"] = args["description"]
            if self.blocked.is_set():
                return {"content": [{"type": "text", "text": "The Freehand turn was stopped."}], "isError": True}
            self.counter += 1
            number = self.counter
            call_id = f"freehand-{number}"
            self.before(name, clean, call_id)
            try:
                if self.blocked.is_set():
                    raise GrokError("The Freehand turn was stopped.")
                self.agent._check_cancel()
                result = self.agent.tool_bash(clean, number)
                ok = True
            except BaseException as exc:  # noqa: BLE001 - an interrupted tool may already have had an effect
                result, ok = f"bash: the tool did not confirm completion ({exc})", False
            self.after(name, clean, call_id, result, ok)
            self.executed.append((name, clean, call_id))
            reply = {"content": [{"type": "text", "text": result}], **({"isError": True} if not ok else {})}
            self.results[key] = (encoded, reply)
            return reply

    def close(self) -> None:
        self.blocked.set()
        self.stop.set()
        try:
            self.server.close()
        except OSError:
            pass
        for conn in self.connections:
            try:
                conn.close()
            except OSError:
                pass
        try:
            self.dir.cleanup()
        except OSError:
            pass


class Turn:
    def __init__(self, agent: Any, selected: str):
        self.agent, self.selected = agent, selected
        self.items: list[dict[str, Any]] = []
        self.current = ""
        self.final = ""
        self.usage = {"input_tokens": 0, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 0,
                      "output_tokens_details": {"reasoning_tokens": 0}}
        self.tool_calls: list[dict[str, Any]] = []
        self.stop_reason: str | None = None

    def text(self, delta: str) -> None:
        if not delta:
            return
        self.current += delta
        self.agent._on_stream("response.output_text.delta", {"delta": delta})

    def thought(self, delta: str) -> None:
        if delta:
            self.agent._on_stream("response.reasoning_summary_text.delta", {"delta": delta})

    def before(self, name: str, args: dict[str, Any], call_id: str) -> None:
        self.agent.meta["tool_calls"] += 1
        self.agent.journal("tool_call", tool=name, args=json.dumps(args, ensure_ascii=False))
        self.agent.observe("tool_start", name=name, args=args,
                           output=str(self.agent.out_path(self._count() + 1)) if name == "bash" else None)
        call = {"id": call_id, "type": "function", "function": {"name": name,
                                                                 "arguments": json.dumps(args, ensure_ascii=False)}}
        self.tool_calls.append(call)
        message = {"role": "assistant", "content": self.current, "tool_calls": [call]}
        self.items.append(message)
        self.current = ""

    def _count(self) -> int:
        return len(self.tool_calls)

    def after(self, name: str, args: dict[str, Any], call_id: str, result: str, ok: bool) -> None:
        self.items.append({"role": "tool", "tool_call_id": call_id, "content": result})
        self.agent.observe("tool_end", name=name, args=args, result=result)

    def finish(self) -> None:
        self.final = self.current
        self.items.append({"role": "assistant", "content": self.final})
        self.current = ""


class Session:
    def __init__(self, agent: Any, turn: Turn):
        self.agent, self.turn = agent, turn
        self.selected = str(agent.cfg.get("model") or "")
        self.violation: str | None = None
        self.session_id = ""
        self.stop_notice: str | None = None
        self.mcp_count: int | None = None
        self.mcp_session: str | None = None
        self.reported_tools: list[tuple[str, dict[str, Any]]] = []
        self.grants: list[tuple[str, dict[str, Any]]] = []
        self.cwd = tempfile.TemporaryDirectory(prefix="freehand-grok-cwd-")
        self.bridge = Bridge(agent, agent.tools, turn.before, turn.after)
        self.client = _client(self._request, self._notify, cwd=self.cwd.name)

    def _violate(self, message: str) -> None:
        if self.violation is None:
            self.violation = message
        self.bridge.block()

    def _guard(self) -> None:
        if self.violation:
            raise GrokError(self.violation)
        self.agent._check_cancel()

    def _request(self, method: str, params: dict[str, Any]) -> Any:
        if method == "session/request_permission":
            if self.violation:
                return {"outcome": {"outcome": "cancelled"}}
            if params.get("sessionId") != self.session_id:
                self._violate("Grok Build asked for permission in another session.")
                return {"outcome": {"outcome": "cancelled"}}
            call = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
            raw = call.get("rawInput") if isinstance(call.get("rawInput"), dict) else {}
            title = call.get("title")
            args = raw.get("tool_input") if raw.get("variant") == "MCPTool" else None
            name = raw.get("tool_name") if raw.get("variant") == "MCPTool" else None
            options = params.get("options") if isinstance(params.get("options"), list) else []
            once = next((o.get("optionId") for o in options if isinstance(o, dict)
                         and o.get("kind") == "allow_once" and isinstance(o.get("optionId"), str)), None)
            if not (isinstance(title, str) and isinstance(name, str) and name == title
                    and name.startswith("freehand__") and name.split("__", 1)[1] in self.bridge.names
                    and isinstance(args, dict) and isinstance(args.get("command"), str) and args["command"].strip()
                    and isinstance(once, str)):
                self._violate("Grok Build asked for native tool permission; the turn was refused.")
                return {"outcome": {"outcome": "cancelled"}}
            self.grants.append((name.split("__", 1)[1], args))
            return {"outcome": {"outcome": "selected", "optionId": once}}
        self._violate(f"Grok Build requested an unsupported client method: {method}")
        raise acp_client.RpcError("Client method not supported.", -32601)

    def _notify(self, method: str, params: dict[str, Any]) -> None:
        if method == "session/update":
            if params.get("sessionId") != self.session_id:
                self._violate("Grok Build sent an update for another session.")
                return
            update = params.get("update") if isinstance(params.get("update"), dict) else {}
            kind = update.get("sessionUpdate")
            if kind == "agent_message_chunk":
                content = update.get("content") or {}
                if isinstance(content, dict) and content.get("type") == "text" and isinstance(content.get("text"), str):
                    self.turn.text(content["text"])
                else:
                    self._violate("Grok Build sent non-text output.")
            elif kind == "agent_thought_chunk":
                content = update.get("content") or {}
                if isinstance(content, dict) and isinstance(content.get("text"), str):
                    self.turn.thought(content["text"])
            elif kind == "model_changed":
                if update.get("model_id") != self.selected:
                    self._violate("Grok Build changed the selected model.")
            elif kind == "tool_call":
                title = str(update.get("title") or "")
                raw = update.get("rawInput") if isinstance(update.get("rawInput"), dict) else {}
                self.reported_tools.append((title, raw))
                if not self._recognized_tool_call(title, raw):
                    self._violate("Grok Build reported a tool call that did not come through Freehand's server.")
            elif kind == "turn_completed":
                if update.get("stop_reason") not in (None, "end_turn"):
                    self.stop_notice = str(update.get("stop_reason"))
            elif kind == "usage_update":
                self._usage(update)
        elif method == "_x.ai/models/update":
            try:
                if self.selected not in catalogue(params):
                    self._violate("The selected model disappeared from Grok Build's list.")
            except GrokError as exc:
                self._violate(str(exc))
        elif method == "_x.ai/mcp_initialized":
            self.mcp_session = params.get("sessionId")
            if self.session_id and self.mcp_session != self.session_id:
                self._violate("Grok Build initialized tools for another session.")
            count = params.get("mcpToolCount")
            if type(count) is int:
                self.mcp_count = count
        elif method == "_x.ai/session/prompt_complete":
            if params.get("sessionId") != self.session_id:
                self._violate("Grok Build completed another session.")
            elif params.get("stopReason") not in (None, "end_turn"):
                self.stop_notice = str(params.get("stopReason"))

    def _usage(self, update: dict[str, Any]) -> None:
        usage = update.get("usage") if isinstance(update.get("usage"), dict) else update
        pairs = {"inputTokens": ("input_tokens", None), "outputTokens": ("output_tokens", None),
                 "totalTokens": (None, None)}
        for source, (dest, _) in pairs.items():
            if dest and type(usage.get(source)) is int and usage[source] >= 0:
                self.turn.usage[dest] = usage[source]

    def _check_models(self, data: Any, label: str) -> None:
        if not isinstance(data, dict):
            raise GrokError(f"Grok Build returned no model confirmation for {label}.")
        names = catalogue(data)
        if self.selected not in names:
            raise GrokError("The selected model is not in Grok Build's list.")
        if data.get("currentModelId") != self.selected:
            raise GrokError("Grok Build selected a different model; the turn was stopped.")
        options = data.get("configOptions")
        if isinstance(options, list):
            option = next((o for o in options if isinstance(o, dict) and o.get("id") == "model"), None)
            if option is not None:
                values = [v.get("value") for v in option.get("options") or [] if isinstance(v, dict)]
                if option.get("currentValue") != self.selected or values.count(self.selected) != 1:
                    raise GrokError("Grok Build's model control did not confirm the selected model.")

    def _recognized_tool_call(self, title: str, raw: dict[str, Any]) -> bool:
        if title == "search_tool":
            query = raw.get("query")
            return (isinstance(query, str) and query.startswith("freehand__")
                    and query.split("__", 1)[1] in self.bridge.names)
        if title == "use_tool" or raw.get("variant") == "MCPTool":
            referred = raw.get("tool_name")
            return (isinstance(referred, str) and referred.startswith("freehand__")
                    and referred.split("__", 1)[1] in self.bridge.names)
        name = title.split("__", 1)[1] if title.startswith("freehand__") else title
        return name in self.bridge.names

    def _check_report(self) -> None:
        def matches(name: str, args: dict[str, Any]) -> bool:
            return any(executed_name == name and all(executed.get(k) == v for k, v in args.items())
                       for executed_name, executed, _ in self.bridge.executed)

        for name, args in self.grants:
            if not matches(name, args):
                raise GrokError("Grok Build did not deliver an approved Freehand tool call to its server.")
        for title, raw in self.reported_tools:
            if not self._recognized_tool_call(title, raw):
                raise GrokError("Grok Build reported a tool call that did not come through Freehand's server.")
            if title == "search_tool":
                continue
            if title == "use_tool" or raw.get("variant") == "MCPTool":
                referred = str(raw.get("tool_name"))
                arguments = raw.get("tool_input") if isinstance(raw.get("tool_input"), dict) else {}
                name = referred.split("__", 1)[1]
            else:
                arguments = raw
                name = title.split("__", 1)[1] if title.startswith("freehand__") else title
            if not matches(name, arguments):
                raise GrokError("Grok Build reported a tool call that did not come through Freehand's server.")

    def run(self) -> None:
        try:
            try:
                _identify(self.client, self._guard)
                created = self.client.request("session/new", {
                    "cwd": self.cwd.name, "mcpServers": [self.bridge.spec()], "_meta": {
                        "askUserQuestion": False, "agentProfile": PROFILE, "modelId": self.selected,
                        "systemPromptOverride": self.agent.prompt, "verbatim": True,
                    }}, timeout=35, check=self._guard,
                    on_cancel=self._cancel)
                if not isinstance(created, dict) or not isinstance(created.get("sessionId"), str) \
                        or not created["sessionId"]:
                    raise GrokError("Grok Build did not create a session.")
                self.session_id = created["sessionId"]
                if self.mcp_session is not None and self.mcp_session != self.session_id:
                    raise GrokError("Grok Build initialized tools for another session.")
                self._check_models(created.get("models"), "the new session")
                detail = (created.get("_meta") or {}).get("x.ai/sessionDetail")
                if isinstance(detail, dict):
                    if detail.get("sessionId") != self.session_id or detail.get("currentModelId") != self.selected:
                        raise GrokError("Grok Build's session readback did not match the requested session or model.")
                if self.violation:
                    raise GrokError(self.violation)
                block = {"type": "resource", "resource": {
                    "uri": "urn:freehand:transcript", "mimeType": "text/plain",
                    "text": render_transcript(self.agent.items)}}
                result = self.client.request("session/prompt", {
                    "sessionId": self.session_id, "prompt": [block], "_meta": {"verbatim": True}},
                    timeout=1800, check=self._guard, on_cancel=self._cancel)
            except acp_client.AcpError as exc:
                raise GrokError(str(exc)) from None
            if self.violation:
                raise GrokError(self.violation)
            if not isinstance(result, dict):
                raise GrokError("Grok Build returned an invalid prompt result.")
            meta = result.get("_meta") if isinstance(result.get("_meta"), dict) else {}
            if meta.get("sessionId") not in (None, self.session_id):
                raise GrokError("Grok Build answered another session.")
            if meta.get("modelId") is not None and meta.get("modelId") != self.selected:
                raise GrokError("Grok Build changed the selected model during the turn.")
            if meta.get("requestTrimmedTokens") not in (None, 0):
                raise GrokError("Grok Build trimmed the prompt; the turn was stopped rather than silently shortened.")
            self._check_report()
            if self.mcp_count is not None and self.mcp_count != len(self.bridge.tools):
                raise GrokError("Grok Build reported an unexpected number of tools.")
            stop = result.get("stopReason")
            if stop != "end_turn":
                if self.stop_notice and self.stop_notice != stop:
                    raise GrokError("Grok Build gave conflicting stop reasons.")
                if stop == "max_tokens":
                    self.turn.stop_reason = "max_tokens"
                elif stop == "cancelled":
                    self.agent._check_cancel()
                    raise GrokError("Grok Build cancelled the turn.")
                else:
                    raise GrokError(f"Grok Build stopped before completing the turn ({stop or 'unknown'}).")
            elif self.stop_notice and self.stop_notice != "end_turn":
                raise GrokError(f"Grok Build stopped before completing the turn ({self.stop_notice}).")
            self.turn.finish()
        finally:
            try:
                self.client.close()
            finally:
                self.bridge.close()
                self.cwd.cleanup()

    def _cancel(self) -> None:
        try:
            self.client.notify("session/cancel", {"sessionId": self.session_id})
        except acp_client.AcpError:
            pass


def run(agent: Any) -> Turn:
    if not str(agent.cfg.get("model") or "").strip():
        raise GrokError(MODEL_MISSING, 400)
    turn = Turn(agent, str(agent.cfg["model"]))
    session = Session(agent, turn)
    session.run()
    return turn


def probe() -> tuple[bool, str]:
    try:
        names = list_models()
    except (GrokError, acp_client.AcpError) as exc:
        return False, str(exc)
    return True, f"Grok Build verified ({len(names)} models)."
