"""The header's Git action, worktree conversations, project scripts and putting single files back: all started by
the person, offline, with no model call."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

import pytest

from fakes import FakeResponses, say
from freehand import gitflow, session
from repl_driver import wait_until
from test_server import Client
from test_workbench import create, get, git, post


@pytest.fixture()
def client(tmp_path):
    c = Client(tmp_path / "project")
    session.set_trust(c.hub.cwd, True)
    yield c
    c.close()


def repo(cwd: Path, remote: Path | None = None) -> None:
    git(cwd, "init", "-b", "main")
    git(cwd, "config", "user.name", "Test")
    git(cwd, "config", "user.email", "test@example.invalid")
    git(cwd, "config", "commit.gpgsign", "false")
    (cwd / "a.txt").write_text("one\n")
    git(cwd, "add", ".")
    git(cwd, "commit", "-m", "initial")
    if remote:
        remote.mkdir()
        git(remote, "init", "--bare", "-b", "main")
        git(cwd, "remote", "add", "origin", str(remote))
        git(cwd, "push", "-u", "origin", "main")


def many_branches(cwd: Path, count: int = 205) -> list[str]:
    repo(cwd)
    head = git(cwd, "rev-parse", "HEAD").strip()
    branches = [f"feature/{i:03d}" for i in range(count)]
    subprocess.run(["git", "update-ref", "--stdin"], cwd=cwd,
                   input="".join(f"create refs/heads/{branch} {head}\n" for branch in branches).encode(),
                   capture_output=True, check=True)        # bytes: text mode would send git \r\n on Windows
    git(cwd, "switch", branches[0])
    return [*branches, "main"]


def test_summary_lists_every_local_branch_even_beyond_two_hundred(client):
    branches = many_branches(client.hub.cwd)
    status, summary = get(client, "git-summary", folder=str(client.hub.cwd), pr="0")
    assert status == 200
    assert summary["branch"] == "feature/000"
    assert summary["branches"] == branches


@pytest.mark.parametrize("state, expected", [
    ({"repo": False}, None),
    ({"branch": "", "changes": 1}, None),
    ({"changes": 2, "remote": ""}, "commit"),
    ({"changes": 2, "behind": 1}, "commit"),
    ({"changes": 2, "branch": "main"}, "commit-push"),
    ({"changes": 2, "branch": "feature"}, "commit-push-pr"),
    ({"changes": 2, "branch": "feature", "pr": {"state": "OPEN"}}, "commit-push"),
    ({"behind": 3}, "pull"),
    ({"behind": 3, "ahead": 1}, None),
    ({"ahead": 1, "branch": "main"}, "push"),
    ({"ahead": 1, "branch": "feature"}, "push-pr"),
    ({"branch": "feature", "pr": {"state": "OPEN"}}, "view-pr"),
    ({"branch": "feature"}, "pr"),
    ({"branch": "main"}, None),
])
def test_the_quick_action_follows_the_branch(state, expected):
    base = {"repo": True, "branch": "feature", "changes": 0, "remote": "origin", "upstream": "origin/x",
            "ahead": 0, "behind": 0, "default": "main", "pr": None}
    found = gitflow.quick_action({**base, **state})
    assert found["action"] == expected and found["label"]
    assert expected or found["hint"]


def test_web_addresses_of_remotes():
    assert gitflow.web_url("git@github.com:me/proj.git") == "https://github.com/me/proj"
    assert gitflow.web_url("https://github.com/me/proj.git") == "https://github.com/me/proj"
    assert gitflow.web_url("ssh://git@gitlab.example.com:22/team/proj.git") == "https://gitlab.example.com/team/proj"
    assert gitflow.web_url("/some/local/path") is None


@pytest.mark.parametrize("action, message", [("commit-push", "only for main"), ("create-pr", "only for main"),
                                              ("create-pr", "")])
def test_checkout_changed_before_confirming_a_commit(client, tmp_path, action, message):
    cwd = client.hub.cwd
    repo(cwd, tmp_path / "remote.git")
    sid = create(client)
    (cwd / "b.txt").write_text("two\n")
    shown = get(client, "git-summary", sid)[1]
    # Both local branches push to origin/main. Checking just the destination would accept the wrong one.
    git(cwd, "switch", "-c", "alternative", "--track", "origin/main")
    git(cwd, "config", "push.default", "upstream")
    assert get(client, "git-summary", sid)[1]["push_to"] == shown["push_to"] == "origin/main"
    status, error = post(client, "git", sid, action=action, message=message, confirm=True,
                         expect=shown["push_to"], branch=shown["branch"])
    assert status == 409, error
    assert git(cwd, "rev-parse", "HEAD") == git(cwd, "rev-parse", "main")
    assert git(cwd, "status", "--porcelain").strip() == "?? b.txt"


@pytest.mark.parametrize("action", ["commit-push", "create-pr"])
def test_checkout_changes_after_commit_before_push(client, tmp_path, monkeypatch, action):
    cwd, remote = client.hub.cwd, tmp_path / "remote.git"
    repo(cwd, remote)
    sid = create(client)
    git(cwd, "switch", "-c", "alternative", "--track", "origin/main")
    git(cwd, "config", "push.default", "upstream")
    (cwd / "other.txt").write_text("not confirmed")
    git(cwd, "add", "other.txt")
    git(cwd, "commit", "-m", "other")
    git(cwd, "switch", "main")
    before = git(remote, "rev-parse", "main")
    (cwd / "own.txt").write_text("confirmed")
    commit = gitflow.commit_all

    def switch_after(root, message):
        result = commit(root, message)
        git(root, "switch", "alternative")
        return result

    monkeypatch.setattr(gitflow, "commit_all", switch_after)
    status, error = post(client, "git", sid, action=action, message="intended", confirm=True,
                         expect="origin/main", branch="main")
    assert status == 409 and "local commit was created" in error["error"], error
    assert git(cwd, "log", "-1", "--format=%s", "main").strip() == "intended"
    assert git(remote, "rev-parse", "main") == before


def test_changed_push_target_stops_the_commit_too(client, tmp_path):
    cwd = client.hub.cwd
    repo(cwd, tmp_path / "remote.git")
    sid = create(client)
    (cwd / "b.txt").write_text("two\n")
    status, error = post(client, "git", sid, action="commit-push", message="not yet", confirm=True,
                         expect="other/main")
    assert status == 409, error
    assert git(cwd, "status", "--porcelain").strip() == "?? b.txt"


def test_commit_and_push_from_the_header_and_the_pr_page_without_gh(client, tmp_path, monkeypatch):
    monkeypatch.setattr(gitflow.shutil, "which", lambda name: None if name == "gh" else "/usr/bin/" + name)
    cwd = client.hub.cwd
    repo(cwd, tmp_path / "remote.git")
    git(cwd, "remote", "set-url", "--push", "origin", str(tmp_path / "remote.git"))
    sid = create(client)
    (cwd / "b.txt").write_text("two\n")
    status, s = get(client, "git-summary", sid)
    assert status == 200 and s["branch"] == "main" and s["changes"] == 1 and s["changed"] == ["b.txt"]
    assert s["quick"]["action"] == "commit-push"
    assert post(client, "git", sid, action="commit-push", message="add b")[0] == 400      # a push is confirmed
    status, done = post(client, "git", sid, action="commit-push", message="add b", confirm=True)
    assert status == 200, done
    assert "add b" in git(tmp_path / "remote.git", "log", "--format=%s", "-1")
    git(cwd, "switch", "-c", "feature")
    (cwd / "c.txt").write_text("three\n")
    s = get(client, "git-summary", sid)[1]
    assert s["quick"]["action"] == "commit-push-pr"
    git(cwd, "remote", "set-url", "origin", "git@github.com:me/proj.git")
    git(cwd, "remote", "set-url", "--push", "origin", str(tmp_path / "remote.git"))
    status, pr = post(client, "git", sid, action="create-pr", message="add c", confirm=True)
    assert status == 200, pr
    assert pr["url"] == "https://github.com/me/proj/compare/main...feature?expand=1" and not pr["created"]
    assert "feature" in git(tmp_path / "remote.git", "branch")


def conflict(cwd: Path, how: str) -> None:
    """Leave a.txt in conflict; "delete" has it changed on this side and deleted on the other."""
    if how == "stash":
        (cwd / "a.txt").write_text("theirs\n")
        git(cwd, "stash")
    else:
        git(cwd, "switch", "-c", "other")
        if how == "delete":
            git(cwd, "rm", "a.txt")
        else:
            (cwd / "a.txt").write_text("theirs\n")
        git(cwd, "commit", "-am", "theirs")
        git(cwd, "switch", "main")
    (cwd / "a.txt").write_text("ours\n")
    git(cwd, "commit", "-am", "ours")
    command = ["stash", "pop"] if how == "stash" else ["merge", "other"]
    assert subprocess.run(["git", *command], cwd=cwd, capture_output=True).returncode != 0
    assert git(cwd, "ls-files", "--unmerged")


@pytest.mark.parametrize("how", ["merge", "stash", "delete"])
@pytest.mark.parametrize("action", ["commit-all", "commit-push", "create-pr"])
def test_unresolved_conflicts_are_not_committed_or_pushed(client, tmp_path, how, action):
    cwd, remote = client.hub.cwd, tmp_path / "remote.git"
    repo(cwd, remote)
    conflict(cwd, how)
    (cwd / "b.txt").write_text("new\n")
    before = git(cwd, "rev-parse", "HEAD"), git(cwd, "status", "--porcelain"), git(remote, "rev-parse", "main")
    status, refused = post(client, "git", create(client), action=action, message="mine", confirm=True)
    assert status == 409 and "unresolved conflicts in a.txt." in refused["error"], refused
    assert before == (git(cwd, "rev-parse", "HEAD"), git(cwd, "status", "--porcelain"),
                      git(remote, "rev-parse", "main"))


def test_a_merge_is_committed_and_pushed_once_its_conflicts_are_staged(client, tmp_path):
    cwd, remote = client.hub.cwd, tmp_path / "remote.git"
    repo(cwd, remote)
    conflict(cwd, "merge")
    sid = create(client)
    (cwd / "a.txt").write_text("both\n")
    assert post(client, "git", sid, action="commit-push", message="merged", confirm=True)[0] == 409
    assert post(client, "git", sid, action="stage", paths=["a.txt"])[0] == 200
    status, done = post(client, "git", sid, action="commit-push", message="merged", confirm=True)
    assert status == 200, done
    assert git(remote, "show", "main:a.txt") == "both\n"
    assert len(git(remote, "show", "-s", "--format=%P", "main").split()) == 2       # still a merge commit


def test_a_long_list_of_conflicts_is_cut_and_keeps_unusual_names(tmp_path):
    repo(tmp_path)
    names = [f"说明 {i:02d}.txt" for i in range(12)]
    blob = git(tmp_path, "rev-parse", "HEAD:a.txt").strip()
    subprocess.run(["git", "update-index", "-z", "--index-info"], cwd=tmp_path, check=True,
                   input="".join(f"100644 {blob} {stage}\t{n}\0" for n in names for stage in (2, 3)).encode())
    with pytest.raises(gitflow.WorkbenchError) as error:
        gitflow.commit_all(tmp_path, "mine")
    assert f"in {', '.join(names[:10])} and 2 more." in str(error.value)


def test_a_conversation_in_a_new_worktree_is_listed_under_its_project_and_merges_back(client):
    cwd = client.hub.cwd
    repo(cwd)
    status, data = client.request("/api/sessions", {"cwd": str(cwd), "worktree": {"branch": "fh/task"}})
    assert status == 200, data
    sid = data["id"]
    info = session.info(session.sessions_dir() / sid)
    work = Path(info["cwd"])
    assert info["project"] == str(cwd) and info["worktree"]["branch"] == "fh/task" and work != cwd
    assert git(work, "branch", "--show-current").strip() == "fh/task"
    assert client.hub.controller(sid).agent.cfg.get("project_instructions") is True     # the project is trusted
    status, again = client.request("/api/sessions", {"cwd": str(cwd), "worktree": {"branch": "fh/task"}})
    assert status == 409 and "already exists" in again["error"]
    (work / "a.txt").write_text("from the worktree\n")
    s = get(client, "git-summary", sid)[1]
    assert s["worktree"] and s["main"] == str(cwd.resolve())
    status, refused = post(client, "git", sid, action="merge-back", confirm=True)
    assert status == 409 and "Commit the worktree" in refused["error"]
    git(work, "commit", "-am", "work")
    status, merged = post(client, "git", sid, action="merge-back", confirm=True)
    assert status == 200 and merged["into"] == "main", merged
    assert (cwd / "a.txt").read_text() == "from the worktree\n"
    listed = {**session.info(session.sessions_dir() / sid), "has_messages": True}
    projects = client.hub.projects(None, found=[listed])
    assert [(p["path"], [r["branch"] for r in p["sessions"]]) for p in projects] == [(str(cwd), ["fh/task"])]


def test_a_copy_of_a_worktree_conversation_stays_under_its_project(client):
    cwd = client.hub.cwd
    repo(cwd)
    srv = FakeResponses([[say("Done.")]])
    try:
        session.save_setting("api_base", srv.url)
        status, made = client.request("/api/sessions", {"cwd": str(cwd),
                                                        "worktree": {"branch": "fh/task", "base": "main"}})
        assert status == 200, made
        c = client.hub.controller(made["id"])
        assert client.request(f"/api/sessions/{made['id']}/message", {"text": "hello"})[0] == 200
        wait_until(lambda: srv.requests and not c.busy, what="the first turn")
        source, saved = session.info(c.dir), json.loads((c.dir / "session.json").read_text(encoding="utf-8"))
        for copy in (session.fork(c.dir), c.branch(0)):
            info = session.info(copy)
            assert [info.get(k) for k in ("cwd", "project", "worktree")] == [source["cwd"], str(cwd),
                                                                             source["worktree"]]
        projects = client.hub.projects(None)
        assert [(p["path"], [r["branch"] for r in p["sessions"]]) for p in projects] == [(str(cwd), ["fh/task"] * 3)]
        for damaged in ({"worktree": "fh/task"}, {"project": 1}):           # copied all the same, as a plain session
            session._atomic_write_json(c.dir / "session.json", {**saved, **damaged})
            for copy in (session.fork(c.dir), c.branch(0)):
                assert "worktree" not in session.info(copy)
    finally:
        srv.close()


def test_project_scripts_are_the_persons_and_run_in_a_terminal(client):
    cwd = client.hub.cwd
    status, saved = post(client, "scripts", None, folder=str(cwd),
                         items=[{"name": "Say hi", "command": "printf 'hi-%s\\n' there", "setup": True}])
    assert status == 200 and saved["items"][0]["setup"] is True
    assert post(client, "scripts", None, folder="/")[0] == 404                  # only a project of the sidebar
    assert post(client, "scripts", None, folder=str(cwd), items=[{"name": "x", "command": "a\nb"}])[0] == 400
    sid = create(client)
    assert get(client, "scripts", sid)[1]["items"][0]["name"] == "Say hi"
    assert session.load_settings()["project_scripts"][str(cwd)][0]["command"] == "printf 'hi-%s\\n' there"
    status, term = post(client, "terminal", sid, action="start", command="printf 'hi-%s\\n' there", name="Say hi")
    assert status == 200 and term["name"] == "Say hi"

    def output():
        return get(client, "terminals", sid, id=term["id"])[1]["items"][0]["output"]
    wait_until(lambda: "hi-there" in output(), what="the script's output")
    post(client, "terminal", sid, action="close", id=term["id"])


def test_one_file_is_put_back_and_the_rest_stay(client):
    sid = create(client)
    c = client.hub.controller(sid)
    (c.cwd / "keep.txt").write_text("before")
    (c.cwd / "back.txt").write_text("before")
    commit = c.snaps.checkpoint("turn A")
    (c.cwd / "keep.txt").write_text("after")
    (c.cwd / "back.txt").write_text("after")
    (c.cwd / "new.txt").write_text("made")
    c.report_changes(commit)
    status, done = client.request(f"/api/sessions/{sid}/revert-files", {"paths": ["back.txt", "new.txt"]})
    assert status == 200, done
    assert sorted(f["path"] for f in done["files"]) == ["back.txt", "new.txt"]
    assert (c.cwd / "back.txt").read_text() == "before" and not (c.cwd / "new.txt").exists()
    assert (c.cwd / "keep.txt").read_text() == "after"
    assert any("back.txt" in n for n in c.agent.notes)
    assert [f["path"] for f in client.request(f"/api/sessions/{sid}/changes")[1]["files"]] == ["keep.txt"]


def test_an_unreadable_checkpoint_is_explained_not_dumped(client, monkeypatch):
    from freehand.snapshots import SnapshotError, Snapshots
    sid = create(client)
    c = client.hub.controller(sid)
    c.snaps.checkpoint("turn")

    def broken(*args, **kwargs):
        raise SnapshotError("fatal: bad object 1234")
    monkeypatch.setattr(Snapshots, "diff", broken)
    status, data = client.request(f"/api/sessions/{sid}/changes")
    assert status == 409 and "ControlError" not in data["error"] and "Git panel" in data["error"]
    assert "bad object" in data["detail"]


def test_push_rejects_leading_dash_branch_name(client):
    from freehand.workbench import WorkbenchError
    cwd = client.hub.cwd
    repo(cwd)
    evil = cwd / "evil.sh"
    evil.write_text("#!/bin/sh\ntouch PWNED_BY_GITFLOW_PUSH\n")
    evil.chmod(0o755)
    # Windows cannot store a ref with a path component ending in a dot.
    ref = "refs/heads/--example" if os.name == "nt" else "refs/heads/--receive-pack=./evil.sh"
    git(cwd, "update-ref", ref, "HEAD")
    git(cwd, "symbolic-ref", "HEAD", ref)
    git(cwd, "remote", "add", "origin", ".")

    with pytest.raises(WorkbenchError, match="Invalid branch name"):
        gitflow.push(cwd)
    assert not (cwd / "PWNED_BY_GITFLOW_PUSH").exists()

    sid = create(client)
    status, data = post(client, "git", sid, action="push", upstream="origin", confirm=True)
    assert status == 400 and "Invalid branch name" in data["error"]
    assert not (cwd / "PWNED_BY_GITFLOW_PUSH").exists()


def test_file_revert_refuses_a_directory_before_touching_any_selected_file(client):
    sid = create(client)
    c = client.hub.controller(sid)
    notes = c.cwd / "notes"
    notes.write_text("original")
    commit = c.snaps.checkpoint("remove notes")
    notes.unlink()
    c.report_changes(commit)
    notes.mkdir()
    (notes / "mine.txt").write_text("mine")
    other = c.cwd / "a.txt"
    other.write_text("keep")
    status, data = client.request(f"/api/sessions/{sid}/revert-files", {"paths": ["a.txt", "notes"]})
    assert status == 409 and "notes" in data["error"]
    assert other.read_text() == "keep" and (notes / "mine.txt").read_text() == "mine"
    assert not c.agent.notes


def test_file_revert_recovery_is_bound_to_the_selection_and_preserves_new_edits(client):
    sid = create(client)
    c = client.hub.controller(sid)
    base = f"/api/sessions/{sid}"
    a, b = c.cwd / "a.txt", c.cwd / "b.txt"
    a.write_text("original")
    commit = c.snaps.checkpoint("edit files")
    a.write_text("agent")
    c.report_changes(commit)
    a.write_text("manual")
    b.write_text("personal")
    first = client.request(base + "/revert-files", {"paths": [a.name]})[1]["recovery"]
    second = client.request(base + "/revert-files", {"paths": [b.name]})[1]["recovery"]
    assert a.read_text() == "original" and not b.exists()
    assert client.request(base + "/put-back", {"recovery": first})[0] == 200
    assert a.read_text() == "manual" and not b.exists()
    assert client.request(base + "/put-back", {"recovery": first})[0] == 409
    b.write_text("newer")
    assert client.request(base + "/put-back", {"recovery": second})[0] == 409
    assert b.read_text() == "newer"


def test_file_revert_refuses_a_stale_confirmation(client):
    sid = create(client)
    c = client.hub.controller(sid)
    base = f"/api/sessions/{sid}"
    path = c.cwd / "notes.txt"
    commit = c.snaps.checkpoint("add notes")
    path.write_text("shown")
    c.report_changes(commit)
    preview = client.request(base + "/changes")[1]
    body = {"paths": [path.name], "commit": preview["commit"], "to": preview["to"]}
    path.write_text("newer")
    assert client.request(base + "/revert-files", body)[0] == 409
    assert path.read_text() == "newer"
    path.write_text("shown")
    c.snaps.checkpoint("new turn")
    assert client.request(base + "/revert-files", body)[0] == 409
    assert path.read_text() == "shown"


def test_file_recovery_never_replaces_a_new_directory(client):
    sid = create(client)
    c = client.hub.controller(sid)
    base = f"/api/sessions/{sid}"
    path = c.cwd / "notes"
    commit = c.snaps.checkpoint("add notes")
    path.write_text("new")
    c.report_changes(commit)
    recovery = client.request(base + "/revert-files", {"paths": [path.name]})[1]["recovery"]
    path.mkdir()
    (path / "mine.txt").write_text("keep")
    assert client.request(base + "/put-back", {"recovery": recovery})[0] == 409
    assert (path / "mine.txt").read_text() == "keep"


@pytest.mark.parametrize("push_default, into", [(None, "feature"), ("upstream", "main")])
def test_a_branch_started_from_origin_main_is_not_pushed_onto_main(tmp_path, push_default, into):
    work, remote = tmp_path / "work", tmp_path / "remote.git"
    work.mkdir()
    repo(work, remote)
    git(work, "switch", "-c", "feature", "--track", "origin/main")
    if push_default:
        git(work, "config", "push.default", push_default)
    (work / "a.txt").write_text("two\n")
    git(work, "commit", "-am", "feature work")
    shown = gitflow.summary(work, pr=False)["push_to"]
    assert shown == f"origin/{into}"
    gitflow.push(work, expect=shown)
    assert git(remote, "log", "-1", "--format=%s", into).strip() == "feature work"
    assert git(work, "rev-parse", "--abbrev-ref", "@{upstream}").strip() == f"origin/{into}"
    if into == "feature":
        assert git(remote, "log", "-1", "--format=%s", "main").strip() == "initial"


def test_file_revert_can_be_put_back_after_idle_eviction(client, monkeypatch):
    from freehand import server

    monkeypatch.setattr(server, "MAX_IDLE_CONTROLLERS", 1)
    sid = create(client)
    c = client.hub.controller(sid)
    base = f"/api/sessions/{sid}"
    path = c.cwd / "a.txt"
    path.write_text("original")
    commit = c.snaps.checkpoint("edit")
    path.write_text("changed")
    c.report_changes(commit)
    recovery = client.request(base + "/revert-files", {"paths": [path.name]})[1]["recovery"]
    assert path.read_text() == "original"
    other = create(client)
    client.hub.controller(other)
    assert c.closed and sid not in client.hub.controllers
    assert len(client.hub.controllers) == 1
    assert client.request(f"/api/sessions/{other}/put-back", {"recovery": recovery})[0] == 409
    assert client.request(base + "/put-back", {"recovery": recovery})[0] == 200
    assert path.read_text() == "changed"
    client.hub.controller(other)
    assert client.request(base + "/put-back", {"recovery": recovery})[0] == 409
