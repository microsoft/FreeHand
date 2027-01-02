"""The terminal's look and its commands: the logo's colours, the welcome, what a turn leaves on screen, the input
area at narrow widths, signing in from inside a session, and /mcp, /diff, /copy, /help and /status."""
from __future__ import annotations

import os
import io
import json
import stat
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from prompt_toolkit.data_structures import Point, Size
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.output.plain_text import PlainTextOutput
from prompt_toolkit.utils import get_cwidth
from rich.console import Console
from rich.text import Text

from fakes import FakeResponses, call, say
from repl_driver import Driver, wait_until
from test_mcp import STDIO_SERVER
from freehand import brand, meter, session, style, tui, ui
from freehand.runtime import auth, providers

DARK, LIGHT = style.PALETTES["dark"], style.PALETTES["light"]
GROUND = {"dark": "#0B0B0C", "light": "#F5F5F2"}                  # the logo kit's ink and paper


class Sized(DummyOutput):
    def __init__(self, columns: int) -> None:
        self.columns = columns

    def get_size(self) -> Size:
        return Size(rows=40, columns=self.columns)


class Session(Driver):
    """A Driver that does not wait for the input: a session may open on a question (the ways to sign in)."""

    def __init__(self, session_dir, cwd):
        self._pipe = create_pipe_input()
        self.inp = self._pipe.__enter__()
        self.buf = io.StringIO()
        self.app = ui.Interactive(session_dir, cwd, console=Console(file=self.buf, force_terminal=False, width=120),
                                  pt_input=self.inp, pt_output=DummyOutput())
        self.rc = None
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def asked(self, title):
        wait_until(lambda: self.app.asking == title, what=f"the question {title!r}")

    def back(self):
        wait_until(lambda: self.app.asking is None and self.app.prompt is not None and self.app.prompt.app.is_running,
                   what="the input")


def said(drv, text, what=None):
    wait_until(lambda: text in drv.out, what=what or f"{text!r} on screen")


def plain(frags):
    return "".join(t for _, t in frags)


def contrast(a: str, b: str) -> float:
    def lum(c):
        r, g, b = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4
                   for x in (int(c[i:i + 2], 16) / 255 for i in (1, 3, 5))]
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_a_link_in_a_reply_has_the_browsers_link_colour_and_not_the_accent(monkeypatch):
    monkeypatch.setenv("COLORTERM", "truecolor")
    monkeypatch.delenv("PROMPT_TOOLKIT_COLOR_DEPTH", raising=False), monkeypatch.delenv("NO_COLOR", raising=False)
    for p in style.PALETTES.values():
        link = style.rich_theme(p).styles["markdown.link"]
        assert link.color.triplet.hex == p["link"].lower() != p["accent"].lower() and link.underline
    web = (Path(style.__file__).parent / "web" / "app.css").read_text(encoding="utf-8")
    assert f"--link: {LIGHT['link'].lower()};" in web and f"--link: {DARK['link'].lower()};" in web


def test_the_palette_is_drawn_as_it_is_where_the_terminal_draws_every_colour(monkeypatch):
    from prompt_toolkit.output import ColorDepth
    monkeypatch.delenv("PROMPT_TOOLKIT_COLOR_DEPTH", raising=False), monkeypatch.delenv("NO_COLOR", raising=False)

    def screen() -> ColorDepth:
        return input_area(80, []).app.color_depth

    monkeypatch.delenv("COLORTERM", raising=False)                # not said: what the output takes itself, as before
    assert style.colour_depth() is None and not style.true_colour()
    assert screen() == input_area(80, []).app.output.get_default_color_depth() != ColorDepth.TRUE_COLOR
    for said in ("truecolor", "24bit"):
        monkeypatch.setenv("COLORTERM", said)
        assert style.colour_depth() == screen() == ColorDepth.TRUE_COLOR and style.true_colour()
    monkeypatch.setenv("PROMPT_TOOLKIT_COLOR_DEPTH", "DEPTH_8_BIT")                     # what a person set wins
    assert style.colour_depth() == screen() == ColorDepth.DEPTH_8_BIT and not style.true_colour()
    monkeypatch.delenv("PROMPT_TOOLKIT_COLOR_DEPTH"), monkeypatch.setenv("NO_COLOR", "1")
    assert style.colour_depth() == ColorDepth.DEPTH_1_BIT and not style.true_colour()


def test_a_link_among_256_colours_is_one_of_them_and_not_the_darker_neighbour(monkeypatch):
    monkeypatch.delenv("COLORTERM", raising=False), monkeypatch.delenv("PROMPT_TOOLKIT_COLOR_DEPTH", raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    steps = {"00", "5f", "87", "af", "d7", "ff"}                  # the colour cube of the 256: drawn exactly as named
    for p in style.PALETTES.values():
        link = style.rich_theme(p).styles["markdown.link"].color.triplet.hex
        assert link == p["link256"].lower() != p["link"].lower() and {link[1:3], link[3:5], link[5:7]} <= steps
    assert DARK["link256"] == "#00AFD7"        # #0096AF would be drawn as #0087AF, a fifth darker than the browser's


# ---- the logo's colours ------------------------------------------------------------------------------------------ #
def test_both_palettes_follow_the_logo_and_every_colour_can_be_read():
    assert meter.spectrum(DARK) == "#FFC42E #FF8A2A #FF4A4A #FF4D8D #D43DD0 #7A4DFF #3A78FF #22C3F3".split()
    assert DARK["accent"] == "#A48BFF" and LIGHT["accent"] == "#6B3FF2"         # what a person acts on is violet
    assert DARK["shell"] == "#FF4D8D" and LIGHT["shell"] == "#D92A5E"           # the shell's $ is pink
    assert DARK["link"] == "#0096AF" and LIGHT["link"] == "#007387"             # a link is the browser's teal
    assert set(DARK) == set(LIGHT)
    for name, p in style.PALETTES.items():
        for role in ("text", "dim", "accent", "link", "link256", "ok", "err", "warn", "code", "shell", "str", "num"):
            assert contrast(p[role], GROUND[name]) >= 4.0, (name, role)
            assert contrast(p[role], p["band"]) >= 3.5, (name, role, "on the band")
        assert contrast(p["add"], p["add_bg"]) >= 4.0 and contrast(p["del"], p["del_bg"]) >= 4.0
        assert contrast(p["text"], p["add_bg"]) >= 7 and contrast(p["text"], p["del_bg"]) >= 7
        assert 1.5 <= contrast(p["rule"], GROUND[name]) < contrast(p["dim"], GROUND[name])   # there, and quiet
        assert all(contrast(c, GROUND[name]) >= 2.0 for c in meter.spectrum(p)), name


def test_the_spectrum_is_for_the_mark_and_the_context_bar_is_one_calm_colour():
    stops = [c.lower() for c in meter.spectrum(DARK)]
    assert meter.ramp(stops, 0.5) == meter.blend(stops[3], stops[4], 0.5)        # through every stop, evenly
    assert meter.ramp(stops, -1) == stops[0] and meter.ramp(stops, 2) == stops[-1]
    for p in (DARK, LIGHT):
        bar = meter.footer(1.0, 24, p)
        assert {c.fg for c in bar[:24]} == {p["accent"].lower()}                 # full: every cell, in the accent
        half = meter.footer(0.5, 24, p)
        assert {c.fg for c in half[:12]} == {p["accent"].lower()} and {c.fg for c in half[12:24]} == {p["rule"]}


def test_the_welcome_is_the_logos_f_the_name_and_the_slogan(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-in-the-environment")
    app = ui.Interactive(session.create(tmp_path, interactive=True), tmp_path, pt_output=DummyOutput())
    buf = io.StringIO()
    app.print_banner(Console(file=buf, force_terminal=False, width=80))
    lines = buf.getvalue().splitlines()
    assert len(lines) == len(brand.MARK) and all(get_cwidth(line) <= 80 for line in lines)
    assert all(mark in line for mark, line in zip(brand.MARK, lines))            # the f, a row each
    assert "Freehand  v" in lines[1] and lines[2].endswith("Give the model a freehand!")
    assert "gpt-6.1-sol" in lines[4] and "sandbox" not in lines[4] and lines[5].strip()
    assert all(len(a) == len(b) and all((x == " ") == (y == " ") for x, y in zip(a, b))
               for a, b in zip(brand.MARK, brand.ALONG))                         # a place on the stroke for each cell

    quiet = brand.slogan(DARK)                                                   # grey and slanted: no rainbow text
    assert not quiet.spans and quiet.style.italic and quiet.style.color.triplet.hex == DARK["dim"].lower()
    mark = brand.mark(LIGHT)
    assert mark[3].spans[0].style.color.triplet.hex == meter.ramp(meter.spectrum(LIGHT), 1 / 35)   # the left tip
    assert mark[3].spans[-1].style.color.triplet.hex == LIGHT["s8"].lower()                         # the right one

    narrow = io.StringIO()
    app.print_banner(Console(file=narrow, force_terminal=False, width=30))
    words = "\n".join(t.plain for t in brand.banner(DARK, "1.0", [Text("about")], drawn=False))
    for text in (narrow.getvalue(), words):                                      # no room, or no braille: the words
        assert "Freehand" in text and "Give the model a freehand!" in text
        assert not any(ch in text for row in brand.MARK for ch in row if ch != " ")


# ---- what a turn leaves on screen -------------------------------------------------------------------------------- #
def renderer(width=100, **kw):
    buf = io.StringIO()
    return ui.Renderer(Console(file=buf, force_terminal=False, width=width, highlight=False), **kw), buf


def test_a_failed_command_shows_the_end_of_its_output_and_a_long_one_says_how_to_see_the_rest():
    r, buf = renderer(live=True)
    r.user("build it")
    output = "\n".join(f"step {i}" for i in range(30)) + "\nerror: linker failed"
    for n in range(5):
        r("tool_start", {"name": "bash", "args": {"command": f"make target{n}"}})
        r("tool_end", {"name": "bash", "args": {"command": f"make target{n}"},
                       "result": (output if n == 0 else "") + "\n[exit 2, 3.0s]" if n < 4 else "fine\n[exit 0, 0.1s]"})
    r.close_turn(Text("done"))
    lines = buf.getvalue().splitlines()
    at = next(i for i, line in enumerate(lines) if "Ran 5 shell commands · 4 failed" in line)
    assert lines[at + 1].startswith(" │    $ make target0") and lines[at + 1].endswith("exit 2 · 3.0s")
    assert lines[at + 2] == " │      … +24 earlier lines (ctrl+o for all of it)"
    assert lines[at + 3] == " │      step 24" and lines[at + 9] == " │      error: linker failed"    # eight lines
    assert lines[at + 10].startswith(" │    $ make target1") and lines[at + 11].startswith(" │    $ make target2")
    assert lines[at + 12] == " │    … and 1 more failed (ctrl+o for every command)"                # three are shown
    assert "target4" not in buf.getvalue() and "fine" not in buf.getvalue()                       # it went well


def test_long_lines_wrap_beside_the_thread_in_a_narrow_terminal():
    r, buf = renderer(width=44, live=True)
    r.user("look around")
    long = "\n".join(f"line {i}" for i in range(20))
    for cmd in ("rg -n one src", "cat a.txt", "ls -la", "python3 very_long_script_name.py --with --many --flags",
                "make one", "make two", "make three"):
        r("tool_start", {"name": "bash", "args": {"command": cmd}})
        r("tool_end", {"name": "bash", "args": {"command": cmd},
                       "result": (long + "\n[exit 1, 0.1s]") if cmd[0] in "pm" else "fine\n[exit 0, 0.1s]"})
    r.notice("The context is 91% full. The model sees this too and can trim its transcript.", "warn")
    r.close_turn(Text("The conversation no longer fits: too many tokens. /context opens the transcript."))
    lines = buf.getvalue().splitlines()
    assert all(get_cwidth(line) <= 44 for line in lines)
    summary = [line for line in lines[2:] if not line.startswith(" │    ")][:2]
    assert summary[0].startswith(" ├─ Searched for 1 pattern, read 1 file,") and summary[1].startswith(" │  ")
    cut = next(line for line in lines if "very_long" in line)
    assert cut.startswith(" │    $ python3 very_long_s") and "…" in cut and cut.endswith("exit 1 · 0.1s")
    assert " │      … +13 earlier lines (ctrl+o)" in lines                        # the short form of the hint
    more = lines.index(" │    … and 1 more failed (ctrl+o for every")
    assert lines[more + 1] == " │    command)"
    assert all(line.startswith((" │", " ├─", " ╰─", " ›", "    ")) for line in lines)
    closing = lines[lines.index(next(line for line in lines if line.startswith(" ╰─"))):]
    assert len(closing) > 1 and all(line.startswith("    ") for line in closing[1:])


def test_a_slash_command_is_echoed_without_starting_a_turn():
    r, buf = renderer(live=True)
    r.command("/status")
    r.info(Text("Model  gpt"))
    r.command("/help")
    r.info(Text("commands"))
    r.user("hello")
    lines = buf.getvalue().splitlines()
    assert lines[:5] == [" › /status", "  Model  gpt", "", " › /help", "  commands"]
    assert " │" not in buf.getvalue() and lines[6].startswith(" › hello")            # no thread hangs off a command
    r.command("/theme")                                                               # typed while the model works
    r.info(Text("Theme: dark"))
    assert buf.getvalue().splitlines()[-3:] == [" │", " › /theme", " │  Theme: dark"]  # beside the turn's thread


def test_code_blocks_use_the_palette_on_a_dark_and_on_a_light_terminal():
    for theme, p in style.PALETTES.items():
        buf = io.StringIO()
        r = ui.Renderer(Console(file=buf, force_terminal=True, color_system="truecolor", no_color=False, width=80),
                        theme=theme)
        r.write("```python\ndef f():\n    return 'x'  # why\n```\n", "text")
        r.close_line()
        rgb = lambda c: ";".join(str(int(c[i:i + 2], 16)) for i in (1, 3, 5))        # noqa: E731
        out = buf.getvalue()
        assert f"38;2;{rgb(p['accent'])};49mdef" in out and f"38;2;{rgb(p['str'])};49mx" in out
        assert f"3;38;2;{rgb(p['dim'])};49m# why" in out                              # the comment, grey and italic
        assert "48;2" not in out                                                      # on the terminal's own ground


def test_an_answer_sent_while_the_model_works_waits_as_what_was_said(tmp_path):
    app = ui.Interactive(session.create(tmp_path, interactive=True), tmp_path, pt_output=DummyOutput(),
                         console=Console(file=io.StringIO(), width=80))
    app.turn_t0 = time.time() - 5
    app.renderer.asked["0123456789ab"] = ["Export format?", "File name?"]
    app.queued = ["Reply to 0123456789ab:\nExport format?\nCSV\nFile name?\nreport.csv"]
    waiting = [line.rstrip() for line in plain(app.activity()).split("\n")[-2:]]
    assert waiting == [" › CSV · report.csv",
                       "   ⎿ Waiting for the next step · ctrl-x ctrl-s sends now · ↑ takes it back"]  # not the form sent
    app.queued = ["Reply to 0123456789ab:\nSkipped."]
    assert plain(app.activity()).split("\n")[-2].rstrip() == " › Skipped"


def test_waiting_messages_look_like_sent_ones_apart_from_the_running_command(tmp_path):
    app = ui.Interactive(session.create(tmp_path, interactive=True), tmp_path, pt_output=DummyOutput(),
                         console=Console(file=io.StringIO(), width=60))
    app.turn_t0 = time.time() - 5
    app.renderer.tool, app.renderer.phase_t0 = ("bash", {"command": "sleep 60"}), time.time() - 5
    app.queued = ["第一条" * 30, "second\nwith more"]
    lines = plain(app.activity()).split("\n")
    assert lines[1].startswith(" │  $ sleep 60") and lines[2] == ""              # off the command's thread
    assert lines[3].startswith(" › 第一条") and "…" in lines[3] and lines[4].rstrip() == " › second …"
    assert lines[5] == "   ⎿ 2 messages wait for the next step"                   # the hints go first when narrow
    assert get_cwidth(lines[3]) == get_cwidth(lines[4]) == 60                     # one even band
    assert all("class:band" in s for s, t, *_ in app.activity() if "second" in t)
    app.queued = [f"message {n}" for n in range(9)]
    lines = [line.rstrip() for line in plain(app.activity()).split("\n")]
    assert lines[3:8] == ["   +5 earlier", *(f" › message {n}" for n in range(5, 9))]


def test_the_live_end_follows_a_short_conversation_and_stays_in_sight_of_a_long_one():
    log = tui.ScreenLog()
    live = [[("", " ┆")], [("", " ● Running…")], [("", " › waiting")]]
    control = log.window(lambda: live).content

    def drawn(height):
        content = control.create_content(40, height)
        return ["".join(t for _, t, *_ in content.get_line(i)) for i in range(content.line_count)]

    log.write(" › hello\n ├─ Running 1 shell command…\n")
    assert drawn(20) == [" › hello", " ├─ Running 1 shell command…", " ┆", " ● Running…", " › waiting"]
    log.write("".join(f"line {n}\n" for n in range(50)))
    assert drawn(6) == ["line 47", "line 48", "line 49", " ┆", " ● Running…", " › waiting"]
    log.scroll(10)                                              # reading back: what the model does stays in sight
    assert drawn(6)[0] == "line 37" and drawn(6)[-2:] == [" ● Running…", " › waiting"]
    links: list[str] = []
    copied: list[str] = []
    log.on_link, log.on_copy = links.append, copied.append

    def mouse(kind, x, y):
        control.mouse_handler(MouseEvent(Point(x, y), kind, MouseButton.LEFT, frozenset()))

    for y, text in ((4, []), (1, ["line 38"])):                 # a drag over the live rows takes no hidden line
        mouse(MouseEventType.MOUSE_DOWN, 0, y)
        mouse(MouseEventType.MOUSE_MOVE, 6, y)
        mouse(MouseEventType.MOUSE_UP, 6, y)
        assert copied == text and links == []
    assert drawn(2) == [" ┆", " ● Running…"]
    live.clear()
    log.scroll(-10)
    assert drawn(3) == ["line 47", "line 48", "line 49"]


def test_the_activity_line_names_the_running_command_and_times_it(tmp_path, monkeypatch):
    app = ui.Interactive(session.create(tmp_path, interactive=True), tmp_path, pt_output=DummyOutput(),
                         console=Console(file=io.StringIO(), width=60))
    app.turn_t0 = time.time() - 75
    app.renderer.tool, app.renderer.phase_t0 = ("bash", {"command": "pytest -q tests\necho done"}), time.time() - 8
    app.queued = ["also look at the docs"]
    lines = plain(app.activity()).split("\n")
    assert lines[0] == " ● Running…  1m 15s · esc to interrupt"
    assert lines[1] == " │  $ pytest -q tests · 8s"                                   # which command, for how long
    assert [line.rstrip() for line in lines[2:]] == [
        "", " › also look at the docs", "   ⎿ Waiting for the next step · ctrl-x ctrl-s sends now"]
    app.c.width = 100
    assert plain(app.activity()).endswith("for the next step · ctrl-x ctrl-s sends now · ↑ takes it back")
    app.c.width = 60
    app.renderer.tool = ("bash", {"command": "python3 " + "x" * 200})
    assert all(get_cwidth(line) <= 60 for line in plain(app.activity()).split("\n"))
    app.renderer.tool, app.renderer.title, app.queued = None, "Clarifying the task", []
    app.renderer.stream_chars = 4800
    assert plain(app.activity()) == " ● Clarifying the task…  1m 15s · ↓ 1.2k tokens"   # no room for the key
    app.renderer.title = "Working out which of the three failing tests share a cause and which do not"
    cut = plain(app.activity())
    assert cut.startswith(" ● Working out which of the three failing tests") and cut.endswith("…  1m 15s")
    assert "……" not in cut and get_cwidth(cut) <= 60
    app.renderer.title = "Clarifying the task"
    app.renderer.title, app.renderer.phase = None, "writing"
    assert plain(app.activity()).startswith(" ● Writing…")
    monkeypatch.setattr(ui.time, "time", lambda: meter.BREATH / 4)                    # the top of a breath
    assert app.activity()[0] == (f"fg:{meter.tint(DARK['dim'], DARK['accent'], 1.0)}", " ● ")   # in the accent
    monkeypatch.setattr(ui.time, "time", lambda: meter.BREATH * 3 / 4)                # and the bottom of one
    assert app.activity()[0] == (f"fg:{meter.tint(DARK['dim'], DARK['accent'], 0.35)}", " ● ")


# ---- the input area ---------------------------------------------------------------------------------------------- #
def input_area(columns, footer, busy=False, commands=None):
    host = SimpleNamespace(busy=busy, palette=DARK, footer_parts=lambda: footer, activity=lambda: [],
                           interrupt=lambda: None, on_paste=lambda d: d, paste_image=lambda: None,
                           expand_last=lambda: None)
    return tui.InputArea(host, commands=commands or {}, files=None, history=InMemoryHistory(),
                         style=style.pt_style(DARK), input=create_pipe_input().__enter__(), output=Sized(columns))


def test_the_footer_gives_up_the_least_important_first_as_the_terminal_narrows():
    parts = ("gpt-6.1-sol · high", 0.42, "≈$1.23")
    area = input_area(160, parts)
    wide = plain(area._footer())
    assert wide.startswith("  gpt-6.1-sol · high   ? for shortcuts")
    assert wide.count("━") == meter.bar_width(160, area.bar_kind)
    assert wide.rstrip().endswith("42%   ≈$1.23")
    at_100 = plain(input_area(100, parts)._footer())
    assert tui.BAR_MIN <= at_100.count("━") < meter.bar_width(100, area.bar_kind)    # a shorter bar first
    assert "≈$1.23" in at_100 and "? for shortcuts" in at_100
    assert plain(input_area(80, parts)._footer()).split()[-4:] == ["context", "━" * 16, "42%", "≈$1.23"]
    at_60 = plain(input_area(60, parts)._footer())
    assert at_60.split() == "gpt-6.1-sol · high ? for shortcuts 42% context".split()   # no room for a bar or cost
    assert plain(input_area(40, parts)._footer()).split() == "gpt-6.1-sol · high 42% context".split()  # nor a hint
    assert plain(input_area(30, parts)._footer()).split() == "gpt-6.1-sol · high".split()
    for columns in (160, 120, 100, 80, 60, 30, 20):
        area = input_area(columns, parts)
        assert get_cwidth(plain(area._footer())) <= columns
        area.flash("Copied 120 characters")
        assert "Copied 120 characters" in plain(area._footer()) or columns == 20     # what was just said stays
        assert get_cwidth(plain(area._footer())) <= max(columns, 23)
    busy = plain(input_area(120, parts, busy=True)._footer())
    assert "enter queues a message" in busy and "? for shortcuts" not in busy
    area = input_area(120, parts, busy=True)
    area.buffer.text = "a draft"                                # both keys act on it
    assert "enter queues · ctrl-x ctrl-s sends now" in plain(area._footer())


def test_the_command_menu_and_the_shortcuts_fit_a_narrow_terminal():
    from prompt_toolkit.document import Document
    for columns in (32, 40, 60, 80, 120):
        area = input_area(columns, ("m", None, ""), commands=ui.COMMANDS)
        area.buffer.set_document(Document("/", 1))
        menu = plain(area._menu()).split("\n")
        assert menu[0].startswith(" ❯ /diff") and menu[1].startswith("   /undo")     # the row Enter takes is marked
        assert len(menu) == tui.MENU_ROWS + 1 and menu[-1].startswith(f"   1 of {len(ui.COMMANDS)}")
        assert all(get_cwidth(line) <= columns for line in menu)
        assert len({line.index(" ", 4) for line in menu[:-1]}) > 0
        keys = plain(area._help()).split("\n")
        assert all(get_cwidth(line) <= columns for line in keys)
        assert len(keys) == {32: 19, 40: 19, 60: 10, 80: 10, 120: 7}[columns]
        assert any("ctrl+x ctrl+s" in line and "send now" in line for line in keys)
        assert sum(line.count(key) for line in keys for key, _ in tui.SHORTCUTS[:3]) >= 3
    selected = [st for st, t in area._menu() if t.startswith("/diff")]
    assert selected == ["class:suggest.selected"]


def test_pickers_keep_their_labels_whole_and_wrap_what_they_ask_about():
    rows = [("Yes, proceed", "install them in this project"),
            ("Yes, and don't ask again for this command in this session", ""),
            ("No, and tell the model what to do differently", "type it after this closes")]
    command = "$ uv sync --extra dev && uv run pytest -q tests/test_runtime.py -k 'not slow' --maxfail=3 --timeout 600"
    for columns in (60, 80, 120):
        frags = tui.picker_body("Install what the tests need", rows, [0, 1, 2], 1, columns, subtitle=command,
                                hint="↑↓ move · enter select · esc cancel")
        text = plain(frags)
        assert all(get_cwidth(line) <= columns for line in text.split("\n")), columns
        flat = " ".join(text.split())
        assert all(label in flat for label, _ in rows) and "…" not in flat            # whole, wrapped if need be
        assert flat.count(command) == 1                                               # as is the command
        chosen = [st for st, t in frags if "don't ask again" in t]
        assert chosen == ["class:suggest.selected class:band"]                        # in the accent, on a band
        assert (" ❯ " in text) and text.rstrip().endswith("esc cancel")
    stacked = plain(tui.picker_body("Set up", [("Continue with ChatGPT", "your Plus or Pro plan; opens the browser"),
                                               ("Paste an OpenAI API key", "kept in auth.json, never shown")],
                                    [0, 1], 0, 50)).split("\n")
    assert stacked[2].rstrip() == " ❯ Continue with ChatGPT"
    assert stacked[3].strip() == "your Plus or Pro plan; opens the browser"
    many = [(f"model-{i}", "current" if i == 3 else "") for i in range(30)]
    listing = plain(tui.picker_body("Model", many, list(range(30)), 20, 60)).split("\n")
    assert sum(1 for line in listing if "model-" in line) == tui.PICKER_ROWS and "   21 of 30" in listing
    assert tui.wrap("a" * 25 + " bb", 10) == ["a" * 10, "a" * 10, "a" * 5 + " bb"]


def test_a_secret_is_typed_unseen_and_a_wait_can_be_given_up():
    def ask(keys):
        shown = io.StringIO()
        with create_pipe_input() as inp:
            inp.send_text(keys)
            got = tui.secret("OpenAI API key", style=style.pt_style(DARK), subtitle="It is not shown.", input=inp,
                             output=PlainTextOutput(shown))
        return got, shown.getvalue()

    got, shown = ask("sk-very-secret\r")
    assert got == "sk-very-secret" and "sk-very" not in shown and "OpenAI API key" in shown

    shown, box = io.StringIO(), []                                # with time to draw: a dot per character
    with create_pipe_input() as inp:
        t = threading.Thread(target=lambda: box.append(tui.secret(
            "Key", style=style.pt_style(DARK), input=inp, output=PlainTextOutput(shown))), daemon=True)
        t.start()
        inp.send_text("sk-12345")
        wait_until(lambda: "••••••••" in shown.getvalue(), what="the dots")
        inp.send_text("\r")
        t.join(10)
    assert box == ["sk-12345"] and "sk-1" not in shown.getvalue()
    assert ask("\x1b[200~ sk-pasted\n\x1b[201~\r")[0] == "sk-pasted"                  # a paste brings a line break
    assert ask("sk-typed\x1b")[0] is None and ask("\r")[0] is None

    def wait(work, keys=""):
        with create_pipe_input() as inp:
            inp.send_text(keys)
            return tui.wait("Asking", work, style=style.pt_style(DARK), input=inp, output=DummyOutput())

    assert wait(lambda: 42) == (True, 42)
    with pytest.raises(ValueError):
        wait(lambda: (_ for _ in ()).throw(ValueError("no")))
    release = threading.Event()
    assert wait(lambda: release.wait(20), "\x1b") == (False, None)                    # Esc stops waiting
    release.set()


# ---- signing in from inside a session ---------------------------------------------------------------------------- #
def test_a_first_start_without_credentials_offers_the_ways_to_sign_in_and_takes_a_key_unseen(
        tmp_path, isolated_home, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    work = tmp_path / "work"
    work.mkdir()
    first = session.create(work, interactive=True)
    drv = Session(first, work)
    drv.asked("Set up Freehand")
    drv.send("\x1b[B\x1b[B\r")                                    # Paste an Anthropic API key
    drv.asked("Anthropic API key")
    drv.send("sk-ant-never-shown\r")
    drv.back()
    assert providers.api_key("ANTHROPIC_API_KEY") == "sk-ant-never-shown"
    if os.name != "nt":  # no mode bits on Windows: the profile directory keeps it private
        assert stat.S_IMODE((isolated_home / "auth.json").stat().st_mode) == 0o600
    assert "Anthropic API key saved in" in drv.out and "New sessions use Anthropic" in drv.out
    cfg = drv.app.agent.cfg                                       # the session that had no key gave way to one that has
    assert cfg["provider"] == "anthropic" and session.credentials_problem(cfg) is None
    assert cfg["project_instructions"] is False                   # an untrusted folder stays untrusted
    assert drv.app.dir != first and not first.exists()
    drv.quit()
    for f in isolated_home.rglob("*"):                            # the key is in auth.json and nowhere else
        if f.is_file() and f.name != "auth.json":
            assert "sk-ant-never-shown" not in f.read_text(errors="replace"), f
    assert "sk-ant-never-shown" not in drv.out


def test_a_first_start_can_pick_a_service_like_deepseek_and_the_session_uses_it(tmp_path, isolated_home, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    work = tmp_path / "work"
    work.mkdir()
    drv = Session(session.create(work, interactive=True), work)
    drv.asked("Set up Freehand")
    drv.send("\x1b[B\x1b[B\x1b[B\r")                              # another service
    drv.asked("Which service?")
    drv.send("deepseek\r")
    drv.asked("DeepSeek API key")
    drv.send("sk-deepseek-never-shown\r")
    drv.back()
    assert providers.api_key("DEEPSEEK_API_KEY") == "sk-deepseek-never-shown"
    cfg = drv.app.agent.cfg                                       # no second question: it was picked by name
    assert cfg["provider"] == "openai-chat" and cfg["api_base"] == "https://api.deepseek.com/v1"
    assert cfg["model"] == session.SERVICES["deepseek"]["model"] and session.credentials_problem(cfg) is None
    assert "This session now uses" in drv.out and "sk-deepseek-never-shown" not in drv.out
    drv.quit()


def test_a_first_start_can_pick_aimlapi_and_the_session_uses_it(tmp_path, isolated_home, monkeypatch):
    monkeypatch.delenv("AIMLAPI_API_KEY", raising=False)
    work = tmp_path / "work"
    work.mkdir()
    drv = Session(session.create(work, interactive=True), work)
    drv.asked("Set up Freehand")
    drv.send("\x1b[B\x1b[B\x1b[B\r")                              # another service
    drv.asked("Which service?")
    drv.send("ai/ml api\r")
    drv.asked("AI/ML API API key")
    drv.send("aimlapi-key-never-shown\r")
    drv.back()
    assert providers.api_key("AIMLAPI_API_KEY") == "aimlapi-key-never-shown"
    cfg = drv.app.agent.cfg
    assert cfg["provider"] == "openai-chat" and cfg["api_base"] == "https://api.aimlapi.com/v1"
    assert cfg["model"] == session.SERVICES["aimlapi"]["model"] and session.credentials_problem(cfg) is None
    assert "This session now uses" in drv.out and "aimlapi-key-never-shown" not in drv.out
    drv.quit()


def test_a_first_start_can_pick_amazon_bedrock_and_name_its_region(tmp_path, isolated_home, monkeypatch):
    for name in ("AWS_BEARER_TOKEN_BEDROCK", "AWS_REGION", "AWS_DEFAULT_REGION"):
        monkeypatch.delenv(name, raising=False)
    work = tmp_path / "work"
    work.mkdir()
    drv = Session(session.create(work, interactive=True), work)
    drv.asked("Set up Freehand")
    drv.send("\x1b[B\x1b[B\x1b[B\r")                              # another service
    drv.asked("Which service?")
    drv.send("amazon bedrock\r")
    drv.asked("Amazon Bedrock region")
    drv.send("\x15eu-central-1\r")                                 # in place of the us-east-1 offered
    drv.asked("Amazon Bedrock API key")
    drv.send("bedrock-key-never-shown\r")
    drv.back()
    assert providers.api_key("AWS_BEARER_TOKEN_BEDROCK") == "bedrock-key-never-shown"
    cfg = drv.app.agent.cfg
    assert cfg["provider"] == "anthropic" and cfg["model"] == "global.anthropic.claude-opus-5-5"
    assert cfg["api_base"] == "https://bedrock-runtime.eu-central-1.amazonaws.com/anthropic"
    assert "bedrock-key-never-shown" not in drv.out
    drv.quit()


def test_a_first_start_can_pick_azure_openai_and_name_its_resource_and_deployment(tmp_path, isolated_home,
                                                                                 monkeypatch):
    monkeypatch.delenv("AZURE_OPENAI_API_KEY", raising=False)
    work = tmp_path / "work"
    work.mkdir()
    drv = Session(session.create(work, interactive=True), work)
    drv.asked("Set up Freehand")
    drv.send("\x1b[B\x1b[B\x1b[B\r")                              # another service
    drv.asked("Which service?")
    drv.send("azure openai\r")
    drv.asked("Azure OpenAI resource")
    drv.send("contoso-ai\r")
    drv.asked("Azure OpenAI deployment name")
    drv.send("\x15prod-gpt\r")                                     # in place of the model offered
    drv.asked("Azure OpenAI API key")
    drv.send("azure-key-never-shown\r")
    drv.back()
    assert providers.api_key("AZURE_OPENAI_API_KEY") == "azure-key-never-shown"
    cfg = drv.app.agent.cfg
    assert cfg["provider"] == "openai-responses" and cfg["model"] == "prod-gpt"
    assert cfg["api_base"] == "https://contoso-ai.openai.azure.com/openai/v1"
    assert "azure-key-never-shown" not in drv.out
    drv.quit()


def test_a_first_start_can_pick_vertex_ai_and_only_its_project_is_asked_for(tmp_path, isolated_home, monkeypatch):
    gcloud = tmp_path / "gcloud"
    gcloud.mkdir()
    (gcloud / "application_default_credentials.json").write_text("{}")
    monkeypatch.setenv("CLOUDSDK_CONFIG", str(gcloud))
    for name in ("GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_CLOUD_PROJECT", "CLOUDSDK_CORE_PROJECT", "GCLOUD_PROJECT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("freehand.runtime.auth.google_installed", lambda: True)
    work = tmp_path / "work"
    work.mkdir()
    drv = Session(session.create(work, interactive=True), work)
    drv.asked("Set up Freehand")
    drv.send("\x1b[B\x1b[B\x1b[B\r")                              # another service
    drv.asked("Which service?")
    drv.send("google vertex\r")
    drv.asked("Google Vertex AI project")
    drv.send("my-project\r")
    drv.back()
    cfg = drv.app.agent.cfg
    assert cfg["provider"] == "openai-chat" and cfg["auth"] == "google" and cfg["model"] == "google/gemini-4-neon"
    assert cfg["api_base"] == ("https://aiplatform.googleapis.com/v1/projects/my-project/locations/global"
                               "/endpoints/openapi")
    assert "API key" not in drv.out
    drv.quit()


def test_the_chatgpt_link_stands_alone_on_its_lines_and_ssh_says_how_to_come_back(tmp_path, monkeypatch):
    # Copied off the screen, a link with the thread's indent in every wrapped line does not open.
    url = "https://auth.example/authorize?" + "&".join(f"p{i}=value{i}" for i in range(30))

    def fake_login(store, notify, open_browser=None, **kw):
        notify(f"Continue with ChatGPT in your browser. If it does not open, visit:\n{url}")
        assert open_browser is not None and open_browser(url) is None      # no browser on the remote machine
        raise auth.AuthError("stopped by the test")
    monkeypatch.setattr(auth, "login", fake_login)
    monkeypatch.setattr(ui.tui, "copy_to_clipboard", lambda text, output: copied.append(text))
    monkeypatch.setenv("SSH_CONNECTION", "10.0.0.2 50000 10.0.0.3 22")
    copied = []
    drv = Session(session.create(tmp_path, interactive=True), tmp_path)
    drv.asked("Set up Freehand")
    drv.send("\r")                                                # Continue with ChatGPT
    said(drv, "Sign-in failed")
    lines = drv.out.splitlines()
    prefix = url.partition("?")[0] + "?"
    first = next(i for i, ln in enumerate(lines) if ln.startswith(prefix))
    joined = "".join(lines[first:first + 5])
    assert url in joined                                           # the wrapped pieces join back into the link
    assert copied == [url] and "ssh -L 1455:127.0.0.1:1455" in " ".join(drv.out.split())
    drv.send("\x1b")
    drv.quit()


def test_login_lists_the_ways_and_esc_leaves_everything_as_it_was(tmp_path, isolated_home, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    drv = Session(session.create(tmp_path, interactive=True), tmp_path)
    drv.asked("Set up Freehand")
    drv.send("\x1b")                                              # not now
    drv.back()
    said(drv, "Nothing to sign requests with yet: /login brings the choices back.")
    drv.send("/login\r")
    drv.asked("Set up Freehand")
    drv.send("\x1b[B\x1b[B\x1b[B\r")                              # another service: a gateway or a local server
    drv.asked("Which service?")
    drv.send("gateway\r")
    drv.back()
    said(drv, "docs/gateway.md")
    drv.send("/login\r")
    drv.asked("Set up Freehand")
    drv.send("\x1b[B\r")                                          # an OpenAI key, then no key after all
    drv.asked("OpenAI API key")
    drv.send("\x1b")
    drv.back()
    said(drv, "No key given; nothing was saved.")
    assert not (isolated_home / "auth.json").exists() or auth.Store().api_keys() == {}
    drv.quit()


def test_a_second_key_asks_before_it_changes_the_provider_of_new_sessions(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    auth.Store().set_api_key("OPENAI_API_KEY", "sk-openai")
    drv = Session(session.create(tmp_path, interactive=True), tmp_path)
    drv.back()                                                    # there is a key: no question at the start
    drv.send("/login\r")
    drv.asked("Sign in")
    drv.send("\x1b[B\x1b[B\r")
    drv.asked("Anthropic API key")
    drv.send("sk-ant-second\r")
    drv.asked("Use Anthropic for new sessions?")
    drv.send("\x1b[B\r")                                          # No
    drv.back()
    assert providers.api_key("ANTHROPIC_API_KEY") == "sk-ant-second" and "provider" not in session.load_settings()
    assert drv.app.agent.cfg["provider"] == "openai-responses"
    drv.quit()


def test_logout_removes_the_one_credential_or_asks_which(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    store = auth.Store()
    store.set_api_key("OPENAI_API_KEY", "sk-openai")
    store.set_api_key("ANTHROPIC_API_KEY", "sk-ant")
    drv = Session(session.create(tmp_path, interactive=True), tmp_path)
    drv.back()
    drv.send("/logout\r")
    drv.asked("Remove which credential?")
    drv.send("\r")                                                # the first: the Anthropic key
    drv.back()
    said(drv, "Removed the saved Anthropic API key.")
    assert store.api_keys() == {"OPENAI_API_KEY": "sk-openai"}
    drv.send("/logout\r")                                         # one left: no question
    said(drv, "Removed the saved OpenAI API key.")
    said(drv, "This session has nothing to sign requests with now: /login.")
    assert store.api_keys() == {}
    drv.send("/logout\r")
    said(drv, "Nothing to remove: no ChatGPT sign-in and no saved API key.")
    drv.back()
    drv.quit()
    assert "sk-openai" not in drv.out and "sk-ant" not in drv.out


# ---- commands ---------------------------------------------------------------------------------------------------- #
def test_every_command_is_in_a_help_group_and_in_the_usage_document(tmp_path):
    names = [name for _, group in ui.COMMAND_GROUPS for name in group]
    assert len(names) == len(set(names)) == len(ui.COMMANDS) and {"/mcp", "/diff", "/copy"} <= set(names)
    assert "/sandbox" not in names
    assert [title for title, _ in ui.COMMAND_GROUPS] == ["Conversation", "Session", "Model", "Setup"]
    assert all(about and about[0].islower() and not about.endswith(".") for about in ui.COMMANDS.values())
    usage = (Path(__file__).resolve().parents[1] / "docs" / "usage.md").read_text(encoding="utf-8")
    assert not [name for name in names if f"`{name}`" not in usage]

    for width in (60, 120):
        app = ui.Interactive(session.create(tmp_path, interactive=True), tmp_path, pt_output=DummyOutput(),
                             console=Console(file=io.StringIO(), force_terminal=False, width=width))
        app.help()
        lines = app.c.file.getvalue().splitlines()
        assert all(get_cwidth(line) <= width for line in lines)
        heads = [line.strip() for line in lines if line.startswith("  ") and line[2:3].strip()]
        assert heads == ["Conversation", "Session", "Model", "Setup", "Keys"]
        servers = next(i for i, line in enumerate(lines) if "/mcp" in line)
        assert lines.index("  Setup") < servers < lines.index("  Keys")
        keys = lines[lines.index("  Keys") + 1:]
        assert len(keys) == {60: 21, 120: 7}[width] and "esc esc" in "\n".join(keys)   # compact: in columns


def test_status_names_the_credentials_and_counts_mcp_servers_and_skills(tmp_path, isolated_home, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-from-the-environment")
    auth.Store().set_api_key("ANTHROPIC_API_KEY", "sk-ant-saved")
    session.save_setting("mcp_servers", {"files": {"command": "x"}, "docs": {"url": "http://127.0.0.1:9/mcp"}})
    skill = isolated_home / "skills" / "release"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: release\ndescription: Cut a release\n---\n")
    d = session.create(tmp_path, interactive=True)
    app = ui.Interactive(d, tmp_path, pt_output=DummyOutput(), console=Console(file=io.StringIO(), width=120))
    app.status()
    out = app.c.file.getvalue()
    assert "Credentials    ANTHROPIC_API_KEY saved · OPENAI_API_KEY in the environment" in out
    assert "Sandbox" not in out
    assert "Extras         2 MCP servers (/mcp) · 1 skill (/skills)" in out
    assert "sk-ant-saved" not in out and "sk-from-the-environment" not in out


def test_mcp_lists_the_servers_and_the_tools_of_the_one_picked(tmp_path, monkeypatch):
    script = tmp_path / "fake_mcp.py"
    script.write_text(STDIO_SERVER)
    session.save_setting("api_base", "http://127.0.0.1:9/v1")
    drv = Session(session.create(tmp_path, interactive=True), tmp_path)
    drv.back()
    drv.send("/mcp\r")
    said(drv, "No MCP servers. Add one from a shell: `freehand mcp add NAME")
    session.save_setting("mcp_servers", {"files": {"command": sys.executable, "args": [str(script)]},
                                         "gone": {"command": str(tmp_path / "no-such-server")}})
    drv.send("/mcp\r")
    drv.asked("MCP servers")
    drv.send("\r")
    said(drv, "files · ")
    said(drv, "fail  Always fails.")
    assert "· 2 tools" in " ".join(drv.out.split())                     # a long path to the script wraps the line
    assert "echo  Say it back." in drv.out and "Second line." not in drv.out
    drv.back()
    drv.send("/mcp gone\r")
    said(drv, "gone: could not start")
    drv.send("/mcp nope\r")
    said(drv, "No MCP server is called 'nope'; there are: files, gone.")
    drv.back()
    drv.quit()


@pytest.fixture
def diff_app(tmp_path):
    work, state = tmp_path / "work", tmp_path / "session"
    work.mkdir()
    state.mkdir()
    app = ui.Interactive.__new__(ui.Interactive)
    app.renderer, app.output = renderer(width=120)
    app.c = SimpleNamespace(width=120, is_terminal=True)
    app._last_snap = app.log = None
    app.snap_lock = threading.Lock()
    app.snaps = ui.Snapshots(state, work)
    app.screen = io.StringIO()
    app.pt_output = PlainTextOutput(app.screen)
    with create_pipe_input() as inp:
        app.pt_input = inp
        yield app


@pytest.mark.parametrize("arg,name,which,old", [("--pick", "all", "last", "interim"),
                                                ("--pick all", "--pick", "first", "before")])
def test_diff_pick_keeps_the_listed_version_across_edits(diff_app, arg, name, which, old):
    work = diff_app.snaps.workdir
    path = work / name
    path.write_text("before\n")
    assert diff_app.snaps.checkpoint("start")
    path.write_text("interim\n")
    assert diff_app.snaps.checkpoint("edit")
    path.write_text("listed\n")
    (work / "other").write_text("unrelated\n")

    def select(title, rows, subtitle):
        assert not diff_app.snap_lock.locked()
        assert rows == [(name, "M  +1 −1"), ("other", "A  +1 −0")]
        path.write_text("later\n")
        return 0

    diff_app.select = select
    diff_app.command(f"/diff {arg}")
    out = diff_app.output.getvalue()
    assert f"1 file changed since your {which} message" in out and f"-{old}" in out
    assert "+listed" in out and "later" not in out and "unrelated" not in out
    assert path.read_text() == "later\n"


def test_diff_pick_does_not_include_descendants_of_a_replaced_file(diff_app):
    path = diff_app.snaps.workdir / "config"
    path.write_text("old\n")
    assert diff_app.snaps.checkpoint("edit")
    path.unlink()
    path.mkdir()
    (path / "child").write_text("unrelated\n")
    diff_app.pt_input.send_text("\r")
    diff_app.command("/diff --pick")
    out = diff_app.output.getvalue()
    assert "-old" in out and "unrelated" not in out and "1 file changed" in out
    diff_app.command("/diff config")                    # an explicit path still includes the whole folder
    assert "+unrelated" in diff_app.output.getvalue()


def test_diff_pick_cancels_then_filters_to_one_literal_binary_file(diff_app):
    snaps = diff_app.snaps
    assert snaps.checkpoint("edit")
    (snaps.workdir / "iconA.bin").write_text("unrelated\n")
    (snaps.workdir / "icon[aA].bin").write_bytes(b"\0image")
    snaps._git = Mock(wraps=snaps._git)
    diff_app.pt_input.send_text("\x1b")
    diff_app.command("/diff --pick")
    screen = diff_app.screen.getvalue()
    assert "Changed files" in screen and "A  binary" in screen and "iconA.bin" in screen
    assert not diff_app.output.getvalue()
    reads = [c.args for c in snaps._git.call_args_list if c.args[0] == "diff"]
    assert reads and all("--numstat" in args or "--name-status" in args for args in reads)

    diff_app.pt_input.send_text("[aA]\r")
    diff_app.command("/diff --pick")
    out = diff_app.output.getvalue()
    assert "A  icon[aA].bin  binary" in out and "Binary files" in out
    assert "1 file changed" in out and "unrelated" not in out


def test_diff_pick_empty_and_plain_output_do_not_prompt_or_load_patches(diff_app):
    assert diff_app.snaps.checkpoint("edit")
    diff_app.select = Mock()
    diff_app.command("/diff --pick")
    assert "No file changes since your last message" in diff_app.output.getvalue()
    (diff_app.snaps.workdir / "other.py").write_text("unrelated\n")
    diff_app.c.is_terminal = False
    diff_app.command("/diff --pick all")
    diff_app.select.assert_not_called()
    out = diff_app.output.getvalue()
    assert "other.py" in out and "Use /diff all PATH" in out and "unrelated" not in out


@pytest.mark.parametrize("arg,base,path", [("", "last", ""), ("all", "first", ""), ("a b", "last", "a b"),
                                           ("all --pick", "first", "--pick"), ("--pick me", "last", "--pick me")])
def test_diff_only_picks_on_explicit_request(diff_app, arg, base, path):
    diff_app.select = Mock()
    diff_app.snaps.entries = Mock(return_value=[{"commit": "first"}, {"commit": "last"}])
    diff_app.snaps.diff = Mock(return_value={"files": []})
    diff_app.command(f"/diff {arg}")
    diff_app.select.assert_not_called()
    diff_app.snaps.diff.assert_called_once_with(base, max_chars=10_000_000, path=path)


def test_diff_shows_what_the_files_changed_since_the_last_message(tmp_path):
    work = tmp_path / "work"                           # not the folder that holds the sessions
    work.mkdir()
    (work / "main.py").write_text("print('hi')\nprint('bye')\n")
    (work / "old.txt").write_text("old\n")
    srv = FakeResponses([[call("bash", 1, command="printf \"print('hello')\\nprint('bye')\\n\" > main.py; "
                                                  "echo notes > notes.md; rm old.txt")], [say("Changed.")]])
    try:
        session.save_setting("api_base", srv.url)
        drv = Driver(session.create(work, interactive=True), work)
        drv.send("/diff\r")
        said(drv, "Nothing to compare with yet")
        drv.turn("change the greeting")
        drv.send("/diff\r")
        said(drv, "-old")
        drv.send("/diff notes.md\r")
        said(drv, "1 file changed since your last message, “change the greeting” · +1 −0")
        drv.send("/diff README.md\r")
        said(drv, "No file changes since your last message, “change the greeting” in README.md.")
        drv.wait_idle()
        drv.quit()
    finally:
        srv.close()
    shown = drv.out.split("3 files changed since your last message, “change the greeting” · +2 −2")[1]
    lines = [line.rstrip() for line in shown.splitlines()]
    assert [line.split() for line in lines[1:4]] == [["M", "main.py", "+1", "−1"], ["A", "notes.md", "+1"],
                                                     ["D", "old.txt", "−1"]]
    assert lines[5:10] == ["  main.py", "  @@ -1,2 +1,2 @@", "  -print('hi')", "  +print('hello')", "   print('bye')"]
    assert "  +notes" in lines and "index " not in "\n".join(lines) and "+++" not in "\n".join(lines)
    assert (work / "main.py").read_text() == "print('hello')\nprint('bye')\n"         # looking changes nothing


def test_copy_puts_the_models_last_reply_on_the_clipboard(tmp_path, monkeypatch):
    copied = []
    monkeypatch.setattr(tui, "copy_to_clipboard", lambda text, output: copied.append(text))   # not the real one
    srv = FakeResponses([[say("Let me look."), call("bash", 1, command="echo hi")], [say("The **answer** is 42.")]])
    try:
        session.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        drv.send("/copy\r")
        said(drv, "No reply to copy yet.")
        drv.turn("what is it?")
        drv.send("/copy\r")
        said(drv, "Copied the model's last reply (21 characters).")
        drv.quit()
    finally:
        srv.close()
    assert copied == ["The **answer** is 42."]                                        # as the model wrote it


def test_a_new_session_keeps_the_folders_trust_and_a_mistyped_command_is_not_sent_to_the_model(tmp_path):
    srv = FakeResponses([[say("never asked")]])
    try:
        session.save_setting("api_base", srv.url)
        d = session.create(tmp_path, interactive=True, overrides={"project_instructions": False})
        drv = Driver(d, tmp_path)
        drv.send("/new\r")
        said(drv, "New session ")
        cfg = json.loads((drv.app.dir / "config.json").read_text())
        assert drv.app.dir != d and cfg["project_instructions"] is False
        drv.send("/modle\r")
        said(drv, "No command /modle. Did you mean /model? /help lists them")
        # what was typed comes back to correct: a guess put there, Enter would run it (/init -> /quit)
        wait_until(lambda: drv.app.prompt.app.is_running and drv.app.prompt.buffer.text == "/modle", what="the typo")
        drv.send("\x15")
        drv.quit()
    finally:
        srv.close()
    assert srv.requests == [] and drv.app.turns_started == 0


def test_a_link_in_a_reply_reads_as_its_words_and_address_not_as_escape_codes():
    log = tui.ScreenLog()
    c = Console(file=log, force_terminal=True, width=80)
    c.print(ui.Md("See [the docs](https://example.com/docs) now."))
    c.print("[link=https://x.example]linked[/link] words")                 # a hyperlink from anywhere else
    shown = ["".join(t for _, t in log._parse(line)).rstrip() for line in log.lines if line.strip()]
    assert shown == ["See the docs (https://example.com/docs) now.", "linked words"]


def test_retry_compact_continues_original_turn_from_terminal(tmp_path, monkeypatch):
    from freehand import rewinds
    from freehand.runtime.agent import Agent, ModelError

    calls = []

    def answer(agent):
        calls.append(agent._compacting)
        if len(calls) == 2:
            raise ModelError(400, "prompt is too long")
        outputs = [[say("Previous notes. " * 1000)], [], [], [say("Notes")], [say("Recovered")]]
        return {"status": "completed", "output": outputs[len(calls) - 1]}

    monkeypatch.setattr(Agent, "call_model", answer)
    session.save_setting("api_base", "http://127.0.0.1:1")
    session.save_setting("compaction", {"keep_recent_tokens": 400, "enabled": False})
    drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
    try:
        drv.turn("Read my notes")
        drv.turn("Summarize the result")
        assert calls == [False, False, True], drv.out[-500:]
        assert "/retry-compact" in drv.out
        drv.turn("/retry-compact")
        assert calls == [False, False, True, True, False]
        assert drv.app.agent.meta["status"] == "idle"
        assert len(drv.app.messages()) == 2
        events = rewinds.Saved(drv.app.dir).events
        assert [e["time"] for e in events if e["kind"] == rewinds.KIND] == [m["time"] for m in drv.app.messages()]
        drv.send("/retry-compact\r")
        said(drv, "No failed summary to retry")
        assert len(calls) == 5
    finally:
        drv.quit()
