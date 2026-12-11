"""Optional, terminal-only lifecycle reporting for Herdr and herdr-core."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from typing import TextIO


class HerdrReporter:
    """One reporter per pane, even when the user switches Freehand sessions."""

    _TIMEOUT = 1.0

    def __init__(self, session_id: str, output: TextIO | None = None) -> None:
        self._session_id = session_id
        self._output = sys.stdout if output is None else output
        self._core = False
        self._worker: threading.Thread | None = None
        self._changed = threading.Condition()
        self._pending: list[str] | None = None
        self._closed = False
        self._seq = 0
        if not self._output.isatty():
            return
        if os.environ.get("HERDR_ENV") == "1":
            self._bin = os.environ.get("HERDR_BIN_PATH", "")
            self._pane = os.environ.get("HERDR_PANE_ID", "")
            if self._bin and self._pane and os.environ.get("HERDR_SOCKET_PATH"):
                self._worker = threading.Thread(target=self._send, name="freehand-herdr", daemon=True)
                self._worker.start()
        else:
            self._core = bool(os.environ.get("HC_TERMINAL_ID"))
        self.state("idle")

    def state(self, state: str, *, session_id: str | None = None) -> None:
        if self._closed:
            return
        if session_id is not None:
            self._session_id = session_id
        if self._worker is not None:
            # A slow CLI must not build up a backlog. Include the resume command even if the first idle was replaced.
            self._queue("report-agent", ["--state", state, "--agent-session-id", self._session_id,
                                         "--", "freehand", "--resume", self._session_id])
        elif self._core:
            self._osc(state)

    def _osc(self, state: str) -> None:
        try:
            self._output.write(f"\x1b]7501;state={state}:app=freehand\x1b\\")
            self._output.flush()
        except (OSError, ValueError):  # A closed terminal must not prevent cleanup.
            pass

    def _queue(self, command: str, args: list[str]) -> None:
        with self._changed:
            self._seq = max(self._seq + 1, time.time_ns() // 1_000_000)
            self._pending = [self._bin, "pane", command, self._pane, "--source", "freehand", "--agent", "freehand",
                             "--seq", str(self._seq), *args]
            self._changed.notify()

    def _send(self) -> None:
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._pending is not None)
                args, self._pending = self._pending, None
                assert args is not None
            try:
                subprocess.run(args, timeout=self._TIMEOUT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, check=False)
            except (OSError, subprocess.SubprocessError):
                pass
            if args[2] == "release-agent":
                return

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._worker is not None:
            self._queue("release-agent", [])
            # At most the in-flight report and the release remain, even if Herdr is unresponsive.
            self._worker.join(2 * self._TIMEOUT + 0.1)
        elif self._core:
            self._osc("clear")
