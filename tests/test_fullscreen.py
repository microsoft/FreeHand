"""The interactive session as a person runs it: its own process on a full screen in a pseudo-terminal."""
from __future__ import annotations

import re
import subprocess
import threading

import pytest

from fakes import FakeResponses, say
from freehand import session
from pty_driver import Pty, environment
from repl_driver import wait_until


@pytest.fixture
def started(tmp_path, isolated_home):
    work = tmp_path / "work"
    work.mkdir()
    srv = FakeResponses([[say("hello " * 60)]])
    session.save_setting("api_base", srv.url)
    session.set_trust(work, True)
    term = Pty([], work, environment(tmp_path, isolated_home, OPENAI_API_KEY="sk-test"))
    try:
        yield term
    finally:
        term.close()
        srv.close()


def quit_once_the_turn_is_over(term: Pty) -> int:
    # The receipt is printed a moment before the turn ends, and until then Ctrl-D only says the model is working.
    # A second Ctrl-D within three seconds would stop the turn instead, so wait longer than that before pressing again.
    for _ in range(4):
        term.send("\x04")
        try:
            return term.wait_exit(3.5)
        except subprocess.TimeoutExpired:
            pass
    return term.wait_exit()


def titles(term):
    return re.findall(r"\x1b\]2;([^\x07]*)\x07", term.raw)


def assert_title_restored(term):
    save, restore = "\x1b[22;0t", "\x1b[23;0t"
    assert term.raw.count(save) == term.raw.count(restore) == 1
    assert term.raw.index(save) < term.raw.index("\x1b]2;") <= term.raw.rindex("\x1b]2;") < term.raw.index(restore)
    assert "" not in titles(term)


def test_terminal_title_tracks_work_questions_and_session_switches(tmp_path, isolated_home):
    gate = threading.Event()
    srv = FakeResponses([lambda body: gate.wait(15) and [say("Here it is.")], [say("Проверка индексов")]])
    session.save_setting("api_base", srv.url)
    session.save_setting("auth", "none")
    session.set_trust(tmp_path, True)
    env = environment(tmp_path, isolated_home)
    for key in ("WT_SESSION", "SSH_CONNECTION", "SSH_TTY", "TMUX", "STY"):
        env.pop(key, None)
    term = Pty([], tmp_path, env)
    try:
        term.wait_for("Ask anything")
        assert titles(term) == ["𝓯 Freehand"]
        term.send("check indexes\r")
        wait_until(lambda: len({t for t in titles(term) if re.fullmatch("𝓯 [◜◠◝◞◡◟] check indexes", t)}) >= 2,
                   what="animated title")
        gate.set()
        wait_until(lambda: "𝓯 Проверка индексов" in titles(term), what="generated title")
        term.send("/rename Query plan\r")
        wait_until(lambda: "𝓯 Query plan" in titles(term), what="manual title")
        term.send("/fork\r")
        wait_until(lambda: "𝓯 Query plan (branch)" in titles(term), what="branch title")
        term.send("/new\r")
        wait_until(lambda: titles(term)[-1] == "𝓯 Freehand", what="fresh title")
        term.send("/resume\r")
        wait_until(lambda: titles(term)[-1] == "𝓯 ? Freehand", what="picker title")
        term.send("\r")
        wait_until(lambda: titles(term)[-1].startswith("𝓯 Query plan"), what="resumed title")
        term.send("\x04")
        assert term.wait_exit() == 0
        assert titles(term)[-1].startswith("𝓯 Query plan")
        assert_title_restored(term)
        assert "\x1b]9;4;" not in term.raw
        assert len(srv.requests) == 2
    finally:
        gate.set()
        term.close()
        srv.close()


@pytest.mark.parametrize("quit_while_busy", [False, True])
def test_windows_terminal_animates_the_tab_icon_instead_of_the_title(tmp_path, isolated_home, quit_while_busy):
    gate = threading.Event()
    srv = FakeResponses([lambda body: gate.wait(15) and [say("Done.")]])
    session.save_setting("api_base", srv.url)
    session.save_setting("auth", "none")
    session.set_trust(tmp_path, True)
    term = Pty([], tmp_path, environment(tmp_path, isolated_home, WT_SESSION="test"))
    try:
        term.wait_for("Ask anything")
        term.send("check indexes\r")
        wait_until(lambda: titles(term)[-1].endswith(" check indexes"), what="working title")
        term.send("/rename Query plan\r")
        wait_until(lambda: titles(term)[-1].endswith(" Query plan"), what="renamed while working")
        assert titles(term) == ["𝓯 Freehand", "𝓯 check indexes", "𝓯 Query plan"]
        start, stop = "\x1b]9;4;3\x07", "\x1b]9;4;0\x07"
        assert term.raw.count(start) == 1 and stop not in term.raw
        term.send("/theme\r")
        wait_until(lambda: titles(term)[-1] == "𝓯 ? Query plan", what="picker title")
        assert term.raw.count(stop) == 1
        term.send("\x1b")
        wait_until(lambda: titles(term)[-1] == "𝓯 Query plan", what="back to work")
        assert term.raw.count(start) == 2
        if quit_while_busy:
            term.send("/quit\r")
        else:
            gate.set()
            term.wait_for("Worked for")
            assert term.raw.count(stop) == 2
            term.send("\x04")
        assert term.wait_exit() == 0
        assert term.raw.count(stop) == 2
        assert titles(term)[-1] == "𝓯 Query plan"
        assert_title_restored(term)
    finally:
        gate.set()
        term.close()
        srv.close()


@pytest.mark.parametrize("option, enabled", [("-n", True), ("--name", False)])
def test_start_named_and_optionally_leave_the_terminal_alone(tmp_path, isolated_home, option, enabled):
    srv = FakeResponses([[say("Done.")]])
    session.save_setting("api_base", srv.url)
    session.save_setting("auth", "none")
    session.save_setting("terminal_title", enabled)
    session.set_trust(tmp_path, True)
    env = environment(tmp_path, isolated_home, WT_SESSION="test")
    term = Pty([option, "My project", "fix tests"], tmp_path, env)
    try:
        term.wait_for("Worked for")
        term.wait_for("Ask anything")
        assert session.for_cwd(tmp_path)[0]["title"] == "My project"
        term.send("/ren\rA different name\r")  # Enter completes the command and leaves room for the name.
        term.wait_for("Renamed: A different name")
        term.send("\x04")
        assert term.wait_exit() == 0
        assert session.for_cwd(tmp_path)[0]["title"] == "A different name"
        assert "fix tests" in str(srv.requests[0]["input"]) and len(srv.requests) == 1
        if enabled:
            assert titles(term)[0].endswith(" My project")
            assert titles(term)[-1] == "𝓯 A different name"
            assert_title_restored(term)
        else:
            assert titles(term) == []
            assert "\x1b[22;0t" not in term.raw and "\x1b[23;0t" not in term.raw
            assert "\x1b]9;4;" not in term.raw
    finally:
        term.close()
        srv.close()


@pytest.mark.parametrize("args", [["--name", "  "], ["-n", "Name", "-p", "task"], ["-n", "Name", "sessions"]])
def test_name_requires_text_and_an_interactive_session(args, capsys):
    from freehand import cli
    with pytest.raises(SystemExit) as error:
        cli.main(args)
    assert error.value.code == 2 and "name" in capsys.readouterr().err
    assert not session.sessions_dir().exists()


def test_resumed_terminal_title_is_one_plain_line(tmp_path, isolated_home):
    session.save_setting("auth", "none")
    session.save_setting("api_base", "http://127.0.0.1:1")
    d = session.create(tmp_path, interactive=True)
    session.set_title(d, "\x1b[31mPlan\x1b[0m\n\u202eA\u2069\x07\x9c")
    term = Pty(["--resume", d.name], tmp_path, environment(tmp_path, isolated_home))
    try:
        term.wait_for("Ask anything")
        assert titles(term) == ["𝓯 Plan A"]
    finally:
        term.close()


def test_quitting_gives_the_terminal_back_as_it_was(started):
    # Left as the full screen sets them, the shell afterwards cuts every long line at the edge (no wrapping) or
    # prints mouse movements as text.
    started.wait_for("Ask anything")
    started.send("hi\r")
    started.wait_for("Worked for")
    assert quit_once_the_turn_is_over(started) == 0
    assert started.mode(1049) is False                      # the alternate screen is left
    assert started.mode(7) is True                          # lines wrap again
    assert started.mode(25) is not False                    # the cursor shows
    for mouse in (1000, 1003, 1006):
        assert started.mode(mouse) is not True
    assert started.mode(2004) is not True                   # bracketed paste is off
    assert "Session saved" in started.text and "--resume " in started.text
    # what was said stays in the scrollback, written out once the alternate screen is gone
    after = re.sub(r"\x1b\[[0-9;?]*[@-~]", "", started.raw.rsplit("\x1b[?1049l", 1)[-1])
    assert "› hi" in after and "hello hello" in after and after.index("hello") < after.index("Session saved")


def test_shortcuts_can_be_paged_in_a_small_terminal(tmp_path, isolated_home):
    session.set_trust(tmp_path, True)
    session.save_setting("auth", "none")
    session.save_setting("api_base", "http://127.0.0.1:1")
    session.save_setting("theme", "dark")
    term = Pty([], tmp_path, environment(tmp_path, isolated_home), cols=40, rows=12)
    try:
        term.wait_for("Ask anything")
        # A full redraw makes text contiguous in the PTY stream instead of cursor-positioned patches.
        term.send("?\x0c")
        term.wait_for("1/3 · ↑↓ more · esc close")
        term.send("\x1b[6~\x0c")
        term.wait_for("2/3")
        term.send("\x1b[B\x0c")
        term.wait_for("3/3")
        term.wait_for("ctrl+d")
        term.send("\x1b")
        term.send("\x04")
        assert term.wait_exit() == 0
        assert term.mode(1049) is False and term.mode(7) is True
    finally:
        term.close()


def test_small_terminal_setup_reaches_every_choice_and_shows_how_to_cancel(tmp_path, isolated_home):
    session.set_trust(tmp_path, True)
    session.save_setting("theme", "dark")
    term = Pty([], tmp_path, environment(tmp_path, isolated_home), cols=40, rows=12)
    try:
        term.wait_for("Set up Freehand")
        term.wait_for("esc cancel")
        term.send("\x1b[B" * 3)
        term.wait_for("❯ Another service")
        term.send("\x1b")
        term.wait_for("Ask anything")
        term.send("\x04")
        assert term.wait_exit() == 0 and "Traceback" not in term.text
    finally:
        term.close()


def test_a_task_after_freehand_is_the_first_message(tmp_path, isolated_home):
    # `freehand "fix the test"`, as `claude "..."` starts: the session opens and the message is sent at once.
    work = tmp_path / "work"
    work.mkdir()
    srv = FakeResponses([[say("on it")]])
    session.save_setting("api_base", srv.url)
    session.set_trust(work, True)
    term = Pty(["--effort", "low", "fix the failing test"], work,
               environment(tmp_path, isolated_home, OPENAI_API_KEY="sk-test"))
    try:
        term.wait_for("on it")
        term.wait_for("Worked for")
        term.wait_for("Ask anything")
        term.send("\x04")
        assert term.wait_exit() == 0
    finally:
        term.close()
        srv.close()
    sent = srv.requests[0]["input"][0]["content"][0]["text"]
    assert sent.endswith("fix the failing test") and srv.requests[0]["reasoning"]["effort"] == "low"


@pytest.mark.parametrize("argv, rest, first", [
    (["fix it"], [], "fix it"),
    (["--model", "m", "fix it"], ["--model", "m"], "fix it"),
    (["-c", "go on"], ["-c"], "go on"),
    (["sessions", "--all"], ["sessions", "--all"], None),
    (["--resume", "2026"], ["--resume", "2026"], None),
    (["-p", "task"], ["-p", "task"], None),
])
def test_the_first_word_that_is_no_command_is_the_message(argv, rest, first):
    from freehand import cli
    assert cli.first_message(argv, {"sessions", "login", "web"}) == (rest, first)
