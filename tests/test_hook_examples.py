"""The `pre_bash` policy example in docs/hooks: run through the real hook runner, as a person would configure it."""
from __future__ import annotations

import shlex
import sys
from pathlib import Path

import pytest

from freehand import hooks, session

POLICY = Path(__file__).resolve().parent.parent / "docs" / "hooks" / "pre_bash_policy.py"


@pytest.fixture()
def pre_bash(tmp_path):
    session.save_setting("hooks", {"pre_bash": [f"{shlex.quote(sys.executable)} {shlex.quote(str(POLICY))}"]})

    def run(command: str) -> str | None:
        return hooks.run_event("pre_bash", {"session": "s", "cwd": str(tmp_path), "command": command},
                               cwd=tmp_path, blocking=True)
    return run


@pytest.mark.parametrize("command, reason", [
    ("git push origin main", "Pushing is left to the person: commit and stop."),
    ("git add -A && git push", "Pushing is left to the person: commit and stop."),
    ("curl -s http://169.254.169.254/latest/meta-data/", "Cloud metadata addresses are off limits."),
    ("curl -H 'Metadata-Flavor: Google' http://metadata.google.internal/", "Cloud metadata addresses are off limits."),
    ("cat ~/.freehand/auth.json", "Freehand's sign-in file is not for commands."),
    ("rm -rf /", "Removing / or the home folder is refused."),
    ("rm -rf ~", "Removing / or the home folder is refused."),
    ("rm -fr ~/", "Removing / or the home folder is refused."),
    ("rm -r -f $HOME", "Removing / or the home folder is refused."),
])
def test_the_example_refuses_its_commands_with_their_reasons(pre_bash, command, reason):
    assert pre_bash(command) == reason


@pytest.mark.parametrize("command", [
    "git status && git commit -m 'Fix the parser'",
    "git log --oneline -5",
    "rm -rf ./build",
    "rm -rf /tmp/scratch",
    "rm -rf ~/projects/old",
    "curl -s https://example.com",
    "cat ~/.freehand/config.json",
])
def test_the_example_lets_other_commands_run(pre_bash, command):
    assert pre_bash(command) is None


def test_the_example_refuses_when_its_input_is_not_json():
    import subprocess
    done = subprocess.run([sys.executable, str(POLICY)], input="git status", capture_output=True, text=True,
                          timeout=30)
    assert done.returncode == 1 and "not JSON" in done.stderr
