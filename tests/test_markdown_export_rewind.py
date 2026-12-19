"""Markdown export shows the conversation a rewind left, as the terminal, the web page and the HTML export do."""
from __future__ import annotations

import json

from markdown_it import MarkdownIt

from freehand import session


def saved_session(tmp_path, entries):
    saved = session.create(tmp_path, interactive=True)
    (saved / "log").mkdir(exist_ok=True)
    (saved / ".state").mkdir(exist_ok=True)
    (saved / ".state" / "meta.json").write_text('{"model_calls": 2}')
    (saved / "log" / "journal.jsonl").write_text("\n".join(json.dumps(item) for item in entries))
    return saved


def texts(markdown):
    """The text of every block in reading order, leaving out the session line whose path and date change per run."""
    inline = [token.content for token in MarkdownIt().parse(markdown) if token.type == "inline"]
    return [inline[0], *inline[2:]]


def test_markdown_export_leaves_out_what_a_rewind_took_back(tmp_path):
    saved = saved_session(tmp_path, [
        {"kind": "user", "text": "Keep this question"},
        {"kind": "assistant", "text": "Keep this answer"},
        {"kind": "user", "text": "Abandoned question"},
        {"kind": "assistant", "text": "Abandoned answer"},
        {"kind": "rewind", "users": 1},
        {"kind": "user", "text": "Replacement question"},
        {"kind": "assistant", "text": "Replacement answer"},
    ])
    assert texts(session.export_markdown(saved)) == [
        saved.name, "You", "Keep this question", "Model", "Keep this answer",
        "You", "Replacement question", "Model", "Replacement answer",
        "2 model calls · 0 tool calls · input 0 tokens (0% cached) · output 0 · $0.00 at API prices"]


def test_markdown_export_applies_each_rewind_in_turn(tmp_path):
    saved = saved_session(tmp_path, [
        {"kind": "user", "text": "First"},
        {"kind": "assistant", "text": "First answer"},
        {"kind": "rewind", "users": 1},
        {"kind": "user", "text": "Second"},
        {"kind": "assistant", "text": "Second answer"},
        {"kind": "rewind", "users": 0},
        {"kind": "user", "text": "Fresh start"},
        {"kind": "assistant", "text": "Fresh answer"},
    ])
    assert texts(session.export_markdown(saved)) == [
        saved.name, "You", "Fresh start", "Model", "Fresh answer",
        "2 model calls · 0 tool calls · input 0 tokens (0% cached) · output 0 · $0.00 at API prices"]


def test_markdown_export_takes_a_rewound_commands_output_with_it(tmp_path):
    out = tmp_path / "t001_c1.txt"
    out.write_text("$ echo gone\nGONE\n[exit 0, 0.0s]\n")
    saved = saved_session(tmp_path, [
        {"kind": "user", "text": "Run it"},
        {"kind": "tool_call", "tool": "bash", "args": json.dumps({"command": "echo gone"})},
        {"kind": "tool_result", "tool": "bash", "exit_code": 0, "duration_s": 0.0, "output": str(out)},
        {"kind": "assistant", "text": "Ran it"},
        {"kind": "rewind", "users": 0},
        {"kind": "user", "text": "Instead say hi"},
        {"kind": "assistant", "text": "hi"},
    ])
    markdown = session.export_markdown(saved)
    assert texts(markdown) == [
        saved.name, "You", "Instead say hi", "Model", "hi",
        "2 model calls · 0 tool calls · input 0 tokens (0% cached) · output 0 · $0.00 at API prices"]


def test_markdown_export_keeps_a_queued_message_before_the_rewind_and_drops_a_later_one(tmp_path):
    """A rewind's *users* counts the person's own messages only, as in the timeline the terminal and web show."""
    saved = saved_session(tmp_path, [
        {"kind": "user", "text": "First"},
        {"kind": "assistant", "text": "A1"},
        {"kind": "user", "text": "Queued before", "queued": True},
        {"kind": "assistant", "text": "A2"},
        {"kind": "user", "text": "Second"},
        {"kind": "user", "text": "Queued after", "queued": True},
        {"kind": "assistant", "text": "A3"},
        {"kind": "rewind", "users": 1},
        {"kind": "user", "text": "Third"},
        {"kind": "assistant", "text": "A4"},
    ])
    texts_out = texts(session.export_markdown(saved))
    assert "Queued before" in texts_out and "A2" in texts_out
    assert "Queued after" not in texts_out and "A3" not in texts_out and "Second" not in texts_out
    assert texts_out[-5:-1] == ["You", "Third", "Model", "A4"]


def test_markdown_export_closes_a_rewound_command_that_never_got_a_result(tmp_path):
    """The command's fence was still open when the rewind took the message back: nothing may be appended into it."""
    saved = saved_session(tmp_path, [
        {"kind": "user", "text": "Run it"},
        {"kind": "tool_call", "tool": "bash", "args": json.dumps({"command": "sleep 10"})},
        {"kind": "rewind", "users": 0},
        {"kind": "user", "text": "Say hi instead"},
        {"kind": "assistant", "text": "hi"},
    ])
    markdown = session.export_markdown(saved)
    assert texts(markdown)[:5] == [saved.name, "You", "Say hi instead", "Model", "hi"]
    assert [t.content for t in MarkdownIt().parse(markdown) if t.type == "fence"] == []
