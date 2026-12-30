"""What a snapshot borrows from the project's repository, the project's own `git gc` may delete."""
from __future__ import annotations

import subprocess
import time

import pytest

from freehand import session, snapshot_gc, snapshots
from freehand.snapshots import SnapshotError, Snapshots


def git(store, *args):
    subprocess.run([*snapshots.GIT, "-c", "core.autocrlf=false", *snapshots.IDENTITY, *args], cwd=store.workdir,
                   check=True, capture_output=True)


def prune(store):
    git(store, "reflog", "expire", "--expire=now", "--expire-unreachable=now", "--all")
    git(store, "gc", "-q", "--prune=now")


@pytest.fixture
def store(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    store = Snapshots(session.create(work, interactive=True), work)
    git(store, "init", "-q")
    (work / "code.py").write_bytes(b"committed\n")
    git(store, "add", ".")
    git(store, "commit", "-qm", "first")
    return store


def stage_and_unstage(store):
    notes = store.workdir / "notes.txt"
    notes.write_bytes(b"my own notes\n")
    git(store, "add", "notes.txt")
    git(store, "reset", "-q")
    return notes


def turn(store, **files):
    start = store.checkpoint("turn")
    assert start, store.disabled
    for name, text in files.items():
        (store.workdir / name.replace("_", ".")).write_bytes(text)
    store.finish(start, store.diff(start)["to"])
    return start


def marks(store):
    return list((store.git_dir / "objects" / "pack").glob("*.keep"))


def maintain(store, monkeypatch, days=2):
    with monkeypatch.context() as age:
        future = time.time() + days * 86400
        age.setattr(time, "time", lambda: future)
        report = snapshot_gc.maintain(store.git_dir)
    assert not any("skipped" in action for action in report), report


def test_undo_restores_a_file_the_project_staged_and_then_pruned(store):
    notes = stage_and_unstage(store)
    turn(store)
    prune(store)
    start = store.checkpoint("turn")
    assert start, store.disabled
    notes.write_bytes(b"agent\n")
    (store.workdir / "new.txt").write_bytes(b"agent\n")
    # Generating a patch would read the missing blob before undo gets a chance to restore it.
    store.finish(start, store._commit("now"))
    assert store.undo(require_end=True)[1] == [("A", "new.txt"), ("M", "notes.txt")]
    assert notes.read_bytes() == b"my own notes\n" and not (store.workdir / "new.txt").exists()


def test_maintenance_does_not_give_up_a_copy_the_project_has_too(store, monkeypatch):
    notes = store.workdir / "notes.txt"
    notes.write_bytes(b"my own notes\n")
    turn(store, notes_txt=b"agent\n")
    stage_and_unstage(store)                         # only after the snapshot stored it itself
    maintain(store, monkeypatch)
    maintain(store, monkeypatch)
    assert len(marks(store)) == 1
    prune(store)
    assert store._git("show", store.entries()[0]["commit"] + ":notes.txt") == "my own notes\n"


def test_maintenance_skips_gc_when_reading_a_pack_index_times_out(store, monkeypatch):
    stage_and_unstage(store)
    turn(store)
    kept = marks(store)
    assert kept
    run = subprocess.run

    def slow_index(command, *args, **kwargs):
        if "show-index" in command:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        assert "gc" not in command
        return run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", slow_index)
    report = snapshot_gc.maintain(store.git_dir)
    assert any("skipped snapshot maintenance" in action and "timed out" in action for action in report)
    assert marks(store) == kept


def test_a_kept_copy_goes_with_its_last_checkpoint(store, monkeypatch):
    stage_and_unstage(store)
    start = turn(store)
    assert len(marks(store)) == 1
    assert store.drop(start)
    maintain(store, monkeypatch)
    assert not marks(store)


def test_committed_files_stay_borrowed(store):
    turn(store)
    (store.workdir / "code.py").write_bytes(b"next commit\n")
    git(store, "commit", "-qam", "second")
    turn(store, code_py=b"agent\n")
    assert not marks(store)


@pytest.mark.parametrize("restore", ["undo", "rewind", "force", "files", "legacy"])
def test_nothing_changes_when_the_saved_content_is_gone(store, restore):
    (store.workdir / "mine.txt").write_bytes(b"mine\n")
    start = turn(store, code_py=b"agent\n", new_txt=b"agent\n")
    entries = store.entries()
    git(store, "commit", "-qam", "first", "--amend")     # code.py as it was is now in no commit
    prune(store)
    calls = {"undo": lambda: store.undo(require_end=True), "rewind": lambda: store.restore_to(start),
             "force": lambda: store.undo(require_end=True, force=True),
             "files": lambda: store.restore_paths(start, ["code.py", "new.txt"]),
             "legacy": lambda: store.restore(start)}
    with pytest.raises(SnapshotError, match="code.py: the saved content is gone.*No files were changed"):
        calls[restore]()
    assert (store.workdir / "code.py").read_bytes() == b"agent\n"
    assert (store.workdir / "new.txt").read_bytes() == b"agent\n"
    assert store.entries() == entries
