"""The daily check for a newer release, its line in the terminal, and the update `auto_update` installs."""
from __future__ import annotations

import argparse
import errno
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import freehand
from freehand import __main__ as start
from freehand import __version__, cli, installation, mcp, session, ui, updates
from repl_driver import Driver, wait_until

NEWER = "999.0.0"
posix = pytest.mark.skipif(sys.platform == "win32", reason="automatic updates are not offered on Windows")


@pytest.fixture
def publish(tmp_path, monkeypatch):
    """An installation that can be updated, and a release index on disk; returns a function that publishes a release."""
    index = tmp_path / "index.json"
    monkeypatch.delenv("FREEHAND_NO_UPDATE_CHECK", raising=False)
    monkeypatch.setattr(updates, "INDEX", index.as_uri())
    monkeypatch.setattr(cli, "update_command", lambda prefix, package: ["uv", "tool", "upgrade", cli.DIST])

    def publish(version):
        index.write_text(json.dumps({"info": {"version": version}}), encoding="utf-8")
    publish(NEWER)
    return publish


def check():
    thread = updates.check_later()
    if thread:
        thread.join(10)
        assert not thread.is_alive()
    return thread is not None


def test_a_newer_release_is_named_with_the_command_that_installs_it(publish):
    assert updates.notice() is None                          # nothing is known before the first check
    assert check()
    assert updates.notice() == f"Freehand {NEWER} is available: freehand update"


@pytest.mark.parametrize("version", [__version__, "0.0.1", "999.0.0rc1", "999.0\x1b[31m", "", None, 999])
def test_a_release_that_is_not_newer_or_not_a_plain_version_is_not_offered(publish, version):
    publish(version)
    assert check()
    assert updates.notice() is None


def test_versions_compare_as_numbers(publish, monkeypatch):
    monkeypatch.setattr(updates, "__version__", "0.1.9")
    publish("0.1.10")
    check()
    assert "0.1.10" in updates.notice()


def test_trailing_zeros_do_not_make_a_new_release(publish, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(updates, "__version__", "1.2")
    publish("1.2.0.0")
    assert check()
    assert updates.notice() is None


def test_oversized_cached_version_does_not_interrupt_startup(publish, isolated_home) -> None:
    isolated_home.mkdir(parents=True, exist_ok=True)
    state = {"latest": "9" * 5000 + ".0"}
    (isolated_home / "update.json").write_text(json.dumps(state), encoding="utf-8")
    assert updates.notice() is None
    assert check()
    assert NEWER in updates.notice()


def test_the_check_runs_once_a_day(publish, monkeypatch):
    assert check()
    assert not check()
    now = time.time()
    monkeypatch.setattr(updates.time, "time", lambda: now + updates.DAY_S + 1)
    assert check()


def test_sessions_that_start_together_check_once(publish, monkeypatch):
    asked, urlopen = [], updates.urllib.request.urlopen

    def count(*args, **kwargs):
        asked.append(args)
        return urlopen(*args, **kwargs)
    monkeypatch.setattr(updates.urllib.request, "urlopen", count)
    barrier = threading.Barrier(4)
    claim = updates._claim_check

    def together():                                          # every session has passed the first look by now
        barrier.wait(10)
        return claim()
    monkeypatch.setattr(updates, "_claim_check", together)
    monkeypatch.setattr(updates, "_checked_today", lambda state, real=updates._checked_today:
                        threading.current_thread() is not threading.main_thread() and real(state))
    threads = [updates.check_later() for _ in range(4)]
    for thread in threads:
        thread.join(10)
    assert len(asked) == 1


def test_a_failed_check_is_silent_and_waits_for_the_next_day(publish, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(updates, "INDEX", (tmp_path / "missing.json").as_uri())
    assert check()
    assert updates.notice() is None
    assert not check()
    captured = capsys.readouterr()
    assert captured.out == captured.err == ""


def test_a_slow_index_does_not_delay_the_start(publish, monkeypatch):
    answer = threading.Event()

    def slow(*args, **kwargs):
        answer.wait(10)
        raise OSError("offline")
    monkeypatch.setattr(updates.urllib.request, "urlopen", slow)
    thread = updates.check_later()                           # returns while the index has not answered
    try:
        assert thread.is_alive() and thread.daemon
    finally:
        answer.set()
        thread.join(10)


@pytest.mark.parametrize("content", ["not json", "[]", '{"checked": "x", "latest": {}}'])
def test_a_damaged_state_file_counts_as_no_check(publish, isolated_home, content):
    isolated_home.mkdir(parents=True, exist_ok=True)
    (isolated_home / "update.json").write_text(content, encoding="utf-8")
    assert updates.notice() is None
    assert check()
    assert updates.notice()


@pytest.mark.parametrize("how", ["setting", "variable", "checkout"])
def test_turned_off_there_is_no_check_and_no_line(publish, monkeypatch, how):
    check()
    assert updates.notice()
    if how == "setting":
        session.write_settings({"update_check": False})
    if how == "variable":
        monkeypatch.setenv("FREEHAND_NO_UPDATE_CHECK", "1")
    if how == "checkout":
        monkeypatch.setattr(cli, "update_command", lambda prefix, package: None)
    monkeypatch.setattr(updates, "DAY_S", 0)
    assert not check()
    assert updates.notice() is None


def test_the_terminal_shows_the_line_and_checks_at_start(publish, isolated_home, tmp_path):
    check()
    state = isolated_home / "update.json"
    state.write_text(json.dumps({"checked": 0, "latest": NEWER}), encoding="utf-8")
    publish("999.0.1")
    d = Driver(session.create(tmp_path, interactive=True, overrides={"auth": "none"}), tmp_path)
    try:
        wait_until(lambda: updates.newer() == "999.0.1", what="the check at start")
        assert d.out.count(f"Freehand {NEWER} is available: freehand update") == 1
    finally:
        d.quit()


def test_a_headless_run_does_not_check(publish, isolated_home, tmp_path, monkeypatch):
    def refuse(*args):
        raise AssertionError("a headless run must leave updates alone")
    for name in ("check_later", "notice", "install"):
        monkeypatch.setattr(updates, name, refuse)
    session.write_settings({"auto_update": True})
    monkeypatch.setattr(ui, "run_headless", lambda *args, **kwargs: (0, "done"))
    assert cli.run_print("hello", tmp_path, {"auth": "none"}, True) == 0
    assert not (isolated_home / "update.json").exists()


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """An installation that can be updated, and a release index on disk; returns a function that publishes a release."""
    index = tmp_path / "index.json"
    monkeypatch.delenv("FREEHAND_NO_UPDATE_CHECK", raising=False)
    monkeypatch.setattr(updates, "INDEX", index.as_uri())
    monkeypatch.setattr(cli, "update_command",
                        lambda prefix, package, release=None: [sys.executable, "-c", "raise SystemExit(1)"])
    monkeypatch.setattr(installation, "folder", lambda: tmp_path)
    monkeypatch.setattr(updates, "_become", become)

    def publish(version):
        index.write_text(json.dumps({"info": {"version": version}}), encoding="utf-8")
    publish(NEWER)
    return publish


def become(argv, env, interrupt=False, inherit=True):
    """For updates._become, which would end pytest: the same program, with the same lock, as a child."""
    process = subprocess.Popen(argv, env=env, close_fds=not inherit, stdout=subprocess.PIPE, text=True)
    os.close(int(argv[argv.index("wait") + 1]))
    first = process.stdout.readline()
    if interrupt:
        process.send_signal(signal.SIGINT)
    print(first + process.communicate(timeout=60)[0], end="")


def configure(**settings):
    session.write_settings(settings)


def installer(tmp_path, monkeypatch, body):
    script = tmp_path / "installer.py"
    script.write_text(body, encoding="utf-8")
    monkeypatch.setattr(cli, "update_command", lambda prefix, package, release=None: [sys.executable, str(script)])


def _daemon_answers(sock) -> bool:
    try:
        mcp._sock_call(sock, {"op": "ping"}, timeout=1.0)
        return True
    except Exception:
        return False


@posix
@pytest.mark.parametrize("how", ["setting", "variable", "checkout"])
def test_turned_off_there_is_no_check_no_line_and_no_update(installed, monkeypatch, capsys, how):
    check()
    configure(auto_update=True, update_check=how != "setting")
    if how == "variable":
        monkeypatch.setenv("FREEHAND_NO_UPDATE_CHECK", "1")
    if how == "checkout":
        monkeypatch.setattr(cli, "update_command", lambda prefix, package, release=None: None)
    monkeypatch.setattr(updates, "DAY_S", 0)
    assert not check()
    assert updates.notice() is None
    updates.install()
    assert capsys.readouterr().out == ""


@posix
@pytest.mark.parametrize("settings", [{}, {"auto_update": "notify"}, {"auto_update": "yes"}])
def test_only_true_installs(installed, capsys, settings):
    configure(**settings)
    check()
    assert updates.notice()
    updates.install()
    assert capsys.readouterr().out == ""


@posix
def test_failed_refresh_keeps_manual_notice_but_blocks_install(installed, monkeypatch: pytest.MonkeyPatch,
                                                             tmp_path: Path) -> None:
    configure(auto_update=True)
    assert check()
    now = time.time()
    monkeypatch.setattr(updates.time, "time", lambda: now + updates.DAY_S + 1)
    monkeypatch.setattr(updates, "INDEX", (tmp_path / "missing.json").as_uri())
    monkeypatch.setattr(updates, "_become", lambda *args: pytest.fail("stale release reached installer"))
    assert check()
    assert not check()
    updates.install()
    assert updates.notice() == f"Freehand {NEWER} is available: freehand update"


@posix
def test_an_installation_that_follows_a_source_is_only_notified(installed, monkeypatch, capsys):
    def command(prefix, package, release=None):
        return None if release is not None else ["uv", "tool", "upgrade", cli.DIST]
    monkeypatch.setattr(cli, "update_command", command)
    configure(auto_update=True)
    check()
    assert not updates.auto()
    assert updates.notice() == f"Freehand {NEWER} is available: freehand update"
    updates.install()
    assert capsys.readouterr().out == ""


@posix
def test_a_relative_freehand_home_runs_the_update(installed, tmp_path, monkeypatch):
    installer(tmp_path, monkeypatch, "print('installed')")
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("FREEHAND_HOME", ".")
    configure(auto_update=True)
    check()
    updates.install()
    log = updates._log().resolve()
    assert log.parent == project.resolve() and log.read_text().strip() == "installed"


@posix
def test_an_automatic_update_asks_for_the_advertised_release(installed, tmp_path, monkeypatch, capsys):
    releases = []

    def command(prefix, package, release=None):
        releases.append(release)
        return [sys.executable, "-c", "print('installed')"]
    monkeypatch.setattr(cli, "update_command", command)
    configure(auto_update=True)
    check()
    updates.install()
    assert releases[-1] == NEWER and updates._log().read_text().strip() == "installed"
    assert "The update finished" in capsys.readouterr().out


@posix
def test_auto_update_has_finished_when_the_shell_is_back(installed, isolated_home, tmp_path, monkeypatch, capsys):
    # a session started while files are being replaced could load a mixture of versions
    installer(tmp_path, monkeypatch, "import time; time.sleep(0.5); print('installed')")
    configure(auto_update=True)
    check()
    assert "when this session ends" in updates.notice()
    updates.install()
    assert updates._log().read_text().strip() == "installed"
    said = capsys.readouterr().out
    assert f"Installing Freehand {NEWER}" in said and "The update finished" in said


@posix
def test_ctrl_c_returns_to_the_shell_and_leaves_the_installer_running(installed, isolated_home, tmp_path, monkeypatch,
                                                                     capsys):
    installer(tmp_path, monkeypatch, "import time; time.sleep(0.5); print('installed')")
    configure(auto_update=True)
    check()
    monkeypatch.setattr(updates, "_become", lambda argv, env: become(argv, env, interrupt=True))
    updates.install()
    assert "goes on in the background" in capsys.readouterr().out
    wait_until(lambda: "installed" in updates._log().read_text(), what="the installer")


@posix
def test_a_suspended_waiter_does_not_hold_the_installation_lock(tmp_path):
    started, release = tmp_path / "started", tmp_path / "release"
    body = (f"import pathlib, time\npathlib.Path({str(started)!r}).touch()\n"
            f"while not pathlib.Path({str(release)!r}).exists():\n    time.sleep(0.02)\n")
    process = ending_session(tmp_path, body, "")
    try:
        wait_until(started.exists, what="the installer to start")
        os.kill(process.pid, signal.SIGSTOP)
        release.touch()
        deadline = time.time() + 10
        while True:
            fd = os.open(tmp_path, os.O_RDONLY)
            try:
                installation.fcntl.flock(fd, installation.fcntl.LOCK_EX | installation.fcntl.LOCK_NB)
                installation.fcntl.flock(fd, installation.fcntl.LOCK_UN)
                break
            except BlockingIOError:
                if time.time() >= deadline:
                    pytest.fail("the suspended waiter still holds the installation lock")
                time.sleep(0.05)
            finally:
                os.close(fd)
    finally:
        if process.poll() is None:
            os.kill(process.pid, signal.SIGCONT)
            process.kill()
            process.wait(timeout=10)


def another_freehand(folder, then):
    """A separate process that starts the way every command does, from the installation in *folder*."""
    code = (f"import pathlib, sys; from freehand import installation; "
            f"installation.folder = lambda: pathlib.Path({str(folder)!r}); installation.use(); {then}")
    return subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)


@posix
def test_nothing_is_installed_while_another_freehand_runs_from_the_same_files(installed, isolated_home, tmp_path,
                                                                             monkeypatch, capsys):
    installer(tmp_path, monkeypatch, "print('installed')")
    configure(auto_update=True)
    check()
    other = another_freehand(tmp_path, "print('running', flush=True); sys.stdin.read()")
    try:
        assert other.stdout.readline().strip() == "running"
        updates.install()
        assert "another Freehand is using this installation" in capsys.readouterr().out
        assert not updates._log().exists()
    finally:
        other.communicate("")
    updates.install()                                        # the day's turn was not spent on the refusal
    assert "The update finished" in capsys.readouterr().out


@posix
def test_a_freehand_started_during_an_update_waits_and_starts_over(installed, isolated_home, tmp_path, monkeypatch):
    done = tmp_path / "done"
    installer(tmp_path, monkeypatch, f"import time; time.sleep(2); open({str(done)!r}, 'w').close()")
    configure(auto_update=True)
    check()
    # the session is gone; only the installer holds the lock
    monkeypatch.setattr(updates, "_become", lambda argv, env: become(argv, env, interrupt=True))
    updates.install()
    out, err = another_freehand(tmp_path, f"print(pathlib.Path({str(done)!r}).exists())").communicate(timeout=30)
    assert out.split() == ["True"]
    assert err.count("Freehand is being updated") == 1


def ending_session(tmp_path, installer_body, before_the_end):
    """A process that takes its lock as every command does, runs *before_the_end*, and then ends as a session does."""
    script = tmp_path / "installer.py"
    script.write_text(installer_body, encoding="utf-8")
    code = f"""
import atexit, pathlib, subprocess, sys, threading, time
from freehand import cli, installation, updates
installation.folder = lambda: pathlib.Path({str(tmp_path)!r})
cli.update_command = lambda prefix, package, release=None: [sys.executable, {str(script)!r}]
installation.use()
{before_the_end}
updates.install()
"""
    configure(auto_update=True)
    updates._save(latest=NEWER, checked=time.time(), confirmed=time.time())
    env = {k: v for k, v in os.environ.items() if k != "FREEHAND_NO_UPDATE_CHECK"}
    return subprocess.Popen([sys.executable, "-c", code], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)


@posix
def test_nothing_of_the_session_still_runs_while_its_files_are_replaced(isolated_home, tmp_path):
    beat, closed, seen = tmp_path / "beat", tmp_path / "closed", tmp_path / "seen"
    session_process = ending_session(tmp_path, f"""
import os, time
before = os.path.getsize({str(beat)!r})
time.sleep(0.5)
open({str(seen)!r}, "w").write(f"{{os.path.getsize({str(beat)!r}) - before}} {{os.path.exists({str(closed)!r})}}")
""", f"""
def work():
    while True:
        open({str(beat)!r}, "a").write("x")
        time.sleep(0.01)
threading.Thread(target=work, daemon=True).start()
atexit.register(lambda: open({str(closed)!r}, "w").close())
time.sleep(0.2)
print("session")
""")
    out, err = session_process.communicate(timeout=60)
    assert (session_process.returncode, err) == (0, "")
    said = out.splitlines()
    assert said[0] == "session" and "The update finished" in said[-1]
    assert seen.read_text() == "0 True"                      # no thread wrote, and what runs at exit had run


@posix
def test_a_session_keeps_updates_away_until_nothing_of_it_runs(isolated_home, tmp_path):
    # Another Freehand runs when the session ends, and is gone before the session's exit handlers are.
    probe = tmp_path / "probe"
    other = (f"import pathlib, sys; from freehand import installation; "
             f"installation.folder = lambda: pathlib.Path({str(tmp_path)!r}); installation.use(); "
             "print('running', flush=True); sys.stdin.read()")
    session_process = ending_session(tmp_path, "", f"""
other = subprocess.Popen([sys.executable, "-c", {other!r}], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
other.stdout.readline()
def closing():
    other.communicate("")
    try:
        installation.fcntl.flock(installation._open(), installation.fcntl.LOCK_EX | installation.fcntl.LOCK_NB)
        found = "an update could start"
    except BlockingIOError:
        found = "kept away"
    open({str(probe)!r}, "w").write(found)
atexit.register(closing)
""")
    out, err = session_process.communicate(timeout=60)
    assert (session_process.returncode, err) == (0, "")
    assert probe.read_text() == "kept away"


@posix
def test_installations_that_share_a_home_update_separately(installed, tmp_path, monkeypatch, capsys):
    installer(tmp_path, monkeypatch, "print('installed')")
    configure(auto_update=True)
    check()
    first = updates._log()
    updates.install()
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setattr(installation, "folder", lambda: other)
    second = updates._log()
    assert first != second and "when this session ends" in updates.notice()
    updates.install()
    said = capsys.readouterr().out
    assert said.count("The update finished") == 2
    assert str(first) in said and str(second) in said
    assert first.read_text().strip() == second.read_text().strip() == "installed"


@posix
@pytest.mark.parametrize("argv", [["--version"], ["-p", "hello"], ["sessions"]])
def test_every_command_keeps_updates_away_before_it_does_anything(monkeypatch, argv):
    class Started(Exception):
        pass

    def use():
        raise Started
    monkeypatch.setattr(cli.sys, "argv", ["freehand", *argv])
    monkeypatch.setattr(installation, "use", use)
    with pytest.raises(Started):
        start.main()


@posix
def test_installation_use_is_idempotent(tmp_path, monkeypatch):
    opened = []

    def open_():
        fd = os.open(tmp_path, os.O_RDONLY)
        opened.append(fd)
        return fd

    monkeypatch.setattr(installation, "folder", lambda: tmp_path)
    monkeypatch.setattr(installation, "_shared", None)
    monkeypatch.setattr(installation, "_open", open_)
    try:
        installation.use()
        installation.use()
        assert opened == [installation._shared]
    finally:
        for fd in opened:
            os.close(fd)


@posix
@pytest.mark.parametrize("module", ["freehand", "freehand.cli"])
def test_a_freehand_started_while_its_files_are_missing_waits_for_them(tmp_path, module):
    site = tmp_path / "site-packages"
    package, source = site / "freehand", Path(freehand.__file__).parent
    package.mkdir(parents=True)
    for name in ("__init__.py", "__main__.py", "installation.py", "cli.py"):
        shutil.copy(source / name, package)
    lock = os.open(site, os.O_RDONLY)
    installation.fcntl.flock(lock, installation.fcntl.LOCK_EX)
    process = subprocess.Popen([sys.executable, "-m", module, "--version"], cwd=tmp_path, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": str(site)})
    try:
        assert "Freehand is being updated" in process.stderr.readline()
        shutil.copytree(source, package, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    finally:
        os.close(lock)
    out, err = process.communicate(timeout=30)
    assert (process.returncode, out.strip(), err) == (0, f"freehand {__version__}", "")


@posix
def test_an_installer_that_hangs_is_stopped_and_lets_freehand_start(installed, isolated_home, tmp_path, monkeypatch,
                                                                   capsys):
    beat = tmp_path / "beat"
    child = f"import time\nwhile True: open({str(beat)!r}, 'a').write('x'); time.sleep(0.05)"
    installer(tmp_path, monkeypatch, f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])")
    monkeypatch.setattr(installation, "LIMIT_S", 2)
    configure(auto_update=True)
    check()
    updates.install()
    assert "The update failed" in capsys.readouterr().out
    assert "Stopped" in updates._log().read_text()
    out, err = another_freehand(tmp_path, "print('running')").communicate(timeout=30)
    assert (out.strip(), err) == ("running", "")
    size = beat.stat().st_size
    time.sleep(0.5)
    assert size and beat.stat().st_size == size              # what the installer started is gone too


@posix
@pytest.mark.parametrize("where", ["nowhere", "installer"])
def test_a_folder_that_cannot_be_locked_is_not_called_busy(installed, isolated_home, tmp_path, monkeypatch, capsys,
                                                           where):
    installer(tmp_path, monkeypatch, "")
    if where == "nowhere":
        monkeypatch.setattr(installation, "fcntl", None)
        reason = os.strerror(errno.ENOLCK)
    else:                                                    # a lock that fails there: its descriptor is closed
        monkeypatch.setattr(updates, "_become", lambda argv, env: become(argv, env, inherit=False))
        reason = "its folder cannot be locked"
    configure(auto_update=True)
    check()
    updates.install()
    said = capsys.readouterr().out
    assert reason in said and "freehand update" in said and "another Freehand" not in said
    assert not updates._log().exists()
    updates.install()
    assert capsys.readouterr().out == ""                     # said once a day


@posix
@pytest.mark.parametrize("route", ["directory", "PYTHONPATH"])
def test_the_installer_never_imports_from_the_project(installed, isolated_home, tmp_path, monkeypatch, route):
    project = tmp_path / "project"
    project.mkdir()
    (project / "pip.py").write_text("print('repository code ran')", encoding="utf-8")
    if route == "directory":
        monkeypatch.chdir(project)
    else:
        monkeypatch.setenv("PYTHONPATH", str(project))
    monkeypatch.setattr(cli, "update_command",
                        lambda prefix, package, release=None: [sys.executable, "-m", "pip", "--version"])
    configure(auto_update=True)
    check()
    updates.install()
    log = updates._log().read_text()
    assert log.strip() and "repository code ran" not in log


@posix
def test_the_installer_is_not_resolved_from_the_project(installed, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "update_command", lambda prefix, package, release=None: ["uv", "--version"])
    project, trusted = tmp_path / "project", tmp_path / "trusted"
    project_bin = project / "bin"
    project_bin.mkdir(parents=True)
    trusted.mkdir()
    marker = tmp_path / "ran"
    for folder in (project, project_bin):
        fake = folder / "uv"
        fake.write_text(f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
        fake.chmod(0o755)
    monkeypatch.chdir(project)
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(project), str(project_bin)]))
    configure(auto_update=True)
    check()
    updates.install()
    assert "uv is not on PATH" in capsys.readouterr().out and not marker.exists()
    real = trusted / "uv"
    real.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    real.chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(project), str(project_bin), str(trusted)]))
    assert updates._trusted_which("uv") == str(real)
    assert updates._trusted_which("./uv") is None


@posix
def test_an_idle_mcp_daemon_does_not_keep_an_update_waiting(installed, tmp_path, monkeypatch, capsys):
    installer(tmp_path, monkeypatch, "print('installed')")
    server = tmp_path / "mcp_server.py"
    server.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    m = json.loads(line)\n"
        "    if 'id' in m:\n"
        "        r = {'protocolVersion': '2025-06-18', 'capabilities': {'tools': {}}}\n"
        "        sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': r}) + '\\n')\n"
        "        sys.stdout.flush()\n", encoding="utf-8")
    spec = {"command": sys.executable, "args": [str(server)]}
    daemon = tmp_path / "daemon.py"
    daemon.write_text(f"from pathlib import Path\nfrom freehand import installation, mcp\n"
                      f"installation.folder = lambda: Path({str(tmp_path)!r})\n"
                      f"installation.use()\nmcp.serve_daemon('update-test', {spec!r}, 300.0)\n",
                      encoding="utf-8")
    process = subprocess.Popen([sys.executable, str(daemon)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True)
    try:
        sock = mcp._socket_path("update-test", spec)
        wait_until(lambda: sock.exists() and _daemon_answers(sock), what="the daemon")
        configure(auto_update=True)
        check()
        updates.install()
        assert "The update finished" in capsys.readouterr().out
        assert updates._log().read_text().strip() == "installed"
        assert process.wait(timeout=10) == 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)


@posix
def test_an_active_mcp_daemon_keeps_the_installation_locked(installed, isolated_home, tmp_path, monkeypatch,
                                                          capsys):
    installer(tmp_path, monkeypatch, "print('installed')")
    ready = tmp_path / "ready"
    daemon = tmp_path / "active_daemon.py"
    daemon.write_text(f"import socket, time\nfrom pathlib import Path\n"
                      f"from freehand import installation, mcp\n"
                      f"installation.folder = lambda: Path({str(tmp_path)!r})\n"
                      f"installation.use()\npath = mcp._socket_path('active', {{'command': 'x'}})\n"
                      f"path.unlink(missing_ok=True)\n"   # a killed run can leave it in the shared temp folder
                      f"srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
                      f"srv.bind(str(path))\nsrv.listen(4)\nPath({str(ready)!r}).write_text('ready')\n"
                      f"conn, _ = srv.accept()\ntime.sleep(30)\n", encoding="utf-8")
    process = subprocess.Popen([sys.executable, str(daemon)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True)
    try:
        wait_until(ready.exists, what="the daemon")
        configure(auto_update=True)
        check()
        updates.install()
        assert "another Freehand is using this installation" in capsys.readouterr().out
        assert updates._log().exists() is False
        sock = mcp._socket_path("active", {"command": "x"})
        assert process.poll() is None and sock.exists()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)


@posix
def test_sessions_that_end_together_install_once(isolated_home, tmp_path):
    ran = tmp_path / "ran"
    sessions = [ending_session(tmp_path, f"open({str(ran)!r}, 'a').write('x')",
                               "print('running', flush=True); sys.stdin.read()") for _ in range(4)]
    for process in sessions:
        assert process.stdout.readline().strip() == "running"
    for process in sessions:
        process.stdin.close()
    said = []
    for process in sessions:
        said.append(process.stdout.read())
        assert (process.wait(60), process.stderr.read()) == (0, "")
    assert ran.read_text() == "x"
    assert sum("The update finished" in text for text in said) == 1


@posix
def test_an_update_that_failed_is_tried_again_the_next_day(installed, tmp_path, monkeypatch, capsys):
    installer(tmp_path, monkeypatch, "raise SystemExit(1)")
    configure(auto_update=True)
    check()
    updates.install()
    assert "The update failed (exit 1)" in capsys.readouterr().out
    updates.install()
    assert capsys.readouterr().out == ""
    assert updates.notice() == f"Freehand {NEWER} is available: freehand update"
    old = time.time() - updates.DAY_S - 1
    os.utime(updates._tried(), (old, old))
    updates.install()
    assert "The update failed" in capsys.readouterr().out


@posix
def test_a_missing_installer_is_reported(installed, monkeypatch, capsys):
    monkeypatch.setattr(cli, "update_command",
                        lambda prefix, package, release=None: ["freehand-no-such-installer"])
    configure(auto_update=True)
    check()
    updates.install()
    assert "was not installed" in capsys.readouterr().out


@posix
def test_an_update_that_cannot_start_names_a_command_to_run(installed, monkeypatch, capsys):
    def fail(argv, env):
        raise OSError(errno.ENOMEM, "Cannot allocate memory")
    monkeypatch.setattr(updates, "_become", fail)
    monkeypatch.setattr(cli, "update_command",
                        lambda prefix, package, release=None: [sys.executable, "-m", "pip", "--version"])
    configure(auto_update=True)
    check()
    updates.install()
    assert capsys.readouterr().out == (f"Freehand {NEWER} was not installed ([Errno {errno.ENOMEM}] Cannot allocate "
                                       "memory). Run: freehand update\n")


@posix
def test_the_update_starts_after_the_session_has_ended(installed, tmp_path, monkeypatch):
    order = []

    class App:
        def __init__(self, *args, **kwargs):
            pass

        def run(self):
            order.append("session")
            return 0

    monkeypatch.setattr(ui, "Interactive", App)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(session, "trust", lambda cwd: True)
    monkeypatch.setattr(updates, "install", lambda: order.append("install"))
    args = argparse.Namespace(resume=None, cont=False, first=None)
    assert cli.run_interactive(tmp_path, args, {}) == 0
    assert order == ["session", "install"]
