import json
import os
from pathlib import Path
import re
import subprocess
import threading
from typing import Callable


class TerminalMods:
    """Coalesce draws into one pending snapshot and keep helper I/O off the UI thread."""

    _TIMEOUT = 2.0
    _MAX_BYTES = 16384
    _ANSI = re.compile(
        r"(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]|\x1b[ -/]*[@-Z\\-_]"
    )

    def __init__(self, paths: list[str], invalidate: Callable[[], None]) -> None:
        self.above: tuple[str, ...] = ()
        self.beside = self.spinner = ""
        self._invalidate = invalidate
        expanded = (os.path.expanduser(path) for path in paths if isinstance(path, str) and "\0" not in path)
        self._paths = [path for path in expanded if Path(path).is_absolute()]
        self._condition = threading.Condition()
        self._latest: tuple[int, bool, str, int] | None = None
        self._generation = 0
        self._closed = False
        self._process: subprocess.Popen[bytes] | None = None
        self._worker: threading.Thread | None = None

    def update(self, columns: int, busy: bool, session: str, tool_calls: int) -> None:
        snapshot = (columns, busy, session, tool_calls)
        with self._condition:
            if not self._paths or self._closed or snapshot == self._latest:
                return
            if self._latest and session != self._latest[2]:
                self._generation += 1
                self.above, self.beside, self.spinner = (), "", ""
            self._latest = snapshot
            if self._worker is None:
                self._worker = threading.Thread(target=self._run, name="freehand-terminal-mods", daemon=True)
                self._worker.start()
            self._condition.notify()

    def close(self) -> None:
        with self._condition:
            self._closed = True
            process = self._process
            self._condition.notify()
        if process is not None:
            self._kill(process)
        if self._worker and self._worker is not threading.current_thread():
            self._worker.join(timeout=self._TIMEOUT)

    @staticmethod
    def _kill(process: subprocess.Popen[bytes]) -> None:
        try:
            process.kill()
        except OSError:
            pass  # The helper may already have exited.

    def _run(self) -> None:
        while True:
            with self._condition:
                if self._closed:
                    return
                generation = self._generation
            try:
                self._serve(generation)
            except (OSError, ValueError, RecursionError):
                # Do not respawn a broken mod on every redraw.
                self._publish(generation, ((), "", ""))
                with self._condition:
                    self._condition.wait_for(lambda: self._closed or generation != self._generation)

    def _serve(self, generation: int) -> None:
        command = ["bun", str(Path(__file__).with_suffix(".js")), *self._paths]
        # Do not let the open project's Bun configuration select the helper's startup code.
        with subprocess.Popen(
            command, cwd=Path(__file__).resolve().parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, env={**os.environ, "FREEHAND_MOD_CWD": os.getcwd()},
        ) as proc:
            try:
                self._draw(proc, generation)
            finally:
                self._kill(proc)
                with self._condition:
                    self._process = None

    def _draw(self, proc: subprocess.Popen[bytes], generation: int) -> None:
        previous = None
        while True:
            with self._condition:
                self._process = proc
                self._condition.wait_for(
                    lambda: self._closed or generation != self._generation or self._latest != previous
                )
                if self._closed or generation != self._generation or self._latest is None:
                    return
                previous = self._latest
            columns, busy, session, calls = previous
            payload = json.dumps({"columns": columns, "busy": busy, "session": session, "toolCalls": calls})
            timer = threading.Timer(self._TIMEOUT, self._kill, (proc,))
            timer.start()
            try:
                assert proc.stdin and proc.stdout
                proc.stdin.write(f"{payload}\n".encode())
                proc.stdin.flush()
                line = proc.stdout.readline(self._MAX_BYTES + 1)
            finally:
                timer.cancel()
            if len(line) > self._MAX_BYTES or not line.endswith(b"\n"):
                raise ValueError("Expected a bounded terminal mod response")
            self._publish(generation, self._parse(line))

    def _publish(self, generation: int, result: tuple[tuple[str, ...], str, str]) -> None:
        with self._condition:
            if self._closed or generation != self._generation or result == (self.above, self.beside, self.spinner):
                return
            self.above, self.beside, self.spinner = result
        self._invalidate()

    @classmethod
    def _parse(cls, line: bytes) -> tuple[tuple[str, ...], str, str]:
        data = json.loads(line.decode())
        if not isinstance(data, dict) or not isinstance(data.get("above"), list):
            raise ValueError("Expected terminal mod rows")
        rows = tuple(cls._plain(row) for row in data["above"])
        return rows, cls._plain(data.get("beside")), cls._plain(data.get("spinner"))

    @classmethod
    def _plain(cls, text: object) -> str:
        if not isinstance(text, str):
            raise ValueError("Expected terminal mod text")
        return "".join(char for char in cls._ANSI.sub("", text) if char.isprintable())
