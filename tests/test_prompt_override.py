"""User-wide $FREEHAND_HOME/prompt.md override on new sessions only."""
from __future__ import annotations

import argparse
import json
import shutil
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from fakes import FakeResponses, say
from repl_driver import wait_until
from freehand import acp, cli, control, server, session, ui
from freehand.runtime import agent as runtime, auth, osutil


def _override_path() -> Path:
    return auth.home() / "prompt.md"


def test_absent_override_uses_bundled_prompt(tmp_path):
    assert not _override_path().exists()
    bundled = session.PROMPT.read_text(encoding="utf-8")
    assert session.prompt_file() is None
    assert session.base_prompt() == bundled

    headless = session.create(tmp_path, interactive=False)
    interactive = session.create(tmp_path, interactive=True)
    web = session.create(tmp_path, interactive=True, web=True)

    assert (headless / "prompt.md").read_text(encoding="utf-8") == bundled
    assert (interactive / "prompt.md").read_text(encoding="utf-8") == bundled + session.INTERACTIVE_NOTE
    assert (web / "prompt.md").read_text(encoding="utf-8") == (
        bundled + session.DISPLAY_NOTE + session.INTERACTIVE_NOTE
    )


def test_override_applies_to_new_sessions_and_preserves_interface_notes(tmp_path):
    custom = "You follow strict custom rules.\n"
    _override_path().write_text(custom, encoding="utf-8")

    headless = session.create(tmp_path, interactive=False)
    interactive = session.create(tmp_path, interactive=True)
    web = session.create(tmp_path, interactive=True, web=True)

    assert (headless / "prompt.md").read_text(encoding="utf-8") == custom
    assert (interactive / "prompt.md").read_text(encoding="utf-8") == custom + session.INTERACTIVE_NOTE
    assert (web / "prompt.md").read_text(encoding="utf-8") == (
        custom + session.DISPLAY_NOTE + session.INTERACTIVE_NOTE
    )


def test_override_follows_freehand_home_changes_without_caching(tmp_path, monkeypatch):
    home_a = tmp_path / "home-a"
    home_b = tmp_path / "home-b"
    home_c = tmp_path / "home-c"
    home_a.mkdir()
    home_b.mkdir()
    home_c.mkdir()
    (home_a / "prompt.md").write_text("Prompt A\n", encoding="utf-8")
    (home_b / "prompt.md").write_text("Prompt B\n", encoding="utf-8")

    monkeypatch.setenv("FREEHAND_HOME", str(home_a))
    a = session.create(tmp_path, interactive=False)
    monkeypatch.setenv("FREEHAND_HOME", str(home_b))
    b = session.create(tmp_path, interactive=False)
    monkeypatch.setenv("FREEHAND_HOME", str(home_c))
    c = session.create(tmp_path, interactive=False)

    assert (a / "prompt.md").read_text(encoding="utf-8") == "Prompt A\n"
    assert (b / "prompt.md").read_text(encoding="utf-8") == "Prompt B\n"
    assert (c / "prompt.md").read_text(encoding="utf-8") == session.PROMPT.read_text(encoding="utf-8")


def test_utf8_bom_and_crlf_handling(tmp_path):
    custom = "Règles: 你好 🚀\r\nLine two.\r\n"
    _override_path().write_bytes(b"\xef\xbb\xbf" + custom.encode("utf-8"))

    d = session.create(tmp_path, interactive=True)
    raw = (d / "prompt.md").read_bytes()
    assert b"\r" not in raw
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert raw.decode("utf-8") == "Règles: 你好 🚀\nLine two.\n" + session.INTERACTIVE_NOTE


@pytest.mark.parametrize("content", ["", "   \n\t\n"])
def test_empty_and_whitespace_override_are_preserved_verbatim(tmp_path, content):
    _override_path().write_bytes(content.encode("utf-8"))

    headless = session.create(tmp_path, interactive=False)
    interactive = session.create(tmp_path, interactive=True)
    web = session.create(tmp_path, interactive=True, web=True)

    assert (headless / "prompt.md").read_text(encoding="utf-8") == content
    assert (interactive / "prompt.md").read_text(encoding="utf-8") == content + session.INTERACTIVE_NOTE
    assert (web / "prompt.md").read_text(encoding="utf-8") == (
        content + session.DISPLAY_NOTE + session.INTERACTIVE_NOTE
    )


def test_directory_at_prompt_path_falls_back_to_bundled(tmp_path):
    _override_path().mkdir()
    assert session.prompt_file() is None
    d = session.create(tmp_path, interactive=True)
    assert (d / "prompt.md").read_text(encoding="utf-8") == (
        session.PROMPT.read_text(encoding="utf-8") + session.INTERACTIVE_NOTE
    )


def test_broken_symlink_falls_back_to_bundled(tmp_path):
    target = tmp_path / "missing-target.md"
    try:
        _override_path().symlink_to(target)
    except OSError as exc:
        pytest.skip(f"symlinks not permitted in this environment: {exc}")
    assert session.prompt_file() is None
    d = session.create(tmp_path, interactive=False)
    assert (d / "prompt.md").read_text(encoding="utf-8") == session.PROMPT.read_text(encoding="utf-8")


def test_disappearing_override_during_read_falls_back(tmp_path, monkeypatch):
    ghost = tmp_path / "ghost-prompt.md"
    monkeypatch.setattr(session, "prompt_file", lambda: ghost)
    d = session.create(tmp_path, interactive=False)
    assert (d / "prompt.md").read_text(encoding="utf-8") == session.PROMPT.read_text(encoding="utf-8")


def test_invalid_utf8_and_unreadable_override_fail_cleanly_without_orphans(tmp_path, monkeypatch):
    override = _override_path()
    override.write_bytes(b"\xff\xfeinvalid")

    with pytest.raises(session.PromptError, match=r"prompt\.md"):
        session.create(None, interactive=True)
    assert not session.sessions_dir().exists() or list(session.sessions_dir().iterdir()) == []
    assert not (auth.home() / "workspaces").exists()

    override.write_text("Valid text.\n", encoding="utf-8")

    def deny(path):
        raise PermissionError("access denied")

    monkeypatch.setattr(osutil, "read_text", deny)
    with pytest.raises(session.PromptError, match=r"prompt\.md"):
        session.create(tmp_path, interactive=False)
    assert not session.sessions_dir().exists() or list(session.sessions_dir().iterdir()) == []


def test_create_with_unusable_settings_leaves_no_session_behind(tmp_path):
    # new_config runs before any directory is made, so settings it cannot survive must not leave an orphan that a
    # fork had given the empty placeholder prompt.md to (one `freehand --resume` would run without instructions).
    session.settings_path().write_text('{"provider": "no such service"}', encoding="utf-8")
    with pytest.raises(ValueError, match="unknown provider"):
        session.create(tmp_path, interactive=False)
    assert not session.sessions_dir().exists() or list(session.sessions_dir().iterdir()) == []
    assert not (auth.home() / "workspaces").exists()


def test_placeholders_still_substitute_and_resumed_session_keeps_saved_prompt(tmp_path):
    srv = FakeResponses([[say("first")], [say("second")], [say("third")], [say("fourth")]])
    try:
        session.save_setting("api_base", srv.url)
        session.save_setting("api_key_env", "OFFLINE_KEY")
        # Create session 1 before override exists.
        s1 = session.create(tmp_path, interactive=True)
        bundled_saved = (s1 / "prompt.md").read_text(encoding="utf-8")

        # Add override after s1 exists.
        v1 = "Override v1. Tool: bash. Transcript: {transcript_path}. Image: {image_part}.\n"
        _override_path().write_text(v1, encoding="utf-8")

        # Resuming s1 keeps bundled prompt.
        a1 = runtime.Agent(s1)
        a1.start()
        a1.submit("hello")
        assert srv.requests[-1]["instructions"].startswith(session.PROMPT.read_text(encoding="utf-8").split("{")[0])
        assert (s1 / "prompt.md").read_text(encoding="utf-8") == bundled_saved
        assert "Override v1" not in srv.requests[-1]["instructions"]

        # New session s2 gets v1 with runtime substitutions.
        s2 = session.create(tmp_path, interactive=True)
        a2 = runtime.Agent(s2)
        a2.start()
        a2.submit("hi")
        sent_v1 = srv.requests[-1]["instructions"]
        assert sent_v1.startswith(f"Override v1. Tool: bash. Transcript: {s2 / 'transcript.json'}. Image: ")
        assert "{transcript_path}" not in sent_v1 and "{image_part}" not in sent_v1
        assert session.INTERACTIVE_NOTE in sent_v1

        # Change override to v2; resuming s2 and reloading prompt keeps v1.
        _override_path().write_text("Override v2.\n", encoding="utf-8")
        a2_resumed = runtime.Agent(s2)
        a2_resumed.start()
        a2_resumed.submit("again")
        assert srv.requests[-1]["instructions"] == sent_v1
        a2_resumed.cfg["progress_updates"] = not a2_resumed.cfg.get("progress_updates")
        a2_resumed.load_prompt()
        assert "Override v1." in a2_resumed.prompt and "Override v2." not in a2_resumed.prompt

        # Remove override; resuming s2 still keeps v1.
        _override_path().unlink()
        a2_after_delete = runtime.Agent(s2)
        a2_after_delete.start()
        a2_after_delete.submit("still v1")
        assert srv.requests[-1]["instructions"] == sent_v1
    finally:
        srv.close()


def test_fork_and_web_branch_preserve_saved_prompt_even_with_broken_override(tmp_path):
    srv = FakeResponses([[say("one")]])
    try:
        session.save_setting("api_base", srv.url)
        original_text = "Original saved prompt.\n"
        _override_path().write_text(original_text, encoding="utf-8")
        src = session.create(tmp_path, interactive=True, web=True)
        ctl = control.Controller(src, tmp_path)
        try:
            ctl.send("hello")
            wait_until(lambda: not ctl.busy, what="the turn to end")

            expected = (src / "prompt.md").read_text(encoding="utf-8")
            assert expected == original_text + session.DISPLAY_NOTE + session.INTERACTIVE_NOTE

            # Replace override with invalid UTF-8; fork and web branch must still copy the saved prompt.
            _override_path().write_bytes(b"\xff\xfe")
            forked = session.fork(src)
            branched = ctl.branch(0)
            assert (forked / "prompt.md").read_text(encoding="utf-8") == expected
            assert (branched / "prompt.md").read_text(encoding="utf-8") == expected
        finally:
            ctl.closed = True
            ctl.suggestions.cancel()
    finally:
        srv.close()


def test_fork_and_branch_copy_failure_leave_no_placeholder_prompt_behind(tmp_path, monkeypatch):
    srv = FakeResponses([[say("one")]])
    try:
        session.save_setting("api_base", srv.url)
        session.save_setting("api_key_env", "OFFLINE_KEY")
        src = session.create(tmp_path, interactive=True)
        ctl = control.Controller(src, tmp_path)
        try:
            ctl.send("hello")
            wait_until(lambda: not ctl.busy, what="the turn to end")
            made = list(session.sessions_dir().iterdir())

            def locked(source, destination):
                raise PermissionError("the file is locked")

            monkeypatch.setattr(shutil, "copy2", locked)
            with pytest.raises(PermissionError):
                session.fork(src)
            assert list(session.sessions_dir().iterdir()) == made

            def vanished(source, destination):
                raise FileNotFoundError("prompt.md is gone")

            monkeypatch.setattr(shutil, "copy2", vanished)
            with pytest.raises(FileNotFoundError):
                ctl.branch(0)
            assert list(session.sessions_dir().iterdir()) == made
        finally:
            ctl.closed = True
            ctl.suggestions.cancel()
    finally:
        srv.close()


def test_cli_run_print_override_resume_and_error(tmp_path, monkeypatch, capsys):
    srv = FakeResponses([[say("first")], [say("resumed")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.setenv("OPENAI_API_KEY", "offline-key")
        custom = "CLI headless override.\n"
        _override_path().write_text(custom, encoding="utf-8")

        rc = cli.run_print("do task", tmp_path, {"api_key_env": "OPENAI_API_KEY"}, as_json=False)
        assert rc == 0
        sessions = list(session.sessions_dir().iterdir())
        assert len(sessions) == 1
        sid = sessions[0].name
        assert (sessions[0] / "prompt.md").read_text(encoding="utf-8") == custom
        assert srv.requests[0]["instructions"] == custom

        # Mutate override and resume; the resumed run keeps the original prompt.
        _override_path().write_text("Changed later.\n", encoding="utf-8")
        rc2 = cli.run_print("follow up", tmp_path, {"api_key_env": "OPENAI_API_KEY"}, as_json=False, resume=sid)
        assert rc2 == 0
        assert srv.requests[1]["instructions"] == custom

        # Invalid UTF-8 override fails cleanly on a new headless run with JSON error.
        _override_path().write_bytes(b"\x80\x81")
        capsys.readouterr()
        rc3 = cli.run_print("new task", tmp_path, {"api_key_env": "OPENAI_API_KEY"}, as_json=True)
        captured = capsys.readouterr()
        assert rc3 == 2
        payload = json.loads(captured.out.strip())
        assert payload["status"] == "error" and payload["error_code"] == "invalid_prompt"
        assert "prompt.md" in payload["summary"]
    finally:
        srv.close()


def test_cli_run_interactive_reports_bad_override(tmp_path, monkeypatch, capsys):
    session.set_trust(tmp_path, True)
    _override_path().write_bytes(b"\x80\x81")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    args = argparse.Namespace(resume=None, cont=False, fork=False, first=None)
    rc = cli.run_interactive(tmp_path, args, {})
    captured = capsys.readouterr()
    assert rc == 2
    assert "prompt.md" in captured.err


def test_cli_fork_of_session_without_prompt_reports_invalid_prompt(tmp_path, monkeypatch, capsys):
    src = session.create(tmp_path, interactive=False)
    (src / "prompt.md").unlink()                 # a session old enough to predate prompt.md
    _override_path().write_bytes(b"\x80\x81")

    rc = cli.run_print("task", tmp_path, {}, as_json=True, resume=src.name, fork=True)
    payload = json.loads(capsys.readouterr().out.strip())
    assert rc == 2 and payload["error_code"] == "invalid_prompt"
    assert "prompt.md" in payload["summary"]
    assert list(session.sessions_dir().iterdir()) == [src]

    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    args = argparse.Namespace(resume=src.name, cont=False, fork=True, first=None)
    rc = cli.run_interactive(tmp_path, args, {})
    captured = capsys.readouterr()
    assert rc == 2 and "prompt.md" in captured.err
    assert list(session.sessions_dir().iterdir()) == [src]


def test_web_api_uses_override_and_refuses_bad_override_before_worktree(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    session.set_trust(work, True)
    httpd, hub = server.make_server(work)
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def post(path, body):
        req = urllib.request.Request(
            base + path,
            data=json.dumps(body).encode("utf-8"),
            headers={"Authorization": f"Bearer {hub.token}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    try:
        custom = "Web override.\n"
        _override_path().write_text(custom, encoding="utf-8")
        status, made = post("/api/sessions", {})
        assert status == 200
        saved = (session.sessions_dir() / made["id"] / "prompt.md").read_text(encoding="utf-8")
        assert saved == custom + session.DISPLAY_NOTE + session.INTERACTIVE_NOTE

        # Bad override returns 409 and never creates a git worktree.
        called = []
        from freehand import gitflow
        monkeypatch.setattr(gitflow, "new_worktree", lambda *a, **kw: called.append((a, kw)))
        _override_path().write_bytes(b"\x80\x81")
        status, err = post("/api/sessions", {"worktree": {"branch": "feat", "base": "HEAD"}})
        assert status == 409 and err["code"] == "refused" and "prompt.md" in err["error"]
        assert called == []
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_repl_new_uses_override_and_reports_prompt_error(tmp_path):
    custom = "REPL initial prompt.\n"
    _override_path().write_text(custom, encoding="utf-8")
    d = session.create(tmp_path, interactive=True)
    app = ui.Interactive(d, tmp_path)
    said = []
    app.say = lambda text, *args, **kwargs: said.append(text)
    app.renderer.command = lambda *args, **kwargs: None

    # Update override before /new.
    updated = "REPL updated prompt.\n"
    _override_path().write_text(updated, encoding="utf-8")
    app.command("/new")
    assert (app.dir / "prompt.md").read_text(encoding="utf-8") == updated + session.INTERACTIVE_NOTE

    # Break override; handle() reports PromptError without mislabeling it as a config default error.
    _override_path().write_bytes(b"\x80\x81")
    said.clear()
    app.handle("/new")
    assert said and "prompt.md" in said[-1]
    assert "Not saved as a default" not in said[-1]


def test_repl_adopt_credentials_and_switch_connection_handle_bad_override(tmp_path, monkeypatch):
    d = session.create(tmp_path, interactive=True)
    app = ui.Interactive(d, tmp_path)
    said = []
    app.say = lambda text, *args, **kwargs: said.append(text)
    _override_path().write_bytes(b"\x80\x81")

    # adopt_credentials() reports PromptError and returns False instead of crashing outside handle().
    monkeypatch.setattr(session, "credentials_problem", lambda cfg: "missing credentials")
    assert app.adopt_credentials() is False
    assert app.dir == d
    assert said and "prompt.md" in said[-1]

    # switch_connection() validates prompt.md before mutating the active connection in config.json.
    mutated = []
    from freehand import connections
    monkeypatch.setattr(connections, "mutate", lambda op: mutated.append(op))
    said.clear()
    app.switch_connection("other-connection", "other-model")
    assert mutated == []
    assert app.dir == d
    assert said and "prompt.md" in said[-1]


def test_acp_new_uses_override_and_load_preserves_saved_prompt(tmp_path, monkeypatch):
    class DummyBroker:
        def __init__(self, directory, specs):
            pass

        def close(self):
            pass

    monkeypatch.setattr(acp.acp_mcp, "Broker", DummyBroker)
    custom = "ACP override.\n"
    _override_path().write_text(custom, encoding="utf-8")
    srv = acp.Server(write=lambda msg: None, overrides={})
    try:
        srv.dispatch("initialize", {"protocolVersion": 1, "clientCapabilities": {}}, 0)
        res = srv.dispatch("session/new", {"cwd": str(tmp_path), "mcpServers": []}, 1)
        sid = res["sessionId"]
        sdir = session.sessions_dir() / sid
        assert (sdir / "prompt.md").read_text(encoding="utf-8") == custom + session.INTERACTIVE_NOTE

        # Change override and reload session: saved prompt stays.
        _override_path().write_text("Later ACP override.\n", encoding="utf-8")
        srv.dispatch("session/load", {"cwd": str(tmp_path), "sessionId": sid, "mcpServers": []}, 2)
        assert (sdir / "prompt.md").read_text(encoding="utf-8") == custom + session.INTERACTIVE_NOTE
        assert srv.sessions[sid].ctl.agent.prompt.startswith(custom)
    finally:
        for conv in list(srv.sessions.values()):
            conv.close()


def test_acp_new_with_broken_override_names_prompt_file(tmp_path, monkeypatch):
    class DummyBroker:
        def __init__(self, directory, specs):
            pass

        def close(self):
            pass

    monkeypatch.setattr(acp.acp_mcp, "Broker", DummyBroker)
    _override_path().write_bytes(b"\xff\xfeinvalid")
    replies = []
    srv = acp.Server(write=replies.append, overrides={})
    try:
        srv.dispatch("initialize", {"protocolVersion": 1, "clientCapabilities": {}}, 0)
        srv.receive(json.dumps({"jsonrpc": "2.0", "id": 9, "method": "session/new",
                                "params": {"cwd": str(tmp_path), "mcpServers": []}}).encode("utf-8"))
        error = replies[-1]["error"]
        assert error["code"] == -32602
        assert "prompt.md" in error["message"]
        assert "Invalid session or MCP configuration" not in error["message"]
        assert not session.sessions_dir().exists() or list(session.sessions_dir().iterdir()) == []
    finally:
        srv.close()


@pytest.mark.parametrize("scratch", [False, True])
def test_preselected_config_and_personal_prompt_are_preserved(tmp_path, monkeypatch, scratch):
    custom = "Personal prompt with a preselected connection.\n"
    _override_path().write_text(custom, encoding="utf-8")
    config = {"provider": "openai-chat", "model": "selected-model", "workdir": "old-directory"}
    original = dict(config)

    def unexpected_config(*args, **kwargs):
        raise AssertionError("An already selected config must not be resolved again")

    monkeypatch.setattr(session, "new_config", unexpected_config)
    directory = session.create(None if scratch else tmp_path, interactive=True, web=True, config=config)
    saved = json.loads((directory / "config.json").read_text(encoding="utf-8"))
    assert saved["provider"] == config["provider"] and saved["model"] == config["model"]
    assert Path(saved["workdir"]).is_dir()
    assert saved["workdir"] != "old-directory"
    assert config == original
    assert (directory / "prompt.md").read_text(encoding="utf-8") == (
        custom + session.DISPLAY_NOTE + session.INTERACTIVE_NOTE
    )
