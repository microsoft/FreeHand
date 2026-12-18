"""Dragging over the log selects the cells under the pointer, CJK included (#415): prompt_toolkit reports the
mouse column as a character index, the log selects by display cell, and wide characters made the two drift apart.
The release cell belongs to the selection too (ScreenLog._ordered), ASCII lines included."""
from __future__ import annotations

import pytest
from prompt_toolkit.data_structures import Point
from prompt_toolkit.layout.containers import Window
from prompt_toolkit.layout.mouse_handlers import MouseHandlers
from prompt_toolkit.layout.screen import Screen, WritePosition
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType

from freehand import tui


@pytest.fixture
def drag(monkeypatch):
    """Render one log line and drag from screen cell *a* to *b* through the real mouse-dispatch chain."""
    import prompt_toolkit.layout.containers as containers

    def run(text, a, b, y=0):
        log = tui.ScreenLog()
        log.write(text + "\n")
        win = Window(tui.LogControl(log), wrap_lines=False)
        monkeypatch.setattr(containers, "get_app",
                            lambda: type("App", (), {"layout": type("Layout", (), {
                                "current_control": None,
                                "walk_through_modal_area": lambda self: [win]})()})())
        handlers = MouseHandlers()
        win.write_to_screen(Screen(), handlers, WritePosition(0, 0, 60, 5), "", True, 0)

        def ev(kind, x, y=0):
            handlers.mouse_handlers[y][x](MouseEvent(position=Point(x=x, y=y), event_type=kind,
                                                     button=MouseButton.LEFT, modifiers=frozenset()))
        ev(MouseEventType.MOUSE_DOWN, a)
        ev(MouseEventType.MOUSE_MOVE, b, y)
        ev(MouseEventType.MOUSE_UP, b, y)
        return log.selected()
    return run


def test_drag_over_mixed_cjk_and_ascii_selects_the_cells_under_the_pointer(drag):
    # cells: 中=0-1 文=2-3 a=4 b=5 c=6 中=7-8 文=9-10 d=11 e=12 f=13; the release cell is included
    assert drag("中文abc中文def", 4, 13) == "abc中文def"
    assert drag("中文abc中文def", 0, 3) == "中文"
    assert drag("中文abc中文def", 7, 11) == "中文d"


def test_clicking_the_right_half_of_a_wide_character_selects_it(drag):
    assert drag("中文abc中文def", 1, 3) == "中文"


def test_the_release_cell_is_included_ascii_too(drag):
    assert drag("hello world", 6, 11) == "world"


def test_gutter_is_still_left_out_of_the_copy(drag):
    assert drag(" ├─ 中文测试 abc", 0, 40) == "中文测试 abc"


def test_drag_past_the_end_of_the_line(drag):
    assert drag("中文", 0, 50) == "中文"


def test_a_wrapped_cjk_line_is_copied_as_it_was_written(drag):
    # a line rich wrapped at the width (the invisible WRAP_SPACE mark says so): the copy joins it again,
    # and the padding the render adds for the mouse never reaches the clipboard
    assert drag("中文abc" + tui.WRAP_SPACE + "\n中文def", 0, 59, y=1) == "中文abc 中文def"
