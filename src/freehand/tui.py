"""The live bottom of the interactive screen and the arrow-key pickers, built on prompt_toolkit.

Everything the agent prints scrolls above. Below it, while the model works, the thread's live end: an activity line
(what it is doing, for how long, what is queued); then the input between two rules; then either suggestions for `/`
commands and `@` files, the shortcut list (`?`), or a footer with the model, the context bar and cost on the left and
hints on the right.
When the model shrinks its context the bar moves up to a stage above the input, plays a slam there (meter.py) and
moves back.
"""
from __future__ import annotations

import math
import os
import re
import sys
import textwrap
import threading
import time
from typing import Any, Callable, Protocol

from prompt_toolkit.application import Application
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.clipboard import ClipboardData
from prompt_toolkit.document import Document
from prompt_toolkit.enums import EditingMode
from prompt_toolkit.filters import Condition, vi_navigation_mode, vi_waiting_for_text_object_mode
from prompt_toolkit.formatted_text import ANSI, to_formatted_text
from prompt_toolkit.formatted_text.utils import split_lines
from prompt_toolkit.history import History
from prompt_toolkit.input.ansi_escape_sequences import ANSI_SEQUENCES
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.key_binding.bindings.vi import TextObjectType, create_operator_decorator, vi_register_names
from prompt_toolkit.key_binding.vi_state import InputMode
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import ConditionalContainer, HSplit, Layout, VSplit, Window
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl, UIContent, UIControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from prompt_toolkit.layout.processors import (
    AfterInput,
    ConditionalProcessor,
    PasswordProcessor,
    Processor,
    Transformation,
    TransformationInput,
)
from prompt_toolkit.layout.utils import explode_text_fragments
from prompt_toolkit.selection import PasteMode, SelectionState, SelectionType
from prompt_toolkit.utils import get_cwidth

from freehand import meter, tui_redraw_policy, usercommands
from freehand.style import colour_depth
from freehand.runtime import osutil

Fragments = list[tuple[str, str]]
SHORTCUTS = [("/", "commands"), ("@", "mention a file"), ("!", "shell command"),
             ("enter", "send"), ("ctrl+x ctrl+s", "send now"), ("alt+enter", "new line"), ("↑ ↓", "history"),
             ("ctrl+r", "search history"),
             ("ctrl+g", "edit in $EDITOR"), ("alt+p", "switch model"),
             ("esc", "stop the model"), ("esc esc", "rewind, or clear"), ("ctrl+o", "command output"),
             ("ctrl+v", "paste an image"), ("pgup pgdn", "scroll"), ("ctrl+f", "search"),
             ("alt+↑ ↓", "your messages"), ("ctrl+l", "redraw"), ("ctrl+d", "quit")]
MENU_ROWS = 8
OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
# A terminal hyperlink (OSC 8) starts with its address and ends with none. The full screen never draws one: it reads
# the address to open it on a click, and only where web_link() made the link (Markdown from the model, as rich
# prints it); one that a command's output or the model's own text carried is not a link.
LINK = re.compile(r"\x1b\]8;[^;\x07\x1b]*;([^\x07\x1b]*)(?:\x07|\x1b\\)")
# rich numbers every link it draws, so a reply drawn again (another width, another theme) would differ from itself
LINK_ID = re.compile(r"\x1b\]8;id=[^;\x07\x1b]*;")
CSI = re.compile(r"\x1b\[[0-9;?<>=]*[ -/]*[@-~]")
WEB = re.compile(r"https?://[^\s\x00-\x1f\x7f]+")
web_links: set[str] = set()


def web_link(url: str) -> bool:
    """Whether *url* is one a click may open (a web address), noting that the renderer links to it."""
    if len(url) > 2000 or not WEB.fullmatch(url):
        return False
    web_links.add(url)
    return True


def open_url(url: str) -> bool:
    """Hand a web address to the desktop's browser; False where there is none to hand it to (over ssh, without a
    display). Not webbrowser.open: without a display it starts a text browser in this terminal, over the interface."""
    import shutil
    import subprocess
    if not WEB.fullmatch(url) or os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"):
        return False
    try:
        if sys.platform == "win32":
            os.startfile(url)                                            # type: ignore[attr-defined]
            return True
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        if not shutil.which(opener) or (sys.platform != "darwin" and not (os.environ.get("DISPLAY")
                                                                          or os.environ.get("WAYLAND_DISPLAY"))):
            return False
        subprocess.Popen([opener, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except OSError:
        return False
# Shift-, Ctrl- and Alt-Enter as terminals that tell them apart send them (CSI u, xterm's modifyOtherKeys): insert a
# new line. prompt_toolkit reads the xterm ones as a plain Enter, which sent a half-written message.
for _mod in "235":
    ANSI_SEQUENCES[f"\x1b[13;{_mod}u"] = ANSI_SEQUENCES[f"\x1b[27;{_mod};13~"] = Keys.ControlJ
BAR_MIN = 8                                           # cells: a context bar shorter than this is a percentage instead
SPIN = "◜◠◝◞◡◟"                                       # a pen going round, for something being waited for
REWIND = "\x00rewind"                                 # what read() returns for Esc Esc on an empty input
HISTORY = "\x00history"                               # for Ctrl-R: search what was sent (self.left holds the input)
MODEL = "\x00model"                                   # Alt-P: open the model picker
# what pasted text and images stand for in the input until it is sent: removed whole, never in part
PLACEHOLDER = re.compile(r"\[Pasted text #\d+ \+\d+ lines\]|\[Image #\d+\]")
# the thread's marks at the start of a log line: left out of what a drag copies
GUTTER = re.compile(r"^ (?:[├╰]─ |│ {0,2}|› )")
# Marks the full screen's log carries for a copy and never shows (no cell wide): where what is drawn beside the text
# ends (the thread, the › of your message), and the end of a line wrapped to the width, whose text goes on in the
# next one after a space or inside a word. A copy then takes the text as it was written, not as it was laid out.
TEXT_START, WRAP_SPACE, WRAP_JOIN = "\u2064", "\u2063", "\u2062"
MARKS = re.compile("[\u2062\u2063\u2064]")
LEAD = re.compile(r"\s*[^\w\s]*\s*")              # a wrapped line drawn again before each part
WORD = re.compile(r"[\w./~:@%+=-]+")                  # what a double click selects
mouse_capture = [True]                                # off (/mouse): the terminal's own selection works
_questions: list[Application[Any]] = []                # the questions (pickers, waits) on screen, newest last


def pad(text: str, width: int) -> str:
    """*text* padded with spaces to *width* terminal cells: str.ljust counts characters, and a row with CJK or an
    emoji in it came out wider than the rest."""
    return text + " " * max(width - get_cwidth(text), 0)


def redraw_questions() -> None:
    """A question on screen draws the log above it again: what the model prints while a picker is open shows."""
    for app in list(_questions):
        if app.is_running:
            app.invalidate()


def run_question(app: Application[Any], **kwargs: Any) -> Any:
    _questions.append(app)
    try:
        return app.run(**kwargs)
    finally:
        if app in _questions:
            _questions.remove(app)


class Host(Protocol):
    busy: bool
    palette: dict[str, str]

    def activity(self) -> Fragments: ...
    def footer_parts(self) -> tuple[str, float | None, str]: ...
    def interrupt(self) -> None: ...
    def on_paste(self, data: str) -> str: ...
    def paste_image(self) -> str | None: ...
    def expand_last(self) -> None: ...
    def take_back(self) -> str | None: ...


ANSWER_KEY = ("f2",)
TYPING_PAUSE = 1.0             # seconds without a key in the draft before a question may take the keyboard


def parse_key(name: Any) -> tuple[str, ...] | None:
    """A shortcut from the settings ("f4", "ctrl-y") as prompt_toolkit names it, or None for one that is not a
    function key or Ctrl with a letter: anything else is a key the input needs, or one terminals do not tell apart."""
    text = name.strip().lower().replace("+", "-") if isinstance(name, str) else ""
    m = re.fullmatch(r"f(\d{1,2})", text)
    if m:
        return (text,) if 1 <= int(m.group(1)) <= 24 and text != "f3" else None       # F3 skips the request
    m = re.fullmatch(r"(?:ctrl|control|c)-([a-z])", text)
    # Ctrl-M, Ctrl-I, Ctrl-J and Ctrl-H are how a terminal sends Enter, Tab, a new line and Backspace; Ctrl-C and
    # Ctrl-D must go on interrupting and quitting while a question waits.
    return (f"c-{m.group(1)}",) if m and m.group(1) not in "mijhcd" else None


def key_label(keys: tuple[str, ...]) -> str:
    return f"Ctrl-{keys[0][2:].upper()}" if keys[0].startswith("c-") else keys[0].upper()


def fit(text: str, width: int) -> str:
    """Cut *text* to *width* terminal cells, ending with … when cut."""
    if get_cwidth(text) <= width:
        return text
    out, used = "", 0
    for ch in text:
        w = get_cwidth(ch)
        if used + w > width - 1:
            break
        out, used = out + ch, used + w
    return out + "…"


def _clip_fragments(frags: Fragments, width: int) -> Fragments:
    """Cut styled *frags* to at most *width* terminal cells while stripping control chars and keeping ANSI styles."""
    if width <= 0:
        return []
    out: Fragments = []
    used = 0
    for st, text in frags:
        for ch in text:
            if ord(ch) < 32 or ord(ch) == 127:
                continue
            w = get_cwidth(ch)
            if used + w > width:
                return out
            out.append((st, ch))
            used += w
    return out


def hold_screen(app: Application[Any]) -> None:
    """Keep the alternate screen when `app` ends: the session's apps run one after another on one fixed screen,
    and the host leaves it once, at the end. Erasing goes to the top left by absolute position: after a resize the
    terminal may have moved the cursor, and prompt_toolkit's relative moves would then draw everything askew."""
    renderer = app.renderer
    reset, render = renderer.reset, renderer.render

    def render_unless_done(app: Any, layout: Any, is_done: bool = False) -> None:
        if is_done:                    # the "done" frame moves the cursor below the screen, which scrolls it a line
            renderer.output.cursor_goto(0, 0)
            renderer.output.flush()
            return
        render(app, layout, is_done)

    def erase(leave_alternate_screen: bool = True) -> None:
        out = renderer.output
        out.reset_attributes()
        out.cursor_goto(0, 0)
        out.erase_screen()
        out.flush()
        reset(False, False)

    renderer.render = render_unless_done  # type: ignore[method-assign]
    renderer.reset = lambda _scroll=False, leave_alternate_screen=True: reset(_scroll, False)  # type: ignore[method-assign]
    renderer.erase = erase  # type: ignore[method-assign]


Pos = tuple[int, int]                          # (line in the log, cell in the line)


class ScreenLog:
    """Everything the session prints, for the full screen: the Console writes here as to a terminal and the pane
    above the input shows the newest lines, or earlier ones while scrolled back (wheel, PgUp/PgDn). Dragging over
    it selects text, copied when the button is released."""

    def __init__(self, on_change: Callable[[], None] = lambda: None) -> None:
        self.lines: list[str] = [""]
        self.offset = 0                        # lines scrolled back from the newest
        self.page = 10
        self.top = 0                           # the log line at the pane's first row, as last drawn
        self.height = 0
        self.width = 0                         # of the pane, as last drawn
        self.on_change = on_change
        self.on_width: Callable[[int], None] = lambda w: None
        self.on_copy: Callable[[str], None] = lambda text: None
        self.on_link: Callable[[str], None] = lambda url: None
        self.lock = threading.RLock()
        self.sel: tuple[Pos, Pos] | None = None   # (the cell the drag started on, the cell it is on), both taken
        self.word = False                      # a double click's word: one cell is a selection too
        self._parsed: dict[str, tuple[Fragments, int, str | None]] = {}
        self.query = ""                        # Ctrl-F: what is searched for, marked wherever it is shown
        self.found: Pos | None = None          # the match moved to last
        self.marks: Callable[[], list[int]] = lambda: []   # the lines your messages start on (LogConsole)
        self._pressed = (0.0, (-1, -1))        # the last press, to tell a double click

    # a file for rich's Console
    def write(self, text: str) -> int:
        with self.lock:
            parts = LINK_ID.sub("\x1b]8;;", text).split("\n")
            self.lines[-1] += parts[0]
            self.lines.extend(parts[1:])
            if self.offset:                    # reading earlier output: keep it where it is
                self.offset += len(parts) - 1
        self.on_change()
        return len(text)

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return True

    def mark(self) -> int:
        """The line the next print starts on."""
        with self.lock:
            return len(self.lines) - 1

    def splice(self, start: int, text: str, whole: bool = False) -> None:
        """The log from line *start* on, drawn again: all of it (*whole*: a new width, or ctrl+o), which starts at
        the newest lines, or its end, which keeps the view where it is while scrolled back."""
        with self.lock:
            before = len(self.lines)
            self.lines = self.lines[:start] + LINK_ID.sub("\x1b]8;;", text).split("\n")
            if whole:
                self.offset, self.sel = 0, None
            elif self.offset:
                self.offset = max(0, self.offset + len(self.lines) - before)
        self.on_change()

    def scroll(self, lines: int) -> None:
        with self.lock:
            self.offset = max(0, self.offset + lines)
        self.on_change()

    def _count(self) -> int:
        """The lines there are to show: a last line still empty is where the next print goes, not a line."""
        return len(self.lines) - 1 if self.lines[-1] == "" else len(self.lines)

    def view(self, height: int) -> list[Fragments]:
        with self.lock:
            lines = self.lines[:self._count()]
            self.page, self.height = max(height - 2, 1), height
            self.offset = min(self.offset, max(len(lines) - height, 0))
            end = len(lines) - self.offset
            self.top = max(end - height, 0)
            shown = lines[self.top:end]
            sel, query, found = self._ordered(), self.query.lower(), self.found
        out = []
        for n, line in enumerate(shown, self.top):
            frags = self._parse(line)
            if query:
                text = "".join(t for _, t in frags).lower()
                starts = match_cells(text, query)
                if starts:
                    current = found[1] if found and found[0] == n else None
                    frags = highlight_matches(frags, starts, get_cwidth(query), current)
            if sel and sel[0][0] <= n <= sel[1][0]:
                lo, hi = self._bounds(n)
                frags = highlight(frags, max(sel[0][1] if n == sel[0][0] else 0, lo),
                                  min(sel[1][1] if n == sel[1][0] else 10**6, hi))
            out.append(frags)
        if self.offset and out:
            out[-1] = [("class:dim", f"  ↓ {self.offset} newer lines · scroll down, PgDn or End")]
        return out

    def plain(self, n: int) -> str:
        return "".join(t for _, t in self._parse(self.lines[n]))

    def show_line(self, line: int, row: int = 0) -> None:
        """Scroll so that log line *line* is on the pane's row *row* (as far as the log goes)."""
        with self.lock:
            height = self.height or 20
            self.offset = max(0, self._count() - (line - row) - height)
        self.on_change()

    def bottom(self) -> None:
        with self.lock:
            self.offset = 0
        self.on_change()

    # ---- Ctrl-F, and moving between your messages -------------------------------------------------------------- #
    def search(self, query: str, step: int = 0) -> tuple[int, int]:
        """Mark *query* everywhere and scroll to a match: the one moved to last while it still matches (as more is
        typed), else the nearest above it (*step* -1, as `less` searches up a log read from its end) or below it
        (+1). From the newest output at first; at either end it goes round. Returns (which match, how many)."""
        with self.lock:
            self.query = query
            q = query.lower()
            hits: list[Pos] = []
            if q:
                for n in range(self._count()):
                    text = self.plain(n).lower()
                    hits.extend((n, start) for start in match_cells(text, q))
            if not hits:
                self.found = None
                self.on_change()
                return 0, 0
            here = self.found or (self._count(), 0)
            if step == 0 and here in hits:
                pick = hits.index(here)
            elif step <= 0:
                before = [i for i, h in enumerate(hits) if h < here]
                pick = before[-1] if before else len(hits) - 1
            else:
                after = [i for i, h in enumerate(hits) if h > here]
                pick = after[0] if after else 0
            self.found = hits[pick]
        self.show_line(self.found[0], max((self.height or 20) // 2 - 1, 0))
        return pick + 1, len(hits)

    def end_search(self) -> None:
        with self.lock:
            self.query, self.found = "", None
        self.on_change()

    def to_mark(self, step: int) -> bool:
        """Scroll to the start of your message before (*step* -1) or after (+1) the one at the top of the pane; past
        the last one, to the newest output. False when there is none that way."""
        marks = sorted(self.marks())    # before self.lock: LogConsole takes its own lock first, then this one
        with self.lock:
            top = self.top              # the pane's first line, as last drawn
        ahead = [m for m in marks if m < top] if step < 0 else [m for m in marks if m > top]
        if not ahead:
            if step > 0 and self.offset:
                self.bottom()
                return True
            return False
        self.show_line(ahead[-1] if step < 0 else ahead[0])
        return True

    def _parse(self, line: str) -> Fragments:
        return self._read(line)[0]

    def _read(self, line: str) -> tuple[Fragments, int, str | None]:
        """*line* as drawn, the cell its text starts on, and what joins it to the next line when it was wrapped
        there (a space, or nothing inside a word; None at the end of a line of the text)."""
        if line not in self._parsed:
            if len(self._parsed) > 5000:
                self._parsed.clear()
            text = OSC.sub("", line.rsplit("\r", 1)[-1])     # prompt_toolkit's ANSI reads no OSC: its words stay
            frags = [(st, t) for st, t, *_ in to_formatted_text(ANSI(text))]
            plain = "".join(t for _, t in frags)
            end = plain.rstrip()
            join = " " if end.endswith(WRAP_SPACE) else "" if end.endswith(WRAP_JOIN) else None
            if TEXT_START in plain:
                start = get_cwidth(MARKS.sub("", plain[:plain.rindex(TEXT_START)]))
            else:                                      # printed without a mark: the thread is told by its look
                mark = GUTTER.match(plain)
                start = mark.end() if mark else 0
            frags = [(st, MARKS.sub("", t)) for st, t in frags if MARKS.sub("", t)]
            self._parsed[line] = (frags, start, join)
        return self._parsed[line]

    def link_at(self, n: int, cell: int) -> str | None:
        """The address of the link drawn on *cell* of log line *n*, where the renderer made one."""
        with self.lock:
            if not 0 <= n < len(self.lines):
                return None
            text = self.lines[n].rsplit("\r", 1)[-1]
        at, last, url = 0, 0, None
        for m in LINK.finditer(text):
            width = get_cwidth(MARKS.sub("", CSI.sub("", OSC.sub("", text[last:m.start()]))))
            if url and at <= cell < at + width:
                return url
            at, last = at + width, m.end()
            url = m.group(1) if m.group(1) in web_links else None
        return None

    def _bounds(self, n: int) -> tuple[int, int]:
        """The cells of log line *n* a selection takes: its text, not what is drawn beside it or after it."""
        frags, start, _ = self._read(self.lines[n])
        return start, get_cwidth("".join(t for _, t in frags).rstrip())

    # ---- selection -------------------------------------------------------------------------------------------- #
    def _ordered(self) -> tuple[Pos, Pos] | None:
        """The selection from its first cell up to the cell after its last (a press and release on one cell, a
        click, selects nothing)."""
        if not self.sel or (self.sel[0] == self.sel[1] and not self.word):
            return None
        first, last = min(self.sel), max(self.sel)
        return first, (last[0], last[1] + 1)

    def press(self, row: int, col: int) -> None:
        with self.lock:
            at = (self.top + row, col)
            last, self._pressed = self._pressed, (time.time(), at)
            self.sel, self.word = (at, at), False
            if self._pressed[0] - last[0] < 0.4 and last[1] == at and at[0] < len(self.lines):
                text = self.plain(at[0])               # a double click: the word under it
                for m in WORD.finditer(text):
                    start = get_cwidth(text[:m.start()])
                    end = start + get_cwidth(m.group(0))
                    if start <= col < end:
                        self.sel, self.word = ((at[0], start), (at[0], end - 1)), True
                        break
        self.on_change()

    def unselect(self) -> None:
        with self.lock:
            self.sel = None
        self.on_change()

    def drag(self, row: int, col: int) -> None:
        with self.lock:
            if self.sel is None:
                return
            if row <= 0 and self.top > 0:                       # at an edge, the log scrolls under the drag
                self.offset += 1
            elif row >= self.height - 1 and self.offset:
                self.offset -= 1
            self.sel = (self.sel[0], (self.top + max(0, min(row, self.height - 1)), col))
        self.on_change()

    def release(self) -> None:
        text = self.selected()
        if text:
            self.on_copy(text)
        else:
            with self.lock:
                self.sel = None
        self.on_change()

    def selected(self) -> str:
        with self.lock:
            sel = self._ordered()
            if not sel:
                return ""
            lines = self.lines[sel[0][0]:sel[1][0] + 1]
        out: list[str] = []
        join: str | None = None
        lead = ""                                      # what the line that was wrapped starts with: a quote's ▌
        for n, line in enumerate(lines, sel[0][0]):
            frags, start, wrapped = self._read(line)
            start = max(sel[0][1] if n == sel[0][0] else 0, start)
            text = cells("".join(t for _, t in frags), start, sel[1][1] if n == sel[1][0] else 10**6).rstrip()
            if join is not None and out:               # the line before was wrapped here: the text goes on
                if lead.strip() and text.startswith(lead):
                    text = text[len(lead):]
                out[-1] += join + text.lstrip() if out[-1] else text.lstrip()
            else:
                out.append(text)
                lead = LEAD.match(text).group()  # type: ignore[union-attr]
            join = wrapped
        return textwrap.dedent("\n".join(out)) if len(out) > 1 else "\n".join(out)

    def window(self, live: Callable[[], list[Fragments]] = lambda: []) -> Window:
        """The pane. *live*: rows drawn right after the newest line, so that a short conversation has its blank
        rows above the input and not in the middle of the thread."""
        return Window(LogControl(self, live), wrap_lines=False, height=lambda: Dimension(preferred=len(live())))


def cells(text: str, start: int, end: int) -> str:
    """The characters of *text* that sit in terminal cells start..end (end not included)."""
    out, col = [], 0
    for ch in text:
        if start <= col < end:
            out.append(ch)
        col += get_cwidth(ch)
    return "".join(out)


def match_cells(text: str, query: str) -> list[int]:
    """Cell offsets of non-overlapping matches in lowercased text. Measure each gap just once."""
    starts = []
    at = text.find(query)
    if at < 0 or not query:
        return starts
    width = get_cwidth(query)
    pos = col = 0
    while at >= 0:
        col += get_cwidth(text[pos:at])
        starts.append(col)
        col += width
        pos = at + len(query)
        at = text.find(query, pos)
    return starts


def highlight_matches(frags: Fragments, starts: list[int], width: int, current: int | None) -> Fragments:
    """Walk the styled line once, advancing through matches in display order."""
    out: Fragments = []
    col = i = 0
    for style, text in frags:
        for ch in text:
            while i < len(starts) and col >= starts[i] + width:
                i += 1
            mark = ""
            if i < len(starts) and col >= starts[i]:
                mark = " class:search.current" if starts[i] == current else " class:search"
            out.append((style + mark, ch))
            col += get_cwidth(ch)
    return out


def highlight(frags: Fragments, start: int, end: int, mark: str = " reverse") -> Fragments:
    """*frags* with cells start..end shown reversed (a selection), or in the style *mark* (a match)."""
    out: Fragments = []
    col = 0
    for st, text in frags:
        for ch in text:
            out.append((st + mark if start <= col < end else st, ch))
            col += get_cwidth(ch)
    return out


class LogConsole:
    """Wraps the session's rich Console on the full screen: every print is kept, with the log line it starts on, so
    the log can be drawn again from any print on: all of it at a new width, or from a block that changed (a run of
    commands growing, then folding into its summary line)."""

    def __init__(self, console: Any, log: ScreenLog) -> None:
        self.console, self.log = console, log
        self.blocks: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        self.starts: list[int] = []
        self.lock = threading.RLock()
        original = console.print

        def print_(*objects: Any, **kwargs: Any) -> None:
            with self.lock:
                n = len(self.blocks)
                self.blocks.append((objects, kwargs))
                self.starts.append(log.mark())
                original(*objects, **kwargs)
                for obj in objects:
                    if hasattr(obj, "bind"):
                        obj.bind(lambda n=n: self.redraw_from(n))
        self.print = original
        console.print = print_
        log.on_width = self.reflow
        log.marks = self.marks

    def clear(self) -> None:
        with self.lock:
            self.blocks, self.starts = [], []
            self.log.splice(0, "", whole=True)

    def mark(self) -> int:
        """The print the next one will be, for drop_from."""
        with self.lock:
            return len(self.blocks)

    def drop_from(self, n: int) -> None:
        """Take every print from *n* on off the screen: the part of a reply a cut connection left, before the
        retry writes the reply again."""
        with self.lock:
            if n >= len(self.blocks):
                return
            line = self.starts[n]
            del self.blocks[n:], self.starts[n:]
            self.log.splice(line, "")

    def marks(self) -> list[int]:
        """The log lines your messages start on."""
        with self.lock:
            return [self.starts[i] for i, (objects, _) in enumerate(self.blocks)
                    if any(getattr(o, "tag", "") == "user" for o in objects)]

    def reflow(self, width: int, force: bool = False) -> None:
        """Draw it all again at a new *width*. While scrolled back the print at the top of the pane stays there (a
        resize jumped to the newest output); ctrl+o (*force*) shows the newest."""
        with self.lock:
            if width == self.console.width and not force:
                return
            self.console.width = width
            anchor = None
            if self.log.offset and not force and self.starts:
                top = self.log.top
                n = max((i for i, start in enumerate(self.starts) if start <= top), default=0)
                anchor = (n, top - self.starts[n])
            self.redraw_from(0)
            if anchor is not None:
                n, within = anchor
                end = self.starts[n + 1] if n + 1 < len(self.starts) else self.log._count()
                self.log.show_line(min(self.starts[n] + within, max(end - 1, self.starts[n])))

    def redraw_from(self, n: int, *, preserve_view: bool = False) -> None:
        with self.lock:
            if n >= len(self.blocks):
                return
            texts = []
            for objects, kwargs in self.blocks[n:]:
                with self.console.capture() as cap:
                    self.print(*objects, **kwargs)
                texts.append(cap.get())
            line = self.starts[n]
            for i, text in enumerate(texts):
                self.starts[n + i] = line
                line += text.count("\n")
            self.log.splice(self.starts[n], "".join(texts), whole=n == 0 and not preserve_view)


class TypingRow(BufferControl):
    """The row of a question to type an answer on: a click on it moves the highlight there."""

    def __init__(self, on_click: Callable[[], None], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.on_click = on_click

    def mouse_handler(self, mouse_event: MouseEvent) -> Any:
        if mouse_event.event_type == MouseEventType.MOUSE_UP:
            self.on_click()
        return super().mouse_handler(mouse_event)


class LogControl(UIControl):
    def __init__(self, log: ScreenLog, live: Callable[[], list[Fragments]] = lambda: []) -> None:
        self.log, self.live = log, live

    def create_content(self, width: int, height: int) -> UIContent:
        if width != self.log.width:
            self.log.width = width
            self.log.on_width(width)
        live = self.live()[:height]
        lines = self.log.view(height - len(live)) + live
        return UIContent(get_line=lambda i: lines[i], line_count=len(lines))

    def mouse_handler(self, mouse_event: MouseEvent) -> Any:
        kind, at = mouse_event.event_type, mouse_event.position
        if kind == MouseEventType.SCROLL_UP:
            self.log.scroll(3)
        elif kind == MouseEventType.SCROLL_DOWN:
            self.log.scroll(-3)
        elif kind == MouseEventType.MOUSE_DOWN and mouse_event.button == MouseButton.LEFT:
            if self.live() and at.y >= self.log.height:      # scrolled back, a line out of sight is behind these rows
                self.log.unselect()
            else:
                self.log.press(at.y, self._cell(at))
        elif kind == MouseEventType.MOUSE_MOVE and mouse_event.button == MouseButton.LEFT:
            self.log.drag(at.y, self._cell(at))
        elif kind == MouseEventType.MOUSE_UP and mouse_event.button not in (MouseButton.RIGHT, MouseButton.MIDDLE):
            cell = self._cell(at)
            with self.log.lock:
                here = (self.log.top + at.y, cell)
                moved = self.log.sel is not None and not self.log.word and self.log.sel[1] != here
                clicked = self.log.sel == (here, here) and not self.log.word     # not a drag, not a word picked
            if moved:                        # the release cell is part of the drag; a click on an edge scrolls not
                self.log.drag(at.y, cell)
            self.log.release()
            url = self.log.link_at(*here) if clicked else None
            if url:
                self.log.on_link(url)
        else:
            return NotImplemented
        return None

    def _cell(self, at: Any) -> int:
        """The display cell *at.x* points at: prompt_toolkit reports the mouse's column as a character index into
        the line, while the log selects by display cell, so a wide character (CJK, emoji) must be measured."""
        with self.log.lock:
            n = self.log.top + at.y
            if not 0 <= n < len(self.log.lines):
                return at.x
            return get_cwidth(self.log.plain(n)[:at.x])

    def is_focusable(self) -> bool:
        return False


def copy_to_clipboard(text: str, output: Any) -> None:
    """pbcopy, xclip or wl-copy (clip on Windows) when there is one; otherwise OSC 52, which asks the terminal itself
    (also over ssh)."""
    import base64
    import shutil
    import subprocess
    windows = sys.platform == "win32"
    for cmd in ([["clip"]] if windows else (["pbcopy"], ["wl-copy"], ["xclip", "-selection", "clipboard"])):
        if shutil.which(cmd[0]) and not os.environ.get("SSH_CONNECTION"):
            try:
                # clip reads the console's code page unless the text starts with a UTF-16 byte order mark
                subprocess.run(cmd, input=text.encode("utf-16" if windows else "utf-8"), timeout=2, check=True)
                return
            except (OSError, subprocess.SubprocessError):
                break
    output.write_raw("\x1b]52;c;" + base64.b64encode(text.encode()).decode() + "\x07")
    output.flush()


class ShellMark(Processor):
    """In shell mode the `!` (or `!!`) the input starts with is the prompt: coloured, and set off from the command
    by a space where the `› ` was. Drawn after a mark of its own as well, it read "! !ls"."""

    def apply_transformation(self, ti: TransformationInput) -> Transformation:
        text = ti.document.text
        if ti.lineno != 0 or not text.startswith("!"):
            return Transformation(ti.fragments)
        n = 2 if text.startswith("!!") else 1
        frags = explode_text_fragments(ti.fragments)
        return Transformation([("class:prompt.shell", "!" * n + " ")] + list(frags[n:]),
                              source_to_display=lambda i: i if i < n else i + 1,
                              display_to_source=lambda i: min(i, n) if i <= n else i - 1)


def default_editor() -> str:
    import shutil
    if sys.platform == "win32":
        return "notepad"
    return "nano" if shutil.which("nano") else "vi"


def editor_command(path: str, text: str) -> list[str]:
    """$VISUAL or $EDITOR (else nano or vi; Notepad on Windows) on *path*, told to put the cursor at the end of
    *text* where its command line takes a place to start at: going on from where the input left off."""
    import shutil
    raw = os.environ.get("VISUAL") or os.environ.get("EDITOR") or default_editor()
    argv = osutil.split_command(raw) or [default_editor()]
    lines = text.split("\n")
    line, col = len(lines), len(lines[-1]) + 1
    found = shutil.which(argv[0])
    # by what it is: macOS's nano is pico under another name, and takes a line but no column
    name = os.path.basename(os.path.realpath(found) if found else argv[0]).split(".")[0]   # vim.basic is vim
    if name in ("vim", "nvim", "gvim", "mvim"):
        argv.append("+normal! G$")
    elif name in ("vi", "nvi", "pico"):
        argv.append(f"+{line}")
    elif name in ("nano", "rnano"):
        argv.append(f"+{line},{col}")
    elif name in ("emacs", "emacsclient", "micro"):
        argv.append(f"+{line}:{col}")
    return argv + [path]


class InputBuffer(Buffer):
    """Collapsed pastes and images are single editable units, including vi edits and the kill ring."""

    _restoring = False

    def span(self, start: int, end: int) -> tuple[int, int]:
        for token in PLACEHOLDER.finditer(self.text):
            if start == end and token.start() < start < token.end():
                return token.end(), token.end()
            if start < token.end() and end > token.start():
                start, end = min(start, token.start()), max(end, token.end())
        return start, end

    def set_document(self, value: Document, bypass_readonly: bool = False) -> None:
        old, new = self.text, value.text
        if not self._restoring and old != new and PLACEHOLDER.search(old):
            start = 0
            while start < min(len(old), len(new)) and old[start] == new[start]:
                start += 1
            end, tail = len(old), len(new)
            while end > start and tail > start and old[end - 1] == new[tail - 1]:
                end, tail = end - 1, tail - 1
            left, right = self.span(start, end)
            if (left, right) != (start, end):
                replacement = new[start:tail]
                text = old[:left] + replacement + old[right:]
                cursor = value.cursor_position
                cursor = (cursor + len(text) - len(new) if cursor > tail else
                          left + len(replacement) if cursor >= start else min(cursor, left))
                value = Document(text, max(0, min(cursor, len(text))))
        super().set_document(value, bypass_readonly=bypass_readonly)

    @Buffer.text.setter
    def text(self, value: str) -> None:
        self.set_document(Document(value, min(self.cursor_position, len(value))))

    def restore_document(self, value: Document) -> None:
        """Known complete input (history, an editor or a returned message) is not a partial token edit."""
        super().set_document(value)

    def insert_text(self, data: str, overwrite: bool = False, move_cursor: bool = True,
                    fire_event: bool = True) -> None:
        if overwrite:
            super().insert_text(data, overwrite=True, move_cursor=move_cursor, fire_event=fire_event)
            return
        self.cursor_position, _ = self.span(self.cursor_position, self.cursor_position)
        self._restoring = True
        try:
            super().insert_text(data, move_cursor=move_cursor, fire_event=fire_event)
        finally:
            self._restoring = False

    def paste_clipboard_data(self, data: ClipboardData, paste_mode: PasteMode = PasteMode.EMACS,
                             count: int = 1) -> None:
        original = self.document
        if data.type == SelectionType.CHARACTERS:
            pos = min(len(self.text), self.cursor_position + (paste_mode == PasteMode.VI_AFTER))
            pos, _ = self.span(pos, pos)
            text = self.text[:pos] + data.text * count + self.text[pos:]
            cursor = pos + len(data.text) * count - (paste_mode != PasteMode.EMACS)
            self.restore_document(Document(text, max(0, cursor)))
        else:
            self.restore_document(original.paste_clipboard_data(data, paste_mode=paste_mode, count=count))
        self.document_before_paste = original

    def undo(self) -> None:
        self._restoring = True
        try:
            super().undo()
        finally:
            self._restoring = False

    def redo(self) -> None:
        self._restoring = True
        try:
            super().redo()
        finally:
            self._restoring = False

    def cut_tokens(self, document: Document) -> tuple[Document, ClipboardData]:
        ranges = list(document.selection_ranges())
        if not any(self.span(start, end) != (start, end) for start, end in ranges if start != end):
            return document.cut_selection()
        remaining, copied, last = [], [], 0
        for start, end in ranges:
            start, end = self.span(start, end) if start != end else (start, end)
            remaining.append(self.text[last:start])
            copied.append(self.text[start:end])
            last = end
        remaining.append(self.text[last:])
        kind = document.selection.type
        text = "\n".join(copied)
        if kind == SelectionType.LINES:
            text = text.removesuffix("\n")
        start, _ = self.span(*ranges[0])
        return Document("".join(remaining), start), ClipboardData(text, kind)

    def copy_selection(self, _cut: bool = False) -> ClipboardData:
        document, data = self.cut_tokens(self.document)
        if _cut:
            self.restore_document(document)
        self.selection_state = None
        return data

    def delete_before_cursor(self, count: int = 1) -> str:
        if count <= 0:
            return ""
        start, end = self.span(max(0, self.cursor_position - count), self.cursor_position)
        deleted = self.text[start:end]
        self.restore_document(Document(self.text[:start] + self.text[end:], start))
        return deleted

    def delete(self, count: int = 1) -> str:
        if count <= 0:
            return ""
        start, end = self.span(self.cursor_position, min(len(self.text), self.cursor_position + count))
        deleted = self.text[start:end]
        self.restore_document(Document(self.text[:start] + self.text[end:], start))
        return deleted


class InputArea:
    """One Application, run once per message: `read()` returns the text when Enter sends it."""

    def __init__(self, host: Host, *, commands: dict[str, str], files: Any, history: History, style: Any,
                 needs_arg: set[str] = frozenset(), input: Any = None, output: Any = None,
                 log: "ScreenLog | None" = None, vim: bool = False,
                 answer_key: tuple[str, ...] = ANSWER_KEY) -> None:
        self.host, self.commands, self.files, self.needs_arg = host, commands, files, needs_arg
        self.answer_key = answer_key
        self.skills: list[str] = []            # "/name" of each skill, offered in the middle of a message
        self.buffer = InputBuffer(history=history, multiline=True, on_text_changed=lambda _: self._text_changed())
        self.answer = Buffer(multiline=False, on_text_changed=lambda _: self._answer_changed())
        self.question: dict[str, Any] | None = None
        self.answers: list[str] = []            # what is typed so far, one per question of the request below
        self.answers_for: str | None = None
        self.at = 0                             # the question in view
        # The highlighted row of each question: one of its choices, or the line to type on, which comes after them.
        # It is where Enter would land and not an answer: only Enter, or typing, puts something in `answers`.
        self.focus: list[int] = []
        self.submit_row = 0                     # on the page that sends several answers: Submit, or Cancel
        self.left: str | None = None           # the request the person went back to the draft from
        self.typed_at = 0.0                    # when the draft last changed to something
        self.find = Buffer(multiline=False, on_text_changed=lambda _: self._find_changed())   # Ctrl-F's query
        self.finding: str | None = None        # Ctrl-F: "typing" the query, or "moving" between its matches
        self.found = (0, 0)                    # (which match, how many)
        self.left = ""                         # what was in the input when Ctrl-R left it
        self.last_ctrl_d = 0.0
        self.menu: list[tuple[str, str, str]] = []      # (text to insert, label, description)
        self.menu_at = 0
        self.menu_closed = False
        self.help = False
        self.help_page = 0
        self.flash_text, self.flash_until = "", 0.0
        self.last_ctrl_c = 0.0
        self.last_esc = 0.0
        self.slam: meter.Slam | None = None
        self.bar_origin = (0, 12)                          # where the footer's bar is: (column, cells)
        self.bar_kind = "wide"                             # meter.KINDS
        self.log = log
        self._wake = threading.Event()
        self._closed = threading.Event()
        self._flash_seq = 0
        self._flash_dispatched = 0
        self._type_seq = 0
        self._question_dispatched: tuple[str, int] | None = None
        refresh_ms = tui_redraw_policy.app_refresh_ms(log is not None)
        poll_ms = tui_redraw_policy.size_poll_ms(self._has_sigwinch())
        parts = self._layout() if log is None else HSplit([log.window(self._live), self._layout()])
        self.app = Application(layout=Layout(parts, focused_element=self.input_window),
                               key_bindings=self._bindings(), style=style, erase_when_done=log is None,
                               before_render=lambda _: self._sync_question(),
                               full_screen=log is not None,
                               refresh_interval=refresh_ms / 1000.0 if refresh_ms else None,
                               terminal_size_polling_interval=poll_ms / 1000.0 if poll_ms else None,
                               input=input, output=output,
                               color_depth=colour_depth(),
                               mouse_support=Condition(lambda: log is not None and mouse_capture[0]),
                               editing_mode=EditingMode.VI if vim else EditingMode.EMACS)
        if log is not None:
            hold_screen(self.app)

            def copied(text: str) -> None:
                copy_to_clipboard(text, self.app.output)
                self.flash(f"Copied {len(text)} characters", 2.0)
            log.on_copy = copied

            def followed(url: str) -> None:
                if open_url(url):
                    self.flash(f"Opening {url}", 3.0)
                else:                                  # over ssh, or no desktop: the address is still of use
                    copy_to_clipboard(url, self.app.output)
                    self.flash(f"No browser to open here: copied {url}", 4.0)
            log.on_link = followed
        self.app.ttimeoutlen = 0.1            # a lone Esc acts at once; Esc then Enter still adds a line
        self.app.timeoutlen = 0.15            # (Esc is also the start of Esc-Enter: wait for that only briefly)
        self._animate_thread = threading.Thread(target=self._animate, name="freehand-animate", daemon=True)
        self._animate_thread.start()

    @staticmethod
    def _has_sigwinch() -> bool:
        # prompt_toolkit registers SIGWINCH only on POSIX main threads; elsewhere polling is required.
        return sys.platform != "win32" and threading.current_thread() is threading.main_thread()

    def wake(self) -> None:
        """Wake the animator after state or deadline changes so idle sessions need no polling."""
        self._wake.set()

    def _wake_if_unblocked(self) -> None:
        if tui_redraw_policy.unblock_wake(
            self.finding is None and not self.question, bool(self._pending_questions())
        ):
            self.wake()

    def close(self) -> None:
        """Stop the animator thread cleanly when the session ends."""
        self._closed.set()
        self._wake.set()

    def _next_deadline(self, now: float, mono: float) -> tuple[bool, int, list[tuple[str, Any]]]:
        due: list[tuple[str, Any]] = []
        rem_ms: int | None = None

        flash_seq, flash_until = self._flash_seq, self.flash_until
        if flash_seq != self._flash_dispatched and flash_until > 0.0:
            delta = flash_until - now
            if delta <= 0.0:
                due.append(("flash", flash_seq))
                rem_ms = 0
            else:
                ms = max(1, math.ceil(delta * 1000.0))
                rem_ms = ms if rem_ms is None else min(rem_ms, ms)

        if not self.question and self.finding is None:
            pending = self._pending_questions()
            if pending and pending[0]["id"] != self.left:
                token = (pending[0]["id"], self._type_seq)
                if token != self._question_dispatched:
                    delta = (self.typed_at + TYPING_PAUSE) - mono
                    if delta <= 0.0:
                        due.append(("question", token))
                        rem_ms = 0
                    else:
                        ms = max(1, math.ceil(delta * 1000.0))
                        rem_ms = ms if rem_ms is None else min(rem_ms, ms)

        if rem_ms is None:
            return False, 0, due
        return True, rem_ms, due

    def _disarm_due(self, due: list[tuple[str, Any]]) -> None:
        for kind, token in due:
            if kind == "flash":
                self._flash_dispatched = token
            elif kind == "question":
                self._question_dispatched = token

    def _animate(self) -> None:
        """Drive busy shimmer frames and one-shot UI deadlines without polling while idle."""
        frame_s = tui_redraw_policy.busy_frame_ms() / 1000.0
        next_busy_at = 0.0
        while True:
            # Clear before sampling state so a concurrent wake() never gets lost before wait().
            self._wake.clear()
            if self._closed.is_set():
                return
            running = bool(self.app.is_running)
            busy = bool(self.host.busy)
            slam = self.slam is not None
            notifies = bool(getattr(self.host, "notifies_busy", False))
            now, mono = time.time(), time.monotonic()

            if not (running and busy and not slam):
                next_busy_at = 0.0
                busy_due, busy_rem = False, 0
            elif mono >= next_busy_at:
                busy_due, busy_rem = True, 0
            else:
                busy_due = False
                busy_rem = max(1, math.ceil((next_busy_at - mono) * 1000.0))

            has_dl, dl_ms, due = self._next_deadline(now, mono)
            if tui_redraw_policy.animate_redraw(running, busy, slam, busy_due, has_dl, dl_ms):
                self._disarm_due(due)
                if busy and busy_due and not slam:
                    next_busy_at = mono + frame_s
                    busy_rem = 0
                self.app.invalidate()
                # Recompute remaining armed deadlines (e.g. a later question after a flash expires).
                has_dl, dl_ms, _ = self._next_deadline(now, mono)

            sleep_ms = tui_redraw_policy.animate_sleep_ms(
                running, busy, slam, notifies, busy_rem, has_dl, dl_ms
            )
            if self._closed.is_set():
                return
            self._wake.wait(timeout=sleep_ms / 1000.0 if sleep_ms else None)

    # ---- state ------------------------------------------------------------------------------------------------- #
    def read(self, prefill: str = "") -> str:
        self.buffer.reset(Document(prefill, len(prefill)))
        self.menu_closed, self.help = False, False
        self._text_changed()
        if self.finding:
            self.end_find()
        if self.log is not None:
            self.log.offset = 0                # back to the newest output
        poll_ms = tui_redraw_policy.size_poll_ms(self._has_sigwinch())
        self.app.terminal_size_polling_interval = poll_ms / 1000.0 if poll_ms else None
        try:
            return self.app.run(pre_run=self.wake)
        finally:
            self.wake()

    @property
    def vim(self) -> bool:
        return self.app.editing_mode == EditingMode.VI

    def set_vim(self, on: bool) -> None:
        self.app.editing_mode = EditingMode.VI if on else EditingMode.EMACS
        self.app.vi_state.input_mode = InputMode.INSERT

    # ---- Ctrl-F: search what is on the full screen ----------------------------------------------------------- #
    def start_find(self) -> None:
        if self.log is None:
            self.flash("Search works on the full screen; scroll the terminal back instead", 2.0)
            return
        self.finding = "typing"
        self.find.reset()
        self.found = (0, 0)
        self.app.layout.focus(self.find)

    def _find_changed(self) -> None:
        if self.finding and self.log is not None:
            self.finding = "typing"
            self.found = self.log.search(self.find.text)

    def step_find(self, step: int) -> None:
        if self.log is not None and self.find.text:
            self.found = self.log.search(self.find.text, step)

    def end_find(self) -> None:
        """Esc: the marks go; the log stays where the search left it (End or PgDn goes back to the newest)."""
        self.finding = None
        if self.log is not None:
            self.log.end_search()
        try:
            self.app.layout.focus(self.buffer)
        except ValueError:                     # not on the screen (a test without one)
            pass
        self._wake_if_unblocked()

    def edit_in_editor(self) -> None:
        """Ctrl-G: the message in $VISUAL or $EDITOR, the cursor at its end where the editor takes a line; what is
        saved comes back into the input to read over and send. On the full screen the editor draws on the terminal's
        own screen; it is taken back after, and drawn whole (nano left a blank page until Ctrl-L)."""
        import shlex
        import subprocess
        import tempfile
        from prompt_toolkit.application import run_in_terminal

        expand = getattr(self.host, "expand_pastes", lambda text: text)
        text = expand(self.buffer.text)
        fd, path = tempfile.mkstemp(prefix="freehand-", suffix=".md")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        argv = editor_command(path, text)
        out = self.app.output

        def run() -> int | None:
            try:
                return subprocess.call(osutil.resolve_command(argv))    # `code` is code.cmd on Windows
            except OSError:
                return None
            finally:
                if self.log is not None:
                    out.write_raw("\x1b[?1049h\x1b[2J")   # back to the full screen, whichever screen the editor left
                    out.flush()

        async def edit() -> None:
            try:
                code = await run_in_terminal(run, in_executor=True)
                if code is None:
                    self.flash(f"Could not start the editor {shlex.join(argv[:1])}: set $VISUAL or $EDITOR", 4.0)
                elif code == 0:
                    with open(path, encoding="utf-8", errors="replace") as f:
                        new = f.read()
                    new = new[:-1] if new.endswith("\n") else new
                    self.buffer.restore_document(Document(new, len(new)))
            finally:
                os.unlink(path)
                self.app.renderer.clear()
                self.app.invalidate()
        self.app.create_background_task(edit())

    def play_slam(self, before: float, after: float, note: str = "", by_model: bool = True,
                  on_done: Callable[[], None] | None = None) -> None:
        """Animate the context bar from `before` to `after` (shares of the window), redrawing at the slam's rate;
        `on_done` runs as the stage closes, also when it is cut short."""
        slam = self.slam = meter.Slam(before, after, note, by_model=by_model)

        def tick() -> None:
            try:
                while self.slam is slam and not slam.done():
                    self.app.invalidate()
                    time.sleep(1 / meter.REFRESH)
            finally:
                if on_done:
                    on_done()
                if self.slam is slam:
                    self.slam = None
                self.app.invalidate()
                self.wake()
        threading.Thread(target=tick, daemon=True).start()

    def clear_input(self) -> None:
        """Esc Esc or Ctrl-C on what is typed: cleared, not lost; ↑ brings it back, as it does a sent message."""
        self.buffer.history.append_string(self.buffer.text)
        self.buffer.reset()
        # reset() leaves the history to be read back at the next repaint; ↑ can arrive before that, on Windows often
        self.buffer.load_history_if_not_yet_loaded()
        self.flash("Cleared · ↑ brings it back", 2.0)

    def give_back(self, text: str) -> None:
        """From the working thread: put *text* in the input, before whatever is being typed there."""
        def put() -> None:
            typed = self.buffer.text
            joined = text + ("\n\n" + typed if typed.strip() else "")
            self.buffer.restore_document(Document(joined, len(text)))
            self.app.invalidate()
        loop = getattr(self.app, "loop", None)
        if self.app.is_running and loop is not None:
            loop.call_soon_threadsafe(put)
        else:
            put()

    def flash(self, text: str, seconds: float = 4.0) -> None:
        self.flash_text, self.flash_until = text, time.time() + seconds
        self._flash_seq += 1
        self.app.invalidate()
        self.wake()

    def shell_mode(self) -> bool:
        return self.buffer.text.startswith("!")

    def _suggestion(self) -> str:
        if self.buffer.text or self.host.busy or self.finding or self.question or self.help:
            return ""
        return getattr(self.host, "suggestion", "")

    def _text_changed(self) -> None:
        if self.buffer.text and getattr(self.host, "suggestion_turn", None) and not self.host.suggestion:
            self.host.dismiss_suggestion()  # editing cancels a pending request, but hides a finished hint
        self.typed_at = time.monotonic() if self.buffer.text else 0.0    # a sent or emptied draft is not typing
        self._type_seq += 1
        if self._pending_questions():
            self.wake()
        self.menu_closed = False
        self.help = False
        self.menu, self.menu_at = self._suggest(self.buffer.document.text_before_cursor), 0

    def _suggest(self, before: str) -> list[tuple[str, str, str]]:
        if before.startswith("/") and " " not in before and "\n" not in before:
            starts = [c for c in self.commands if c.startswith(before)]
            inside = [c for c in self.commands if before[1:] and before[1:] in c[1:] and c not in starts]
            return [(c, c, self.commands[c]) for c in starts + inside]
        word = before.split()[-1] if before and not before[-1].isspace() else ""
        if word.startswith("/") and len(before) > len(word) and not before.startswith("!"):
            visible = usercommands.prose(before)
            if not visible.endswith(word):
                return []
            # in the middle of a message only skills complete, and one already named is not offered again
            named = {"/" + m[1].lower() for m in usercommands.INLINE.finditer(visible[:-len(word)])}
            starts = [c for c in self.skills if c.startswith(word.lower()) and c not in named]
            inside = [c for c in self.skills if len(word) > 1 and word[1:].lower() in c[1:] and c not in starts
                      and c not in named]
            return [(c, c, self.commands.get(c, "")) for c in starts + inside]
        if word.startswith("@") and self.files is not None:
            # a folder goes in without the space after it, and the menu stays open on what is inside it
            return [("@" + p + ("" if p.endswith("/") else " "), p, "folder" if p.endswith("/") else "")
                    for p in self.files.matches(word[1:], 30)]
        return []

    def menu_visible(self) -> bool:
        return bool(self.menu) and not self.menu_closed

    def _accept_menu(self) -> str:
        insert = self.menu[self.menu_at][0]
        before = self.buffer.document.text_before_cursor
        token = before.split()[-1]
        self.buffer.delete_before_cursor(len(token))
        self.buffer.insert_text(insert)
        self.menu_closed = not insert.endswith("/")
        return insert

    def _remember(self, text: str) -> None:
        if text.strip():
            # what a placeholder stands for: recalled later, "[Pasted text #1 +60 lines]" pointed at nothing
            keep = getattr(self.host, "for_history", None)
            kept = keep(text) if keep else text
            strings = self.buffer.history.get_strings()
            if kept.strip() and (not strings or strings[-1] != kept):
                self.buffer.history.append_string(kept)

    def _submit(self) -> None:
        text = self.buffer.text
        self._remember(text)
        self.app.exit(result=text)

    def _placeholder(self, before: bool) -> tuple[int, int] | None:
        """The span of the paste or image placeholder that Backspace (*before* the cursor) or Delete would cut."""
        doc = self.buffer.document
        pos = doc.cursor_position
        for m in PLACEHOLDER.finditer(doc.text):
            if (m.start() < pos <= m.end()) if before else (m.start() <= pos < m.end()):
                return m.span()
        return None

    # ---- keys -------------------------------------------------------------------------------------------------- #
    def _pending_questions(self) -> list[dict[str, Any]]:
        box = getattr(self.host, "questions", None)
        return box.snapshot() if box else []

    def _choices(self, index: int | None = None) -> list[str]:
        questions, index = self.question["questions"], self.at if index is None else index
        return questions[index].get("options", []) if index < len(questions) else []

    def _drafted(self) -> None:
        self.host.questions.draft(self.question["id"], any(text.strip() for text in self.answers))

    def _answer_changed(self) -> None:
        if self.question and not self._reviewing():
            text = self.answer.text
            if text:
                self.focus[self.at] = len(self._choices())         # typing is an answer of its own
                self.answers[self.at] = text
            elif self.answers[self.at] not in self._choices():     # a chosen answer leaves the line empty
                self.answers[self.at] = ""
            self._drafted()

    def _sync_question(self) -> None:
        # Only change focus on the UI thread, not the worker that finished the turn.
        if self.question:
            key = self.question["id"]
            self.question = next((q for q in self._pending_questions() if q["id"] == key), None)
            if not self.question:
                self.app.layout.focus(self.buffer)
                self._wake_if_unblocked()
        if not self.question and self.finding is None:
            # A question is answered where it arrives, whatever is in the draft, which stays as it is. Only keys
            # on their way to the draft are kept out of the answer: the card waits for a pause in the typing.
            pending = self._pending_questions()
            if pending and pending[0]["id"] != self.left and time.monotonic() - self.typed_at >= TYPING_PAUSE:
                self._open_question(pending[0])

    def _close_question(self) -> None:
        self.question = None
        self.app.layout.focus(self.buffer)
        self._wake_if_unblocked()

    def _leave_question(self) -> None:
        """Back to the draft. The request stays on its card and no longer opens by itself."""
        self.left = self.question["id"]
        self._close_question()

    def _reviewing(self) -> bool:
        """On the page after the last of several questions, which lists the answers and sends them."""
        return bool(self.question) and self.at >= len(self.answers)

    def _typing_row(self) -> bool:
        return bool(self.question) and not self._reviewing() and self.focus[self.at] == len(self._choices())

    def _focus_row(self) -> None:
        """Keys go to the row to type on while it is the highlighted one, and to the list otherwise, where a letter
        does nothing and a digit picks."""
        self.app.layout.focus(self.answer if self._typing_row() else self.card)

    def _to_row(self, row: int) -> None:
        self.focus[self.at] = row
        self._focus_row()

    def _pick(self, row: int) -> None:
        """A click or a digit on a choice is the answer, as Enter on it is; on the row to type on it goes there."""
        if self.question and not self._reviewing():
            self._to_row(row)
            if row < len(self._choices()):
                self._confirm()

    def _digit(self, number: int) -> None:
        if self._reviewing():
            if number in (1, 2):
                self.submit_row = number - 1
                self._confirm()
        elif number <= len(self._choices()) + 1:
            self._pick(number - 1)

    def _row(self, request: dict[str, Any], index: int) -> int:
        """Where the highlight starts on a question: on its answer, or on the first choice while it has none."""
        choices, text = request["questions"][index].get("options", []), self.answers[index]
        return choices.index(text) if text in choices else len(choices) if text.strip() else 0

    def _drafts(self, request: dict[str, Any]) -> list[str]:
        """The answers typed so far for *request*. Leaving the panel keeps them; another request starts empty, or
        with what was answered when its reply was taken back."""
        if self.answers_for != request["id"] or len(self.answers) != len(request["questions"]):
            blank = [""] * len(request["questions"])
            self.answers_for, self.answers, self.at = request["id"], list(request.get("draft") or blank), 0
            self.focus = [self._row(request, i) for i in range(len(self.answers))]
        return self.answers

    def _open_question(self, request: dict[str, Any], index: int | None = None, row: int | None = None) -> None:
        self.question = request
        self._drafts(request)
        self._show_question(self.at if index is None else index)
        if row is not None and not self._reviewing():
            self._to_row(row)

    def _show_question(self, index: int) -> None:
        self.at = index
        if self._reviewing():
            self.submit_row = 0
        else:
            text = self.answers[index]
            if text.strip():                   # an answered question comes back with the highlight on its answer
                self.focus[index] = self._row(self.question, index)
            own = "" if text in self._choices() else text
            self.answer.document = Document(own, len(own))
        self._focus_row()

    def _confirm(self) -> None:
        """Enter: the highlighted choice, or what is typed, answers this question and the next one comes up. One
        question is sent at once; several end on a page that lists the answers, where Enter sends them."""
        if self._reviewing():
            self._reply(None) if self.submit_row else self._send_answers()
            return
        choices, row = self._choices(), self.focus[self.at]
        if row < len(choices):
            self.answers[self.at] = choices[row]
            self.answer.document = Document("")
            self._drafted()
        elif not self.answer.text.strip():
            self.flash("Type an answer, or press esc to cancel")
            return
        if len(self.answers) == 1:
            self._send_answers()
        else:
            self._show_question(self.at + 1)

    def _send_answers(self) -> None:
        missing = [i for i, text in enumerate(self.answers) if not text.strip()]
        if missing:
            self.flash("Answer every question first, or press esc to cancel")
            self._show_question(missing[0])
        else:
            self._reply([a.strip() for a in self.answers])

    def _reply(self, answers: list[str] | None) -> None:
        try:
            self.host.questions.answer(self.question["id"], answers)
        except ValueError as exc:
            self.flash(str(exc))
        self.answers_for = None
        self._close_question()

    def _passing_rows(self) -> int:
        """How many choices the card lists before it is opened: all six of a request where there is room, and none
        in a window so short that they would push the conversation off it."""
        rows = _rows(self.app)
        return 6 if rows >= 24 else 3 if rows >= 16 else 0

    @staticmethod
    def _click(action: Callable[[], None]) -> Callable[[MouseEvent], Any]:
        def handler(event: MouseEvent) -> Any:
            if event.event_type != MouseEventType.MOUSE_UP:
                return NotImplemented
            action()
            return None
        return handler

    def _question_text(self) -> list[Any]:
        """The request as a dialog: a tab for each of several questions and one for sending them, the question, and
        its choices by number. Open, it stands where the input does and the row below it is the one to type on.
        Left for the draft, or waiting for a pause in the typing, it is the same card above the input with nothing
        highlighted: a click on a choice answers, a click anywhere else opens it."""
        pending = self._pending_questions()
        if not pending:
            return []
        request = self.question or pending[0]
        questions, drafts = request["questions"], self._drafts(request)
        opened = self.question is not None
        at = self.at if opened else min(self.at, len(questions) - 1)
        total = max(self._width(), 24)
        width = total - 8                                          # the frame, and the margin inside it
        typed = [d.strip() for d in drafts]
        click = self._click

        def enter(index: int | None = None, row: int | None = None) -> None:
            if self.finding is None:                               # a click does what the key would: nothing there
                self._open_question(request, index, row)

        def show(index: int) -> None:
            self._show_question(index) if self.question else enter(index)

        anywhere = click(enter)

        def card(body: list[Any]) -> list[Any]:
            """The frame around *body*. Open, its last row and lower edge are drawn by what stands below it."""
            several = len(questions) > 1
            name = ("Review your answers" if at == len(questions)
                    else f"Question {at + 1} of {len(questions)}" if several else "Question")
            dots = [(("class:accent", "●") if i == at else ("class:ok", "✔") if text else ("class:rule", "○"), i)
                    for i, text in enumerate(typed)] if several else []
            if get_cwidth(name) + 2 * len(dots) + 10 > total:
                dots = []
            fill = total - get_cwidth(name) - 2 * len(dots) - 9
            framed: list[Any] = [("class:rule", "╭─ "), ("class:accent", "◆ "), ("class:accent.bold", name),
                                 ("class:rule", " " + "─" * max(fill, 0) + " ")]
            framed += [(style, mark + " ", click(lambda i=i: show(i))) for (style, mark), i in dots]
            framed.append(("class:rule", "─╮"))
            framed += [("", "\n")] + self._framed([("", "\n")] + body, total)
            if not opened:
                hint = f"{key_label(self.answer_key)} to answer" + (" · or click a choice" if listed else "")
                framed += [("", "\n")] + self._framed([("", "")], total) + [("", "\n")] + self._edge(
                    [("class:dim", fit(hint, total - 6))], total)
                framed = [frag if len(frag) == 3 else (*frag, anywhere) for frag in framed]
            return framed

        out: list[Any] = []
        listed: list[str] = []
        if at == len(questions):
            return card(self._review(questions, typed, width))
        q = questions[at]
        lines = [line for part in str(q["title"]).splitlines() for line in wrap(part, width)] or [""]
        if not opened and len(lines) > 3:                          # in passing it is a notice, not the whole card
            lines = lines[:2] + [fit(lines[2] + " …", width)]
        out.append(("class:title", "\n".join("  " + line for line in lines)))
        options = q.get("options", [])
        listed = options if opened else options[:self._passing_rows()]
        if listed:
            out.append(("", "\n"))
        for i, text in enumerate(listed):
            sel, chosen = opened and i == self.focus[at], drafts[at] == text
            number = f"{i + 1}. "
            first, *more = wrap(text, max(width - len(number) - 2, 8))
            style = "class:suggest.selected" if sel else ""
            point = click(lambda i=i: self._pick(i) if self.question else (enter(row=i), self._pick(i)))
            out += [("class:suggest.mark", "\n  ❯ " if sel else "\n    ", point),
                    (style or "class:dim", number, point), (style, first, point)]
            out += [(style, "\n" + " " * (4 + len(number)) + line, point) for line in more]
            if chosen:
                out.append(("class:ok", " ✔", point))
        if opened:
            return card(out + ([("", "\n")] if not options else []))   # the row to type on comes next
        if listed and len(listed) < len(options):
            out.append(("class:dim", f"\n    +{len(options) - len(listed)} more"))
        if listed or not options:
            own = "" if drafts[at] in options else typed[at]
            number = f"{len(options) + 1}. " if options else ""
            point = click(lambda: enter(row=len(options)))
            out += [("class:dim", ("\n" if options else "\n\n") + "    " + number, point),
                    ("" if own else "class:dim", fit(own or self._own_label(options), width - 6), point)]
            out += [("class:ok", " ✔", point)] if own else []
        return card(out)

    @staticmethod
    def _framed(frags: list[Any], total: int) -> list[Any]:
        """Each line of *frags* between the two sides of the frame, *total* cells wide."""
        rows: list[list[Any]] = [[]]
        for style, text, *rest in frags:
            for n, part in enumerate(text.split("\n")):
                if n:
                    rows.append([])
                if part:
                    rows[-1].append((style, part, *rest))
        out: list[Any] = []
        for n, row in enumerate(rows):
            used = sum(get_cwidth(text) for _, text, *_ in row)
            out += [("", "\n")] if n else []
            out += [("class:rule", "│"), *row, ("", " " * max(total - 2 - used, 0)), ("class:rule", "│")]
        return out

    @staticmethod
    def _edge(frags: list[Any], total: int) -> list[Any]:
        """The lower edge of the frame, with *frags* set in it."""
        used = sum(get_cwidth(text) for _, text, *_ in frags)
        return [("class:rule", "╰─ "), *frags, ("class:rule", " " + "─" * max(total - used - 5, 0) + "╯")]

    @staticmethod
    def _own_label(options: list[str]) -> str:
        return "Type something else" if options else "Type your answer"

    def _review(self, questions: list[dict[str, Any]], typed: list[str], width: int) -> list[Any]:
        out: list[Any] = []
        for i, (q, text) in enumerate(zip(questions, typed)):
            back = self._click(lambda i=i: self._show_question(i))
            title = " ".join(str(q["title"]).split())
            out += [("class:dim", "  " + fit(title, width), back),
                    ("class:ok" if text else "class:warn", "\n  → ", back),
                    ("" if text else "class:warn", fit(text or "not answered yet", width - 4), back), ("", "\n\n")]
        for row, label in enumerate(("Submit answers", "Cancel")):
            sel = row == self.submit_row
            point = self._click(lambda row=row: self._digit(row + 1))
            out += [("class:suggest.mark", ("\n" if row else "") + ("  ❯ " if sel else "    "), point),
                    ("class:suggest.selected" if sel else "", label, point)]
        return out

    def _question_foot(self) -> list[Any]:
        """The lower edge of the open dialog, with what the keys do set in it. The two that act can be clicked."""
        if not self.question:
            return []
        total = max(self._width(), 24)
        typing = self._typing_row()
        # on the row to type on, the arrows to the sides move within the text
        switch = [("tab" if typing else "←→", "question")] if len(self.answers) > 1 else []
        act, move, leave = ("enter", "confirm" if typing else "select"), ("↑↓", "move"), ("esc", "skip all")
        actions: dict[str, Callable[[], None]] = {"enter": self._confirm, "esc": lambda: self._reply(None)}
        for keys in ([act, move, *switch, leave], [act, *switch, leave], [act, leave], [(act[0], ""), (leave[0], "")]):
            if sum(get_cwidth(f"{key} {label}".strip()) for key, label in keys) + 3 * (len(keys) - 1) <= total - 6:
                break
        hints: list[Any] = []
        for n, (key, label) in enumerate(keys):
            hints += [("class:dim", " · ")] if n else []
            hint = [("class:key", key), ("class:dim", f" {label}" if label else "")]
            hints += [(*frag, self._click(actions[key])) for frag in hint] if key in actions else hint
        return self._framed([("", "")], total) + [("", "\n")] + self._edge(hints, total)

    def _bindings(self) -> KeyBindings:
        kb = KeyBindings()
        menu = Condition(self.menu_visible)
        empty = Condition(lambda: not self.buffer.text)
        finding = Condition(lambda: self.finding is not None)
        moving = Condition(lambda: self.finding == "moving")
        helping = Condition(lambda: self.help)
        answering = Condition(lambda: self.question is not None)
        typing = ~finding & ~answering

        # Without a question the key keeps whatever else it does: it may be one the person chose.
        @kb.add(*self.answer_key, filter=typing & Condition(lambda: bool(self._pending_questions())))
        def _(event: Any) -> None:
            self._open_question(self._pending_questions()[0])

        # The answer key goes back to the draft and leaves the request on its card; Esc declines it.
        @kb.add(*self.answer_key, filter=answering)
        def _(event: Any) -> None:
            self._leave_question()

        @kb.add("escape", filter=answering, eager=True)
        @kb.add("f3", filter=answering)
        def _(event: Any) -> None:
            self._reply(None)

        @kb.add("up", filter=answering)
        @kb.add("down", filter=answering)
        def _(event: Any) -> None:
            step = 1 if event.key_sequence[0].key == Keys.Down else -1
            if self._reviewing():
                self.submit_row = (self.submit_row + step) % 2
            else:
                self._to_row((self.focus[self.at] + step) % (len(self._choices()) + 1))

        # An arrow moves between the questions unless it has somewhere to go in what the person types; Tab always
        # moves, as it does between the lists of a picker.
        listing = Condition(lambda: not self._typing_row())
        at_start = listing | Condition(lambda: self.answer.cursor_position == 0)
        at_end = listing | Condition(lambda: self.answer.cursor_position == len(self.answer.text))

        @kb.add("left", filter=answering & at_start)
        @kb.add("s-tab", filter=answering)
        @kb.add("right", filter=answering & at_end)
        @kb.add("tab", filter=answering)
        def _(event: Any) -> None:
            step = 1 if event.key_sequence[0].key in (Keys.Right, Keys.Tab) else -1
            index, pages = self.at + step, len(self.answers) + (len(self.answers) > 1)
            if 0 <= index < pages:
                self._show_question(index)

        @kb.add("enter", filter=answering)
        def _(event: Any) -> None:
            self._confirm()

        # On the list a digit is the choice with that number; nothing else is typed there.
        @kb.add(Keys.Any, filter=answering & listing)
        def _(event: Any) -> None:
            if event.data in "123456789" and len(event.data) == 1:
                self._digit(int(event.data))
        operator = create_operator_decorator(kb)

        def token_operator(action: str, registered: bool) -> None:
            keys = ('"', Keys.Any, action) if registered else (action,)
            tokens = typing & Condition(lambda: bool(PLACEHOLDER.search(self.buffer.text)))

            @operator(*keys, filter=tokens)
            def apply(event: Any, text_object: Any, register: str | None = None) -> None:
                # Vi builds its own selection instead of calling Buffer.cut_selection.
                start, end = text_object.operator_range(self.buffer.document)
                start, end = start + self.buffer.cursor_position, end + self.buffer.cursor_position
                if text_object.type != TextObjectType.LINEWISE:
                    end -= 1
                selection = SelectionState(start, text_object.selection_type)
                document, data = self.buffer.cut_tokens(Document(self.buffer.text, end, selection))
                if action != "y":
                    self.buffer.restore_document(document)
                if data.text:
                    if registered:
                        name = register if register is not None else event.key_sequence[1].data
                        if name in vi_register_names:
                            event.app.vi_state.named_registers[name] = data
                    else:
                        event.app.clipboard.set_data(data)
                if action == "c":
                    event.app.vi_state.input_mode = InputMode.INSERT

            if registered:
                @kb.add(*keys, filter=tokens & vi_navigation_mode & ~vi_waiting_for_text_object_mode)
                def begin(event: Any) -> None:
                    # The following motion has a different key sequence; keep the chosen register here.
                    name = event.key_sequence[1].data
                    event.app.vi_state.operator_func = lambda ev, obj: apply(ev, obj, name)
                    event.app.vi_state.operator_arg = event.arg

        for action in ("d", "c", "y"):
            token_operator(action, False)
            token_operator(action, True)
        scrolled = Condition(lambda: self.log is not None and self.log.offset > 0)
        # vi: Esc in insert mode goes to normal mode, as in vi; in normal mode it does what Esc does here
        vi_insert = Condition(lambda: self.vim and self.app.vi_state.input_mode == InputMode.INSERT)

        @kb.add("enter", filter=menu & typing)
        def _(event: Any) -> None:
            insert = self.menu[self.menu_at][0]
            if insert.startswith("/"):
                before = self.buffer.document.text_before_cursor
                if insert in self.needs_arg or len(before) > len(before.split()[-1]):
                    self._accept_menu()
                    if not self.buffer.document.text_after_cursor[:1].isspace():
                        self.buffer.insert_text(" ")
                    return
                self._accept_menu()
                self._submit()
            else:
                self._accept_menu()

        @kb.add("enter", filter=~menu & typing)
        def _(event: Any) -> None:
            if self.buffer.document.text_before_cursor.endswith("\\"):   # a backslash before the cursor: a new line
                self.buffer.delete_before_cursor(1)
                self.buffer.insert_text("\n")
            else:
                self._submit()

        hint = typing & ~menu & Condition(lambda: bool(self._suggestion()))

        @kb.add("tab", filter=hint)
        @kb.add("right", filter=hint)
        def _(event: Any) -> None:
            self.buffer.insert_text(self._suggestion())

        @kb.add("tab", filter=menu & typing)
        def _(event: Any) -> None:
            self._accept_menu()

        # with messages queued while the model works, ↑ on an empty input takes the last one back
        taking = Condition(lambda: self.host.busy and bool(getattr(self.host, "queued", None)))

        @kb.add("up", filter=~menu & empty & taking & typing)
        def _(event: Any) -> None:
            text = self.host.take_back()
            if text is None:
                self.flash("The model has read it already", 2.0)
            elif text:
                self.buffer.document = Document(text, len(text))
            else:                                            # an answer: its question again, as it was answered
                request = next((r for r in self._pending_questions() if "draft" in r), None)
                if request:
                    self.answers_for = None
                    self._open_question(request)

        @kb.add("up", filter=menu & typing)
        @kb.add("c-p", filter=menu & typing)
        def _(event: Any) -> None:
            self.menu_at = (self.menu_at - 1) % len(self.menu)

        @kb.add("down", filter=menu & typing)
        @kb.add("c-n", filter=menu & typing)
        def _(event: Any) -> None:
            self.menu_at = (self.menu_at + 1) % len(self.menu)

        @kb.add("up", filter=~menu & ~(empty & taking) & typing & ~helping)
        def _(event: Any) -> None:
            self.buffer.auto_up(count=event.arg)

        @kb.add("down", filter=~menu & typing & ~helping)
        def _(event: Any) -> None:
            self.buffer.auto_down(count=event.arg)

        @kb.add("escape", "enter", filter=typing)
        @kb.add("c-j", filter=typing)
        def _(event: Any) -> None:
            self.buffer.insert_text("\n")

        # a paste or an image stands in the input as one placeholder: Backspace or Delete takes it out whole (cut
        # in part, its text went to the model as it stood)
        @kb.add("backspace", filter=typing & Condition(lambda: self._placeholder(True) is not None))
        @kb.add("delete", filter=typing & Condition(lambda: self._placeholder(False) is not None))
        def _(event: Any) -> None:
            start, end = self._placeholder(event.key_sequence[0].key == Keys.ControlH) or (0, 0)
            text = self.buffer.text
            self.buffer.restore_document(Document(text[:start] + text[end:], start))

        @kb.add("c-z")
        def _(event: Any) -> None:
            # to the shell, as every terminal program goes (`fg` brings it back); it put a ^Z in the input
            if hasattr(__import__("signal"), "SIGTSTP"):
                event.app.suspend_to_background()

        @kb.add("c-x", "c-s", filter=~menu & typing)
        def _(event: Any) -> None:
            text = self.buffer.text
            if self.host.send_now(text):
                self._remember(text)
                self.buffer.reset()

        @kb.add("c-g", filter=~menu & typing)
        @kb.add("c-x", "c-e", filter=~menu & typing)
        def _(event: Any) -> None:
            # edit a long message in $VISUAL or $EDITOR; what is saved comes back to send
            self.edit_in_editor()

        @kb.add("escape", filter=typing & ~vi_insert)
        def _(event: Any) -> None:
            if self.menu_visible():
                self.menu_closed = True
            elif self.help:
                self.help = False
            elif self.host.busy:
                self.host.interrupt()
            elif self._suggestion() or (not self.buffer.text and getattr(self.host, "suggestion_turn", None)):
                self.host.dismiss_suggestion()
                self.last_esc = 0.0
            elif time.time() - self.last_esc < 1.0:      # Esc Esc: clear the input, or rewind
                self.last_esc = 0.0
                if self.buffer.text:
                    self.clear_input()
                else:
                    self.app.exit(result=REWIND)
            else:
                self.last_esc = time.time()
                self.flash("Esc again to clear the input" if self.buffer.text else "Esc again to rewind", 1.0)

        @kb.add("c-r", filter=~menu & typing)
        def _(event: Any) -> None:
            # also while the model works: looking through what was sent changes nothing it is doing
            self.left = self.buffer.text
            self.app.exit(result=HISTORY)

        @kb.add("escape", "p", filter=typing)
        @kb.add("escape", "P", filter=typing)
        def _(event: Any) -> None:
            if self.host.busy:
                self.flash("Alt-P switches the model once it is done (esc stops it)", 2.0)
            else:
                self.left = self.buffer.text
                self.app.exit(result=MODEL)

        @kb.add("c-c")
        def _(event: Any) -> None:
            if self.question:
                self._close_question()
            elif self.finding:
                self.end_find()
            elif self.host.busy:
                self.host.interrupt()
            elif self.buffer.text:
                self.clear_input()
            elif time.time() - self.last_ctrl_c < 1.5:
                self.app.exit(exception=EOFError())
            else:
                self.last_ctrl_c = time.time()
                self.flash("Press Ctrl-C again to quit", 1.5)

        @kb.add("c-d", filter=typing)
        def _(event: Any) -> None:
            if self.buffer.text:
                self.buffer.delete(1)
            elif self.host.busy and time.time() - self.last_ctrl_d > 3.0:
                # said here, not in the conversation: it is about this key, not about the work
                self.last_ctrl_d = time.time()
                self.flash("The model is working: Esc stops the turn; Ctrl-D again stops it and quits", 3.0)
            else:
                self.app.exit(exception=EOFError())

        @kb.add("?", filter=empty & typing & ~Condition(lambda: self.vim and not vi_insert()))
        def _(event: Any) -> None:
            self.help = not self.help
            self.help_page = 0

        @kb.add("up", filter=helping)
        def _(event: Any) -> None:
            self.help_page = max(0, self.help_page - 1)

        @kb.add("down", filter=helping)
        def _(event: Any) -> None:
            self.help_page += 1

        @kb.add("c-v", filter=typing)
        def _(event: Any) -> None:
            token = self.host.paste_image()
            if token:
                self.buffer.insert_text(token)

        @kb.add("c-o")
        def _(event: Any) -> None:
            self.host.expand_last()

        @kb.add("c-l")
        def _(event: Any) -> None:
            event.app.renderer.clear()                  # whatever drew over the screen (a crash, another program)
            event.app.invalidate()

        @kb.add("pageup")
        def _(event: Any) -> None:
            if self.help:
                self.help_page = max(0, self.help_page - 1)
            elif self.log is not None:
                self.log.scroll(self.log.page)

        @kb.add("pagedown")
        def _(event: Any) -> None:
            if self.help:
                self.help_page += 1
            elif self.log is not None:
                self.log.scroll(-self.log.page)

        @kb.add("end", filter=scrolled)
        @kb.add("c-end", filter=scrolled)
        def _(event: Any) -> None:
            self.log.bottom()                           # type: ignore[union-attr]

        @kb.add("escape", "up")
        @kb.add("c-up")
        def _(event: Any) -> None:
            if self.log is not None and not self.log.to_mark(-1):
                self.flash("No earlier message of yours", 1.5)

        @kb.add("escape", "down")
        @kb.add("c-down")
        def _(event: Any) -> None:
            if self.log is not None:
                self.log.to_mark(1)

        # ---- Ctrl-F -------------------------------------------------------------------------------------------- #
        @kb.add("c-f", filter=typing)
        def _(event: Any) -> None:
            self.start_find()

        @kb.add("c-f", filter=finding)
        @kb.add("enter", filter=finding)
        @kb.add("up", filter=finding)
        @kb.add("c-p", filter=finding)
        @kb.add("n", filter=moving)
        def _(event: Any) -> None:
            self.finding = "moving"                     # n and N move from here on, as in less
            self.step_find(-1)

        @kb.add("down", filter=finding)
        @kb.add("c-n", filter=finding)
        @kb.add("N", filter=moving)
        def _(event: Any) -> None:
            self.finding = "moving"
            self.step_find(1)

        @kb.add("escape", filter=finding, eager=True)
        def _(event: Any) -> None:
            self.end_find()

        @kb.add(Keys.BracketedPaste)
        def _(event: Any) -> None:
            if self.question:
                if not self._reviewing():                          # what is pasted is an answer typed in its row
                    self.answer.insert_text(event.data.replace("\n", " "))
                    self._focus_row()
                return
            if self.finding:
                self.find.insert_text(event.data.replace("\n", " "))
                return
            self.buffer.insert_text(self.host.on_paste(event.data.replace("\r\n", "\n").replace("\r", "\n")))

        return kb

    # ---- layout ------------------------------------------------------------------------------------------------ #
    def _live(self) -> list[Fragments]:
        """The thread's live end on the full screen: what the model is doing and the messages it has not read."""
        if not self.host.busy or self.slam is not None:
            return []
        return [[("class:rule", " ┆")], *split_lines(self.host.activity())]

    def _layout(self) -> HSplit:
        busy = Condition(lambda: self.host.busy)
        staging = Condition(lambda: self.slam is not None)

        def prefix(line: int, wrap: int) -> Fragments:
            if line == 0 and wrap == 0:                 # in shell mode the typed ! is the mark (ShellMark)
                return [] if self.shell_mode() else [("class:accent.bold", "› ")]
            return [("", "  ")]

        def placeholder() -> Fragments:
            if hint := self._suggestion():
                return [("class:placeholder", hint), ("class:dim", "  Tab ↹")]
            if self.host.busy:
                return [("class:placeholder", "Write to the model; it reads this before its next step")]
            return [("class:placeholder", "Ask anything · / commands · @ files")]

        control = BufferControl(buffer=self.buffer, input_processors=[ConditionalProcessor(
            AfterInput(placeholder), filter=Condition(lambda: not self.buffer.text)), ShellMark()])
        self.input_window = Window(control, height=Dimension(min=1, max=12), wrap_lines=True,
                                   get_line_prefix=prefix, dont_extend_height=True)
        self.find_window = Window(BufferControl(buffer=self.find), height=1,
                                  get_line_prefix=lambda line, wrap: [("class:accent.bold", "⌕ "),
                                                                      ("class:dim", "search: ")])
        finding = Condition(lambda: self.finding is not None)
        answering = Condition(lambda: self.question is not None)
        def own_label() -> Fragments:
            return [("class:placeholder", self._own_label(self._choices()))] if self.question else []

        def own_prefix(line: int, wrap: int) -> Fragments:
            if not self.question or self._reviewing():
                return []
            sel, count = self._typing_row(), len(self._choices())
            return [("class:suggest.mark", "  ❯ " if sel else "    "),
                    ("class:suggest.selected" if sel else "class:dim", f"{count + 1}. " if count else "")]

        # The row to type on is the last of the list. It shows a cursor only while it holds the keys.
        own = TypingRow(lambda: self._to_row(len(self._choices())), buffer=self.answer, input_processors=[
            ConditionalProcessor(AfterInput(own_label), filter=Condition(lambda: not self.answer.text)),
            ConditionalProcessor(AfterInput(lambda: [("class:ok", " ✔")]), filter=Condition(
                lambda: bool(self.answer.text.strip()) and not self._typing_row()))])
        self.card = FormattedTextControl(self._question_text, focusable=True, show_cursor=False)
        side = lambda: Window(FormattedTextControl([("class:rule", "│")]), width=1, height=1)     # noqa: E731
        dialog = HSplit([Window(self.card, dont_extend_height=True, wrap_lines=True),
                         ConditionalContainer(VSplit([side(), Window(own, height=1, get_line_prefix=own_prefix),
                                                      side()], height=1),
                                              filter=Condition(lambda: not self._reviewing())),
                         Window(FormattedTextControl(self._question_foot), dont_extend_height=True)])
        rule = lambda: "class:rule.shell" if self.shell_mode() else "class:rule"     # noqa: E731
        return HSplit([
            Window(FormattedTextControl(lambda: [("class:rule", " ┆")] if self.host.busy and (
                self.log is None or self.slam is not None) else []), height=1),
            ConditionalContainer(HSplit([Window(FormattedTextControl(self.host.activity), dont_extend_height=True,
                                                wrap_lines=False),
                                         Window(height=1)]),      # on the full screen it is part of the log: _live
                                 filter=busy & ~staging & Condition(lambda: self.log is None)),
            ConditionalContainer(Window(FormattedTextControl(self._question_text), dont_extend_height=True,
                                        wrap_lines=True),
                                 filter=Condition(lambda: bool(self._pending_questions())) & ~answering),
            ConditionalContainer(Window(FormattedTextControl(self._stage), height=meter.STAGE_ROWS), filter=staging),
            ConditionalContainer(Window(char="─", height=1, style=rule), filter=~answering),   # its frame is enough
            ConditionalContainer(self.input_window, filter=~finding & ~answering),
            ConditionalContainer(dialog, filter=answering),
            ConditionalContainer(self.find_window, filter=finding),
            ConditionalContainer(Window(char="─", height=1, style=rule), filter=~answering),
            ConditionalContainer(Window(FormattedTextControl(self._menu), dont_extend_height=True),
                                 filter=Condition(self.menu_visible)),
            ConditionalContainer(Window(FormattedTextControl(self._help), dont_extend_height=True),
                                 filter=Condition(lambda: self.help and not self.menu_visible())),
            ConditionalContainer(Window(FormattedTextControl(self._status_row), height=1, wrap_lines=False),
                                 filter=Condition(lambda: bool(self._status_line())
                                                  and not self.menu_visible() and not self.help)),
            ConditionalContainer(Window(FormattedTextControl(self._footer), height=1),
                                 filter=Condition(lambda: not self.menu_visible() and not self.help)),
        ])

    def _width(self) -> int:
        try:
            return self.app.output.get_size().columns
        except Exception:  # noqa: BLE001
            return 80

    def _menu(self) -> Fragments:
        """The commands or files that match what is typed: the row Enter takes is marked and in the accent."""
        if not self.menu:
            return []
        start = max(0, min(self.menu_at - MENU_ROWS // 2, len(self.menu) - MENU_ROWS))
        rows = self.menu[start:start + MENU_ROWS]
        width = self._width()
        # as wide as the longest label of the whole list, so the descriptions do not shift while it scrolls
        label_w = min(max(get_cwidth(r[1]) for r in self.menu) + 3, 40, max(width - 4, 10))
        out: Fragments = []
        for i, (_, label, desc) in enumerate(rows, start):
            sel = i == self.menu_at
            out.append(("class:suggest.mark", " ❯ ") if sel else ("", "   "))
            out.append(("class:suggest.selected" if sel else "class:suggest", pad(fit(label, label_w - 1), label_w)))
            if desc and width - label_w - 4 >= 12:
                out.append(("class:suggest.desc.selected" if sel else "class:suggest.desc",
                            fit(desc, width - label_w - 4)))
            out.append(("", "\n"))
        if len(self.menu) > MENU_ROWS:
            return out + [("class:dim", f"   {self.menu_at + 1} of {len(self.menu)} · ↑↓ for more")]
        return out[:-1]

    def _help(self) -> Fragments:
        """The shortcuts in as many columns as fit, each key in its own column so the eye can run down them."""
        width = self._width()
        # A two-key sequence can use the space beside its short description without widening every column.
        key_w = max(get_cwidth(k) for k, _ in SHORTCUTS if " " not in k) + 1
        cell_w = max(max(key_w, get_cwidth(k) + 1) + get_cwidth(w) for k, w in SHORTCUTS) + 1
        cols = max(1, min(3, (width - 1) // (2 + cell_w)))
        rows = -(-len(SHORTCUTS) // cols)
        lines: list[Fragments] = []
        for r in range(rows):                                   # filled down the columns: related keys stay together
            line: Fragments = []
            for c in range(cols):
                i = c * rows + r
                if i < len(SHORTCUTS):
                    key, what = SHORTCUTS[i]
                    label = pad(key + " ", key_w)
                    line += [("class:key", "  " + label), ("class:dim", pad(what, cell_w - get_cwidth(label)))]
            lines.append(_clip_fragments(line, width) if width < 2 + cell_w else line)
        available = max(2, _rows(self.app) - 5 - (2 if self.host.busy else 0))
        paged = len(lines) > available
        count = available - 1 if paged else available
        pages = max(1, (len(lines) + count - 1) // count)
        self.help_page = min(self.help_page, pages - 1)
        shown = lines[self.help_page * count:(self.help_page + 1) * count]
        out: Fragments = []
        for line in shown:
            out += line + [("", "\n")]
        if paged:
            out.append(("class:dim", f" {self.help_page + 1}/{pages} · ↑↓ more · esc close"))
        elif out:
            out.pop()
        return out

    def _hints(self) -> Fragments:
        if self.question:
            return [("class:dim", f"{key_label(self.answer_key)} returns to your message")]
        if self.finding:
            which, count = self.found
            got = (f"{which} of {count}" if count else "no match") if self.find.text else "type to search"
            return [("class:accent", got), ("class:dim", " · enter/n older · N newer · esc close")]
        if self.vim and self.app.vi_state.input_mode != InputMode.INSERT:
            return [("class:accent", "-- NORMAL --"), ("class:dim", " · i or a to type")]
        if self.shell_mode():
            return [("class:prompt.shell", "! shell"),
                    ("class:dim", " · the model sees the output · !! keeps it private")]
        if self.host.busy:
            return [("class:dim", "enter queues · ctrl-x ctrl-s sends now" if self.buffer.text.strip()
                     else "enter queues a message")]
        return [("class:dim", "? for shortcuts")]

    def _status_line(self) -> str | None:
        """The user's status-line command output, if any (one row above the footer)."""
        fn = getattr(self.host, "status_line_text", None)
        text = fn() if callable(fn) else None
        return text if isinstance(text, str) and text else None

    def _status_row(self) -> Fragments:
        """Render the user status line above the footer, keeping ANSI colors and clipping to terminal width."""
        line = self._status_line()
        if line is None:
            return []
        text = OSC.sub("", line.rsplit("\r", 1)[-1]).expandtabs(4)
        frags = [(st, t) for st, t, *_ in to_formatted_text(ANSI(text))]
        return _clip_fragments(frags, self._width())

    def _footer(self) -> Fragments:
        """The model and a hint on the left; context and cost on the right. A row too short for all of it first
        shortens the bar, then gives things up in this order: the bar (a percentage stays), the cost, the hint, the
        rest of the right side. Something just said (a flash) takes the hint's place and is never given up. While a
        slam plays the bar is up on the stage, so its place here stays empty."""
        width = self._width()
        model, level, tail = self.host.footer_parts()
        flash = time.time() < self.flash_until
        hint: Fragments = [("class:flash", self.flash_text)] if flash and not self.finding else self._hints()
        flash = flash or bool(self.finding)                 # the search's count is never given up either
        pieces = [t for t in tail.split(" · ") if t]
        cost = [t for t in pieces if "$" in t]
        box = [t for t in pieces if "$" not in t]
        size = lambda frags: sum(get_cwidth(t) for _, t in frags)            # noqa: E731
        nominal = meter.bar_width(width, self.bar_kind) if level is not None else 0

        def build(n: int, with_cost: bool, with_hint: bool, with_box: bool) -> tuple[Fragments, Fragments, int, str]:
            label = "context " if n else f"{round(level * 100)}% context" if level is not None else ""
            right: Fragments = [("class:dim", label)] if label else []
            if n:
                cells = meter.footer(level or 0.0, n, self.host.palette, self.bar_kind)
                right += [("", " " * len(cells))] if self.slam else [(c.style(), c.ch) for c in cells]
            for text in (cost if with_cost else []) + (box if with_box else []):
                right.append(("class:dim", ("   " if right else "") + text))
            right.append(("", "  "))
            left: Fragments = [("class:dim", "  " + model)] + ([("", "   ")] + hint if with_hint else [])
            return left, right, n, label

        for bar, with_cost, with_hint, with_box in ((True, True, True, True), (False, True, True, True),
                                                    (False, False, True, True), (False, False, flash, True),
                                                    (False, False, flash, False)):
            left, right, n, label = build(nominal if bar else 0, with_cost, with_hint, with_box)
            over = size(left) + size(right) + 2 - width
            if over > 0 and n - over >= BAR_MIN:
                left, right, n, label = build(n - over, with_cost, with_hint, with_box)
                over = 0
            if over <= 0:
                break
        else:                                                   # narrower still: what was just said, or the model
            left, right = ([("", "  ")] + hint if flash else [("class:dim", "  " + fit(model, max(width - 4, 1)))]), []
        self.bar_origin = (max(0, width - size(right)) + get_cwidth(label), n or 12)
        return left + [("", " " * max(0, width - size(left) - size(right)))] + right

    def _stage(self) -> Fragments:
        if not self.slam:
            return []
        rows = meter.stage(self.slam, self._width(), self.host.palette, self.bar_origin, kind=self.bar_kind)
        out: Fragments = []
        for i, row in enumerate(rows):
            if i:
                out.append(("", "\n"))
            out += [(c.style(), c.ch) for c in row]
        return out


# ---- pickers ---------------------------------------------------------------------------------------------------- #
PICKER_ROWS = 10
PICKER_SHORT = 6                                      # rows: a list this short is shown whole, wrapped if need be
PICKER_LABEL = 36                                     # cells: beside labels longer than this, details drift too far


def wrap(text: str, width: int) -> list[str]:
    """*text* in lines of at most *width* cells, broken at spaces where there are some: a command the person is
    asked about has to be readable to its end, however narrow the window."""
    lines, line = [], ""
    for word in text.split(" "):
        while get_cwidth(word) > width:                      # a word longer than the line is cut where the line ends
            room = width - get_cwidth(line) - (1 if line else 0)
            head = cells(word, 0, room) if room > 0 else ""
            lines.append((line + " " if line and head else line) + head)
            line, word = "", word[len(head):]
        if line and get_cwidth(line) + 1 + get_cwidth(word) > width:
            lines.append(line)
            line = word
        else:
            line = f"{line} {word}" if line else word
    return lines + [line] if line or not lines else lines


def tab_line(names: list[str], at: int, width: int) -> Fragments:
    """The lists a picker moves between: the one in view on a band, and as many of its neighbours as fit, with a
    mark at an edge that hides more."""
    room = max(width - 6, 8)
    cells = [f" {fit(name, room - 2)} " for name in names]
    lo = hi = at
    used = get_cwidth(cells[at])
    while True:
        more = [i for i in (hi + 1, lo - 1) if 0 <= i < len(cells) and used + get_cwidth(cells[i]) + 1 <= room]
        if not more:
            break
        used += get_cwidth(cells[more[0]]) + 1
        lo, hi = min(lo, more[0]), max(hi, more[0])
    out: Fragments = [("class:dim", " ‹ " if lo else "   ")]
    for i in range(lo, hi + 1):
        out += [("class:suggest.selected class:band" if i == at else "class:dim", cells[i]), ("", " ")]
    return out + [("class:dim", "›" if hi < len(cells) - 1 else ""), ("", "\n")]


def picker_body(title: str, rows: list[tuple[str, str]], shown: list[int], at: int, width: int, *,
                subtitle: str = "", hint: str = "", height: int | None = None,
                tabs: tuple[list[str], int | None, str] | None = None, empty: str = "") -> Fragments:
    """What a picker draws: the question, what it is about, the rows (the chosen one marked, in the accent, on a
    band) and the keys. A short list is read whole: its labels wrap, and details that do not fit beside them (or
    would sit far from a short label) go under them. A long list keeps a row each and cuts what does not fit.
    Widths are in terminal cells, so rows with CJK or emoji in them line up with the rest. *tabs* (names, the one
    in view or None while every list is searched, what to say then) go on a line of their own under the question."""
    out: Fragments = [("class:title", f" {fit(title, max(width - 2, 8))}\n")]
    if tabs:
        out += tab_line(tabs[0], tabs[1], width) if tabs[1] is not None else [("class:dim", f"   {tabs[2]}\n")]
    for para in subtitle.splitlines():
        for line in wrap(para.strip(), max(width - 2, 8)):
            out.append(("class:dim", f" {line}\n"))
    out.append(("", "\n"))
    nothing = f"   {empty or 'nothing matches'}\n"
    if not shown:
        out.append(("class:dim", nothing))
    pos = shown.index(at) if at in shown else 0
    start = max(0, min(pos - PICKER_ROWS // 2, len(shown) - PICKER_ROWS))
    room = max(width - 4, 12)                                 # after the mark, and a cell free at the right edge
    label_max = max([get_cwidth(rows[i][0]) for i in shown] or [0])
    detail_max = max([get_cwidth(rows[i][1]) for i in shown] or [0])
    short = len(rows) <= PICKER_SHORT
    stacked = bool(detail_max) and short and (label_max + 2 + detail_max > room or label_max > PICKER_LABEL)
    label_w = min(label_max, room if stacked or not detail_max else max(room - 14, 10))
    detail_w = 0 if stacked else max(min(detail_max, room - label_w - 2), 0)
    for i in shown[start:start + PICKER_ROWS]:
        sel = i == at
        label, detail = rows[i]
        band = " class:band" if sel else ""
        desc = ("class:suggest.desc.selected" if sel else "class:suggest.desc") + band
        first, *more = wrap(label, label_w) if short else [fit(label, label_w)]
        line: Fragments = [("class:suggest.mark" + band, " ❯ ") if sel else ("", "   "),
                           (("class:suggest.selected" if sel else "class:suggest") + band, pad(first, label_w))]
        if detail_w:
            line.append((desc, "  " + pad(fit(detail, detail_w), detail_w)))
        used = sum(get_cwidth(t) for _, t in line)
        out += line + [(band.strip(), " " * max(width - used, 0) if sel else ""), ("", "\n")]
        for extra in more:
            out += [(("class:suggest.selected" if sel else "class:suggest") + band,
                     pad("   " + extra, width if sel else 0)), ("", "\n")]
        if stacked and detail:
            for extra in wrap(detail, room - 2):
                out += [(desc, pad("     " + extra, width if sel else 0)), ("", "\n")]
    if len(shown) > PICKER_ROWS:
        out.append(("class:dim", f"   {pos + 1} of {len(shown)}\n"))
    out.append(("class:dim", "\n " + fit(hint, max(width - 2, 8))))
    if height is not None and sum(text.count("\n") for _, text in out) + 1 > height:
        # A compact page keeps the selected choice and cancel key visible even in a split terminal.
        out = [("class:title", f" {fit(title, max(width - 2, 1))}\n")]
        if tabs and height >= 6:                             # which list this is matters more than what it is for
            names, tab, across = tabs
            where = across if tab is None else f"{names[tab]} ({tab + 1}/{len(names)})"
            out.append(("class:dim", " " + fit(where, max(width - 2, 1)) + "\n"))
        elif subtitle and height >= 6:
            out.append(("class:dim", " " + fit(" ".join(subtitle.split()), max(width - 2, 1)) + "\n"))
        count = max(1, height - len(out) - 2)
        start = max(0, min(pos - count // 2, len(shown) - count))
        for i in shown[start:start + count]:
            selected = i == at
            out += [("class:suggest.mark" if selected else "", " ❯ " if selected else "   "),
                    ("class:suggest.selected" if selected else "class:suggest",
                     fit(rows[i][0], max(width - 4, 1))), ("", "\n")]
        if not shown:
            out.append(("class:dim", nothing))
        out.append(("class:dim", f" {pos + 1 if shown else 0} of {len(shown)}\n"))
        out.append(("class:dim", " " + fit(hint, max(width - 2, 1))))
    return out


def _modal(parts: list[Any], kb: KeyBindings, *, style: Any, input: Any, output: Any, log: ScreenLog | None,
           focus: Any = None, refresh: float | None = None) -> Application[Any]:
    """One question on the screen in place of the input: under the log on the full screen, else where the input was."""
    @kb.add("c-l")
    def _(event: Any) -> None:
        event.app.renderer.clear()

    app: Application[Any] = Application(
        layout=Layout(HSplit(parts if log is None else [log.window(), Window(height=1), *parts]),
                      focused_element=focus),
        key_bindings=kb, style=style, erase_when_done=log is None, full_screen=log is not None,
        mouse_support=Condition(lambda: log is not None and mouse_capture[0]), refresh_interval=refresh,
        input=input, output=output, color_depth=colour_depth())
    if log is not None:
        hold_screen(app)
    app.ttimeoutlen = 0.05
    return app


def _columns(app: Application[Any]) -> int:
    try:
        return app.output.get_size().columns
    except Exception:  # noqa: BLE001
        return 80


def select(title: str, rows: list[tuple[str, str]], *, style: Any, subtitle: str | list[str] = "", initial: int = 0,
           filterable: bool = True, input: Any = None, output: Any = None, log: ScreenLog | None = None,
           typed: tuple[str, str] | None = None, actions: dict[str, str] | None = None, keys: str = "",
           tabs: list[str] | None = None, tab_of: list[int] | None = None, tab: int = 0, across: str = "",
           empty: str = "") -> Any:
    """An arrow-key list: ↑/↓ move, Enter picks, Esc cancels, typing filters. Returns the picked row's index.
    *typed* ("Use “{}”", detail): what was typed is offered as a row of its own when no label is exactly it, and
    returned as a str when picked. *actions* {key: name}: a key that ends the question with (name, index of the
    row it was on, or None); *keys* says them in the hint.
    *tabs*: the rows are several lists (*tab_of* says which each row is in) and one is in view at a time, starting
    with *tab*: ←/→ or Tab move between them, so a long list elsewhere is never scrolled through. Typing searches
    all of them at once (*across* says so) and names each row's list. *subtitle* may then be one per list and one
    more for the search, *empty* is said of a list without rows, and a typed name comes back as (name, the list it
    was typed in)."""
    tabs = tabs if tabs and tab_of and len(tabs) > 1 else None
    state: dict[str, Any] = {"at": max(0, min(initial, len(rows) - 1)), "filter": "", "tab": tab if tabs else 0}
    left: dict[int, int] = {}                                # where each list was left, to come back to
    extra = len(rows)                                        # the index of the typed row

    def here(i: int) -> bool:
        return not tabs or tab_of[i] == state["tab"]

    def offered() -> bool:
        q = state["filter"].strip()
        return bool(typed and q and q not in [label for i, (label, _) in enumerate(rows) if here(i)])

    def every() -> list[tuple[str, str]]:
        named = rows
        if tabs and state["filter"]:                         # a search result says which list it is from
            named = [(label, " · ".join(filter(None, (tabs[tab_of[i]], detail))))
                     for i, (label, detail) in enumerate(rows)]
        if not (typed and offered()):
            return named
        detail = " · ".join(filter(None, (tabs[state["tab"]] if tabs else "", typed[1])))
        return named + [(typed[0].format(state["filter"].strip()), detail)]

    def shown() -> list[int]:
        q = state["filter"].lower()
        if tabs and not q:
            found = [i for i in range(len(rows)) if here(i)]
        else:
            found = [i for i, (label, detail) in enumerate(rows) if q in label.lower() or q in detail.lower()
                     or (tabs and q in tabs[tab_of[i]].lower())]
        return found + [extra] if offered() else found

    def body() -> Fragments:
        hint = "↑↓ move · enter select · esc cancel" + (f" · {keys}" if keys else "")
        if filterable:
            hint += (f" · filter: {state['filter']}" if state["filter"]
                     else " · type to search all" if tabs else " · type to filter")
        about = subtitle
        if not isinstance(subtitle, str):                    # one a list, and one more for a search of them all
            searching = state["filter"] and len(subtitle) > len(tabs or ())
            about = subtitle[-1] if searching else subtitle[state["tab"]] if subtitle else ""
        return picker_body(title, every(), shown(), int(state["at"]), _columns(app), subtitle=about, hint=hint,
                           height=max(4, _rows(app) - (2 if log is not None else 0)), empty=empty,
                           tabs=(tabs, None if state["filter"] else state["tab"], across) if tabs else None)

    kb = KeyBindings()

    def turn(step: int) -> None:
        if not state["filter"]:
            left[state["tab"]] = state["at"]
        state["filter"] = ""                                 # the search was of every list; this is one of them
        state["tab"] = (state["tab"] + step) % len(tabs)
        idx = shown()
        state["at"] = left.get(state["tab"], idx[0] if idx else 0)

    if tabs:
        kb.add("right")(lambda e: turn(1))
        kb.add("tab")(lambda e: turn(1))
        kb.add("left")(lambda e: turn(-1))
        kb.add("s-tab")(lambda e: turn(-1))

    def move(step: int) -> None:
        idx = shown()
        if idx:
            pos = idx.index(state["at"]) if state["at"] in idx else 0
            state["at"] = idx[max(0, min(len(idx) - 1, pos + step))]

    kb.add("up")(lambda e: move(-1))
    kb.add("c-p")(lambda e: move(-1))
    kb.add("down")(lambda e: move(1))
    kb.add("c-n")(lambda e: move(1))
    kb.add("pageup")(lambda e: move(-PICKER_ROWS))
    kb.add("pagedown")(lambda e: move(PICKER_ROWS))

    @kb.add("enter")
    def _(event: Any) -> None:
        idx = shown()
        at = state["at"] if state["at"] in idx else (idx[0] if idx else None)
        name = state["filter"].strip()
        event.app.exit(result=((name, state["tab"]) if tabs else name) if at == extra and offered() else at)

    for key, name in (actions or {}).items():
        def act(event: Any, name: str = name) -> None:
            idx = shown()
            at = state["at"] if state["at"] in idx and state["at"] != extra else None
            event.app.exit(result=(name, at))
        kb.add(key, eager=True)(act)

    @kb.add("escape", eager=True)                            # at once: no Alt-key is bound here to wait for
    @kb.add("c-c")
    def _(event: Any) -> None:
        event.app.exit(result=None)

    if "c-d" not in (actions or {}):
        kb.add("c-d")(lambda event: event.app.exit(result=None))

    @kb.add("backspace")
    def _(event: Any) -> None:
        state["filter"] = state["filter"][:-1]
        idx = shown()
        if idx and state["at"] not in idx:                   # back in one list after a search of all of them
            state["at"] = left.get(state["tab"], idx[0]) if not state["filter"] else idx[0]

    if filterable:
        @kb.add(Keys.Any)
        def _(event: Any) -> None:
            ch = event.data
            if ch.isprintable():
                state["filter"] += ch
                idx = shown()
                if idx and state["at"] not in idx:
                    state["at"] = idx[0]

    app = _modal([Window(FormattedTextControl(body), dont_extend_height=True)], kb, style=style, input=input,
                 output=output, log=log)
    try:
        return run_question(app)
    except (KeyboardInterrupt, EOFError):
        return None


def confirm(question: str, *, style: Any, yes: str = "Yes", no: str = "No", input: Any = None,
            output: Any = None) -> bool:
    return select(question, [(yes, ""), (no, "")], style=style, filterable=False, input=input, output=output) == 0


def secret(title: str, *, style: Any, subtitle: str = "", input: Any = None, output: Any = None,
           log: ScreenLog | None = None) -> str | None:
    """A line typed or pasted without being shown, a dot per character: Enter returns it, Esc gives it up (None).
    It is held in this one buffer only, which has no history and is gone when the question closes."""
    return ask(title, style=style, subtitle=subtitle, input=input, output=output, log=log, hidden=True)


def ask(title: str, *, style: Any, subtitle: str = "", default: str = "", input: Any = None, output: Any = None,
        log: ScreenLog | None = None, hidden: bool = False) -> str | None:
    """A line to type (*hidden*: shown as dots, its spaces dropped, as a key's are): Enter returns it, Esc gives it
    up (None)."""
    buffer = Buffer(multiline=False, document=Document(default, len(default)))

    def head() -> Fragments:
        out: Fragments = [("class:title", f" {title}\n")]
        for para in subtitle.splitlines():
            out += [("class:dim", f" {line}\n") for line in wrap(para.strip(), max(_columns(app) - 2, 8))]
        return out

    def foot() -> Fragments:
        count = f"{len(buffer.text)} characters · " if buffer.text and hidden else ""
        return [("class:dim", f"\n {count}enter {'save' if hidden else 'done'} · esc cancel")]

    kb = KeyBindings()

    @kb.add("enter")
    def _(event: Any) -> None:
        text = "".join(buffer.text.split()) if hidden else buffer.text.strip()
        event.app.exit(result=text or None)

    # eager: the line editor's Alt bindings made a lone Esc wait a second for the key after it
    @kb.add("escape", eager=True)
    @kb.add("c-c")
    @kb.add("c-d")
    def _(event: Any) -> None:
        event.app.exit(result=None)

    @kb.add(Keys.BracketedPaste)
    def _(event: Any) -> None:
        # a copied key often brings a line break along
        buffer.insert_text("".join(event.data.split()) if hidden else " ".join(event.data.split()))

    field = Window(BufferControl(buffer=buffer, input_processors=[PasswordProcessor(char="•")] if hidden else []),
                   height=1, get_line_prefix=lambda line, wrap_count: [("class:accent.bold", " › ")])
    app = _modal([Window(FormattedTextControl(head), dont_extend_height=True), field,
                  Window(FormattedTextControl(foot), dont_extend_height=True)], kb, style=style, input=input,
                 output=output, log=log, focus=field)
    try:
        return run_question(app)
    except (KeyboardInterrupt, EOFError):
        return None
    finally:
        buffer.reset()


TAIL_LINES = 5                                        # of a running command's output, while it runs


def wait(label: str, work: Callable[[], Any], *, style: Any, input: Any = None, output: Any = None,
         log: ScreenLog | None = None, tail: Callable[[], str] | None = None) -> tuple[bool, Any]:
    """Run *work* in a thread while a line says what is being waited for, so the screen stays alive (and on the
    full screen, what work prints to the log is seen). Returns (True, what work returned); an exception in work is
    raised here. Esc stops waiting and returns (False, None): the work is left to end by itself, unheard.
    *tail* gives the output so far (a command's): its last lines show under the line, all of it with ctrl+o."""
    box: dict[str, Any] = {}
    t0 = time.time()
    whole = [False]

    def body() -> Fragments:
        secs = time.time() - t0
        width = _columns(app)
        keys = " · esc to stop waiting" + (" · ctrl+o all of it" if tail else "")
        out: Fragments = [("class:accent", f" {SPIN[int(secs * 8) % len(SPIN)]} "), ("", label),
                          ("class:dim", f"  {duration(secs)}{keys}")]
        lines = (tail() if tail else "").rstrip("\n").splitlines()
        rows = _rows(app)
        keep = max(rows - 6, 3) if whole[0] else TAIL_LINES
        if len(lines) > keep:
            lines = [f"… +{len(lines) - keep + 1} lines"] + lines[-(keep - 1):]
        for line in lines:
            out += [("", "\n"), ("class:rule", "   │ "),
                    ("class:dim", fit(OSC.sub("", line).expandtabs(4), max(width - 6, 10)))]
        return out

    kb = KeyBindings()

    @kb.add("escape", eager=True)
    @kb.add("c-c")
    @kb.add("c-d")
    def _(event: Any) -> None:
        event.app.exit(result=False)

    @kb.add("c-o")
    def _(event: Any) -> None:
        whole[0] = not whole[0]

    app = _modal([Window(FormattedTextControl(body), dont_extend_height=True, wrap_lines=False)], kb, style=style,
                 input=input, output=output, log=log, refresh=0.12)

    def finish() -> None:
        if app.is_running and not app.is_done:
            app.exit(result=True)

    def run() -> None:
        try:
            box["result"] = work()
        except BaseException as exc:  # noqa: BLE001  -- handed to the caller, in its own thread
            box["error"] = exc
        finally:
            try:
                app.loop.call_soon_threadsafe(finish)        # type: ignore[union-attr]
            except (AttributeError, RuntimeError):           # the question has already closed
                pass

    try:
        done = run_question(app, pre_run=lambda: threading.Thread(target=run, name="freehand-wait",
                                                                   daemon=True).start())
    except (KeyboardInterrupt, EOFError):
        done = False
    if not done:
        return False, None
    if "error" in box:
        raise box["error"]
    return True, box.get("result")


def side_answer(question: str, work: Callable[[Callable[[str], None]], str],
                render: Callable[[str, int], list[Fragments]], after: Callable[[], str],
                activity: Callable[[], Fragments], *, style: Any, input: Any, output: Any,
                log: ScreenLog | None) -> None:
    """Keep the answer out of scrollback while the main turn continues drawing above it. *after*: why the
    finished answer is missing or incomplete, if it is. *activity*: the main turn's line, [] when it is over."""
    offset = 0
    kb = KeyBindings()
    partial = ""
    done = False
    cached = ("", 0)
    lines: list[Fragments] = []
    copied = False

    def add(delta: str) -> None:
        nonlocal partial
        partial += delta

    def run() -> None:
        nonlocal partial, done
        partial = work(add)
        done = True

    def body() -> Fragments:
        nonlocal offset, cached, lines
        width = max(10, _columns(app) - 6)
        ending = [line for part in after().split("\n") for line in textwrap.wrap(part, width)] if done else []
        above = "".join(text for _, text, *_ in activity()).count("\n") + 2
        height = max(1, _rows(app) - 9 - above - len(ending))
        current = (partial, width)
        if current != cached or done and not partial:
            lines = render(*current) if current[0] else [] if done else [[("class:dim", "Asking…")]]
            cached = current
        offset = max(0, min(offset, len(lines) - height))
        out = [("class:dim", "  /btw "), ("class:bold", fit(" ".join(question.split()), width - 4) + "\n")]
        for line in lines[offset:offset + height]:
            out += [("", "\n    "), *line]
        out += [("class:dim", "\n    " + line) for line in ending]
        keys = (["↑↓ to scroll"] if len(lines) > height else []) + (
            ["copied" if copied else "c to copy"] if done and partial else []) + [
            "esc to close" if done else "esc to cancel"]
        return out + [("class:dim", "\n\n  " + " · ".join(keys))]

    @kb.add("c")
    def copy(event: Any) -> None:
        nonlocal copied
        if done and partial:
            copy_to_clipboard(partial, event.app.output)
            copied = True

    @kb.add("up")
    @kb.add("down")
    @kb.add("pageup")
    @kb.add("pagedown")
    def scroll(event: Any) -> None:
        nonlocal offset
        key = event.key_sequence[-1].key
        step = max(1, _rows(app) - 8) if key in (Keys.PageUp, Keys.PageDown) else 1
        offset += -step if key in (Keys.Up, Keys.PageUp) else step

    @kb.add("escape", eager=True)
    @kb.add("enter")
    @kb.add("c-c")
    @kb.add("c-d")
    def close(event: Any) -> None:
        event.app.exit()

    working = Condition(lambda: bool(activity()))
    parts = [ConditionalContainer(Window(FormattedTextControl(activity), dont_extend_height=True), filter=working),
             ConditionalContainer(Window(height=1), filter=working),
             Window(char="─", height=1, style="class:rule"),
             Window(FormattedTextControl(body), dont_extend_height=True, wrap_lines=False)]
    app = _modal(parts, kb, style=style, input=input, output=output, log=log, refresh=0.1)
    run_question(app, pre_run=lambda: threading.Thread(target=run, name="freehand-btw", daemon=True).start())


def _rows(app: Application[Any]) -> int:
    try:
        return app.output.get_size().rows
    except Exception:  # noqa: BLE001
        return 24


def ago(ts: float, now: Callable[[], float] = time.time) -> str:
    s = max(0, int(now() - ts))
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{s // 60}m ago"
    if s < 86400:
        return f"{s // 3600}h ago"
    if s < 2 * 86400:
        return "yesterday"
    return f"{s // 86400}d ago" if s < 30 * 86400 else time.strftime("%Y-%m-%d", time.localtime(ts))


def duration(seconds: float) -> str:
    s = int(seconds)
    return f"{s}s" if s < 60 else f"{s // 60}m {s % 60:02d}s" if s < 3600 else f"{s // 3600}h {s % 3600 // 60:02d}m"
