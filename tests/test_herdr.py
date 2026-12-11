from __future__ import annotations

import io
import threading

import pytest
from rich.console import Console

from freehand import herdr, session, ui
from repl_driver import wait_until


class TtyBuffer(io.StringIO):
    def isatty(self) -> bool:
        return True


def pane(monkeypatch):
    for key, value in {"HERDR_ENV": "1", "HERDR_BIN_PATH": "/test/herdr", "HERDR_PANE_ID": "w1:p2",
                       "HERDR_SOCKET_PATH": "/test/socket", "HC_TERMINAL_ID": "t3"}.items():
        monkeypatch.setenv(key, value)


@pytest.mark.parametrize("missing", ["all", "HERDR_PANE_ID", "HERDR_BIN_PATH", "HERDR_SOCKET_PATH", "tty", "core-pipe"])
def test_no_reports_without_a_terminal_and_host_context(monkeypatch, missing):
    output = io.StringIO() if missing in ("tty", "core-pipe") else TtyBuffer()
    if missing != "all":
        pane(monkeypatch)
        if missing == "core-pipe":
            monkeypatch.delenv("HERDR_ENV")
        elif missing != "tty":
            monkeypatch.delenv(missing)
    calls = []
    monkeypatch.setattr(herdr.subprocess, "run", lambda *a, **kw: calls.append(a))
    reporter = herdr.HerdrReporter("session", output)
    reporter.state("working")
    reporter.close()
    assert not calls and output.getvalue() == ""


def test_slow_cli_gets_latest_state_and_resume_target_then_one_release(monkeypatch):
    pane(monkeypatch)
    calls = []
    resume = threading.Event()

    def run(args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            resume.wait(5)
            raise OSError("Herdr unavailable")

    monkeypatch.setattr(herdr.subprocess, "run", run)
    output = TtyBuffer()
    reporter = herdr.HerdrReporter("first", output)
    try:
        wait_until(lambda: len(calls) == 1)
        reporter.state("idle", session_id="second")
        reporter.state("working")
    finally:
        resume.set()
    wait_until(lambda: len(calls) == 2)
    reporter.close()
    reporter.state("blocked")
    reporter.close()

    assert output.getvalue() == ""  # Herdr takes precedence over inherited core markers.
    assert [args[2] for args in calls] == ["report-agent", "report-agent", "release-agent"]
    for args in calls:
        assert args[:2] == ["/test/herdr", "pane"]
        assert args[3:8] == ["w1:p2", "--source", "freehand", "--agent", "freehand"]
    for args, state, sid in zip(calls, ["idle", "working"], ["first", "second"]):
        assert args[args.index("--state"):] == [
            "--state", state, "--agent-session-id", sid, "--", "freehand", "--resume", sid
        ]
    seqs = [int(args[args.index("--seq") + 1]) for args in calls]
    assert seqs[0] < seqs[1] < seqs[2]


@pytest.mark.parametrize("finish_in_dialog", [True, False])
def test_turn_and_picker_report_state_without_dialog_contents(tmp_path, monkeypatch, finish_in_dialog):
    monkeypatch.setenv("HC_TERMINAL_ID", "t3")
    output = TtyBuffer()
    monkeypatch.setattr(ui, "HerdrReporter", lambda sid: herdr.HerdrReporter(sid, output))
    app = ui.Interactive(session.create(tmp_path, interactive=True), tmp_path, console=Console(file=io.StringIO()))
    finish = threading.Event()
    def send(*args):
        finish.wait(5)
        return False

    monkeypatch.setattr(app, "send", send)

    def pick(*args, **kwargs):
        if finish_in_dialog:
            finish.set()
            app.worker.join(5)
        return None

    monkeypatch.setattr(ui.tui, "select", pick)

    def run():
        app.start_turn("private question")
        try:
            app.select("Private dialog title", [])
        finally:
            finish.set()
            app.worker.join(5)
        raise RuntimeError("leave the terminal")

    monkeypatch.setattr(app, "_run", run)
    with pytest.raises(RuntimeError, match="leave the terminal"):
        app.run()
    states = ["idle", "working", "blocked", *([] if finish_in_dialog else ["working"]), "idle", "clear"]
    assert output.getvalue() == "".join(f"\x1b]7501;state={state}:app=freehand\x1b\\" for state in states)
