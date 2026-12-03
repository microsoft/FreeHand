"""
Show the current session name in the terminal title.
"""
from __future__ import annotations

import contextlib
import re
import threading
from pathlib import Path
from typing import Callable, TextIO

from prompt_toolkit.output import Output

from freehand import session


class TerminalTitle:
    """
    Write the session name to the terminal title.

    Hold the output and current session under one lock. Both the UI and the auto-title thread update the title.
    """

    def __init__(self, strip_escapes: Callable[[str], str]) -> None:
        """
        Take the UI's escape stripper to avoid a circular import.
        """
        self._strip_escapes = strip_escapes
        self._output: Output | None = None
        self._session: Path | None = None
        self._lock = threading.Lock()

    def open(self, stdout: TextIO, output: Output) -> None:
        """
        Attach to a terminal and show the current session name.
        """
        # Redirected stdout must not receive terminal commands.
        if not stdout.isatty():
            return

        with self._lock:
            self._output = output
            self._write_title()

    def select_session(self, session_dir: Path) -> None:
        """
        Show the new session name and ignore later updates for the previous session.
        """
        with self._lock:
            self._session = session_dir
            self._write_title()

    def generate_in_background(self, session_dir: Path) -> None:
        """
        Generate a title without delaying the prompt and show it when it is ready.
        """
        def generate() -> None:
            """
            Publish the new name only if the session gained a title.
            """
            if session.auto_title(session_dir):
                self.refresh(session_dir)

        threading.Thread(target=generate, name="freehand-title", daemon=True).start()

    def refresh(self, session_dir: Path) -> None:
        """
        Show the saved title if the session is still current.
        """
        with self._lock:
            # A generated title may arrive after switching sessions.
            if session_dir != self._session:
                return

            self._write_title()

    def close(self) -> None:
        """
        Clear the title and stop background updates before returning to the shell.
        """
        with self._lock:
            output, self._output = self._output, None

            # Leave the existing title alone when Freehand never attached to the terminal.
            if output is None:
                return

            with contextlib.suppress(OSError):
                output.clear_title()
                output.flush()

    def _write_title(self) -> None:
        """
        Show the saved session name, or "Freehand" if missing.
        """
        # Skip until both the terminal and session are ready.
        if self._output is None or self._session is None:
            return

        # A deleted or unreadable session must not break the terminal UI.
        title = ""
        with contextlib.suppress(OSError):
            title = str(session.info(self._session).get("title") or "")

        # After stripping ANSI and C0, remove C1 controls such as ST that can end OSC early.
        clean = re.sub(r"[\x80-\x9f]", " ", self._strip_escapes(title))
        name = session.clip_title(" ".join(clean.split()), limit=160) or "Freehand"

        with contextlib.suppress(OSError):
            self._output.set_title(name)
            self._output.flush()
