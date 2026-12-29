"""Mouse drag-selection in the log: prompt_toolkit hands over a character index for the column the pointer is on,
while ScreenLog selects by display cell — wide characters (CJK, emoji) take two cells but one index, so the two
must be converted, and the cell the drag is released on belongs to the selection."""
from __future__ import annotations

import pytest
from prompt_toolkit.data_structures import Point
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType

from freehand import tui


def log_with(text: str, height: int = 10) -> tui.ScreenLog:
    log = tui.ScreenLog()
    log.write(text + "\n")
    log.view(height)
    copied = []
    log.on_copy = copied.append
    return log


def send(control: tui.LogControl, kind: MouseEventType, x: int, y: int = 0,
         button: MouseButton = MouseButton.LEFT) -> None:
    control.mouse_handler(MouseEvent(Point(x=x, y=y), kind, button, frozenset()))


def drag(text: str, start: int, end: int) -> tuple[str, tui.ScreenLog]:
    """Drag the pointer from *start* to *end*, both character indices as prompt_toolkit reports them."""
    log = log_with(text)
    control = tui.LogControl(log)
    send(control, MouseEventType.MOUSE_DOWN, start)
    for x in range(start + 1, end):
        send(control, MouseEventType.MOUSE_MOVE, x)
    send(control, MouseEventType.MOUSE_UP, end)
    return log.selected(), log


def test_a_drag_over_cjk_text_selects_the_pointered_cells():
    # 中0-1 文2-3 a4 b5 c6 中7-8 文9-10 d11 e12 f13; characters 中0 文1 a2 b3 c4 中5 文6 d7 e8 f9
    text, _ = drag("中文abc中文def", 2, 10)
    assert text == "abc中文def"


def test_reverse_drag_without_move_includes_emoji_on_legacy_mouse_up():
    log = log_with("中文🙂abc尾")
    copied = []
    log.on_copy = copied.append
    control = tui.LogControl(log)
    send(control, MouseEventType.MOUSE_DOWN, 5)
    send(control, MouseEventType.MOUSE_UP, 2, button=MouseButton.UNKNOWN)
    assert copied == ["🙂abc"]


def test_the_release_cell_is_part_of_the_selection():
    log = log_with("hello world")
    control = tui.LogControl(log)
    send(control, MouseEventType.MOUSE_DOWN, 6)
    send(control, MouseEventType.MOUSE_MOVE, 9)
    send(control, MouseEventType.MOUSE_UP, 10)
    assert log.selected() == "world"


@pytest.mark.parametrize("button", [MouseButton.RIGHT, MouseButton.MIDDLE])
def test_non_left_click_leaves_selection_and_clipboard_unchanged(button):
    log = log_with("中文abc🙂测试xyz")
    copied = []
    log.on_copy = copied.append
    control = tui.LogControl(log)
    send(control, MouseEventType.MOUSE_DOWN, 2)
    send(control, MouseEventType.MOUSE_MOVE, 5)
    send(control, MouseEventType.MOUSE_UP, 6)
    assert copied == ["abc🙂测"]

    send(control, MouseEventType.MOUSE_DOWN, 9, button=button)
    send(control, MouseEventType.MOUSE_UP, 9, button=button)
    assert log.selected() == "abc🙂测"
    assert copied == ["abc🙂测"]


def test_a_double_click_on_a_cjk_word_takes_the_word():
    log = log_with(" 中文 abc")
    copied = []
    log.on_copy = copied.append
    control = tui.LogControl(log)
    send(control, MouseEventType.MOUSE_DOWN, 1)
    send(control, MouseEventType.MOUSE_UP, 1)
    send(control, MouseEventType.MOUSE_DOWN, 1)
    send(control, MouseEventType.MOUSE_UP, 1)
    assert copied == ["中文"]


def test_a_double_click_on_an_ascii_word_copies_the_whole_word():
    log = log_with(" hello world")
    copied = []
    log.on_copy = copied.append
    control = tui.LogControl(log)
    send(control, MouseEventType.MOUSE_DOWN, 2)
    send(control, MouseEventType.MOUSE_UP, 2)
    send(control, MouseEventType.MOUSE_DOWN, 2)
    send(control, MouseEventType.MOUSE_UP, 2)
    assert copied == ["hello"]


def test_a_drag_after_wide_characters_lines_up_with_the_pointer():
    # 中0-1 文2-3 a4 b5 c6; characters a2 b3 c4
    text, _ = drag("中文abc", 2, 5)
    assert text == "abc"


@pytest.mark.parametrize("row", [0, 2])
def test_a_click_on_the_edge_without_moving_does_not_scroll_the_log(row):
    log = log_with("line\n" * 5 + "end", height=3)
    log.scroll(2)
    log.view(3)
    top = log.top
    control = tui.LogControl(log)
    send(control, MouseEventType.MOUSE_DOWN, 0, y=row)
    send(control, MouseEventType.MOUSE_UP, 0, y=row)
    log.view(3)
    assert log.top == top


def test_a_mouse_event_below_the_lines_does_not_fail():
    log = log_with("one line")
    control = tui.LogControl(log)
    send(control, MouseEventType.MOUSE_DOWN, 4, y=7)
    send(control, MouseEventType.MOUSE_UP, 4, y=7)
    assert isinstance(log.selected(), str)
