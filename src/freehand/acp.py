"""ACP v1 over newline-delimited JSON-RPC on stdio; no changes to the agent's tools or loop."""
from __future__ import annotations

import base64
import binascii
import contextlib
import copy
import json
import os
import queue
import re
import select
import signal
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from freehand import __version__, acp_mcp, connections, control, mcp, session, ui
from freehand.runtime.agent import SessionBusy, image_part

MAX_BYTES = 16 * 1024 * 1024
# ACP reserves -32000 for auth_required and -32002 for resource_not_found; keep session state errors distinct.
ERR_BUSY = -32003
ERR_CONFLICT = -32004


class RpcError(Exception):
    def __init__(self, code: int, message: str):
        self.code, self.message = code, message


def string(obj: dict[str, Any], key: str) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or not value or "\x00" in value:
        raise RpcError(-32602, f"{key} must be a nonempty string.")
    return value


def content(blocks: Any) -> tuple[str, list[tuple[str, bytes]]]:
    if not isinstance(blocks, list) or not blocks:
        raise RpcError(-32602, "prompt must be a nonempty list of content blocks.")
    texts, images = [], []
    for block in blocks:
        if not isinstance(block, dict):
            raise RpcError(-32602, "Content blocks must be objects.")
        kind = block.get("type")
        if kind == "text":
            text = block.get("text")
            if not isinstance(text, str):
                raise RpcError(-32602, "Text content must be a string.")
            texts.append(text)
        elif kind == "resource_link":
            texts.append(f"{string(block, 'name')}: {string(block, 'uri')}")
        elif kind in ("image", "resource"):
            resource = block if kind == "image" else block.get("resource")
            if not isinstance(resource, dict):
                raise RpcError(-32602, "resource must be an object.")
            label = "image" if kind == "image" else string(resource, "uri")
            if kind == "resource" and isinstance(resource.get("text"), str):
                texts.append(f"{label}:\n{resource['text']}")
                continue
            try:
                data = base64.b64decode(string(resource, "data" if kind == "image" else "blob"), validate=True)
            except (ValueError, binascii.Error):
                raise RpcError(-32602, "Invalid base64 content.") from None
            mime = resource.get("mimeType", "")
            if isinstance(mime, str) and mime.startswith("image/"):
                part = image_part(data)
                if not part or not part["image_url"].startswith(f"data:{mime};"):
                    raise RpcError(-32602, "Unsupported image format or mismatched MIME type.")
                images.append((label, data))
            elif kind == "resource":
                try:
                    texts.append(f"{label}:\n{data.decode('utf-8')}")
                except UnicodeDecodeError:
                    raise RpcError(-32602, "Binary resources other than images are not supported.") from None
            else:
                raise RpcError(-32602, "Image content requires a supported image MIME type.")
        else:
            raise RpcError(-32602, "Unsupported prompt content type.")
    text = "\n\n".join(texts)
    if len(images) > control.IMAGES_MAX or not (text.strip() or images):
        raise RpcError(-32602, "The prompt is empty or contains too many images (maximum 8).")
    return text, images


def clean_models(models: list[Any], current: str = "") -> list[str]:
    """De-duplicate valid single-line model IDs, keeping the session's current model selectable."""
    clean: list[str] = []
    for name in ([current] if current and current not in models else []) + list(models):
        if isinstance(name, str) and name and not any(ord(c) < 32 or ord(c) == 127 for c in name) and name not in clean:
            clean.append(name)
    return clean


class Conversation:
    def __init__(self, ctl: control.Controller, broker: acp_mcp.Broker, write: Callable[[dict], None]):
        self.ctl, self.broker, self.write = ctl, broker, write
        self.lock = threading.RLock()
        self.active = False
        self.cancelled = False
        self.cancel_done = threading.Event()
        self.cancel_done.set()
        self.status = "error"
        self.not_sent = False               # the turn ended before the prompt was recorded
        self.tool: str | None = None
        self.output = ""
        self.finished: threading.Thread | None = None
        self.models: list[str] = []
        self.efforts: list[str] = []
        self.discover_key: tuple[str, ...] | None = None
        self.published = False
        self.closed = False
        self.config_bytes: bytes | None = None
        ctl.listeners.append(self.event)

    def update(self, **update: Any) -> None:
        self.write({"jsonrpc": "2.0", "method": "session/update",
                    "params": {"sessionId": self.ctl.dir.name, "update": update}})

    def text(self, kind: str, text: str) -> None:
        if text:
            self.update(sessionUpdate=kind, content={"type": "text", "text": text})

    def start_tool(self, event: dict[str, Any]) -> None:
        self.tool = uuid.uuid4().hex
        self.output = ""
        args = event.get("args") or {}
        name = event.get("name", "tool")
        self.update(sessionUpdate="tool_call", toolCallId=self.tool, title=str(args.get("description") or name),
                    kind="execute" if name == "bash" else "other", status="in_progress", rawInput=args)

    def tool_update(self, text: str, status: str) -> None:
        if self.tool:
            self.update(sessionUpdate="tool_call_update", toolCallId=self.tool, status=status,
                        content=[{"type": "content", "content": {"type": "text", "text": text}}])

    def event(self, event: dict[str, Any]) -> None:
        with self.lock:
            if not self.active:
                return
            kind = event["type"]
            if kind in ("text", "reasoning"):
                self.text("agent_message_chunk" if kind == "text" else "agent_thought_chunk", event.get("delta", ""))
            elif kind in ("retry", "transport_fallback"):
                # ACP chunks cannot be retracted; separate a restarted response from its partial predecessor.
                self.text("agent_message_chunk", "\n\n[Retrying the model request; partial output may repeat.]\n\n")
            elif kind == "tool_start":
                self.start_tool(event)
            elif kind == "tool_output" and self.tool:
                self.output = (self.output + event.get("delta", ""))[:control.OUTPUT_MAX]
                self.tool_update(self.output, "in_progress")
            elif kind == "tool_end":
                self.tool_update(event.get("output", ""), "completed" if event.get("ok") else "failed")
                self.tool = None
            elif kind == "turn_end":
                self.status = event["status"]
                # only a session another process took first ends in an error with the message handed back
                self.not_sent = self.status == "error" and bool(event.get("not_sent"))
                if self.status not in ("replied", "interrupted", "error"):
                    self.text("agent_message_chunk", event.get("summary", ""))

    def prompt(self, rid: Any, blocks: Any, finish: Callable[[Any, dict], None]) -> None:
        text, images = content(blocks)
        with self.lock:
            if self.active:
                raise RpcError(ERR_BUSY, "A prompt is already running in this session.")
            if session.credentials_problem(self.ctl.agent.cfg):
                raise RpcError(-32000, "Authentication required. Run `freehand login` in a terminal first.")
            self.active, self.cancelled, self.status, self.not_sent = True, False, "error", False
        try:
            self.ctl.send(text, images)
        except Exception:
            self.active = False
            raise

        def wait() -> None:
            self.ctl.worker.join()
            while True:
                self.cancel_done.wait()
                with self.lock:
                    if not self.cancel_done.is_set():
                        continue
                    if self.tool:
                        self.tool_update(self.output, "failed")
                        self.tool = None
                    reasons = {"replied": "end_turn", "done": "end_turn", "stopped_refusal": "refusal",
                               "stopped_max_turns": "max_turn_requests", "context_full": "max_tokens"}
                    if self.not_sent:
                        # ERR_BUSY as for the busy check in prompt(): nothing was recorded, so the client may resend
                        reply = {"error": {"code": ERR_BUSY, "message": "Session is running in another Freehand "
                                                                        "process; the prompt was not sent."}}
                    elif self.cancelled or self.status == "interrupted":
                        reply = {"result": {"stopReason": "cancelled"}}
                    elif self.status in reasons:
                        reply = {"result": {"stopReason": reasons[self.status]}}
                    else:
                        reply = {"error": {"code": -32603,
                                           "message": "The Freehand turn failed or reached a usage limit."}}
                    self.active = False
                    finish(rid, reply)
                    return

        self.finished = threading.Thread(target=wait, name="freehand-acp-prompt", daemon=True)
        self.finished.start()

    def cancel(self) -> None:
        with self.lock:
            if not self.active:
                return
            self.cancelled = True
            self.cancel_done.clear()
        try:
            self.ctl.interrupt()
            self.broker.cancel()
        finally:
            self.cancel_done.set()

    def snapshot_config(self) -> None:
        self.config_bytes = (self.ctl.dir / "config.json").read_bytes()

    def align_effort(self, *, locked: bool = False) -> None:
        """Pin offered efforts for this session and persist a fitted effort when the catalog narrowed them."""
        cfg = self.ctl.agent.cfg
        offered = session.model_efforts(cfg)
        self.efforts = list(offered)
        if not offered:
            return
        fitted = session.fit_effort(cfg.get("reasoning_effort"), offered)
        if fitted == cfg.get("reasoning_effort"):
            return
        try:
            self.ctl.configure("reasoning_effort", fitted, save_default=False, locked=locked, efforts=offered)
        except control.ControlError:
            raise RpcError(ERR_BUSY, "Session is running in another Freehand process.") from None

    def config_options(self) -> list[dict[str, Any]]:
        cfg = self.ctl.agent.cfg
        options: list[dict[str, Any]] = []
        model = cfg.get("model")
        if isinstance(model, str) and model:
            models = self.models if model in self.models else [model, *self.models]
            options.append({"id": "model", "name": "Model", "category": "model", "type": "select",
                            "currentValue": model, "options": [{"value": name, "name": name} for name in models]})
        if self.efforts:
            current = cfg.get("reasoning_effort")
            if current not in self.efforts:
                current = session.fit_effort(current, self.efforts)
            options.append({"id": "reasoning_effort", "name": "Reasoning effort", "category": "thought_level",
                            "type": "select", "currentValue": current,
                            "options": [{"value": effort, "name": ui.effort_label(effort, self.efforts)}
                                        for effort in self.efforts]})
        return options

    def set_config_option(self, option: str, value: str, rid: Any,
                          finish: Callable[[Any, dict], None]) -> None:
        if option not in ("model", "reasoning_effort"):
            raise RpcError(-32602, "Unknown configId.")
        with self.ctl.lock, self.lock:
            if self.closed or self.active or self.ctl.busy:
                raise RpcError(ERR_BUSY, "Cannot change session options while a prompt is running.")
            try:
                with self.ctl.agent._session_lock():
                    try:
                        disk = (self.ctl.dir / "config.json").read_bytes()
                    except OSError:
                        disk = None
                    if self.config_bytes is not None and disk != self.config_bytes:
                        raise RpcError(ERR_CONFLICT,
                                       "Session configuration changed in another process; reload with session/load.")
                    cfg = self.ctl.agent.cfg
                    if option == "model":
                        allowed = set(self.models) | ({cfg["model"]} if isinstance(cfg.get("model"), str) else set())
                        if value not in allowed:
                            raise RpcError(-32602, "Unknown model for this session.")
                    else:
                        if not self.efforts:
                            raise RpcError(-32602, "Reasoning effort cannot be set for the current model.")
                        if value not in self.efforts:
                            raise RpcError(-32602, "Unsupported reasoning effort for the current model.")
                    if value != cfg.get(option):
                        self.ctl.configure(option, value, save_default=False, locked=True,
                                           efforts=self.efforts if option == "reasoning_effort" else None)
                        if option == "model":
                            self.align_effort(locked=True)
                        self.snapshot_config()
            except SessionBusy:
                raise RpcError(ERR_BUSY, "Session is running in another Freehand process.") from None
            except control.ControlError:
                raise RpcError(ERR_CONFLICT, "Cannot switch this session to the requested model.") from None
            # Enqueue the response under the session lock so async config_option_update frames stay strictly ordered.
            finish(rid, {"result": {"configOptions": self.config_options()}})

    def replay(self) -> None:
        for event in control.history(self.ctl.dir):
            kind = event["type"]
            if kind in ("user", "assistant", "thought"):
                self.text({"user": "user_message_chunk", "assistant": "agent_message_chunk",
                           "thought": "agent_thought_chunk"}[kind], event.get("text", ""))
                for name in event.get("pictures", []):
                    data, mime = self.ctl.image_file(str(self.ctl.dir / "images" / name))
                    self.update(sessionUpdate="user_message_chunk", content={"type": "image", "mimeType": mime,
                                                                            "data": base64.b64encode(data).decode()})
            elif kind == "tool":
                self.start_tool(event)
                self.tool_update(event.get("output", ""), "completed" if event.get("ok") else "failed")
                self.tool = None

    def close(self) -> None:
        self.cancel()
        with self.lock:
            self.closed = True
            self.ctl.closed = True
        self.ctl.suggestions.cancel()
        if self.ctl.tail:
            self.ctl.tail.set()
        if self.finished:
            self.finished.join(10)
        self.broker.close()
        if self.event in self.ctl.listeners:
            self.ctl.listeners.remove(self.event)


class Server:
    def __init__(self, write: Callable[[dict], None], overrides: dict[str, Any] | None = None):
        self.write, self.overrides = write, overrides or {}
        self.initialized = False
        self.sessions: dict[str, Conversation] = {}
        self.pending: set[Any] = set()
        self.discovered: dict[tuple[str, ...], list[str]] = {}
        self.discovering: set[tuple[str, ...]] = set()
        self.closed = False
        self.lock = threading.Lock()

    def finish(self, rid: Any, reply: dict[str, Any]) -> None:
        with self.lock:
            self.write({"jsonrpc": "2.0", "id": rid, **reply})
            self.pending.discard(rid)

    def receive(self, raw: bytes) -> None:
        try:
            msg = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self.write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            return
        if (not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str)
                or ("id" in msg and type(msg["id"]) not in (int, str, type(None)))):
            self.write({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}})
            return
        method, rid = msg["method"], msg.get("id")
        notification = "id" not in msg
        if notification and method != "session/cancel":
            return
        if not notification:
            with self.lock:
                if rid in self.pending:
                    # Do not send a second response bearing the id of the still-running request.
                    self.write({"jsonrpc": "2.0", "id": None,
                                "error": {"code": -32600, "message": "Duplicate outstanding request id"}})
                    return
                self.pending.add(rid)
        try:
            params = msg.get("params", {})
            if not isinstance(params, dict):
                raise RpcError(-32602, "params must be an object.")
            result = self.dispatch(method, params, rid)
            if method in ("session/prompt", "session/new", "session/load", "session/set_config_option"):
                return
            reply = {"result": result}
        except RpcError as exc:
            reply = {"error": {"code": exc.code, "message": exc.message}}
        except acp_mcp.SessionBusyError:
            reply = {"error": {"code": ERR_BUSY, "message": "This session is already connected to another ACP client."}}
        except ValueError:
            reply = {"error": {"code": -32602, "message": "Invalid session or MCP configuration."}}
        except control.ControlError:
            reply = {"error": {"code": ERR_BUSY, "message": "Session is busy or unavailable."}}
        except Exception:
            # Client MCP values and provider errors may carry secrets. Protocol diagnostics must not echo them.
            reply = {"error": {"code": -32603, "message": "Freehand could not complete the request."}}
        if not notification:
            self.finish(rid, reply)

    def dispatch(self, method: str, params: dict[str, Any], rid: Any) -> dict[str, Any]:
        if method == "initialize":
            if self.initialized:
                raise RpcError(-32600, "Already initialized.")
            if type(params.get("protocolVersion")) is not int or params["protocolVersion"] < 1:
                raise RpcError(-32602, "protocolVersion must be a positive integer.")
            if not isinstance(params.get("clientCapabilities", {}), dict):
                raise RpcError(-32602, "clientCapabilities must be an object.")
            self.initialized = True
            return {"protocolVersion": 1, "agentInfo": {"name": "freehand", "version": __version__},
                    "agentCapabilities": {"loadSession": True,
                                          "promptCapabilities": {"image": True, "embeddedContext": True},
                                          "mcpCapabilities": {"http": True, "sse": False}}, "authMethods": []}
        if not self.initialized:
            raise RpcError(-32600, "Initialize the connection first.")
        if method in ("session/new", "session/load"):
            return self.open(params, rid, load=method == "session/load")
        if method not in ("session/prompt", "session/cancel", "session/set_config_option"):
            raise RpcError(-32601, "Method not found")
        sid = string(params, "sessionId")
        conv = self.sessions.get(sid)
        if conv is None:
            raise RpcError(-32602, "Unknown sessionId; create or load the session first.")
        if method == "session/cancel":
            conv.cancel()
        elif method == "session/set_config_option":
            kind = params.get("type")
            if kind is not None and kind != "select":
                raise RpcError(-32602, "Only select config options are supported.")
            conv.set_config_option(string(params, "configId"), string(params, "value"), rid, self.finish)
        else:
            conv.prompt(rid, params.get("prompt"), self.finish)
        return {}

    def open(self, params: dict[str, Any], rid: Any, *, load: bool) -> dict[str, Any]:
        if len(self.sessions) >= 64 and (not load or params.get("sessionId") not in self.sessions):
            raise RpcError(-32001, "Too many open sessions; start another ACP connection.")
        cwd = Path(string(params, "cwd"))
        if not cwd.is_absolute() or not cwd.is_dir():
            raise RpcError(-32602, "cwd must be an existing absolute directory.")
        cwd = cwd.resolve()
        specs = acp_mcp.validate(params.get("mcpServers"), cwd)
        old: Conversation | None = None
        if load:
            sid = string(params, "sessionId")
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", sid):
                raise RpcError(-32602, "Invalid sessionId.")
            directory = session.sessions_dir() / sid
            if directory.is_symlink() or not (directory / "config.json").is_file():
                raise RpcError(-32602, "Session not found.")
            old = self.sessions.get(sid)
            if old and old.active:
                raise RpcError(ERR_BUSY, "Cannot load a session while a prompt is running.")
        else:
            directory = session.create(cwd, interactive=True, overrides=self.overrides)
        conv: Conversation | None = None
        broker: acp_mcp.Broker | None = None
        try:
            # Acquire the session lock before closing an existing session, writing MCP markers or starting Agent
            # (Agent.start() repairs unpaired tool calls on disk, which must never run during another turn).
            with control.session_lock(directory):
                if load:
                    config = json.loads((directory / "config.json").read_text(encoding="utf-8"))
                    if Path(config["workdir"]).resolve() != cwd:
                        raise RpcError(-32602, "cwd does not match the saved session directory.")
                    if old is not None:
                        with self.lock:
                            self.sessions.pop(sid, None)
                        old.close()
                broker = acp_mcp.Broker(directory, specs)
                ctl = control.Controller(directory, cwd, locked=True)
                try:
                    known = acp_mcp.servers(session.load_settings(), directory)
                    names = [name for name, spec in known.items() if not spec.get("_acp_removed")]
                    ctl.mcp_names = names
                    if load and not ctl.fresh:
                        ctl.mcp_refresh = ("<context>\nMCP connections have been refreshed for this session. "
                                           "The current server list replaces the earlier list.\n"
                                           + (mcp.note(names, session.own_command() + " mcp") if names
                                              else "No MCP servers.") + "\n</context>")
                    conv = Conversation(ctl, broker, self.write)
                    conv.align_effort(locked=True)
                    conv.snapshot_config()
                    conv.models, conv.discover_key = self.initial_models(ctl.agent.cfg)
                except Exception:
                    if conv is None:
                        ctl.closed = True
                        ctl.suggestions.cancel()
                    raise
            if load:
                conv.replay()
            with conv.ctl.lock, conv.lock:
                options = conv.config_options()
                result = {"configOptions": options} if load else {"sessionId": directory.name, "configOptions": options}
                with self.lock:
                    if self.closed:
                        raise RpcError(ERR_BUSY, "ACP server is closing.")
                    self.sessions[directory.name] = conv
                    conv.published = True
                    self.write({"jsonrpc": "2.0", "id": rid, "result": result})
                    self.pending.discard(rid)
        except SessionBusy:
            raise RpcError(ERR_BUSY, "Session is running in another Freehand process.") from None
        except Exception:
            if conv is not None:
                conv.close()
            elif broker is not None:
                broker.close()
            raise
        self.start_discovery(conv)
        return {}

    def initial_models(self, cfg: dict[str, Any]) -> tuple[list[str], tuple[str, ...] | None]:
        """Models available without network I/O, plus a discovery key when live listing should run off-thread."""
        current = cfg.get("model") if isinstance(cfg.get("model"), str) else ""
        saved = connections.saved_models(cfg)
        if saved is not None:
            return clean_models(saved, current), None
        key = ui.models_key(cfg)
        with self.lock:
            cached = self.discovered.get(key)
        if cached is not None:
            return clean_models(cached, current), None
        fallback = ([name for name in cfg["model_options"] if isinstance(name, str) and name]
                    if isinstance(cfg.get("model_options"), dict) else [])
        discover = key if session.credentials_problem(cfg) is None else None
        return clean_models(fallback, current), discover

    def _apply_discovered(self, conv: Conversation, key: tuple[str, ...], found: list[str]) -> None:
        with conv.ctl.lock, conv.lock:
            if conv.closed or conv.ctl.closed or not conv.published or conv.discover_key != key:
                return
            current = conv.ctl.agent.cfg.get("model")
            updated = clean_models(found, current if isinstance(current, str) else "")
            if updated != conv.models:
                conv.models = updated
                conv.update(sessionUpdate="config_option_update", configOptions=conv.config_options())

    def start_discovery(self, conv: Conversation) -> None:
        """Discover provider models off the stdio loop so slow endpoints cannot delay session/cancel."""
        emit_now: tuple[Conversation, tuple[str, ...], list[str]] | None = None
        with self.lock:
            key = conv.discover_key
            if self.closed or key is None or conv.closed:
                return
            if key in self.discovered:
                emit_now = (conv, key, list(self.discovered[key]))
            elif key not in self.discovering:
                self.discovering.add(key)
                cfg = copy.deepcopy(conv.ctl.agent.cfg)
            else:
                return
        if emit_now is not None:
            self._apply_discovered(*emit_now)
            return

        def fetch() -> None:
            try:
                found = clean_models(ui.list_models(cfg))
            except Exception:  # noqa: BLE001  (discovery failure must not break open sessions or echo errors)
                found = []
            with self.lock:
                self.discovering.discard(key)
                if self.closed or not found:
                    return
                self.discovered[key] = found
                targets = [c for c in self.sessions.values() if c.published and c.discover_key == key]
            for target in targets:
                self._apply_discovered(target, key, found)

        threading.Thread(target=fetch, name="freehand-acp-models", daemon=True).start()

    def close(self) -> None:
        with self.lock:
            self.closed = True
            convs = list(self.sessions.values())
            self.sessions.clear()
        for conv in convs:
            conv.cancel()
        for conv in convs:
            conv.close()


class Stdio:
    """Bounded output: memory stays bounded however slowly the client reads, and a client that stops reading holds up a
    sender (and with it a cancellation) for at most STALL_S, after which it counts as gone."""
    STALL_S = 5                      # how long the client may leave one message unread before it counts as gone

    def __init__(self):
        self.queue: queue.Queue[bytes] = queue.Queue(maxsize=128)
        self.stopped = threading.Event()
        self.done = threading.Event()
        self.thread = threading.Thread(target=self.write, name="freehand-acp-stdout", daemon=True)
        self.thread.start()

    def send(self, msg: dict[str, Any]) -> None:
        if self.stopped.is_set():
            return
        data = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
        # A burst, such as the replay of a long session on session/load, outruns the writer even while the client
        # reads: wait for room. write() decides when the client has stopped reading, and sets stopped then.
        while not self.stopped.is_set():
            with contextlib.suppress(queue.Full):
                self.queue.put(data, timeout=.1)
                return

    def write(self) -> None:
        fd = sys.stdout.fileno()
        os.set_blocking(fd, False)
        try:
            while not self.stopped.is_set():
                try:
                    data = memoryview(self.queue.get(timeout=.1))
                except queue.Empty:
                    if self.done.is_set():
                        return
                    continue
                deadline = time.monotonic() + self.STALL_S
                while data and not self.stopped.is_set():
                    if time.monotonic() > deadline:
                        self.stopped.set()
                        break
                    if select.select([], [fd], [], .1)[1]:
                        try:
                            data = data[os.write(fd, data):]
                        except BlockingIOError:
                            continue
        except OSError:
            pass
        finally:
            self.stopped.set()                 # however the writer ends, no sender is left waiting for room


def run(overrides: dict[str, Any] | None = None) -> int:
    wire = Stdio()
    server = Server(wire.send, overrides)
    buffer = b""
    previous = signal.getsignal(signal.SIGTERM)

    def stop(*_: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    try:
        fd = sys.stdin.fileno()
        while not wire.stopped.is_set():
            if not select.select([fd], [], [], .1)[0]:
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            buffer += chunk
            while b"\n" in buffer:
                raw, buffer = buffer.split(b"\n", 1)
                if len(raw) > MAX_BYTES:
                    raise RpcError(-32600, "ACP message exceeds 16 MiB.")
                server.receive(raw)
            if len(buffer) > MAX_BYTES:
                raise RpcError(-32600, "ACP message exceeds 16 MiB.")
    except RpcError as exc:
        wire.send({"jsonrpc": "2.0", "id": None, "error": {"code": exc.code, "message": exc.message}})
    except (KeyboardInterrupt, BrokenPipeError):
        pass
    finally:
        with contextlib.suppress(KeyboardInterrupt):
            server.close()
        wire.done.set()
        wire.thread.join(6)
        signal.signal(signal.SIGTERM, previous)
    return 0
