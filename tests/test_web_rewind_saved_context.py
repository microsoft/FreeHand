"""Rewinding in the page to before a message that a context edit took out of the transcript."""
import pytest

import test_web_e2e as e2e
import test_workbench as wb
from browser_ui import click
from freehand import rewinds, ui
from test_web_workbench import start

chrome_page = e2e.chrome_page
client = wb.client


@pytest.mark.parametrize("saved", [True, False])
def test_a_message_missing_from_the_transcript_can_be_rewound(client, chrome_page, saved):
    page = chrome_page
    sid = wb.create(client)
    c = client.hub.controller(sid)
    a = c.agent
    for n, text in enumerate(("Use port 8443", "Add a header", "Run the tests")):
        if saved:
            rewinds.save(a, a.items, n + 1)
        c.save_messages([*c.messages(), {"items": len(a.items), "commit": None, "text": text, "time": n + 1}])
        a.items.append(a.provider.user([{"type": "input_text", "text": text}]))
        a.journal("user", text=text)
        a.journal("assistant", text="Done.")
    before = a.items[:2]
    a.items = a.items[:1]                             # the edit
    a.save_transcript()
    c.mine()
    start(page, client, sid)
    page.wait_for("log.querySelectorAll('.you .back').length === 3")
    page.eval("[...log.querySelectorAll('.you .back')].pop().click()")
    page.wait_for("Boolean(dialog.querySelector('.rewind-confirm:not(:disabled)'))")
    click(page, ".rewind-confirm")
    page.wait_for("!dialog.open && input.value === 'Run the tests' && log.querySelectorAll('.you').length === 2")
    assert a.items == (before if saved else before[:1])
    assert page.eval("$('notice').hidden") is saved
    if not saved:
        assert ui.NOT_EXACT in page.eval("$('notice').textContent")
        page.eval("freehandLanguage('zh')")
        page.wait_for("$('notice').textContent.includes('没找到当时的存档')")
    assert not page.exceptions
