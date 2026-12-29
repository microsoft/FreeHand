"""Exercise the full-screen output stream, including prompt_toolkit's incremental repaints."""
import io
import re

from prompt_toolkit.application import Application
from prompt_toolkit.data_structures import Point, Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.layout import Layout
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from prompt_toolkit.output.vt100 import Vt100_Output
from rich.console import Console

from freehand import tui, ui


def screen(width=80, links=True):
    log = tui.ScreenLog(hyperlinks=links)
    console = Console(file=log, width=width, height=12, force_terminal=True, legacy_windows=False,
                      color_system="standard", highlight=False)
    tui.LogConsole(console, log)
    return log, ui.Renderer(console, draw_spinner=False)


def linked_text(frame, url):
    active = False
    words = []
    for part in re.split(r"(\x1b\]8;.*?\x1b\\)", frame):
        if part.startswith("\x1b]8;"):
            if active:
                assert part == "\x1b]8;;\x1b\\"
            else:
                assert part.startswith("\x1b]8;id=") and part.endswith(";" + url + "\x1b\\")
            active = not active
        elif active:
            words.append(ui.clean(part))
    assert not active
    assert "8;id=" not in tui.OSC.sub("", frame)
    return "".join(words)


def test_link_survives_wrapping_scrolling_resize_and_partial_repaint():
    url = "https://github.com/microsoft/FreeHand/issues/1249?x=1&y=2"
    log, renderer = screen()
    renderer.reply(f"See [microsoft/FreeHand#1249]({url}) now.")
    buf = io.StringIO()
    size = Size(rows=6, columns=20)
    with create_pipe_input() as inp:
        out = Vt100_Output(buf, lambda: size, enable_cpr=False)
        app = Application(layout=Layout(log.window()), full_screen=True, input=inp, output=out)
        tui.hold_screen(app, log)

        def draw():
            buf.seek(0)
            buf.truncate()
            app.renderer.render(app, app.layout)
            return linked_text(buf.getvalue(), url)

        assert draw() == "microsoft/FreeHand#1249"
        assert log._count() > 1
        assert url not in "".join(log.plain(i) for i in range(log._count()))
        size = Size(rows=6, columns=80)
        assert draw() == "microsoft/FreeHand#1249"
        log.query = "FreeHand"
        assert draw() == "FreeHand"
        log.query = ""
        log.write("more\n" * 10)
        assert draw() == ""
        log.scroll(20)
        assert draw() == "microsoft/FreeHand#1249"
        assert log.plain(0).endswith("See microsoft/FreeHand#1249 now.")
        log.splice(0, "", whole=True)
        url = "https://example.org/another"
        ui.Renderer(renderer.c, draw_spinner=False).reply(f"See [microsoft/FreeHand#1249]({url}) now.")
        assert draw() == "microsoft/FreeHand#1249"


def test_scrollback_resolves_wrapped_links_and_discards_raw_osc():
    log, renderer = screen(width=20)
    url = "https://example.org/docs"
    renderer.reply(f"See [microsoft/FreeHand#1250]({url}).")
    log.write("\x1b]8;;https://example.org/raw\x07untrusted\x1b]8;;\x07\n")
    rows = [log.scrollback_line(line) for line in log.lines]
    assert "".join(linked_text(row, url) for row in rows) == "microsoft/FreeHand#1250"
    assert rows[-2] == "untrusted"


def test_right_click_copies_the_url_on_a_wrapped_line():
    log, renderer = screen(width=20)
    copied = []
    log.on_copy = copied.append
    url = "https://example.org/path"
    renderer.reply(f"[A long title with 中文 docs]({url})")
    control = tui.LogControl(log)
    control.create_content(20, 6).get_line(1)
    x = log.plain(1).index("docs")
    for col in (0, x):
        control.mouse_handler(MouseEvent(Point(x=col, y=1), MouseEventType.MOUSE_DOWN,
                                         MouseButton.RIGHT, frozenset()))
    assert copied == [url]


def test_only_markdown_https_destinations_become_links():
    log, renderer = screen()
    raw = "\x1b]8;id=42;https://example.org/raw\x1b\\untrusted\x1b]8;;\x1b\\"
    renderer.reply(raw + " [local](file.txt) [plain](http://example.org) [docs](https://example.org)")
    log.write(raw + "\n")
    assert list(log.links.values()) == ["https://example.org"]
    assert log.plain(0).endswith("untrusted local (file.txt) plain (http://example.org) docs")
    assert log.plain(1) == "untrusted"
    assert "".join(t for row in log.view(10) for st, t in row if "[link:" in st) == "docs"


def test_unknown_terminals_keep_the_address(monkeypatch):
    for name in ("TMUX", "WT_SESSION", "VTE_VERSION", "TERM_PROGRAM"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    assert not tui.supports_links()
    log, renderer = screen(links=tui.supports_links())
    renderer.reply("[docs](https://example.org) <https://example.org>")
    assert log.plain(0).endswith("docs (https://example.org) https://example.org")
    assert not log.links
    monkeypatch.setenv("TERM_PROGRAM", "vscode")
    assert tui.supports_links()
    monkeypatch.setenv("TERM", "dumb")
    assert not tui.supports_links()
