"""Interactive questions with a scripted model and real terminal/server input paths."""
from __future__ import annotations

import asyncio

import pytest
from prompt_toolkit.application import Application, set_app
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.layout import Layout
from prompt_toolkit.output import DummyOutput

import test_server as api
from fakes import FakeResponses, call, say
from freehand import control, session, tui
from freehand.runtime import questions
from freehand.runtime.agent import Agent
from repl_driver import Driver, wait_until

client = api.client
CHOICE = {"header": "Layout", "question": "Which layout?", "options": [
    {"label": "List (Recommended)", "description": "Compact", "preview": "- A\n- B"},
    {"label": "Grid", "description": "More space", "preview": "[A] [B]"}]}
MULTI = {"header": "Reports", "question": "Which reports?", "multiSelect": True, "options": [
    {"label": "Daily", "description": "Every day"}, {"label": "Weekly", "description": "Every week"}]}


def ask(*items):
    return call(questions.NAME, 1, questions=list(items))


def result(srv):
    return next(i["output"] for i in srv.requests[1]["input"] if i.get("type") == "function_call_output")


@pytest.mark.parametrize("items", [[], [CHOICE] * 5, [CHOICE, CHOICE], [None], [{**CHOICE, "multiSelect": 1}],
                                   [{**CHOICE, "options": [None, {}]}], [{**CHOICE, "options": []}],
                                   [{**CHOICE, "options": CHOICE["options"] * 2}], [{**CHOICE, "multiSelect": True}]])
def test_invalid_questions_never_reach_the_person(tmp_path, items):
    agent = Agent(tmp_path)
    assert [spec["name"] for spec in agent.tools] == ["bash"]
    agent.on_question = lambda request: pytest.fail("invalid request was shown")
    with pytest.raises(ValueError):
        agent.request_user_input({"questions": items})
    with pytest.raises(ValueError):
        agent.request_user_input({"questions": [CHOICE], "answers": ["Grid"]})


def test_web_answers_once_rejects_stale_and_invalid_batches_and_keeps_history(tmp_path, client):
    srv = FakeResponses([[ask(CHOICE, MULTI)], [say("Great.")]])
    try:
        session.save_setting("api_base", srv.url)
        session.set_trust(tmp_path, True)
        sid = client.request("/api/sessions", {})[1]["id"]
        url = f"/api/sessions/{sid}"
        seen = []
        client.events(sid, seen)
        assert client.request(url + "/message", {"text": "ask"})[0] == 200
        wait_until(lambda: any(e["type"] == "question" for e in seen), timeout=6)
        pending = next(e["question"] for e in seen if e["type"] == "question")
        assert client.request(url)[1]["state"]["question"] == pending
        assert pending["questions"] == [CHOICE, MULTI]
        answers = [{"selected": [1], "notes": "More padding"}, {"selected": [0, 1], "other": "Yearly"}]
        body = {"id": pending["id"], "action": "submit", "answers": answers}
        for bad in ({"id": "old"}, {"answers": []}, {"answers": [answers[0], {"selected": [9]}]},
                    {"answers": [{"selected": [0, 1]}, answers[1]]}):
            assert client.request(url + "/answer", {**body, **bad})[0] == 409
        assert len(srv.requests) == 1
        assert client.request(url + "/answer", body)[0] == 200
        assert client.request(url + "/answer", body)[0] == 409
        wait_until(lambda: any(e["type"] == "idle" for e in seen))
        assert [t["name"] for t in srv.requests[0]["tools"]] == ["bash", "request_user_input"]
        assert len(srv.requests) == 2
        assert "[A] [B]" in result(srv) and "More padding" in result(srv)
        assert "Daily, Weekly, Yearly" in result(srv)
        saved = client.request(url)[1]
        assert saved["state"]["question"] is None
        assert [e["text"] for e in saved["history"] if e["type"] == "answers"] == [result(srv)]
    finally:
        srv.close()


@pytest.mark.parametrize(("keys", "expected"), [("2", "Grid"), ("3Мой вариант\r", "Мой вариант"),
                                                  ("\x1b", "declined"), ("5", "discuss"), ("\x03", None)])
def test_terminal_choice_other_cancel_discuss_and_stop(tmp_path, keys, expected):
    srv = FakeResponses([[ask(CHOICE)], [say("Received.")]])
    session.save_setting("api_base", srv.url)
    folder = session.create(tmp_path, interactive=True)
    driver = Driver(folder, tmp_path)
    try:
        driver.send("Ask me\r")
        panel = driver.app.prompt.panel
        wait_until(lambda: panel.request, timeout=5, what="the question")
        assert driver.app.prompt.waiting_for_input()
        assert "Which layout?" in "".join(text for _, text in panel.body())
        driver.send(keys)
        wait_until(lambda: not driver.app.busy and panel.request is None, timeout=5, what="submission")
        assert not driver.app.prompt.waiting_for_input()
        if expected is None:
            assert len(srv.requests) == 1
            assert not list(driver.app.agent.provider.open_calls(driver.app.agent.items))
        else:
            assert expected in result(srv) and expected in driver.out
            assert any(e["type"] == "answers" and expected in e["text"] for e in control.history(folder))
    finally:
        driver.app.interrupt()
        driver.wait_idle()
        driver.quit()
        srv.close()


@pytest.mark.parametrize(("columns", "preview"), [(43, ""), (88, "Map")])
def test_terminal_question_wraps_each_description_as_one_indented_paragraph(columns, preview):
    panel = tui.QuestionPanel()
    option = {"label": "За городом", "description": "Утром — доехать на электричке до озера.\r\n\n  Днём — пикник."}
    if preview:
        option["preview"] = preview
    question = {**CHOICE, "options": [option, {"label": "Дома", "description": "Выспаться."}]}
    panel.pending = questions.Request({"questions": [question]})
    output = DummyOutput()
    output.get_size = lambda: Size(rows=25, columns=columns)
    with create_pipe_input() as inp:
        app = Application(layout=Layout(panel.container), input=inp, output=output)
        with set_app(app):
            panel.sync(app)
            app.renderer.render(app, app.layout)
        screen = app.renderer.last_rendered_screen
        width = columns // 2 if preview else columns
        lines = ["".join(screen.data_buffer[y][x].char for x in range(width)).rstrip() for y in range(screen.height)]
        start = lines.index("❯ 1. За городом")
        assert lines[start + 1:start + 4] == [
            "     Утром — доехать на электричке до", "     озера. Днём — пикник.", "  2. Дома"]
        chat = next(i for i, line in enumerate(lines) if line.endswith("Chat about this"))
        assert lines[chat - 1] == "─" * width
        assert lines[chat + 1] == ""
        assert "Tab" not in lines[-1]


@pytest.mark.parametrize(("row", "prefix"), [(2, "❯ 3. "), (3, "❯ 4. Notes: ")])
def test_terminal_question_edits_wrapped_text_once_in_its_row(row, prefix):
    panel = tui.QuestionPanel()
    panel.pending = questions.Request({"questions": [CHOICE]})
    output = DummyOutput()
    columns = 40
    output.get_size = lambda: Size(rows=25, columns=columns)
    with create_pipe_input() as inp:
        app = Application(layout=Layout(panel.container), input=inp, output=output)
        with set_app(app):
            panel.sync(app)
            panel.move(app, row)
            first = "Начало ".ljust(columns - len(prefix), "а")
            panel.editor.insert_text(first + "конец")
            panel.editor.cursor_left(2)

            async def render():
                app.renderer.render(app, app.layout)

            asyncio.run(render())
        screen = app.renderer.last_rendered_screen
        lines = ["".join(screen.data_buffer[y][x].char for x in range(columns)).rstrip() for y in range(screen.height)]
        assert sum(line.count("конец") for line in lines) == 1
        start = lines.index(prefix + first)
        assert lines[start - 1] == ("     More space" if row == 2 else "  3. Type something…")
        assert lines[start + 1] == " " * len(prefix) + "конец"
        assert screen.get_cursor_position(app.layout.current_window) == (len(prefix) + 3, start + 1)
        assert lines.index("  5. Chat about this") > start + 1


def test_terminal_review_and_change_an_answer(tmp_path):
    srv = FakeResponses([[ask(CHOICE, MULTI)], [say("Received.")]])
    session.save_setting("api_base", srv.url)
    driver = Driver(session.create(tmp_path, interactive=True), tmp_path)
    try:
        driver.send("Ask me\r")
        panel = driver.app.prompt.panel
        wait_until(lambda: panel.request, timeout=5)
        driver.send("11\x1b[B")
        wait_until(lambda: panel.page == 1 and panel.row == 1, timeout=4)
        body = panel.body()
        assert ("class:accent", "■ ") in body
        text = "".join(t for _, t in body)
        assert "■ Layout" in text and "■ Reports" in text
        assert "1. ■ Daily" in text and "2. □ Weekly" in text
        driver.send("24")
        wait_until(lambda: panel.page == 2, timeout=4)
        assert len(srv.requests) == 1
        driver.send("\t2\t\r")
        wait_until(lambda: not driver.app.busy, timeout=5)
        assert "Grid" in result(srv) and "Daily, Weekly" in result(srv)
    finally:
        driver.app.interrupt()
        driver.wait_idle()
        driver.quit()
        srv.close()
