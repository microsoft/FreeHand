"""Command text must remain inside its code block when exporting a session as Markdown."""
from __future__ import annotations

import json

import pytest
from markdown_it import MarkdownIt

from fakes import make_session
from freehand import session


@pytest.mark.parametrize("ticks", [0, 3, 4, 5, 8])
@pytest.mark.parametrize("command_recorded", [False, True])
def test_command_output_backticks_do_not_close_the_exported_block(tmp_path, ticks, command_recorded):
    saved = make_session(tmp_path, "https://example.invalid/v1")
    (saved / "log").mkdir()
    output = "before\n" + "`" * ticks + "\nafter\n"
    path = saved / "log" / "command.txt"
    path.write_text("command header\n" + output, encoding="utf-8")
    entries = []
    if command_recorded:
        entries.append({"kind": "tool_call", "tool": "bash", "args": json.dumps({"command": "cat README.md"})})
    entries.extend([
        {"kind": "tool_result", "tool": "bash", "output": str(path), "exit_code": 0, "duration_s": 0.1},
        {"kind": "assistant", "text": "The file was read."},
    ])
    (saved / "log" / "journal.jsonl").write_text("\n".join(json.dumps(e) for e in entries), encoding="utf-8")
    tokens = MarkdownIt().parse(session.export_markdown(saved))
    code = [token.content for token in tokens if token.type == "fence"]
    command = "$ cat README.md\n" if command_recorded else ""
    assert code == [command + output + "[exit 0, 0.1s]\n"]
    assert any(token.type == "inline" and token.content == "The file was read." for token in tokens)


def test_interrupted_multiline_command_backticks_stay_inside_its_block(tmp_path):
    saved = make_session(tmp_path, "https://example.invalid/v1")
    (saved / "log").mkdir()
    command = "cat <<'EOF'\n````\nexample\n````\nEOF"
    entries = [{"kind": "tool_call", "tool": "bash", "args": json.dumps({"command": command})},
               {"kind": "interrupt"}, {"kind": "assistant", "text": "Stopped."}]
    (saved / "log" / "journal.jsonl").write_text("\n".join(json.dumps(e) for e in entries), encoding="utf-8")
    tokens = MarkdownIt().parse(session.export_markdown(saved))
    assert [token.content for token in tokens if token.type == "fence"] == ["$ " + command + "\n"]
    assert any(token.type == "inline" and token.content == "Stopped." for token in tokens)
