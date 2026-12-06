"""The fake ssh shared by the SSH workbench tests: an executable script on PATH that parses options like ssh
does, then runs the remote command locally the way sshd runs it (a new session, HOME = a tmp remote home, stdio
relayed over pipes), logging every call. It never reads ~/.ssh and never opens a network connection."""
from __future__ import annotations

import json
from pathlib import Path
from freehand.runtime import remote

FAKE = Path(__file__).parent / "fake_ssh.py"


class FakeSsh:
    def __init__(self, home: Path, log: Path) -> None:
        self.home = home
        self.log = log

    def entries(self) -> list[dict]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines() if line.strip()]

    def commands(self) -> list[str]:
        return [e["command"] for e in self.entries()]

    def child_pid(self, command: str) -> int:
        """The fake ssh's child pid of the most recent call whose remote command is *command*."""
        for e in reversed(self.entries()):
            if e["command"] == command:
                return int(e["pid"])
        raise AssertionError(f"no fake ssh call with command {command!r}")

    def uploads(self) -> list[dict]:
        """The transcript-mirror uploads (Freehand's own fixed script)."""
        return [e for e in self.entries() if e["command"].startswith('sh -c \'umask 077')]


def probe(fake_ssh: FakeSsh, path: str = "~/work") -> dict[str, str]:
    (fake_ssh.home / "work").mkdir(exist_ok=True)
    return remote.probe("devbox", path)
