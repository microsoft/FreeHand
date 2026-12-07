"""Tests for user-configured footer_command above the terminal footer (issue #27)."""
from __future__ import annotations

import json
import sys
import time
from types import SimpleNamespace

from prompt_toolkit.document import Document
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.utils import get_cwidth

from fakes import FakeResponses, say
from repl_driver import Driver, wait_until
from test_terminal import Sized, plain
from freehand import hooks, session, style, tui


def test_footer_command_config_parsing(tmp_path):
    assert hooks.footer_command() is None

    session.save_setting("footer_command", "  echo hi  ")
    assert hooks.footer_command() == {
        "command": "echo hi",
        "timeout_s": hooks.DEFAULT_FOOTER_TIMEOUT_S,
        "refresh_s": None,
    }

    session.save_setting("footer_command", {"command": "python3 footer.py", "timeout_s": 2.5, "refresh_s": 30})
    assert hooks.footer_command() == {"command": "python3 footer.py", "timeout_s": 2.5, "refresh_s": 30.0}

    session.save_setting("footer_command", {"command": "   "})
    assert hooks.footer_command() is None

    session.save_setting("footer_command", {"command": "echo ok", "timeout_s": "bad", "refresh_s": -5})
    assert hooks.footer_command() == {
        "command": "echo ok",
        "timeout_s": hooks.DEFAULT_FOOTER_TIMEOUT_S,
        "refresh_s": None,
    }


def test_footer_command_keeps_last_output_on_error_and_timeout(tmp_path):
    state_file = tmp_path / "mode.txt"
    script = tmp_path / "footer.py"
    script.write_text(
        "import json, sys, time\n"
        "from pathlib import Path\n"
        "payload = json.load(sys.stdin)\n"
        f"mode = Path({str(state_file)!r}).read_text().strip()\n"
        "if mode == 'ok':\n"
        "    print(f\"m={payload['model']} tok={payload['last_context_tokens']}\")\n"
        "    print('line-two')\n"
        "elif mode == 'fail':\n"
        "    print('ignored error output')\n"
        "    sys.exit(2)\n"
        "elif mode == 'slow':\n"
        "    time.sleep(2.0)\n"
        "    print('too late')\n"
    )
    session.save_setting("footer_command", {"command": f"{sys.executable} {script}", "timeout_s": 0.2})

    payload = {
        "session": "s1",
        "cwd": str(tmp_path),
        "model": "gpt-6.1-sol",
        "reasoning_effort": "high",
        "last_context_tokens": 1234,
        "context_window": 400000,
        "cost_usd": 0.12,
    }
    updates: list[int] = []
    runner = hooks.FooterCommand(lambda: dict(payload), cwd=tmp_path, on_update=lambda: updates.append(1))
    try:
        state_file.write_text("ok")
        runner.trigger()
        wait_until(lambda: runner.lines() == ["m=gpt-6.1-sol tok=1234", "line-two"], what="initial footer")
        assert len(updates) == 1

        state_file.write_text("fail")
        payload["last_context_tokens"] = 9999
        runner.trigger()
        time.sleep(0.2)
        assert runner.lines() == ["m=gpt-6.1-sol tok=1234", "line-two"]

        state_file.write_text("slow")
        t0 = time.monotonic()
        runner.trigger()
        assert time.monotonic() - t0 < 0.1                  # trigger() never blocks on slow command
        time.sleep(0.4)
        assert runner.lines() == ["m=gpt-6.1-sol tok=1234", "line-two"]
    finally:
        runner.close()


def test_footer_command_periodic_refresh_and_close(tmp_path):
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
    session.save_setting("footer_command", {"command": f"{sys.executable} {script}", "timeout_s": 2.0,
                                            "refresh_s": 0.12})
    runner = hooks.FooterCommand(lambda: {"session": "s"}, cwd=tmp_path)
    try:
        runner.trigger()
        wait_until(lambda: runner.lines() in (["tick-2"], ["tick-3"], ["tick-4"]), what="periodic refresh")
    finally:
        runner.close()


def test_tui_footer_rows_preserve_ansi_and_truncate_to_width():
    rows = ["\x1b[32mbranch: main\x1b[0m \x1b[38;2;255;120;0m1234567890abcdefghij\x1b[0m",
            "\x1b]8;;https://example.com\x07link\x1b]8;;\x07\x07 \x1b[1;34m中文测试row\x1b[0m"]
    host = SimpleNamespace(
        busy=False, palette=style.PALETTES["dark"],
        footer_parts=lambda: ("gpt-6.1-sol · high", 0.42, "≈$1.23"),
        footer_lines=lambda: rows,
        activity=lambda: [], interrupt=lambda: None, on_paste=lambda d: d,
        paste_image=lambda: None, expand_last=lambda: None, take_back=lambda: None,
    )
    area = tui.InputArea(
        host, commands={"/help": "help"}, files=None, history=InMemoryHistory(),
        style=style.pt_style(style.PALETTES["dark"]),
        input=create_pipe_input().__enter__(), output=Sized(20),
    )
    rendered = area._footer_rows()
    text_lines = plain(rendered).split("\n")
    assert len(text_lines) == 2
    assert all(get_cwidth(line) <= 20 for line in text_lines)
    assert text_lines[0] == "branch: main 1234567"
    assert text_lines[1] == "link 中文测试row"
    assert "\x07" not in plain(rendered)
    # ANSI colors are preserved in the fragments
    assert any(st == "ansigreen" and t == "b" for st, t in rendered)
    assert any(st == "#ff7800" and t == "1" for st, t in rendered)
    assert any("ansiblue" in st and "bold" in st and t == "中" for st, t in rendered)
    # The built-in footer itself is untouched
    assert "gpt-6.1-sol" in plain(area._footer())
    # When command menu opens, footer rows are hidden with the footer
    area.buffer.set_document(Document("/", 1))
    assert area.menu_visible()


def test_interactive_footer_command_runs_on_start_and_post_turn_without_model_visibility(tmp_path):
    seen_payloads: list[dict] = []
    dump_file = tmp_path / "payloads.jsonl"
    script = tmp_path / "status.py"
    script.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "p = json.load(sys.stdin)\n"
        f"with open({str(dump_file)!r}, 'a') as f:\n"
        "    f.write(json.dumps(p) + '\\n')\n"
        "print(f\"\\x1b[36m{p['model']}\\x1b[0m tok={p['last_context_tokens']}\")\n"
    )
    session.save_setting("footer_command", {"command": f"{sys.executable} {script}", "timeout_s": 5.0})

    srv = FakeResponses([[say("all good")]])
    try:
        d = session.create(tmp_path, interactive=True, overrides={
            "provider": "openai-responses", "api_base": srv.url, "api_key_env": "", "auth": "none",
            "model": "gpt-6.1-sol", "reasoning_effort": "high", "context_window": 400000,
        })
        drv = Driver(d, tmp_path, width=100)
        try:
            wait_until(lambda: bool(drv.app.footer_lines()), what="session start footer")
            assert drv.app.footer_lines() == ["\x1b[36mgpt-6.1-sol\x1b[0m tok=0"]
            drv.turn("hello")
            wait_until(
                lambda: len(dump_file.read_text().splitlines()) >= 2,
                what="post_turn footer update",
            )
        finally:
            drv.quit()
    finally:
        srv.close()

    seen_payloads = [json.loads(line) for line in dump_file.read_text().splitlines()]
    assert len(seen_payloads) >= 2
    first, last = seen_payloads[0], seen_payloads[-1]
    assert set(first) == {
        "session", "cwd", "model", "reasoning_effort",
        "last_context_tokens", "context_window", "cost_usd",
    }
    assert first["session"] == d.name
    assert first["cwd"] == str(tmp_path)
    assert first["model"] == "gpt-6.1-sol"
    assert first["reasoning_effort"] == "high"
    assert first["last_context_tokens"] == 0
    assert first["context_window"] == 400000
    assert last["last_context_tokens"] > 0
    assert last["cost_usd"] >= 0
    # Model never sees footer_command output
    sent_json = json.dumps(srv.requests)
    assert "tok=" not in sent_json and "footer_command" not in sent_json
