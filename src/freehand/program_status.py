"""OSC 7501 (Program Status Protocol, rev 0.4) reporting for terminals and agent dashboards.

Wire format:
    ESC ] 7501 ; state=<state>:app=freehand[:kind=...][:progress=...][:msg=<base64>] ESC \\

Reports are only written to real TTYs (never to piped or non-TTY output). Auto-detection sends
`ESC ] 7501 ; ? ESC \\` with DA1 (`ESC [ c`) and never permanently disables
status if a terminal replies late. `FREEHAND_PROGRAM_STATUS=0|1` overrides auto-detection.
"""
from __future__ import annotations

import base64
import os
import re
import sys
import threading
import time
from typing import Any

from prompt_toolkit.output.flush_stdout import flush_stdout
from prompt_toolkit.output.plain_text import PlainTextOutput

APP = "freehand"
STATES = ("idle", "working", "done", "blocked", "error", "clear")
KINDS = ("question", "permission", "auth")
QUERY = "\x1b]7501;?\x1b\\"
DA1_QUERY = "\x1b[c"
_OSC7501_RE = re.compile(rb"\x1b\]7501;\?[^\x07\x1b]*(?:\x07|\x1b\\)")
# ANSI sequences go as a whole, so their printable tail does not stay behind in the message.
_ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?)")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_DA1_RE = re.compile(rb"\x1b\[\?[0-9;]*c")

# Populated with True when a startup probe confirms OSC 7501 support. Never caches False permanently so a late
# reply can still enable reporting during the session.
_startup_supported: list[bool] = []
_startup_probed: list[bool] = []


def reset_detection() -> None:
    """Clear cached startup probe state (for tests)."""
    _startup_supported.clear()
    _startup_probed.clear()


def env_override() -> bool | None:
    """Read FREEHAND_PROGRAM_STATUS=0|1 override; None when unset or unrecognized."""
    raw = os.environ.get("FREEHAND_PROGRAM_STATUS")
    if raw is None or not raw.strip():
        return None
    val = raw.strip().lower()
    if val in ("0", "false", "no", "off"):
        return False
    if val in ("1", "true", "yes", "on"):
        return True
    return None


def record_probe_reply(reply: bytes) -> bool:
    """Inspect a raw startup probe reply; return True if OSC 7501 support was confirmed before DA1."""
    if not _startup_probed:
        _startup_probed.append(True)
    osc = _OSC7501_RE.search(reply)
    if osc is None:
        return False
    da1 = _DA1_RE.search(reply)
    if da1 is not None and osc.start() > da1.start():
        return False
    if not _startup_supported:
        _startup_supported.append(True)
    return True


def stream_is_tty(stream: Any) -> bool:
    """True only when *stream* is an interactive TTY."""
    return bool(stream is not None and hasattr(stream, "isatty") and stream.isatty())


def output_is_tty(output: Any) -> bool:
    """True when a prompt_toolkit *output* targets a terminal (never PlainTextOutput or piped stdout)."""
    if output is None or isinstance(output, PlainTextOutput):
        return False
    stdout = getattr(output, "stdout", None)
    if stdout is not None and hasattr(stdout, "isatty"):
        return bool(stdout.isatty())
    return hasattr(output, "write_raw")


def encode_msg(msg: str) -> str:
    """Bound the terminal report before splitting lines or encoding multi-line diagnostics."""
    line = (msg.lstrip()[:4096].splitlines() or [""])[0]
    # Receivers discard the whole report when the message holds any control character.
    line = _CONTROL_RE.sub("", _ANSI_RE.sub("", line).replace("\t", " ")).strip()[:512]
    if not line:
        return ""
    return base64.b64encode(line.encode("utf-8")).decode("ascii")


def format_report(state: str, *, msg: str | None = None, kind: str | None = None,
                  progress: int | None = None, app: str = APP) -> str:
    """Format an OSC 7501 status report: ESC ] 7501 ; state=...:app=freehand... ESC \\."""
    if state not in STATES:
        raise ValueError(f"unknown OSC 7501 state: {state!r}")
    parts = [f"state={state}", f"app={app}"]
    if state == "blocked" and kind in KINDS:
        parts.append(f"kind={kind}")
    if state in ("working", "blocked") and progress is not None:
        parts.append(f"progress={max(0, min(100, int(progress)))}")
    if msg:
        encoded = encode_msg(msg)
        if encoded:
            parts.append(f"msg={encoded}")
    return f"\x1b]7501;{':'.join(parts)}\x1b\\"


def probe_tty(timeout: float = 0.1) -> bool | None:
    """Probe stdin/stdout TTY once for OSC 7501 support (before DA1). Never permanently disables on timeout."""
    override = env_override()
    if override is not None:
        return override
    if _startup_supported:
        return True
    if _startup_probed:
        return None
    if not (stream_is_tty(sys.stdin) and (stream_is_tty(sys.stdout) or stream_is_tty(sys.stderr))):
        return None
    out = sys.stdout if stream_is_tty(sys.stdout) else sys.stderr
    try:
        import select
        import termios
        import tty
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
    except Exception:  # noqa: BLE001
        return None
    reply = b""
    try:
        tty.setcbreak(fd)
        out.write(QUERY + DA1_QUERY)
        out.flush()
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if _OSC7501_RE.search(reply) and _DA1_RE.search(reply):
                break
            if _DA1_RE.search(reply):
                # Give a tiny drain in case an OSC 7501 reply arrived right behind DA1, without blocking startup.
                if not select.select([fd], [], [], min(0.02, max(0.0, end - time.monotonic())))[0]:
                    break
            elif not select.select([fd], [], [], max(0.0, end - time.monotonic()))[0]:
                break
            reply += os.read(fd, 128)
    except Exception:  # noqa: BLE001
        return None
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
    return True if record_probe_reply(reply) else None


class ProgramStatus:
    """Emit OSC 7501 reports on state transitions for a TTY session or dialog."""

    def __init__(self, input: Any = None, output: Any = None, *, stream: Any = None) -> None:
        self.input = input
        self.output = output
        self.stream = stream
        self._lock = threading.RLock()  # held across each write, so transitions keep their order
        self._override = env_override()
        self._supported: bool | None = (
            False if self._override is False
            else True if (self._override is True or _startup_supported)
            else None
        )
        self._probed = False
        self._da1_seen = False
        self._base: tuple[str, dict[str, Any]] | None = None
        self._blocked: list[tuple[str, str]] = []
        self._current: tuple[str, dict[str, Any]] | None = None
        self._last_sent: str | None = None

    def _can_write(self) -> bool:
        if self.output is not None:
            return output_is_tty(self.output)
        if self.stream is not None:
            return stream_is_tty(self.stream)
        return False

    def _write(self, seq: str) -> None:
        if self.output is not None:
            if not output_is_tty(self.output):
                return
            stdout = getattr(self.output, "stdout", None)
            if stdout is not None:
                # Reports come from worker threads too, and the output's own buffer is not thread safe.
                flush_stdout(stdout, seq)
            else:
                self.output.write_raw(seq)
                self.output.flush()
        elif self.stream is not None and stream_is_tty(self.stream):
            self.stream.write(seq)
            self.stream.flush()

    def probe(self) -> None:
        """Send non-blocking OSC 7501 + DA1 query on the interactive output if not yet confirmed."""
        with self._lock:
            if self._override is not None or self._supported is True or self._probed:
                return
            if not self._can_write():
                return
            if self.output is not None and getattr(self.input, "vt100_parser", None) is None:
                return
            self._probed = True
            self._write(QUERY + DA1_QUERY)

    def on_status_reply(self, _reply: str = "") -> None:
        """Handle an OSC 7501 query reply (even if it arrives late after DA1) and emit latest state."""
        pending: tuple[str, dict[str, Any]] | None = None
        with self._lock:
            if self._override is False:
                return
            was_supported = self._supported is True
            self._supported = True
            if not _startup_supported:
                _startup_supported.append(True)
            if not was_supported:
                pending = self._current
                self._last_sent = None
            if pending is not None:
                self._emit(pending[0], pending[1])

    def on_da1(self, _reply: str = "") -> None:
        """Record that DA1 arrived. Does not permanently block a later OSC 7501 reply."""
        with self._lock:
            self._da1_seen = True

    def _emit(self, state: str, kwargs: dict[str, Any]) -> None:
        seq = format_report(state, **kwargs)
        with self._lock:
            self._current = (state, dict(kwargs))
            if self._supported is not True or not self._can_write():
                return
            if state != "clear" and seq == self._last_sent:
                return
            self._last_sent = seq
            self._write(seq)

    def report(self, state: str, *, msg: str | None = None, kind: str | None = None,
               progress: int | None = None) -> None:
        """Record a non-blocked state transition and emit it if no dialog is currently open."""
        kwargs: dict[str, Any] = {}
        if msg:
            kwargs["msg"] = msg
        if kind:
            kwargs["kind"] = kind
        if progress is not None:
            kwargs["progress"] = progress
        with self._lock:
            if state == "clear":
                self._base = None
                self._blocked.clear()
            else:
                self._base = (state, kwargs)
            if not self._blocked or state == "clear":
                self._emit(state, kwargs)

    def push_blocked(self, kind: str, msg: str) -> None:
        """Enter a modal prompt waiting on the person (permission, question, auth)."""
        use_kind = kind if kind in KINDS else "question"
        with self._lock:
            self._blocked.append((use_kind, msg))
            self._emit("blocked", {"kind": use_kind, "msg": msg})

    def pop_blocked(self) -> None:
        """Leave the current modal prompt and restore the previous blocked prompt or base state."""
        with self._lock:
            if self._blocked:
                self._blocked.pop()
            if self._blocked:
                kind, msg = self._blocked[-1]
                target = ("blocked", {"kind": kind, "msg": msg})
            elif self._base is not None:
                target = self._base
            else:
                target = ("idle", {})
            self._emit(target[0], target[1])

    def clear(self) -> None:
        """Clear Freehand's status record on exit."""
        self.report("clear")
