"""MCP tools in agent sessions and via `freehand mcp tools` / `freehand mcp call`.

Agent sessions discover tools on demand and keep each connection open between calls. The CLI can also share a
persistent stdio server when explicitly configured to do so.

Servers are named under "mcp_servers" in ~/.freehand/config.json:

    {"mcp_servers": {"files": {"command": "npx", "args": ["-y", "some-mcp-server"], "env": {"TOKEN": "${MY_TOKEN}"}},
                     "docs":  {"url": "https://example.com/mcp", "headers": {"Authorization": "Bearer ${DOCS_TOKEN}"}}}}

A server with "command" is spoken to over its standard input and output; one with "url" is
spoken to over HTTP (the streamable HTTP transport: a POST per message, answered as JSON or as an event stream).
`${NAME}` in env and headers is taken from the environment, so no secret has to be in the file. A repository cannot
add servers: like every setting, they are the person's own.

Standard library only. This client asks for tools and nothing else: a server's own requests (sampling, roots,
elicitation) are answered "not supported".
"""
from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any, Callable

from freehand import __version__
from freehand.runtime import auth

PROTOCOL = "2025-06-18"
TIMEOUT_S = 120.0
DAEMON_IDLE_S = 300.0
_SAFE_EXT = re.compile(r"^[a-z0-9]{1,10}$")


class McpError(Exception):
    """What went wrong with a server, in words for whoever ran the command."""


class McpRpcError(McpError):
    """The server rejected a request without losing the connection."""


def expand(value: Any) -> str:
    """`${NAME}` from the environment; a name that is not set becomes nothing."""
    return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", lambda m: os.environ.get(m.group(1), ""), str(value))


def servers(settings: dict[str, Any]) -> dict[str, dict[str, Any]]:
    found = settings.get("mcp_servers")
    return {str(k): v for k, v in found.items() if isinstance(v, dict) and (v.get("command") or v.get("url"))} \
        if isinstance(found, dict) else {}


def describe(spec: dict[str, Any]) -> str:
    if spec.get("url"):
        return str(spec["url"])
    return " ".join([str(spec["command"]), *map(str, spec.get("args") or [])])


# ---- transports --------------------------------------------------------------------------------------------------- #
class Stdio:
    """A server started as a process: one JSON message per line, in and out."""

    def __init__(self, spec: dict[str, Any]) -> None:
        env = {**os.environ, **{str(k): expand(v) for k, v in (spec.get("env") or {}).items()}}
        argv = [str(spec["command"]), *map(str, spec.get("args") or [])]
        try:
            self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                         env=env, cwd=spec.get("cwd") or None)
        except OSError as exc:
            raise McpError(f"could not start `{' '.join(argv)}` ({exc.strerror or exc})") from None
        self.inbox: queue.Queue[Any] = queue.Queue()
        self.errors: deque[str] = deque(maxlen=40)
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._drain, daemon=True).start()

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for raw in self.proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                message = json.loads(line)
                if isinstance(message, dict):
                    self.inbox.put(message)
                else:
                    self.errors.append(line)
            except ValueError:                       # a server that prints something else on stdout: not a message
                self.errors.append(line)
        self.inbox.put(None)

    def _drain(self) -> None:
        assert self.proc.stderr is not None
        for raw in self.proc.stderr:
            self.errors.append(raw.decode("utf-8", "replace").rstrip())

    def said(self) -> str:
        tail = "\n".join(self.errors).strip()
        return f"; it said:\n{tail[-2000:]}" if tail else ""

    def send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        try:
            self.proc.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError):
            raise McpError("the server stopped" + self.said()) from None

    def receive(self, timeout: float) -> dict[str, Any]:
        try:
            message = self.inbox.get(timeout=timeout)
        except queue.Empty:
            raise McpError(f"no answer from the server in {timeout:g} seconds" + self.said()) from None
        if message is None:
            try:
                self.proc.wait(min(timeout, 0.1))
            except subprocess.TimeoutExpired:
                raise McpError("the server closed its output before replying" + self.said()) from None
            raise McpError(f"the server stopped (exit status {self.proc.returncode})" + self.said())
        return message

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(3)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()


class Http:
    """A server at a URL: each message is a POST; its answer is one JSON message, or an event stream of them."""

    def __init__(self, spec: dict[str, Any]) -> None:
        self.url = str(spec["url"])
        self.headers = {str(k): expand(v) for k, v in (spec.get("headers") or {}).items()}
        self.session: str | None = None
        self.version: str | None = None
        self.inbox: deque[dict[str, Any]] = deque()
        self.timeout = TIMEOUT_S

    def send(self, message: dict[str, Any]) -> None:
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   "User-Agent": f"freehand/{__version__}", **self.headers}
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        if self.version:
            headers["MCP-Protocol-Version"] = self.version
        req = urllib.request.Request(self.url, data=json.dumps(message).encode("utf-8"), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                self.session = resp.headers.get("Mcp-Session-Id") or self.session
                kind = (resp.headers.get("Content-Type") or "").split(";")[0].strip()
                if kind == "text/event-stream":
                    data: list[str] = []
                    wanted = message.get("id") if "method" in message else None
                    for raw in resp:
                        line = raw.decode("utf-8", "replace").rstrip("\r\n")
                        if line.startswith("data:"):
                            data.append(line[5:].lstrip())
                        elif not line and data:
                            self._take("\n".join(data))
                            data = []
                            if wanted is not None and any(m.get("id") == wanted and "method" not in m
                                                         and ("result" in m or "error" in m) for m in self.inbox):
                                break
                    if data:
                        self._take("\n".join(data))
                else:
                    body = resp.read()
                    if body.strip():
                        self._take(body.decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500].strip()
            raise McpError(f"the server answered HTTP {exc.code}" + (f": {detail}" if detail else "")) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise McpError(f"could not reach {self.url} ({getattr(exc, 'reason', exc)})") from None

    def _take(self, text: str) -> None:
        try:
            parsed = json.loads(text)
        except ValueError:
            return
        self.inbox.extend(m for m in (parsed if isinstance(parsed, list) else [parsed]) if isinstance(m, dict))

    def receive(self, timeout: float) -> dict[str, Any]:
        if not self.inbox:
            raise McpError("the server's answer did not hold the reply that was asked for")
        return self.inbox.popleft()

    def close(self) -> None:
        pass


# ---- client ------------------------------------------------------------------------------------------------------- #
class Client:
    def __init__(self, name: str, spec: dict[str, Any], timeout: float = TIMEOUT_S) -> None:
        self.name, self.timeout, self.n = name, timeout, 0
        self.transport: Any = Http(spec) if spec.get("url") else Stdio(spec)
        if isinstance(self.transport, Http):
            self.transport.timeout = timeout

    def __enter__(self) -> "Client":
        try:
            hello = self.request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                                "clientInfo": {"name": "freehand", "version": __version__}})
            if isinstance(self.transport, Http):
                self.transport.version = str(hello.get("protocolVersion") or PROTOCOL)
            self.transport.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except BaseException:
            self.transport.close()
            raise
        return self

    def __exit__(self, *exc: Any) -> None:
        self.transport.close()

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self.n += 1
        wanted = self.n
        self.transport.send({"jsonrpc": "2.0", "id": wanted, "method": method,
                             **({"params": params} if params else {})})
        while True:
            message = self.transport.receive(self.timeout)
            if "method" in message:                  # the server's own request or notification, not our answer
                if "id" in message:
                    reply = ({"result": {}} if message["method"] == "ping" else
                             {"error": {"code": -32601, "message": "not supported by this client"}})
                    self.transport.send({"jsonrpc": "2.0", "id": message["id"], **reply})
                continue
            if message.get("id") != wanted:
                continue
            if message.get("error"):
                err = message["error"]
                raise McpRpcError(str(err.get("message") if isinstance(err, dict) else err))
            result = message.get("result")
            return result if isinstance(result, dict) else {}

    def tools(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        cursor = None
        cursors: set[str] = set()
        for _ in range(50):                          # pages; no real server has this many
            page = self.request("tools/list", {"cursor": cursor} if cursor else None)
            found += [t for t in page.get("tools") or [] if isinstance(t, dict) and t.get("name")]
            cursor = page.get("nextCursor")
            if not cursor:
                break
            if not isinstance(cursor, str) or cursor in cursors:
                raise McpError("the server returned an invalid or repeated tools/list cursor")
            cursors.add(cursor)
        else:
            raise McpError("the server's tool list exceeded 50 pages; the list is incomplete")
        return found

    def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return self.request("tools/call", {"name": tool, "arguments": arguments})


def _socket_path(name: str, spec: dict[str, Any]) -> Path:
    """Stable Unix socket path for a persistent stdio server (changes when its command, args or env change)."""
    sig = hashlib.sha256(json.dumps({
        "command": spec.get("command"), "args": spec.get("args") or [],
        "cwd": spec.get("cwd"), "env": {str(k): expand(v) for k, v in sorted((spec.get("env") or {}).items())},
    }, sort_keys=True).encode("utf-8")).hexdigest()[:12]
    root = auth.home() / "mcp"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Unix socket paths are limited (~104 bytes on macOS), so keep the basename short.
    short = re.sub(r"[^A-Za-z0-9_.-]", "_", name)[:20]
    path = root / f"{short}-{sig}.sock"
    if len(os.fsencode(path)) > 96:
        path = Path(tempfile.gettempdir()) / f"fh-mcp-{os.getuid() if hasattr(os, 'getuid') else 0}-{sig}.sock"
    return path


def _sock_call(sock_path: Path, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(str(sock_path))
        s.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        s.shutdown(socket.SHUT_WR)
        chunks: list[bytes] = []
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
    raw = b"".join(chunks).decode("utf-8", "replace").strip()
    if not raw:
        raise McpError("the persistent MCP proxy closed without answering")
    data = json.loads(raw)
    if data.get("error"):
        raise McpError(str(data["error"]))
    return data


def serve_daemon(name: str, spec: dict[str, Any], idle_s: float = DAEMON_IDLE_S) -> int:
    """Keep one stdio MCP server alive behind a 0600 Unix domain socket until idle for *idle_s* seconds."""
    if not hasattr(socket, "AF_UNIX"):
        return 1
    sock_path = _socket_path(name, spec)
    sock_path.unlink(missing_ok=True)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old_umask = os.umask(0o177)
    try:
        srv.bind(str(sock_path))
        os.chmod(sock_path, 0o600)
    finally:
        os.umask(old_umask)
    srv.listen(16)
    srv.settimeout(1.0)
    lock = threading.Lock()
    last_active = time.time()
    try:
        with Client(name, {**spec, "persistent": False}) as client:
            while time.time() - last_active < idle_s:
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                last_active = time.time()
                with conn:
                    conn.settimeout(TIMEOUT_S)
                    buf = b""
                    while not buf.endswith(b"\n"):
                        chunk = conn.recv(65536)
                        if not chunk:
                            break
                        buf += chunk
                    try:
                        req = json.loads(buf.decode("utf-8", "replace") or "{}")
                        op = req.get("op")
                        with lock:
                            if op == "ping":
                                reply: dict[str, Any] = {"ok": True}
                            elif op == "tools":
                                reply = {"tools": client.tools()}
                            elif op == "call":
                                reply = {"result": client.call(str(req.get("tool") or ""),
                                                               dict(req.get("arguments") or {}))}
                            elif op == "stop":
                                conn.sendall(b'{"ok":true}\n')
                                break
                            else:
                                reply = {"error": f"unknown op {op!r}"}
                    except Exception as exc:  # noqa: BLE001
                        reply = {"error": str(exc) or exc.__class__.__name__}
                    try:
                        conn.sendall((json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8"))
                    except OSError:
                        pass
                last_active = time.time()
    finally:
        srv.close()
        sock_path.unlink(missing_ok=True)
    return 0


class PersistentClient:
    """Talks to a persistent stdio MCP daemon (starting it on demand); same interface as Client."""

    def __init__(self, name: str, spec: dict[str, Any], timeout: float = TIMEOUT_S) -> None:
        self.name, self.spec, self.timeout = name, spec, timeout
        self.sock = _socket_path(name, spec)

    def _ensure(self) -> None:
        if self.sock.exists():
            try:
                _sock_call(self.sock, {"op": "ping"}, timeout=2.0)
                return
            except (OSError, McpError, ValueError):
                self.sock.unlink(missing_ok=True)
        subprocess.Popen([sys.executable, "-m", "freehand", "mcp", "_daemon", self.name],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        deadline = time.time() + min(15.0, self.timeout)
        while time.time() < deadline:
            if self.sock.exists():
                try:
                    _sock_call(self.sock, {"op": "ping"}, timeout=2.0)
                    return
                except (OSError, McpError, ValueError):
                    pass
            time.sleep(0.05)
        raise McpError("the persistent server did not start in time")

    def __enter__(self) -> "PersistentClient":
        self._ensure()
        return self

    def __exit__(self, *exc: Any) -> None:
        pass

    def tools(self) -> list[dict[str, Any]]:
        return list(_sock_call(self.sock, {"op": "tools"}, self.timeout).get("tools") or [])

    def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return dict(_sock_call(self.sock, {"op": "call", "tool": tool, "arguments": arguments},
                               self.timeout).get("result") or {})


def open_client(name: str, spec: dict[str, Any], timeout: float = TIMEOUT_S) -> Any:
    """Use PersistentClient when *spec* opts into persistent stdio mode on a POSIX host, else a fresh Client."""
    if spec.get("persistent") and not spec.get("url") and hasattr(socket, "AF_UNIX"):
        return PersistentClient(name, spec, timeout=timeout)
    return Client(name, spec, timeout=timeout)


def result_text(result: dict[str, Any], save_dir: Path | None = None) -> str:
    """A tool's result as text: its text parts, and for anything else (an image, a resource) where it was saved or
    what it is."""
    import base64
    out: list[str] = []
    for part in result.get("content") or []:
        if not isinstance(part, dict):
            continue
        kind = part.get("type")
        if kind == "text":
            out.append(str(part.get("text", "")))
        elif kind in ("image", "audio") and part.get("data"):
            mime = str(part.get("mimeType") or "application/octet-stream")
            subtype = mime.split("/", 1)[1] if "/" in mime else mime
            raw_ext = subtype.split("+", 1)[0].split(";", 1)[0].strip().lower()
            ext = raw_ext if _SAFE_EXT.fullmatch(raw_ext) else "bin"
            folder = save_dir or Path(tempfile.mkdtemp(prefix="freehand-mcp-"))
            path = folder / f"{kind}-{len(out) + 1}.{ext}"
            try:
                path.write_bytes(base64.b64decode(part["data"]))
                out.append(f"[{kind} ({mime}) saved to {path}]")
            except (OSError, ValueError) as exc:
                out.append(f"[{kind} ({mime}) could not be saved: {exc}]")
        elif kind == "resource" and isinstance(part.get("resource"), dict):
            res = part["resource"]
            out.append(str(res.get("text")) if res.get("text") is not None else f"[resource {res.get('uri')}]")
        elif kind == "resource_link":
            out.append(f"[resource {part.get('uri')}]")
        else:
            out.append(json.dumps(part, ensure_ascii=False))
    if not out and result.get("structuredContent") is not None:
        out.append(json.dumps(result["structuredContent"], ensure_ascii=False, indent=1))
    return "\n".join(out)


def note(names: list[str]) -> str:
    """Give the model the configured aliases without eagerly loading their tools."""
    return ("<mcp_servers>\nMCP servers configured by the person. Use the native `mcp_list_tools` tool to discover "
            "a server's tools, then call them directly. Calls to a server share one connection in this session.\n"
            + "\n".join(f"- {n}" for n in names) + "\n</mcp_servers>")


class Toolbox:
    """Model-facing discovery and dispatch, with private connections owned by one agent session."""

    def __init__(self, settings: Callable[[], dict[str, Any]]) -> None:
        self.settings = settings
        self.known: dict[str, dict[str, Any]] = {}
        self.clients: dict[str, Client] = {}
        self.discovered: dict[str, dict[str, dict[str, Any]]] = {}
        self.native: dict[str, tuple[str, str, dict[str, Any]]] = {}

    def refresh(self) -> None:
        known = servers(self.settings())
        changed = {name for name, spec in self.known.items() if spec != known.get(name)}
        for name in changed:
            self.disconnect(name)
            self.discovered.pop(name, None)
            self.native = {alias: tool for alias, tool in self.native.items() if tool[0] != name}
        self.known = known

    def disconnect(self, name: str) -> None:
        client = self.clients.pop(name, None)
        if client is not None:
            client.transport.close()

    def close(self) -> None:
        for name in list(self.clients):
            self.disconnect(name)

    def client(self, name: str) -> Client:
        if name not in self.clients:
            # A shell daemon can be shared across conversations; native terminal IDs must not be.
            self.clients[name] = Client(name, self.known[name]).__enter__()
        return self.clients[name]

    @staticmethod
    def spec(name: str, description: str, parameters: dict[str, Any]) -> dict[str, Any]:
        return {"type": "function", "name": name, "description": description, "parameters": parameters}

    def specs(self) -> list[dict[str, Any]]:
        self.refresh()
        if not self.known:
            return []
        server = {"type": "string", "enum": list(self.known)}
        return [
            self.spec("mcp_list_tools", "Discover the native tools of one configured MCP server, without running a "
                      "shell command. Subsequent calls share the server connection.",
                      {"type": "object", "properties": {"server": server}, "required": ["server"],
                       "additionalProperties": False}),
            self.spec("mcp_call_tool", "Call a discovered MCP tool if it is not exposed by name. Prefer calling the "
                      "named tool directly when it is available.",
                      {"type": "object", "properties": {"server": server, "tool": {"type": "string"},
                        "arguments": {"type": "object", "additionalProperties": True}},
                       "required": ["server", "tool", "arguments"], "additionalProperties": False}),
            *(tool[2] for tool in self.native.values()),
        ]

    def discover(self, server: str) -> str:
        tools = {t["name"]: t for t in self.client(server).tools() if isinstance(t["name"], str)}
        self.discovered[server] = tools
        self.native = {alias: tool for alias, tool in self.native.items() if tool[0] != server}
        found = []
        for name, tool in tools.items():
            raw = f"mcp__{server}__{name}"
            alias = re.sub(r"[^a-zA-Z0-9_-]", "_", raw)[:64]
            if alias in self.native or alias != raw:
                alias = alias[:53] + "_" + hashlib.sha256(json.dumps([server, name]).encode()).hexdigest()[:10]
            schema = tool.get("inputSchema")
            description = str(tool.get("description") or name)
            # Keep room for built-ins and provider limits. Anything not directly representable is still callable.
            object_schema = (isinstance(schema, dict) and schema.get("type") == "object"
                             and not {"anyOf", "oneOf", "allOf", "not", "enum"}.intersection(schema))
            if len(self.native) < 64 and alias not in self.native and object_schema:
                spec = self.spec(alias, f"{server}: {description}", schema)
                self.native[alias] = (server, name, spec)
                found.append({"name": name, "native_tool": alias})
            else:
                found.append({"name": name, "description": description, "inputSchema": schema})
        return json.dumps({"server": server, "tools": found}, ensure_ascii=False)

    def label(self, name: str, args: Any) -> str | None:
        if name in self.native:
            server, tool, _ = self.native[name]
            return f"{server}.{tool}"
        if not isinstance(args, dict):
            args = {}
        server, tool = args.get("server"), args.get("tool")
        if name == "mcp_list_tools":
            return f"{server}.list_tools" if isinstance(server, str) and server in self.known else "list_tools"
        if name == "mcp_call_tool":
            if isinstance(server, str) and isinstance(tool, str) and tool in self.discovered.get(server, {}):
                return f"{server}.{tool}"
            return "call_tool"
        return None

    def execute(self, name: str, args: dict[str, Any]) -> tuple[str, bool]:
        """Return the text for the model and the protocol outcome for the UI."""
        self.refresh()
        if name in self.native:
            server, tool, _ = self.native[name]
        elif name in ("mcp_list_tools", "mcp_call_tool"):
            server = args.get("server")
            if not isinstance(server, str) or server not in self.known:
                return "Unknown MCP server. Configured servers: " + ", ".join(self.known), False
            if name == "mcp_list_tools":
                tool = None
            else:
                tool, args = args.get("tool"), args.get("arguments")
                if not isinstance(tool, str) or tool not in self.discovered.get(server, {}):
                    return f"MCP: discover {server}'s tools with mcp_list_tools first.", False
                if not isinstance(args, dict):
                    return "MCP: arguments must be a JSON object.", False
        else:
            return f"unknown tool {name}", False
        try:
            if tool is None:
                return self.discover(server), True
            result = self.client(server).call(tool, args)
            text = result_text(result) or "[No content returned]"
            ok = not result.get("isError")
            return (text if ok else "MCP tool returned an error: " + text), ok
        except McpRpcError:
            return f"MCP server {server} rejected the request; the connection is still open.", False
        except (McpError, OSError, ValueError):
            # Transport error text can contain a credential from stderr, an argv, or an HTTP response.
            self.disconnect(server)
            return f"MCP request to {server} failed. Its connection was closed; any remote session IDs may be stale.", False
