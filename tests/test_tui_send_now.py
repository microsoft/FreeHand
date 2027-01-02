"""Send-now in the terminal UI: interrupt the turn and send what is waiting at once."""
from __future__ import annotations

import io
import threading

from prompt_toolkit.output import DummyOutput
from rich.console import Console

from fakes import FakeResponses, call, say
from freehand import session, ui
from repl_driver import Driver, wait_until


def long_job(drv, tmp_path):
    drv.send("run the long job\r")
    wait_until(lambda: (tmp_path / "pid").exists() and (tmp_path / "pid").read_text().strip(), what="the command")


def user_texts(request):
    return [c.get("text", "") for item in request["input"] if item.get("role") == "user" for c in item["content"]]


def assert_sent_now(drv, srv, text):
    drv.wait_idle()
    assert "Interrupted" in drv.out and "Not sent" not in drv.out
    assert drv.app.queued == [] and not drv.app.agent.take_inbox()
    assert len(srv.requests) == 2
    assert user_texts(srv.requests[1])[-1] == text
    assert "Now." in drv.out and drv.out.index(text) < drv.out.index("Now.")


def test_ctrl_x_ctrl_s_sends_a_queued_message_now(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="echo $$ > pid; sleep 30")], [say("Now.")]])
    try:
        session.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        long_job(drv, tmp_path)
        drv.send("answer now\r")
        wait_until(lambda: drv.app.queued == ["answer now"], what="the message to queue")
        drv.send("\x18\x13")
        assert_sent_now(drv, srv, "answer now")
        assert drv.app.prompt.buffer.text == ""
        drv.quit()
    finally:
        srv.close()


def test_ctrl_x_ctrl_s_sends_the_draft_now(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="echo $$ > pid; sleep 30")], [say("Now.")]])
    try:
        session.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        long_job(drv, tmp_path)
        drv.send("draft now")
        wait_until(lambda: drv.app.prompt.buffer.text == "draft now", what="the draft")
        drv.send("\x18\x13")
        assert_sent_now(drv, srv, "draft now")
        assert drv.app.prompt.buffer.text == ""
        assert "draft now" in drv.app.prompt.buffer.history.get_strings()
        drv.quit()
    finally:
        srv.close()


def test_enter_on_an_empty_input_leaves_the_message_waiting_until_the_shortcut(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="echo $$ > pid; sleep 30")], [say("Now.")]])
    try:
        session.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        long_job(drv, tmp_path)
        drv.send("answer now\r")
        wait_until(lambda: drv.app.queued == ["answer now"], what="the message to queue")
        drv.send("\rx")  # The next character confirms Enter has been processed.
        wait_until(lambda: drv.app.prompt.buffer.text == "x", what="the next draft")
        assert drv.app.queued == ["answer now"] and drv.app.busy and not drv.app.stopping
        assert len(srv.requests) == 1 and "Interrupted" not in drv.out
        drv.send("\x7f\x18\x13")
        assert_sent_now(drv, srv, "answer now")
        drv.quit()
    finally:
        srv.close()


def test_plain_esc_still_returns_a_queued_message_without_sending_it(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="echo $$ > pid; sleep 30")]])
    try:
        session.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        buffer = drv.app.prompt.buffer
        long_job(drv, tmp_path)
        drv.send("answer now\r")
        wait_until(lambda: drv.app.queued == ["answer now"], what="the message to queue")
        drv.send("\x1b")
        drv.wait_idle()
        wait_until(lambda: buffer.text == "answer now", what="the message to come back")
        assert "Not sent" in drv.out and len(srv.requests) == 1
        buffer.reset()
        drv.quit()
    finally:
        srv.close()


def test_esc_overrules_a_send_now_that_has_not_stopped_the_turn_yet(tmp_path, monkeypatch):
    srv = FakeResponses([[call("bash", 1, command="echo $$ > pid; sleep 30")]])
    try:
        session.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        buffer = drv.app.prompt.buffer
        long_job(drv, tmp_path)
        drv.send("answer now\r")
        wait_until(lambda: drv.app.queued == ["answer now"], what="the message to queue")
        with monkeypatch.context() as patch:
            patch.setattr(drv.app.agent, "cancel", lambda: None)          # the command is slow to die
            drv.send("\x18\x13")
            wait_until(lambda: drv.app.send_now_requested, what="the send-now")
        drv.send("\x1b")
        drv.wait_idle()
        wait_until(lambda: buffer.text == "answer now", what="the message to come back")
        assert "Not sent" in drv.out and len(srv.requests) == 1
        buffer.reset()
        drv.quit()
    finally:
        srv.close()


def test_ctrl_x_ctrl_s_sends_a_message_now_during_a_streamed_reply(tmp_path):
    long_reply = "a long streaming reply " * 30
    hold = threading.Event()                  # the turn is still running however slow the machine is
    srv = FakeResponses([[say(long_reply)], [say("Now.")]], hold=hold)
    try:
        session.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        drv.send("write a long reply\r")
        wait_until(lambda: "a long streaming reply" in drv.out, what="the streamed reply")
        drv.send("answer now\r")
        wait_until(lambda: drv.app.queued == ["answer now"], what="the message to queue")
        drv.send("\x18\x13")
        assert_sent_now(drv, srv, "answer now")
        drv.quit()
    finally:
        hold.set()
        srv.close()


def test_a_send_now_cancel_landing_after_a_finished_turn_does_not_kill_the_followup(tmp_path):
    hold = threading.Event()
    srv = FakeResponses([[say("First.")], [say("Now.")]], hold=hold)
    try:
        session.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        app = drv.app
        original_send = app.send
        followup_stopping = []

        def cancel_after_first_send(text, images=None):
            if text == "answer now":
                followup_stopping.append(app.stopping)
            sent = original_send(text, images)
            if text == "write first" and sent:
                app.send_now("")
            return sent

        app.send = cancel_after_first_send
        drv.send("write first\r")
        wait_until(lambda: "First." in drv.out, what="the first reply to stream")
        app.handle("answer now")
        wait_until(lambda: app.queued == ["answer now"], what="the message to queue")
        hold.set()
        drv.wait_idle()
        assert len(srv.requests) == 2 and user_texts(srv.requests[1])[-1] == "answer now"
        assert "Interrupted" not in drv.out and "Now." in drv.out
        assert not app.send_now_requested
        drv.quit()
        assert followup_stopping == [False]
    finally:
        hold.set()
        srv.close()


def interactive(tmp_path):
    return ui.Interactive(session.create(tmp_path, interactive=True), tmp_path, pt_output=DummyOutput(),
                          console=Console(file=io.StringIO(), width=100))


def test_send_now_when_idle_or_with_nothing_waiting_returns_false(tmp_path):
    app = interactive(tmp_path)
    assert app.send_now("hi") is False
    assert not app.busy and app.worker is None
    app.busy = True
    assert app.send_now("") is False


def test_send_now_clears_a_draft_that_starts_a_new_turn_during_submission(tmp_path):
    app = interactive(tmp_path)
    app.busy = True
    flashes, started = [], []
    app.flash = flashes.append
    app.start_turn = lambda text, images: started.append(text)
    compose = app.compose

    def finish_during_compose(text):
        app.busy = False
        return compose(text)

    app.compose = finish_during_compose
    taken = app.send_now("draft now")
    assert started == ["draft now"]
    assert taken and not flashes


def test_send_now_clears_a_draft_already_taken_by_the_worker(tmp_path):
    app = interactive(tmp_path)
    app.busy = True
    flashes = []
    app.flash = flashes.append
    handle = app.handle

    def take_before_return(text):
        result = handle(text)
        with app.queue_lock:
            assert app._take_pending()[0] == [text]
        return result

    app.handle = take_before_return
    assert app.send_now("draft now") is True
    assert not flashes and not app.stopping
