"""Move to project…: a conversation, or every conversation of a project, re-homed in another folder."""
from __future__ import annotations

import json
import subprocess

from fakes import FakeResponses, say
from freehand import control, session, snapshots
from repl_driver import wait_until
from test_server import Client


def _read(sid: str, name: str) -> dict:
    return json.loads((session.sessions_dir() / sid / name).read_text(encoding="utf-8"))


def _listed(client: Client) -> dict:
    """The sidebar as the page sees it: each project's path with the ids its sessions list."""
    return {p["path"]: [s["id"] for s in p["sessions"]] for p in client.request("/api/state")[1]["projects"]}


def _new_session(client: Client, folder) -> str:
    session.set_trust(folder, True)
    return client.request("/api/sessions", {"cwd": str(folder)})[1]["id"]


def _seen(sid: str) -> None:
    """A session the sidebar lists: one the person has sent a message in."""
    (session.sessions_dir() / sid / "messages.json").write_text(json.dumps([{"time": 1000.0}]), encoding="utf-8")


def test_a_session_moves_to_another_project(tmp_path, isolated_home):
    src, dst = tmp_path / "a", tmp_path / "b"
    src.mkdir()
    dst.mkdir()
    client = Client(tmp_path)
    try:
        sid = _new_session(client, src)
        _seen(sid)
        assert client.request(f"/api/sessions/{sid}/move", {"path": str(dst)})[0] == 200
        info = _read(sid, "session.json")
        assert info["cwd"] == str(dst) and info["project"] == str(dst)
        assert _read(sid, "config.json")["workdir"] == str(dst)   # where the model's bash works from now on
        listed = _listed(client)
        assert listed[str(dst)] == [sid] and str(src) not in listed
        assert client.request(f"/api/sessions/{sid}/move", {"path": str(src)})[0] == 200   # back again
        assert _read(sid, "session.json")["cwd"] == str(src)
    finally:
        client.close()


def test_move_needs_a_folder_and_a_session(tmp_path, isolated_home):
    src = tmp_path / "a"
    src.mkdir()
    client = Client(tmp_path)
    try:
        sid = _new_session(client, src)
        assert client.request(f"/api/sessions/{sid}/move", {})[0] == 400            # no folder asked for
        status, data = client.request(f"/api/sessions/{sid}/move", {"path": str(tmp_path / "nope")})
        assert status == 400 and "does not exist" in data["error"]
        note = tmp_path / "note.txt"
        note.write_text("x")
        assert client.request(f"/api/sessions/{sid}/move", {"path": str(note)})[0] == 400
        assert client.request("/api/sessions/no-such-000/move", {"path": str(src)})[0] == 404
        assert _read(sid, "session.json")["cwd"] == str(src)                        # nothing was moved
    finally:
        client.close()


def test_a_working_conversation_is_left_where_it_is(tmp_path, isolated_home):
    src, dst = tmp_path / "a", tmp_path / "b"
    src.mkdir()
    dst.mkdir()
    client = Client(tmp_path)
    try:
        sid = _new_session(client, src)
        client.hub.controllers[sid].busy = True
        status, data = client.request(f"/api/sessions/{sid}/move", {"path": str(dst)})
        assert status == 409 and "working" in data["error"]
        assert _read(sid, "session.json")["cwd"] == str(src)
    finally:
        client.close()


def test_a_project_moves_with_its_conversations(tmp_path, isolated_home):
    src, dst = tmp_path / "a", tmp_path / "b"
    src.mkdir()
    dst.mkdir()
    client = Client(tmp_path)
    try:
        one, two = _new_session(client, src), _new_session(client, src)
        for sid in (one, two):
            _seen(sid)
        status, done = client.request("/api/projects/move", {"from": str(src), "path": str(dst)})
        assert status == 200 and sorted(done["moved"]) == sorted([one, two]) and done["skipped"] == []
        assert _read(one, "session.json")["project"] == str(dst)
        assert _read(two, "session.json")["cwd"] == str(dst)
        listed = _listed(client)
        assert sorted(listed[str(dst)]) == sorted([one, two]) and str(src) not in listed
    finally:
        client.close()


def test_a_working_conversation_stays_when_its_project_moves(tmp_path, isolated_home):
    src, dst = tmp_path / "a", tmp_path / "b"
    src.mkdir()
    dst.mkdir()
    client = Client(tmp_path)
    try:
        idle, busy = _new_session(client, src), _new_session(client, src)
        for sid in (idle, busy):
            _seen(sid)
        client.hub.controllers[busy].busy = True
        status, done = client.request("/api/projects/move", {"from": str(src), "path": str(dst)})
        assert status == 200 and done["moved"] == [idle]
        assert [s["id"] for s in done["skipped"]] == [busy] and "working" in done["skipped"][0]["error"]
        assert _read(busy, "session.json")["cwd"] == str(src)
        assert _read(idle, "session.json")["cwd"] == str(dst)
    finally:
        client.close()


def test_a_no_project_conversation_moves_into_a_project(tmp_path, isolated_home):
    dst = tmp_path / "b"
    dst.mkdir()
    client = Client(tmp_path)
    try:
        sid = client.request("/api/sessions", {"no_project": True})[1]["id"]
        _seen(sid)
        assert _read(sid, "session.json")["project"] is None
        assert client.request(f"/api/sessions/{sid}/move", {"path": str(dst)})[0] == 200
        assert _read(sid, "session.json")["cwd"] == str(dst)
        assert _read(sid, "config.json")["workdir"] == str(dst)
        assert _listed(client)[str(dst)] == [sid]
    finally:
        client.close()


def test_a_moved_session_leaves_its_worktrees_tie_behind(tmp_path, isolated_home):
    main, other = tmp_path / "main", tmp_path / "other"
    main.mkdir()
    other.mkdir()
    d = session.create(main / "worktree", interactive=True,
                       worktree={"project": str(main), "branch": "feature", "base": "main"})
    session.move(d, other)
    info = _read(d.name, "session.json")
    assert info["project"] == str(other) and info["cwd"] == str(other) and "worktree" not in info

def test_an_open_conversation_checkpoints_the_new_folder(tmp_path, isolated_home):
    src, dst = tmp_path / "a", tmp_path / "b"
    src.mkdir()
    dst.mkdir()
    client = Client(tmp_path)
    try:
        sid = _new_session(client, src)
        c = client.hub.controllers[sid]
        (src / "file.txt").write_text("one")
        assert c.snaps.checkpoint("before the move")                   # a checkpoint of this session, in src's store
        assert c.snaps.entries()
        assert client.request(f"/api/sessions/{sid}/move", {"path": str(dst)})[0] == 200
        assert c.snaps.workdir.resolve() == dst.resolve()              # checkpoints and undo work where bash now does
        assert c.snaps.git_dir == snapshots.store_for(dst)
        assert c.snaps.entries() == []                                 # src's commits cannot be diffed or undone here
        (dst / "file.txt").write_text("two")
        second = c.snaps.checkpoint("after the move")
        assert [e["commit"] for e in c.snaps.entries()] == [second]    # from now on only this folder's checkpoints
    finally:
        client.close()

def test_a_moved_conversation_takes_the_destination_folders_trust(tmp_path, isolated_home):
    src, untrusted, unknown = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    for folder in (src, untrusted, unknown):
        folder.mkdir()
    client = Client(tmp_path)
    try:
        sid = _new_session(client, src)                            # _new_session trusts src, as a start there does
        assert _read(sid, "config.json")["project_instructions"] is True
        session.set_trust(untrusted, False)                        # the person said this folder is not to be trusted
        assert client.request(f"/api/sessions/{sid}/move", {"path": str(untrusted)})[0] == 200
        assert _read(sid, "config.json")["project_instructions"] is False
        assert client.hub.controllers[sid].agent.cfg["project_instructions"] is False   # what one open here reads too
        assert client.request(f"/api/sessions/{sid}/move", {"path": str(unknown)})[0] == 200
        assert _read(sid, "config.json")["project_instructions"] is False               # silence is no consent
        assert client.request(f"/api/sessions/{sid}/move", {"path": str(src)})[0] == 200
        assert _read(sid, "config.json")["project_instructions"] is True                # trusted again on the way back
    finally:
        client.close()

def test_a_project_move_needs_which_project(tmp_path, isolated_home):
    src, dst = tmp_path / "a", tmp_path / "b"
    src.mkdir()
    dst.mkdir()
    client = Client(tmp_path)
    try:
        sid = _new_session(client, src)
        _seen(sid)
        status, data = client.request("/api/projects/move", {"path": str(dst)})
        assert status == 400 and "project" in data["error"]          # without a from, nothing is guessed…
        status, data = client.request("/api/projects/move", {"from": "", "path": str(dst)})
        assert status == 400 and "project" in data["error"]          # …not even the server's own working folder
        assert _read(sid, "session.json")["cwd"] == str(src)         # and no conversation moved by accident
        assert _listed(client)[str(src)] == [sid]
    finally:
        client.close()

def test_a_legacy_own_store_does_not_restore_into_the_new_folder(tmp_path, isolated_home):
    src, dst = tmp_path / "a", tmp_path / "b"
    src.mkdir()
    dst.mkdir()
    client = Client(tmp_path)
    try:
        sid = _new_session(client, src)
        d = session.sessions_dir() / sid
        store = d / "snapshots.git"
        store.mkdir()                                             # a session from before the shared store keeps
        subprocess.run(["git", "init", "--bare", "-q", str(store)], check=True)   # a repository of its own
        c = client.hub.controllers[sid]
        c.snaps = snapshots.Snapshots(d, src)                     # bound the way a resumed session binds it
        assert c.snaps.git_dir == store
        (src / "file.txt").write_text("from the source")
        old = c.snaps.checkpoint("before the move")
        assert old and c.snaps.entries()
        assert client.request(f"/api/sessions/{sid}/move", {"path": str(dst)})[0] == 200
        assert not (d / "snapshots.git").exists()                 # the old trees and indexes never meet the new folder
        assert (d / "snapshots.pre-move.git" / "HEAD").is_file()  # retired beside the session, not destroyed
        assert c.snaps.entries() == [] and not c.snaps.has_checkpoint(old)
        assert c.snaps.git_dir == snapshots.store_for(dst) and c.snaps.workdir.resolve() == dst.resolve()
        (dst / "file.txt").write_text("after the move")
        fresh = c.snaps.checkpoint("after the move")
        assert fresh and fresh != old and [e["commit"] for e in c.snaps.entries()] == [fresh]
    finally:
        client.close()

def test_a_moved_conversation_speaks_for_its_new_folder_from_the_next_turn(tmp_path, isolated_home, monkeypatch):
    src, dst = tmp_path / "a", tmp_path / "b"
    for folder, rule in ((src, "rule of the source"), (dst, "rule of the destination")):
        folder.mkdir()
        (folder / "AGENTS.md").write_text(rule)
    srv = FakeResponses([[say("one")], [say("two")], [say("three")]])
    monkeypatch.setenv("MOVE_KEY", "fake-move-key")
    session.write_settings({"provider": "openai-responses", "api_base": srv.url, "auth": "api_key",
                            "api_key_env": "MOVE_KEY", "model": "move-model"})
    session.set_trust(src, True)                     # after the settings write above, which replaces the whole file
    session.set_trust(dst, True)
    try:
        d = session.create(src, interactive=True)
        c = control.Controller(d, src)
        try:
            c.send("first question")
            wait_until(lambda: not c.busy, what="the first turn to end")
            first = _said(srv, "first question")
            assert first.count("<environment>") == 1 and "rule of the source" in first   # built in the source folder
            client = Client(tmp_path)
            try:
                client.hub.controllers[d.name] = c                    # held open in the hub, as a tab would
                assert client.request(f"/api/sessions/{d.name}/move", {"path": str(dst)})[0] == 200
            finally:
                client.close()
            c.send("second question")
            wait_until(lambda: not c.busy, what="the second turn to end")
            second = _said(srv, "second question")
            assert second.count("<environment>") == 2                 # rebuilt once, now for the destination…
            assert "rule of the destination" in second                # …with its rules, the transcript kept whole
            assert "context_refresh" not in _read(d.name, "config.json")     # consumed on disk, not just in memory
            resumed = control.Controller(d, dst)
            try:
                resumed.send("third question")
                wait_until(lambda: not resumed.busy, what="the third turn to end")
            finally:
                resumed.closed = True
            third = _said(srv, "third question")
            assert third.count("<environment>") == 2                  # a later resume rebuilds nothing again
        finally:
            c.closed = True
    finally:
        srv.close()


def _said(srv, marker: str) -> str:
    """The last model call that carries *marker* among its user turns, as one JSON text."""
    for request in reversed(srv.requests):
        said = json.dumps(request.get("messages") or request.get("input"))
        if marker in said and "<environment>" in said:
            return said
    raise AssertionError(f"no model call carries {marker!r} with a context block")
