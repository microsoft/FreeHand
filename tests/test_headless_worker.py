"""Headless workers: forking a session, inheriting the parent's API and model, and a busy session's error."""
import json

from fakes import FakeResponses, meta, say
from freehand import cli, session, ui
from freehand.runtime.agent import SessionBusy


def test_fork_runs_the_task_in_a_copy_and_leaves_the_original_alone(tmp_path, monkeypatch, capsys):
    srv = FakeResponses([[say("first done")], [say("copied answer")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "remember 42", "--json"]) == 0
        first = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        parent = session.find(first[0]["id"])
        before = meta(parent)
        assert cli.main(["--resume", parent.name, "--fork", "-p", "what was it?", "--json"]) == 0
        captured = capsys.readouterr()
        second = [json.loads(line) for line in captured.out.splitlines()]
        child = session.find(second[0]["id"])
    finally:
        srv.close()
    assert child is not None and child.name != parent.name
    assert f"Forked {parent.name} into {child.name}." in captured.err
    assert second[0]["resumed"] is True and second[0]["forked_from"] == parent.name
    assert session.info(child)["forked_from"] == parent.name and "forked_from" not in session.info(parent)
    assert session.info(child)["title"].endswith("(branch)")
    assert meta(parent) == before                                  # the parent was not touched
    users = [i["content"][0]["text"] for i in srv.requests[1]["input"] if i.get("role") == "user"]
    assert len(users) == 2 and users[0].endswith("remember 42\n") and users[1] == "what was it?"
    assert any(i.get("role") == "assistant" and i["content"][0]["text"] == "first done"
               for i in srv.requests[1]["input"])


def test_continue_fork_also_copies_the_latest_session(tmp_path, monkeypatch, capsys):
    srv = FakeResponses([[say("first done")], [say("continued in copy")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "first"]) == 0
        capsys.readouterr()
        parent = session.for_cwd(tmp_path, interactive_only=False)[0]["path"]
        assert cli.main(["-c", "--fork", "-p", "next", "--json"]) == 0
        out = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    finally:
        srv.close()
    assert out[0]["id"] != parent.name and out[0]["forked_from"] == parent.name
    assert out[-1]["summary"] == "continued in copy"


def test_fork_needs_a_session_to_copy(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["--fork", "-p", "hi"]) == 2
    assert "--fork goes with --resume or -c" in capsys.readouterr().err
    assert cli.main(["-c", "--fork", "-p", "hi"]) == 2
    assert "No earlier session in this directory to fork" in capsys.readouterr().err


def test_a_child_session_inherits_its_parents_api_and_model(tmp_path, monkeypatch, capsys):
    work = tmp_path / "work"
    work.mkdir()
    srv = FakeResponses([[say("parent done")], [say("child done")], [say("chosen done")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(work)
        assert cli.main(["-p", "first", "--model", "parent-model", "--json"]) == 0
        first = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        parent = session.find(first[0]["id"])
        # From here the settings point nowhere: only the parent's config can reach the fake server.
        session.save_setting("api_base", "http://127.0.0.1:9/refused")
        monkeypatch.setenv("FREEHAND_SESSION", str(parent))
        assert cli.main(["-p", "child task", "--json"]) == 0
        child = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        assert cli.main(["-p", "another", "--model", "child-choice", "--json"]) == 0
        other = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    finally:
        srv.close()
    assert len(srv.requests) == 3
    assert srv.requests[1]["model"] == "parent-model" and srv.requests[2]["model"] == "child-choice"
    assert child[0]["parent_session"] == parent.name and other[0]["parent_session"] == parent.name
    kid = session.find(child[0]["id"])
    assert kid is not None and session.info(kid)["parent_session"] == parent.name
    assert "agent" not in session.info(kid)


def test_a_child_session_inherits_reasoning_effort(tmp_path, monkeypatch, capsys):
    srv = FakeResponses([[say("parent done")], [say("child done")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "first", "--model", "parent-model", "--effort", "high"]) == 0
        capsys.readouterr()
        parent = session.for_cwd(tmp_path, interactive_only=False)[0]["path"]
        session.save_setting("api_base", "http://127.0.0.1:9/refused")
        monkeypatch.setenv("FREEHAND_SESSION", str(parent))
        assert cli.main(["-p", "child task", "--json"]) == 0
        child = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    finally:
        srv.close()
    cfg = json.loads((session.find(child[0]["id"]) / "config.json").read_text(encoding="utf-8"))
    assert srv.requests[1]["model"] == "parent-model"
    assert cfg["reasoning_effort"] == "high"



def test_parent_flag_names_the_session_and_inherits_from_it(tmp_path, monkeypatch, capsys):
    srv = FakeResponses([[say("parent done")], [say("child done")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "first", "--model", "parent-model"]) == 0
        capsys.readouterr()
        parent = session.for_cwd(tmp_path, interactive_only=False)[0]["path"]
        session.save_setting("api_base", "http://127.0.0.1:9/refused")
        assert cli.main(["-p", "child task", "--parent", parent.name, "--json"]) == 0
        child = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        assert cli.main(["-p", "hi", "--parent", "no-such-session"]) == 2
        assert "No single session matches 'no-such-session'" in capsys.readouterr().err
        assert cli.main(["-c", "-p", "hi", "--parent", parent.name]) == 2
        assert "--parent starts a new child session" in capsys.readouterr().err
        assert cli.main(["--parent", "x"]) == 2
        assert "--parent can only be used with -p/--print" in capsys.readouterr().err
    finally:
        srv.close()
    assert srv.requests[1]["model"] == "parent-model"
    assert child[0]["parent_session"] == parent.name


def test_a_parent_outside_this_home_is_not_read(tmp_path, monkeypatch):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "session.json").write_text("{}", encoding="utf-8")
    (outside / "config.json").write_text(json.dumps({"provider": "anthropic", "model": "m"}))
    monkeypatch.setenv("FREEHAND_SESSION", str(outside))
    assert cli._parent_session(None) == (None, "elsewhere")
    inside = session.create(tmp_path, interactive=False)
    monkeypatch.setenv("FREEHAND_SESSION", str(inside))
    assert cli._parent_session(None) == (inside, inside.name)


def test_a_busy_session_reports_the_error_and_points_at_fork(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    d = session.create(tmp_path, interactive=False)
    monkeypatch.setattr(session, "credentials_problem", lambda cfg: None)
    monkeypatch.setattr(ui.Agent, "submit", lambda self, *a, **k: (_ for _ in ()).throw(
        SessionBusy(f"session {d.name} is already running in another Freehand process")))
    assert cli.main(["--resume", d.name, "-p", "next", "--json"]) == 2
    captured = capsys.readouterr()
    result = json.loads(captured.out.splitlines()[-1])
    assert result["type"] == "result" and result["status"] == "error"
    assert "already running" in result["summary"] and "--fork" in result["summary"]
    assert "--fork" in captured.err


def test_agent_run_inherits_from_its_parent_and_records_both(tmp_path, monkeypatch, capsys, isolated_home):
    (isolated_home / "agents").mkdir(parents=True)
    (isolated_home / "agents" / "reviewer.md").write_text(
        "---\nname: reviewer\ndescription: reviews\n---\nYou review.\n", encoding="utf-8")
    srv = FakeResponses([[say("parent done")], [say("review done")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "first", "--model", "parent-model"]) == 0
        capsys.readouterr()
        parent = session.for_cwd(tmp_path, interactive_only=False)[0]["path"]
        session.save_setting("api_base", "http://127.0.0.1:9/refused")
        assert cli.main(["agent", "run", "reviewer", "check it", "--parent", parent.name, "--json"]) == 0
        out = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    finally:
        srv.close()
    assert srv.requests[1]["model"] == "parent-model"
    assert out[0]["parent_session"] == parent.name and out[0]["agent"] == "reviewer"
    child = session.find(out[0]["id"])
    assert session.info(child)["parent_session"] == parent.name and session.info(child)["agent"] == "reviewer"


def test_fork_works_while_the_parent_is_running_elsewhere(tmp_path, monkeypatch, capsys):
    srv = FakeResponses([[say("first done")], [say("forked done")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "first", "--json"]) == 0
        first = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        parent = session.find(first[0]["id"])
        before = meta(parent)
        with session.locked(parent):
            assert cli.main(["--resume", parent.name, "-p", "direct", "--json"]) == 2
            busy = capsys.readouterr()
            events = [json.loads(line) for line in busy.out.splitlines()]
            assert events[0]["type"] == "session" and events[-1]["status"] == "error"
            assert "already running" in events[-1]["summary"] and "--fork" in events[-1]["summary"]
            assert "already running" in busy.err and "--fork" in busy.err
            assert cli.main(["--resume", parent.name, "--fork", "-p", "branch", "--json"]) == 0
            forked = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        assert forked[-1]["status"] == "replied" and forked[-1]["summary"] == "forked done"
    finally:
        srv.close()
    assert meta(parent) == before
    child = session.find(forked[0]["id"])
    assert session.info(child)["forked_from"] == parent.name
    users = [i["content"][0]["text"] for i in srv.requests[1]["input"] if i.get("role") == "user"]
    assert users[0].endswith("first\n") and users[1] == "branch"
