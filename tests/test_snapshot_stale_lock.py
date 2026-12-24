"""Stale index.lock files in the snapshot repository are cleaned up and do not permanently disable /undo."""
from __future__ import annotations

import subprocess
import threading
from pathlib import Path

import pytest

from freehand import snapshots
from freehand.snapshots import SnapshotError, Snapshots


def _setup(tmp_path: Path) -> tuple[Path, Snapshots]:
    work = tmp_path / "work"
    sess = tmp_path / "session"
    work.mkdir()
    sess.mkdir()
    (work / "a.txt").write_text("v1\n")
    return work, Snapshots(sess, work)


def test_stale_index_lock_is_cleaned_before_checkpoint(tmp_path):
    work, snaps = _setup(tmp_path)
    assert snaps.checkpoint("first")

    (snaps.git_dir / "index.lock").write_text("")
    other_ref_lock = snaps.git_dir / "refs" / "heads" / "gc-other.lock"
    other_ref_lock.parent.mkdir(parents=True, exist_ok=True)
    other_ref_lock.write_text("")

    (work / "a.txt").write_text("v2\n")
    commit = snaps.checkpoint("second")
    assert commit and snaps.disabled is None
    assert not (snaps.git_dir / "index.lock").exists()
    assert other_ref_lock.exists()

    (work / "a.txt").write_text("v3\n")
    snaps.undo()
    assert (work / "a.txt").read_text() == "v2\n"


def test_index_lock_is_not_removed_when_flock_is_not_held(tmp_path, monkeypatch):
    fcntl = pytest.importorskip("fcntl")

    _, snaps = _setup(tmp_path)
    assert snaps.checkpoint("first")
    lock = snaps.git_dir / "index.lock"
    lock.write_text("")

    def fail_flock(*args, **kwargs):
        raise OSError("locking unavailable")

    monkeypatch.setattr(fcntl, "flock", fail_flock)
    with snaps._locked():
        assert lock.exists()
    assert lock.exists()


def test_stale_index_lock_is_cleaned_before_diff_and_undo(tmp_path):
    work, snaps = _setup(tmp_path)
    commit = snaps.checkpoint("first")
    assert commit

    (work / "a.txt").write_text("v2\n")
    (snaps.git_dir / "index.lock").write_text("")

    diff = snaps.diff(commit)
    assert [f["path"] for f in diff["files"]] == ["a.txt"]
    assert not (snaps.git_dir / "index.lock").exists()

    (snaps.git_dir / "index.lock").write_text("")
    snaps.undo()
    assert (work / "a.txt").read_text() == "v1\n"
    assert not (snaps.git_dir / "index.lock").exists()


def test_timeout_cleans_up_lock_and_recovers_on_next_checkpoint(tmp_path, monkeypatch):
    work, snaps = _setup(tmp_path)
    assert snaps.checkpoint("initial")

    real_run = subprocess.run
    timed_out = {"done": False}

    def flaky_run(cmd, *args, **kwargs):
        if not timed_out["done"] and "add" in cmd:
            timed_out["done"] = True
            (snaps.git_dir / "index.lock").write_text("")
            raise subprocess.TimeoutExpired(cmd, snapshots.TIMEOUT_S)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(snapshots.subprocess, "run", flaky_run)
    (work / "a.txt").write_text("v2\n")
    assert snaps.checkpoint("timed out") is None
    assert snaps.disabled and "until the next checkpoint succeeds" in snaps.disabled
    assert not (snaps.git_dir / "index.lock").exists()

    (work / "a.txt").write_text("v3\n")
    commit = snaps.checkpoint("recovered")
    assert commit and snaps.disabled is None

    (work / "a.txt").write_text("v4\n")
    snaps.undo()
    assert (work / "a.txt").read_text() == "v3\n"


def test_repeated_timeouts_disable_snapshots_permanently(tmp_path, monkeypatch):
    _, snaps = _setup(tmp_path)
    assert snaps.checkpoint("initial")

    calls = {"count": 0}
    real_run = subprocess.run

    def always_timeout(cmd, *args, **kwargs):
        if "add" in cmd:
            calls["count"] += 1
            raise subprocess.TimeoutExpired(cmd, snapshots.TIMEOUT_S)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(snapshots.subprocess, "run", always_timeout)
    assert snaps.checkpoint("slow 1") is None
    assert snaps.disabled and "until the next checkpoint succeeds" in snaps.disabled
    assert snaps.checkpoint("slow 2") is None
    assert snaps.disabled and "for this session" in snaps.disabled
    assert calls["count"] == 2
    assert snaps.checkpoint("slow 3") is None
    assert calls["count"] == 2


def test_transient_error_clears_disabled_once_resolved(tmp_path, monkeypatch):
    _, snaps = _setup(tmp_path)
    real_commit = snaps._commit
    fail_once = {"fail": True}

    def flaky_commit(message: str) -> str:
        if fail_once["fail"]:
            fail_once["fail"] = False
            raise SnapshotError("temporary failure")
        return real_commit(message)

    monkeypatch.setattr(snaps, "_commit", flaky_commit)
    assert snaps.checkpoint("first") is None
    assert snaps.disabled and "until the next checkpoint succeeds" in snaps.disabled

    commit = snaps.checkpoint("second")
    assert commit and snaps.disabled is None

    home_snaps = Snapshots(tmp_path / "home-sess", Path.home())
    assert home_snaps.disabled and home_snaps.checkpoint("nope") is None
    assert home_snaps.disabled is not None


def test_a_blocked_stat_cannot_hold_bash_or_publish_a_late_checkpoint(tmp_path, monkeypatch):
    from fakes import FakeResponses, call, say
    from freehand import control, session

    work = tmp_path / "project"
    work.mkdir()
    slow = work / "slow.txt"
    entered, release = threading.Event(), threading.Event()
    stat = Path.stat
    readers = []

    def blocked(path, *args, **kwargs):
        if path == slow:
            readers.append(threading.current_thread())
            entered.set()
            release.wait(15)
        return stat(path, *args, **kwargs)

    srv = FakeResponses([[call("bash", 1, command="echo changed > made.txt")], [say("Done.")]])
    try:
        session.save_setting("api_base", srv.url)
        c = control.Controller(session.create(work, interactive=True), work)
        assert c.snaps.checkpoint("initial")
        before = c.snaps.entries()
        slow.write_text("original")
        with monkeypatch.context() as patch:
            patch.setattr(snapshots, "TIMEOUT_S", 2)
            patch.setattr(Path, "stat", blocked)
            c.send("make a file")
            assert entered.wait(5)
            c.worker.join(6)
            assert not c.busy and (work / "made.txt").exists()
            assert c.state()["undo_off"] and c.messages()[-1]["commit"] is None
            assert c.snaps.entries() == before
    finally:
        release.set()
        srv.close()
    for reader in readers:
        reader.join(5)
        assert not reader.is_alive()
    assert c.snaps.checkpoint("recovered")
    assert [e["label"] for e in c.snaps.entries()] == ["initial", "recovered"]
    assert c.snaps.disabled is None


def test_checkpoint_times_out_waiting_for_another_session_without_clearing_its_lock(tmp_path, monkeypatch):
    from freehand.runtime import osutil

    if not osutil.can_lock():
        pytest.skip("needs file locks")
    _, snaps = _setup(tmp_path)
    assert snaps.checkpoint("initial")
    with open(snaps.git_dir / "freehand.lock", "a+") as held:
        osutil.lock(held)
        index_lock = snaps.git_dir / "index.lock"
        index_lock.touch()
        monkeypatch.setattr(snapshots, "TIMEOUT_S", 0.2)
        worker = threading.Thread(target=snaps.checkpoint, args=("blocked",), daemon=True)
        worker.start()
        worker.join(2)
        assert not worker.is_alive() and snaps.disabled
        assert index_lock.exists()
    assert len(snaps.entries()) == 1


def test_git_commands_share_one_checkpoint_budget(tmp_path, monkeypatch):
    from types import SimpleNamespace

    _, snaps = _setup(tmp_path)
    assert snaps.checkpoint("initial")
    clock = SimpleNamespace(now=0, time=snapshots.time.time)
    clock.monotonic = lambda: clock.now
    monkeypatch.setattr(snapshots, "time", clock)
    run = subprocess.run
    budgets = []

    def timed_run(cmd, **kwargs):
        budgets.append(kwargs["timeout"])
        clock.now += 8
        return run(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", timed_run)
    assert snaps.checkpoint("over budget") is None
    assert budgets == [30, 22, 14, 6]
    assert [entry["label"] for entry in snaps.entries()] == ["initial"]
