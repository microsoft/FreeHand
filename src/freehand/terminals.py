"""User-operated PTYs. They do not send commands or output to the agent."""
from __future__ import annotations

import codecs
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

from freehand.runtime import pylaunch


def _is_windows() -> bool:
    """True on Windows. A function, so a test can stand in for the other platform."""
    return os.name == "nt"


class Terminal:
    def __init__(self, cwd: Path, owner: str) -> None:
        self.id, self.owner, self.cwd, self.name = uuid.uuid4().hex, owner, str(cwd), ""
        self.lock = threading.Lock()
        self.output, self.offset = "", 0
        self.started = time.time()
        self.fd = -1
        if _is_windows():
            from freehand.conpty import PseudoConsole
            self.process = PseudoConsole(cwd)
        else:
            self._start_posix(cwd)
        threading.Thread(target=self._read, daemon=True, name="freehand-terminal").start()

    def _start_posix(self, cwd: Path) -> None:
        import fcntl
        import termios
        self.fd, slave = os.openpty()
        try:
            os.set_blocking(self.fd, False)
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
            shell = os.environ.get("SHELL") or "/bin/bash"
            env = {**os.environ, "TERM": "xterm-256color", "COLORTERM": "truecolor"}
            command = ([sys.executable, "__terminal__", shell] if getattr(sys, "frozen", False)
                       else pylaunch.module_command("freehand.terminal_child", shell))
            self.process = subprocess.Popen(command, cwd=cwd, stdin=slave, stdout=slave, stderr=slave,
                                            start_new_session=True, env=env)
        except BaseException:
            os.close(self.fd)
            raise
        finally:
            os.close(slave)

    def _read(self) -> None:
        if _is_windows():
            self._read_conpty()
            return
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        try:
            while True:
                select.select([self.fd], [], [])
                try:
                    data = os.read(self.fd, 16384)
                except BlockingIOError:
                    continue
                if not data:
                    break
                self._append(data, decoder)
        except OSError:
            pass
        finally:
            self.process.wait()
            os.close(self.fd)

    def _read_conpty(self) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        try:
            while True:
                data = self.process.read()
                if not data:
                    break
                self._append(data, decoder)
        except OSError:
            pass
        finally:
            try:
                self.process.wait(5)
            except subprocess.TimeoutExpired:
                pass

    def _append(self, data: bytes, decoder: Any) -> None:
        with self.lock:
            self.output += decoder.decode(data)
            cut = max(0, len(self.output) - 1_000_000)
            self.output = self.output[cut:]
            self.offset += cut

    def read(self, after: int = 0) -> dict[str, Any]:
        with self.lock:
            return {"id": self.id, "cwd": self.cwd, "owner": self.owner, "started": self.started, "name": self.name,
                    "output": self.output[max(0, after - self.offset):], "reset": after < self.offset,
                    "cursor": self.offset + len(self.output), "exit": self.process.poll()}

    def write(self, text: str) -> None:
        if self.process.poll() is not None:
            raise ValueError("This terminal has exited. Start a new terminal.")
        data = text.encode()
        if len(data) > 65536:
            raise ValueError("Terminal input is limited to 64 KB.")
        if _is_windows():
            try:
                while data:
                    sent = self.process.write(data)
                    if sent <= 0:
                        raise ValueError("Terminal input is blocked; only part of the paste may have been accepted.")
                    data = data[sent:]
            except OSError:
                raise ValueError("This terminal has closed.") from None
            return
        deadline = time.monotonic() + 2
        while data:
            if time.monotonic() >= deadline:
                raise ValueError("Terminal input is blocked; only part of the paste may have been accepted.")
            try:
                data = data[os.write(self.fd, data):]
            except BlockingIOError:
                select.select([], [self.fd], [], 0.1)
            except OSError:
                raise ValueError("This terminal has closed.") from None

    def resize(self, rows: int, cols: int) -> None:
        if self.process.poll() is not None:
            return
        if _is_windows():
            self.process.resize(rows, cols)
            return
        import fcntl
        import termios
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ,
                    struct.pack("HHHH", max(2, min(rows, 200)), max(10, min(cols, 500)), 0, 0))
        os.killpg(self.process.pid, signal.SIGWINCH)

    def close(self) -> None:
        if self.process.poll() is not None:
            return
        if _is_windows():
            self.process.close()
            return
        try:
            os.killpg(self.process.pid, signal.SIGHUP)
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            os.killpg(self.process.pid, signal.SIGKILL)
            self.process.wait(timeout=2)
        except ProcessLookupError:
            pass
