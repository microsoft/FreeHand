"""Run /compact through the real composer, session event stream and scripted provider."""
from __future__ import annotations

import pytest

import test_web_e2e as e2e
import test_workbench as wb
from browser_ui import click, key
from fakes import FakeResponses, say
from freehand import session
from freehand.runtime import compaction
from test_compaction import history, summarizing
from test_web_workbench import start

chrome_page = e2e.chrome_page
client = wb.client


def conversation(page, client, url):
    session.save_setting("api_base", url)
    sid = wb.create(client)
    c = client.hub.controller(sid)
    a = c.agent
    a.cfg.update(compaction={"keep_recent_tokens": 200}, context_window=100000)
    a.items = history()
    a.meta["last_context_tokens"] = 30000
    a.save_transcript()
    a.save_meta()
    a.journal("user", text="old user request")
    a.journal("assistant", text="old progress")
    a.journal("user", text="recent request")
    c.mine()
    start(page, client, sid)
    page.wait_for("view.stream?.readyState === 1 && view.state.context_share === 0.3")
    return a


def enter(page, text):
    click(page, "#input")
    page.call("Input.insertText", {"text": text})
    key(page, "Enter")


def test_compact_with_focus_updates_the_meter_and_reloads_the_same_note(client, chrome_page):
    page = chrome_page
    srv = FakeResponses([[say("checkpoint")]])
    try:
        a = conversation(page, client, srv.url)
        enter(page, "/compact keep findings")
        page.wait_for("!view.state.busy && log.textContent.includes('Context compacted:')")
        assert len(srv.requests) == 1 and "keep findings" in str(srv.requests[0]["input"])
        assert not srv.requests[0].get("tools")
        note = page.eval("log.querySelector('.compaction').textContent")
        assert " → ~" in note and "original transcript archived" in note
        assert not page.eval("log.textContent.includes('keep findings') || Boolean(log.querySelector('.compacting'))")
        assert page.eval("view.state.context_share") == a.context_est / 100000 < 0.3
        click(page, "#more")
        click(page, ".pop button:has(+ hr)")
        page.wait_for("document.querySelector('.pop')?.textContent.includes(tokens(view.state.context_tokens)"
                      " + ' of 100K tokens in context')")
        page.call("Page.reload")
        page.wait_for("performance.getEntriesByType('navigation')[0].type === 'reload' && "
                      "document.querySelector('#log .compaction') && view.state && !view.state.busy")
        assert page.eval("log.querySelector('.compaction').textContent") == note
        assert page.eval("view.state.context_tokens") == a.context_est
        assert not page.exceptions
    finally:
        srv.close()


def test_rewind_after_compact_updates_the_meter_through_reload(client, chrome_page):
    page = chrome_page
    a = conversation(page, client, "http://127.0.0.1:1")
    summarizing(a)
    enter(page, "/compact")
    page.wait_for("!view.state.busy && log.textContent.includes('Context compacted:')")
    before = a.context_est
    assert "pending_compaction" in a.meta
    page.eval("[...log.querySelectorAll('.you .back')].pop().click()")
    page.wait_for("Boolean(dialog.querySelector('.rewind-confirm:not(:disabled)'))")
    click(page, ".rewind-confirm")
    page.wait_for("!dialog.open && input.value === 'recent request'")
    assert len(a.items) == 1 and "pending_compaction" not in a.meta
    expected = compaction.context_tokens(a)
    assert page.eval("view.state.context_tokens") == a.context_est == expected < before
    assert page.eval("view.state.context_share") == expected / 100000
    page.call("Page.reload")
    page.wait_for("performance.getEntriesByType('navigation')[0].type === 'reload' && "
                  "document.querySelector('#log .you') && view.stream?.readyState === 1")
    assert page.eval("view.state.context_tokens") == expected
    assert page.eval("view.state.context_share") == expected / 100000
    assert not page.exceptions


@pytest.mark.parametrize("focus", ["", "keep findings"])
def test_compact_autocomplete_busy_guard_and_stop(client, chrome_page, focus):
    page = chrome_page
    a = conversation(page, client, "http://127.0.0.1:1")
    prompts = []

    def wait_for_cancel():
        prompts.append(a._summary_request.items[0]["content"][0]["text"])
        a._sleep(60)
        return {"status": "completed", "output": [say("too late")]}

    a.call_model = wait_for_cancel
    click(page, "#input")
    if focus:
        page.call("Input.insertText", {"text": " " + focus})
        key(page, "Home")
    page.call("Input.insertText", {"text": "/comp"})
    page.wait_for("view.popupItems[0]?.key === '/compact'")
    click(page, "#popup button.on")
    page.wait_for("view.state.busy && $('send').classList.contains('stop') && !!log.querySelector('.compacting')")
    assert page.eval("input.value") == ""
    assert len(prompts) == 1 and ("keep findings" in prompts[0]) == bool(focus)
    enter(page, "/compact again")
    page.wait_for("toastHost.textContent.includes('This waits until the model is done')")
    if focus:
        page.call("Page.reload")
        page.wait_for("performance.getEntriesByType('navigation')[0].type === 'reload' && "
                      "document.querySelector('#log .compacting') && view.stream?.readyState === 1")
        key(page, "Escape")
    else:
        click(page, "#send")
    page.wait_for("!view.state.busy && log.textContent.includes('Context compaction skipped: cancelled')")
    assert not page.eval("view.state.stopping || $('send').classList.contains('stop')")
    assert not page.eval("Boolean(log.querySelector('.turn.live, .compacting'))")
    assert a.items == history() and len(prompts) == 1
    page.eval("clearSession(); runCommand('/compact')")
    page.wait_for("toastHost.textContent.includes('There is no session yet')")
    assert not page.exceptions
