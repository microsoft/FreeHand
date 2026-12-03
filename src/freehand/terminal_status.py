"""Report the interactive session's status to the terminal through OSC 7501."""
from __future__ import annotations

import base64
import contextlib
import re
import threading
from typing import TextIO

from freehand.session import clip_title


class TerminalStatus:
    """Keep the last reply until the worker finishes processing its queue."""

    def __init__(self) -> None:
        self._output: TextIO | None = None
        self._reply: str | None = None
        self._lock = threading.Lock()

    def open(self, output: TextIO) -> None:
        self._output = output if output.isatty() else None
        self._emit("idle")

    def close(self) -> None:
        # A worker can finish after the UI has stopped waiting for it to exit.
        with self._lock:
            self._emit("clear")
            self._output = None

    def start_turn(self) -> None:
        self._reply = None
        self._emit("working")

    def remember_reply(self, reply: str | None) -> None:
        self._reply = reply

    def finish_turn(self) -> None:
        with self._lock:
            reply, self._reply = self._reply, None
            if reply is None:
                self._emit("clear")
            else:
                self._emit("done", reply)

    def _emit(self, state: str, reply: str = "") -> None:
        if self._output is None:
            return
        preview = _encode_preview(reply)
        message = f":msg={preview}" if preview else ""
        with contextlib.suppress(OSError):
            self._output.write(f"\x1b]7501;state={state}:app=freehand{message}\x1b\\")
            self._output.flush()


def _encode_preview(reply: str) -> str:
    # Remove ANSI sequences before stripping any remaining controls from the decoded message.
    plain = re.sub(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[()][A-Z0-9])", "", reply)
    plain = re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", plain)
    preview = clip_title(" ".join(plain.split()), limit=160)
    # A lone surrogate from a JSON response must not interrupt turn cleanup.
    return base64.b64encode(preview.encode("utf-8", errors="replace")).decode("ascii")
