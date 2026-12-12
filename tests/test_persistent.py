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
    assert cli.main(args) == 0
    cfg, = seen
    assert cfg["reasoning_effort"] == "persistent"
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


def test_compaction_keeps_the_cutoff_out_of_the_summary_request_and_in_the_task(tmp_path):
    srv = FakeResponses([[say("Checkpoint")], [say("Finished")]])
    try:
        h = make_session(tmp_path, srv.url, model=ASTRA, reasoning_effort="persistent",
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
        assert task["input"].count(DEADLINE) == 1
        assert task["tools"][-1] == {"type": "clock"}
    finally:
        srv.close()
