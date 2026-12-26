"""One pre_turn notification per accepted turn, independent of how many requests it takes."""
import io
import json

import pytest
from rich.console import Console

from fakes import FakeResponses, call, make_session, say
from freehand import control, hooks, session, ui
from freehand.runtime.agent import Agent, SessionBusy


def test_pre_turn_on_headless_task_and_resume_not_tool_continuation(tmp_path):
    # The hook's output and exit status must not become a message or veto the turn.
    session.save_setting("hooks", {"pre_turn": "cat >> starts.jsonl; echo hook-output; exit 1"})
    srv = FakeResponses([[call("bash", 1, command="echo hello")], [say("done")], [say("again")]])
    try:
        d = make_session(tmp_path, srv.url, auth="none")
        cwd = tmp_path / "work"
        console = Console(file=io.StringIO())
        expected = {"event": "pre_turn", "session": d.name, "cwd": str(cwd)}
        for count, (message, reply) in enumerate([(None, "done"), ("follow-up", "again")], 1):
            assert ui.run_headless(d, console=console, message=message) == (0, reply)
            lines = (cwd / "starts.jsonl").read_text(encoding="utf-8").splitlines()
            assert [json.loads(line) for line in lines] == [expected] * count
        assert len(srv.requests) == 3
        assert "hook-output" not in json.dumps(srv.requests)
    finally:
        srv.close()


@pytest.mark.parametrize("frontend", ["terminal", "controller"])
def test_pre_turn_precedes_unanswered_request_and_is_not_retried(tmp_path, monkeypatch, frontend):
    events = []

    def record(event, payload, **kwargs):
        events.append((event, payload["status"]) if event == "post_turn" else event)

    def timeout(*args):
        events.append("send")
        raise TimeoutError("silent server")

    monkeypatch.setattr(hooks, "run_event", record)
    cwd = tmp_path / "work"
    cwd.mkdir()
    d = session.create(cwd, interactive=True, overrides={
        "api_base": "https://example.invalid", "auth": "none", "request_max_retries": 1,
        "stream_max_retries": 0, "unbounded_connection_retries": False,
    })
    if frontend == "terminal":
        app = ui.Interactive(d, cwd, console=Console(file=io.StringIO()))
        start = app.start_turn
    else:
        app = control.Controller(d, cwd)
        start = app.send
    monkeypatch.setattr(app.agent.provider, "send", timeout)
    monkeypatch.setattr(app.agent, "_sleep", lambda seconds: None)
    try:
        start("hello")
        app.worker.join(5)
        assert not app.worker.is_alive()
        assert events == ["on_session_start", "pre_turn", "send", "send", ("post_turn", "error")]
    finally:
        if frontend == "controller":
            app.closed = True


def test_pre_turn_before_budget_stop_but_not_on_context_only_or_busy(tmp_path):
    d = make_session(tmp_path, "https://example.invalid", max_cost_usd=0)
    agent = Agent(d)
    agent.start()
    starts = []

    def broken_hook():
        starts.append("start")
        raise RuntimeError("notification failed")

    agent.pre_turn_hook = broken_hook
    agent.add_user_context("context only")
    with Agent(d)._session_lock(), pytest.raises(SessionBusy):
        agent.submit("rejected")
    assert not starts
    assert agent.submit("accepted")[0] == "stopped_max_cost"
    assert starts == ["start"]
