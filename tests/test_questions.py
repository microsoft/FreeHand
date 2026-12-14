"""Interactive questions with a scripted model and real terminal/server input paths."""
from __future__ import annotations

import pytest

import test_server as api
from fakes import FakeResponses, call, say
from freehand import control, session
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
        assert "Which layout?" in "".join(text for _, text in panel.body())
        driver.send(keys)
        wait_until(lambda: not driver.app.busy and panel.request is None, timeout=5, what="submission")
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


def test_terminal_review_and_change_an_answer(tmp_path):
    srv = FakeResponses([[ask(CHOICE, MULTI)], [say("Received.")]])
    session.save_setting("api_base", srv.url)
    driver = Driver(session.create(tmp_path, interactive=True), tmp_path)
    try:
        driver.send("Ask me\r")
        panel = driver.app.prompt.panel
        wait_until(lambda: panel.request, timeout=5)
        driver.send("1124")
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
