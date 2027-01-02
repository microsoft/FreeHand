"""The desktop and Web share the question card and its session-scoped SSE updates."""
import threading

import pytest

import browser_ui as ui
from fakes import FakeResponses, call, say
from freehand import session
import test_web_e2e as e2e

chrome_page = e2e.chrome_page


class Finish:
    """Let the person start a draft before the asynchronous turn completes."""
    def __init__(self, text="Ready."):
        self.release = threading.Event()
        self.text = text

    def __call__(self, body):
        self.release.wait(20)
        return [say(self.text)]

    def after_edit(self, page):
        self.release.set()
        page.wait_for("!view.state.busy")


def test_first_message_is_not_offered_again_when_a_reload_beats_its_acknowledgement(tmp_path, isolated_home,
                                                                                    chrome_page):
    finish = Finish()
    srv = FakeResponses([[call("request_user_input", 1, questions=[{"title": "File name?"}])], finish,
                         [say("Saved.")]])
    page = chrome_page
    httpd = e2e._serve_page(tmp_path, srv, page)
    try:
        page.eval("window.realApi = api; api = async (path, body) => { const data = await realApi(path, body); "
                  "return path.endsWith('/message') ? new Promise(() => {}) : data; }")
        e2e._type(page, "Add export")
        e2e._press(page, "Enter", 13)
        ready = "view.state && view.state.busy && !$('questions').hidden"
        page.wait_for(ready)
        page.call("Page.reload")
        page.wait_for("!window.realApi && typeof view !== 'undefined' && draftReady && " + ready)
        assert page.eval("input.value") == ""
        finish.after_edit(page)
    finally:
        finish.release.set()
        httpd.shutdown()
        httpd.server_close()
        srv.close()


def test_question_survives_reload_and_answer_does_not_send_the_draft(tmp_path, isolated_home, chrome_page):
    questions = [{"title": "Format?", "options": ["CSV", "JSON"]}, {"title": "File name?"}]
    finish = Finish()
    srv = FakeResponses([[call("request_user_input", 1, questions=questions)], finish, [say("Saved.")]])
    page = chrome_page
    httpd = e2e._serve_page(tmp_path, srv, page)
    try:
        e2e._type(page, "Add export")
        e2e._press(page, "Enter", 13)
        ready = "view.state && view.state.busy && !$('questions').hidden"
        page.wait_for(ready)
        assert page.eval("document.querySelector('.question-label').innerText") == "Still working. Answer when you can."
        hub = httpd.RequestHandlerClass.hub
        sid = page.eval("view.session")
        assert hub.row(session.info(hub.controller(sid).dir))["question_count"] == 2
        page.call("Page.reload")
        page.wait_for("typeof view !== 'undefined' && " + ready)
        e2e._type(page, "Keep this draft")
        page.wait_for("document.querySelector('.question-card').getAnimations().length === 0")
        point = page.eval("""(() => {
            const rect = document.querySelector('.answer-choice').getBoundingClientRect();
            return {x: rect.x + 50, y: rect.y + rect.height / 2};
        })()""")
        for kind in ("mousePressed", "mouseReleased"):
            page.call("Input.dispatchMouseEvent", {"type": kind, "button": "left", "clickCount": 1, **point})
        finish.after_edit(page)
        assert page.eval("document.querySelector('.question-label').innerText") == "Answer to continue from here."
        assert page.eval("document.querySelector('.question-title').innerText") == "Format?"
        # the question is a heading over its answers, not the label of a button; the fold mark is a small button
        assert page.eval("""(() => {
            const title = document.querySelector('.question-title'), fold = document.querySelector('.question-toggle');
            return [title.tagName, Boolean(title.closest('button')), fold.getAttribute('aria-label'),
                    fold.getBoundingClientRect().width <= 34];
        })()""") == ["H3", False, "Hide question", True]
        # each answer is a row with an edge; the one picked trades its number for a check
        assert page.eval("""[...document.querySelectorAll('.question-body:not([hidden]) .answer-choice:not(.custom)')]
            .map(row => [getComputedStyle(row).borderTopWidth,
                         getComputedStyle(row.querySelector('.answer-number')).fontSize === '0px',
                         getComputedStyle(row.querySelector('.answer-number .i')).display !== 'none'])
        """) == [["1px", True, True], ["1px", False, False]]
        assert page.eval("document.querySelector('.question-pager span').innerText") == "1 / 2"
        assert page.eval("document.querySelector('.question-actions .btn').innerText") == "Next"
        assert page.eval("document.querySelector('.question-pager button').disabled")
        assert not page.eval("$('questions').innerText.includes('File name?')")
        page.eval("document.querySelector('.question-actions .btn').click()")
        assert page.eval("document.querySelector('.question-title').innerText") == "File name?"
        assert page.eval("document.querySelector('.question-actions .btn').innerText") == "Send answers"
        assert page.eval("document.querySelector('.question-actions .btn').disabled")
        assert not page.eval("$('questions').innerText.includes('CSV')")
        page.eval("document.querySelectorAll('.custom-answer')[1].focus()")
        page.call("Input.insertText", {"text": "report.csv"})
        page.eval("document.querySelector('.question-pager button').click()")
        assert page.eval("document.querySelector('.answer-choice input').checked")
        page.eval("document.querySelector('.question-pager button:last-child').click()")
        assert page.eval("document.querySelectorAll('.custom-answer')[1].value") == "report.csv"
        assert len(srv.requests) == 2
        page.eval("document.querySelector('.question-actions .btn').click()")
        page.wait_for("$('questions').hidden && document.body.innerText.includes('Saved.')")
        assert page.eval("$('input').value") == "Keep this draft"
        assert "report.csv" in str(srv.requests[2]["input"])
        assert not page.exceptions
    finally:
        finish.release.set()
        httpd.shutdown()
        httpd.server_close()
        srv.close()


def test_inline_questions_keep_choices_in_one_column_on_wide_screens(tmp_path, isolated_home, chrome_page):
    page = chrome_page
    page.set_viewport(1440, 900)
    choices = ["CSV", "JSON", "XML", "YAML", "HTML", "PDF"]
    questions = [{"title": "Format?", "options": choices[:4]}, {"title": "Fallback?", "options": choices}]
    srv = FakeResponses([[call("request_user_input", 1, questions=questions, wait=True)], [say("Skipped.")]])
    httpd = e2e._serve_page(tmp_path, srv, page)
    try:
        e2e._type(page, "Configure export")
        e2e._press(page, "Enter", 13)
        page.wait_for("!$('questions').hidden")
        assert page.eval("$('questions').clientWidth >= 600")
        for index, question in enumerate(questions):
            if index:
                page.eval("document.querySelector('.question-pager button:last-child').click()")
            rows = page.eval("""[...document.querySelectorAll('.question-body:not([hidden]) .answer-choice')]
                .map(row => {
                    const {left, top, bottom} = row.getBoundingClientRect();
                    return {left, top, bottom, text: row.querySelector('.answer-text')?.innerText};
                })""")
            assert [row["text"] for row in rows[:-1]] == question["options"]
            assert all(a["left"] == b["left"] and a["bottom"] <= b["top"] for a, b in zip(rows, rows[1:]))
        assert page.eval("document.querySelector('.question-head .question-label').innerText") == (
            "Waiting for your answer."
        )
        page.eval("document.querySelector('.question-actions .quiet').click()")
        page.wait_for("$('questions').hidden")
    finally:
        httpd.shutdown()
        httpd.server_close()
        srv.close()


def test_sync_question_mirrors_another_tab_and_skips(tmp_path, isolated_home, chrome_page):
    question = call("request_user_input", 1, questions=[{"title": "Which name?"}], wait=True)
    srv = FakeResponses([[question], [say("Skipped it.")]])
    page = chrome_page
    httpd = e2e._serve_page(tmp_path, srv, page)
    try:
        e2e._type(page, "Add export")
        e2e._press(page, "Enter", 13)
        page.wait_for("document.querySelector('.question-label')?.innerText.includes('Waiting')")
        ctl = httpd.RequestHandlerClass.hub.controller(page.eval("view.session"))
        ctl.answer(ctl.state()["questions"][0]["id"], None)
        page.wait_for("$('questions').hidden && document.body.innerText.includes('Skipped it.')")
        assert not page.exceptions
    finally:
        httpd.shutdown()
        httpd.server_close()
        srv.close()


def test_other_answer_survives_collapse_without_interrupting_the_turn(tmp_path, isolated_home, chrome_page):
    question = call("request_user_input", 1, questions=[{"title": "Format?", "options": ["CSV", "JSON"]}], wait=True)
    srv = FakeResponses([[question], [say("Noted.")]])
    page = chrome_page
    httpd = e2e._serve_page(tmp_path, srv, page)
    try:
        e2e._type(page, "Add export")
        e2e._press(page, "Enter", 13)
        page.wait_for("!$('questions').hidden")
        assert page.eval("document.querySelector('.question-actions .btn').disabled")
        page.eval("document.querySelector('.answer-choice').click()")
        page.eval("document.querySelector('.custom-answer').focus()")
        assert page.eval("document.activeElement.classList.contains('custom-answer')")
        page.call("Input.insertText", {"text": "Markdown"})
        assert not page.eval("document.querySelector('.answer-choice input').checked")
        e2e._press(page, "Escape", 27)
        assert page.eval("document.querySelector('.question-body').hidden && view.state.busy && !view.state.stopping")
        page.eval("document.querySelector('.question-toggle').click()")
        assert page.eval("document.querySelector('.custom-answer').value") == "Markdown"
        page.eval("document.querySelector('.custom-answer').focus()")
        e2e._press(page, "Enter", 13)
        page.wait_for("$('questions').hidden && document.body.innerText.includes('Noted.')")
        assert "Markdown" in str(srv.requests[1]["input"])
        assert not page.exceptions
    finally:
        httpd.shutdown()
        httpd.server_close()
        srv.close()


@pytest.mark.parametrize("again", ["click", "ticket"])
def test_drawing_the_open_conversation_again_keeps_a_half_typed_answer(tmp_path, isolated_home, chrome_page, again):
    questions = [{"title": "Format?", "options": ["CSV", "JSON"]}, {"title": "File name?"}]
    finish = Finish()
    srv = FakeResponses([[call("request_user_input", 1, questions=questions)], finish, [say("Saved.")]])
    page = chrome_page
    httpd = e2e._serve_page(tmp_path, srv, page)
    try:
        e2e._type(page, "Add export")
        e2e._press(page, "Enter", 13)
        page.wait_for("view.state && view.state.busy && !$('questions').hidden && !view.sending")
        page.eval("document.querySelector('.answer-choice').click()")
        page.eval("document.querySelector('.question-actions .btn').click()")
        page.eval("document.querySelector('.question-body:not([hidden]) .custom-answer').focus()")
        page.call("Input.insertText", {"text": "report"})
        page.eval("window.streamBefore = view.stream")
        if again == "click":
            ui.click(page, "#sessions .row.current")
        else:                                            # the computer slept past it: the page opens the session again
            hub = httpd.RequestHandlerClass.hub
            with hub.lock:
                hub.tickets.clear()
            page.eval("void refreshAssetTicket(view.session)")
        page.wait_for("view.stream !== streamBefore && view.stream?.readyState === 1 && !historyRequest")
        if again == "ticket":                            # nobody left the answer, so the next words go there too
            page.call("Input.insertText", {"text": ".csv"})
            assert page.eval("$('input').value") == ""
        typed = "report.csv" if again == "ticket" else "report"
        assert page.eval("document.querySelectorAll('.custom-answer')[1].value") == typed
        assert page.eval("document.querySelector('.question-pager span').innerText") == "2 / 2"
        finish.after_edit(page)                          # a group with a draft outlives the turn
        page.eval("document.querySelector('.question-actions .btn').click()")
        page.wait_for("$('questions').hidden && document.body.innerText.includes('Saved.')")
        sent = str(srv.requests[-1]["input"])
        assert "CSV" in sent and typed in sent
        assert not page.exceptions
    finally:
        finish.release.set()
        httpd.shutdown()
        httpd.server_close()
        srv.close()


def test_drawing_the_open_conversation_again_leaves_the_cursor_in_a_side_question(tmp_path, isolated_home, chrome_page):
    srv = FakeResponses([[say("Hello.")]])
    page = chrome_page
    httpd = e2e._serve_page(tmp_path, srv, page)
    try:
        e2e._type(page, "Hi")
        e2e._press(page, "Enter", 13)
        page.wait_for("view.state && !view.state.busy && !view.sending")
        page.eval("openSide()")
        page.call("Input.insertText", {"text": "Why use"})
        hub = httpd.RequestHandlerClass.hub
        with hub.lock:
            hub.tickets.clear()
        page.eval("window.streamBefore = view.stream; void refreshAssetTicket(view.session)")
        page.wait_for("view.stream !== streamBefore && view.stream?.readyState === 1 && !historyRequest")
        page.call("Input.insertText", {"text": " a lock?"})
        assert page.eval("document.querySelector('.side-ask textarea').value") == "Why use a lock?"
        assert page.eval("$('input').value") == ""
        assert not page.exceptions
    finally:
        httpd.shutdown()
        httpd.server_close()
        srv.close()


def test_phone_starts_with_one_line_and_keeps_long_options_readable(tmp_path, isolated_home, chrome_page):
    page = chrome_page
    page.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 2,
                                                     "mobile": False})
    questions = [{"title": "Report format?", "options": ["CSV", "An option " * 20, "Markdown", "JSON"]}]
    finish = Finish()
    srv = FakeResponses([[call("request_user_input", 1, questions=questions)], finish, [say("Done.")]])
    httpd = e2e._serve_page(tmp_path, srv, page)
    try:
        e2e._type(page, "Add export")
        e2e._press(page, "Enter", 13)
        page.wait_for("!$('questions').hidden && view.state.busy")
        assert page.eval("document.querySelector('.question-body').hidden")
        page.eval("document.querySelector('.question-toggle').click()")
        assert page.eval("document.querySelector('.question-label').innerText") == "Still working. Answer when you can."
        assert page.eval("$('questions').scrollWidth === $('questions').clientWidth")
        page.eval("document.querySelector('.answer-choice').click()")
        finish.after_edit(page)
        assert page.eval("document.querySelector('.question-label').innerText") == "Answer to continue from here."
        page.eval("document.querySelector('.question-actions .quiet').click()")
        page.wait_for("$('questions').hidden && document.body.innerText.includes('Done.')")
        assert not page.exceptions
    finally:
        finish.release.set()
        httpd.shutdown()
        httpd.server_close()
        srv.close()


def test_sidebar_badges_a_conversation_that_waits_for_answers(tmp_path, isolated_home, chrome_page):
    one = [{"title": "Format?", "options": ["CSV", "JSON"]}]
    two = one + [{"title": "File name?"}]
    first, second = Finish(), Finish()
    srv = FakeResponses([[call("request_user_input", 1, questions=one)], first,
                         [call("request_user_input", 2, questions=two)], second,
                         [call("request_user_input", 3, questions=one)], [say("Hello.")]])
    page = chrome_page
    httpd = e2e._serve_page(tmp_path, srv, page)
    badges = "[...document.querySelectorAll('#sessions .row .asks')].map((b) => [b.innerText.trim(), b.title])"
    try:
        for finish in (first, second, None):
            e2e._type(page, "Add export")
            e2e._press(page, "Enter", 13)
            if finish:
                page.wait_for("view.state?.busy && !$('questions').hidden")
                page.eval("document.querySelector('.answer-choice').click()")
                finish.after_edit(page)
                assert page.eval("!$('questions').hidden")
            else:
                page.wait_for("view.state && !view.state.busy && document.body.innerText.includes('Hello.')")
                assert page.eval("$('questions').hidden")
            page.eval("document.getElementById('new').click()")
            page.wait_for("view.session === null")
        page.wait_for(f"{badges}.length === 2")
        assert sorted(page.eval(badges)) == [["2 to answer", "2 questions for you"],
                                             ["To answer", "1 question for you"]]
        assert "?" not in page.eval("document.getElementById('sessions').innerText")
        # the open conversation shows its questions itself: its row goes back to its time
        page.eval("document.querySelector('#sessions .row .asks').closest('.row').click()")
        page.wait_for(f"!$('questions').hidden && {badges}.length === 1 && "
                      "!document.querySelector('#sessions .row.current .asks')")
        page.eval("document.getElementById('new').click()")
        page.wait_for(f"view.session === null && {badges}.length === 2")
        page.eval("freehandLanguage('zh')")
        page.wait_for(f"{badges}.map((b) => b.join(' / ')).sort().join(' | ') === "
                      "'2 个待回答 / 2 个问题等你回答 | 待回答 / 1 个问题等你回答'")
        assert not page.exceptions
    finally:
        first.release.set()
        second.release.set()
        httpd.shutdown()
        httpd.server_close()
        srv.close()


def test_new_wait_does_not_move_the_draft_and_each_group_sends_separately(tmp_path, isolated_home, chrome_page):
    first = [{"title": "Format?", "options": ["CSV", "JSON"]}, {"title": "Name?"}]
    extra = [{"title": "Run tests?", "options": ["Yes", "No"]}]
    finish = Finish()
    srv = FakeResponses([[call("request_user_input", 1, questions=first)], finish,
                         [call("request_user_input", 2, questions=extra, append=True, wait=True)], [say("Done.")]])
    page = chrome_page
    httpd = e2e._serve_page(tmp_path, srv, page)
    try:
        e2e._type(page, "Add export")
        e2e._press(page, "Enter", 13)
        page.wait_for("view.state && view.state.busy && !$('questions').hidden")
        ctl = httpd.RequestHandlerClass.hub.controller(page.eval("view.session"))
        page.eval("document.querySelector('.answer-choice').click()")
        page.eval("document.querySelector('.question-actions .btn').click()")
        page.eval("document.querySelector('.question-body:not([hidden]) .custom-answer').focus()")
        page.call("Input.insertText", {"text": "draft.csv"})
        finish.after_edit(page)
        ctl.send("Check the tests too")
        page.wait_for("view.state.questions.length === 2")
        assert page.eval("document.querySelectorAll('.question-card').length") == 1
        assert page.eval("document.activeElement.value") == "draft.csv"
        assert page.eval("document.querySelector('.question-title').innerText") == "Name?"
        assert page.eval("document.querySelector('.question-pager span').innerText") == "2 / 3"
        assert page.eval("document.querySelector('.question-label').innerText") == (
            "Questions 1–2 · Waiting for your answer (3 / 3)"
        )
        assert page.eval("document.querySelector('.question-actions .quiet').innerText") == "Skip group"
        assert page.eval("document.querySelector('.question-actions .btn').innerText") == "Send group"
        page.eval("document.querySelector('.question-pager button:last-child').click()")
        assert page.eval("document.querySelector('.question-title').innerText") == "Run tests?"
        assert page.eval("document.querySelector('.question-label').innerText") == "Waiting for your answer."
        page.eval("document.querySelector('.question-body:not([hidden]) .answer-choice').click()")
        page.eval("document.querySelector('.question-pager button').click()")
        assert page.eval("document.querySelector('.question-body:not([hidden]) .custom-answer').value") == "draft.csv"
        page.eval("document.querySelector('.question-actions .btn').click()")
        page.wait_for("view.state.questions.length === 1 && document.querySelector('.question-title').innerText "
                      "=== 'Run tests?'")
        assert page.eval("document.querySelector('.answer-choice input').checked")
        assert len(srv.requests) == 3 and ctl.busy
        page.eval("document.querySelector('.question-actions .quiet').click()")
        page.wait_for("$('questions').hidden && document.body.innerText.includes('Done.')")
        sent = str(srv.requests[-1]["input"])
        assert sent.count("draft.csv") == 1 and "skipped" in sent
        assert not page.exceptions
    finally:
        finish.release.set()
        httpd.shutdown()
        httpd.server_close()
        srv.close()


def test_phone_promotes_the_same_group_and_skips_only_that_group(tmp_path, isolated_home, chrome_page):
    page = chrome_page
    page.set_viewport(360, 740)
    first = [{"title": "Name?"}, {"title": "Details?"}]
    extra = [{"title": "Next", "options": ["Skip", "Send answer"]}]
    finish = Finish()
    srv = FakeResponses([[call("request_user_input", 1, questions=first)], finish])
    httpd = e2e._serve_page(tmp_path, srv, page)
    try:
        page.eval("freehandLanguage('zh')")
        e2e._type(page, "Setup")
        e2e._press(page, "Enter", 13)
        page.wait_for("view.state && view.state.busy && !$('questions').hidden")
        ctl = httpd.RequestHandlerClass.hub.controller(page.eval("view.session"))
        key = ctl.state()["questions"][0]["id"]
        page.eval("document.querySelector('.question-toggle').click()")
        page.eval("document.querySelector('.custom-answer').focus()")
        page.call("Input.insertText", {"text": "Unsent"})
        finish.after_edit(page)
        after_skip = Finish("Skipped group.")
        srv.script.extend([[call("request_user_input", 2, questions=first + extra, wait=True)],
                           [call("request_user_input", 3, questions=extra, append=True)],
                           [call("request_user_input", 4, request_id=key, wait=True)], after_skip,
                           [say("Finished.")]])
        ctl.send("Please wait")
        page.wait_for("document.querySelector('.question-label').innerText === '等待回答第 1–2 题'")
        page.wait_for("document.querySelector('.turn.live > summary > .shimmer')?.innerText === '等待你的回答'")
        assert page.eval("document.activeElement.value") == "Unsent"
        assert page.eval("document.querySelectorAll('.question-card').length") == 1
        assert page.eval("document.querySelectorAll('.question-body:not([hidden])').length") == 1
        assert page.eval("document.querySelector('.question-pager span').innerText") == "1 / 3"
        assert page.eval("$('questions').scrollWidth === $('questions').clientWidth")
        assert page.eval("document.querySelector('.question-actions .quiet').innerText") == "跳过本组"
        page.eval("document.querySelector('.question-actions .quiet').click()")
        page.wait_for("view.state.questions.length === 1 && view.state.busy")
        assert page.eval("document.querySelector('.question-title').innerText") == "Next"
        page.wait_for("document.querySelector('.question-label').innerText === '任务仍在进行，随时可以回答。'")
        assert page.eval("document.querySelector('.answer-text').innerText") == "Skip"
        assert page.eval("document.querySelector('.question-pager').hidden")
        assert "Unsent" not in str(srv.requests[-1]["input"])
        page.eval("document.querySelector('.answer-choice').click()")
        after_skip.after_edit(page)
        page.eval("document.querySelector('.question-actions .btn').click()")
        page.wait_for("$('questions').hidden && document.body.innerText.includes('Finished.')")
        assert "Reply to " in str(srv.requests[-1]["input"])
        assert not page.exceptions
    finally:
        finish.release.set()
        httpd.shutdown()
        httpd.server_close()
        srv.close()


def test_expiry_preserves_the_page_and_selection_in_another_window(tmp_path, isolated_home, chrome_page,
                                                                    chrome_binary):
    page = chrome_page
    finish = Finish()
    details = [{"title": "Format?", "options": ["CSV", "JSON"]}, {"title": "File name?"}]
    srv = FakeResponses([[call("request_user_input", 1, questions=[{"title": "Extra?"}])],
                         [call("request_user_input", 2, questions=details, append=True)], finish, [say("Saved.")]])
    httpd = e2e._serve_page(tmp_path, srv, page)
    hub = httpd.RequestHandlerClass.hub
    other = e2e.CDPPage(chrome_binary)
    try:
        other.navigate(e2e.server.address(httpd, hub))
        other.wait_for("Boolean(view.overview?.version)")
        e2e._type(page, "Export")
        e2e._press(page, "Enter", 13)
        ready = "view.state?.questions?.length === 2"
        page.wait_for(ready)
        sid = page.eval("view.session")
        other.eval(f"openSession('{sid}')")
        other.wait_for(ready)
        for window in (other, page):
            window.eval("document.querySelector('.question-pager button:last-child').click()")
            window.eval("document.querySelector('.question-pager button:last-child').click()")
            assert window.eval("document.querySelector('.question-label').innerText") == (
                "Questions 2–3 · Still working. Answer when you can."
            )
            window.eval("document.querySelector('.question-body:not([hidden]) .custom-answer').focus()")
            window.call("Input.insertText", {"text": "local.csv" if window is other else "temporary"})
        # The second window's draft must win even if the empty window replies first.
        other.eval("""document.activeElement.setSelectionRange(1, 4);
            const sendReport = window.fetch;
            window.fetch = async (url, opts) => {
              if (String(url).endsWith('/question-draft')) {
                window.report = JSON.parse(opts.body);
                await new Promise((resolve) => setTimeout(resolve, 160));
              }
              return sendReport(url, opts);
            }""")
        page.eval("document.activeElement.select()")
        e2e._press(page, "Backspace", 8)
        finish.after_edit(other)
        for window in (other, page):
            window.wait_for("!view.state.busy && view.state.questions.length === 1")
            assert window.eval("document.querySelector('.question-pager span').innerText") == "2 / 2"
            assert window.eval("document.querySelector('.question-title').innerText") == "File name?"
            assert not window.exceptions
        assert other.eval("[document.activeElement.value, document.activeElement.selectionStart, "
                          "document.activeElement.selectionEnd]") == ["local.csv", 1, 4]
        assert page.eval("document.activeElement.value") == ""
        ctl = hub.controller(sid)
        report = other.eval("window.report")
        assert set(report) == {"check", "ids"} and report["ids"] == [ctl.questions.snapshot()[0]["id"]]
        assert not any(e["type"] == "question_drafts" for e in ctl.buffer)
        assert hub.row(session.info(ctl.dir))["question_count"] == 2
        assert "local.csv" not in str(ctl.state()) and "local.csv" not in str(srv.requests)
        assert len(srv.requests) == 3
        other.eval("document.querySelector('.question-pager button').click()")
        other.eval("document.querySelector('.answer-choice').click()")
        other.eval("document.querySelector('.question-actions .btn').click()")
        other.eval("document.querySelector('.question-actions .btn').click()")
        for window in (other, page):
            window.wait_for("$('questions').hidden && document.body.innerText.includes('Saved.')")
        assert str(srv.requests[-1]["input"]).count("local.csv") == 1
    finally:
        finish.release.set()
        other.close()
        httpd.shutdown()
        httpd.server_close()
        srv.close()
