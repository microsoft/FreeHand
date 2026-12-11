"""Slash commands that are messages: the person's own (a Markdown file each), the skills by name, and two that come
with Freehand (/init, /review). Typed as `/name more words`, they send their text to the model, with the words put
in at `$ARGUMENTS` (or after it). They decide nothing for the model: they are what the person would type, kept.

Where they are looked for, a later one replacing an earlier one of the same name:
  ~/.freehand/commands/NAME.md                     the person's own
  <repository>/.freehand/commands/NAME.md          the project's, in a folder the person trusts (as its skills)
A file may open with `---` lines holding `description: ...`, shown in the `/` menu."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from freehand import session
from freehand.runtime import auth

NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
BUILTIN = {
    "init": ("write an AGENTS.md for this repository",
             "Look through this repository and write an AGENTS.md at its root for coding agents that work here: "
             "how to set it up, build, lint and run the tests (the exact commands), how the code is laid out, and "
             "the conventions and rules that matter here. Keep it short and specific to this repository. If there "
             "is an AGENTS.md already, improve it rather than starting over.\n\n$ARGUMENTS"),
    "review": ("review the uncommitted changes",
               "Review my uncommitted changes (`git diff` and `git diff --staged`, and new files) as a careful "
               "reviewer would: bugs, missed cases, and anything that does not do what it seems to mean, most "
               "important first, each with the file and line. Do not change any file.\n\n$ARGUMENTS"),
}


def command_dirs(cwd: Path, project: bool = True) -> list[Path]:
    dirs = [auth.home() / "commands"]
    if project:
        cwd = cwd.resolve()
        for base in dict.fromkeys([session.git_root(cwd) or cwd, cwd]):
            dirs.append(base / ".freehand" / "commands")
    return dirs


def available(cwd: Path, project: bool = True, taken: Any = ()) -> list[dict[str, str]]:
    """Each command: name (without the /), description, kind ("builtin", "file" or "skill") and, for a file or a
    skill, its path. Names in *taken* (Freehand's own commands) are left out: those keep their meaning."""
    found: dict[str, dict[str, str]] = {}
    for name, (about, _) in BUILTIN.items():
        found[name] = {"name": name, "description": about, "kind": "builtin", "path": ""}
    for skill in session.skills(cwd, project):
        name = skill["name"].lower()
        if NAME.fullmatch(name):
            found[name] = {"name": name, "description": skill["description"][:200] or "a skill",
                           "kind": "skill", "path": skill["path"]}
    for root in command_dirs(cwd, project):
        try:
            files = sorted(root.glob("*.md")) if root.is_dir() else []
        except OSError:
            continue
        for f in files:
            name = f.stem.lower()
            if not NAME.fullmatch(name):
                continue
            text = session.read_regular_text(f, max_bytes=65536)
            if text is None:
                continue
            text = text[:20000]
            about = session.front_matter(text).get("description") or _first_line(text)
            found[name] = {"name": name, "description": " ".join(about.split())[:200], "kind": "file",
                           "path": str(f)}
    gone = {str(t).lstrip("/") for t in taken}
    return sorted((c for c in found.values() if c["name"] not in gone), key=lambda c: c["name"])


class CommandError(ValueError):
    """A slash command file or its expanded message exceeded safe limits."""


def _parse_invocation(text: str) -> tuple[str, str] | None:
    stripped = text.strip()
    if not stripped.startswith("/"):
        return None
    head, *tail = stripped.split(None, 1)
    name = head[1:].lower()
    if not NAME.fullmatch(name):
        return None
    return name, tail[0].strip() if tail else ""


def _apply_arguments(body: str, args: str, max_chars: int | None = None) -> str:
    if "$ARGUMENTS" in body:
        count = body.count("$ARGUMENTS")
        # Compute expanded length before replacing so repeated $ARGUMENTS cannot exhaust memory.
        total = len(body) + count * (len(args) - len("$ARGUMENTS"))
        if max_chars is not None and total > max_chars:
            raise CommandError(f"Expanded slash command exceeds {max_chars} characters.")
        body = body.replace("$ARGUMENTS", args)
    elif args:
        if max_chars is not None and len(body.rstrip()) + 2 + len(args) > max_chars:
            raise CommandError(f"Expanded slash command exceeds {max_chars} characters.")
        body = body.rstrip() + "\n\n" + args
    elif max_chars is not None and len(body.strip()) > max_chars:
        raise CommandError(f"Expanded slash command exceeds {max_chars} characters.")
    return body.strip()


def expand_builtin(text: str, taken: Any = (), *, max_chars: int | None = None) -> str | None:
    """Expand a built-in slash command without touching the filesystem."""
    parsed = _parse_invocation(text)
    if parsed is None:
        return None
    name, args = parsed
    gone = {str(t).lstrip("/") for t in taken}
    if name not in BUILTIN or name in gone:
        return None
    return _apply_arguments(BUILTIN[name][1], args, max_chars=max_chars)


def expand(cwd: Path, text: str, project: bool = True, taken: Any = (),
           *, max_bytes: int | None = None, max_chars: int | None = None) -> str | None:
    """The message a `/name words` stands for, or None when no such command is here."""
    parsed = _parse_invocation(text)
    if parsed is None:
        return None
    name, args = parsed
    command = next((c for c in available(cwd, project, taken) if c["name"] == name), None)
    if command is None:
        return None
    if command["kind"] == "builtin":
        body = BUILTIN[name][1]
    elif command["kind"] == "skill":
        body = f"Use the `{name}` skill: read {command['path']} first and follow it.\n\n$ARGUMENTS"
    else:
        try:
            raw = session.read_regular_text(Path(command["path"]), max_bytes=max_bytes, truncate=False)
        except ValueError:
            raise CommandError(f"Command /{name} exceeds {max_bytes} bytes.") from None
        if raw is None:
            return None
        body = _without_front_matter(raw)
    return _apply_arguments(body, args, max_chars=max_chars)


def _without_front_matter(text: str) -> str:
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        for i, line in enumerate(lines[1:], 1):
            if line.strip() == "---":
                return "\n".join(lines[i + 1:])
    return text


def _first_line(text: str) -> str:
    for line in _without_front_matter(text).splitlines():
        if line.strip():
            return line.strip().lstrip("#").strip()
    return ""
