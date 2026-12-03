"""Per-turn snapshots and /undo."""
from __future__ import annotations

import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from fakes import FakeResponses, call, developer_texts, say
from repl_driver import Driver, wait_until
from freehand import session
from freehand.snapshots import SnapshotError, Snapshots


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout


def test_undo_restores_modified_deleted_and_removes_added_files(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "a.txt").write_text("a1")
    (work / "b.txt").write_text("b1")
    snaps = Snapshots(tmp_path / "session", work)
    (tmp_path / "session").mkdir()
    assert snaps.checkpoint("edit things")
    (work / "a.txt").write_text("a2")
    (work / "b.txt").unlink()
    (work / "new" / "deep").mkdir(parents=True)
    (work / "new" / "deep" / "c.txt").write_text("c")
    assert sorted(snaps.changes_since(snaps.entries()[-1]["commit"])) == [
        ("A", "new/deep/c.txt"), ("D", "b.txt"), ("M", "a.txt")]
    last, done = snaps.undo()
    assert last["label"] == "edit things" and len(done) == 3
    assert (work / "a.txt").read_text() == "a1" and (work / "b.txt").read_text() == "b1"
    assert not (work / "new").exists() and snaps.entries() == []


def test_a_diff_names_a_file_with_chinese_in_its_name_as_it_is(tmp_path):
    work = tmp_path / "work"
    (work / "docs").mkdir(parents=True)
    (tmp_path / "session").mkdir()
    snaps = Snapshots(tmp_path / "session", work)
    assert snaps.checkpoint("write docs")
    (work / "docs" / "说明.md").write_text("这个文件\n")
    d = snaps.diff(snaps.entries()[-1]["commit"])
    assert [f["path"] for f in d["files"]] == ["docs/说明.md"]
    assert "b/docs/说明.md" in d["patch"] and "\\350" not in d["patch"]      # git quotes it as "\350\257…" else


def test_snapshots_never_touch_the_projects_own_repository(tmp_path):
    work = tmp_path / "repo"
    work.mkdir()
    git(work, "init", "-q")
    (work / ".gitignore").write_text("build/\n")
    (work / "a.txt").write_text("a1")
    git(work, "add", "-A")
    git(work, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    (work / "staged.txt").write_text("s")
    git(work, "add", "staged.txt")
    head, status = git(work, "rev-parse", "HEAD"), git(work, "status", "--porcelain")
    (tmp_path / "session").mkdir()
    snaps = Snapshots(tmp_path / "session", work)
    snaps.checkpoint("turn 1")
    (work / "build").mkdir()
    (work / "build" / "out.bin").write_text("ignored output")
    (work / "a.txt").write_text("a2")
    snaps.undo()
    assert (work / "a.txt").read_text() == "a1"
    assert (work / "build" / "out.bin").read_text() == "ignored output"        # ignored: not snapshotted, not undone
    assert git(work, "rev-parse", "HEAD") == head and git(work, "status", "--porcelain") == status


def test_two_undos_go_back_two_turns(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (tmp_path / "session").mkdir()
    snaps = Snapshots(tmp_path / "session", work)
    (work / "f.txt").write_text("v1")
    snaps.checkpoint("one")
    (work / "f.txt").write_text("v2")
    snaps.checkpoint("two")
    (work / "f.txt").write_text("v3")
    snaps.undo()
    assert (work / "f.txt").read_text() == "v2"
    snaps.undo()
    assert (work / "f.txt").read_text() == "v1"
    assert snaps.undo() is None


def test_undo_is_off_in_the_home_directory(tmp_path):
    snaps = Snapshots(tmp_path, Path.home())
    assert snaps.disabled and snaps.checkpoint("x") is None


def test_undo_command_in_the_repl_restores_files_and_tells_the_model(tmp_path):
    work = tmp_path / "project"
    work.mkdir()
    (work / "keep.txt").write_text("original")
    srv = FakeResponses([[call("bash", 1, command="echo changed > keep.txt && echo new > added.txt")], [say("Done.")],
                         [say("Understood.")]])
    try:
        session.save_setting("api_base", srv.url)
        drv = Driver(session.create(work, interactive=True), work)
        drv.turn("change the files")
        assert (work / "keep.txt").read_text() == "changed\n"
        drv.send("/undo\r")
        wait_until(lambda: "Restore the files" in drv.out, what="the undo question")
        time.sleep(0.3)
        drv.send("\x1b[B\r")                                 # the picker starts on "No, keep them": down, Enter
        wait_until(lambda: "Undone: 2 files restored" in drv.out, what="the undo")
        drv.turn("what now?")
        drv.quit()
    finally:
        srv.close()
    assert (work / "keep.txt").read_text() == "original" and not (work / "added.txt").exists()
    assert re.search(r"remove \(added\) +added\.txt", drv.out) and re.search(r"restore +keep\.txt", drv.out)
    notes = developer_texts(srv.requests[2]["input"])
    assert any("the user undid the file changes" in t and "keep.txt" in t for t in notes)


def test_large_files_and_what_can_be_made_again_are_left_out_and_stay_out(tmp_path, monkeypatch):
    from freehand import snapshots
    monkeypatch.setattr(snapshots, "MAX_FILE_BYTES", 1000)
    work = tmp_path / "work"
    (work / "node_modules" / "x").mkdir(parents=True)
    (work / "node_modules" / "x" / "index.js").write_text("module")
    (work / "data [1].bin").write_bytes(b"x" * 5000)                    # a name with glob characters in it
    (work / "code.py").write_text("print(1)")
    (tmp_path / "session").mkdir()
    snaps = Snapshots(tmp_path / "session", work)
    commit = snaps.checkpoint("first")
    tracked = subprocess.run(["git", f"--git-dir={snaps.git_dir}", "ls-tree", "-r",
                              "--name-only", commit], capture_output=True, text=True).stdout.split()
    assert tracked == ["code.py"]
    (work / "data [1].bin").write_bytes(b"small now")                    # shrunk: still not a "new" file to undo
    (work / "code.py").write_text("print(2)")
    assert snaps.changes_since(commit) == [("M", "code.py")]
    snaps.undo()
    assert (work / "data [1].bin").read_bytes() == b"small now" and (work / "code.py").read_text() == "print(1)"


def test_the_first_model_call_does_not_wait_for_the_snapshot_but_commands_do(tmp_path, monkeypatch):
    from freehand import control, snapshots
    real = snapshots.Snapshots.checkpoint
    taken = {}

    def slow(self, label):
        time.sleep(1.0)
        commit = real(self, label)
        taken["at"] = time.time()
        return commit
    monkeypatch.setattr(snapshots.Snapshots, "checkpoint", slow)
    srv = FakeResponses([[call("bash", 1, command="echo new > made.txt")], [say("made")]])
    asked = []
    work = tmp_path / "project"
    work.mkdir()
    try:
        session.save_setting("api_base", srv.url)
        d = session.create(work, interactive=True)
        c = control.Controller(d, work)
        c.agent.observer = lambda kind, data: asked.append((kind, time.time())) if kind == "model_call" else None
        c.send("make a file")
        wait_until(lambda: not c.busy, what="the turn")
    finally:
        srv.close()
    first_call = asked[0][1]
    assert first_call < taken["at"]                                       # the model was asked while it was taken
    assert (work / "made.txt").exists()
    assert c.undo()["files"] == [{"status": "A", "path": "made.txt"}]    # and the command came after it
    assert not (work / "made.txt").exists()


def objects_in(git_dir: Path) -> int:
    return sum(1 for p in (git_dir / "objects").rglob("*") if p.is_file() and len(p.parent.name) == 2)


def test_sessions_in_one_folder_share_one_store_and_a_repository_lends_its_objects(tmp_path):
    work = tmp_path / "repo"
    work.mkdir()
    git(work, "init", "-q")
    for k in range(20):
        (work / f"f{k}.py").write_text(f"print({k})\n" * 50)
    git(work, "add", "-A")
    git(work, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init")
    project_objects = objects_in(work / ".git")
    (work / "f0.py").write_text("changed\n")                            # not committed: this one is stored
    status = git(work, "status", "--porcelain")
    one, two = tmp_path / "s1", tmp_path / "s2"
    one.mkdir(), two.mkdir()
    a, b = Snapshots(one, work), Snapshots(two, work)
    assert a.git_dir == b.git_dir and not (one / "snapshots.git").exists()
    assert a.checkpoint("first")
    assert (a.git_dir / "objects" / "info" / "alternates").read_text().strip() == str((work / ".git" / "objects").resolve())
    stored = objects_in(a.git_dir)
    assert stored <= 4                                                  # the changed file, a tree, a commit: no copies
    assert b.checkpoint("second session")
    assert objects_in(a.git_dir) <= stored + 1                           # only its commit
    assert objects_in(work / ".git") == project_objects                  # nothing written to the project
    (work / "f1.py").write_text("broken\n")
    b.undo()
    assert git(work, "status", "--porcelain") == status                  # the project's index is untouched
    assert (work / "f1.py").read_text() == "print(1)\n" * 50 and (work / "f0.py").read_text() == "changed\n"
    assert [e["label"] for e in a.entries()] == ["first"]                # each session keeps its own checkpoints


def test_a_session_from_before_the_shared_store_keeps_its_own(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "a.txt").write_text("a1")
    old = tmp_path / "old"
    (old / "snapshots.git").mkdir(parents=True)
    git(tmp_path, f"--git-dir={old / 'snapshots.git'}", "init", "-q")
    snaps = Snapshots(old, work)
    assert snaps.git_dir == old / "snapshots.git"
    assert snaps.checkpoint("old style")
    (work / "a.txt").write_text("a2")
    snaps.undo()
    assert (work / "a.txt").read_text() == "a1"


def _make_git_repo(path: Path, message: str = "init") -> str:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q")
    (path / "tracked.txt").write_text("v1\n")
    git(path, "add", "-A")
    git(path, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "commit", "-qm", message)
    return git(path, "rev-parse", "HEAD").strip()


def _finish_turn(snaps: Snapshots, commit: str) -> None:
    snaps.finish(commit, snaps.diff(commit, max_chars=0)["to"])


def test_undo_refuses_when_restore_would_remove_nested_git_repository(tmp_path):
    work, sess = tmp_path / "work", tmp_path / "session"
    work.mkdir()
    sess.mkdir()
    (work / "outer.txt").write_text("outer v1\n")
    _make_git_repo(work / "inner")
    snaps = Snapshots(sess, work)
    commit = snaps.checkpoint("turn 1")
    assert commit

    (work / "outer.txt").write_text("outer v2\n")
    (work / "inner" / "tracked.txt").write_text("v2\n")
    git(work / "inner", "add", "-A")
    git(work / "inner", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
        "commit", "-qm", "inner v2")
    head_v2 = git(work / "inner", "rev-parse", "HEAD").strip()
    (work / "inner" / "draft.txt").write_text("untracked\n")
    _finish_turn(snaps, commit)

    with pytest.raises(SnapshotError, match=r"inner"):
        snaps.undo(require_end=True)
    assert (work / "outer.txt").read_text() == "outer v2\n"
    assert (work / "inner" / ".git" / "HEAD").exists()
    assert git(work / "inner", "rev-parse", "HEAD").strip() == head_v2
    assert (work / "inner" / "tracked.txt").read_text() == "v2\n"
    assert (work / "inner" / "draft.txt").read_text() == "untracked\n"
    assert [e["commit"] for e in snaps.entries()] == [commit]

    with pytest.raises(SnapshotError, match=r"inner"):
        snaps.preview_restore_to(commit)
    with pytest.raises(SnapshotError, match=r"inner"):
        snaps.restore_paths(commit, ["outer.txt", "inner"])
    assert (work / "outer.txt").read_text() == "outer v2\n"

    # Selecting only the ordinary file still works and leaves the nested repository intact.
    assert snaps.restore_paths(commit, ["outer.txt"]) == [("M", "outer.txt")]
    assert (work / "outer.txt").read_text() == "outer v1\n"
    assert git(work / "inner", "rev-parse", "HEAD").strip() == head_v2
    assert (work / "inner" / "draft.txt").read_text() == "untracked\n"


def test_undo_succeeds_for_ordinary_files_alongside_nested_git_repository(tmp_path):
    work, sess = tmp_path / "work", tmp_path / "session"
    work.mkdir()
    sess.mkdir()
    (work / "outer.txt").write_text("outer v1\n")
    head_v1 = _make_git_repo(work / "inner")
    snaps = Snapshots(sess, work)
    commit = snaps.checkpoint("turn 1")
    assert commit

    (work / "outer.txt").write_text("outer v2\n")
    (work / "inner" / "draft.txt").write_text("untracked\n")
    _finish_turn(snaps, commit)

    _, done = snaps.undo(require_end=True)
    assert done == [("M", "outer.txt")]
    assert (work / "outer.txt").read_text() == "outer v1\n"
    assert (work / "inner" / ".git" / "HEAD").exists()
    assert git(work / "inner", "rev-parse", "HEAD").strip() == head_v1
    assert (work / "inner" / "tracked.txt").read_text() == "v1\n"
    assert (work / "inner" / "draft.txt").read_text() == "untracked\n"
    assert snaps.entries() == []


def test_undo_blocks_added_deleted_worktree_and_buried_nested_repositories(tmp_path):
    # 1. Nested repository added during the turn.
    work1, sess1 = tmp_path / "w1", tmp_path / "s1"
    work1.mkdir()
    sess1.mkdir()
    (work1 / "outer.txt").write_text("v1\n")
    snaps1 = Snapshots(sess1, work1)
    c1 = snaps1.checkpoint("add repo")
    assert c1
    (work1 / "outer.txt").write_text("v2\n")
    _make_git_repo(work1 / "new_repo")
    _finish_turn(snaps1, c1)
    with pytest.raises(SnapshotError, match=r"new_repo"):
        snaps1.undo(require_end=True)
    assert (work1 / "outer.txt").read_text() == "v2\n"
    assert (work1 / "new_repo" / ".git" / "HEAD").exists()
    assert len(snaps1.entries()) == 1

    # 2. Ordinary file replaced by a directory tree containing a nested repository.
    work2, sess2 = tmp_path / "w2", tmp_path / "s2"
    work2.mkdir()
    sess2.mkdir()
    (work2 / "foo").write_text("file\n")
    snaps2 = Snapshots(sess2, work2)
    c2 = snaps2.checkpoint("replace file")
    assert c2
    (work2 / "foo").unlink()
    _make_git_repo(work2 / "foo" / "deep" / "inner")
    _finish_turn(snaps2, c2)
    with pytest.raises(SnapshotError, match=r"foo/deep/inner"):
        snaps2.undo(require_end=True)
    assert (work2 / "foo" / "deep" / "inner" / ".git" / "HEAD").exists()
    assert len(snaps2.entries()) == 1

    # 3. Linked git worktree (.git is a file rather than a directory) advanced during the turn.
    main_repo = tmp_path / "main_repo"
    _make_git_repo(main_repo)
    work3, sess3 = tmp_path / "w3", tmp_path / "s3"
    work3.mkdir()
    sess3.mkdir()
    git(main_repo, "worktree", "add", "-q", "-b", "wt", str(work3 / "wt_inner"))
    assert (work3 / "wt_inner" / ".git").is_file()
    snaps3 = Snapshots(sess3, work3)
    c3 = snaps3.checkpoint("worktree")
    assert c3
    (work3 / "wt_inner" / "tracked.txt").write_text("v2\n")
    git(work3 / "wt_inner", "add", "-A")
    git(work3 / "wt_inner", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
        "commit", "-qm", "wt v2")
    _finish_turn(snaps3, c3)
    with pytest.raises(SnapshotError, match=r"wt_inner"):
        snaps3.undo(require_end=True)
    assert (work3 / "wt_inner" / ".git").is_file()
    assert (work3 / "wt_inner" / "tracked.txt").read_text() == "v2\n"
    assert len(snaps3.entries()) == 1

    # 4. Nested repository deleted during the turn (gitlink in checkpoint cannot be reconstructed).
    work4, sess4 = tmp_path / "w4", tmp_path / "s4"
    work4.mkdir()
    sess4.mkdir()
    _make_git_repo(work4 / "inner")
    snaps4 = Snapshots(sess4, work4)
    c4 = snaps4.checkpoint("delete repo")
    assert c4
    shutil.rmtree(work4 / "inner")
    _finish_turn(snaps4, c4)
    with pytest.raises(SnapshotError, match=r"inner"):
        snaps4.undo(require_end=True)
    assert not (work4 / "inner").exists()
    assert len(snaps4.entries()) == 1
