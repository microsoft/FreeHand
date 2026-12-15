"""Session goals: use real loop, tool pairing and persistence with scripted local providers only."""
from __future__ import annotations

import json

import pytest

from fake_providers import FakeAnthropic, FakeChat, text, tool_use
from fakes import FakeResponses, call, make_session, say, transcript
from freehand import control, session, ui
from freehand.runtime import goals, providers
from freehand.runtime.agent import Agent, Cancelled, ModelError
from repl_driver import Driver, wait_until
from test_server import Client


def complete(n=1):
    return call("update_goal", n, status="complete", reason="All tests passed.")


def start(tmp_path, srv, **config):
    agent = Agent(make_session(tmp_path, srv.url, **config))
    agent.log_to_stderr = False
    agent.start()
    return agent


@pytest.fixture
def srv():
    fake = FakeResponses([])
    yield fake
    fake.close()


def test_goal_tools_continuation_final_report_and_return_to_normal(tmp_path, srv):
    srv.script = [[say("Drafted it.")], [call("get_goal", 1)],
                  [call("bash", 2, command="printf 'done' > result")], [complete(3)],
                  [say("Finished.")], [say("Ordinary answer.")]]
    a = start(tmp_path, srv)
    assert a.submit("/goal write and test", goal="write and test") == ("replied", "Finished.")
    assert (tmp_path / "work" / "result").read_text() == "done"
    assert len(srv.requests) == 5
    assert all([t["name"] for t in r["tools"]] == ["bash", "get_goal", "update_goal"] for r in srv.requests[:4])
    assert srv.requests[4]["tools"] == []
    assert "goal turn 2" in json.dumps(srv.requests[1]["input"])
    tools = [i for i in transcript(a.h) if i.get("type") == "function_call_output"]
    state = json.loads(tools[0]["output"])
    assert state["objective"] == "write and test" and state["status"] == "active"
    assert state["tokens_used"] == 301
    assert json.loads(tools[-1]["output"])["status"] == "complete"
    assert a.read_goal()["tokens_used"] == 760
    assert a.read_goal()["status"] == "complete" and a.read_goal()["steps"] == 5
    assert not a.provider.open_calls(a.items) and a.active_goal is None
    assert a.submit("unrelated") == ("replied", "Ordinary answer.")
    assert len(srv.requests) == 6 and [t["name"] for t in srv.requests[-1]["tools"]] == ["bash"]
    assert "No unfinished goal" in a.goal_command("resume", False, a.cancel)


@pytest.mark.parametrize("provider", [providers.CHAT, providers.ANTHROPIC])
def test_non_responses_providers(tmp_path, provider):
    if provider == providers.CHAT:
        fake = FakeChat([{"tool_calls": [("update_goal", {"status": "complete"})]}, {"content": "Done"}])
    else:
        fake = FakeAnthropic([[tool_use("update_goal", 1, status="complete")], [text("Done")]])
    try:
        a = start(tmp_path, fake, provider=provider)
        a.credentials = lambda force_refresh=False: ("test-key", "api_key")
        assert a.submit("/goal verify", goal="verify") == ("replied", "Done")
        assert a.read_goal()["status"] == "complete" and not a.provider.open_calls(a.items)
        assert not fake.requests[-1]["tools"] and len(fake.requests) == 2
    finally:
        fake.close()


def test_legacy_resume_can_pass_both_previous_caps_without_a_reviewer(tmp_path, srv):
    a = start(tmp_path, srv, max_turns=None)
    a.save_goal({"objective": "Original goal", "checks": 4, "steps": 100, "status": "paused",
                 "reason": "Goal step limit (100) reached"})
    srv.script = [[say(f"Reached milestone {n}")] for n in range(102)] + [[complete()], [say("All done")]]
    assert a.submit("/goal resume", goal="resume") == ("replied", "All done")
    assert len(srv.requests) == 104 and a.read_goal()["steps"] == 204
    assert "Original goal" in str(srv.requests[0]["input"]) and a.read_goal()["status"] == "complete"
    assert not a.read_goal().get("token_budget") and not a.read_goal().get("step_budget")


@pytest.mark.parametrize("bad", ["--steps 0 test", "--steps -4 test", "--steps 10", "--tokens x test",
                                 "--unknown 10 test", "resume --tokens", "resume --steps 3 something",
                                 "--steps 5 --steps 6 test"])
def test_bad_options_never_send_a_message_or_replace_a_goal(tmp_path, srv, bad):
    a = start(tmp_path, srv)
    a.save_goal({"objective": "Do not lose this", "status": "paused", "steps": 6})
    assert "Use /goal" in a.goal_command(bad, False, a.cancel)
    assert not srv.requests and a.read_goal()["objective"] == "Do not lose this"


def test_step_budget_resume_edit_and_clear_with_session_lock(tmp_path, srv):
    srv.script = [[say("Draft")], [say("More")], [say("hello")], [say("Another")], [say("Next")],
                  [complete()], [say("Done")]]
    a = start(tmp_path, srv)
    arg = '--steps 2 Work with "quotes"\nand spaces'
    assert a.submit("/goal " + arg, goal=arg)[0] == "stopped_goal_limit"
    assert len(srv.requests) == 2 and a.read_goal()["status"] == "paused"
    assert a.read_goal()["objective"] == 'Work with "quotes"\nand spaces'
    assert "goal turn 3" not in str(transcript(a.h))
    b = Agent(a.h)
    b.start()
    assert b.submit("question") == ("replied", "hello") and len(srv.requests) == 3
    assert a.read_goal()["tokens_used"] == 301
    assert "unfinished" in b.goal_command("replace it", False, b.cancel)
    assert "edited" in b.goal_command("edit updated objective", False, b.cancel)
    assert b.submit("/goal resume", goal="resume")[0] == "stopped_goal_limit"
    assert "updated objective" in str(srv.requests[3]["input"][-1])
    assert len(srv.requests) == 5 and b.read_goal()["steps"] == 4
    assert b.submit("/goal resume --steps unlimited", goal="resume --steps unlimited") == ("replied", "Done")
    assert not a.read_goal()["step_budget"] and a.read_goal()["steps"] == 6
    with b._session_lock():
        assert "already running" in a.goal_command("clear", False, a.cancel)
    assert "cleared" in a.goal_command("clear", False, a.cancel)
    assert not b.read_goal() and len(srv.requests) == 7


def test_token_budget_counts_uncached_input_and_output_across_resumes(tmp_path, srv):
    srv.script = [[call("get_goal", 1)], [call("bash", 2, command="touch forbidden")],
                  [say("Other work")], [complete()], [say("Finished")]]
    a = start(tmp_path, srv)
    assert a.submit("/goal --tokens 300 task", goal="--tokens 300 task")[0] == "stopped_goal_budget"
    assert a.read_goal()["tokens_used"] == 301 and a.read_goal()["status"] == "budget_limited"
    assert "remaining_tokens" in str(srv.requests[1]["input"])
    assert not (tmp_path / "work" / "forbidden").exists() and not a.provider.open_calls(a.items)
    assert a.submit("other") == ("replied", "Other work")
    assert "higher total" in a.goal_command("resume", False, a.cancel)
    assert a.goal_command("resume --tokens 700", False, a.cancel) is None
    assert a.submit("/goal resume --tokens 700", goal="resume --tokens 700") == ("replied", "Finished")
    assert a.read_goal()["tokens_used"] == 301 + 153 + 154 and a.read_goal()["token_budget"] == 700
    assert "608/700 tokens" in a.goal_status()


@pytest.mark.parametrize("cfg, count", [({"max_turns": 2}, 2), ({"max_cost_usd": 0.001}, 1)])
def test_session_limits_are_never_overridden(tmp_path, srv, cfg, count):
    srv.script = [[say("First")], [say("Second")], [say("Should not run")]]
    a = start(tmp_path, srv, **cfg)
    status, note = a.submit("/goal --steps unlimited test", goal="--steps unlimited test")
    assert status.startswith("stopped_max_") and a.read_goal()["status"] == "paused"
    assert len(srv.requests) == count and note.count("Goal paused") == 1


def test_three_turn_blocker_audit_and_fresh_resume(tmp_path, srv):
    srv.script = [[call("update_goal", n, status="blocked", reason="Need a decision.")] for n in range(4)]
    srv.script += [[complete(5)], [say("Solved")]]
    a = start(tmp_path, srv)
    assert a.submit("/goal test", goal="test")[0] == "stopped_goal_blocked"
    assert len(srv.requests) == 3 and a.read_goal()["status"] == "blocked"
    assert a.submit("/goal resume", goal="resume") == ("replied", "Solved")
    assert len(srv.requests) == 6 and a.read_goal()["status"] == "complete"


@pytest.mark.parametrize("failure", [False, True])
def test_repeated_non_progress_pauses_and_never_claims_success(tmp_path, srv, failure):
    a = start(tmp_path, srv)
    srv.script = [[call("bash", k, command="false", description=str(k))] if failure else [say("still going")]
                  for k in range(4)]
    status, note = a.submit("/goal test", goal="test")
    assert len(srv.requests) == 3 and status == "stopped_goal_stalled" and "No progress" in note
    assert a.read_goal()["status"] == "paused" and not a.provider.open_calls(a.items)


def test_live_polling_and_changed_evidence_do_not_stall(tmp_path, srv):
    a = start(tmp_path, srv)
    srv.script = [[call("bash", k, command="printf running")] for k in range(5)]
    srv.script += [[call("bash", k + 10, command=f"echo {k}; false")] for k in range(4)]
    srv.script += [[complete(20)], [say("Ready")]]
    assert a.submit("/goal test", goal="test") == ("replied", "Ready")
    assert a.read_goal()["status"] == "complete"


def test_unapproved_transition_and_post_completion_actions_cannot_run(tmp_path, srv):
    srv.script = [[call("update_goal", 1, status="complete", token_budget=3)],
                  [call("update_goal", 2, status="active")], [complete(3)], [call("bash", 4, command="touch bad")]]
    a = start(tmp_path, srv)
    a.submit("/goal test", goal="test")
    assert len(srv.requests) == 4 and not a.read_goal().get("token_budget")
    assert not (tmp_path / "work" / "bad").exists() and not a.provider.open_calls(a.items)


@pytest.mark.parametrize("error", [Cancelled(), ModelError(400, "failed")])
def test_cancel_and_errors_do_not_leak_into_next_turn(tmp_path, srv, error):
    a = start(tmp_path, srv)
    original = a.call_model

    def fail():
        raise error

    a.call_model = fail
    if isinstance(error, Cancelled):
        with pytest.raises(Cancelled):
            a.submit("/goal test", goal="test")
    else:
        assert a.submit("/goal test", goal="test")[0] == "error"
    assert a.read_goal()["status"] == "paused" and a.active_goal is None
    a.call_model = original
    srv.script = [[say("Hi")]]
    assert a.submit("hi") == ("replied", "Hi") and len(srv.requests) == 1


def test_repl_only_one_budget_pause_then_edit_and_resume(tmp_path, srv):
    session.save_setting("api_base", srv.url)
    srv.script = [[say("draft")], [complete()], [say("Finished")]]
    drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
    try:
        drv.turn("/goal --steps 1 Verify work")
        assert drv.out.count("Step budget reached") == 1 and "stopped_goal_limit" not in drv.out
        drv.send("/goal edit\r")
        wait_until(lambda: drv.app.prompt.buffer.text == "/goal edit Verify work", what="edit objective")
        drv.send(" again\r")
        wait_until(lambda: "Goal edited" in drv.out)
        assert len(srv.requests) == 1
        drv.turn("/goal resume --steps 2")
        assert "Goal complete" in drv.out and "Verify work again" in str(srv.requests[1]["input"])
    finally:
        drv.quit()


def test_repl_goal_pause_status_resume_and_literal(tmp_path, srv):
    srv.script = [[call("bash", 1, command="sleep 20")], [complete()], [say("Fixed")], [say("Literal")]]
    session.save_setting("api_base", srv.url)
    d = session.create(tmp_path, interactive=True)
    drv = Driver(d, tmp_path)
    assert "/goal" in ui.COMMANDS
    drv.send("/goal\r")
    wait_until(lambda: "No goal set" in drv.out, what="local status")
    drv.send("/goal Fix tests\r")
    wait_until(lambda: drv.app.agent._proc is not None, what="working on goal")
    drv.send("/goal status\r")
    wait_until(lambda: "Goal active" in drv.out, what="live goal status")
    drv.send("/goal pause\r")
    drv.wait_idle(timeout=5)
    assert drv.app.agent.read_goal()["status"] == "paused" and len(srv.requests) == 1
    drv.quit()
    drv = Driver(d, tmp_path)
    drv.turn("/goal resume")
    assert "Goal complete" in drv.out and len(srv.requests) == 3
    assert not Agent(session.fork(d)).read_goal()
    drv.send("/goal clear\r")
    wait_until(lambda: "Goal cleared" in drv.out)
    drv.turn(" /goal literal")
    assert len(srv.requests) == 4 and not drv.app.agent.read_goal()
    drv.quit()


def test_web_lists_and_runs_goal_but_never_expands_a_macro_into_one(tmp_path, isolated_home, srv):
    srv.script = [[complete()], [say("Done")], [say("Not a command")]]
    client = Client(tmp_path / "project")
    try:
        session.save_setting("api_base", srv.url)
        session.set_trust(client.hub.cwd, True)
        commands = isolated_home / "commands"
        commands.mkdir(parents=True)
        (commands / "goal.md").write_text("Shadowed")
        (commands / "other.md").write_text("/goal not a command")
        matches = [c for c in client.request("/api/commands")[1]["commands"] if c["name"] == "goal"]
        assert len(matches) == 1 and matches[0]["kind"] == "builtin"
        sid = client.request("/api/sessions", {})[1]["id"]
        url = f"/api/sessions/{sid}/message"
        c = client.hub.controller(sid)
        assert client.request(url, {"text": "/goal verify"})[1]["result"] == "started"
        wait_until(lambda: not c.busy, what="web goal")
        assert "Goal complete" in client.request(url, {"text": "/goal"})[1]["note"]
        assert [e["status"] for e in control.history(c.dir) if e["type"] == "goal"] == ["active", "complete"]
        assert client.request(url, {"text": "/goal clear"})[1]["result"] == "notice"
        client.request(url, {"text": "/other"})
        wait_until(lambda: not c.busy)
        assert not c.agent.read_goal() and len(srv.requests) == 3
    finally:
        client.close()


def test_refusal_ends_goal_without_retry(tmp_path, srv):
    refusal = {"type": "message", "role": "assistant", "content": [{"type": "refusal", "refusal": "declined"}]}
    srv.script = [[refusal]]
    a = start(tmp_path, srv)
    a.submit("/goal test", goal="test")
    assert a.read_goal()["status"] == "blocked" and len(srv.requests) == 1
    assert a.active_goal is None


def test_reopened_running_checkpoint_needs_an_explicit_resume(tmp_path):
    a = Agent(tmp_path)
    a.save_goal({"objective": "A task", "steps": 3, "checks": 1, "status": "checking"})
    b = Agent(tmp_path)
    with a._session_lock():
        assert "Goal checking" in b.goal_status()
    assert "Goal paused" in b.goal_status() and "/goal resume" in b.goal_status()
    assert b.active_goal is None and not b.meta["model_calls"]


def test_interrupted_final_report_does_not_restart_completed_goal(tmp_path, srv):
    a = start(tmp_path, srv)
    srv.script = [[complete()]]
    original = a.call_model

    def cancel_report():
        if a.active_goal.outcome:
            assert a.read_goal()["status"] == "complete"
            raise Cancelled
        return original()

    a.call_model = cancel_report
    with pytest.raises(Cancelled):
        a.submit("/goal work", goal="work")
    assert a.read_goal()["status"] == "complete" and not a.provider.open_calls(a.items)
    assert "No unfinished goal" in a.goal_command("resume", False, a.cancel)


def test_explicit_user_limits_can_be_removed_without_losing_usage():
    saved = {"objective": "a task", "status": "budget_limited", "tokens_used": 70, "token_budget": 60,
             "step_budget": 2, "steps": 2}
    state, resume = goals.prepare("resume --tokens unlimited --steps unlimited", saved)
    assert resume and state["tokens_used"] == 70 and not state["step_budget"] and not state["token_budget"]
    assert saved["step_budget"] == 2 and saved["token_budget"] == 60


def test_goal_clock_counts_only_active_work(tmp_path, srv, monkeypatch):
    from types import SimpleNamespace
    clock = [100.0]
    monkeypatch.setattr(goals, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    def after_work(_):
        clock[0] += 11
        return [say("End of step")]

    srv.script = [after_work, after_work]
    a = start(tmp_path, srv)
    a.submit("/goal --steps 1 test", goal="--steps 1 test")
    assert a.read_goal()["time_used_seconds"] == 11
    clock[0] += 300
    a.submit("/goal resume", goal="resume")
    assert a.read_goal()["time_used_seconds"] == 22


def test_no_extra_report_when_complete_at_budget(tmp_path, srv):
    a = start(tmp_path, srv)
    srv.script = [[complete()]]
    assert a.submit("/goal --steps 1 work", goal="--steps 1 work") == ("replied", "All tests passed.")
    assert a.read_goal()["status"] == "complete" and len(srv.requests) == 1
