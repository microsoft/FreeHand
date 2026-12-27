"""Native questions are a capability of the front end, not of the provider."""
import json
import time

import pytest

from fakes import FakeResponses, call, say
from freehand import control, questions, session
from repl_driver import Driver, wait_until


QUESTIONS = [{"title": "Export format?", "options": ["CSV", "JSON"]}, {"title": "File name?"}]


@pytest.fixture(autouse=True)
def skip_file_checkpoints(monkeypatch):
    # The five-second waits test question delivery, not how fast Git can snapshot the workspace.
    monkeypatch.setattr(control.Snapshots, "checkpoint", lambda self, label: None)


def ask(**kwargs):
    return call("request_user_input", 1, questions=QUESTIONS, **kwargs)


def start(tmp_path, srv):
    session.save_setting("api_base", srv.url)
    ctl = control.Controller(session.create(tmp_path, interactive=True), tmp_path, user_input=True)
    ctl.send("Add export")
    return ctl


def result(srv):
    items = srv.requests[1]["input"]
    return json.loads(next(i["output"] for i in items if i.get("type") == "function_call_output"))


def test_async_question_does_not_block_and_late_answer_is_a_new_message(tmp_path, isolated_home):
    srv = FakeResponses([[ask()], [say("Exporter ready.")], [say("Using CSV.")]])
    try:
        ctl = start(tmp_path, srv)
        ctl.worker.join(5)
        assert not ctl.busy
        assert [t["name"] for t in srv.requests[0]["tools"]] == ["bash", "request_user_input"]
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
        ctl = start(tmp_path, srv)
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


def test_terminal_answer_preserves_the_composer(tmp_path, isolated_home):
    srv = FakeResponses([[ask(wait=True)], [say("Saved.")]])
    try:
        session.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        drv.send("Add export\r")
        wait_until(lambda: drv.app.questions.snapshot(), timeout=5)
        drv.send("my draft\x1bOQ")  # F2 opens the answer buffer
        wait_until(lambda: drv.app.prompt.question, timeout=3)
        drv.send("\x1b[B\rreport.csv\r")
        drv.wait_idle(5)
        assert drv.app.prompt.buffer.text == "my draft"
        assert result(srv)["answers"][0]["answer"] == "CSV"
        drv.send("\x03")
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

