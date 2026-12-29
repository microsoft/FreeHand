"""Exercise the optional skill's bash example with a parent and child on the same fake provider."""
import json
import shlex
import shutil
import sys
from pathlib import Path

from fakes import FakeResponses, call, say
from freehand import cli, session, usercommands
from freehand.runtime.agent import Agent

SKILL = Path(__file__).resolve().parents[1] / "skills" / "subagents" / "SKILL.md"


def example():
    return SKILL.read_text(encoding="utf-8").split("```bash\n", 1)[1].split("```", 1)[0]


def test_subagents_requires_install_and_explicit_invocation(tmp_path, isolated_home):
    request = "/subagents Review the diff."
    assert usercommands.expand(tmp_path, request) is None
    installed = isolated_home / "skills" / "subagents"
    shutil.copytree(SKILL.parent, installed)
    assert "<skills>" not in session.context_block(tmp_path)
    expanded = usercommands.expand(tmp_path, request)
    assert str(installed / "SKILL.md") in expanded and expanded.endswith("Review the diff.")


def test_subagent_uses_a_fresh_session_and_returns_only_the_result(tmp_path, isolated_home, monkeypatch, capsys):
    shutil.copytree(SKILL.parent, isolated_home / "skills" / "subagents")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FREEHAND_SUBAGENT", raising=False)
    # Use the interpreter under test rather than another Freehand installation on PATH.
    python = shlex.quote(Path(sys.executable).as_posix())
    command = f'freehand() {{ {python} -m freehand "$@"; }}\n' + example()
    srv = FakeResponses([
        [call("bash", 1, command=command)],
        [call("bash", 1, command=command)],  # A child trying the same recipe must not start a grandchild.
        [say("Missing empty input test.")],
        [say("Verified the finding.")],
    ])
    try:
        session.save_setting("api_base", srv.url)
        assert cli.main(["-p", "/subagents Check coverage."]) == 0
    finally:
        srv.close()
    assert capsys.readouterr().out.strip() == "Verified the finding."
    parent, child, child_after, parent_after = srv.requests
    assert "Use the `subagents` skill" in parent["input"][0]["content"][0]["text"]
    task = child["input"][0]["content"][0]["text"]
    assert "empty inputs" in task and "Check coverage." not in task and "<skills>" not in task
    assert len(session.for_cwd(tmp_path, interactive_only=False)) == 2

    def output(request):
        return next(i["output"] for i in request["input"] if i.get("type") == "function_call_output")

    assert "[exit 2," in output(child_after)
    line, exit_status = output(parent_after).splitlines()
    result = json.loads(line)
    assert result["type"] == "result" and result["status"] == "done" and "[exit 0," in exit_status
    assert result["summary"] == "Missing empty input test."
    assert session.info(Path(result["session"]))["title"].startswith("Subagent: Check the diff")


def test_subagent_example_does_not_hide_child_failure_behind_tail(tmp_path):
    agent = Agent(tmp_path / "session")
    agent.cfg["workdir"] = str(tmp_path)
    command = 'unset FREEHAND_SUBAGENT\nfreehand() { return 130; }\n' + example()
    assert "[exit 130," in agent.tool_bash({"command": command}, 1)
