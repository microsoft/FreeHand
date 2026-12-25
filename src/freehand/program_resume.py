"""OSC 7577 (Program Resume Protocol, rev 0.6) reporting for compatible terminals.

Wire format:
    ESC ] 7577 ; pid=<pid>:time=<unix>:argv=<b64,...>[:cwd=<b64>]:mac=<sha256> ESC \\
    ESC ] 7577 ; pid=<pid>:time=<unix>:clear=1:mac=<sha256> ESC \\

Reports are emitted only when the terminal supplied `OSC7577_TOKEN` in the initial environment and output targets
a real VT-capable TTY. The token is popped from `os.environ` at startup so child processes never inherit it, and is
only hashed with the report body (`SHA-256(body + ":" + token)`) — never written to the terminal or any log.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import sys
import threading
import time
from collections.abc import Callable, Sequence
from typing import Any

ENV_VAR = "OSC7577_TOKEN"
OSC_PREFIX = "\x1b]7577;"
OSC_ST = "\x1b\\"
MAX_SEQUENCE_BYTES = 2048
MAX_ARGV_ELEMENTS = 64
_UNC_PATH_RE = re.compile(r"^\\\\[^\\/]+\\[^\\/]+(?:\\.*)?$")


def capture_token() -> str | None:
    """Capture and immediately remove OSC7577_TOKEN from os.environ so children cannot inherit it."""
    token = os.environ.pop(ENV_VAR, None)
    return token if token else None


def stream_is_tty(stream: Any) -> bool:
    """True only when *stream* is an open interactive TTY."""
    if stream is None or not hasattr(stream, "isatty"):
        return False
    try:
        return bool(stream.isatty())
    except (OSError, ValueError):
        return False


def _tty_writer(output: Any = None, stream: Any = None) -> Any | None:
    """Return an isolated writer for a real VT terminal, or None when output is not a TTY."""
    if output is not None:
        from prompt_toolkit.output.plain_text import PlainTextOutput
        from prompt_toolkit.output.vt100 import Vt100_Output
        if isinstance(output, PlainTextOutput):
            return None
        # Windows10_Output wraps a Vt100_Output and toggles ENABLE_VIRTUAL_TERMINAL_PROCESSING on flush.
        vt = getattr(output, "vt100_output", None)
        if isinstance(vt, Vt100_Output) and stream_is_tty(getattr(vt, "stdout", None)):
            return type(output)(vt.stdout)
        # Use a separate Vt100_Output so reports never flush prompt_toolkit's in-progress frame buffer.
        if isinstance(output, Vt100_Output) and stream_is_tty(getattr(output, "stdout", None)):
            return Vt100_Output(output.stdout, output.get_size)
        return None
    if stream is not None and stream_is_tty(stream):
        return stream
    return None


def _has_control_char(text: str) -> bool:
    """Spec rev 0.6 forbids C0 (U+0000..U+001F), DEL (U+007F) and C1 (U+0080..U+009F) in argv and cwd."""
    return any(ord(ch) <= 0x1F or ord(ch) == 0x7F or 0x80 <= ord(ch) <= 0x9F for ch in text)


def _is_absolute_path(path: str, *, windows: bool | None = None) -> bool:
    """Validate an absolute path according to OSC 7577 rev 0.6 POSIX and Windows rules."""
    if not path:
        return False
    win = (sys.platform == "win32") if windows is None else windows
    if win:
        if len(path) >= 3 and path[0].isascii() and path[0].isalpha() and path[1] == ":" and path[2] in ("/", "\\"):
            return True
        return bool(_UNC_PATH_RE.match(path))
    return path.startswith("/")


def _is_valid_program(arg0: str, *, windows: bool | None = None) -> bool:
    """First argv element must be either an absolute path or a bare command name (not starting with '-')."""
    if not arg0 or _has_control_char(arg0):
        return False
    if _is_absolute_path(arg0, windows=windows):
        return True
    if arg0.startswith("-") or "/" in arg0 or "\\" in arg0:
        return False
    return not (len(arg0) >= 2 and arg0[0].isascii() and arg0[0].isalpha() and arg0[1] == ":")


def _b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode("ascii")


def sign(body: str, token: str) -> str:
    """Compute the OSC 7577 rev 0.6 mac: plain SHA-256 of `<body_without_mac>:<token>` as 64 hex chars."""
    return hashlib.sha256(f"{body}:{token}".encode()).hexdigest()


def format_report(argv: Sequence[str], token: str, *, pid: int | None = None, now: int | None = None,
                  cwd: str | None = None, windows: bool | None = None) -> str | None:
    """Format an authenticated OSC 7577 report, or return None if it violates spec syntax or limits."""
    if not token:
        return None
    use_pid = os.getpid() if pid is None else int(pid)
    use_now = int(time.time()) if now is None else int(now)
    if use_pid < 1 or use_now < 1:
        return None
    args = list(argv)
    if not args or len(args) > MAX_ARGV_ELEMENTS:
        return None
    if not _is_valid_program(args[0], windows=windows):
        return None
    if any(_has_control_char(arg) for arg in args):
        return None
    if cwd is not None and (not _is_absolute_path(cwd, windows=windows) or _has_control_char(cwd)):
        return None
    encoded_argv = ",".join(_b64(arg) for arg in args)
    body = f"pid={use_pid}:time={use_now}:argv={encoded_argv}"
    if cwd is not None:
        body += f":cwd={_b64(cwd)}"
    seq = f"{OSC_PREFIX}{body}:mac={sign(body, token)}{OSC_ST}"
    if len(seq.encode("ascii")) > MAX_SEQUENCE_BYTES:
        return None
    return seq


def format_clear(token: str, *, pid: int | None = None, now: int | None = None) -> str | None:
    """Format an authenticated OSC 7577 `clear=1` report."""
    if not token:
        return None
    use_pid = os.getpid() if pid is None else int(pid)
    use_now = int(time.time()) if now is None else int(now)
    if use_pid < 1 or use_now < 1:
        return None
    body = f"pid={use_pid}:time={use_now}:clear=1"
    return f"{OSC_PREFIX}{body}:mac={sign(body, token)}{OSC_ST}"


class ProgramResume:
    """Manage OSC 7577 resume reports for one interactive terminal session."""

    def __init__(self, token: str | None, *, output: Any = None, stream: Any = None,
                 pid: int | None = None, clock: Callable[[], int] | None = None) -> None:
        self._token = token or None
        self._writer = _tty_writer(output=output, stream=stream) if self._token else None
        self._pid = os.getpid() if pid is None else int(pid)
        self._clock = clock or (lambda: int(time.time()))
        self._lock = threading.Lock()
        self._reported = False
        self._last_state: tuple[tuple[str, ...], str | None] | None = None

    def __repr__(self) -> str:
        return f"ProgramResume(active={self.active!r})"

    @property
    def active(self) -> bool:
        return bool(self._token and self._writer is not None)

    def _write_locked(self, seq: str) -> None:
        writer = self._writer
        if writer is None:
            return
        try:
            if hasattr(writer, "write_raw"):
                writer.write_raw(seq)
                writer.flush()
            else:
                writer.write(seq)
                writer.flush()
        except OSError:
            pass

    def _clear_locked(self) -> bool:
        if not self._reported or not self._token:
            return False
        seq = format_clear(self._token, pid=self._pid, now=self._clock())
        if seq is None:
            return False
        self._write_locked(seq)
        self._reported = False
        self._last_state = None
        return True

    def report(self, argv: Sequence[str], *, cwd: str | os.PathLike[str] | None = None, force: bool = False) -> bool:
        """Emit an OSC 7577 report; clear any earlier record if the new command cannot be represented."""
        if not self.active or not self._token:
            return False
        cwd_str = os.path.abspath(os.fspath(cwd)) if cwd is not None else None
        state = (tuple(argv), cwd_str)
        with self._lock:
            if not force and self._reported and state == self._last_state:
                return True
            seq = format_report(state[0], self._token, pid=self._pid, now=self._clock(), cwd=cwd_str)
            if seq is None:
                # Per rev 0.6, clear any earlier record so the terminal does not resume a stale command.
                self._clear_locked()
                return False
            self._write_locked(seq)
            self._reported = True
            self._last_state = state
            return True

    def refresh(self, *, nonblocking: bool = False) -> bool:
        """Re-emit the current resume command with a fresh timestamp (e.g. after SIGCONT)."""
        if not self.active or not self._token:
            return False
        if not self._lock.acquire(blocking=not nonblocking):
            return False
        try:
            if not self._reported or self._last_state is None:
                return False
            argv, cwd_str = self._last_state
            seq = format_report(argv, self._token, pid=self._pid, now=self._clock(), cwd=cwd_str)
            if seq is None:
                return False
            self._write_locked(seq)
            return True
        finally:
            self._lock.release()

    def clear(self) -> bool:
        """Emit `clear=1` on intentional user exit so the terminal drops the resume record."""
        if not self.active:
            return False
        with self._lock:
            return self._clear_locked()
