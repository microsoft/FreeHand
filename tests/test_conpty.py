"""The integrated terminal on Windows uses a pseudo console, and the POSIX path still runs it elsewhere."""
from __future__ import annotations

import os
import time

import pytest

from freehand import conpty, terminals


class FakePseudoConsole:
    """Stands in for the real ConPTY so the terminal's Windows branch can be checked on any machine."""
    last: "FakePseudoConsole | None" = None

    def __init__(self, cwd, rows: int = 30, cols: int = 100) -> None:
        self.pid = 4321
        self.written = b""
        self.resizes: list[tuple[int, int]] = []
        self.closed = False
        self.exited: int | None = None
        self.chunks = [b"hello from conpty"]
        FakePseudoConsole.last = self

    def read(self, size: int = 65536) -> bytes:
        if self.chunks:
            return self.chunks.pop(0)
        time.sleep(0.05)
        return b""

    def write(self, data: bytes) -> int:
        self.written += data
        return len(data)

    def resize(self, rows: int, cols: int) -> None:
        self.resizes.append((rows, cols))

    def poll(self) -> int | None:
        return self.exited

    def wait(self, timeout: float | None = None) -> int:
        self.exited = 0
        return 0

    def close(self) -> None:
        self.closed = True
        self.exited = 0


def test_the_terminal_uses_a_pseudo_console_on_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(terminals, "_is_windows", lambda: True)
    monkeypatch.setattr(conpty, "PseudoConsole", FakePseudoConsole)
    term = terminals.Terminal(tmp_path, "owner")
    try:
        end = time.time() + 5
        while time.time() < end and "hello from conpty" not in term.read()["output"]:
            time.sleep(0.02)
        assert "hello from conpty" in term.read()["output"]
        term.write("echo hi\r\n")
        term.resize(40, 120)
        fake = FakePseudoConsole.last
        assert fake is not None and fake.written == b"echo hi\r\n" and fake.resizes == [(40, 120)]
    finally:
        term.close()
    assert FakePseudoConsole.last is not None and FakePseudoConsole.last.closed


@pytest.mark.skipif(os.name != "nt", reason="ConPTY exists only on Windows")
def test_a_terminal_runs_cmd_and_takes_typed_input(tmp_path):
    assert conpty.available()
    term = terminals.Terminal(tmp_path, "owner")
    try:
        term.write("echo phase-three\r\n")
        end = time.time() + 15
        while time.time() < end and "phase-three" not in term.read()["output"]:
            time.sleep(0.1)
        assert "phase-three" in term.read()["output"]
        term.resize(40, 120)
        assert term.process.poll() is None
    finally:
        term.close()
    assert term.process.poll() is not None
