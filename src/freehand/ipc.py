"""Local inter-session communication over 0600 Unix domain sockets, with offline continuation fallback."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import tempfile
import threading
import time
from typing import Any, Callable

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

from freehand import export, hooks, session
from freehand.runtime import auth
from freehand.runtime.agent import Agent, Cancelled, SessionBusy
from freehand.snapshots import SnapshotError, Snapshots

MAX_IPC_BYTES = 512 * 1024
MAX_MESSAGE_BYTES = MAX_IPC_BYTES - 4096
DEFAULT_TIMEOUT_S = 300.0
SURFACES = ("tui", "web")
_BIND_LOCK = threading.Lock()


class IpcError(Exception):
    """A session message could not be delivered."""


class IpcWaiter:
    """Tracks an IPC message across prompt wakeup, turn delivery, and session switches."""

    def __init__(self, expected_dir: Path, message: str, before_idx: int, *,
                 started: bool = False, delivered: bool = False, flush_offline: bool = False) -> None:
        self.expected_dir = expected_dir
        self.message = message
        self.before_idx = before_idx
        self.started = started
        self.delivered = delivered
        self.flush_offline = flush_offline
        self.started_ev = threading.Event()
        self.done_ev = threading.Event()
        if started:
            self.started_ev.set()
        self.status = "done"
        self.error = ""
        self.reply: str | None = None


def is_locked(session_dir: Path) -> bool:
    """Whether any Freehand process currently holds an active turn lock on *session_dir*."""
    if fcntl is None:
        return False
    try:
        fd = os.open(session_dir / ".state" / "session.lock", os.O_RDONLY)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError:
        return True
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def _fallback_socket_dir() -> Path:
    """Per-UID 0700 socket directory under /tmp when FREEHAND_HOME exceeds AF_UNIX path limits (~104 bytes)."""
    uid = os.getuid() if hasattr(os, "getuid") else 0
    base = Path("/tmp") if os.name != "nt" and Path("/tmp").is_dir() else Path(tempfile.gettempdir())
    d = base / f"freehand-{uid}"
    d.mkdir(mode=0o700, exist_ok=True)
    st = os.lstat(d)
    if not stat.S_ISDIR(st.st_mode) or (hasattr(os, "getuid") and st.st_uid != uid):
        raise OSError(f"untrusted fallback socket directory: {d}")
    with contextlib.suppress(OSError):
        os.chmod(d, 0o700)
    return d


def socket_path(session_id: str, surface: str = "tui") -> Path:
    """Per-surface 0600 Unix socket path inside a 0700 owner-only directory (no process-wide umask mutation needed)."""
    if surface not in SURFACES:
        raise ValueError(f"unknown IPC surface {surface!r}")
    home = auth.home().resolve()
    sig = hashlib.sha256(f"{home}:{session_id}".encode("utf-8")).hexdigest()[:12]
    root = home / "run"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with contextlib.suppress(OSError):
        os.chmod(root, 0o700)
    short = re.sub(r"[^A-Za-z0-9_.-]", "_", session_id)[:16]
    path = root / f"{short}-{sig}-{surface}.sock"
    if len(os.fsencode(path)) > 96:
        path = _fallback_socket_dir() / f"{sig}-{surface}.sock"
    return path


def unlink_sockets(session_id: str) -> None:
    for surface in SURFACES:
        with contextlib.suppress(OSError):
            socket_path(session_id, surface).unlink(missing_ok=True)


def resolve_session(token: str) -> Path | None:
    """Resolve a session by unique ID prefix, falling back to a unique suffix only when no prefix is ambiguous."""
    clean = (token or "").strip()
    if not clean or "/" in clean or "\\" in clean or clean in (".", ".."):
        return None
    root = session.sessions_dir()
    if not root.is_dir():
        return None
    dirs = [d for d in root.iterdir() if d.is_dir() and not d.is_symlink() and (d / "session.json").is_file()]
    pref = [d for d in dirs if d.name.startswith(clean)]
    if len(pref) == 1:
        return pref[0]
    if len(pref) > 1:
        return None
    suf = [
        d for d in dirs
        if d.name.endswith("-" + clean) or (len(clean) >= 4 and d.name.rsplit("-", 1)[-1].startswith(clean))
    ]
    return suf[0] if len(suf) == 1 else None


def format_incoming(text: str, sender: str | None = None) -> str:
    body = text.strip()
    clean = " ".join((sender or "").split())[:80]
    return f"[from {clean}] {body}" if clean else body


def stored_title(session_dir: Path) -> str:
    """Only an explicitly saved title from session.json — never synthesized from user prompts (credential hygiene)."""
    try:
        data = json.loads((session_dir / "session.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    title = str(data.get("title") or "").strip() if isinstance(data, dict) else ""
    return title


def sender_label(session_dir: Path) -> str:
    title = stored_title(session_dir)
    return f"{title[:40]} ({session_dir.name})" if title else session_dir.name


def default_sender(exclude: Path | None = None) -> str | None:
    """Identify the calling Freehand session when `freehand sessions send` runs inside a session's bash tool."""
    raw = os.environ.get("FREEHAND_SESSION")
    if not raw:
        return None
    src = Path(raw)
    if not (src / "session.json").is_file():
        return None
    if exclude is not None and src.resolve() == exclude.resolve():
        return None
    return sender_label(src)


def _entry_reply_text(entry: dict[str, Any]) -> str:
    kind = entry.get("kind")
    raw = entry.get("text") if kind == "assistant" else entry.get("summary") if kind == "finish" else ""
    return str(raw or "")


def all_replies(session_dir: Path) -> list[dict[str, Any]]:
    """Chronological assistant replies (including legacy finish summaries, respecting rewinds)."""
    out: list[dict[str, Any]] = []
    for e in export.timeline(session_dir):
        text = _entry_reply_text(e)
        if text.strip():
            out.append({"text": text, "at": e.get("ts")})
    return out


def read_replies(session_dir: Path, last: int = 1) -> list[dict[str, Any]]:
    replies = all_replies(session_dir)
    return replies[-max(1, last):] if replies else []


def timeline_len(session_dir: Path) -> int:
    return sum(1 for _ in export.timeline(session_dir))


def reply_for_message(session_dir: Path, formatted: str, start_idx: int = 0) -> str:
    """Return the reply produced in the specific turn that consumed *formatted*, ignoring earlier or later turns."""
    entries = list(export.timeline(session_dir))[max(0, start_idx):]
    seen_msg = False
    collected: list[str] = []
    for e in entries:
        kind = e.get("kind")
        if kind == "user":
            text = str(e.get("text") or "")
            matches = (
                text == formatted
                or text.startswith(formatted + "\n\n")
                or text.endswith("\n\n" + formatted)
                or ("\n\n" + formatted + "\n\n") in text
            )
            if not seen_msg:
                if matches:
                    seen_msg = True
                continue
            if not e.get("queued"):
                break
        elif seen_msg:
            if kind == "turn_end":
                break
            said = _entry_reply_text(e)
            if said.strip():
                collected.append(said)
    return collected[-1] if collected else ""


def _sock_call(sock_path: Path, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    encoded = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    if len(encoded) > MAX_IPC_BYTES:
        raise IpcError("message exceeds 512 KiB limit")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(str(sock_path))
        s.sendall(encoded)
        s.shutdown(socket.SHUT_WR)
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_IPC_BYTES * 4:
                raise IpcError("session IPC response exceeded size limit")
            chunks.append(chunk)
    raw = b"".join(chunks).decode("utf-8", "replace").strip()
    if not raw:
        raise IpcError("the target session closed before answering")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise IpcError("invalid IPC response from target session")
    return data


def _socket_has_listener(path: Path) -> bool:
    """True if a kernel fd still listens on *path* (distinguishing a suspended Ctrl-Z process from a dead socket)."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.2)
            probe.connect(str(path))
            return True
    except OSError:
        return False


def _probe_surface(session_id: str, surface: str, *, cleanup_stale: bool = True) -> dict[str, Any] | None:
    try:
        path = socket_path(session_id, surface)
    except OSError:
        return None
    if not path.exists():
        return None
    try:
        ans = _sock_call(path, {"op": "ping"}, timeout=1.5)
        return ans if ans.get("ok") else None
    except (FileNotFoundError, ConnectionRefusedError):
        # Kernel confirmed no process owns the listening socket: safe to unlink when unlocked.
        if cleanup_stale:
            d = session.sessions_dir() / session_id
            if not d.is_dir() or not is_locked(d):
                with contextlib.suppress(OSError):
                    path.unlink(missing_ok=True)
        return None
    except (OSError, ValueError, IpcError):
        # Never unlink a socket that still accepts connections (e.g. a TUI suspended with Ctrl-Z).
        if _socket_has_listener(path):
            return {"ok": True, "surface": surface, "busy": True, "unresponsive": True}
        if cleanup_stale:
            d = session.sessions_dir() / session_id
            if not d.is_dir() or not is_locked(d):
                with contextlib.suppress(OSError):
                    path.unlink(missing_ok=True)
        return None


def ping_session(session_id: str, *, cleanup_stale: bool = True) -> dict[str, Any] | None:
    """Return {"ok": True, "surface": ..., "busy": ...} if any live UI owns *session_id*, else None."""
    if not hasattr(socket, "AF_UNIX"):
        return None
    fallback: dict[str, Any] | None = None
    for surface in SURFACES:
        ans = _probe_surface(session_id, surface, cleanup_stale=cleanup_stale)
        if ans is not None:
            if not ans.get("unresponsive"):
                return ans
            if fallback is None:
                fallback = ans
    return fallback


def send_live(session_id: str, text: str, *, sender: str | None = None,
              wait: bool = False, timeout: float = DEFAULT_TIMEOUT_S) -> dict[str, Any] | None:
    """Deliver *text* to a live TUI or Web session. Returns None if no live UI listener owns *session_id*."""
    if not hasattr(socket, "AF_UNIX"):
        return None
    if len(text.encode("utf-8")) > MAX_MESSAGE_BYTES:
        raise IpcError("message exceeds 512 KiB limit")
    wait_s = max(0.1, float(timeout))
    payload = {"op": "send", "text": text, "sender": sender, "wait": wait, "timeout": wait_s}
    unresponsive_surface: str | None = None
    for surface in SURFACES:
        info = _probe_surface(session_id, surface, cleanup_stale=True)
        if info is None:
            continue
        if info.get("unresponsive"):
            unresponsive_surface = surface
            continue
        path = socket_path(session_id, surface)
        try:
            ans = _sock_call(path, payload, timeout=(wait_s + 2.0) if wait else 10.0)
        except (ConnectionRefusedError, FileNotFoundError):
            continue
        except socket.timeout:
            raise IpcError(f"timed out after {timeout:g}s waiting for session {session_id}") from None
        except (OSError, ValueError) as exc:
            raise IpcError(f"could not reach session {session_id} ({exc})") from None
        if ans.get("retry_offline"):
            continue
        if ans.get("error") and "ok" not in ans:
            raise IpcError(str(ans["error"]))
        return ans
    if unresponsive_surface is not None:
        raise IpcError(
            f"session {session_id} is open in {unresponsive_surface} but not responding (is it suspended with Ctrl-Z?)"
        )
    return None


def _load_messages(session_dir: Path) -> list[dict[str, Any]]:
    try:
        raw = json.loads((session_dir / "messages.json").read_text(encoding="utf-8"))
        return raw if isinstance(raw, list) else []
    except (OSError, ValueError):
        return []


def run_offline_turn(session_dir: Path, formatted: str, *,
                     cancel: threading.Event | None = None) -> dict[str, Any]:
    """Run one literal offline continuation turn on *session_dir*, preserving first-turn context and rewind history."""
    busy_msg = f"session {session_dir.name} is busy in another process; try again once its turn finishes"
    (session_dir / ".state").mkdir(parents=True, exist_ok=True)
    offline_fd: Any = None
    try:
        if fcntl is not None:
            offline_fd = open(session_dir / ".state" / "ipc-offline.lock", "a+")
            try:
                fcntl.flock(offline_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise IpcError(busy_msg) from None
        if is_locked(session_dir):
            raise IpcError(busy_msg)
        if cancel is not None and cancel.is_set():
            return {
                "ok": False,
                "session": session_dir.name,
                "mode": "headless",
                "delivery": "started",
                "status": "interrupted",
                "reply": "",
                "error": "interrupted",
            }
        agent = Agent(session_dir)
        agent.log_to_stderr = False
        agent.start()
        problem = session.credentials_problem(agent.cfg)
        if problem:
            raise IpcError(problem)
        workdir = Path(agent.cfg.get("workdir") or session.info(session_dir).get("cwd") or Path.cwd())
        hooks.attach(agent, session_dir, workdir)
        info = session.info(session_dir)
        interactive = bool(info.get("interactive"))
        trusted = agent.cfg.get("project_instructions", True) is not False

        snaps: Snapshots | None = None
        commit: str | None = None
        prev_messages = _load_messages(session_dir)
        snaps_meta = session_dir / "snapshots.json"
        prev_snaps = snaps_meta.read_bytes() if snaps_meta.exists() else None
        at = len(agent.items)
        sent = time.time()
        if interactive:
            snaps = Snapshots(session_dir, workdir)
            label = (formatted.strip().splitlines() or [""])[0][:80]
            try:
                commit = snaps.checkpoint(label)
            except SnapshotError:
                commit = None
            record = {"items": at, "commit": commit, "text": formatted[:4000], "time": sent}
            session._atomic_write_json(session_dir / "messages.json", prev_messages + [record])

        def rollback_records() -> None:
            if not interactive:
                return
            session._atomic_write_json(session_dir / "messages.json", prev_messages)
            if prev_snaps is None:
                snaps_meta.unlink(missing_ok=True)
            else:
                snaps_meta.write_bytes(prev_snaps)

        submit_text = (session.context_block(workdir, project=trusted) + formatted) if not agent.items else formatted
        before_idx = timeline_len(session_dir)
        finished = threading.Event()
        if cancel is not None:
            def watch_cancel() -> None:
                while not finished.wait(0.05):
                    if cancel.is_set():
                        agent.cancel()
                        return
            threading.Thread(target=watch_cancel, name="freehand-ipc-cancel", daemon=True).start()

        try:
            status, summary = agent.submit(submit_text, clear_cancel=False)
        except SessionBusy:
            rollback_records()
            raise IpcError(busy_msg) from None
        except (Cancelled, KeyboardInterrupt):
            if timeline_len(session_dir) == before_idx:
                rollback_records()
            else:
                agent.interrupted()
            return {
                "ok": False,
                "session": session_dir.name,
                "mode": "headless",
                "delivery": "started",
                "status": "interrupted",
                "reply": "",
                "error": "interrupted",
            }
        finally:
            finished.set()

        if snaps is not None and commit and not snaps.disabled:
            with contextlib.suppress(SnapshotError):
                found = snaps.diff(commit, max_chars=0)
                snaps.finish(commit, found["to"])
                if found["files"]:
                    agent.journal("changes", files=found["files"][:200], commit=commit, to=found["to"])

        ok = status in ("replied", "done")
        reply = (reply_for_message(session_dir, formatted, before_idx) or str(summary or "")) if ok else ""
        error = "" if ok else (str(summary or "").strip() or f"turn ended with {status}")
        out: dict[str, Any] = {
            "ok": ok,
            "session": session_dir.name,
            "mode": "headless",
            "delivery": "started",
            "status": status,
            "reply": reply,
        }
        if error:
            out["error"] = error
        return out
    finally:
        if offline_fd is not None:
            offline_fd.close()


def deliver(session_dir: Path, text: str, *, sender: str | None = None,
            wait: bool = False, timeout: float = DEFAULT_TIMEOUT_S,
            cancel: threading.Event | None = None) -> dict[str, Any]:
    """Deliver *text* to *session_dir* via its live UI socket when open, else run an offline continuation turn."""
    body = text.strip()
    if not body or "\x00" in body:
        raise IpcError("message must be a non-empty string")
    if len(body.encode("utf-8")) > MAX_MESSAGE_BYTES:
        raise IpcError("message exceeds 512 KiB limit")
    caller = os.environ.get("FREEHAND_SESSION")
    if caller:
        with contextlib.suppress(OSError):
            if Path(caller).resolve() == session_dir.resolve() and wait:
                raise IpcError("cannot --wait on the current session from inside its own command")
    resolved_sender = sender if sender is not None else default_sender(exclude=session_dir)
    live = send_live(session_dir.name, body, sender=resolved_sender, wait=wait, timeout=timeout)
    if live is not None:
        return {**live, "session": session_dir.name, "mode": "live"}
    if is_locked(session_dir):
        raise IpcError(f"session {session_dir.name} is busy in another process; try again once its turn finishes")
    formatted = format_incoming(body, resolved_sender)
    return run_offline_turn(session_dir, formatted, cancel=cancel)


class SessionServer:
    """Per-session, per-surface 0600 Unix domain socket listener attached to an open TUI or Web Controller."""

    def __init__(self, session_id: str, handler: Callable[[dict[str, Any]], dict[str, Any]],
                 *, surface: str = "tui", replace: bool = True) -> None:
        self.session_id = session_id
        self.surface = surface
        self._handler = handler
        self._stop = threading.Event()
        self._srv: socket.socket | None = None
        self._path: Path | None = None
        self._ino: int | None = None
        self._slots = threading.BoundedSemaphore(16)
        self._thread: threading.Thread | None = None
        if hasattr(socket, "AF_UNIX"):
            self._start(replace=replace)

    def _start(self, *, replace: bool) -> None:
        if not replace and _probe_surface(self.session_id, self.surface, cleanup_stale=True) is not None:
            return
        try:
            path = socket_path(self.session_id, self.surface)
        except OSError:
            return
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            with _BIND_LOCK:
                # Parent directory is already 0700 owner-only, so chmod before listen avoids mutating process umask.
                path.unlink(missing_ok=True)
                srv.bind(str(path))
                os.chmod(path, 0o600)
                self._ino = os.lstat(path).st_ino
            srv.listen(16)
            srv.settimeout(0.5)
        except OSError:
            srv.close()
            return
        self._srv = srv
        self._path = path
        self._thread = threading.Thread(target=self._accept_loop, name="freehand-ipc", daemon=True)
        self._thread.start()

    def _accept_loop(self) -> None:
        srv = self._srv
        if srv is None:
            return
        while not self._stop.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            if not self._slots.acquire(blocking=False):
                with conn, contextlib.suppress(OSError):
                    conn.sendall(b'{"error":"session IPC busy"}\n')
                continue
            threading.Thread(target=self._serve_conn, args=(conn,), name="freehand-ipc-conn", daemon=True).start()

    def _serve_conn(self, conn: socket.socket) -> None:
        try:
            with contextlib.suppress(OSError), conn:
                conn.settimeout(5.0)
                buf = bytearray()
                while not buf.endswith(b"\n"):
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
                    if len(buf) > MAX_IPC_BYTES:
                        conn.sendall(b'{"error":"message exceeds 512 KiB limit"}\n')
                        return
                try:
                    req = json.loads(buf.decode("utf-8", "replace") or "{}")
                    if not isinstance(req, dict):
                        raise ValueError("expected JSON object")
                    reply = self._handler(req)
                except Exception as exc:  # noqa: BLE001
                    reply = {"error": str(exc) or exc.__class__.__name__}
                conn.sendall((json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8"))
        finally:
            self._slots.release()

    def close(self) -> None:
        self._stop.set()
        srv, self._srv = self._srv, None
        if srv is not None:
            with contextlib.suppress(OSError):
                srv.close()
        path, ino = self._path, self._ino
        self._path, self._ino = None, None
        if path is not None and ino is not None:
            with _BIND_LOCK, contextlib.suppress(OSError):
                if os.lstat(path).st_ino == ino:
                    path.unlink(missing_ok=True)


def list_sessions(*, all_dirs: bool = False, cwd: Path | None = None, limit: int = 30) -> list[dict[str, Any]]:
    """Sessions on disk (including brand-new ones currently open in TUI or Web), newest interaction first."""
    root = session.sessions_dir()
    if not root.is_dir():
        return []
    here = str((cwd or Path.cwd()).resolve())
    rows: list[dict[str, Any]] = []
    for d in root.iterdir():
        if not d.is_dir() or d.is_symlink() or not (d / "session.json").is_file():
            continue
        rec = session.info(d)
        if not rec:
            continue
        if not all_dirs:
            raw_cwd = str(rec.get("cwd") or "").strip()
            if not raw_cwd:
                continue
            try:
                resolved_cwd = str(Path(raw_cwd).resolve())
            except OSError:
                resolved_cwd = raw_cwd
            if resolved_cwd != here:
                continue
        live = ping_session(d.name)
        if not (rec.get("turns") or rec.get("has_messages") or live):
            continue
        rec["live"] = live is not None
        rec["surface"] = live.get("surface") if live else None
        rec["busy"] = bool(live.get("busy")) if live else is_locked(d)
        rows.append(rec)
    rows.sort(key=lambda s: float(s.get("asked") or s.get("updated") or 0.0), reverse=True)
    return rows[: max(1, limit)]
