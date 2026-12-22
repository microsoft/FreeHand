"""MCP servers, reached from the command line: `freehand mcp tools <server>`, `freehand mcp call <server> <tool>`.

Freehand gives the model one tool, bash, and that does not change here. A session whose person has set up MCP
servers is told their names and these two commands in its first message; the model lists a server's tools when it
wants them and calls one like any other command. No tool schema is in the context until the model asks for it.

Servers are named under "mcp_servers" in ~/.freehand/config.json:

    {"mcp_servers": {"files": {"command": "npx", "args": ["-y", "some-mcp-server"], "env": {"TOKEN": "${MY_TOKEN}"}},
                     "docs":  {"url": "https://example.com/mcp", "headers": {"Authorization": "Bearer ${DOCS_TOKEN}"}}}}

A server with "command" is started for each call and spoken to over its standard input and output; one with "url" is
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
import secrets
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
from typing import Any

from freehand import __version__
from freehand.runtime import auth, osutil, pylaunch

PROTOCOL = "2025-06-18"
TIMEOUT_S = 120.0
EXTENSION = "io.modelcontextprotocol/ui"     # MCP Apps (SEP-1865): a server may answer with an HTML resource
APP_MIME = "text/html;profile=mcp-app"
SKILLS_EXTENSION = "io.modelcontextprotocol/skills"  # MCP Skills (SEP-2640): instructions a server offers
SKILL_MAX_RESOURCES = 512                  # SEP-2640's ceiling for one skill's resources, SKILL.md included
SKILL_MAX_BYTES = 16 * 1024 * 1024         # ... and their total size in bytes
TRUST_SETTING = "mcp_skill_trust"          # the person's grants, beside "mcp_servers" in config.json
DEFAULT_APP_MAX = 15_000_000                 # a UI resource's ceiling, unless the person sets mcp_app_max_bytes
DAEMON_IDLE_S = 300.0
# A widget's structured answer lives in a temporary directory the OS reclaims; the grant is the only way to it, so
# a path never travels through the marker, the model's context or the page.
ANSWER_SUBDIR = "freehand-mcp-answers"
GRANT_RE = re.compile(r"^[A-Za-z0-9_-]{32,64}$")
_SAFE_EXT = re.compile(r"^[a-z0-9]{1,10}$")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would re-send the configured headers to whatever address a redirect names; a redirect is an error."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


class McpError(Exception):
    """What went wrong with a server, in words for whoever ran the command; `code` keeps the JSON-RPC number."""

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


class McpTimeout(McpError):
    pass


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
        value = str if spec.get("_literal") else expand
        env = {**os.environ, **{str(k): value(v) for k, v in (spec.get("env") or {}).items()}}
        argv = [str(spec["command"]), *map(str, spec.get("args") or [])]
        try:
            self.proc = subprocess.Popen(osutil.resolve_command(argv), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, env=env, cwd=spec.get("cwd") or None,
                                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            raise McpError(f"could not start `{' '.join(argv)}` ({exc.strerror or exc})") from None
        self.inbox: queue.Queue[Any] = queue.Queue()
        self.errors: deque[str] = deque(maxlen=40)
        self._broken = False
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
        self._broken = True
        self.inbox.put(None)

    def _drain(self) -> None:
        assert self.proc.stderr is not None
        for raw in self.proc.stderr:
            self.errors.append(raw.decode("utf-8", "replace").rstrip())

    def said(self) -> str:
        tail = "\n".join(self.errors).strip()
        return f"; it said:\n{tail[-2000:]}" if tail else ""

    def alive(self) -> bool:
        return self.proc.poll() is None and not self._broken

    def send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        try:
            self.proc.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError):
            self._broken = True
            raise McpError("the server stopped" + self.said()) from None

    def receive(self, timeout: float) -> dict[str, Any]:
        try:
            message = self.inbox.get(timeout=timeout)
        except queue.Empty:
            raise McpError(f"no answer from the server in {timeout:g} seconds" + self.said()) from None
        if message is None:
            self.inbox.put(None)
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
        value = str if spec.get("_literal") else expand
        self.headers = {str(k): value(v) for k, v in (spec.get("headers") or {}).items()}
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
            with _OPENER.open(req, timeout=self.timeout) as resp:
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
            if exc.code in (301, 302, 303, 307, 308):
                where = exc.headers.get("Location") or "another address"
                raise McpError(f"the server redirected (HTTP {exc.code}) to {where}; redirects are not followed, "
                               "because the configured headers are for this address only. Check the complete "
                               "endpoint with the service provider before changing the server's url") from None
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
        self.ui = False                      # the server acknowledged the MCP Apps extension in its initialize answer
        self.skills_ext = False              # ... nor the skills extension (SEP-2640)
        self.transport: Any = Http(spec) if spec.get("url") else Stdio(spec)
        if isinstance(self.transport, Http):
            self.transport.timeout = timeout

    def __enter__(self) -> "Client":
        try:
            hello = self.request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {
                                                    "extensions": {EXTENSION: {"mimeTypes": [APP_MIME]},
                                                        SKILLS_EXTENSION: {}}},
                                                "clientInfo": {"name": "freehand", "version": __version__}})
            offered = (hello.get("capabilities") or {}).get("extensions")
            self.ui = isinstance(offered, dict) and EXTENSION in offered
            self.skills_ext = isinstance(offered, dict) and SKILLS_EXTENSION in offered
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
                raise McpError(str(err.get("message") if isinstance(err, dict) else err),
                               err.get("code") if isinstance(err, dict) else None)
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

    def read(self, uri: str) -> dict[str, Any]:
        return _capped(self.request("resources/read", {"uri": uri}))

    def list_skills(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        cursor = None
        cursors: set[str] = set()
        for _ in range(50):                          # pages; no real server has this many
            page = self.request("skills/list", {"cursor": cursor} if cursor else None)
            found += [s for s in page.get("skills") or [] if isinstance(s, dict) and s.get("uri")]
            cursor = page.get("nextCursor")
            if not cursor:
                break
            if not isinstance(cursor, str) or cursor in cursors:
                raise McpError("the server returned an invalid or repeated skills/list cursor")
            cursors.add(cursor)
        else:
            raise McpError("the server's skill list exceeded 50 pages; the list is incomplete")
        return found

    def get_skill(self, uri: str) -> dict[str, Any]:
        """One skill's entry. The response carries it under ``result.skill``; returning the whole
        response would hand callers an envelope where they expect an entry, and they would read a
        missing ``uri`` off it and refuse a skill the server served correctly."""
        result = self.request("skills/get", {"uri": uri})
        entry = result.get("skill") if isinstance(result, dict) else None
        if not isinstance(entry, dict) or not entry.get("uri"):
            raise McpError("the server's skills/get response carried no skill entry")
        return entry


class ResourceTooLarge(McpError):
    """A resource past the ceiling: refused rather than truncated, because a widget is rendered whole."""


def _capped(result: dict[str, Any]) -> dict[str, Any]:
    """Refuse a resource past the ceiling: a server's markup must not fill this machine's memory."""
    contents = [c for c in (result.get("contents") or []) if isinstance(c, dict)]
    size = sum(len(str(c.get("text") or "")) + len(str(c.get("blob") or "")) * 3 // 4 for c in contents)
    ceiling = app_max_bytes()
    if size > ceiling:
        raise ResourceTooLarge(f"the resource is about {size:,} bytes, past the {ceiling:,}-byte ceiling for one "
                               "(`mcp_app_max_bytes` in config.json)")
    return result


def app_max_bytes() -> int:
    """What one resource may hold: the person's own setting beside the servers, or the default."""
    from freehand import session
    raw = session.read_settings().get("mcp_app_max_bytes")
    return int(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0 else DEFAULT_APP_MAX


def view_same_origin() -> bool:
    """Whether a widget's view keeps its own origin on the previews origin: the person's setting beside the
    servers, and off by default. The opaque view is what the proxy pattern asks for; a view that frames pages of
    its own — open-artifacts' Shell, which fetches same-origin — needs the real origin to boot, and only the
    person grants it."""
    from freehand import session
    return session.read_settings().get("mcp_app_view_same_origin") is True


def resource_document(result: dict[str, Any]) -> tuple[str, str]:
    """A resources/read answer as (text, mime type): its text parts, or its blob decoded."""
    import base64

    contents = [c for c in (result.get("contents") or []) if isinstance(c, dict)]
    text = next((str(c["text"]) for c in contents if c.get("text") is not None), None)
    mime = next((str(c["mimeType"]) for c in contents if c.get("mimeType")), "text/plain")
    if text is None:
        blob = next((str(c["blob"]) for c in contents if c.get("blob")), "")
        try:
            text = base64.b64decode(blob).decode("utf-8", "replace")
        except (ValueError, TypeError):
            text = ""
    return text, mime


def resource_raw(result: dict[str, Any]) -> bytes:
    """A resources/read answer's bytes before any decoding: what a manifest's digest is taken over."""
    import base64

    contents = [c for c in (result.get("contents") or []) if isinstance(c, dict)]
    text = next((str(c["text"]) for c in contents if c.get("text") is not None), None)
    if text is not None:
        return text.encode("utf-8")
    blob = next((str(c["blob"]) for c in contents if c.get("blob")), "")
    try:
        return base64.b64decode(blob)
    except (ValueError, TypeError):
        return b""


def check_skill_limits(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """A skill's file list, refused past the skills extension's ceilings before anything is read. A skill served
    dynamically carries no list, so it has nothing to check against and returns none."""
    resources = entry.get("resources")
    if resources == "dynamic":
        return []
    if not isinstance(resources, list) or not resources:
        raise McpError("the skill declares no files, so its manifest cannot be trusted")
    if len(resources) > SKILL_MAX_RESOURCES:
        raise McpError(f"the skill names {len(resources)} files, past the {SKILL_MAX_RESOURCES}-file limit of the "
                       "skills extension")
    total = 0
    for item in resources:
        size = item.get("size") if isinstance(item, dict) else None
        total += int(size) if isinstance(size, (int, float)) and not isinstance(size, bool) else 0
    if total > SKILL_MAX_BYTES:
        raise McpError(f"the skill totals {total:,} bytes, past the {SKILL_MAX_BYTES:,}-byte limit of the skills "
                       "extension")
    return [f for f in resources if isinstance(f, dict)]


def verify_skill_file(result: dict[str, Any], expected: dict[str, Any]) -> bytes:
    """One file checked against its manifest entry: a mismatch means the content is not what the listing promised,
    whatever else the listing says. What came back is returned as raw bytes."""
    raw = resource_raw(result)
    digest = str(expected.get("digest") or "").lower()
    size = expected.get("size")
    if (not digest.startswith("sha256:") or digest != f"sha256:{hashlib.sha256(raw).hexdigest()}"
            or (isinstance(size, int) and not isinstance(size, bool) and size != len(raw))):
        raise McpError("what the server sent is not what its manifest promised: the size or SHA-256 differs")
    return raw


def _trust_table() -> dict[str, dict[str, Any]]:
    from freehand import session
    found = session.load_settings().get(TRUST_SETTING)
    return {str(k): v for k, v in found.items() if isinstance(v, dict)} if isinstance(found, dict) else {}


def trust_entry(server: str) -> dict[str, Any] | None:
    """The person's grant for *server*, or None when it was never granted or was revoked."""
    entry = _trust_table().get(server)
    return entry if isinstance(entry, dict) and entry.get("granted") else None


def trusted(server: str) -> bool:
    return trust_entry(server) is not None


def grant(server: str) -> None:
    """Record the person's grant: this server's skills may load, and every skill it held starts clean."""
    from freehand import session
    table = _trust_table()
    table[server] = {"granted": True, "pins": {}, "held": []}
    session.save_setting(TRUST_SETTING, table)


def revoke(server: str) -> bool:
    """Withdraw a grant and its pins; True when there was one to withdraw."""
    from freehand import session
    table = _trust_table()
    existed = table.pop(server, None) is not None
    session.save_setting(TRUST_SETTING, table)
    return existed


def pin_skill(server: str, uri: str, digest: str) -> None:
    """Remember what a loaded skill looked like, so a later swap can be told from the grant."""
    from freehand import session
    table = _trust_table()
    entry = table.get(server)
    if not isinstance(entry, dict):
        return
    entry.setdefault("pins", {})[uri] = digest
    session.save_setting(TRUST_SETTING, table)


def hold_skill(server: str, uri: str) -> None:
    """Quarantine one skill of a server: refused until the grant is made again."""
    from freehand import session
    table = _trust_table()
    entry = table.get(server)
    if not isinstance(entry, dict):
        return
    held = entry.setdefault("held", [])
    if uri not in held:
        held.append(uri)
    pins = entry.get("pins")
    if isinstance(pins, dict):
        pins.pop(uri, None)
    session.save_setting(TRUST_SETTING, table)


def held_skill(server: str, uri: str) -> bool:
    entry = _trust_table().get(server)
    return uri in (entry.get("held") or []) if isinstance(entry, dict) else False


def tool_ui(tool: dict[str, Any]) -> dict[str, Any]:
    """What a tool declares about a UI: the resource it names, and the domains its CSP allows."""
    meta = tool.get("_meta")
    ui = meta.get("ui") if isinstance(meta, dict) else None
    uri = str(ui.get("resourceUri") or "").strip() if isinstance(ui, dict) else ""
    if not uri:
        return {}
    csp = ui.get("csp")
    return {"resourceUri": uri, "csp": csp if isinstance(csp, dict) else {}}


def call_ui(client: Any, tool: str, result: dict[str, Any]) -> dict[str, Any]:
    """A call's UI metadata: what the result declared, or else what the tool's listing declared. The listing is
    consulted even when the server never acknowledged the extension, because a server can declare a UI resource on
    its tools without acking the extension — its declaration is the evidence, and the spec asks for the marker
    whenever a tool declares one. A listing the server cannot or will not answer costs the call nothing but the
    attempt: the call already succeeded, so the marker is what is lost, not the result."""
    meta = result.get("_meta")
    found = tool_ui({"_meta": {"ui": meta.get("ui")}}) if isinstance(meta, dict) else {}
    if not found:
        try:
            found = next((tool_ui(t) for t in client.tools() if t.get("name") == tool), {})
        except McpError:
            pass
    return found


def answers_dir() -> Path:
    """Where structured answers wait, private to this user and reclaimed by the OS when the machine is cleaned."""
    path = Path(tempfile.gettempdir()) / ANSWER_SUBDIR
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def write_answer(result: dict[str, Any]) -> str | None:
    """A widget's structured answer as a grant, or None when there is nothing worth keeping out of the context:
    a view renders from the structured content, and printing it would put a 17 kB diagram in the model's turn."""
    structured = result.get("structuredContent")
    if not isinstance(structured, (dict, list)):
        return None
    body = json.dumps(structured, ensure_ascii=False)
    if len(body.encode("utf-8")) > app_max_bytes():
        return None
    grant = secrets.token_urlsafe(24)
    try:
        (answers_dir() / f"{grant}.json").write_text(body, encoding="utf-8")
    except OSError:
        return None
    return grant


def read_answer(grant: str) -> str | None:
    """The answer a grant names. The grant is the whole of the path's name, so a caller can only ever reach a file
    this directory holds, and nothing here follows a path a server or a page supplied."""
    if not isinstance(grant, str) or not GRANT_RE.fullmatch(grant):
        return None
    try:
        return (answers_dir() / f"{grant}.json").read_text(encoding="utf-8")
    except OSError:
        return None


def ui_marker(server: str, tool: str, uri: str, answer: str | None = None) -> str:
    """The last line a call prints when its tool declared a resource, for a host to find in the output."""
    found: dict[str, Any] = {"server": server, "tool": tool, "uri": uri}
    if answer:
        found["answer"] = answer
    return "mcp-ui: " + json.dumps(found, ensure_ascii=False)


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
    if isinstance(timeout, bool) or not (0 < timeout < float("inf")):
        raise McpError("timeout must be a positive finite number")
    body = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    buf = bytearray()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        try:
            s.connect(str(sock_path))
            s.sendall(body)
            s.shutdown(socket.SHUT_WR)
            while chunk := s.recv(65536):
                buf.extend(chunk)
        except TimeoutError:
            raise McpTimeout(f"no answer from the server in {timeout:g} seconds") from None
        except OSError as exc:
            raise McpError(f"the persistent MCP proxy could not be reached ({exc.strerror or exc})") from None
    raw = buf.decode("utf-8", "replace").strip()
    if not raw:
        raise McpError("the persistent MCP proxy closed without answering")
    try:
        data = json.loads(raw)
    except ValueError:
        raise McpError("the persistent MCP proxy returned an invalid reply") from None
    if not isinstance(data, dict):
        raise McpError("the persistent MCP proxy returned an invalid reply")
    if data.get("error"):
        raise McpError(str(data["error"]))
    return data


def _client_alive(client: Client) -> bool:
    return client.transport.alive() if isinstance(client.transport, Stdio) else True


def _socket_id(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def _unlink_socket(path: Path, ident: tuple[int, int] | None) -> None:
    # Match device and inode so a dying daemon or racing client never removes a fresh daemon's socket.
    if ident is not None and _socket_id(path) == ident:
        path.unlink(missing_ok=True)


def serve_daemon(name: str, spec: dict[str, Any], idle_s: float = DAEMON_IDLE_S) -> int:
    """Keep one stdio MCP server alive behind a 0600 Unix domain socket until idle for *idle_s* seconds."""
    if not hasattr(socket, "AF_UNIX"):
        return 1
    sock_path = _socket_path(name, spec)
    # Held while serving, so that calls made at the same time do not each leave a server running.
    running = open(auth.home() / "mcp" / f"{sock_path.stem}.lock", "w")
    try:
        osutil.lock(running, blocking=False)
    except BlockingIOError:
        running.close()
        return 0
    sock_path.unlink(missing_ok=True)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock_id: tuple[int, int] | None = None
    old_umask = os.umask(0o177)
    try:
        srv.bind(str(sock_path))
        sock_id = _socket_id(sock_path)
        os.chmod(sock_path, 0o600)
    finally:
        os.umask(old_umask)
    srv.listen(128)                    # calls wait here while another one runs
    srv.settimeout(1.0)
    lock = threading.Lock()
    last_active = time.time()

    def _release_socket() -> None:
        try:
            srv.close()
        except OSError:
            pass
        _unlink_socket(sock_path, sock_id)
        running.close()

    try:
        with Client(name, {**spec, "persistent": False}) as client:
            while time.time() - last_active < idle_s and _client_alive(client):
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
                        req_timeout = req.get("timeout")
                        with lock:
                            client.timeout = (float(req_timeout)
                                              if isinstance(req_timeout, (int, float))
                                              and not isinstance(req_timeout, bool)
                                              and 0 < req_timeout < float("inf")
                                              else TIMEOUT_S)
                            if op == "ping":
                                reply: dict[str, Any] = (
                                    {"ok": True} if _client_alive(client) else {"error": "the server stopped"}
                                )
                            elif op == "tools":
                                reply = {"tools": client.tools()}
                            elif op == "call":
                                reply = {"result": client.call(str(req.get("tool") or ""),
                                                               dict(req.get("arguments") or {}))}
                            elif op == "read":
                                reply = {"result": client.read(str(req.get("uri") or ""))}
                            elif op == "skills":
                                reply = {"skills": client.list_skills()}
                            elif op == "skill":
                                reply = {"skill": client.get_skill(str(req.get("uri") or ""))}
                            elif op == "stop":
                                _release_socket()
                                conn.sendall(b'{"ok":true}\n')
                                break
                            else:
                                reply = {"error": f"unknown op {op!r}"}
                    except Exception as exc:  # noqa: BLE001
                        reply = {"error": str(exc) or exc.__class__.__name__}
                    dead = not _client_alive(client)
                    if dead:
                        # Release the path before replying so the next call starts a fresh daemon right away.
                        _release_socket()
                    try:
                        conn.sendall((json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8"))
                    except OSError:
                        pass
                    if dead:
                        break
                last_active = time.time()
            _release_socket()          # closing the client can take seconds; a new call must not wait for this server
    finally:
        _release_socket()
    return 0


class PersistentClient:
    """Talks to a persistent stdio MCP daemon (starting it on demand); same interface as Client."""

    def __init__(self, name: str, spec: dict[str, Any], timeout: float = TIMEOUT_S) -> None:
        self.name, self.spec, self.timeout = name, spec, timeout
        self.sock = _socket_path(name, spec)

    def _answers(self) -> bool:
        try:
            _sock_call(self.sock, {"op": "ping"}, timeout=2.0)
        except McpTimeout:
            return True                # busy with another call or still starting; a stopped one refuses the connection
        except McpError:
            return False
        return True

    def _ensure(self) -> None:
        if self._answers():
            return
        # The desktop app's bundled CLI is a frozen binary that takes Freehand's arguments, not Python's -m.
        command = ([sys.executable, "mcp", "_daemon", self.name] if getattr(sys, "frozen", False)
                   else pylaunch.module_command("freehand", "mcp", "_daemon", self.name))
        osutil.popen_detached(command, env=pylaunch.child_env(),
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + min(15.0, self.timeout)
        while time.time() < deadline:
            if self._answers():
                return
            time.sleep(0.05)
        raise McpError("the persistent server did not start in time")

    def __enter__(self) -> "PersistentClient":
        self._ensure()
        return self

    def __exit__(self, *exc: Any) -> None:
        pass

    def tools(self) -> list[dict[str, Any]]:
        return list(_sock_call(self.sock, {"op": "tools", "timeout": self.timeout}, self.timeout).get("tools") or [])

    def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        payload = {"op": "call", "tool": tool, "arguments": arguments, "timeout": self.timeout}
        return dict(_sock_call(self.sock, payload, self.timeout).get("result") or {})

    def read(self, uri: str) -> dict[str, Any]:
        # The daemon holds the server, so its handshake is out of sight here; asking costs one socket round trip.
        self.ui = True
        payload = {"op": "read", "uri": uri, "timeout": self.timeout}
        return dict(_sock_call(self.sock, payload, self.timeout).get("result") or {})

    def list_skills(self) -> list[dict[str, Any]]:
        return list(_sock_call(self.sock, {"op": "skills", "timeout": self.timeout},
                               self.timeout).get("skills") or [])

    def get_skill(self, uri: str) -> dict[str, Any]:
        payload = {"op": "skill", "uri": uri, "timeout": self.timeout}
        return dict(_sock_call(self.sock, payload, self.timeout).get("skill") or {})


def open_client(name: str, spec: dict[str, Any], timeout: float = TIMEOUT_S) -> Any:
    """Use PersistentClient when *spec* opts into persistent stdio mode on a POSIX host, else a fresh Client."""
    if "_acp_socket" in spec:
        from freehand.acp_mcp import Remote
        return Remote(name, spec, timeout)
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


def note(names: list[str], command: str) -> str:
    """What a session's first message says about the servers: their names, and how bash reaches them."""
    return ("<mcp_servers>\nMCP servers the person has set up, reached from bash: "
            f"`{command} tools <server>` lists a server's tools, `{command} tools <server> <tool>` shows one with its "
            f"input schema, and `{command} call <server> <tool> '<JSON arguments>'` calls it. "
            f"`{command} skills <server>` lists the skills a server offers; read one with "
            f"`{command} skill-load <server> <uri>` after the person trusts it.\n"
            + "\n".join(f"- {n}" for n in names) + "\n</mcp_servers>")
