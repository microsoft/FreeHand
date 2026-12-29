"""The arrow-key picker, pasted text and images, the clipboard, Markdown without padding, and the HTML export."""
from __future__ import annotations

import io
import re
import subprocess
import sys
import threading

import pytest
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from rich.console import Console

from fakes import FakeResponses, call, say
from freehand import export, inputs, session, style, tui, ui

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
STYLE = style.pt_style(style.PALETTES["dark"])


def pick(keys, rows, **kw):
    with create_pipe_input() as inp:
        inp.send_text(keys)
        return tui.select("Pick", rows, style=STYLE, input=inp, output=DummyOutput(), **kw)


def test_select_moves_with_arrows_filters_by_typing_and_cancels():
    rows = [("one", "a"), ("two", "b"), ("three", "c")]
    assert pick("\x1b[B\r", rows) == 1
    assert pick("\x1b[B\x1b[B\x1b[B\x1b[A\r", rows) == 1
    assert pick("thr\r", rows) == 2
    assert pick("\x1b", rows) is None
    assert pick("\r", rows, initial=2) == 2


def test_pasted_text_and_images_become_placeholders_that_expand_when_sent(tmp_path):
    (tmp_path / "shot.png").write_bytes(PNG)
    app = ui.Interactive(session.create(tmp_path, interactive=True), tmp_path, pt_output=DummyOutput())
    long = "\n".join(f"line {i}" for i in range(30))
    token = app.on_paste(long)
    assert token == "[Pasted text #1 +30 lines] "
    assert app.on_paste("short paste") == "short paste"
    assert app.on_paste(f"'{tmp_path / 'shot.png'}'") == "[Image #1] "      # a dragged file
    app.images[2] = ("clipboard", PNG)
    text, images, labels, problems = app.compose(f"look {token}and [Image #1] [Image #2] [Image #9]")
    assert text.startswith("look line 0\n") and "line 29" in text and "[Image #1]" in text
    assert [label for label, _ in images] == ["shot.png", "clipboard"] and not problems
    assert labels[0].startswith("[Image #1] shot.png")


def test_clipboard_image_on_macos(monkeypatch):
    def fake_run(args, **kw):
        if args[0] == "osascript" and "PNGf" in args[2]:
            path = re.search(r'POSIX file "(.*?)"', args[2]).group(1)
            open(path, "wb").write(PNG)
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert inputs.clipboard_image() == PNG
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 0, b"", b""))
    assert inputs.clipboard_image() is None


def test_replies_have_no_padding_around_them():
    buf = io.StringIO()
    r = ui.Renderer(Console(file=buf, force_terminal=False, width=60))
    r.write("Intro.\n\n- a\n- b\n\n| x | y |\n|---|---|\n| 1 | 2 |\n", "text")
    r.close_line()
    lines = buf.getvalue().split("\n")
    assert lines[0] == " ├─ Intro." and all(line == line.rstrip() for line in lines)
    assert "\n\n\n" not in buf.getvalue()


def test_html_export_has_messages_commands_output_and_images(tmp_path):
    srv = FakeResponses([[say("Let me check."), call("bash", 1, command="echo from-the-command")], [say("All **good**.")]])
    try:
        session.save_setting("api_base", srv.url)
        d = session.create(tmp_path, interactive=True)
        app = ui.Interactive(d, tmp_path, pt_output=DummyOutput())
        app.send("what is <here>?", [("clipboard", PNG)])
    finally:
        srv.close()
    page = export.export_html(d)
    assert page.startswith("<!doctype html>") and "what is &lt;here&gt;?" in page
    assert "Let me check." in page and "<strong>good</strong>" in page
    assert "echo from-the-command" in page and "from-the-command\n" not in page.split("<code>")[0]
    assert re.search(r"<pre class=\"out\">from-the-command</pre>", page)
    assert "data:image/png;base64," in page and "2 model calls · 1 tool call · " in page


def test_replay_keeps_long_replies_and_pasted_context_tags(tmp_path):
    import json
    long_reply = "很长的回答。" * 400                                         # far past the old 3000-character cut
    pasted = "这啥\n{\"input\": \"<context>x</context>\\n\\n本机有个项目\"}"
    from freehand.runtime.agent import Agent
    srv = FakeResponses([[say(long_reply)], [say("ok")]])
    try:
        session.save_setting("api_base", srv.url)
        d = session.create(tmp_path, interactive=True)
        agent = Agent(d)
        agent.start()
        agent.submit("first")
        agent.submit(pasted)
    finally:
        srv.close()
    entries = list(export.timeline(d))
    assert [e["text"] for e in entries if e["kind"] == "assistant"][0] == long_reply
    assert [e["text"] for e in entries if e["kind"] == "user"][-1] == pasted                # not cut at its </context>
    # a journal written before this version: the arguments' JSON cut at 3000 characters, Chinese escaped
    old = json.dumps({"kind": "tool_call", "tool": "finish", "args": json.dumps({"summary": long_reply})[:3000], "ts": 0, "turn": 1})
    (d / "log" / "journal.jsonl").write_text(old + "\n", encoding="utf-8")
    (d / "transcript.json").write_text(json.dumps({"items": [{"type": "function_call", "call_id": "c1", "name": "finish",
                                                              "arguments": json.dumps({"summary": long_reply})}]}),
                                       encoding="utf-8")
    restored = [e for e in export.timeline(d) if e["kind"] == "finish"][0]       # still whole in transcript.json
    assert restored["summary"] == long_reply and not restored["partial"]
    (d / "transcript.json").write_text('{"items": []}', encoding="utf-8")            # edited away by the model
    cut = [e for e in export.timeline(d) if e["kind"] == "finish"][0]
    assert cut["partial"] and long_reply.startswith(cut["summary"]) and len(cut["summary"]) > 400
    buf = io.StringIO()
    r = ui.Renderer(Console(file=buf, width=100))
    r.replay(cut)
    assert "not kept in the log" in buf.getvalue()


def test_a_paste_without_text_attaches_the_clipboard_image_or_says_why_not(tmp_path, monkeypatch):
    """Cmd+V on a copied screenshot: VS Code's terminal pastes the clipboard's text, which is none (#1249)."""
    app = ui.Interactive(session.create(tmp_path, interactive=True), tmp_path, pt_output=DummyOutput())
    messages = []
    monkeypatch.setattr(app, "flash", messages.append)
    monkeypatch.setattr(ui.sys, "platform", "darwin")
    monkeypatch.setattr(inputs, "clipboard_image", lambda: PNG)
    assert app.on_paste("") == "[Image #1] " and app.images[1] == ("clipboard", PNG) and not messages

    monkeypatch.setattr(inputs, "clipboard_image", lambda: None)
    assert app.on_paste("") == "" and len(app.images) == 1
    assert messages == ["Nothing to paste: no text or image on the clipboard"]          # Cmd+V is what they pressed
    assert app.on_paste(" ") == " " and len(messages) == 1                              # a pasted space is text

    def broken():
        raise inputs.ClipboardError("osascript did not answer")
    monkeypatch.setattr(inputs, "clipboard_image", broken)
    assert app.on_paste("") == "" and "no image could be read (osascript did not answer)" in messages[-1]
    assert app.paste_image() is None and messages[-1] == "Could not read the clipboard (osascript did not answer)"


def test_an_empty_paste_in_the_terminal_puts_the_image_in_the_input(tmp_path, monkeypatch):
    from repl_driver import Driver, wait_until
    monkeypatch.setattr(inputs, "clipboard_image", lambda: PNG)
    srv = FakeResponses([[say("unused")]])
    session.save_setting("api_base", srv.url)
    drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
    try:
        prompt = drv.app.prompt
        drv.send("look at \x1b[200~\x1b[201~")
        wait_until(lambda: prompt.buffer.text == "look at [Image #1] ")
        monkeypatch.setattr(inputs, "clipboard_image", lambda: None)
        drv.send("\x1b[200~\x1b[201~")
        wait_until(lambda: prompt.flash_text.startswith("Nothing to paste"))
        assert prompt.buffer.text == "look at [Image #1] "
        drv.send("\x15")                                                                # Ctrl-D quits on an empty input
        wait_until(lambda: not prompt.buffer.text)
    finally:
        drv.quit()


def test_a_clipboard_that_cannot_be_read_is_not_an_empty_one(monkeypatch):
    def slow(args, **kw):
        raise subprocess.TimeoutExpired(args, kw.get("timeout"))

    def absent(args, **kw):
        raise FileNotFoundError(2, "No such file or directory", args[0])

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(inputs.ClipboardError, match="osascript did not answer"):
        inputs.clipboard_image()
    monkeypatch.setattr(subprocess, "run", absent)
    with pytest.raises(inputs.ClipboardError, match="osascript"):
        inputs.clipboard_image()
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(inputs.shutil, "which", lambda name: None)
    with pytest.raises(inputs.ClipboardError, match="xclip"):
        inputs.clipboard_image()
    monkeypatch.setattr(inputs.shutil, "which", lambda name: "/usr/bin/xclip" if name == "xclip" else None)
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 0, "TARGETS\n", ""))
    assert inputs.clipboard_image() is None                                             # read, and no image on it


def test_no_image_hint_does_not_suggest_mac_shortcuts_on_windows(monkeypatch):
    from types import SimpleNamespace
    messages = []
    monkeypatch.setattr(inputs, 'clipboard_image', lambda: None)
    monkeypatch.setattr(ui, 'sys', SimpleNamespace(platform='win32'))
    assert ui.Interactive.paste_image(SimpleNamespace(flash=messages.append)) is None
    assert 'Cmd' not in messages[0] and 'image' in messages[0]


TABBED = dict(tabs=["Work", "Home", "Lab"], tab_of=[0, 0, 1, 1, 1, 2], across="All connections")
TAB_ROWS = [("gpt", "current"), ("mini", ""), ("opus", ""), ("sonnet", ""), ("haiku", ""), ("llama", "")]


def test_select_tabs_show_one_list_at_a_time_and_arrows_move_between_them():
    assert pick("\r", TAB_ROWS, **TABBED) == 0
    assert pick("\x1b[C\r", TAB_ROWS, **TABBED) == 2                 # → the next list starts at its first row
    assert pick("\t\x1b[B\x1b[B\r", TAB_ROWS, **TABBED) == 4         # Tab is → too
    assert pick("\x1b[B\x1b[B\x1b[B\r", TAB_ROWS, **TABBED) == 1     # ↓ stays inside the list in view
    assert pick("\x1b[D\r", TAB_ROWS, **TABBED) == 5                 # ← wraps to the last list
    assert pick("\x1b[Z\r", TAB_ROWS, **TABBED) == 5                 # Shift-Tab is ← too
    assert pick("\x1b[B\x1b[C\x1b[B\x1b[D\r", TAB_ROWS, **TABBED) == 1   # a list is returned to where it was left
    assert pick("\r", TAB_ROWS, tab=1, initial=3, **TABBED) == 3


def test_select_tabs_search_every_list_and_name_the_list_typed_in():
    typed = ("Use “{}”", "not listed")
    assert pick("son\r", TAB_ROWS, **TABBED) == 3                    # found in another list
    assert pick("lab\r", TAB_ROWS, **TABBED) == 5                    # a list's name finds its rows
    assert pick("son\x1b[C\r", TAB_ROWS, **TABBED) == 2              # → ends the search in the next list
    assert pick("so\x7f\x7f\x1b[B\r", TAB_ROWS, **TABBED) == 1       # an emptied search is the list in view again
    assert pick("zeta\r", TAB_ROWS, typed=typed, **TABBED) == ("zeta", 0)
    assert pick("\x1b[Copus-x\r", TAB_ROWS, typed=typed, **TABBED) == ("opus-x", 1)
    assert pick("zeta\r", TAB_ROWS, typed=typed) == "zeta"           # without lists a typed name is as it was
    assert pick("\x1b[C\r", TAB_ROWS, tabs=["Only"], tab_of=[0] * 6) == 0   # one list has nothing to move between


def test_picker_body_draws_the_tabs_the_search_and_an_empty_list():
    def text(**kw):
        return "".join(t for _, t in tui.picker_body("Model", TAB_ROWS, kw.pop("shown", [2, 3, 4]), 2, 60, **kw))

    drawn = tui.picker_body("Model", TAB_ROWS, [2, 3, 4], 2, 60, tabs=(["Work", "Home", "Lab"], 1, "All"))
    assert [t for style, t in drawn if "band" in style and "selected" in style][0] == " Home "
    lines = text(tabs=(["Work", "Home", "Lab"], 1, "All")).splitlines()
    assert lines[1].split() == ["Work", "Home", "Lab"] and "gpt" not in "".join(lines)
    assert text(tabs=(["Work", "Home", "Lab"], None, "All connections")).splitlines()[1].strip() == "All connections"
    narrow = "".join(t for _, t in tui.tab_line([f"connection {i}" for i in range(9)], 4, 40))
    assert "connection 4" in narrow and narrow.strip().startswith("‹") and narrow.strip().endswith("›")
    assert all(tui.get_cwidth(line) <= 40 for line in narrow.splitlines())
    assert "no models here" in text(shown=[], tabs=(["Work", "Home"], 1, "All"), empty="no models here")
    assert "nothing matches" in text(shown=[])
    small = text(tabs=(["Work", "Home", "Lab"], 1, "All"), subtitle="what it is for", height=6)
    assert "Home (2/3)" in small and "what it is for" not in small


def test_jumping_to_a_message_does_not_deadlock_with_output_being_printed():
    log = tui.ScreenLog()
    console = tui.LogConsole(Console(file=io.StringIO(), force_terminal=True, width=80), log)
    jump = threading.Thread(target=log.to_mark, args=(-1,), daemon=True)
    with console.lock:                   # as print_() and redraw_from() do before writing to the log
        jump.start()
        jump.join(0.2)                   # it waits here for the console's lock
        got = log.lock.acquire(timeout=2)
        if got:
            log.lock.release()
    jump.join(2)
    assert got and not jump.is_alive()


def test_a_link_whose_words_are_its_address_is_shown_once():
    buf = io.StringIO()
    Console(file=buf, force_terminal=False, width=100).print(
        ui.Md("In [app/main.py](app/main.py) and [`a b.py`](a%20b.py), see [docs](https://x.dev) or <https://y.dev>."))
    assert buf.getvalue().strip() == "In app/main.py and a b.py, see docs (https://x.dev) or https://y.dev."
