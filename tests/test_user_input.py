"""Native questions are a capability of the front end, not of the provider."""
import json
import re
import time

import pytest

from fakes import FakeResponses, call, say
from freehand import control, session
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
        ctl.answer(request["id"], ["JSON", "demo.json"])
        ctl.worker.join(5)
        assert result(srv)["answers"] == [{"question": "Export format?", "answer": "JSON"},
                                          {"question": "File name?", "answer": "demo.json"}]
        assert "Also add tests" in str(srv.requests[1]["input"])
        assert not ctl.busy and not ctl.state()["questions"]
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


def answering(tmp_path, srv):
    """The terminal interface with the two questions open in its answer panel."""
    session.save_setting("api_base", srv.url)
    drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
    drv.send("Add export\r")
    wait_until(lambda: drv.app.questions.snapshot(), timeout=5)
    drv.send("\x1bOQ")                                     # F2
    wait_until(lambda: drv.app.prompt.question, timeout=3)
    return drv


def shown(drv, index, text):
    prompt = drv.app.prompt
    wait_until(lambda: prompt.question and prompt.at == index and prompt.answer.text == text, timeout=3,
               what=f"question {index + 1} holding {text!r}")


def test_terminal_arrows_and_tab_move_between_questions_and_keep_each_answer(tmp_path, isolated_home):
    srv = FakeResponses([[ask(wait=True)], [say("Saved.")]])
    try:
        drv = answering(tmp_path, srv)
        drv.send("\x1b[B")                                 # Down picks the first choice
        shown(drv, 0, "CSV")
        drv.send("\x1b[C")                                 # Right: a choice is not text to move in
        shown(drv, 1, "")
        drv.send("report.csv")
        shown(drv, 1, "report.csv")
        drv.send("\x1b[D")                                 # Left moves in what was typed first
        wait_until(lambda: drv.app.prompt.answer.cursor_position == len("report.cs"), timeout=3)
        assert drv.app.prompt.at == 1
        drv.send("\x1b[Z")                                 # Shift+Tab always goes back
        shown(drv, 0, "CSV")
        drv.send("\x1b[B")
        shown(drv, 0, "JSON")
        drv.send("\t")
        shown(drv, 1, "report.csv")
        drv.send("\x1b[H\x1b[D")                           # at the start of the text, Left has nowhere else to go
        shown(drv, 0, "JSON")
        assert len(srv.requests) == 1
        drv.send("\r")                                     # nothing is left unanswered: Enter sends
        drv.wait_idle(5)
        assert result(srv)["answers"] == [{"question": "Export format?", "answer": "JSON"},
                                          {"question": "File name?", "answer": "report.csv"}]
        drv.quit()
    finally:
        srv.close()


def test_terminal_enter_goes_to_the_unanswered_question_and_leaving_keeps_what_was_typed(tmp_path, isolated_home):
    srv = FakeResponses([[ask(wait=True)], [say("Saved.")]])
    try:
        drv = answering(tmp_path, srv)
        drv.send("\x1b[C")
        shown(drv, 1, "")
        drv.send("demo.json")
        shown(drv, 1, "demo.json")
        drv.send("\x1b")                                   # Esc goes back to the message
        wait_until(lambda: drv.app.prompt.question is None, timeout=3)
        drv.send("\x1bOQ")
        shown(drv, 1, "demo.json")                         # F2 comes back to the same question and its answer
        drv.send("\r")
        shown(drv, 0, "")                                  # the first one has no answer yet
        drv.send("\r")                                     # and an empty answer is not one
        time.sleep(0.3)
        assert drv.app.prompt.question and drv.app.prompt.at == 0 and len(srv.requests) == 1
        drv.send("\x1b[B\r")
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
        drv.send("\x1b[B\rdemo.json\r")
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


def test_terminal_shows_a_late_answer_as_the_persons_reply_and_a_skip_with_its_question(tmp_path, isolated_home):
    srv = FakeResponses([[ask()], [say("A draft is ready.")], [say("Updated.")],
                         [ask(wait=True)], [say("Left as it is.")]])
    try:
        session.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        drv.turn("Add export")                             # asked without waiting: the turn ends, the question stays
        request, = drv.app.questions.snapshot()
        assert re.search(r"Asked 2 questions\s*\n.*Export format\?\s*\n.*File name\?", drv.out)
        started = drv.app.turns_started
        drv.send("\x1bOQ")
        wait_until(lambda: drv.app.prompt.question, timeout=3)
        drv.send("\x1b[B\rlate.csv\r")
        wait_until(lambda: drv.app.turns_started > started, timeout=5)
        drv.wait_idle(5)
        reply = drv.out[drv.out.index("A draft is ready."):]
        assert re.search(r"Export format\?\s*\n\s*› CSV\s*\n\s*File name\?\s*\n\s*› late\.csv", reply)
        assert "Reply to" not in drv.out and request["id"] not in drv.out
        sent = str(srv.requests[2]["input"][-1])           # the model still gets the message as it always was
        assert f"Reply to {request['id']}:" in sent and "late.csv" in sent

        started = drv.app.turns_started
        drv.send("Again\r")
        wait_until(lambda: drv.app.questions.snapshot(), timeout=5)
        drv.send("\x1bOQ")
        wait_until(lambda: drv.app.prompt.question, timeout=3)
        drv.send("\x1bOR")                                 # F3 skips the request
        drv.wait_idle(5)
        skipped = drv.out[drv.out.index("Updated."):]
        assert re.search(r"Asked 2 questions\s*\n.*Export format\?\s*\n.*File name\?\s*\n.*› Skipped", skipped)
        drv.quit()
    finally:
        srv.close()


def test_terminal_up_takes_an_answer_back_to_its_question_not_into_the_input(tmp_path, isolated_home):
    srv = FakeResponses([[ask()], [say("A draft is ready.")]])
    try:
        session.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        drv.turn("Add export")                             # asked without waiting: the turn ends, the question stays
        request, = drv.app.questions.snapshot()
        drv.app.busy = True                                # the model works: an answer waits for its next step
        drv.send("\x1bOQ")
        wait_until(lambda: drv.app.prompt.question, timeout=3)
        drv.send("\x1b[B\rlate.csv\r")
        wait_until(lambda: drv.app.queued, timeout=3)
        assert drv.app.queued[0].startswith(f"Reply to {request['id']}:") and not drv.app.questions.snapshot()
        drv.send("\x1b[A")                                 # ↑ on the empty input takes it back
        shown(drv, 0, "CSV")                               # the questions again, as they were answered
        assert drv.app.prompt.answers == ["CSV", "late.csv"]
        assert drv.app.prompt.buffer.text == "" and not drv.app.queued
        drv.send("\x1b[B\r")                               # the other choice, then on: nothing is left to answer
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
