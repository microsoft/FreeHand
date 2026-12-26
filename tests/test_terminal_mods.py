import json
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

from freehand import terminal_mods
from freehand.terminal_mods import TerminalMods


class TestTerminalMods(unittest.TestCase):
    _ECHO = """
import json, sys
for count, line in enumerate(sys.stdin, 1):
    data = json.loads(line)
    print(json.dumps({'above': [line.strip()], 'beside': data['session'], 'spinner': str(count)}))
"""

    def setUp(self) -> None:
        self.changed = threading.Event()
        self.started = threading.Event()
        self.processes: list[subprocess.Popen[bytes]] = []
        self.commands: list[list[str]] = []
        self.script = self._ECHO
        real_popen = subprocess.Popen

        def start(command: list[str], **kwargs: object) -> subprocess.Popen[bytes]:
            self.commands.append(command)
            process = real_popen([sys.executable, "-u", "-c", self.script], **kwargs)
            self.processes.append(process)
            self.started.set()
            return process

        helper = patch.object(subprocess, "Popen", autospec=True, side_effect=start)
        self.popen = helper.start()
        self.addCleanup(helper.stop)
        self.path = str(Path.home() / "my mod.ts")
        self.mods = TerminalMods(["relative.ts", "~/my mod.ts", __file__], self.changed.set)
        self.addCleanup(self.mods.close)

    def test_empty_or_relative_paths__no_process(self) -> None:
        for paths in ([], ["./mod.ts", "../other.js"]):
            mods = TerminalMods(paths, self.changed.set)
            mods.update(80, False, "first", 0)
            mods.close()
        self.popen.assert_not_called()

    def test_multiple_draws__deduplicates_and_reuses_helper(self) -> None:
        self.mods.update(80, False, "first", 0)
        self.assertTrue(self.changed.wait(3))
        self.changed.clear()
        self.mods.update(80, False, "first", 0)
        self.mods.update(120, True, "first", 3)
        self.assertTrue(self.changed.wait(3))
        helper = str(Path(terminal_mods.__file__).with_suffix(".js"))
        self.assertEqual([["bun", helper, self.path, __file__]], self.commands)
        self.assertEqual("2", self.mods.spinner)
        self.assertEqual({"columns": 120, "busy": True, "session": "first", "toolCalls": 3},
                         json.loads(self.mods.above[0]))

    def test_switch_session__discards_state_and_restarts_helper(self) -> None:
        self.mods.update(80, True, "first", 4)
        self.assertTrue(self.changed.wait(3))
        self.changed.clear()
        self.mods.update(80, False, "second", 0)
        self.assertTrue(self.changed.wait(3))
        self.assertEqual("second", self.mods.beside)
        self.assertEqual("1", self.mods.spinner)
        self.assertIsNotNone(self.processes[0].poll())

    def test_terminal_controls__only_plain_text_reaches_ui(self) -> None:
        response = json.dumps({"above": ["\x1b[31mred\x1b[0m\n"], "beside": "\x1b]0;title\x07ok\r",
                               "spinner": "\x9b2J\x00⠋\u202e"})
        self.script = f"input(); print({response!r})"
        self.mods.update(80, False, "first", 0)
        self.assertTrue(self.changed.wait(3))
        self.assertEqual(("red",), self.mods.above)
        self.assertEqual("ok", self.mods.beside)
        self.assertEqual("⠋", self.mods.spinner)

    def test_bad_reply__clears_previous_output_and_stops_helper(self) -> None:
        for reply in ("not JSON", '{"above":[1],"beside":"","spinner":""}', "x" * 17000):
            with self.subTest(reply=reply[:20]):
                self.changed.clear()
                self.script = self._ECHO + f"    input(); print({reply!r})\n"
                mods = TerminalMods([self.path], self.changed.set)
                self.addCleanup(mods.close)
                mods.update(80, False, "first", 0)
                self.assertTrue(self.changed.wait(3))
                self.changed.clear()
                mods.update(81, False, "first", 0)
                self.assertTrue(self.changed.wait(3))
                self.assertEqual(((), "", ""), (mods.above, mods.beside, mods.spinner))
                self.assertIsNotNone(self.processes[-1].poll())
                mods.close()

    def test_missing_bun__falls_back_without_redraw(self) -> None:
        def missing(*args: object, **kwargs: object) -> None:
            self.started.set()
            raise FileNotFoundError

        self.popen.side_effect = missing
        self.mods.update(80, True, "first", 1)
        self.assertTrue(self.started.wait(3))
        self.mods.close()
        self.assertFalse(self.changed.is_set())

    def test_hung_helper__times_out_without_blocking_draws(self) -> None:
        self.script = "import time; time.sleep(30)"
        with patch.object(TerminalMods, "_TIMEOUT", 0.5):
            self.mods.update(80, True, "first", 1)
            self.assertTrue(self.started.wait(3))
            for columns in range(80, 200):
                self.mods.update(columns, True, "first", 1)
            self.assertIsNone(self.processes[0].poll())
            self.processes[0].wait(timeout=3)
        self.assertFalse(self.changed.is_set())

    def test_close_during_hang__kills_helper_and_ignores_future_updates(self) -> None:
        self.script = "import time; time.sleep(30)"
        self.mods.update(80, True, "first", 1)
        self.assertTrue(self.started.wait(3))
        self.mods.close()
        self.assertIsNotNone(self.processes[0].poll())
        self.mods.update(100, False, "second", 0)
        self.mods.close()
        self.popen.assert_called_once()
