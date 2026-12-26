"""Tests for OSC 7577 Program Resume Protocol (rev 0.6)."""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import io
import os
import re
import signal
import sys
import time

from fakes import FakeResponses, call, say
from freehand import cli, program_resume, session, ui
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.output.plain_text import PlainTextOutput
from prompt_toolkit.output.vt100 import Vt100_Output
import pytest
from repl_driver import wait_until
from rich.console import Console

SPEC_SAMPLE = "dummy-token-replace-me"
_OSC7577_RE = re.compile(r"\x1b\]7577;([^\x07\x1b]*)(?:\x07|\x1b\\)")


class FakeTtyIO(io.StringIO):
    def isatty(self) -> bool:
        return True


@dataclass(frozen=True)
class ParsedReport:
    pid: int
    time: int
    argv: list[str] | None = None
    cwd: str | None = None
    clear: bool = False


def parse_osc7577(seq: str, token: str) -> ParsedReport:
    """Parse and cryptographically verify an OSC 7577 rev 0.6 report."""
    assert seq.startswith("\x1b]7577;") and seq.endswith("\x1b\\")
    assert token not in seq
    body = seq[len("\x1b]7577;"):-len("\x1b\\")]
    head, sep, mac = body.rpartition(":mac=")
    assert sep == ":mac="
    assert re.fullmatch(r"[0-9a-f]{64}", mac)
    assert hashlib.sha256(f"{head}:{token}".encode()).hexdigest() == mac
    fields: dict[str, str] = {}
    for pair in head.split(":"):
        key, eq, val = pair.partition("=")
        assert eq == "=" and key not in fields
        fields[key] = val
    pid = int(fields["pid"])
    reported_at = int(fields["time"])
    argv: list[str] | None = None
    clear = False
    if "argv" in fields:
        assert "clear" not in fields
        argv = [base64.b64decode(part).decode() for part in fields["argv"].split(",")]
    else:
        assert fields.get("clear") == "1"
        clear = True
    cwd = base64.b64decode(fields["cwd"]).decode() if "cwd" in fields else None
    return ParsedReport(pid=pid, time=reported_at, argv=argv, cwd=cwd, clear=clear)


def osc7577_frames(raw: str) -> list[str]:
    return [m.group(0) for m in _OSC7577_RE.finditer(raw)]


def test_official_rev06_spec_vectors():
    # Official examples from https://www.superlogical.com/rex/docs/build/program-resume (rev 0.6).
    nvim = program_resume.format_report(
        ["nvim", "-S", "/home/user/.local/state/nvim/sessions/8f2c1d.vim"],
        SPEC_SAMPLE, pid=74877, now=1795543200, windows=False,
    )
    assert nvim == (
        "\x1b]7577;pid=74877:time=1795543200:"
        "argv=bnZpbQ==,LVM=,L2hvbWUvdXNlci8ubG9jYWwvc3RhdGUvbnZpbS9zZXNzaW9ucy84ZjJjMWQudmlt:"
        "mac=9dbb99bfb856749a87563839d7ce9062818d78cf25909db93f309e0cd3b1909b\x1b\\"
    )

    cleared = program_resume.format_clear(SPEC_SAMPLE, pid=74877, now=1795543200)
    assert cleared == (
        "\x1b]7577;pid=74877:time=1795543200:clear=1:"
        "mac=c30603369f98fef581a4098be889175b0c74f0641e49f8b25f4326cb38f97c93\x1b\\"
    )

    lazygit = program_resume.format_report(
        ["lazygit"], SPEC_SAMPLE, pid=74877, now=1795543200, cwd="/home/user/src/project", windows=False,
    )
    assert lazygit == (
        "\x1b]7577;pid=74877:time=1795543200:argv=bGF6eWdpdA==:"
        "cwd=L2hvbWUvdXNlci9zcmMvcHJvamVjdA==:"
        "mac=35cb909805c380336efd3689a125acc774a9dec8422a1d21492ebec06ca758e1\x1b\\"
    )

    wrapped = program_resume.format_report(
        ["resume-wrap", "ssh", "devbox"], SPEC_SAMPLE, pid=90412, now=1795543200, windows=False,
    )
    assert wrapped == (
        "\x1b]7577;pid=90412:time=1795543200:argv=cmVzdW1lLXdyYXA=,c3No,ZGV2Ym94:"
        "mac=e76149d0ba54a83570ffab0583867dacdfa23928ba9d18604f0badea88b62b65\x1b\\"
    )


def test_format_report_validates_control_chars_paths_and_limits():
    # Reject empty argv, relative programs, dash-prefixed bare commands and control characters.
    for bad_argv in (
        [], [""], ["-freehand"], ["./run.sh"], ["sub/freehand"], ["C:freehand"],
        ["freehand", "bad\narg"], ["freehand", "bad\targ"], ["freehand", "bad\x1barg"],
        ["freehand", "bad\x00arg"], ["freehand", "bad\x7farg"], ["freehand", "bad\x85arg"],
        ["freehand", "bad\x9farg"],
    ):
        assert program_resume.format_report(bad_argv, SPEC_SAMPLE, pid=1, now=1, windows=False) is None

    # Reject relative or control-character cwd.
    for bad_cwd in ("", "project", "./project", "/home/user/bad\ndir", "/home/user/bad\tdir", "/home/user/bad\x7fdir"):
        assert program_resume.format_report(["freehand"], SPEC_SAMPLE, pid=1, now=1, cwd=bad_cwd, windows=False) is None

    # Rev 0.6 Windows path rules.
    for ok_win in (r"C:\Users\me\code", "C:/Users/me/code", r"\\server\share\code"):
        seq = program_resume.format_report(["freehand"], SPEC_SAMPLE, pid=1, now=1, cwd=ok_win, windows=True)
        assert seq is not None and parse_osc7577(seq, SPEC_SAMPLE).cwd == ok_win
    for bad_win in (r"\code", "/code", "C:code", "/C:/Users/me/code", r".\relative"):
        assert program_resume.format_report(["freehand"], SPEC_SAMPLE, pid=1, now=1, cwd=bad_win, windows=True) is None
        assert program_resume.format_report([bad_win], SPEC_SAMPLE, pid=1, now=1, windows=True) is None
    assert program_resume.format_report(["freehand"], SPEC_SAMPLE, pid=1, now=1, cwd="relative", windows=True) is None

    # Limits: max 64 argv elements and 2048 total sequence bytes.
    assert program_resume.format_report(["freehand"] + ["a"] * 64, SPEC_SAMPLE, pid=1, now=1, windows=False) is None
    assert program_resume.format_report(["freehand", "x" * 1600], SPEC_SAMPLE, pid=1, now=1, windows=False) is None


def test_unrepresentable_update_clears_previous_record():
    tty = FakeTtyIO()
    res = program_resume.ProgramResume(SPEC_SAMPLE, stream=tty, pid=42, clock=lambda: 1795543200)
    assert res.report(["freehand", "--resume", "s1"], cwd="/home/user/work") is True
    # Changing to an oversized/unreportable command must clear the earlier record.
    assert res.report(["freehand", "--resume", "s2", "x" * 1600], cwd="/home/user/work") is False
    frames = [parse_osc7577(f, SPEC_SAMPLE) for f in osc7577_frames(tty.getvalue())]
    assert len(frames) == 2
    assert frames[0].argv == ["freehand", "--resume", "s1"]
    assert frames[1].clear is True


def test_token_capture_security_and_non_tty_silence(monkeypatch):
    monkeypatch.setenv("OSC7577_TOKEN", SPEC_SAMPLE)
    assert program_resume.capture_token() == SPEC_SAMPLE
    assert "OSC7577_TOKEN" not in os.environ

    monkeypatch.setenv("OSC7577_TOKEN", "")
    assert program_resume.capture_token() is None
    assert "OSC7577_TOKEN" not in os.environ

    tty = FakeTtyIO()
    res = program_resume.ProgramResume(SPEC_SAMPLE, stream=tty, pid=7, clock=lambda: 1795543200)
    assert SPEC_SAMPLE not in repr(res)
    assert res.report(["freehand", "--resume", "abc"]) is True
    assert SPEC_SAMPLE not in tty.getvalue()

    # Without token, stays silent on a TTY.
    quiet_tty = FakeTtyIO()
    assert program_resume.ProgramResume(None, stream=quiet_tty).report(["freehand"]) is False
    assert quiet_tty.getvalue() == ""

    # Non-TTY outputs stay silent even with a valid token.
    pipe_buf = io.StringIO()
    for out in (PlainTextOutput(pipe_buf), DummyOutput(), Vt100_Output(pipe_buf, lambda: Size(24, 80))):
        assert program_resume.ProgramResume(SPEC_SAMPLE, output=out).report(["freehand"]) is False
    assert program_resume.ProgramResume(SPEC_SAMPLE, stream=pipe_buf).report(["freehand"]) is False
    assert pipe_buf.getvalue() == ""


def test_vt100_writer_uses_isolated_buffer():
    tty = FakeTtyIO()
    pt_output = Vt100_Output(tty, lambda: Size(24, 80))
    pt_output.write_raw("PENDING-FRAME")
    res = program_resume.ProgramResume(SPEC_SAMPLE, output=pt_output, pid=99, clock=lambda: 1795543200)
    assert res.report(["freehand", "--resume", "sess1"]) is True
    # Reporting must not flush prompt_toolkit's buffered render frame.
    assert "PENDING-FRAME" not in tty.getvalue()
    frames = osc7577_frames(tty.getvalue())
    assert len(frames) == 1
    assert parse_osc7577(frames[0], SPEC_SAMPLE).argv == ["freehand", "--resume", "sess1"]


def test_cli_main_unsets_token_for_non_interactive_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("OSC7577_TOKEN", SPEC_SAMPLE)
    with pytest.raises(SystemExit) as caught:
        cli.main(["--version"])
    assert caught.value.code == 0
    assert "OSC7577_TOKEN" not in os.environ

    # Headless -p must never leak OSC7577_TOKEN to bash tool calls.
    leaked = tmp_path / "env.txt"
    srv = FakeResponses([
        [call("bash", 1, command=f"printf '%s' \"${{OSC7577_TOKEN:-unset}}\" > {str(leaked)!r}")],
        [say("checked")],
    ])
    try:
        session.save_setting("api_base", srv.url)
        session.save_setting("auth", "none")
        session.set_trust(tmp_path, True)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("OSC7577_TOKEN", SPEC_SAMPLE)
        assert cli.main(["-p", "check env"]) == 0
        assert "OSC7577_TOKEN" not in os.environ
        assert leaked.read_text(encoding="utf-8") == "unset"
    finally:
        srv.close()


def test_resume_argv_preserves_unsaved_model_and_effort_overrides(tmp_path):
    session.save_setting("theme", "dark")
    session.set_trust(tmp_path, True)

    # New session persists --model/--effort/--provider into config.json, so resume argv stays minimal.
    d_new = session.create(tmp_path, interactive=True, overrides={
        "provider": "openai-responses", "model": "gpt-6.1-sol", "reasoning_effort": "low", "auth": "none",
    })
    tty = FakeTtyIO()
    pt_out = Vt100_Output(tty, lambda: Size(24, 80))
    app = ui.Interactive(d_new, tmp_path, console=Console(file=io.StringIO(), width=100),
                         pt_output=pt_out, overrides={"model": "gpt-6.1-sol", "reasoning_effort": "low",
                                                      "provider": "openai-responses"})
    assert app.resume_argv() == ["freehand", "--resume", d_new.name]

    # Resumed session with temporary run-level --model/--effort overrides carries them in argv until saved.
    run_overrides = {"model": "gpt-6-astra", "reasoning_effort": "medium"}
    resumed = ui.Interactive(d_new, tmp_path, console=Console(file=io.StringIO(), width=100),
                             pt_output=pt_out, overrides=run_overrides, resume_token=SPEC_SAMPLE)
    session.apply_run_overrides(resumed.agent.cfg, run_overrides)
    resumed.program_resume = program_resume.ProgramResume(SPEC_SAMPLE, output=pt_out, pid=123, clock=lambda: 1795543200)
    resumed.report_resume(force=True)
    assert resumed.resume_argv() == ["freehand", "--resume", d_new.name, "--model", "gpt-6-astra", "--effort", "medium"]

    # Saving /model updates config.json and drops the now-redundant --model flag while keeping --effort.
    resumed.set_config("model", "gpt-6.1-sol")
    assert resumed.resume_argv() == ["freehand", "--resume", d_new.name, "--effort", "medium"]
    frames = [parse_osc7577(f, SPEC_SAMPLE) for f in osc7577_frames(tty.getvalue())]
    assert [f.argv for f in frames] == [
        ["freehand", "--resume", d_new.name, "--model", "gpt-6-astra", "--effort", "medium"],
        ["freehand", "--resume", d_new.name, "--effort", "medium"],
    ]


def test_interactive_session_switches_normal_exit_crash_and_terminal_loss(tmp_path, monkeypatch):
    session.save_setting("theme", "dark")
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    session.set_trust(tmp_path, True)
    session.set_trust(other_dir, True)

    d1 = session.create(tmp_path, interactive=True, overrides={"auth": "none"})
    d_other = session.create(other_dir, interactive=True, overrides={"auth": "none"})
    tty = FakeTtyIO()
    pt_out = Vt100_Output(tty, lambda: Size(24, 80))

    with create_pipe_input() as inp:
        app = ui.Interactive(d1, tmp_path, console=Console(file=io.StringIO(), width=100),
                             pt_input=inp, pt_output=pt_out, resume_token=SPEC_SAMPLE)
        app.agent.items = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hi"}]}]
        app.agent.save_transcript()

        def step_commands():
            # /fork, /new, /resume (to another folder), then /quit.
            app.handle("/fork")
            fork_id = app.dir.name
            app.handle("/new")
            new_id = app.dir.name
            app.open(d_other, cwd=other_dir)
            return fork_id, new_id

        ids: list[str] = []

        def fake_read(_prefill: str = "") -> str:
            if not ids:
                ids.extend(step_commands())
                return "/quit"
            raise EOFError

        monkeypatch.setattr(ui.Interactive, "make_prompt", lambda self: _make_prompt_stub(self, fake_read))
        assert app.run() == 0

    frames = [parse_osc7577(f, SPEC_SAMPLE) for f in osc7577_frames(tty.getvalue())]
    fork_id, new_id = ids
    assert [(f.argv, f.clear) for f in frames] == [
        (["freehand", "--resume", d1.name], False),
        (["freehand", "--resume", fork_id], False),
        (["freehand", "--resume", new_id], False),
        (["freehand", "--resume", d_other.name], False),
        (None, True),
    ]
    assert frames[0].cwd == str(tmp_path.resolve())
    assert frames[3].cwd == str(other_dir.resolve())

    # Unexpected exception in loop() must keep the resume record (no clear).
    crash_tty = FakeTtyIO()
    crash_out = Vt100_Output(crash_tty, lambda: Size(24, 80))
    with create_pipe_input() as inp:
        app2 = ui.Interactive(d1, tmp_path, console=Console(file=io.StringIO(), width=100),
                              pt_input=inp, pt_output=crash_out, resume_token=SPEC_SAMPLE)
        monkeypatch.setattr(app2, "loop", lambda _p: (_ for _ in ()).throw(RuntimeError("boom")))
        with pytest.raises(RuntimeError, match="boom"):
            app2.run()
    crash_frames = [parse_osc7577(f, SPEC_SAMPLE) for f in osc7577_frames(crash_tty.getvalue())]
    assert len(crash_frames) == 1 and crash_frames[0].argv == ["freehand", "--resume", d1.name]

    # Terminal loss (EOFError without user Ctrl-D / double Ctrl-C) must keep the resume record (no clear).
    lost_tty = FakeTtyIO()
    lost_out = Vt100_Output(lost_tty, lambda: Size(24, 80))
    with create_pipe_input() as inp:
        app3 = ui.Interactive(d1, tmp_path, console=Console(file=io.StringIO(), width=100),
                              pt_input=inp, pt_output=lost_out, resume_token=SPEC_SAMPLE)

        def lost_read(_prefill: str = "") -> str:
            raise EOFError

        monkeypatch.setattr(ui.Interactive, "make_prompt", lambda self: _make_prompt_stub(self, lost_read))
        assert app3.run() == 0
    lost_frames = [parse_osc7577(f, SPEC_SAMPLE) for f in osc7577_frames(lost_tty.getvalue())]
    assert len(lost_frames) == 1 and lost_frames[0].argv == ["freehand", "--resume", d1.name]


def _make_prompt_stub(app: ui.Interactive, read_fn):
    class _App:
        input = app.pt_input
        output = app.pt_output

    class _Stub:
        app = _App()
        skills: list[str] = []
        commands: dict[str, str] = {}
        left = ""
        user_eof = False
        vim = False

        def read(self, prefill: str = "") -> str:
            self.user_eof = False
            return read_fn(prefill)

    return _Stub()


@pytest.mark.skipif(os.name == "nt", reason="POSIX PTY required")
def test_pty_osc7577_silent_without_token(tmp_path, isolated_home):
    session.save_setting("auth", "none")
    session.save_setting("api_base", "http://127.0.0.1:1")
    session.save_setting("theme", "dark")
    session.set_trust(tmp_path, True)
    from pty_driver import Pty, environment
    term = Pty([], tmp_path, environment(tmp_path, isolated_home))
    try:
        term.wait_for("Ask anything")
        term.send("\x04")
        assert term.wait_exit() == 0
        assert osc7577_frames(term.raw) == []
    finally:
        term.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX PTY required")
def test_pty_osc7577_lifecycle_token_isolation_switches_sigcont_and_clear(tmp_path, isolated_home):
    work = tmp_path / "work"
    work.mkdir()
    bash_out = work / "bash_env.txt"
    hook_out = work / "hook_env.txt"
    shell_out = work / "shell_env.txt"
    hook_py = work / "hook.py"
    hook_py.write_text(
        "import os\nfrom pathlib import Path\n"
        f"Path({str(hook_out)!r}).write_text(os.environ.get('OSC7577_TOKEN', 'unset'), encoding='utf-8')\n",
        encoding="utf-8",
    )
    srv = FakeResponses([
        [call("bash", 1, command=f"printf '%s' \"${{OSC7577_TOKEN:-unset}}\" > {str(bash_out)!r}")],
        [say("all good")],
    ])
    session.save_setting("api_base", srv.url)
    session.save_setting("auth", "none")
    session.save_setting("theme", "dark")
    session.save_setting("session_titles", "off")
    session.save_setting("hooks", {"post_turn": [{"command": f"{sys.executable} {hook_py}", "timeout_s": 5}]})
    session.set_trust(work, True)
    from pty_driver import Pty, environment
    term = Pty([], work, environment(tmp_path, isolated_home, OSC7577_TOKEN=SPEC_SAMPLE))
    try:
        term.wait_for("Ask anything")
        wait_until(lambda: len(osc7577_frames(term.raw)) >= 1, timeout=10.0, what="initial OSC 7577 report")
        first = parse_osc7577(osc7577_frames(term.raw)[0], SPEC_SAMPLE)
        assert first.pid == term.proc.pid
        assert abs(first.time - int(time.time())) <= 30
        assert first.argv is not None and first.argv[:2] == ["freehand", "--resume"]
        first_sid = first.argv[2]
        assert first.cwd == str(work.resolve())

        # Model turn with bash tool + post_turn hook: neither may inherit OSC7577_TOKEN.
        term.send("run check\r")
        term.wait_for("Worked for")
        wait_until(lambda: hook_out.exists(), timeout=10.0, what="post_turn hook output")
        assert bash_out.read_text(encoding="utf-8") == "unset"
        assert hook_out.read_text(encoding="utf-8") == "unset"

        # Interactive ! shell command must not inherit OSC7577_TOKEN either.
        term.send(f"!!printf '%s' \"${{OSC7577_TOKEN:-unset}}\" > {shell_out}\r")
        wait_until(lambda: shell_out.exists(), timeout=10.0, what="interactive shell output")
        assert shell_out.read_text(encoding="utf-8") == "unset"

        # /fork updates resume report to the forked session ID.
        before_fork = len(osc7577_frames(term.raw))
        term.send("/fork\r")
        wait_until(lambda: len(osc7577_frames(term.raw)) > before_fork, timeout=10.0, what="/fork OSC 7577 update")
        forked = parse_osc7577(osc7577_frames(term.raw)[-1], SPEC_SAMPLE)
        assert forked.argv is not None
        fork_sid = forked.argv[2]
        assert fork_sid != first_sid and forked.argv == ["freehand", "--resume", fork_sid]

        # /new updates resume report to a brand-new session ID.
        before_new = len(osc7577_frames(term.raw))
        term.send("/new\r")
        wait_until(lambda: len(osc7577_frames(term.raw)) > before_new, timeout=10.0, what="/new OSC 7577 update")
        created = parse_osc7577(osc7577_frames(term.raw)[-1], SPEC_SAMPLE)
        assert created.argv is not None
        new_sid = created.argv[2]
        assert new_sid not in (first_sid, fork_sid)

        # /resume switches back to an earlier session and updates the resume report.
        before_resume = len(osc7577_frames(term.raw))
        term.send("/resume\r")
        term.wait_for("Resume a session")
        term.send("\r")
        wait_until(lambda: len(osc7577_frames(term.raw)) > before_resume, timeout=10.0, what="/resume OSC 7577 update")
        resumed = parse_osc7577(osc7577_frames(term.raw)[-1], SPEC_SAMPLE)
        assert resumed.argv is not None and resumed.argv[2] in (first_sid, fork_sid)

        # SIGCONT re-emits a fresh report with the current session.
        before_cont = len(osc7577_frames(term.raw))
        os.kill(term.proc.pid, signal.SIGCONT)
        wait_until(lambda: len(osc7577_frames(term.raw)) > before_cont, timeout=10.0, what="SIGCONT OSC 7577 refresh")
        refreshed = parse_osc7577(osc7577_frames(term.raw)[-1], SPEC_SAMPLE)
        assert refreshed.argv == resumed.argv

        # Normal exit via Ctrl-D emits clear=1 before leaving the alternate screen.
        term.send("\x04")
        assert term.wait_exit() == 0
        frames = osc7577_frames(term.raw)
        final = parse_osc7577(frames[-1], SPEC_SAMPLE)
        assert final.clear is True and final.pid == term.proc.pid
        assert term.raw.rindex(frames[-1]) < term.raw.rindex("\x1b[?1049l")
        assert SPEC_SAMPLE not in term.raw
        assert "7577;" not in term.text
    finally:
        term.close()
        srv.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX PTY required")
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP])
def test_pty_osc7577_keeps_record_on_signal_termination(tmp_path, isolated_home, sig):
    session.save_setting("auth", "none")
    session.save_setting("api_base", "http://127.0.0.1:1")
    session.save_setting("theme", "dark")
    session.set_trust(tmp_path, True)
    from pty_driver import Pty, environment
    term = Pty([], tmp_path, environment(tmp_path, isolated_home, OSC7577_TOKEN=SPEC_SAMPLE))
    try:
        term.wait_for("Ask anything")
        wait_until(lambda: len(osc7577_frames(term.raw)) == 1, timeout=10.0, what="initial OSC 7577 report")
        os.kill(term.proc.pid, sig)
        term.wait_exit()
        frames = [parse_osc7577(f, SPEC_SAMPLE) for f in osc7577_frames(term.raw)]
        assert len(frames) == 1 and frames[0].clear is False
    finally:
        term.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX PTY required")
def test_pty_osc7577_resumed_session_carries_run_overrides(tmp_path, isolated_home):
    work = tmp_path / "work"
    work.mkdir()
    session.save_setting("auth", "none")
    session.save_setting("api_base", "http://127.0.0.1:1")
    session.save_setting("theme", "dark")
    session.set_trust(work, True)
    existing = session.create(work, interactive=True, overrides={
        "auth": "none", "model": "gpt-6.1-sol", "reasoning_effort": "high",
    })
    from pty_driver import Pty, environment
    term = Pty(["--resume", existing.name, "--model", "gpt-6-astra", "--effort", "low"],
               work, environment(tmp_path, isolated_home, OSC7577_TOKEN=SPEC_SAMPLE))
    try:
        term.wait_for("Ask anything")
        wait_until(lambda: len(osc7577_frames(term.raw)) >= 1, timeout=10.0, what="resumed OSC 7577 report")
        first = parse_osc7577(osc7577_frames(term.raw)[0], SPEC_SAMPLE)
        assert first.argv == ["freehand", "--resume", existing.name, "--model", "gpt-6-astra", "--effort", "low"]
        assert first.cwd == str(work.resolve())
        term.send("/quit\r")
        assert term.wait_exit() == 0
        final = parse_osc7577(osc7577_frames(term.raw)[-1], SPEC_SAMPLE)
        assert final.clear is True
    finally:
        term.close()
