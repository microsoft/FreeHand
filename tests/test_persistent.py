"""Persistent reasoning on the Responses API, with a scripted clock and real local tool calls."""
from __future__ import annotations

import pytest

from fake_providers import _Server
from fake_ws import FakeResponsesWS
from fakes import FakeResponses, call, load_runtime, make_session, meta, say, send_json, send_sse, transcript
from freehand import cli, session
from freehand.runtime import providers
from test_steering import run_and_steer, steerable_agent

ASTRA = "gpt-6.3-astra"
DEADLINE = {"type": "reasoning_deadline", "id": "rd_1", "deadline": "2030-01-02T14:00:00Z", "reason": "activated"}
TIMING = [DEADLINE, {"type": "current_time_reminder", "id": "ctr_1", "current_time": "2030-01-01T14:00:00Z"},
          {"type": "clock_call", "id": "cc_1", "call_id": "clock_1"},
          {"type": "clock_call_output", "id": "cco_1", "call_id": "clock_1", "output": "2030-01-01T14:20:00Z"}]


def test_persistent_is_opt_in_for_astra_responses_only(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    seen = []

    def run(task, cwd, overrides, *args, **kwargs):
        seen.append(session.new_config(cwd, interactive=False, overrides=overrides))
        return 0

    monkeypatch.setattr(cli, "run_print", run)
    args = ["--model", ASTRA, "--effort", "persistent", "-p", "test"]
    assert cli.main(["--persistent-clock", "local", *args]) == 0
    cfg, = seen
    assert cfg["reasoning_effort"] == "persistent"
    assert cfg["persistent_clock"] == "local"
    assert "persistent" in session.model_efforts(cfg)
    assert session.fit_effort("none", session.model_efforts(cfg)) == "low"
    assert session.model_changes(cfg, "gpt-6.2-astra")["reasoning_effort"] == "high"
    assert cli.main(["--provider", "openai-chat", "--api-base", "https://example.invalid/v1", *args]) == 2
    assert cli.main(["--model", "gpt-6.2-astra", "--effort", "persistent", "-p", "test"]) == 2
    assert "takes the reasoning effort" in capsys.readouterr().err
    assert len(seen) == 1


@pytest.mark.parametrize("stream", [True, False])
def test_clock_and_phase_survive_a_tool_round_trip_and_resume(tmp_path, stream):
    progress = {**say("Testing."), "phase": "commentary"}
    srv = FakeResponses([[*TIMING, progress, call("bash", 1, command="echo passed")],
                         [{**say("Done."), "phase": "final_answer"}], [say("OK")]])
    try:
        h = make_session(tmp_path, srv.url, model=ASTRA, reasoning_effort="persistent", stream=stream, max_turns=1)
        mod = load_runtime(h)
        assert mod.Agent(h).run() == 0 and meta(h)["status"] == "stopped_max_turns"
        assert mod.Agent(h).run() == 0 and meta(h)["finish_summary"] == "Done."
        assert meta(h)["tool_calls"] == 1
        assert transcript(h)[-2]["phase"] == "final_answer"
        for req in srv.requests:
            assert req["reasoning"] == {"experimental": {"persistent": {"deadline": "24h"}}}
            assert req["store"] is False and req["include"] == ["reasoning.encrypted_content"]
            assert [t.get("name", t["type"]) for t in req["tools"]] == ["bash", "clock"]
        replay = srv.requests[1]["input"]
        assert replay[1]["encrypted_content"] == "enc0"
        assert replay[2:6] == TIMING
        assert replay[6]["phase"] == "commentary"
        assert replay[7]["call_id"] == replay[8]["call_id"] == "call_bash_1"
        assert replay[8]["type"] == "function_call_output" and "passed" in replay[8]["output"]

        agent = mod.Agent(h)
        agent.start()
        agent.cfg["reasoning_effort"] = "max"
        assert agent.submit("Next") == ("replied", "OK")
        req = srv.requests[-1]
        assert req["reasoning"] == {"effort": "max"} and req["tools"] == agent.tools
        assert not any(it["type"] in providers.Responses.TIMING for it in req["input"])
    finally:
        srv.close()


def test_steering_and_a_new_socket_keep_the_same_deadline(tmp_path):
    srv = FakeResponsesWS([{"output": [DEADLINE, {**say("Starting"), "phase": "commentary"}], "hold": True,
                            "continue": [call("bash", 1, command="echo ok")]}, [say("Done")]])
    try:
        _, agent = steerable_agent(tmp_path, srv.url, model=ASTRA, reasoning_effort="persistent")
        assert run_and_steer(agent, srv, "test", "also check this") == ("replied", "Done")
        first, second = srv.creates
        assert first["reasoning"] == second["reasoning"] == {"experimental": {"persistent": {"deadline": "24h"}}}
        assert first["tools"] == second["tools"] and first["tools"][-1] == {"type": "clock"}
        assert second["input"].count(DEADLINE) == 1 and "also check this" in str(second["input"])
    finally:
        srv.close()


def test_empty_response_retries_with_its_deadline_but_a_new_turn_needs_its_own(tmp_path):
    srv = FakeResponses([[DEADLINE], [say("Done")], [call("bash", 1, command="echo late")]])
    try:
        h = make_session(tmp_path, srv.url, model=ASTRA, reasoning_effort="persistent")
        agent = load_runtime(h).Agent(h)
        agent.start()
        assert agent.submit("First") == ("replied", "Done")
        assert DEADLINE in srv.requests[1]["input"]
        assert agent.submit("Next")[0] == "error"
        assert len(srv.requests) == 3 and not agent.meta["tool_calls"]
    finally:
        srv.close()


@pytest.mark.parametrize("failure", ["incomplete", "expired", "unsupported", "ignored"])
def test_deadline_or_unsupported_connection_stops_without_retrying(tmp_path, failure):
    def respond(handler, k, body):
        if k or failure == "ignored":
            send_json(handler, 200, {"status": "completed", "output": [say("No clock")]})
        elif failure == "unsupported":
            send_json(handler, 400, {"error": {"message": "Unsupported tool type: clock"}})
        elif failure == "expired":
            send_json(handler, 400, {"error": {"code": "reasoning_deadline_exceeded", "message": "Too late"}})
        else:
            send_sse(handler, [{"type": "response.incomplete", "response": {
                "status": "incomplete", "incomplete_details": {"reason": "reasoning_deadline_exceeded"},
                "output": [DEADLINE, say("Partial"), call("bash", 1, command="echo late")]}}])

    srv = _Server(respond)
    try:
        h = make_session(tmp_path, srv.url, model=ASTRA, reasoning_effort="persistent", stream=failure == "incomplete")
        assert load_runtime(h).Agent(h).run() == 1
        assert len(srv.requests) == 1 and not meta(h)["tool_calls"]
        assert "Persistent" in meta(h)["finish_summary"]
        if failure == "incomplete":
            assert "expired" in meta(h)["finish_summary"] and DEADLINE in transcript(h)
    finally:
        srv.close()


@pytest.mark.parametrize("clock", ["hosted", "local"])
def test_compaction_keeps_the_cutoff_out_of_the_summary_request_and_in_the_task(tmp_path, clock):
    srv = FakeResponses([[say("Checkpoint")], [say("Finished")]])
    try:
        h = make_session(tmp_path, srv.url, model=ASTRA, reasoning_effort="persistent", persistent_clock=clock,
                         compaction={"enabled": True, "threshold_tokens": 1000, "keep_recent_tokens": 100})
        agent = load_runtime(h).Agent(h)
        agent.start()
        agent.items = [agent.provider.user([{"type": "input_text", "text": "task"}]), *TIMING,
                       call("bash", 1, command="cat log"), agent.provider.tool_result("call_bash_1", "a" * 10000),
                       call("bash", 2, command="tail log"), agent.provider.tool_result("call_bash_2", "b" * 800)]
        agent.save_transcript()
        assert agent.run_turn() == ("done", "Finished")
        summary, task = srv.requests
        assert not summary["tools"] and summary["reasoning"] == {"effort": "low"}
        if clock == "hosted":
            assert task["input"].count(DEADLINE) == 1
            assert task["tools"][-1] == {"type": "clock"}
        else:
            assert DEADLINE not in task["input"]
            assert providers.utc_time(agent.meta["local_deadline"]) in str(task["input"][-1])
            assert task["tools"][-1]["name"] == "clock_current_time"
    finally:
        srv.close()


@pytest.mark.parametrize("auth,clock", [("chatgpt", "auto"), ("api_key", "local")])
def test_plan_and_gateway_run_the_clock_locally_across_restart(tmp_path, monkeypatch, auth, clock):
    srv = FakeResponses([[call("clock_current_time", 1)], [call("bash", 2, command="echo checked")],
                         [say("Done")], [say("Next")], [say("Ordinary")]])
    try:
        h = make_session(tmp_path, srv.url, model=ASTRA, reasoning_effort="persistent", auth=auth,
                         persistent_clock=clock, max_turns=1, stream=False, max_output_tokens=123)
        mod = load_runtime(h)
        monkeypatch.setattr(mod._auth.Store, "access_token", lambda self, force=False: None)
        start = 1893506400
        for offset in (0, 20, 50):
            monkeypatch.setattr(mod, "now", lambda: start + offset)
            assert mod.Agent(h).run() == 0
            assert meta(h)["local_deadline"] == start + 86400
        assert meta(h)["bash_calls"] == 1 and meta(h)["finish_summary"] == "Done"
        for req in srv.requests:
            assert req["reasoning"] == {"effort": "disabled", "context": "all_turns"}
            assert req["stream"] and "max_output_tokens" not in req
            assert [t["name"] for t in req["tools"]] == ["bash", "clock_current_time"]
            assert req["input"][-1]["role"] == "developer"
            assert providers.utc_time(start + 86400) in str(req["input"][-1])
            assert "Persistent mode" in req["instructions"]
        result, = [i for i in srv.requests[1]["input"] if i["type"] == "function_call_output"]
        assert result["call_id"] == "call_clock_current_time_1" and result["output"] == providers.utc_time(start)
        assert "checked" in str(srv.requests[2]["input"])
        assert providers.utc_time(start + 86400) not in str(transcript(h))

        agent = mod.Agent(h)
        agent.start()
        assert agent.submit("New turn") == ("replied", "Next")
        assert agent.meta["local_deadline"] == start + 50 + 86400
        agent.cfg["reasoning_effort"] = "high"
        assert agent.submit("Ordinary turn") == ("replied", "Ordinary")
        assert "local_deadline" not in agent.meta
        ordinary = srv.requests[-1]
        assert ordinary["reasoning"] == {"effort": "high"} and ordinary["tools"] == agent.tools
        assert "Persistent mode" not in ordinary["instructions"]
    finally:
        srv.close()


@pytest.mark.parametrize("expire", ["response", "hook"])
def test_local_clock_stops_before_late_tools_and_expired_restarts(tmp_path, monkeypatch, expire):
    def late(body):
        if expire == "response":
            monkeypatch.setattr(mod, "now", lambda: 86401)
        return [call("bash", 1, command="echo late")]

    srv = FakeResponses([late])
    try:
        h = make_session(tmp_path, srv.url, model=ASTRA, reasoning_effort="persistent", persistent_clock="local")
        mod = load_runtime(h)
        monkeypatch.setattr(mod, "now", lambda: 1)
        agent = mod.Agent(h)
        if expire == "hook":
            agent.pre_bash_hook = lambda cmd: monkeypatch.setattr(mod, "now", lambda: 86401)
        assert agent.run() == 1
        assert meta(h)["bash_calls"] == 0 and "expired" in meta(h)["finish_summary"]
        assert not providers.Responses().open_calls(transcript(h))
        assert mod.Agent(h).run() == 1 and len(srv.requests) == 1
    finally:
        srv.close()


def test_local_clock_does_not_retry_past_the_deadline(tmp_path):
    def respond(handler, k, body):
        send_json(handler, 429, {"error": {"code": "rate_limit_exceeded"}}, {"Retry-After": "90000"})

    srv = _Server(respond)
    try:
        h = make_session(tmp_path, srv.url, model=ASTRA, reasoning_effort="persistent", persistent_clock="local")
        agent = load_runtime(h).Agent(h)
        agent._sleep = lambda seconds: pytest.fail("retry beyond deadline")
        assert agent.run() == 1 and len(srv.requests) == 1
        assert "expired" in meta(h)["finish_summary"]
    finally:
        srv.close()


def test_local_clock_survives_live_steering_and_websocket_reconnect(tmp_path):
    srv = FakeResponsesWS([{"output": [say("Starting")], "hold": True, "continue": [call("clock_current_time", 1)]},
                           [say("Finished")]])
    try:
        _, agent = steerable_agent(tmp_path, srv.url, model=ASTRA, reasoning_effort="persistent",
                                   persistent_clock="local")
        assert run_and_steer(agent, srv, "Test", "Add this") == ("replied", "Finished")
        first, second = srv.creates
        for request in (first, second):
            assert providers.utc_time(agent.meta["local_deadline"]) in str(request["input"][-1])
            assert request["tools"][-1]["name"] == "clock_current_time"
        assert "Add this" in str(second["input"]) and not srv.http
    finally:
        srv.close()
