"""Daily release and main checks and their notices in the terminal."""
from __future__ import annotations

import io
import json
import threading
import time

import pytest

from freehand import __version__, cli, session, ui, updates
from repl_driver import Driver, wait_until

NEWER = "999.0.0"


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


def test_long_session_checks_when_due_even_if_another_session_checked_at_start(publish, monkeypatch):
    assert check()
    now = time.time()
    monkeypatch.setattr(updates.time, "time", lambda: now)
    publish("999.0.1")
    stop = threading.Event()
    waits = []

    def wait(seconds):
        nonlocal now
        waits.append((seconds, updates.newer()))
        now += [3600, 3 * updates.DAY_S, 60, 60][len(waits) - 1]
        return len(waits) == 4

    monkeypatch.setattr(stop, "wait", wait)
    worker = updates.check_later(stop=stop)
    assert worker and worker.daemon
    worker.join(10)
    assert not worker.is_alive()
    assert [version for _, version in waits] == [NEWER, NEWER, "999.0.1", "999.0.1"]
    assert all(0 < seconds <= updates.DAY_S for seconds, _ in waits)
    assert not check()


def test_long_session_stops_when_disabled_or_closed(publish, monkeypatch):
    assert check()
    stop = threading.Event()
    now = time.time()
    monkeypatch.setattr(updates.time, "time", lambda: now)
    publish("999.0.1")

    def disable(seconds):
        nonlocal now
        session.write_settings({"update_check": False})
        now += updates.DAY_S + 1
        return False

    with monkeypatch.context() as patch:
        patch.setattr(stop, "wait", disable)
        worker = updates.check_later(stop=stop)
        worker.join(10)
        assert not worker.is_alive()
        assert updates.newer() == NEWER
    session.write_settings({"update_check": True})
    worker = updates.check_later(stop=stop)
    wait_until(lambda: updates.newer() == "999.0.1", what="fresh check")
    stop.set()
    worker.join(10)
    assert not worker.is_alive()


def test_sessions_that_start_together_check_once(publish, monkeypatch):
    asked, urlopen = [], updates.urllib.request.urlopen

    def count(*args, **kwargs):
        asked.append(args)
        return urlopen(*args, **kwargs)
    monkeypatch.setattr(updates.urllib.request, "urlopen", count)
    barrier = threading.Barrier(4)
    claim = updates._claim_check

    def together(path):                                      # every session has passed the first look by now
        barrier.wait(10)
        return claim(path)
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
    for name in ("check_later", "notice"):
        monkeypatch.setattr(updates, name, refuse)
    monkeypatch.setattr(ui, "run_headless", lambda *args, **kwargs: (0, "done"))
    assert cli.run_print("hello", tmp_path, {"auth": "none"}, True) == 0
    assert not (isolated_home / "update.json").exists()


@pytest.fixture
def main_build(publish, monkeypatch):
    from importlib import metadata
    from types import SimpleNamespace

    session.write_settings({"update_channel": "main", "auto_update": True})
    origin = {"url": "https://github.com/microsoft/FreeHand.git",
              "vcs_info": {"vcs": "git", "commit_id": "a" * 40}}
    dist = SimpleNamespace(read_text=lambda name: json.dumps(origin) if name == "direct_url.json" else None)
    monkeypatch.setattr(metadata, "distribution", lambda name: dist)
    return origin


def test_main_checks_ancestry_not_versions_and_only_notifies_for_the_build_checked(main_build, monkeypatch):
    from freehand import managed, pip_updates

    started, asked = [], []
    monkeypatch.setattr(managed, "start", started.append)
    monkeypatch.setattr(pip_updates, "start", started.append)
    monkeypatch.setattr(pip_updates, "installation", lambda: True)

    def compare(url, timeout):
        asked.append(url)
        return io.BytesIO(json.dumps({"status": "ahead", "commits": [{"sha": "b" * 40}]}).encode())

    session.write_settings({"update_channel": "release", "auto_update": False})
    assert check() and NEWER in updates.notice()
    session.write_settings({"update_channel": "main", "auto_update": True})
    assert updates.notice() is None
    monkeypatch.setattr(updates.urllib.request, "urlopen", compare)
    assert check() and not check()
    assert asked == [f"https://api.github.com/repos/microsoft/FreeHand/compare/{'a' * 40}...main"]
    assert updates.newer() == "b" * 40
    notice = updates.notice()
    assert "main" in notice and "bbbbbbb" in notice and "freehand update" in notice
    assert not started
    main_build["vcs_info"]["commit_id"] = "b" * 40
    assert updates.notice() is None
    main_build["vcs_info"]["commit_id"] = "c" * 40
    assert updates.notice() is None  # a different build might be even newer
    session.write_settings({})
    assert not check() and NEWER in updates.notice()


@pytest.mark.parametrize("status,sha", [("identical", "a" * 40), ("behind", "b" * 40), ("diverged", "b" * 40),
                                        ("ahead", "a" * 40), ("ahead", "bad\x1b[31m"), ("offline", None)])
def test_main_does_not_offer_a_commit_without_evidence_it_is_newer(main_build, monkeypatch, status, sha):
    asked = []

    def compare(url, timeout):
        asked.append(url)
        if status == "offline":
            raise OSError("offline")
        return io.BytesIO(json.dumps({"status": status, "commits": [{"sha": sha}]}).encode())

    monkeypatch.setattr(updates.urllib.request, "urlopen", compare)
    assert check() and not check()
    assert len(asked) == 1 and updates.notice() is None


@pytest.mark.parametrize("how", ["setting", "env", "missing", "invalid", "fork"])
def test_main_skips_checks_when_disabled_or_the_commit_is_unknown(main_build, monkeypatch, how):
    if how == "setting":
        session.write_settings({"update_channel": "main", "update_check": False})
    elif how == "env":
        monkeypatch.setenv("FREEHAND_NO_UPDATE_CHECK", "1")
    elif how == "missing":
        main_build.clear()
    elif how == "fork":
        main_build["url"] = "https://example.org/private/FreeHand.git"
    else:
        main_build["vcs_info"]["commit_id"] = "not-a-commit"
    asked = []
    monkeypatch.setattr(updates.urllib.request, "urlopen", lambda url, timeout: asked.append(url))
    check()
    assert not asked and updates.notice() is None
