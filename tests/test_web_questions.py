"""Keyboard and pointer input on the shared web and desktop page."""
from __future__ import annotations

import browser_ui as ui
import test_web_e2e as e2e
from fakes import FakeResponses, say
from test_questions import CHOICE, MULTI, ask, result

chrome_page = e2e.chrome_page


def start(page):
    e2e._type(page, "Ask me")
    ui.key(page, "Enter")
    page.wait_for("document.querySelector('#questions .question-option') !== null")


def test_review_edit_and_submit_in_the_browser(tmp_path, chrome_page):
    page = chrome_page
    srv = FakeResponses([[ask(CHOICE, MULTI)], [say("Received.")]])
    httpd = e2e._serve_page(tmp_path, srv, page)
    try:
        start(page)
        assert page.eval("$('composer').hidden && $('questions').innerText.includes('Which layout?')")
        page.wait_for("$('log').textContent.includes('Waiting for your answer')")
        page.call("Page.reload")
        page.wait_for("document.querySelector('#questions .question-option') !== null")
        assert page.eval("document.activeElement.classList.contains('question-option')")
        ui.key(page, "ArrowDown")
        assert page.eval("document.querySelector('.question-preview').innerText") == "[A] [B]"
        ui.review_screenshots(page, "question-preview")
        ui.click(page, ".question-notes")
        page.call("Input.insertText", {"text": "More padding"})
        ui.click(page, ".question-option:nth-child(2)")
        ui.click(page, ".question-option")
        ui.click(page, ".question-option:nth-child(2)")
        ui.click(page, ".question-other")
        page.call("Input.insertText", {"text": "Yearly"})
        ui.key(page, "Enter")
        assert page.eval("$('questions').innerText.includes('Daily, Weekly, Yearly')")
        assert len(srv.requests) == 1
        ui.click(page, ".question-review")
        assert page.eval("document.querySelector('.question-notes').value") == "More padding"
        ui.key(page, "Enter")
        ui.key(page, "Tab")
        ui.key(page, "Enter")
        page.wait_for("!view.state.busy && $('log').textContent.includes('Received.')")
        assert "List (Recommended)" in result(srv) and "More padding" in result(srv)
        assert "Daily, Weekly, Yearly" in result(srv)
        assert page.eval("$('questions').hidden && !$('composer').hidden")
        assert page.eval("document.querySelectorAll('.question-answers').length") == 1
    finally:
        httpd.shutdown()
        httpd.server_close()
        srv.close()


def test_narrow_page_custom_text_and_cancel(tmp_path, chrome_page):
    page = chrome_page
    srv = FakeResponses([[ask(CHOICE)], [say("Received.")], [ask(CHOICE)], [say("Skipped.")]])
    httpd = e2e._serve_page(tmp_path, srv, page)
    try:
        page.set_viewport(390, 720)
        start(page)
        assert page.eval("$('questions').scrollWidth <= $('questions').clientWidth")
        ui.review_screenshots(page, "question-narrow")
        ui.click(page, ".question-other")
        page.call("Input.insertText", {"text": "Свой ответ <img>"})
        ui.key(page, "Enter")
        page.wait_for("!view.state.busy && $('log').textContent.includes('Received.')")
        assert "Свой ответ <img>" in result(srv)
        assert not page.eval("Boolean(document.querySelector('.question-answers img'))")
        start(page)
        ui.key(page, "Escape")
        page.wait_for("!view.state.busy && $('log').textContent.includes('Skipped.')")
        assert page.eval("$('log').textContent.includes('declined')")
    finally:
        httpd.shutdown()
        httpd.server_close()
        srv.close()
