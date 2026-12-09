"""User-operated PTYs. They do not send commands or output to the agent."""
from __future__ import annotations

import codecs
import contextlib
import os
import select
import signal
import struct
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any


def _pgrp_dead(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return False
    except ProcessLookupError:
        return True
    except PermissionError:
        return False


def _session_pgids(sid: int, master_fd: int | None = None) -> set[int]:
    """Every process group belonging to PTY session *sid* (interactive job control puts each job in its own pgrp)."""
    excluded = {0, 1, os.getpgrp(), os.getsid(0)}
    pgids = {sid} - excluded if sid > 0 else set()
    if master_fd is not None and master_fd >= 0:
        with contextlib.suppress(OSError):
            fg = os.tcgetpgrp(master_fd)
            if fg > 0 and fg not in excluded:
                pgids.add(fg)
    pids: list[int] = []
    if Path("/proc").is_dir():
        with contextlib.suppress(OSError):
            pids = [int(name) for name in os.listdir("/proc") if name.isdigit()]
    else:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            raw = subprocess.run(["/bin/ps", "-ax", "-o", "pid="], capture_output=True, text=True, timeout=2).stdout
            pids = [int(tok) for tok in raw.split() if tok.isdigit()]
    for pid in pids:
        with contextlib.suppress(OSError):
            if os.getsid(pid) == sid:
                pg = os.getpgid(pid)
                if pg > 0 and pg not in excluded:
                    pgids.add(pg)
    return pgids


class Terminal:
    def __init__(self, cwd: Path, owner: str) -> None:
        if os.name != "posix":
            raise ValueError("Integrated terminals currently require macOS or Linux.")
        import fcntl
        import termios
        self.id, self.owner, self.cwd, self.name = uuid.uuid4().hex, owner, str(cwd), ""
        self.lock = threading.Lock()
        self._fd_lock = threading.Lock()
        self._session_dead = False
        self.output, self.offset = "", 0
        self.started = time.time()
        self.fd, slave = os.openpty()
        try:
            os.set_blocking(self.fd, False)
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
            shell = os.environ.get("SHELL") or "/bin/bash"
            env = {**os.environ, "TERM": "xterm-256color", "COLORTERM": "truecolor"}
            command = ([sys.executable, "__terminal__", shell] if getattr(sys, "frozen", False)
                       else [sys.executable, "-m", "freehand.terminal_child", shell])
            self.process = subprocess.Popen(command, cwd=cwd, stdin=slave, stdout=slave, stderr=slave,
                                            start_new_session=True, env=env)
        except BaseException:
            os.close(self.fd)
            self.fd = -1
            raise
        finally:
            os.close(slave)
        threading.Thread(target=self._read, daemon=True, name="freehand-terminal").start()

    def _read(self) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        try:
            while True:
                with self._fd_lock:
                    fd = self.fd
                if fd < 0:
                    break
                select.select([fd], [], [])
                try:
                    data = os.read(fd, 16384)
                except BlockingIOError:
                    continue
                if not data:
                    break
                with self.lock:
                    self.output += decoder.decode(data)
                    cut = max(0, len(self.output) - 1_000_000)
                    self.output = self.output[cut:]
                    self.offset += cut
        except OSError:
            pass
        finally:
            self.process.wait()
            with self._fd_lock:
                fd, self.fd = self.fd, -1
                if fd >= 0:
                    with contextlib.suppress(OSError):
                        os.close(fd)
            if all(_pgrp_dead(pg) for pg in _session_pgids(self.process.pid, None)):
                self._session_dead = True

    def read(self, after: int = 0) -> dict[str, Any]:
        with self.lock:
            return {"id": self.id, "cwd": self.cwd, "owner": self.owner, "started": self.started, "name": self.name,
                    "output": self.output[max(0, after - self.offset):], "reset": after < self.offset,
                    "cursor": self.offset + len(self.output), "exit": self.process.poll()}

    def write(self, text: str) -> None:
        if self.process.poll() is not None or self.fd < 0:
            raise ValueError("This terminal has exited. Start a new terminal.")
        data = text.encode()
        if len(data) > 65536:
            raise ValueError("Terminal input is limited to 64 KB.")
        deadline = time.monotonic() + 2
        while data:
            if time.monotonic() >= deadline:
                raise ValueError("Terminal input is blocked; only part of the paste may have been accepted.")
            try:
                with self._fd_lock:
                    if self.fd < 0:
                        raise OSError("closed")
                    written = os.write(self.fd, data)
                data = data[written:]
            except BlockingIOError:
                with self._fd_lock:
                    fd = self.fd
                if fd < 0:
                    raise ValueError("This terminal has closed.") from None
                select.select([], [fd], [], 0.1)
            except OSError:
                raise ValueError("This terminal has closed.") from None

    def resize(self, rows: int, cols: int) -> None:
        import fcntl
        import termios
        if self.process.poll() is None:
            with self._fd_lock:
                if self.fd < 0:
                    return
                with contextlib.suppress(OSError):
                    fcntl.ioctl(self.fd, termios.TIOCSWINSZ,
                                struct.pack("HHHH", max(2, min(rows, 200)), max(10, min(cols, 500)), 0, 0))
            with contextlib.suppress(ProcessLookupError, OSError):
                os.killpg(self.process.pid, signal.SIGWINCH)

    def _current_pgids(self) -> set[int]:
        if self._session_dead:
            return set()
        fg = 0
        # Query tcgetpgrp under _fd_lock so _read() cannot close and allow reuse of self.fd mid-query.
        with self._fd_lock:
            if self.fd >= 0:
                with contextlib.suppress(OSError):
                    fg = os.tcgetpgrp(self.fd)
        pgids = _session_pgids(self.process.pid, None)
        if fg > 0 and fg not in {1, os.getpgrp(), os.getsid(0)}:
            pgids.add(fg)
        return pgids

    def close(self) -> None:
        if self._session_dead:
            return
        pgids = self._current_pgids()
        if self.process.poll() is not None and all(_pgrp_dead(pg) for pg in pgids):
            self._session_dead = True
            return
        for pg in pgids:
            with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                os.killpg(pg, signal.SIGHUP)
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            if self.process.poll() is not None and all(_pgrp_dead(pg) for pg in pgids):
                pgids |= self._current_pgids()
                if all(_pgrp_dead(pg) for pg in pgids):
                    self._session_dead = True
                    return
                for pg in pgids:
                    if not _pgrp_dead(pg):
                        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                            os.killpg(pg, signal.SIGHUP)
            time.sleep(0.05)
        pgids |= self._current_pgids()
        for pg in pgids:
            if not _pgrp_dead(pg):
                with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                    os.killpg(pg, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.process.wait(timeout=2)
        if self.process.poll() is not None and all(_pgrp_dead(pg) for pg in self._current_pgids()):
            self._session_dead = True
