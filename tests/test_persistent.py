"""Persistent reasoning on the Responses API, with a scripted clock and real local tool calls."""
from __future__ import annotations

import base64
import threading

import pytest

from fake_providers import _Server
from fake_ws import FakeResponsesWS
from fakes import FakeResponses, call, load_runtime, make_session, meta, say, send_json, send_sse, transcript
from freehand import cli, session
from freehand.runtime import providers
from test_anthropic_images import PNG
from test_steering import run_and_steer, steerable_agent

ASTRA = "gpt-6.3-astra"
DEADLINE = {"type": "reasoning_deadline", "id": "rd_1", "deadline": "2030-01-02T14:00:00Z", "reason": "activated"}
TIMING = [DEADLINE, {"type": "current_time_reminder", "id": "ctr_1", "current_time": "2030-01-01T14:00:00Z"},
          {"type": "clock_call", "id": "cc_1", "call_id": "clock_1"},
          {"type": "clock_call_output", "id": "cco_1", "call_id": "clock_1", "output": "2030-01-01T14:20:00Z"}]


def clock_call(name, k, **args):
    return {**call(name, k, **args), "namespace": "clock"}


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


@pytest.mark.parametrize("clock", ["hosted", "local"])
def test_persistent_tool_continuation_replays_the_original_image(tmp_path, clock):
    def inspect(body):
        image.unlink()
        return ([DEADLINE] if clock == "hosted" else []) + [call("bash", 1, command="echo checked")]

    srv = FakeResponses([inspect, [say("Done")]])
    try:
        h = make_session(tmp_path, srv.url, model=ASTRA, reasoning_effort="persistent", persistent_clock=clock)
        image = tmp_path / "work" / "plot.png"
        image.write_bytes(PNG)
        agent = load_runtime(h).Agent(h)
        agent.start()
        assert agent.submit("Inspect", [{"type": "input_image", "image_url": image.name}]) == ("replied", "Done")
        first, followup = srv.requests
        expected = "data:image/png;base64," + base64.b64encode(PNG).decode()
        for req in (first, followup):
            assert req["input"][0]["content"][1]["image_url"] == expected
        assert (DEADLINE in followup["input"]) == (clock == "hosted")
        assert transcript(h)[0]["content"][1]["image_url"].startswith("freehand-image:")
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
            assert task["tools"][-1]["name"] == "clock"
    finally:
        srv.close()


@pytest.mark.parametrize("auth,clock", [("chatgpt", "auto"), ("api_key", "local")])
def test_plan_and_gateway_run_the_clock_locally_across_restart(tmp_path, monkeypatch, auth, clock):
    srv = FakeResponses([[clock_call("curr_time", 1)], [call("bash", 2, command="echo checked")],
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
            assert [t["name"] for t in req["tools"]] == ["bash", "clock"]
            assert req["input"][-1]["role"] == "developer"
            assert providers.utc_time(start + 86400) in str(req["input"][-1])
            assert "Persistent mode" in req["instructions"]
        result, = [i for i in srv.requests[1]["input"] if i["type"] == "function_call_output"]
        assert result["call_id"] == "call_curr_time_1" and result["output"] == providers.time_reminder(start)
        assert any(i.get("namespace") == "clock" and i["name"] == "curr_time" for i in srv.requests[1]["input"])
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


def test_local_budget_rolls_forward_from_the_next_request_and_preserves_limits(tmp_path, monkeypatch):
    start = 1893506400
    offsets = [0, 43199, 43200, 43201, 200000, 200001]
    srv = FakeResponses([[clock_call("curr_time", i)] for i in range(len(offsets))])
    try:
        h = make_session(tmp_path, srv.url, model=ASTRA, reasoning_effort="persistent", persistent_clock="local",
                         max_turns=len(offsets))
        mod = load_runtime(h)
        times = iter(offsets)
        current = start
        monkeypatch.setattr(mod, "now", lambda: current)
        agent = mod.Agent(h)

        def step(kind, data):
            nonlocal current
            if kind == "model_call":
                current = start + next(times)

        agent.observer = step
        assert agent.run() == 0
        assert meta(h)["status"] == "stopped_max_turns"
        assert meta(h)["model_calls"] == len(srv.requests) == len(offsets)
        for req, offset, anchor in zip(srv.requests, offsets, [0, 0, 43200, 43200, 200000, 200000]):
            reminder = req["input"][-1]["content"][0]["text"]
            assert providers.utc_time(start + anchor + 86400) in reminder
            assert providers.time_reminder(start + offset) in reminder
        assert meta(h)["local_deadline"] == start + 200000 + 86400
        assert meta(h)["elapsed_s"] == 200001
    finally:
        srv.close()


def test_clock_namespace_is_preserved_without_dispatching_foreign_tools_as_bash():
    items = [clock_call("curr_time", 1), {**call("bash", 2), "namespace": "other"}, call("bash", 3)]
    kept, calls, _ = providers.Responses().digest({"output": items})
    assert kept == items
    assert [c["name"] for c in calls] == ["clock.curr_time", "other.bash", "bash"]


def test_local_clock_renews_on_retry_without_resetting_the_retry_limit(tmp_path, monkeypatch):
    def respond(handler, k, body):
        send_json(handler, 429, {"error": {"code": "rate_limit_exceeded"}}, {"Retry-After": "43200"})

    current = 1000

    def advance(wait):
        nonlocal current
        current += wait

    srv = _Server(respond)
    try:
        h = make_session(tmp_path, srv.url, model=ASTRA, reasoning_effort="persistent",
                         persistent_clock="local", stream_max_retries=1)
        mod = load_runtime(h)
        monkeypatch.setattr(mod, "now", lambda: current)
        agent = mod.Agent(h)
        agent._sleep = advance
        assert agent.run() == 1
        first, second = srv.requests
        assert providers.utc_time(1000 + 86400) in str(first["input"][-1])
        assert providers.utc_time(1000 + 43200 + 86400) in str(second["input"][-1])
        assert meta(h)["throttle_wait_s"] == 43200
    finally:
        srv.close()


@pytest.mark.parametrize("args", [{}, {"duration_ms": True}, {"duration_ms": 0}, {"duration_ms": 0.5},
                                  {"duration_ms": "2"}, {"duration_ms": 43200001}, {"duration_ms": 1, "x": 2}])
def test_sleep_rejects_invalid_durations(tmp_path, args):
    mod = load_runtime(tmp_path / "s")
    assert "duration_ms" in mod.invalid_arguments("clock.sleep", args)
    assert mod.invalid_arguments("clock.sleep", {"duration_ms": 1}) is None
    assert mod.invalid_arguments("clock.sleep", {"duration_ms": 43200000}) is None


@pytest.mark.parametrize("wake", ["timer", "pending", "steer", "cancel"])
def test_local_sleep_wakes_without_polling_or_losing_input(tmp_path, monkeypatch, wake):
    ms = 1 if wake == "timer" else 43200000
    srv = FakeResponses([[clock_call("sleep", 1, duration_ms=ms)], [say("Done")]])
    try:
        h = make_session(tmp_path, srv.url, model=ASTRA, reasoning_effort="persistent", persistent_clock="local")
        mod = load_runtime(h)
        agent = mod.Agent(h)
        agent.start()
        waiting = threading.Event()
        original = agent._inbox_lock.wait

        def wait(timeout):
            waiting.set()
            return original(timeout)

        monkeypatch.setattr(agent._inbox_lock, "wait", wait)
        if wake == "pending":
            agent.observer = lambda kind, data: agent.queue_message("Wake up") if kind == "tool_start" else None
        outcomes = []

        def submit():
            try:
                outcomes.append(agent.submit("Monitor"))
            except mod.Cancelled:
                outcomes.append("cancelled")

        worker = threading.Thread(target=submit, daemon=True)
        worker.start()
        try:
            if wake in ("steer", "cancel"):
                assert waiting.wait(5) and len(srv.requests) == 1
                if wake == "cancel":
                    agent.cancel()
                else:
                    agent.queue_message("Wake up")
            worker.join(5)
            assert not worker.is_alive()
        finally:
            if worker.is_alive():
                agent.cancel()
                worker.join(5)
        if wake == "cancel":
            assert outcomes == ["cancelled"] and len(srv.requests) == 1
            assert not agent.provider.open_calls(transcript(h))
            return
        assert outcomes == [("replied", "Done")] and len(srv.requests) == 2
        replay = srv.requests[1]["input"]
        result, = [it for it in replay if it.get("type") == "function_call_output"]
        assert "Wall time:" in result["output"] and result["call_id"] == "call_sleep_1"
        if wake == "timer":
            assert "Sleep completed" in result["output"]
        else:
            assert "interrupted by new input" in result["output"]
            assert str(replay).count("Wake up") == 1 and agent.take_inbox() == []
            assert waiting.is_set() == (wake == "steer")
    finally:
        srv.close()


def test_local_clock_survives_live_steering_and_websocket_reconnect(tmp_path):
    srv = FakeResponsesWS([{"output": [say("Starting")], "hold": True, "continue": [clock_call("curr_time", 1)]},
                           [say("Finished")]])
    try:
        _, agent = steerable_agent(tmp_path, srv.url, model=ASTRA, reasoning_effort="persistent",
                                   persistent_clock="local")
        assert run_and_steer(agent, srv, "Test", "Add this") == ("replied", "Finished")
        first, second = srv.creates
        for request in (first, second):
            assert providers.utc_time(agent.meta["local_deadline"]) in str(request["input"][-1])
            assert request["tools"][-1]["name"] == "clock"
        assert "Add this" in str(second["input"]) and not srv.http
    finally:
        srv.close()
