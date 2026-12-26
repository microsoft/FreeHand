"""Tests for OSC 7501 Program Status Protocol reporting (issue #193)."""
from __future__ import annotations

import base64
import io
import os
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.input.vt100_parser import Vt100Parser
from prompt_toolkit.keys import Keys
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.output.plain_text import PlainTextOutput
from rich.console import Console

from fakes import FakeResponses, call, say
from freehand import cli, program_status, questions, session, tui, ui
from freehand.runtime.agent import Cancelled
from freehand.terminal_theme import ColorParser, TerminalTheme
from pty_driver import Pty, environment
from repl_driver import wait_until


@pytest.fixture(autouse=True)
def reset_program_status(monkeypatch):
    monkeypatch.delenv("FREEHAND_PROGRAM_STATUS", raising=False)
    program_status.reset_detection()
    yield
    program_status.reset_detection()


class RecordingOutput(DummyOutput):
    def __init__(self) -> None:
        self.writes: list[str] = []

    def write_raw(self, data: str) -> None:
        self.writes.append(data)


class FakeTtyIO(io.StringIO):
    def isatty(self) -> bool:
        return True


def decode_osc7501(seq: str) -> dict[str, str]:
    assert seq.startswith("\x1b]7501;") and seq.endswith("\x1b\\")
    body = seq[len("\x1b]7501;"):-len("\x1b\\")]
    fields = dict(part.split("=", 1) for part in body.split(":"))
    if "msg" in fields:
        fields["msg_decoded"] = base64.b64decode(fields["msg"]).decode("utf-8")
    return fields


def test_large_status_message_is_clipped_at_a_character_boundary():
    report = program_status.format_report("error", msg="\n  " + "界" * 1000000 + "\nother")
    assert decode_osc7501(report)["msg_decoded"] == "界" * 512


def test_encode_msg_caps_sanitized_first_line_at_512_chars():
    decoded = base64.b64decode(program_status.encode_msg("x" * 600 + "\nother")).decode("utf-8")
    assert decoded == "x" * 512
    assert program_status.encode_msg("  ok\n" + "y" * 600) == base64.b64encode(b"ok").decode("ascii")


@pytest.mark.parametrize("msg, expected", [
    ("a\tb", "a b"),
    ("\x1b[31mfailed\x1b[0m: \x01bad\x00\x7f\x85", "failed: bad"),
    ("\x1b]8;;http://x\x07link\x1b]8;;\x07 \x9b!", "link !"),
    ("\x1b\x02", ""),
])
def test_encode_msg_strips_control_characters(msg, expected):
    assert base64.b64decode(program_status.encode_msg(msg)).decode("utf-8") == expected


def test_reports_bypass_the_shared_output_buffer():
    out = RecordingOutput()
    out.stdout = FakeTtyIO()
    pstatus = program_status.ProgramStatus(output=out)
    pstatus.on_status_reply("?")
    worker = threading.Thread(target=pstatus.report, args=("working",))
    worker.start()
    worker.join(5)
    assert out.stdout.getvalue() == program_status.format_report("working")
    assert out.writes == []


@pytest.mark.parametrize("reply", ["state=idle", "supported=1"])
def test_reply_without_question_mark_is_not_support(reply):
    assert program_status.record_probe_reply(f"\x1b]7501;{reply}\x1b\\".encode()) is False
    out = RecordingOutput()
    inp = SimpleNamespace(vt100_parser=Vt100Parser(lambda k: None))
    seen: list[str] = []
    theme = TerminalTheme(inp, out, lambda _t: None, status_reply=seen.append)
    try:
        inp.vt100_parser.feed(f"\x1b]7501;{reply}\x1b\\")
        assert seen == []
    finally:
        theme.close()


def test_menu_during_a_turn_is_not_blocked_but_a_waiting_question_is(tmp_path, monkeypatch):
    monkeypatch.setenv("FREEHAND_PROGRAM_STATUS", "1")
    session.save_setting("theme", "dark")
    session.set_trust(tmp_path, True)
    ask = call("request_user_input", 1, questions=[{"title": "Which name?"}], wait=True)
    srv = FakeResponses([[ask], [say("ok")]])
    try:
        d = session.create(tmp_path, interactive=True, overrides={
            "provider": "openai-responses", "api_base": srv.url, "api_key_env": "", "auth": "none",
        })
        with create_pipe_input() as inp:
            out = RecordingOutput()
            app = ui.Interactive(d, tmp_path, console=Console(file=io.StringIO(), width=100),
                                 pt_input=inp, pt_output=out)
            monkeypatch.setattr(app.snaps, "checkpoint", lambda label: None)
            monkeypatch.setattr(tui, "select", lambda *a, **kw: 0)

            def states():
                return [decode_osc7501(w)["state"] for w in out.writes if w.startswith("\x1b]7501;state=")]

            def scripted_loop(_patch):
                app.start_turn("hi")
                wait_until(lambda: app.questions.snapshot() and states()[-1] == "blocked")
                blocked = decode_osc7501(out.writes[-1])
                assert (blocked["kind"], blocked["msg_decoded"]) == ("question", "Which name?")
                before = states()
                app.select("Theme", [("dark", "")])
                assert states() == before
                app.questions.answer(app.questions.snapshot()[0]["id"], ["demo"])
                wait_until(lambda: not app.busy)
                assert states() == ["idle", "working", "blocked", "working", "done"]
                return 0

            monkeypatch.setattr(app, "loop", scripted_loop)
            assert app.run() == 0
    finally:
        srv.close()


def test_menu_opened_while_a_request_runs_keeps_working(tmp_path, monkeypatch):
    monkeypatch.setenv("FREEHAND_PROGRAM_STATUS", "1")
    app = SimpleNamespace(busy=True, program_status=program_status.ProgramStatus(output=RecordingOutput()))
    assert ui.Interactive.report_blocked(app, "question", "Theme") is False
    assert app.program_status.output.writes == []


def test_non_waiting_question_does_not_block():
    entered: list[str] = []
    box = questions.Questions(threading.RLock(), lambda: None, lambda _t: None, blocks=entered.append)
    box({"questions": [{"title": "Which?"}]}, lambda: None)
    assert entered == []


def test_format_report_wire_syntax_and_base64_msg():
    assert program_status.format_report("working") == "\x1b]7501;state=working:app=freehand\x1b\\"
    assert program_status.format_report("working", progress=42) == (
        "\x1b]7501;state=working:app=freehand:progress=42\x1b\\"
    )
    assert program_status.format_report("done") == "\x1b]7501;state=done:app=freehand\x1b\\"
    assert program_status.format_report("idle") == "\x1b]7501;state=idle:app=freehand\x1b\\"
    assert program_status.format_report("clear") == "\x1b]7501;state=clear:app=freehand\x1b\\"

    err = program_status.format_report("error", msg="first line — failed\nsecond line")
    parsed = decode_osc7501(err)
    assert parsed["state"] == "error"
    assert parsed["app"] == "freehand"
    assert parsed["msg_decoded"] == "first line — failed"

    blk = program_status.format_report("blocked", kind="permission", msg="Do you trust this?")
    parsed_blk = decode_osc7501(blk)
    assert parsed_blk["state"] == "blocked"
    assert parsed_blk["app"] == "freehand"
    assert parsed_blk["kind"] == "permission"
    assert parsed_blk["msg_decoded"] == "Do you trust this?"

    with pytest.raises(ValueError):
        program_status.format_report("bogus")


def test_non_tty_outputs_stay_silent_even_with_override(monkeypatch):
    monkeypatch.setenv("FREEHAND_PROGRAM_STATUS", "1")
    buf = io.StringIO()
    plain_out = PlainTextOutput(buf)
    pstatus = program_status.ProgramStatus(output=plain_out)
    pstatus.probe()
    pstatus.report("working")
    pstatus.push_blocked("question", "Pick")
    pstatus.pop_blocked()
    pstatus.report("done")
    pstatus.clear()
    assert buf.getvalue() == ""

    pipe_stream = io.StringIO()
    stream_status = program_status.ProgramStatus(stream=pipe_stream)
    stream_status.report("working")
    stream_status.report("done")
    assert pipe_stream.getvalue() == ""


def test_env_override_zero_disables_all_queries_and_reports(monkeypatch):
    monkeypatch.setenv("FREEHAND_PROGRAM_STATUS", "0")
    out = RecordingOutput()
    inp = SimpleNamespace(vt100_parser=Vt100Parser(lambda k: None))
    pstatus = program_status.ProgramStatus(inp, out)
    pstatus.probe()
    pstatus.on_status_reply("?")
    pstatus.report("working")
    pstatus.report("done")
    assert out.writes == []


def test_late_reply_after_da1_recovers_and_emits_current_state():
    keys: list = []
    out = RecordingOutput()
    inp = SimpleNamespace(vt100_parser=Vt100Parser(keys.append))
    pstatus = program_status.ProgramStatus(inp, out)
    theme = TerminalTheme(inp, out, lambda _t: None,
                          status_reply=pstatus.on_status_reply, da1_reply=pstatus.on_da1)
    try:
        pstatus.probe()
        assert out.writes == [program_status.QUERY + program_status.DA1_QUERY]
        # Terminal answers DA1 without 7501 first: should not emit yet, and must not leak DA1 as keys
        inp.vt100_parser.feed("\x1b[?62;22c")
        pstatus.report("working")
        assert len(out.writes) == 1
        assert keys == []

        # Late OSC 7501 reply arrives later -> recovers and immediately emits current state ("working")
        inp.vt100_parser.feed("\x1b]7501;?:states=idle,working\x1b\\")
        assert keys == []
        assert len(out.writes) == 2
        assert decode_osc7501(out.writes[-1]) == {"state": "working", "app": "freehand"}

        pstatus.report("done")
        assert decode_osc7501(out.writes[-1]) == {"state": "done", "app": "freehand"}
    finally:
        theme.close()


def test_color_parser_splits_and_pasted_osc7501():
    for report in ("\x1b]7501;state=idle\x1b\\", "\x1b]7501;supported=1\x07", "\x1b[?62;22c"):
        for split in range(len(report) + 1):
            keys, reports = [], []
            parser = ColorParser(keys.append, lambda m: reports.append(m.group()))
            parser.feed("a" + report[:split])
            if split >= 3:
                parser.flush()
            parser.feed(report[split:] + "b")
            parser.flush()
            assert reports == [report]
            assert [k.data for k in keys] == ["a", "b"]

    pasted = "echo \x1b]7501;state=working\x1b\\\x1b[?62;22c"
    keys, reports = [], []
    parser = ColorParser(keys.append, lambda m: reports.append(m.group()))
    parser.feed("\x1b[200~" + pasted + "\x1b[201~")
    parser.flush()
    assert reports == []
    assert [(k.key, k.data) for k in keys] == [(Keys.BracketedPaste, pasted)]


def test_record_probe_reply_requires_7501_before_da1():
    assert program_status.record_probe_reply(b"\x1b]11;rgb:0/0/0\x1b\\\x1b[?62;22c") is False
    program_status.reset_detection()
    assert program_status.record_probe_reply(b"\x1b[?62;22c\x1b]7501;?\x1b\\") is False
    program_status.reset_detection()
    assert program_status.record_probe_reply(b"\x1b]7501;?\x1b\\\x1b[?62;22c") is True


def test_interactive_lifecycle_states_blocked_error_abort_and_clear(tmp_path, monkeypatch):
    monkeypatch.setenv("FREEHAND_PROGRAM_STATUS", "1")
    session.save_setting("theme", "dark")
    session.set_trust(tmp_path, True)

    srv = FakeResponses([[say("ok")]])
    try:
        d = session.create(tmp_path, interactive=True, overrides={
            "provider": "openai-responses", "api_base": srv.url, "api_key_env": "", "auth": "none",
        })
        with create_pipe_input() as inp:
            out = RecordingOutput()
            app = ui.Interactive(d, tmp_path, console=Console(file=io.StringIO(), width=100),
                                 pt_input=inp, pt_output=out)

            monkeypatch.setattr(app.snaps, "checkpoint", lambda label: None)   # file snapshots are not under test

            def scripted_loop(_patch):
                # Startup sets idle
                assert decode_osc7501(out.writes[-1]) == {"state": "idle", "app": "freehand"}
                # Turn 1: working -> done
                app.start_turn("hi")
                wait_until(lambda: not app.busy)
                assert [decode_osc7501(w)["state"] for w in out.writes[-2:]] == ["working", "done"]
                # Dialog while done -> blocked(question), then restores done
                t = threading.Thread(target=lambda: app.select("Theme", [("dark", ""), ("light", "")]), daemon=True)
                t.start()
                wait_until(lambda: app.asking == "Theme")
                assert decode_osc7501(out.writes[-1]) == {
                    "state": "blocked", "app": "freehand", "kind": "question",
                    "msg": base64.b64encode(b"Theme").decode("ascii"), "msg_decoded": "Theme",
                }
                inp.send_text("\x1b")
                t.join(5)
                assert decode_osc7501(out.writes[-1]) == {"state": "done", "app": "freehand"}
                # Turn 2: non-retryable error -> error with first line msg
                monkeypatch.setattr(app.agent, "submit", lambda *a, **kw: ("error", "invalid request\ndetails"))
                app.start_turn("fail")
                wait_until(lambda: not app.busy)
                err_fields = decode_osc7501(out.writes[-1])
                assert err_fields["state"] == "error"
                assert err_fields["msg_decoded"] == "invalid request"
                # Turn 3: aborted run -> idle
                monkeypatch.setattr(app.agent, "submit", lambda *a, **kw: (_ for _ in ()).throw(Cancelled()))
                app.start_turn("abort")
                wait_until(lambda: not app.busy)
                assert decode_osc7501(out.writes[-1]) == {"state": "idle", "app": "freehand"}
                return 0

            monkeypatch.setattr(app, "loop", scripted_loop)
            assert app.run() == 0
            assert decode_osc7501(out.writes[-1]) == {"state": "clear", "app": "freehand"}
    finally:
        srv.close()


def test_busy_resume_reports_error_and_propagates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FREEHAND_PROGRAM_STATUS", "1")
    directory = session.create(tmp_path, interactive=True)
    tty = FakeTtyIO()
    busy = ui.SessionBusy("private diagnostic")
    with patch.object(ui.Agent, "start", autospec=True, side_effect=busy):
        assert ui.run_headless(directory, console=Console(file=tty), message="continue") == (2, "")
    reports = re.findall(r"\x1b\]7501;[^\x1b]*\x1b\\", tty.getvalue())
    assert reports == [program_status.format_report("working"),
                       program_status.format_report("error", msg="private diagnostic")]


def test_headless_emits_only_on_tty_stderr(tmp_path, monkeypatch):
    srv = FakeResponses([[say("done")], [say("done")]])
    try:
        d1 = session.create(tmp_path, interactive=False, overrides={
            "provider": "openai-responses", "api_base": srv.url, "api_key_env": "", "auth": "none",
        })
        (d1 / "task.md").write_text("hi\n", encoding="utf-8")
        monkeypatch.setenv("FREEHAND_PROGRAM_STATUS", "1")
        tty_err = FakeTtyIO()
        rc, _ = ui.run_headless(d1, console=Console(file=tty_err, force_terminal=True, width=100))
        assert rc == 0
        reports = [decode_osc7501(m.group()) for m in re.finditer(r"\x1b\]7501;[^\x1b]*\x1b\\", tty_err.getvalue())]
        assert [r["state"] for r in reports] == ["working", "done"]

        d2 = session.create(tmp_path, interactive=False, overrides={
            "provider": "openai-responses", "api_base": srv.url, "api_key_env": "", "auth": "none",
        })
        (d2 / "task.md").write_text("hi again\n", encoding="utf-8")
        pipe_err = io.StringIO()
        rc2, _ = ui.run_headless(d2, console=Console(file=pipe_err, force_terminal=False, width=100))
        assert rc2 == 0
        assert "\x1b]7501;" not in pipe_err.getvalue()
    finally:
        srv.close()


def test_ask_trust_reports_blocked_permission(tmp_path, monkeypatch):
    monkeypatch.setenv("FREEHAND_PROGRAM_STATUS", "1")
    session.save_setting("theme", "dark")
    fake_out = FakeTtyIO()
    monkeypatch.setattr(cli.sys, "stdout", fake_out)
    monkeypatch.setattr(program_status, "stream_is_tty", lambda s: s is fake_out)
    monkeypatch.setattr(tui, "select", lambda *a, **kw: 0)
    assert cli.ask_trust(tmp_path) is True
    reports = [decode_osc7501(m.group()) for m in re.finditer(r"\x1b\]7501;[^\x1b]*\x1b\\", fake_out.getvalue())]
    assert reports[0]["state"] == "blocked"
    assert reports[0]["kind"] == "permission"
    assert reports[0]["msg_decoded"] == "Do you trust the files in this folder?"
    assert reports[-1]["state"] == "idle"


class StatusTerminal(Pty):
    """PTY terminal that answers OSC 7501 probes (optionally late after DA1)."""

    def __init__(self, *args, late: bool = False, **kwargs):
        self.late = late
        super().__init__(*args, **kwargs)

    def _read(self):
        pending = b""
        query = re.compile(rb"\x1b\]11;\?\x1b\\|\x1b\]7501;\?\x1b\\|\x1b\[6n|\x1b\[\?2031\$p|\x1b\[c")
        while True:
            try:
                chunk = os.read(self.master, 65536)
            except OSError:
                return
            if not chunk:
                return
            with self._lock:
                self._buf += chunk
            pending += chunk
            end = 0
            for match in query.finditer(pending):
                end = match.end()
                g = match.group()
                if g == b"\x1b[6n":
                    os.write(self.master, b"\x1b[1;1R")
                elif g == b"\x1b]11;?\x1b\\":
                    os.write(self.master, b"\x1b]11;rgb:0000/0000/0000\x1b\\")
                elif g == b"\x1b[?2031$p":
                    os.write(self.master, b"\x1b[?2031;0$y")
                elif g == b"\x1b[c":
                    os.write(self.master, b"\x1b[?62;22c")
                    if self.late:
                        def delayed():
                            time.sleep(0.15)
                            try:
                                os.write(self.master, b"\x1b]7501;?\x1b\\")
                            except OSError:
                                pass
                        threading.Thread(target=delayed, daemon=True).start()
                elif g == b"\x1b]7501;?\x1b\\" and not self.late:
                    os.write(self.master, b"\x1b]7501;?\x1b\\")
            pending = pending[end:][-64:]


@pytest.mark.parametrize("late", [False, True])
def test_pty_osc7501_startup_and_late_reply(tmp_path, isolated_home, late):
    session.save_setting("auth", "none")
    session.save_setting("api_base", "http://127.0.0.1:1")
    session.save_setting("theme", "dark")
    session.set_trust(tmp_path, True)
    term = StatusTerminal([], tmp_path, environment(tmp_path, isolated_home), late=late)
    try:
        term.wait_for("Ask anything")
        wait_until(lambda: "\x1b]7501;state=idle:app=freehand\x1b\\" in term.raw, timeout=10.0,
                   what="OSC 7501 idle report")
        term.send("\x04")
        assert term.wait_exit() == 0
        assert "\x1b]7501;state=clear:app=freehand\x1b\\" in term.raw
        assert "7501" not in term.text
    finally:
        term.close()
