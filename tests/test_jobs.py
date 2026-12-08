"""Background `!` commands in interactive sessions: file-backed shell runs, Ctrl+B detach, `!&`/`!!&`, and `/jobs`."""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import time

from fakes import FakeResponses, call, say
from freehand import inputs, session, tui
from repl_driver import Driver, wait_until


def _plain(frags) -> str:
    return "".join(t for _, t in frags)


def _started(tmp_path: Path, script, *, session_dir: Path | None = None):
    srv = FakeResponses(script)
    session.save_setting("api_base", srv.url)
    d = session_dir or session.create(tmp_path, interactive=True)
    return srv, d, Driver(d, tmp_path)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def _read_pid(pid_file: Path) -> int:
    def ready() -> bool:
        if not pid_file.exists():
            return False
        raw = pid_file.read_text().strip()
        return raw.isascii() and raw.isdigit()

    wait_until(ready, what=f"pid in {pid_file.name}")
    return int(pid_file.read_text().strip())


def test_run_shell_does_not_hang_on_background_writer_and_honors_max_chars(tmp_path):
    pid_file = tmp_path / "bg.pid"
    chunks: list[bytes] = []
    t0 = time.time()
    rc, out = inputs.run_shell(
        f"(while true; do echo spam; sleep 0.01; done) & echo $! > {pid_file}; printf '%s-%s\\n' re ady",
        tmp_path,
        max_chars=50000,
        output=chunks,
    )
    elapsed = time.time() - t0
    try:
        assert rc == 0
        assert "re-ady" in out.splitlines()
        assert elapsed < 3.0
    finally:
        if pid_file.exists():
            raw = pid_file.read_text().strip()
            if raw.isascii() and raw.isdigit():
                try:
                    os.kill(int(raw), signal.SIGKILL)
                except ProcessLookupError:
                    pass

    rc2, big = inputs.run_shell("python3 -c \"print('A' * 60000)\"", tmp_path, max_chars=70000)
    assert rc2 == 0 and big.count("A") == 60000

    # Multi-byte UTF-8 where byte size > max_chars >= character count must keep exact tail without duplication.
    utf8_file = tmp_path / "box.log"
    expected_utf8 = ("─" * 80) + "TAIL_OK"
    utf8_file.write_text(expected_utf8, encoding="utf-8")
    assert inputs.read_truncated(utf8_file, 100, None) == expected_utf8

    # Files larger than the byte cap seek past the middle quickly while preserving head and tail.
    huge_file = tmp_path / "huge.log"
    huge_file.write_bytes(b"HEAD!" + (b"x" * 5_000_000) + b"!END")
    truncated_huge = inputs.read_truncated(huge_file, 200, str(huge_file))
    assert truncated_huge.startswith("HEAD!") and truncated_huge.endswith("!END")
    assert "chars truncated" in truncated_huge


def test_background_commands_capture_distinct_stdout_and_keep_local_output_out_of_session_dir(tmp_path):
    srv, sdir, drv = _started(tmp_path, [[say("saw it")], [say("clean")]])
    try:
        drv.send("!printf '%s:%s\\n' fg val\r")
        wait_until(lambda: "fg:val" in drv.out, what="foreground command output")
        drv.send("/jobs\r")
        wait_until(lambda: "No background commands in this session" in drv.out, what="empty /jobs after fg command")

        drv.send("!& printf '%s+%s\\n' left right\r")
        wait_until(lambda: "Started #1 in background" in drv.out, what="background start notice")
        wait_until(lambda: "Background #1 finished" in drv.out, what="background completion notice")

        before_len = len(drv.out)
        drv.send("/jobs 1\r")
        wait_until(lambda: "left+right" in drv.out[before_len:], what="/jobs 1 rendered stdout")

        drv.turn("check first")
        first_input = json.dumps(srv.requests[0]["input"])
        assert "left+right" in first_input

        drv.send("!!& printf '%s_%s\\n' priv secret\r")
        wait_until(lambda: "Background #2 finished" in drv.out, what="local background completion")
        job2 = drv.app.jobs.get(2)
        assert job2 is not None
        local_log = job2.log_path
        assert sdir not in local_log.parents
        if (sdir / "log" / "jobs").is_dir():
            for p in (sdir / "log" / "jobs").iterdir():
                assert "priv_secret" not in p.read_text()

        drv.turn("check second")
        second_input = json.dumps(srv.requests[1]["input"])
        assert "priv_secret" not in second_input
        drv.quit()
        assert not local_log.exists()
    finally:
        srv.close()


def test_ctrl_b_detaches_and_stop_escalates_across_sigterm_ignoring_children(tmp_path):
    srv, _, drv = _started(tmp_path, [[say("ok")]])
    fg_pid_file = tmp_path / "fg.pid"
    child_pid_file = tmp_path / "child.pid"
    try:
        cmd = (
            f"sh -c 'trap \"\" TERM; echo $$ > \"$1\"; exec sleep 30' _ {child_pid_file} & "
            f"printf '%s:%s\\n' boot ok; echo $$ > {fg_pid_file}; wait"
        )
        drv.send("!" + cmd + "\r")
        wait_until(lambda: drv.app.asking is not None, what="foreground wait modal")
        fg_pid = _read_pid(fg_pid_file)
        child_pid = _read_pid(child_pid_file)
        wait_until(lambda: bool(tui._questions), what="active wait app")
        body = _plain(tui._questions[-1].layout.container.children[0].content.text())
        assert "ctrl+b background" in body

        drv.send("\x02")
        wait_until(lambda: drv.app.asking is None and drv.app.prompt.app.is_running, what="prompt after Ctrl+B")
        wait_until(lambda: "Backgrounded #1:" in drv.out, what="backgrounded notice")
        assert _alive(fg_pid) and _alive(child_pid)

        drv.send("/jobs\r")
        wait_until(lambda: "#1" in drv.out and "running" in drv.out, what="running job in /jobs")

        before = len(drv.out)
        drv.send("/jobs 1\r")
        wait_until(lambda: "boot:ok" in drv.out[before:], what="live log output in /jobs 1")

        drv.send("/jobs stop 1\r")
        wait_until(lambda: "Stopped #1:" in drv.out, what="stopped confirmation")
        wait_until(lambda: not _alive(fg_pid) and not _alive(child_pid), what="full process-group termination")
        drv.quit()
    finally:
        srv.close()
        for pf in (fg_pid_file, child_pid_file):
            if pf.exists():
                raw = pf.read_text().strip()
                if raw.isascii() and raw.isdigit():
                    try:
                        os.kill(int(raw), signal.SIGKILL)
                    except ProcessLookupError:
                        pass


def test_esc_aborts_foreground_command_and_leaves_jobs_empty(tmp_path):
    srv, _, drv = _started(tmp_path, [])
    pid_file = tmp_path / "esc.pid"
    try:
        drv.send(f"!echo $$ > {pid_file}; exec sleep 30\r")
        wait_until(lambda: drv.app.asking is not None, what="wait modal")
        pid = _read_pid(pid_file)
        drv.send("\x1b")
        wait_until(lambda: drv.app.asking is None and drv.app.prompt.app.is_running, what="prompt after Esc")
        wait_until(lambda: not _alive(pid), what="foreground process killed on Esc")
        drv.send("/jobs\r")
        wait_until(lambda: "No background commands in this session" in drv.out, what="no jobs recorded after Esc")
        drv.quit()
    finally:
        srv.close()
        if pid_file.exists():
            raw = pid_file.read_text().strip()
            if raw.isascii() and raw.isdigit():
                try:
                    os.kill(int(raw), signal.SIGKILL)
                except ProcessLookupError:
                    pass


def test_mid_turn_background_completion_precedes_queued_followup(tmp_path):
    gate = tmp_path / "gate"
    script = [
        [call("bash", 1, command=f"while [ ! -f {gate} ]; do sleep 0.05; done")],
        [say("first done")],
        [say("second")],
    ]
    srv, _, drv = _started(tmp_path, script)
    try:
        drv.send("start turn\r")
        wait_until(lambda: drv.app.busy, what="turn busy")
        drv.send("!& printf '%s=%s\\n' mid res\r")
        wait_until(lambda: drv.app.jobs.get(1) is not None and not drv.app.jobs.get(1).running, what="bg job done")
        drv.send("what happened?\r")
        wait_until(lambda: "what happened?" in drv.app.queued, what="follow-up queued")
        gate.write_text("go")
        drv.wait_idle()
        payload = json.dumps(srv.requests[1]["input"])
        assert payload.index("mid=res") < payload.index("what happened?")
        assert "I ran this command myself:" not in drv.out
        assert "shared with this turn" in drv.out
        drv.quit()
    finally:
        srv.close()


def test_markup_brackets_invalid_ids_leading_redirection_and_resume_isolation(tmp_path):
    work_a = tmp_path / "proj_a"
    work_b = tmp_path / "proj_b"
    work_a.mkdir()
    work_b.mkdir()
    srv = FakeResponses([[say("a")], [say("b")]])
    session.save_setting("api_base", srv.url)
    sdir_a = session.create(work_a, interactive=True)
    drv1 = Driver(sdir_a, work_a)
    try:
        # Leading `&>` is Bash stdout+stderr redirection, not `!&` backgrounding.
        redir = work_a / "both.log"
        drv1.send(f"!&>{redir} printf '%s!%s\\n' red ir\r")
        wait_until(lambda: redir.exists() and "red!ir" in redir.read_text(), what="foreground &> redirection")
        drv1.send("/jobs\r")
        wait_until(lambda: "No background commands in this session" in drv1.out, what="not backgrounded")

        # Bracketed command text must not crash Rich table rendering, and non-ASCII digits must show usage.
        drv1.send("!& printf '%s\\n' '[/]'\r")
        wait_until(lambda: "Background #1 finished" in drv1.out, what="bracketed job done")
        first_logs = list((sdir_a / "log" / "jobs").glob("job-001-*.log"))
        assert len(first_logs) == 1
        first_log_content = first_logs[0].read_text()

        drv1.send("/jobs\r")
        wait_until(lambda: "[/]" in drv1.out, what="literal brackets in /jobs")
        drv1.send("/jobs ²\r")
        wait_until(lambda: "Usage: /jobs" in drv1.out, what="safe usage on superscript digit")
        drv1.quit()

        # Resuming sdir_a must not overwrite its earlier job-001 log file.
        drv2 = Driver(sdir_a, work_a)
        drv2.send("!& printf '%s#%s\\n' two run\r")
        wait_until(lambda: "Background #2 finished" in drv2.out, what="seeded #2 on resume")
        assert first_logs[0].read_text() == first_log_content

        # Switching via /resume to another folder runs commands in that folder.
        sdir_b = session.create(work_b, interactive=True)
        d_b = Driver(sdir_b, work_b)
        d_b.turn("hello b")
        d_b.quit()

        drv2.send("/resume\r")
        wait_until(lambda: drv2.app.asking is not None, what="resume picker")
        drv2.send("\x01")  # Ctrl+A: every folder's sessions
        wait_until(lambda: "every folder" in str(drv2.app.asking or ""), what="every-folder resume picker")
        drv2.send("hello b\r")
        wait_until(lambda: drv2.app.asking is None and drv2.app.dir == sdir_b, what="switched to sdir_b")
        drv2.send("!!pwd > here.txt\r")
        wait_until(lambda: (work_b / "here.txt").exists(), what="command ran in work_b")
        assert not (work_a / "here.txt").exists()
        drv2.quit()
    finally:
        srv.close()


def test_leaving_session_stops_still_running_background_jobs(tmp_path):
    srv, _, drv = _started(tmp_path, [])
    pid_file = tmp_path / "leak.pid"
    try:
        drv.send(f"!!& sh -c 'echo $$ > {pid_file}; exec sleep 60'\r")
        pid = _read_pid(pid_file)
        assert _alive(pid)
        drv.quit()
        wait_until(lambda: not _alive(pid), what="background cleanup on quit")
    finally:
        srv.close()
        if pid_file.exists():
            raw = pid_file.read_text().strip()
            if raw.isascii() and raw.isdigit():
                try:
                    os.kill(int(raw), signal.SIGKILL)
                except ProcessLookupError:
                    pass


def test_adopt_credentials_stops_running_jobs_before_discarding_empty_session(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_ADOPT_KEY", "sk-adopted")
    monkeypatch.setenv("MISSING_KEY", "sk-initial")
    sdir = session.create(tmp_path, interactive=True, overrides={"provider": "anthropic", "api_key_env": "MISSING_KEY"})
    drv = Driver(sdir, tmp_path)
    monkeypatch.delenv("MISSING_KEY")
    pid_file = tmp_path / "adopt.pid"
    try:
        drv.send(f"!& sh -c 'echo $$ > {pid_file}; exec sleep 60'\r")
        pid = _read_pid(pid_file)
        srv = FakeResponses([])
        try:
            session.set_default_provider("openai-responses", {"api_base": srv.url, "auth": "api_key",
                                                              "api_key_env": "TEST_ADOPT_KEY"})
            assert drv.app.adopt_credentials() is True
            wait_until(lambda: not _alive(pid), what="running job stopped before old session dir removed")
            assert drv.app.dir != sdir and not sdir.exists()
            drv.quit()
        finally:
            srv.close()
    finally:
        if pid_file.exists():
            raw = pid_file.read_text().strip()
            if raw.isascii() and raw.isdigit():
                try:
                    os.kill(int(raw), signal.SIGKILL)
                except ProcessLookupError:
                    pass


def test_sighup_during_open_modal_exits_cleanly_and_stops_background_jobs(tmp_path):
    from pty_driver import Pty
    home = tmp_path / "pty-home"
    work = tmp_path / "pty-work"
    home.mkdir(mode=0o700)
    work.mkdir()
    srv = FakeResponses([])
    cfg_path = home / "config.json"
    cfg_path.write_text(
        json.dumps({"api_base": srv.url, "provider": "openai-responses", "auth": "api_key",
                    "api_key_env": "TEST_PTY_KEY", "projects": {str(work.resolve()): "trusted"}}) + "\n"
    )
    before_cfg = cfg_path.read_text()
    env = {**os.environ, "FREEHAND_HOME": str(home), "TEST_PTY_KEY": "sk-pty"}
    pid_file = work / "sighup.pid"
    pty = Pty([], cwd=work, env=env, cols=100, rows=32)
    try:
        pty.wait_for("Ask anything")
        pty.send(f"!!& sh -c 'echo $$ > {pid_file}; exec sleep 60'\r")
        pid = _read_pid(pid_file)
        pty.send("/theme\r")
        pty.wait_for("Theme")
        os.kill(pty.proc.pid, signal.SIGHUP)
        pty.wait_exit(timeout=10)
        wait_until(lambda: not _alive(pid), what="background job killed on SIGHUP")
        assert cfg_path.read_text() == before_cfg
    finally:
        pty.close()
        srv.close()
        if pid_file.exists():
            raw = pid_file.read_text().strip()
            if raw.isascii() and raw.isdigit():
                try:
                    os.kill(int(raw), signal.SIGKILL)
                except ProcessLookupError:
                    pass
