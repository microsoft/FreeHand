"""Tests for a user status-line command shown above the terminal footer (issue #697)."""
from __future__ import annotations

import asyncio
import json
import shlex
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from prompt_toolkit.data_structures import Size
from prompt_toolkit.document import Document
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.utils import get_cwidth

from fakes import FakeResponses, say
from repl_driver import Driver, wait_until
from test_terminal import plain
from freehand import hooks, session, style, tui


class Screen(DummyOutput):
    """A terminal of a known size: the status row drops rows on a short one."""

    def __init__(self, columns: int, rows: int = 40) -> None:
        self.columns, self.rows = columns, rows

    def get_size(self) -> Size:
        return Size(rows=self.rows, columns=self.columns)


def _command(script: Path) -> str:
    return shlex.join([Path(sys.executable).as_posix(), script.as_posix()])


def test_status_line_config_parsing(tmp_path):
    assert hooks.status_line_command() is None

    session.save_setting("status_line", "  echo hi  ")
    assert hooks.status_line_command() == {
        "command": "echo hi",
        "timeout_s": hooks.DEFAULT_FOOTER_TIMEOUT_S,
        "refresh_s": None,
        "max_lines": hooks.DEFAULT_STATUS_MAX_LINES,
    }

    session.save_setting("status_line", {"command": "python3 line.py", "timeout_s": 2.5, "refresh_s": 30})
    assert hooks.status_line_command() == {"command": "python3 line.py", "timeout_s": 2.5, "refresh_s": 30.0,
                                           "max_lines": hooks.DEFAULT_STATUS_MAX_LINES}

    session.save_setting("status_line", {"command": "   "})
    assert hooks.status_line_command() is None

    session.save_setting("status_line", {"command": "echo ok", "timeout_s": "bad", "refresh_s": -5})
    assert hooks.status_line_command() == {
        "command": "echo ok",
        "timeout_s": hooks.DEFAULT_FOOTER_TIMEOUT_S,
        "refresh_s": None,
        "max_lines": hooks.DEFAULT_STATUS_MAX_LINES,
    }

    # the boolean status_line of a session's own config is not a command
    session.save_setting("status_line", True)
    assert hooks.status_line_command() is None

    # footer_command stays accepted as the name PR #251 gave it
    session.save_setting("status_line", None)
    session.save_setting("footer_command", {"command": "echo legacy", "timeout_s": 1.0})
    assert hooks.status_line_command() == {"command": "echo legacy", "timeout_s": 1.0, "refresh_s": None,
                                           "max_lines": hooks.DEFAULT_STATUS_MAX_LINES}


def test_max_lines_defaults_to_one_and_is_clamped_between_one_and_ten():
    for raw, expected in ((None, 1), (1, 1), (3, 3), (0, 1), (-4, 1), (10, 10), (50, 10), ("4", 4), ("bad", 1),
                          (True, 1), (2.9, 2)):
        session.save_setting("status_line", {"command": "echo ok"} | ({} if raw is None else {"max_lines": raw}))
        assert hooks.status_line_command()["max_lines"] == expected, raw


def test_single_row_keeps_only_the_first_line_even_when_blank(tmp_path):
    script = tmp_path / "line.py"
    spec = {"command": _command(script), "timeout_s": hooks.DEFAULT_FOOTER_TIMEOUT_S}
    script.write_text("print('first')\nprint('second')\n")
    assert hooks.run_status_line_command(spec, {}, tmp_path) == "first"
    script.write_text("print()\nprint('second')\n")
    assert hooks.run_status_line_command(spec, {}, tmp_path) is None
    assert hooks.run_status_line_command(spec | {"max_lines": 1}, {}, tmp_path) is None
    assert hooks.run_status_line_command(spec | {"max_lines": 2}, {}, tmp_path) == "second"


def test_periodic_status_refresh_has_a_one_second_floor():
    for key in ("footer_command", "status_line"):
        for raw, expected in ((0.001, 1.0), (0, None), (-1, None), (2.5, 2.5)):
            session.save_setting(key, {"command": "echo ok", "refresh_s": raw})
            assert hooks.status_line_command()["refresh_s"] == expected


def test_status_line_settings_do_not_change_existing_hook_timeouts():
    session.save_setting("hooks", {"post_turn": [
        {"command": "echo ok", "timeout_s": t} for t in (0, -5, 0.2, 10, 300, "invalid")
    ]})
    assert [spec["timeout_s"] for spec in hooks.configured("post_turn")] == [1, 1, 1, 10, 120, 15]


def test_status_line_keeps_its_lines_up_to_max_lines_and_clears_on_error_or_timeout(tmp_path):
    state_file = tmp_path / "mode.txt"
    script = tmp_path / "line.py"
    script.write_text(
        "import json, sys, time\n"
        "from pathlib import Path\n"
        "payload = json.load(sys.stdin)\n"
        f"mode = Path({str(state_file)!r}).read_text().strip()\n"
        "if mode == 'ok':\n"
        "    print(f\"m={payload['model']} tok={payload['last_context_tokens']}\")\n"
        "    print('second-line')\n"
        "    print('   ')\n"
        "    print('third-line')\n"
        "elif mode == 'many':\n"
        "    for n in range(1, 9):\n"
        "        print(f'row-{n}')\n"
        "elif mode == 'fail':\n"
        "    print('ignored error output')\n"
        "    sys.exit(2)\n"
        "elif mode == 'empty':\n"
        "    print()\n"
        "elif mode == 'slow':\n"
        "    time.sleep(2.0)\n"
        "    print('too late')\n"
    )
    session.save_setting("status_line", {"command": _command(script), "timeout_s": 5.0, "max_lines": 3})

    payload = {"model": "gpt-6.1-sol", "last_context_tokens": 1234}
    updates: list[int] = []
    runner = hooks.StatusLineCommand(lambda: dict(payload), cwd=tmp_path, on_update=lambda: updates.append(1))
    try:
        want = "m=gpt-6.1-sol tok=1234\nsecond-line\nthird-line"
        state_file.write_text("ok")
        runner.trigger()
        wait_until(lambda: runner.line() == want, what="initial status line")
        assert len(updates) == 1

        state_file.write_text("many")
        runner.trigger()
        wait_until(lambda: runner.line() == "row-1\nrow-2\nrow-3", what="capped to max_lines")

        state_file.write_text("fail")
        runner.trigger()
        wait_until(lambda: runner.line() is None, what="cleared on non-zero exit")

        state_file.write_text("ok")
        runner.trigger()
        wait_until(lambda: runner.line() == want, what="restored status line")

        session.save_setting("status_line", {"command": _command(script), "timeout_s": 0.2})
        state_file.write_text("slow")
        t0 = time.monotonic()
        runner.trigger()
        assert time.monotonic() - t0 < 0.1                  # trigger() never blocks on a slow command
        wait_until(lambda: runner.line() is None, what="cleared on timeout")

        state_file.write_text("empty")
        spec = {"command": _command(script), "timeout_s": 5.0}
        assert hooks.run_status_line_command(spec, payload, tmp_path) is None
    finally:
        runner.close()


def test_status_line_refreshes_while_idle_and_not_during_a_turn(tmp_path):
    counter_file = tmp_path / "count.txt"
    counter_file.write_text("0")
    script = tmp_path / "tick.py"
    script.write_text(
        "from pathlib import Path\n"
        f"p = Path({str(counter_file)!r})\n"
        "n = int(p.read_text()) + 1\n"
        "p.write_text(str(n))\n"
        "print(f'tick-{n}')\n"
    )
    session.save_setting("status_line", {"command": _command(script), "timeout_s": 2.0,
                                         "refresh_s": 0.12})
    busy = {"on": False}
    runner = hooks.StatusLineCommand(lambda: {"session": "s"}, cwd=tmp_path, idle=lambda: not busy["on"])
    try:
        runner.trigger()
        wait_until(lambda: (runner.line() or "").startswith("tick-"), what="first status line")
        busy["on"] = True
        seen = counter_file.read_text()
        time.sleep(1.2)  # past the minimum refresh interval, while the session is busy
        assert counter_file.read_text() == seen, "refresh ticks wait while a turn is running"
        busy["on"] = False
        wait_until(lambda: counter_file.read_text() != seen, what="refresh after the turn ends")
    finally:
        runner.close()


def test_tui_status_row_preserves_ansi_and_truncates_to_width():
    # Measuring wrapped input lets prompt_toolkit start loading the buffer history.
    asyncio.run(_check_status_rows())


async def _check_status_rows():
    row = "\x1b]8;;https://example.com\x07link\x1b]8;;\x07\x07 \x1b[1;34m中文测试row\x1b[0m extra"
    host = SimpleNamespace(
        busy=False, palette=style.PALETTES["dark"],
        footer_parts=lambda: ("gpt-6.1-sol", 0.42, "≈$1.23"),
        status_line_text=lambda: row,
        activity=lambda: [], interrupt=lambda: None, on_paste=lambda d: d,
        paste_image=lambda: None, expand_last=lambda: None, take_back=lambda: None,
    )
    area = tui.InputArea(
        host, commands={"/help": "help"}, files=None, history=InMemoryHistory(),
        style=style.pt_style(style.PALETTES["dark"]),
        input=create_pipe_input().__enter__(), output=Screen(20),
    )
    rendered = area._status_row()
    assert "\n" not in plain(rendered)
    assert get_cwidth(plain(rendered)) <= 20
    assert plain(rendered) == "link 中文测试row ext"[:get_cwidth(plain(rendered))]
    assert "\x07" not in plain(rendered)
    # ANSI colors are preserved in the fragments
    assert any("ansiblue" in st and "bold" in st and t == "中" for st, t in rendered)
    # The built-in footer itself is untouched
    assert "gpt-6.1-sol" in plain(area._footer())
    # Several lines become several rows, each clipped to the width, blank lines skipped
    host.status_line_text = lambda: "\x1b[1;34mfirst\x1b[0m row\n\n  \nsecond \x1b[32mline\x1b[0m here"
    rows = area._status_row()
    assert plain(rows).split("\n") == ["first row", "second line here"]
    assert all(get_cwidth(row) <= 20 for row in plain(rows).split("\n"))
    assert any("ansiblue" in st and t == "f" for st, t in rows)
    assert any("ansigreen" in st for st, _ in rows)

    # A short terminal shows fewer rows rather than pushing the input box up
    host.status_line_text = lambda: "\n".join(f"row-{n}" for n in range(1, 9))
    host.activity = lambda: [("", "Working…\nQueued message")]
    short = tui.InputArea(
        host, commands={"/help": "help"}, files=None, history=InMemoryHistory(),
        style=style.pt_style(style.PALETTES["dark"]),
        input=create_pipe_input().__enter__(), output=Screen(20, rows=10),
    )
    short.buffer.set_document(Document("hello"))
    assert plain(short._status_row()).split("\n") == [f"row-{n}" for n in range(1, 5)]

    short.buffer.set_document(Document("first\nsecond\nthird"))
    assert plain(short._status_row()) == "row-1\nrow-2"
    short.buffer.set_document(Document("x" * 45))  # three visual rows, even without newlines
    assert plain(short._status_row()) == "row-1\nrow-2"
    host.busy = True
    assert short._status_row() == []
    host.busy = False
    short.app.output.rows = 6
    short.buffer.set_document(Document("hello"))
    assert short._status_row() == []

    # With no status line the row is empty
    host.status_line_text = lambda: None
    assert area._status_row() == []
    # When the command menu opens, the status row is hidden with the footer
    area.buffer.set_document(Document("/", 1))
    assert area.menu_visible()


def test_interactive_status_line_runs_on_start_and_post_turn_without_model_visibility(tmp_path):
    dump_file = tmp_path / "payloads.jsonl"
    script = tmp_path / "status.py"
    script.write_text(
        "import json, sys\n"
        "p = json.load(sys.stdin)\n"
        f"with open({str(dump_file)!r}, 'a') as f:\n"
        "    f.write(json.dumps(p) + '\\n')\n"
        "print(f\"\\x1b[36m{p['model']}\\x1b[0m {p['status']} tok={p['last_context_tokens']}\")\n"
        "print('second line also shown')\n"
    )
    session.save_setting("status_line", {"command": _command(script), "timeout_s": 5.0, "max_lines": 2})

    srv = FakeResponses([[say("all good")]])
    try:
        d = session.create(tmp_path, interactive=True, overrides={
            "provider": "openai-responses", "api_base": srv.url, "api_key_env": "", "auth": "none",
            "model": "gpt-6.1-sol", "reasoning_effort": "high", "context_window": 400000,
        })
        drv = Driver(d, tmp_path, width=100)
        try:
            wait_until(lambda: "second line also shown" in (drv.app.status_line_text() or ""),
                       what="session start status line")
            assert len((drv.app.status_line_text() or "").splitlines()) == 2
            drv.turn("hello")
            wait_until(
                lambda: len(dump_file.read_text().splitlines()) >= 2 and "idle" in (drv.app.status_line_text() or ""),
                what="post_turn status line update",
            )
        finally:
            drv.quit()
    finally:
        srv.close()

    seen_payloads = [json.loads(line) for line in dump_file.read_text().splitlines()]
    assert len(seen_payloads) >= 2
    first, last = seen_payloads[0], seen_payloads[-1]
    assert set(first) == {
        "session", "cwd", "model", "provider", "effort",
        "last_context_tokens", "context_window", "input_tokens", "output_tokens",
        "cost_usd", "elapsed_s", "status",
    }
    assert first["session"] == d.name
    assert first["cwd"] == str(tmp_path)
    assert first["model"] == "gpt-6.1-sol"
    assert first["provider"] == "openai-responses"
    assert first["effort"] == "high"
    assert first["last_context_tokens"] == 0
    assert first["context_window"] == 400000
    assert last["last_context_tokens"] > 0
    assert last["input_tokens"] > 0
    assert last["output_tokens"] > 0
    assert last["cost_usd"] >= 0
    assert last["status"] == "idle"
    assert isinstance(last["elapsed_s"], (int, float))
    # Model never sees status-line output
    sent_json = json.dumps(srv.requests)
    assert "tok=" not in sent_json and "second line also shown" not in sent_json
