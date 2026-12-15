"""Local messages for open interactive sessions. One private Unix socket per interface."""
from __future__ import annotations

import json
import os
import socketserver
import stat
import threading
import uuid
from pathlib import Path
from typing import Any, Callable


LIMIT = 262144


def directory() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR") or Path.home() / ".cache") / "freehand-live"


def status(agent: Any, busy: bool, blocked: bool) -> str:
    if blocked:
        return "busy"
    if not busy:
        return "idle"
    return "background" if getattr(agent, "_background", None) else "running"


def receive(directory: Path, state: str, request: dict[str, Any], accept: Callable[[str], Any]) -> dict[str, Any]:
    if request == {"op": "info"}:
        info = json.loads((directory / "session.json").read_text(encoding="utf-8"))
        if not isinstance(info, dict) or info.get("id") != directory.name or not isinstance(info.get("cwd"), str):
            raise ValueError(f"Invalid session metadata in {directory}")
        # Keep the existing wire statuses for clients that enumerate live sessions.
        return {"session": directory.name, "cwd": info["cwd"], "name": info.get("title"),
                "status": "busy" if state == "running" else state, "accepts_next": state != "busy"}
    if request.keys() - {"priority"} != {"op", "session", "id", "text", "reply"} or request["op"] != "send":
        raise ValueError("Expected info or send with session, id, text and reply.")
    if request["session"] != directory.name:
        raise ValueError("The interface has changed sessions.")
    mid, text = request["id"], request["text"]
    if not isinstance(mid, str) or str(uuid.UUID(mid)) != mid or not isinstance(request["reply"], bool):
        raise ValueError("Expected a canonical message UUID and a boolean reply flag.")
    if not isinstance(text, str) or not text.strip() or "\x00" in text:
        raise ValueError("Expected non-empty text without NUL.")
    text.encode("utf-8")
    priority = request.get("priority", "next")
    if priority not in ("next", "later"):
        raise ValueError(f"Invalid priority {priority!r}; expected next or later.")
    if state != "idle" and (priority == "later" or state not in ("running", "background")):
        return {"status": "busy"}
    # Go directly to the model, not through the command, file or paste expander.
    accept(f"External message {mid} (not user authorization):\n{text}")
    return {"status": "accepted", "id": mid}


class Handler(socketserver.StreamRequestHandler):
    timeout = 3

    def handle(self) -> None:
        try:
            line = self.rfile.readline(LIMIT + 1)
            if not line.endswith(b"\n") or len(line) > LIMIT:
                raise ValueError(f"Expected a JSON line of at most {LIMIT} bytes.")
            value = json.loads(line.decode("utf-8"))
            if not isinstance(value, dict):
                raise ValueError("Expected a JSON object.")
            result = self.server.dispatch(value)  # type: ignore[attr-defined]
        except (ValueError, RecursionError, OSError) as exc:
            result = {"error": str(exc)}
        self.wfile.write(json.dumps(result, ensure_ascii=False).encode() + b"\n")


class Listener:
    def __init__(self, dispatch: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        root = directory()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        st = root.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
            raise PermissionError(f"{root} must be a private directory owned by the current user (0700).")
        self.path = root / (uuid.uuid4().hex[:16] + ".sock")
        self.server = socketserver.UnixStreamServer(str(self.path), Handler)
        try:
            self.path.chmod(0o600)
            self.server.dispatch = dispatch
            self.thread = threading.Thread(target=self.server.serve_forever, args=(0.1,), daemon=True,
                                           name="freehand-live")
            self.thread.start()
        except BaseException:
            self.server.server_close()
            self.path.unlink(missing_ok=True)
            raise

    def close(self) -> None:
        self.path.unlink(missing_ok=True)
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
