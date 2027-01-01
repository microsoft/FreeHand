"""Native questions are a capability of the front end, not of the provider."""
import json
import re
import threading
import time

import pytest

from fakes import FakeResponses, call, say
from prompt_toolkit.data_structures import Point
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType

from freehand import control, questions, session, tui
from repl_driver import Driver, wait_until


QUESTIONS = [{"title": "Export format?", "options": ["CSV", "JSON"]}, {"title": "File name?"}]


@pytest.fixture(autouse=True)
def skip_file_checkpoints(monkeypatch):
    # The five-second waits test question delivery, not how fast Git can snapshot the workspace.
    monkeypatch.setattr(control.Snapshots, "checkpoint", lambda self, label: None)


def ask(**kwargs):
    return call("request_user_input", 1, questions=QUESTIONS, **kwargs)


def start(tmp_path, srv, *, drafted=False):
    session.save_setting("api_base", srv.url)
    ctl = control.Controller(session.create(tmp_path, interactive=True), tmp_path, user_input=True)
    if drafted:
        def edit(event):
            if event.get("request") and event["type"] == "tool_end":
                ctl.questions.draft(event["request"], True)
        ctl.listeners.append(edit)
    ctl.send("Add export")
    return ctl


def tool_results(body):
    return [json.loads(i["output"]) for i in body["input"] if i.get("type") == "function_call_output"]


def result(srv):
    return tool_results(srv.requests[1])[0]


def wait_for_first(body):
    results = tool_results(body)
    return [call("request_user_input", len(results) + 1, wait=True, request_id=results[0]["request_id"])]


def test_async_question_does_not_block_and_late_answer_is_a_new_message(tmp_path, isolated_home):
    srv = FakeResponses([[ask()], [say("Exporter ready.")], [say("Using CSV.")]])
    try:
        ctl = start(tmp_path, srv, drafted=True)
        ctl.worker.join(5)
        assert not ctl.busy
        assert [t["name"] for t in srv.requests[0]["tools"]] == ["bash", "request_user_input"]
        assert "expire" in srv.requests[0]["tools"][1]["description"]
        request, = ctl.state()["questions"]
        assert result(srv) == {"status": "pending", "request_id": request["id"]}
        # the page keeps what was asked under this id, for the reply that will name it
        ended = next(e for e in ctl.buffer if e["type"] == "tool_end")
        drawn = next(e for e in control.history(ctl.dir) if e["type"] == "tool")
        assert ended["request"] == drawn["request"] == request["id"]
        ctl.answer(request["id"], ["CSV", "report.csv"])
        ctl.worker.join(5)
        assert ctl.state()["questions"] == []
        last = srv.requests[2]["input"][-1]
        assert last["role"] == "user" and "report.csv" in str(last) and request["id"] in str(last)
        with pytest.raises(control.ControlError):
            ctl.answer(request["id"], ["JSON", "report.json"])
        assert len(srv.requests) == 3
    finally:
        srv.close()


def test_an_answer_taken_back_before_the_model_reads_it_opens_its_question_again(tmp_path, isolated_home):
    srv = FakeResponses([[ask()], [say("Exporter ready.")]])
    try:
        ctl = start(tmp_path, srv, drafted=True)
        ctl.worker.join(5)
        request, = ctl.state()["questions"]
        ctl.busy = True                                   # the model works: the reply waits for its next step
        ctl.answer(request["id"], ["CSV", " report.csv "])
        reply, = ctl.state()["queued"]
        assert reply.startswith(f"Reply to {request['id']}:") and ctl.state()["questions"] == []
        ctl.unqueue(reply)
        state = next(e for e in reversed(ctl.buffer) if e["type"] == "unqueued")["state"]
        assert state["queued"] == [] and state["questions"] == [{**request, "draft": ["CSV", "report.csv"]}]
        ctl.answer(request["id"], ["JSON", "report.json"])            # answered again, under the same id
        assert ctl.state()["queued"] == [f"Reply to {request['id']}:\nExport format?\nJSON\nFile name?\nreport.json"]
        ctl.unqueue(ctl.state()["queued"][0])
        ctl.answer(request["id"], None)                               # a skip taken back holds no answer
        ctl.unqueue(ctl.state()["queued"][0])
        assert ctl.state()["questions"] == [{**request, "draft": None}]
        ctl.send("Also add tests")
        ctl.unqueue("Also add tests")                                 # a message is still only taken back
        assert ctl.state()["questions"] == [{**request, "draft": None}] and len(srv.requests) == 2
    finally:
        ctl.busy = False
        srv.close()


def test_sync_question_waits_for_valid_answer_not_a_queued_message(tmp_path, isolated_home):
    srv = FakeResponses([[ask(wait=True)], [say("Done.")]])
    try:
        ctl = start(tmp_path, srv)
        wait_until(lambda: ctl.state()["questions"])
        request, = ctl.state()["questions"]
        ctl.send("Also add tests")
        with pytest.raises(control.ControlError):
            ctl.answer(request["id"], ["JSON"])
        assert len(srv.requests) == 1
        answered_at = time.time()
        ctl.answer(request["id"], ["JSON", "demo.json"])
        ctl.worker.join(5)
        assert result(srv)["answers"] == [{"question": "Export format?", "answer": "JSON"},
                                          {"question": "File name?", "answer": "demo.json"}]
        assert "Also add tests" in str(srv.requests[1]["input"])
        assert not ctl.busy and not ctl.state()["questions"]
        # the page lays the pairs out itself, live and when the conversation is opened again
        pairs = [{"question": "Export format?", "answer": "JSON"}, {"question": "File name?", "answer": "demo.json"}]
        ended = next(e for e in ctl.buffer if e["type"] == "tool_end")
        assert (ended["status"], ended["answers"]) == ("Answered", pairs)
        drawn = next(e for e in control.history(ctl.dir) if e["type"] == "tool")
        assert (drawn["status"], drawn["answers"]) == ("Answered", pairs)
        assert ended["request"] == drawn["request"] == ""       # answered in place: no later reply to match
        assert 0 < drawn["asked_at"] <= answered_at              # so the wait is not counted as the model's work
    finally:
        srv.close()


def test_terminal_question_opens_by_itself_once_typing_pauses_and_keeps_the_draft(tmp_path, isolated_home,
                                                                                    monkeypatch):
    monkeypatch.setattr(tui, "TYPING_PAUSE", 0.5)
    release = threading.Event()

    def asks(body):
        release.wait(10)
        return [ask(wait=True)]

    srv = FakeResponses([asks, [say("Saved.")]])
    try:
        session.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        prompt, typed = drv.app.prompt, "my draft"
        drv.send("Add export\r")
        wait_until(lambda: len(srv.requests) == 1, timeout=5)
        drv.send(typed)
        wait_until(lambda: prompt.buffer.text == typed)
        release.set()
        for ch in " grows":                                # the question arrives while keys go to the draft
            drv.send(ch)
            typed += ch
            time.sleep(0.1)
            assert prompt.question is None                 # and does not take them
        wait_until(lambda: drv.app.questions.snapshot(), timeout=5)
        wait_until(lambda: prompt.question, timeout=5)     # a pause, and it is open with nothing pressed
        assert prompt.buffer.text == typed and prompt.app.layout.has_focus(prompt.card)
        drv.send("\rreport.csv\r")                         # Enter takes the first choice, highlighted from the start
        reviewing(drv)
        drv.send("\r")
        drv.wait_idle(5)
        assert prompt.buffer.text == typed
        assert result(srv)["answers"] == [{"question": "Export format?", "answer": "CSV"},
                                          {"question": "File name?", "answer": "report.csv"}]
        drv.send("\x03")
        drv.quit()
    finally:
        srv.close()


def test_terminal_card_lists_the_choices_once_it_is_left(tmp_path, isolated_home, monkeypatch):
    many = [{"title": "Which target?", "options": ["one", "two", "three", "four", "five", "six"]}]
    srv = FakeResponses([[call("request_user_input", 1, questions=many, wait=True)], [say("Saved.")]])
    try:
        session.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        drv.send("Add export\r")
        wait_until(lambda: drv.app.questions.snapshot(), timeout=5)
        prompt = drv.app.prompt
        left(drv)
        drv.send("my draft")
        wait_until(lambda: prompt.buffer.text == "my draft")
        numbered = [f"{n}. {text}" for n, text in enumerate(many[0]["options"], 1)]
        assert rows(prompt) == ["◆ Question", "Which target?", *numbered, "7. Type something else",
                                "F2 to answer · or click a choice"]
        assert "❯" not in plain(prompt._question_text())    # nothing is highlighted while the keys go to the draft
        assert prompt.question is None and prompt.app.layout.has_focus(prompt.buffer)

        monkeypatch.setattr(tui, "_rows", lambda app: 20)   # a short window lists the first few, and says so
        assert rows(prompt) == ["◆ Question", "Which target?", *numbered[:3], "+3 more", "7. Type something else",
                                "F2 to answer · or click a choice"]
        monkeypatch.setattr(tui, "_rows", lambda app: 12)   # and one too short for that keeps to the question
        assert rows(prompt) == ["◆ Question", "Which target?", "F2 to answer"]

        drv.send("\x1bOQ")
        wait_until(lambda: prompt.question, timeout=3)
        assert rows(prompt) == ["◆ Question", "Which target?", "❯ 1. one", *numbered[1:]]   # open: all of them
        assert "╰─ enter select · ↑↓ move · esc skip all ─" in plain(prompt._question_foot())
        drv.send("\r")                                      # one question has no page to confirm on
        drv.wait_idle(5)
        assert result(srv)["answers"] == [{"question": "Which target?", "answer": "one"}]
        assert prompt.buffer.text == "my draft"
        drv.send("\x03")
        drv.quit()
    finally:
        srv.close()


def test_terminal_highlight_is_not_an_answer_until_enter_or_its_number(tmp_path, isolated_home):
    srv = FakeResponses([[ask(wait=True)], [say("Saved.")]])
    try:
        drv = answering(tmp_path, srv)
        prompt, request = drv.app.prompt, drv.app.questions.snapshot()[0]
        assert rows(prompt) == ["◆ Question 1 of 2 ● ○", "Export format?", "❯ 1. CSV", "2. JSON"]
        drv.send("\x1b[B")
        shown(drv, 0, "", row=1)
        assert not drv.app.questions.snapshot()[0].get("draft")     # moving the highlight leaves the request untouched
        drv.send("\r")
        shown(drv, 1, "")
        assert prompt.answers == ["JSON", ""] and drv.app.questions.snapshot()[0]["id"] == request["id"]
        assert rows(prompt) == ["◆ Question 2 of 2 ✔ ●", "File name?"]
        drv.send("\x1b[D")
        shown(drv, 0, "JSON", row=1)                       # the answer is ticked, and under the highlight
        drv.send("\x1b[A")
        shown(drv, 0, "JSON", row=0)                       # the highlight moves on; the answer stays until Enter
        assert rows(prompt)[2:] == ["❯ 1. CSV", "2. JSON ✔"]
        drv.send("x")                                      # a letter on the list is not an answer
        time.sleep(0.2)
        assert prompt.answers == ["JSON", ""] and not prompt.answer.text
        drv.send("\x1b[A")                                 # Up from the first choice: the row to type on
        shown(drv, 0, "JSON", row=2)
        assert prompt.app.layout.has_focus(prompt.answer)
        assert "enter confirm" in plain(prompt._question_foot())
        drv.send("custom")                                 # typing there is an answer of its own
        shown(drv, 0, "custom", row=2)
        drv.send("\x7f" * len("custom"))
        shown(drv, 0, "", row=2)
        drv.send("\r")                                     # and nothing typed is not one
        time.sleep(0.2)
        assert prompt.at == 0 and "Type an answer" in prompt.flash_text
        drv.send("\x1b[B")                                 # Down from it: the first choice again
        shown(drv, 0, "", row=0)
        assert prompt.app.layout.has_focus(prompt.card)
        drv.send("9")                                      # a number no choice has
        time.sleep(0.2)
        assert prompt.at == 0 and prompt.answers == ["", ""]
        drv.send("2")                                      # the number of a choice is that choice
        shown(drv, 1, "")
        assert prompt.answers == ["JSON", ""]
        drv.send("report.csv\r")
        reviewing(drv)
        assert rows(prompt) == ["◆ Review your answers ✔ ✔", "Export format?", "→ JSON", "File name?",
                                "→ report.csv", "❯ Submit answers", "Cancel"]
        assert len(srv.requests) == 1                      # nothing is sent before this page
        drv.send("\r")
        drv.wait_idle(5)
        assert result(srv)["answers"] == [{"question": "Export format?", "answer": "JSON"},
                                          {"question": "File name?", "answer": "report.csv"}]
        drv.quit()
    finally:
        srv.close()


def test_terminal_questions_can_be_answered_with_the_mouse(tmp_path, isolated_home):
    srv = FakeResponses([[ask(wait=True)], [say("Saved.")]])
    try:
        session.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        drv.send("Add export\r")
        prompt = drv.app.prompt
        left(drv)
        drv.send("my draft")
        wait_until(lambda: prompt.buffer.text == "my draft")
        click(drv, "JSON", MouseEventType.MOUSE_DOWN)      # as elsewhere, the release is what counts
        assert prompt.question is None and prompt.answers == ["", ""]
        click(drv, "JSON")                                 # one click on a choice is the answer, from the draft too
        shown(drv, 1, "")
        assert prompt.answers == ["JSON", ""] and prompt.app.layout.has_focus(prompt.answer)
        click(drv, "✔ ")                                   # the marks in the frame move between the questions
        assert prompt.at == 0 and prompt.focus[0] == 1
        click(drv, "CSV")                                  # and another click changes the answer
        shown(drv, 1, "")
        assert prompt.answers == ["CSV", ""]
        drv.send("\x1bOQ")
        wait_until(lambda: prompt.question is None and prompt.app.layout.has_focus(prompt.buffer))
        time.sleep(0.3)
        assert prompt.question is None                     # a card that was left stays shut
        click(drv, "F2 to answer")                         # a click on it is the way in
        shown(drv, 1, "")
        drv.send("report.csv")
        shown(drv, 1, "report.csv")
        click(drv, "enter")
        reviewing(drv)
        click(drv, "Cancel", MouseEventType.MOUSE_DOWN)
        assert prompt.question
        click(drv, "Submit answers")
        drv.wait_idle(5)
        assert result(srv)["answers"] == [{"question": "Export format?", "answer": "CSV"},
                                          {"question": "File name?", "answer": "report.csv"}]
        assert prompt.buffer.text == "my draft"

        drv.send("\x15")                                   # Ctrl-D quits on an empty input only
        wait_until(lambda: not prompt.buffer.text, timeout=3)
        drv.quit()
    finally:
        srv.close()


def test_terminal_one_click_sends_the_answer_to_a_single_question(tmp_path, isolated_home):
    one = [{"title": "Overwrite the file?", "options": ["Yes", "No"]}]
    srv = FakeResponses([[call("request_user_input", 1, questions=one, wait=True)], [say("Saved.")]])
    try:
        drv = answering(tmp_path, srv)
        click(drv, "No")
        drv.wait_idle(5)
        assert result(srv)["answers"] == [{"question": "Overwrite the file?", "answer": "No"}]
        drv.quit()
    finally:
        srv.close()


@pytest.mark.parametrize("how", ["esc key", "esc hint", "f3", "cancel row", "cancel number"])
def test_terminal_declines_the_whole_request(tmp_path, isolated_home, how):
    srv = FakeResponses([[ask(wait=True)], [say("Left as it is.")]])
    try:
        drv = answering(tmp_path, srv)
        prompt = drv.app.prompt
        drv.send("\r")                                     # an answer given so far goes with the rest
        shown(drv, 1, "")
        if how == "esc key":
            drv.send("\x1b")
        elif how == "esc hint":
            click(drv, "esc")
        elif how == "f3":
            drv.send("\x1bOR")
        else:
            drv.send("\t")
            reviewing(drv)
            assert rows(prompt)[0] == "◆ Review your answers ✔ ○" and "→ not answered yet" in rows(prompt)
            drv.send("\x1b[B\r" if how == "cancel row" else "2")
        drv.wait_idle(5)
        assert result(srv)["status"] == "skipped" and prompt.question is None
        assert prompt.app.layout.has_focus(prompt.buffer)
        drv.quit()
    finally:
        srv.close()


@pytest.mark.parametrize("name, keys, label", [("F4", "\x1bOS", "F4"), ("ctrl+y", "\x19", "Ctrl-Y")])
def test_terminal_answer_key_can_be_changed(tmp_path, isolated_home, name, keys, label):
    srv = FakeResponses([[ask(wait=True)], [say("Saved.")]])
    try:
        session.save_setting("api_base", srv.url)
        session.save_setting("keys", {"answer": name})
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        drv.send("Add export\r")
        prompt = drv.app.prompt
        wait_until(lambda: prompt.question, timeout=5)
        drv.send("\x1bOQ")                                 # F2 is no longer the key
        time.sleep(0.3)
        assert prompt.question
        left(drv, keys)                                    # the chosen one goes back to the draft
        assert f"{label} to answer" in plain(prompt._question_text())
        drv.send("\x1bOQ")
        time.sleep(0.3)
        assert prompt.question is None
        drv.send(keys)                                     # and opens the dialog again
        wait_until(lambda: prompt.question, timeout=3)
        drv.send("\rreport.csv\r")
        reviewing(drv)
        drv.send("\r")
        drv.wait_idle(5)
        assert result(srv)["answers"][0]["answer"] == "CSV"
        drv.quit()
    finally:
        srv.close()


def test_terminal_answer_key_is_f2_when_the_setting_names_a_key_the_input_needs(tmp_path, isolated_home):
    assert tui.parse_key("F4") == ("f4",) and tui.parse_key(" Ctrl+Y ") == tui.parse_key("c-y") == ("c-y",)
    for name in ("enter", "f3", "f0", "f25", "ctrl-m", "ctrl-c", "ctrl-d", "a", "ctrl-shift-a", "", None, 4):
        assert tui.parse_key(name) is None, name
    srv = FakeResponses([[ask(wait=True)], [say("Saved.")]])
    try:
        session.save_setting("api_base", srv.url)
        session.save_setting("keys", {"answer": "enter"})
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        prompt = drv.app.prompt
        assert prompt.answer_key == ("f2",) and "F2 answers" in prompt.flash_text
        drv.send("Add export\r")
        left(drv)
        drv.send("\x1bOQ\rreport.csv\r")
        reviewing(drv)
        drv.send("\r")
        drv.wait_idle(5)
        assert result(srv)["answers"][0]["answer"] == "CSV"
        drv.quit()
    finally:
        srv.close()


def answering(tmp_path, srv):
    """The terminal interface with the two questions open in its dialog, as they are once they arrive."""
    session.save_setting("api_base", srv.url)
    drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
    drv.send("Add export\r")
    wait_until(lambda: drv.app.prompt.question, timeout=5)
    return drv


def left(drv, keys="\x1bOQ"):
    """The answer key on the request that came up: back in the draft, with the card above it and the same key, or a
    click, the way in."""
    prompt = drv.app.prompt
    wait_until(lambda: prompt.question, timeout=5)
    drv.send(keys)
    wait_until(lambda: prompt.question is None and prompt.app.layout.has_focus(prompt.buffer), timeout=3)


def shown(drv, index, text, row=None):
    """Question *index* is in view and answered with *text*, which is on the row to type on unless it is a choice.
    *row* is the highlighted row: a choice, or the one to type on after them."""
    prompt = drv.app.prompt
    typed = "" if text in QUESTIONS[index].get("options", []) else text
    wait_until(lambda: prompt.question and prompt.at == index and prompt.answers[index] == text
               and prompt.answer.text == typed and row in (None, prompt.focus[index]), timeout=3,
               what=f"question {index + 1} holding {text!r}, highlighted row {row}")


def reviewing(drv):
    """The page after the last question, which lists the answers and sends them."""
    prompt = drv.app.prompt
    wait_until(lambda: prompt.question and prompt.at == len(prompt.answers), timeout=3, what="the page that submits")


def plain(frags):
    return "".join(frag[1] for frag in frags)


def rows(prompt):
    """The dialog as the lines it draws, without its frame and the space around them."""
    lines = [" ".join(line.strip("╭╮╰╯│─ ").replace("─", " ").split()) for line in
             plain(prompt._question_text()).splitlines()]
    return [line for line in lines if line]


def click(drv, label, kind=MouseEventType.MOUSE_UP):
    """Release the left button on the part of the dialog that reads *label*, on the interface's own thread."""
    prompt = drv.app.prompt
    parts = prompt._question_text() + prompt._question_foot()
    handler = next(frag[2] for frag in parts if len(frag) == 3 and label in frag[1])
    done = threading.Event()
    event = MouseEvent(Point(0, 0), kind, MouseButton.LEFT, frozenset())
    prompt.app.loop.call_soon_threadsafe(lambda: (handler(event), prompt.app.invalidate(), done.set()))
    assert done.wait(3)


def test_terminal_arrows_and_tab_move_between_questions_and_keep_each_answer(tmp_path, isolated_home):
    srv = FakeResponses([[ask(wait=True)], [say("Saved.")]])
    try:
        drv = answering(tmp_path, srv)
        prompt = drv.app.prompt
        shown(drv, 0, "", row=0)                           # the first choice is highlighted, and not yet an answer
        drv.send("\x1b[B")                                 # Down moves the highlight
        shown(drv, 0, "", row=1)
        drv.send("\x1b[C")                                 # Right: a highlight is not text to move in
        shown(drv, 1, "")
        drv.send("report.csv")
        shown(drv, 1, "report.csv")
        drv.send("\x1b[D")                                 # Left moves in what was typed first
        wait_until(lambda: prompt.answer.cursor_position == len("report.cs"), timeout=3)
        assert prompt.at == 1
        drv.send("\x1b[Z")                                 # Shift+Tab always goes back
        shown(drv, 0, "", row=1)                           # to the highlight where it was left
        drv.send("\t")
        shown(drv, 1, "report.csv")
        drv.send("\x1b[H\x1b[D")                           # at the start of the text, Left has nowhere else to go
        shown(drv, 0, "", row=1)
        drv.send("\t\t")                                   # the page that submits comes after the last question
        reviewing(drv)
        drv.send("\t\x1b[C")                               # and nothing comes after it
        time.sleep(0.2)
        assert prompt.at == 2 and prompt.submit_row == 0
        drv.send("\x1b[A")                                 # its two rows go round as the choices do
        wait_until(lambda: prompt.submit_row == 1, timeout=3)
        drv.send("\x1b[D")                                 # Left goes back from it too
        shown(drv, 1, "report.csv")
        drv.send("\x1b[Z")
        shown(drv, 0, "", row=1)
        assert len(srv.requests) == 1
        drv.send("\r")                                     # Enter answers with the highlight and goes on
        shown(drv, 1, "report.csv")
        drv.send("\r")
        reviewing(drv)
        assert prompt.submit_row == 0                      # the page starts on Submit each time
        drv.send("1")                                      # by its number, as a choice
        drv.wait_idle(5)
        assert result(srv)["answers"] == [{"question": "Export format?", "answer": "JSON"},
                                          {"question": "File name?", "answer": "report.csv"}]
        drv.quit()
    finally:
        srv.close()


def test_terminal_submit_goes_to_the_unanswered_question_and_leaving_keeps_what_was_typed(tmp_path, isolated_home):
    srv = FakeResponses([[ask(wait=True)], [say("Saved.")]])
    try:
        drv = answering(tmp_path, srv)
        prompt = drv.app.prompt
        drv.send("\x1b[C")
        shown(drv, 1, "")
        drv.send("demo.json")
        shown(drv, 1, "demo.json")
        drv.send("\x1bOQ")                                 # the answer key goes back to the message
        wait_until(lambda: prompt.question is None, timeout=3)
        time.sleep(0.3)
        assert prompt.question is None                     # it was left: it does not come up again by itself
        assert "2. demo.json ✔" not in rows(prompt) and "demo.json ✔" in rows(prompt)   # and shows what it holds
        drv.send("\x1bOQ")
        shown(drv, 1, "demo.json")                         # the same key comes back to the question and its answer
        drv.send("\r")
        reviewing(drv)
        drv.send("\r")                                     # Submit, with the first one unanswered
        shown(drv, 0, "", row=0)                           # goes to it
        assert "Answer every question first" in prompt.flash_text and len(srv.requests) == 1
        drv.send("\r")
        shown(drv, 1, "demo.json")
        drv.send("\r")
        reviewing(drv)
        drv.send("\r")
        drv.wait_idle(5)
        assert result(srv)["answers"] == [{"question": "Export format?", "answer": "CSV"},
                                          {"question": "File name?", "answer": "demo.json"}]
        drv.quit()
    finally:
        srv.close()


def test_terminal_thread_shows_each_answer_under_its_question_and_worked_for_leaves_the_wait_out(
        tmp_path, isolated_home):
    srv = FakeResponses([[ask(wait=True)], [say("Saved.")]])
    try:
        began = time.time()
        drv = answering(tmp_path, srv)
        time.sleep(2)                                      # the person thinks; the model does nothing meanwhile
        drv.send("\rdemo.json\r")
        reviewing(drv)
        drv.send("\r")
        drv.wait_idle(5)
        total, out = time.time() - began, drv.out
        assert "Asked 2 questions" in out and "Export format? →" not in out
        assert re.search(r"Export format\?\s*\n.*› CSV\s*\n.*File name\?\s*\n.*› demo\.json", out)
        minutes, seconds = re.search(r"Worked for (?:(\d+)m )?(\d+)s", out).groups()
        assert drv.app.renderer.waited >= 2
        assert int(minutes or 0) * 60 + int(seconds) <= total - drv.app.renderer.waited + 1
        directory = drv.app.dir
        drv.quit()
        again = Driver(directory, tmp_path)                # the same exchange when the session is opened again
        assert re.search(r"Asked 2 questions\s*\n.*Export format\?\s*\n.*› CSV", again.out)
        again.quit()
    finally:
        srv.close()


def drafted_terminal(tmp_path, *steps):
    """Pick a format, leave the panel and let the model finish before sending the answer."""
    release = threading.Event()

    def finish(body):
        release.wait(10)
        return [say("A draft is ready.")]

    srv = FakeResponses([[ask()], finish, *steps])
    try:
        drv = answering(tmp_path, srv)
        drv.send("\r")
        shown(drv, 1, "")
        drv.send("\x1bOQ")
        wait_until(lambda: drv.app.prompt.question is None)
        release.set()
        drv.wait_idle(5)
        return drv, srv
    except Exception:
        release.set()
        srv.close()
        raise


def test_terminal_shows_a_late_answer_as_the_persons_reply_and_a_skip_with_its_question(tmp_path, isolated_home):
    drv, srv = drafted_terminal(tmp_path, [say("Updated.")], [ask(wait=True)], [say("Left as it is.")])
    try:
        request, = drv.app.questions.snapshot()
        assert re.search(r"Asked 2 questions\s*\n.*Export format\?\s*\n.*File name\?", drv.out)
        started = drv.app.turns_started
        drv.send("\x1bOQ")
        shown(drv, 1, "")                                  # back on the question that is left
        drv.send("late.csv\r")
        reviewing(drv)
        drv.send("\r")
        wait_until(lambda: drv.app.turns_started > started, timeout=5)
        drv.wait_idle(5)
        reply = drv.out[drv.out.index("A draft is ready."):]
        assert re.search(r"Export format\?\s*\n\s*› CSV\s*\n\s*File name\?\s*\n\s*› late\.csv", reply)
        assert "Reply to" not in drv.out and request["id"] not in drv.out
        sent = str(srv.requests[2]["input"][-1])           # the model still gets the message as it always was
        assert f"Reply to {request['id']}:" in sent and "late.csv" in sent

        started = drv.app.turns_started
        drv.send("Again\r")
        wait_until(lambda: drv.app.prompt.question, timeout=5)     # another request comes up by itself
        drv.send("\x1b")                                   # Esc declines the request
        drv.wait_idle(5)
        skipped = drv.out[drv.out.index("Updated."):]
        assert re.search(r"Asked 2 questions\s*\n.*Export format\?\s*\n.*File name\?\s*\n.*› Skipped", skipped)
        drv.quit()
    finally:
        srv.close()


def test_terminal_up_takes_an_answer_back_to_its_question_not_into_the_input(tmp_path, isolated_home):
    drv, srv = drafted_terminal(tmp_path)
    try:
        request, = drv.app.questions.snapshot()
        drv.app.busy = True                                # the model works: an answer waits for its next step
        drv.send("\x1bOQ")
        shown(drv, 1, "")                                  # back on the question that is left
        drv.send("late.csv\r")
        reviewing(drv)
        drv.send("\r")
        wait_until(lambda: drv.app.queued, timeout=3)
        assert drv.app.queued[0].startswith(f"Reply to {request['id']}:") and not drv.app.questions.snapshot()
        drv.send("\x1b[A")                                 # ↑ on the empty input takes it back
        shown(drv, 0, "CSV", row=0)                        # the questions again, as they were answered
        assert drv.app.prompt.answers == ["CSV", "late.csv"]
        assert drv.app.prompt.buffer.text == "" and not drv.app.queued
        drv.send("\x1b[B\r")                               # the other choice, then on to what was typed
        shown(drv, 1, "late.csv")
        drv.send("\r\r")                                   # and to the page that sends them
        wait_until(lambda: drv.app.queued, timeout=3)
        assert drv.app.queued == [f"Reply to {request['id']}:\nExport format?\nJSON\nFile name?\nlate.csv"]
        assert drv.app.agent.unqueue(drv.app.queued.pop())
        drv.app.busy = False
        drv.quit()
    finally:
        srv.close()


def test_stop_releases_the_wait_and_rejects_late_answers(tmp_path, isolated_home):
    srv = FakeResponses([[ask(wait=True)]])
    try:
        ctl = start(tmp_path, srv)
        wait_until(lambda: ctl.state()["questions"])
        request, = ctl.state()["questions"]
        ctl.interrupt()
        ctl.worker.join(5)
        assert not ctl.busy and not ctl.agent.provider.open_calls(ctl.agent.items)
        with pytest.raises(control.ControlError):
            ctl.answer(request["id"], ["CSV", "stale.csv"])
        assert len(srv.requests) == 1
    finally:
        srv.close()


def test_invalid_request_and_explicit_skip(tmp_path, isolated_home):
    srv = FakeResponses([[ask(wait="false")], [ask(wait=True)], [say("OK")]])
    try:
        ctl = start(tmp_path, srv)
        wait_until(lambda: ctl.state()["questions"])
        ctl.answer(ctl.state()["questions"][0]["id"], None)
        ctl.worker.join(5)
        assert "boolean wait" in str(srv.requests[1]["input"])
        assert "skipped" in str(srv.requests[2]["input"])
    finally:
        srv.close()


def test_answer_during_work_reaches_the_next_step_once(tmp_path, isolated_home):
    srv = FakeResponses([[ask()], [call("bash", 2, command="echo ready")], [say("Saved.")]])
    try:
        session.save_setting("api_base", srv.url)
        ctl = control.Controller(session.create(tmp_path, interactive=True), tmp_path, user_input=True)

        def answer_during_command(event):
            if event["type"] == "tool_start" and event["name"] == "bash":
                request, = ctl.state()["questions"]
                ctl.answer(request["id"], ["CSV", "report.csv"])

        ctl.listeners.append(answer_during_command)
        ctl.send("Add export")
        ctl.worker.join(5)
        assert len(srv.requests) == 3
        assert str(srv.requests[-1]["input"]).count("report.csv") == 1
        assert not ctl.busy and not ctl.state()["questions"]
    finally:
        srv.close()


def test_disabled_questions_are_neither_advertised_nor_executed(tmp_path, isolated_home):
    session.save_setting("request_user_input", False)
    srv = FakeResponses([[ask()], [say("Done.")]])
    try:
        ctl = start(tmp_path, srv)
        ctl.worker.join(5)
        body = srv.requests[0]
        assert [t["name"] for t in body["tools"]] == ["bash"]
        assert "request_user_input" not in body["instructions"]
        assert "unknown tool request_user_input" in str(srv.requests[1]["input"])
        assert not ctl.state()["questions"]
    finally:
        srv.close()


def test_global_questions_override_legacy_session_preference(tmp_path, isolated_home):
    session.save_setting("request_user_input", False)
    directory = session.create(tmp_path, interactive=True, overrides={"request_user_input": True})
    ctl = control.Controller(directory, tmp_path, user_input=True)
    assert "request_user_input" not in ctl.agent.prompt
    assert "request_user_input" not in [t["name"] for t in ctl.agent.tools]
    assert session.read_settings()["request_user_input"] is False
    session.save_setting("request_user_input", True)
    ctl.refresh_conversation_settings()
    assert "request_user_input" in ctl.agent.prompt
    assert "request_user_input" in [t["name"] for t in ctl.agent.tools]
    assert session.read_settings()["request_user_input"] is True


def test_headless_followup_does_not_advertise_or_run_the_tool(tmp_path, isolated_home):
    srv = FakeResponses([[say("Ready.")], [ask(wait=True)], [say("Done.")]])
    try:
        ctl = start(tmp_path, srv)
        ctl.worker.join(5)
        assert "request_user_input" in srv.requests[0]["instructions"]
        ctl.agent.submit("Continue unattended", interactive=False)
        body = srv.requests[1]
        assert [t["name"] for t in body["tools"]] == ["bash"]
        assert "request_user_input" not in body["instructions"]
        assert "unknown tool request_user_input" in str(srv.requests[2]["input"])
        assert not ctl.state()["questions"]
    finally:
        srv.close()


def test_a_long_answer_wraps_under_itself_not_under_its_question():
    import io

    from rich.console import Console

    from freehand import ui
    out = io.StringIO()
    Console(file=out, width=30, color_system=None).print(ui.Answered(
        "Asked 1 question", [("Which rounding rule?", "Discount the raw total, then round once")]))
    assert out.getvalue().splitlines() == [
        "Asked 1 question", "Which rounding rule?", "› Discount the raw total, then", "  round once"]


def test_only_a_request_that_did_not_wait_names_itself_for_a_later_reply():
    pending_id = questions.pending_id
    assert pending_id(json.dumps({"status": "pending", "request_id": "0123456789ab"})) == "0123456789ab"
    assert pending_id(json.dumps({"status": "skipped", "request_id": "0123456789ab"})) == ""
    assert pending_id(json.dumps({"status": "answered", "request_id": "0123456789ab", "answers": []})) == ""
    assert pending_id("Error: provide one to three questions") == "" and pending_id("[]") == ""


def test_only_an_answered_request_has_pairs_to_lay_out():
    answered = questions.answered
    assert answered(json.dumps({"status": "pending", "request_id": "k"})) == []
    assert answered(json.dumps({"status": "skipped", "request_id": "k"})) == []
    assert answered("Error: provide one to three questions") == []
    assert answered(json.dumps({"status": "answered", "answers": [{"question": "Q?", "answer": "A"}]})) \
        == [{"question": "Q?", "answer": "A"}]


@pytest.mark.parametrize("answers", [["JSON", "report.json"], None])
def test_rephrasing_does_not_create_a_second_request_and_wait_reuses_the_first(tmp_path, isolated_home, answers):
    retry = [{"title": "Which format?"}, {"title": "What name?"}, {"title": "Include totals?"}]
    srv = FakeResponses([[ask()], [call("request_user_input", 2, questions=retry, wait=True)], wait_for_first,
                         [say("Noted.")]])
    try:
        ctl = start(tmp_path, srv)
        wait_until(lambda: any(q["wait"] for q in ctl.state()["questions"]) or not ctl.busy)
        request, = ctl.state()["questions"]
        assert request == {"id": result(srv)["request_id"], "questions": QUESTIONS, "wait": True}
        refused = tool_results(srv.requests[2])[-1]
        assert refused["status"] == "already_pending"
        assert refused["pending"] == [{"request_id": request["id"], "questions": [q["title"] for q in QUESTIONS]}]
        ctl.answer(request["id"], answers)
        ctl.worker.join(5)
        assert not ctl.busy and not ctl.state()["questions"]
        final = tool_results(srv.requests[3])[-1]
        assert final["request_id"] == request["id"]
        assert final["status"] == ("answered" if answers else "skipped")
        if answers:
            assert [a["answer"] for a in final["answers"]] == answers
            assert str(srv.requests[3]["input"]).count("report.json") == 1
        assert not any("Reply to " in str(i) for i in srv.requests[3]["input"])
    finally:
        ctl.interrupt()
        srv.close()


@pytest.mark.parametrize("answers", [["JSON", "early.json"], None])
def test_reply_just_before_wait_reaches_model_once_as_a_message(tmp_path, isolated_home, answers):
    srv = FakeResponses([[ask()], wait_for_first, [say("Received.")]])
    try:
        session.save_setting("api_base", srv.url)
        ctl = control.Controller(session.create(tmp_path, interactive=True), tmp_path, user_input=True)

        def answer_before_wait(event):
            if event["type"] == "tool_start" and "request_id" in event["args"]:
                ctl.answer(event["args"]["request_id"], answers)

        ctl.listeners.append(answer_before_wait)
        ctl.send("Add export")
        ctl.worker.join(5)
        assert not ctl.busy and not ctl.state()["questions"]
        last = srv.requests[2]
        stale = tool_results(last)[-1]
        assert stale["status"] == "not_pending" and "answers" not in stale
        assert stale["request_id"] == result(srv)["request_id"]
        assert str(last["input"]).count("Reply to " + stale["request_id"]) == 1
        assert str(last["input"]).count("early.json" if answers else "Skipped.") == 1
    finally:
        ctl.interrupt()
        srv.close()


def test_append_is_explicit_and_rejects_a_mixed_duplicate_group(tmp_path, isolated_home):
    extra = [{"title": "Include totals?"}]
    mixed = [{"title": QUESTIONS[0]["title"]}] + extra
    srv = FakeResponses([[ask()], [call("request_user_input", 2, questions=extra)],
                         [call("request_user_input", 3, questions=mixed, append=True)],
                         [call("request_user_input", 4, questions=extra, append=True)], wait_for_first])
    try:
        ctl = start(tmp_path, srv)
        wait_until(lambda: any(q["wait"] for q in ctl.state()["questions"]) or not ctl.busy)
        first, second = ctl.state()["questions"]
        assert first["wait"] and not second["wait"] and second["questions"] == extra
        assert first["id"] != second["id"]
        results = tool_results(srv.requests[4])
        assert [r["status"] for r in results] == ["pending", "already_pending", "already_pending", "pending"]
        assert results[-1]["request_id"] == second["id"]
        ctl.interrupt()
        ctl.worker.join(5)
        assert not ctl.busy and not ctl.state()["questions"]
        for request in (first, second):
            with pytest.raises(control.ControlError, match="no longer pending"):
                ctl.answer(request["id"], None)
    finally:
        ctl.interrupt()
        srv.close()


@pytest.mark.parametrize("args", [
    {}, {"request_id": "a"}, {"request_id": "a", "wait": False}, {"request_id": "", "wait": True},
    {"request_id": "a", "wait": True, "questions": QUESTIONS}, {"request_id": "a", "wait": True, "append": True},
    {"questions": QUESTIONS, "append": "false"}, {"append": True},
])
def test_wait_and_append_validate_distinct_argument_shapes(args):
    with pytest.raises(ValueError):
        questions.validate(args)


def test_wait_by_id_never_selects_another_group_or_reuses_a_previous_answer(tmp_path, isolated_home):
    def wait_for_second(body):
        return [call("request_user_input", 4, wait=True, request_id=tool_results(body)[1]["request_id"])]

    extra = [{"title": "Run tests?"}]
    srv = FakeResponses([[ask()], [call("request_user_input", 2, questions=extra, append=True)],
                         [call("request_user_input", 3, request_id="unknown", wait=True)], wait_for_second,
                         wait_for_first, [say("Done.")]])
    try:
        ctl = start(tmp_path, srv)
        wait_until(lambda: any(q["wait"] for q in ctl.state()["questions"]) or not ctl.busy)
        second, first = ctl.state()["questions"]
        assert second["wait"] and second["questions"] == extra and not first["wait"]
        assert tool_results(srv.requests[3])[-1]["status"] == "not_pending"
        ctl.answer(second["id"], ["No"])
        wait_until(lambda: any(q["wait"] for q in ctl.state()["questions"]) or not ctl.busy)
        assert ctl.state()["questions"] == [{**first, "wait": True}]
        ctl.answer(first["id"], None)
        ctl.worker.join(5)
        assert not ctl.busy and not ctl.state()["questions"]
        a, b = tool_results(srv.requests[-1])[-2:]
        assert a["request_id"] == second["id"] and a["answers"] == [{"question": "Run tests?", "answer": "No"}]
        assert b == {"request_id": first["id"], "status": "skipped"}
    finally:
        ctl.interrupt()
        srv.close()


def test_untouched_requests_expire_before_the_next_queued_turn(tmp_path, isolated_home):
    def old_wait(body):
        return [call("request_user_input", 2, wait=True, request_id=tool_results(body)[0]["request_id"])]

    srv = FakeResponses([[ask()], [say("Ready.")], old_wait, [ask(wait=True)], [say("Done.")]])
    try:
        session.save_setting("api_base", srv.url)
        ctl = control.Controller(session.create(tmp_path, interactive=True), tmp_path, user_input=True)

        def queue_next(event):
            if event["type"] == "tool_end" and event.get("request"):
                ctl.send("Next task", mode="queue")

        ctl.listeners.append(queue_next)
        ctl.send("Add export")
        wait_until(lambda: any(q["wait"] for q in ctl.questions.snapshot()) or not ctl.busy)
        old = result(srv)["request_id"]
        current, = ctl.questions.snapshot()
        assert old != current["id"] and len(srv.requests) == 4
        assert tool_results(srv.requests[3])[-1]["status"] == "not_pending"
        assert "Reply to " not in str(srv.requests[3]["input"])
        with pytest.raises(control.ControlError, match="no longer pending"):
            ctl.answer(old, ["CSV", "stale.csv"])
        ctl.answer(current["id"], ["JSON", "new.json"])
        ctl.worker.join(5)
        assert not ctl.busy and not ctl.questions.snapshot()
        assert str(srv.requests[-1]["input"]).count("new.json") == 1
    finally:
        ctl.interrupt()
        srv.close()


def test_only_groups_drafted_at_the_end_of_their_own_turn_survive():
    sent, changes = [], []
    box = questions.Questions(threading.RLock(), lambda: changes.append(box.snapshot()), sent.append)

    def ask_group(title):
        return json.loads(box({"questions": [{"title": title}], "append": True}, lambda: None))["request_id"]

    first, cleared, last = map(ask_group, ("Format?", "Name?", "Include totals?"))
    box.draft(first, True)
    box.draft(cleared, True)
    box.draft(cleared, False)
    box.draft(last, True)
    assert len(changes) == 3
    box.finish_turn(True)
    assert len(changes) == 4 and [r["id"] for r in changes[-1]] == [first, last]
    box.draft(cleared, True)
    box.draft(first, False)
    ask_group("Next turn?")
    box.finish_turn(True)
    assert [r["id"] for r in box.snapshot()] == [first, last]
    assert not sent
    box.clear()
    box.finish_turn(True)
    assert not box.snapshot()


def test_late_draft_checks_cannot_preserve_a_different_group_or_hold_up_stop():
    box = questions.Questions(threading.RLock(), lambda: None, lambda _: pytest.fail("Unexpected answer"))
    checks = []
    box.watch(checks.append)
    box({"questions": QUESTIONS}, lambda: None)
    box.finish_turn(True)  # No reply from a sleeping window.
    assert not box.snapshot()
    box({"questions": QUESTIONS}, lambda: None)
    key = box.snapshot()[0]["id"]
    worker = threading.Thread(target=box.finish_turn, args=(True,))
    worker.start()
    wait_until(lambda: len(checks) == 2)
    box.report_drafts(checks[0]["check"], [key])
    box.unwatch(checks.append)
    worker.join(0.5)
    assert not worker.is_alive() and not box.snapshot()
    box.watch(checks.append)
    box({"questions": QUESTIONS}, lambda: None)
    worker = threading.Thread(target=box.finish_turn, args=(True,))
    worker.start()
    wait_until(lambda: len(checks) == 3)
    box.clear()
    worker.join(0.5)
    assert not worker.is_alive() and not box.snapshot()


def test_unsuccessful_turn_and_reopened_answers_are_not_expired():
    sent = []
    box = questions.Questions(threading.RLock(), lambda: None, sent.append)
    box({"questions": QUESTIONS}, lambda: None)
    box.finish_turn(False)
    first, = box.snapshot()
    box({"questions": [{"title": "Run tests?"}], "append": True}, lambda: None)
    second = box.snapshot()[1]
    box.answer(second["id"], ["Yes"])
    assert box.reopen(sent.pop())
    box.finish_turn(True)
    assert box.snapshot() == [first, {**second, "draft": ["Yes"]}]
    assert not sent


@pytest.mark.parametrize("draft", ["", "cleared", "choice", "text"])
def test_terminal_expires_only_untouched_requests_and_keeps_the_editor(tmp_path, isolated_home, draft):
    release = threading.Event()

    def finish(body):
        release.wait(10)
        return [say("Ready.")]

    extra = call("request_user_input", 2, questions=[{"title": "Optional?"}], append=True)
    srv = FakeResponses([[ask()], [extra], finish, [say("Saved.")]])
    try:
        session.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        drv.send("Add export\r")
        wait_until(lambda: len(drv.app.questions.snapshot()) == 2)
        left(drv)
        drv.send("composer\x1bOQ")
        prompt = drv.app.prompt
        wait_until(lambda: prompt.question)
        if draft == "choice":
            drv.send("\r")
            shown(drv, 1, "")
        elif draft == "cleared":
            drv.send("\x1b[Ax\t")
            shown(drv, 1, "")
            drv.send("\x1b[Z\x7f")
            shown(drv, 0, "")
        elif draft:
            drv.send("\x1b[ACustom\x1b[D")
            wait_until(lambda: prompt.answer.cursor_position == 5)
        release.set()
        drv.wait_idle(5)
        assert len(srv.requests) == 3 and prompt.buffer.text == "composer"
        if draft in ("choice", "text"):
            assert drv.app.questions.snapshot() == [prompt.question]
            assert prompt.app.layout.has_focus(prompt.answer)
            if draft == "choice":
                assert prompt.answers == ["CSV", ""] and prompt.at == 1 and not prompt.answer.text
            else:
                assert prompt.answer.text == "Custom" and prompt.answer.cursor_position == 5
                drv.send("\r")
            drv.send("report.csv\r")
            reviewing(drv)
            drv.send("\r")
            wait_until(lambda: len(srv.requests) == 4)
            drv.wait_idle(5)
            assert str(srv.requests[-1]["input"]).count("report.csv") == 1
        assert not drv.app.questions.snapshot()
        wait_until(lambda: prompt.question is None and prompt.app.layout.has_focus(prompt.buffer))
        drv.send("\x03")
        drv.quit()
    finally:
        release.set()
        srv.close()


def test_terminal_wait_by_id_displays_the_original_titles_and_no_tool_json(tmp_path, isolated_home):
    retry = call("request_user_input", 2, questions=[{"title": "Format again?"}])
    srv = FakeResponses([[ask()], [retry], wait_for_first, [say("Done.")]])
    try:
        drv = answering(tmp_path, srv)
        wait_until(lambda: drv.app.questions.snapshot()[0]["wait"])
        drv.send("\x1bOR")
        drv.wait_idle(5)
        assert "already_pending" not in drv.out and "Asked 0 questions" not in drv.out
        assert re.search(r"Export format\?\s*\n.*File name\?\s*\n.*› Skipped", drv.out)
        drv.quit()
    finally:
        srv.close()


def test_terminal_async_question_replies_emit_on_input_for_idle_and_queued_paths(tmp_path, isolated_home, monkeypatch):
    from freehand import ui

    events = []
    monkeypatch.setattr(ui.hooks, "run_event", lambda event, payload, **kw: events.append((event, payload)))
    drv, srv = drafted_terminal(tmp_path, [say("Updated.")])
    try:
        request, = drv.app.questions.snapshot()
        # Idle path: submitting a late answer starts a new turn with queued=False.
        started = drv.app.turns_started
        drv.send("\x1bOQ")
        shown(drv, 1, "")
        drv.send("idle.csv\r")
        reviewing(drv)
        drv.send("\r")
        wait_until(lambda: drv.app.turns_started > started, timeout=5)
        drv.wait_idle(5)

        # Busy path: submitting a late answer while busy queues a steering message with queued=True.
        drv.app.questions({"questions": QUESTIONS}, lambda: None)
        second, = drv.app.questions.snapshot()
        drv.app.busy = True
        drv.app.questions.answer(second["id"], ["JSON", "busy.csv"])
        assert drv.app.queued == [f"Reply to {second['id']}:\nExport format?\nJSON\nFile name?\nbusy.csv"]
        assert drv.app.agent.unqueue(drv.app.queued.pop())
        drv.app.busy = False
        drv.quit()
    finally:
        srv.close()

    inputs = [(d["text"], d["queued"]) for kind, d in events if kind == "on_input"]
    assert (f"Reply to {request['id']}:\nExport format?\nCSV\nFile name?\nidle.csv", False) in inputs
    assert (f"Reply to {second['id']}:\nExport format?\nJSON\nFile name?\nbusy.csv", True) in inputs
