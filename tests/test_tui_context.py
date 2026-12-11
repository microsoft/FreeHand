"""The terminal's looks into the context: /context view (what fills it) and /context edits (what an edit did)."""
from __future__ import annotations

import io

from rich.console import Console

from fakes import FakeResponses, say
from freehand import contextlog, session, ui
from repl_driver import Driver, wait_until
from test_contextlog import SAID, edited_session


def text_of(renderable, width=100):
    buf = io.StringIO()
    Console(file=buf, force_terminal=False, width=width, highlight=False).print(renderable)
    return buf.getvalue()


def test_a_small_change_in_a_large_context_still_shows_on_the_bar():
    bar = ui.share_bar([(5000, "rule", False), (3, "warn", True), (5000, "rule", False)], 40)
    styles = [str(span.style) for span in bar.spans]
    assert bar.plain == "█" * 40 and styles.count("warn") == 1 and styles.index("warn") in (19, 20)
    assert ui.share_bar([], 40).plain == "" and ui.share_bar([(1, "ok", False)], 0).plain == ""


def test_the_context_view_says_what_fills_the_context_and_which_items_are_largest():
    items = [{"role": "user", "content": "hello"},
             {"type": "function_call", "call_id": "c1", "name": "bash", "arguments": '{"command": "cat big.log"}'},
             {"type": "function_call_output", "call_id": "c1", "output": "log line\n" * 400},
             {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Read it."}]}]
    out = text_of(ui.context_view(contextlog.items_now(items, 2000), 2000, 8000, 96))
    assert "4 items · about 2.0K tokens of 8.0K (25%)" in out
    assert "● You" in out and "● Commands" in out and "● Output 1.9K" in out and "● The model" in out
    largest = out.split("Largest items")[1].splitlines()
    assert largest[1].split()[:3] == ["#3", "Output", "1.9K"] and "log line log line" in largest[1]
    assert "/context edits" in out


def test_an_edit_is_shown_with_its_bars_what_the_model_said_and_the_diff(tmp_path):
    d = edited_session(tmp_path)
    out = text_of(ui.edit_view(contextlog.detail(d, 1), 96))
    lines = out.splitlines()
    assert lines[0].startswith("Edit 1 of 1 · turn 2 · The model, while working · ")
    before, after = (next(line for line in lines if line.startswith(word)) for word in ("before", "after"))
    assert before.count("█") > after.count("█") > 0                       # on one scale: the context got smaller
    assert "1 changed · " in out and " unchanged · -" in out
    assert "What the model said before it edited" in out and "│ " + SAID in out
    assert "$ python3 - " in out and "… 5 more lines" in out               # the command, cut to how it starts
    assert "Output · changed · " in out and "-line 1 " in out and "+[listing trimmed]" in out
    assert "more removed lines" in out and "-line 150" not in out
    assert lines[-1] == "/context edits 1 full shows every line"
    whole = text_of(ui.edit_view(contextlog.detail(d, 1, full=True), 96, full=True))
    assert "-line 150" in whole and "more removed lines" not in whole and "full shows every line" not in whole


def test_context_edits_picks_an_edit_newest_first_and_context_view_looks_inside(tmp_path):
    d = edited_session(tmp_path, edits=2)
    drv = Driver(d, tmp_path)
    try:
        drv.send("/context edits\r")
        wait_until(lambda: drv.app.asking == "Context edits", what="the list of edits")
        drv.send("\r")                                                     # the newest is the one offered
        wait_until(lambda: "Edit 2 of 2" in drv.out, what="the second edit")
        assert "+[rows trimmed]" in drv.out and "[listing trimmed]" not in drv.out
        drv.send("/context edits 1 full\r")
        wait_until(lambda: "Edit 1 of 2" in drv.out, what="the first edit")
        wait_until(lambda: "-line 150" in drv.out and "+[listing trimmed]" in drv.out, what="its whole diff")
        drv.send("/context edits 7\r")
        wait_until(lambda: "No edit 7: this session has 2." in drv.out, what="the missing edit")
        drv.send("/context view\r")
        wait_until(lambda: "Largest items" in drv.out, what="the context view")
        drv.send("/context sideways\r")
        wait_until(lambda: "/context edits [N | last] [full]" in drv.out, what="what /context takes")
    finally:
        drv.quit()


def test_context_edits_says_so_when_nothing_was_edited(tmp_path):
    srv = FakeResponses([[say("Hi.")]])
    try:
        session.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        drv.turn("hello")
        drv.send("/context edits last\r")
        wait_until(lambda: "Nobody has edited the context in this session yet" in drv.out, what="the note")
        drv.quit()
    finally:
        srv.close()
