"""Background Bash uses the same session and model loop, including while the person is typing."""
from __future__ import annotations

import json
import threading

import pytest

from fakes import FakeResponses, call, make_session, say, transcript
from freehand import export, session
from freehand.runtime.agent import Agent, Cancelled
from repl_driver import Driver, wait_until
import test_web_e2e_more as web

page = web.page


def test_background_wakes_after_reply_without_user_or_polling(tmp_path):
    srv = FakeResponses([
        [call("bash", 1, command="until test -f ready; do sleep 0.05; done; echo finished; exit 7", background=True),
         call("bash", 2, command="echo foreground")],
        [say("Waiting")], [say("Received")],
    ])
    h = make_session(tmp_path, srv.url, bash_timeout_s=1)
    agent = Agent(h)
    worker = threading.Thread(target=agent.run)
    worker.start()
    try:
        wait_until(lambda: any(e.get("text") == "Waiting" for e in export.journal(h)), what="first reply")
        assert worker.is_alive()
        assert len(srv.requests) == 2
        outputs = [i["output"] for i in srv.requests[1]["input"] if i.get("type") == "function_call_output"]
        assert "background" in outputs[0] and "foreground" in outputs[1]
        (tmp_path / "work" / "ready").touch()
        worker.join(5)
        assert not worker.is_alive()
        assert len(srv.requests) == 3
        last = json.dumps(srv.requests[-1]["input"])
        assert "finished\\n[exit 7" in last
        assert agent.meta["finish_summary"] == "Received" and agent.meta["bash_calls"] == 2
        assert [e["result"]["exit_code"] for e in export.timeline(h) if e["kind"] == "bash"] == [7, 0]
        assert len([e for e in export.journal(h) if e["kind"] == "user"]) == 0
    finally:
        (tmp_path / "work" / "ready").touch()
        worker.join(5)
        srv.close()


def test_explicit_background_timeout_wakes_and_runs_hook_once(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="sleep 30", background=True, timeout_s=1)],
                         [say("Waiting")], [say("Timed out")]])
    try:
        h = make_session(tmp_path, srv.url)
        agent = Agent(h)
        agent.start()
        hooks = []
        agent.post_bash_hook = lambda cmd, rc, dur: hooks.append((cmd, rc))
        assert agent.submit("start") == ("replied", "Timed out")
        assert "[killed after 1s timeout]" in json.dumps(srv.requests[-1]["input"])
        assert len(hooks) == 1 and hooks[0][0] == "sleep 30" and hooks[0][1] != 0
    finally:
        srv.close()


def test_background_wait_accepts_user_message_and_cancel(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="sleep 30", background=True)],
                         [say("Waiting")], [say("Still running")], [say("New turn")]])
    h = make_session(tmp_path, srv.url)
    agent = Agent(h)
    agent.start()
    stopped = threading.Event()

    def submit():
        try:
            agent.submit("start")
        except Cancelled:
            stopped.set()

    worker = threading.Thread(target=submit)
    worker.start()
    try:
        wait_until(lambda: any(e.get("text") == "Waiting" for e in export.journal(h)), what="first reply")
        agent.queue_message("status?")
        wait_until(lambda: any(e.get("text") == "Still running" for e in export.journal(h)), what="status reply")
        assert "status?" in json.dumps(srv.requests[-1]["input"])
        agent.cancel()
        worker.join(5)
        assert stopped.is_set()
        assert agent.submit("again") == ("replied", "New turn")
        assert len(srv.requests) == 4
    finally:
        agent.cancel()
        worker.join(5)
        srv.close()


@pytest.mark.parametrize("value", ["false", 1, None])
def test_invalid_background_does_not_start_command(tmp_path, value):
    srv = FakeResponses([[call("bash", 1, command="touch bad", background=value)], [say("Done")]])
    try:
        h = make_session(tmp_path, srv.url)
        assert Agent(h).run() == 0
        assert not (tmp_path / "work" / "bad").exists()
        assert "background must be" in next(i["output"] for i in transcript(h) if "output" in i)
    finally:
        srv.close()


def test_terminal_timer_outlives_the_foreground_timeout(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="sleep 1.2", background=True)],
                         [say("Timer started.")], [say("Timer finished.")]])
    try:
        session.save_setting("api_base", srv.url)
        session.save_setting("bash_timeout_s", 1)
        work = tmp_path / "project"
        work.mkdir()
        driver = Driver(session.create(work, interactive=True), work)
        try:
            driver.turn("Set a timer")
            assert "Timer started." in driver.out and "Timer finished." in driver.out
            assert "[exit 0," in json.dumps(srv.requests[2]["input"])
        finally:
            driver.quit()
    finally:
        srv.close()


def test_browser_wakes_for_both_commands_in_completion_order(tmp_path, page):
    from browser_ui import review_screenshots

    model = FakeResponses([
        [call("bash", n, command=f"until test -f ready{n}; do sleep 0.05; done; echo result-{n}",
              description=f"Wait for job {n}", background=True, timeout_s=20) for n in (1, 2)],
        [say("Both jobs started.")], [say("Second job completed.")], [say("Both jobs completed.")],
    ])
    work = tmp_path / "project"
    work.mkdir()
    httpd, _ = web.serve(work, model.url, page)
    try:
        web.send(page, "Run two jobs")
        page.wait_for("log.innerText.includes('Both jobs started.')")
        review_screenshots(page, "background-wait")
        (work / "ready2").touch()
        page.wait_for("log.innerText.includes('Second job completed.')")
        (work / "ready1").touch()
        page.wait_for("log.innerText.includes('Both jobs completed.') && !view.state.busy")
        assert len(model.requests) == 4
        for request, n in zip(model.requests[2:], (2, 1)):
            assert f"result-{n}\\n[exit 0" in json.dumps(request["input"])
        assert page.eval("log.querySelectorAll('.you').length") == 1
        assert not page.exceptions
        review_screenshots(page, "background-done")
    finally:
        (work / "ready1").touch()
        (work / "ready2").touch()
        web.stop(httpd, model)
