"""Terminal replies share the keyboard's input stream, including while a picker is open."""
from __future__ import annotations

import re
import threading
from typing import Any, Callable

from prompt_toolkit.input.vt100_parser import Vt100Parser
from prompt_toolkit.output.plain_text import PlainTextOutput
from prompt_toolkit.output.vt100 import Vt100_Output

from freehand import style

_REPORT = re.compile(r"\x1b\[\?997;([0-9;]*)n|\x1b\[\?2031;([0-9;]*)\$y|"
                     r"\x1b\](?:11;([^\x07\x1b]*)|7501;(\?[^\x07\x1b]*))(?:\x07|\x1b\\)")
_STARTS = ("\x1b[?997;", "\x1b[?2031;", "\x1b]11;", "\x1b]7501;?")
_PASTE = "\x1b[200~"
_PARTIAL = re.compile(r"\x1b\[\?997;[0-9;]*|\x1b\[\?2031;[0-9;]*\$?|"
                      r"\x1b\](?:11;|7501;\?)[^\x07\x1b]*\x1b?")


class ColorParser(Vt100Parser):
    """Keep reports out of key bindings without treating pasted escape sequences as terminal reports."""

    def __init__(self, keys: Callable[..., None], report: Callable[[re.Match[str]], None]) -> None:
        self.report = report
        super().__init__(keys)

    def reset(self, request: bool = False) -> None:
        self.pending = ""
        super().reset(request)

    def feed(self, data: str) -> None:
        self.pending += data
        while self.pending:
            if self._in_bracketed_paste:
                data, self.pending = self.pending, ""
                super().feed(data)
                continue
            match = _REPORT.match(self.pending)
            if match:
                self.pending = self.pending[match.end():]
                self.report(match)
            elif self.pending.startswith(_PASTE):
                self.pending = self.pending[len(_PASTE):]
                super().feed(_PASTE)
            elif any(start.startswith(self.pending) for start in (*_STARTS, _PASTE)):
                break
            elif len(self.pending) <= 256 and _PARTIAL.fullmatch(self.pending):
                break
            else:
                end = self.pending.find("\x1b", 1)
                end = len(self.pending) if end < 0 else end
                data, self.pending = self.pending[:end], self.pending[end:]
                super().feed(data)

    def flush(self) -> None:
        # An incomplete report may span reads longer than the Escape-key timeout. A lone Esc must still work.
        partial_report = self.pending.startswith(_STARTS) or (
            len(self.pending) >= 3 and any(start.startswith(self.pending) for start in _STARTS))
        if self.pending and not partial_report:
            data, self.pending = self.pending, ""
            super().feed(data)
        super().flush()


class TerminalTheme:
    """Negotiate mode 2031. Unsupported terminals may still answer explicit OSC 11 refreshes.

    Report program status once the terminal answers the OSC 7501 probe.
    """

    def __init__(self, input: Any, output: Any, changed: Callable[[str], None]) -> None:
        self.input, self.output, self.changed = input, output, changed
        self.original = None if isinstance(output, PlainTextOutput) else getattr(input, "vt100_parser", None)
        self.auto = False
        self.mode: str | None = None
        self.owns_mode = False
        self._status_lock = threading.Lock()
        self._status_out: Vt100_Output | None = None
        self._status_supported = False
        self._program_state = "idle"
        if self.original is not None:
            input.vt100_parser = ColorParser(self.original.feed_key_callback, self.report)

    def write(self, text: str) -> None:
        if self.original is not None:
            self.output.write_raw(text)
            self.output.flush()

    def probe_status(self) -> None:
        if self.original is None or not isinstance(self.output, Vt100_Output):
            return
        # A turn can finish while prompt_toolkit is drawing. Use the same stream with a separate output buffer.
        self._status_out = Vt100_Output(self.output.stdout, self.output.get_size)
        self._send_status("?")

    def set_program_status(self, state: str) -> None:
        with self._status_lock:
            if self._status_out is None or self._program_state == state:
                return
            self._program_state = state
            if self._status_supported:
                self._send_status(f"state={state}:app=freehand")

    def _send_status(self, body: str) -> None:
        assert self._status_out is not None
        self._status_out.write_raw(f"\x1b]7501;{body}\x1b\\")
        self._status_out.flush()

    def set_auto(self, on: bool) -> None:
        if self.auto == on:
            return
        self.auto = on
        if on:
            if self.mode is None:
                self.write("\x1b[?2031$p")
            else:
                self.subscribe()
        elif self.owns_mode:
            self.write("\x1b[?2031l")
            self.owns_mode = False

    def subscribe(self) -> None:
        if not self.auto or self.mode not in ("1", "2", "3"):
            return
        if self.mode == "2" and not self.owns_mode:
            self.write("\x1b[?2031h")
            self.owns_mode = True
        self.write("\x1b[?996n")

    def refresh(self) -> None:
        self.write("\x1b]11;?\x1b\\")

    def report(self, match: re.Match[str]) -> None:
        scheme, mode, background, status = match.groups()
        if status is not None:
            with self._status_lock:
                if self._status_out is not None and not self._status_supported:
                    self._status_supported = True
                    self._send_status(f"state={self._program_state}:app=freehand")
            return
        if mode is not None:
            if self.mode is None:                     # remember the original mode, not our own enablement
                self.mode = mode
                self.subscribe()
            return
        name = {"1": "dark", "2": "light"}.get(scheme or "")
        if background is not None:
            name = style.background_theme(background)
        if name is not None and self.auto:
            self.changed(name)

    def close(self) -> None:
        try:
            with self._status_lock:
                if self._status_supported:
                    self._send_status("state=clear")
                self._status_out, self._status_supported = None, False
        finally:
            try:
                self.set_auto(False)
            finally:
                if self.original is not None:
                    self.input.vt100_parser = self.original
