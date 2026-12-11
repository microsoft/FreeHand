"""Slash commands that are messages: the person's own, the project's (when trusted), skills, /init and /review."""
from __future__ import annotations

import io
from rich.console import Console

from freehand import hooks, session, ui, usercommands
from freehand.runtime import agent as rt, auth


def test_commands_come_from_files_skills_and_freehand_and_expand_with_their_arguments(tmp_path, isolated_home):
    mine = auth.home() / "commands"
    mine.mkdir(parents=True)
    (mine / "fix-issue.md").write_text("---\ndescription: fix a GitHub issue\n---\nFix issue $ARGUMENTS, with a test.")
    (mine / "Bad Name.md").write_text("ignored")
    project = tmp_path / "proj"
    (project / ".freehand" / "commands").mkdir(parents=True)
    (project / ".freehand" / "commands" / "fix-issue.md").write_text("# The project's own\nFix it the project's way.")
    (project / ".agents" / "skills" / "deploy").mkdir(parents=True)
    (project / ".agents" / "skills" / "deploy" / "SKILL.md").write_text(
        "---\nname: deploy\ndescription: ship it\n---\nsteps")

    names = {c["name"]: c for c in usercommands.available(project, project=True, taken=["/review"])}
    assert set(names) == {"init", "fix-issue", "deploy"}                     # /review is taken; a bad name is not
    assert names["fix-issue"]["description"] == "The project's own"          # the project's replaces the person's
    expected = "# The project's own\nFix it the project's way.\n\n42"
    assert usercommands.expand(project, "/fix-issue 42", project=True) == expected
    assert usercommands.expand(project, "/fix-issue 42", project=False) == "Fix issue 42, with a test."
    assert "deploy/SKILL.md first" in usercommands.expand(project, "/deploy staging", project=True)
    assert usercommands.expand(project, "/deploy", project=False) is None   # an untrusted folder's skills stay out
    assert usercommands.expand(project, "/init", project=False).startswith("Look through this repository")
    assert "Do not change any file." in usercommands.expand(project, "/review", project=False)
    assert usercommands.expand(project, "/nothing here", project=False) is None
    assert usercommands.expand(project, "/fix-issue\n42", project=False) == "Fix issue 42, with a test."
    assert usercommands.expand(project, "/fix-issue\t42", project=False) == "Fix issue 42, with a test."
    assert usercommands.expand(project, "/etc/hosts", project=True) is None
    assert usercommands.expand(project, "/init/README.md", project=True) is None


def test_run_headless_uses_session_workdir_for_hooks_renderer_and_commands(tmp_path, isolated_home, monkeypatch):
    project = tmp_path / "proj"
    (project / ".freehand" / "commands").mkdir(parents=True)
    (project / ".freehand" / "commands" / "greet.md").write_text("Say hello to $ARGUMENTS", encoding="utf-8")
    session.set_trust(project, True)
    session_dir = session.create(project, interactive=False)
    seen: dict[str, object] = {}
    monkeypatch.setattr(hooks, "attach", lambda ag, sdir, wd: seen.setdefault("hook_cwd", wd))
    monkeypatch.setattr(session, "credentials_problem", lambda cfg: None)
    monkeypatch.setattr(
        rt.Agent,
        "submit",
        lambda self, text, images=None, **_: (seen.setdefault("submitted", text), ("replied", "ok"))[1],
    )
    rc, summary = ui.run_headless(session_dir, console=Console(file=io.StringIO()), message="/greet world")
    assert rc == 0 and summary == "ok"
    assert seen["hook_cwd"] == project
    assert seen["submitted"] == "Say hello to world"


def test_discovery_skips_fifos_and_bounds_reads(tmp_path, isolated_home):
    import os
    project = tmp_path / "proj"
    (project / ".freehand" / "commands").mkdir(parents=True)
    (project / ".freehand" / "commands" / "big.md").write_text(
        "---\ndescription: big command\n---\n" + ("x" * 200_000))
    if hasattr(os, "mkfifo"):
        os.mkfifo(project / ".freehand" / "commands" / "pipe-cmd.md")
        (project / ".agents" / "skills" / "pipe-skill").mkdir(parents=True)
        os.mkfifo(project / ".agents" / "skills" / "pipe-skill" / "SKILL.md")
    names = {c["name"]: c for c in usercommands.available(project, project=True)}
    assert "big" in names and names["big"]["description"] == "big command"
    assert "pipe-cmd" not in names and "pipe-skill" not in names
    assert usercommands.expand(project, "/pipe-cmd", project=True) is None
    assert usercommands.expand(project, "/pipe-skill", project=True) is None


def test_git_root_returns_none_on_unicode_decode_error(tmp_path, monkeypatch):
    import subprocess

    def bad_run(*_args, **_kwargs):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    monkeypatch.setattr(subprocess, "run", bad_run)
    assert session.git_root(tmp_path) is None


def test_expand_rejects_oversized_file_and_amplification_without_truncation(tmp_path, isolated_home):
    import pytest
    mine = auth.home() / "commands"
    mine.mkdir(parents=True)
    (mine / "exact.md").write_text("a" * 50)
    (mine / "too-big.md").write_text("a" * 51)
    (mine / "amp.md").write_text("$ARGUMENTS " * 20)
    assert usercommands.expand(tmp_path, "/exact", project=False, max_bytes=50) == "a" * 50
    with pytest.raises(usercommands.CommandError, match="50 bytes"):
        usercommands.expand(tmp_path, "/too-big", project=False, max_bytes=50)
    with pytest.raises(usercommands.CommandError, match="100 characters"):
        usercommands.expand(tmp_path, "/amp " + "x" * 10, project=False, max_chars=100)
    assert usercommands.expand(tmp_path, "/too-big", project=False) == "a" * 51
    assert "Do not change any file.\n\nfocus" in usercommands.expand_builtin("/review focus")


def test_crlf_skill_front_matter_preserves_disable_model_invocation_window(tmp_path, isolated_home):
    skill_dir = auth.home() / "skills" / "crlf-manual"
    skill_dir.mkdir(parents=True)
    # 1,000 short CRLF lines sit under 8,000 LF chars (~7,000) but exceed 8,000 raw CRLF chars (~8,000).
    body = "---\r\nname: crlf-manual\r\ndescription: " + ("\r\n  abcd" * 1000) + (
        "\r\ndisable-model-invocation: true\r\n---\r\nsteps\r\n")
    (skill_dir / "SKILL.md").write_bytes(body.encode("utf-8"))
    found = {s["name"]: s for s in session.skills(tmp_path, project=False)}
    assert found["crlf-manual"]["model_invocation"] is False
