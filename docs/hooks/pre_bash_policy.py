#!/usr/bin/env python3
"""An example `pre_bash` hook for Freehand: refuse the commands that match rules you choose.

Copy this file, edit RULES, and add it to ~/.freehand/config.json:

    {"hooks": {"pre_bash": ["python3 ~/.freehand/hooks/pre_bash_policy.py"]}}

Freehand runs it before each command, with the command in a JSON event on stdin. Exit status 0 lets the command run;
1 refuses it, and what this script writes to stderr is the reason the model is given.

It matches the text of the command, so it is a guardrail against mistakes, not a security boundary: a command can
hide what it does from a pattern (a variable, `eval`, a script written first). For code you do not trust, run
Freehand in a container (docs/container.md). See docs/hooks.md. Standard library only.
"""
import json
import re
import sys

# (pattern, reason): a regular expression searched for anywhere in the command, and what the model is told.
# These are examples to edit, not a recommended policy.
RULES = [
    (r"\bgit\s+push\b",
     "Pushing is left to the person: commit and stop."),
    (r"169\.254\.169\.254|metadata\.google\.internal",
     "Cloud metadata addresses are off limits."),
    (r"\.freehand/auth\.json",
     "Freehand's sign-in file is not for commands."),
    (r"\brm\s+(-\w+\s+)*-\w*[rR]\w*\s+(-\w+\s+)*(/|~/?|\$HOME/?)(\s|$)",
     "Removing / or the home folder is refused."),
]


def main() -> int:
    try:
        event = json.load(sys.stdin)
    except ValueError:
        # Freehand always sends JSON; anything else means this script is wired up wrongly, so refuse.
        print("pre_bash_policy: the event on stdin is not JSON", file=sys.stderr)
        return 1
    command = str(event.get("command") or "")
    for pattern, reason in RULES:
        if re.search(pattern, command):
            print(reason, file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
