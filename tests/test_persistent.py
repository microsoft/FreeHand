"""Provider-managed Persistent reasoning; no real API, clock or timeouts."""
from __future__ import annotations

import json

import pytest

from fake_ws import FakeResponsesWS
from fakes import FakeResponses, call, expected_prompt, load_runtime, make_session, say, transcript
from freehand import cli, session
from freehand.runtime import auth, providers

MODEL = "gpt-6.3-astra"
DEADLINE = {"type": "reasoning_deadline", "id": "rd_1", "deadline": "2026-12-08T14:00:00Z", "reason": "activated"}
TIMING = [DEADLINE, {"type": "current_time_reminder", "id": "ctr_1", "current_time": "2026-12-07T14:00:00Z"},
          {"type": "clock_call", "id": "cc_1", "call_id": "clock_1"},
          {"type": "clock_call_output", "id": "cco_1", "call_id": "clock_1", "output": "2026-12-07T14:20:00Z"}]


def test_picker_and_cli_limit_persistent_to_native_connections(tmp_path, monkeypatch):
    cfg = session.new_config(tmp_path, interactive=True, overrides={"model": MODEL})
    assert session.model_efforts(cfg)[-1] == "persistent"
    assert session.model_efforts(cfg, "gpt-6.2-astra") == session.model_efforts(cfg)[:-1]
    for other in ({"auth": "chatgpt"}, {"provider": providers.CHAT}, {"api_base": "https://gateway.example/v1"},
                  {"gateway": {"api_base": providers.Responses.api_base}}):
        assert "persistent" not in session.model_efforts({**cfg, **other})
    monkeypatch.setattr(cli, "run_print", lambda task, cwd, overrides, *a, **kw:
                        int(overrides["reasoning_effort"] != "persistent"))
    args = ["--model", MODEL, "--effort", "persistent", "-p", "verify"]
    assert cli.main(args) == 0
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    assert "persistent" not in session.model_efforts(cfg)
    assert "persistent" in session.model_efforts({**cfg, "auth": "api_key"})
    assert cli.main(args) == 2


def native(tmp_path, monkeypatch, url, **settings):
    h = make_session(tmp_path, url, model=MODEL, reasoning_effort="persistent", auth="api_key", **settings)
    mod = load_runtime(h)
    monkeypatch.setattr(mod._providers.Responses, "api_base", url)
    monkeypatch.setattr(mod.Agent, "credentials", lambda self, force_refresh=False: (None, "api_key"))
    return h, mod


@pytest.mark.parametrize("transport", ["sse", "json", "websocket"])
def test_native_clock_replay_after_bash(tmp_path, monkeypatch, transport):
    script = [[*TIMING, {**say("Checking"), "phase": "commentary"}, call("bash", 1, command="echo done")],
              [call("bash", 2, command="echo again")], [{**say("Finished"), "phase": "final_answer"}]]
    ws = transport == "websocket"
    server = FakeResponsesWS(script) if ws else FakeResponses(script)
    try:
        h, mod = native(tmp_path, monkeypatch, server.url, stream=transport != "json", mid_turn_steering=ws)
        agent = mod.Agent(h)
        agent.start()
        agent.steerable = ws
        assert agent.submit("Verify") == ("replied", "Finished")
        bodies = server.creates if ws else server.requests
        assert len(bodies) == 3 and agent.meta["tool_calls"] == 2
        for body in bodies:
            assert body["reasoning"] == {"experimental": {"persistent": {"deadline": "24h"}}}
            assert body["tools"] == [*agent.tools, {"type": "clock"}]
            assert body["instructions"] == expected_prompt(h) and not body["store"]
            assert body["include"] == ["reasoning.encrypted_content"]
        for body in bodies[1:]:
            items = body["input"]
            assert [i for i in items if i["type"] in {t["type"] for t in TIMING}] == TIMING
            i = items.index(DEADLINE)
            if not ws:
                assert items[i - 1]["encrypted_content"] == "enc0"
            assert items[i + 4]["phase"] == "commentary"
            assert items[i + 5]["call_id"] == items[i + 6]["call_id"] == "call_bash_1"
        assert any(item.get("phase") == "final_answer" for item in transcript(h))
    finally:
        server.close()


def test_no_restart_after_resume_and_no_timing_in_fixed_mode(tmp_path, monkeypatch):
    server = FakeResponses([[DEADLINE, call("bash", 1, command="echo ok")], [say("done")], [say("normal")]])
    try:
        h, mod = native(tmp_path, monkeypatch, server.url, max_turns=1)
        assert mod.Agent(h).run() == 0
        assert mod.Agent(h).run() == 0
        assert server.requests[1]["input"].count(DEADLINE) == 1
        agent = mod.Agent(h)
        agent.start()
        agent.cfg["reasoning_effort"] = "high"
        assert agent.submit("next") == ("replied", "normal")
        body = server.requests[-1]
        assert DEADLINE not in body["input"] and body["reasoning"] == {"effort": "high"}
        assert {"type": "clock"} not in body["tools"] and DEADLINE in transcript(h)
    finally:
        server.close()


@pytest.mark.parametrize("case", ["incomplete", "http", "unsupported", "missing"])
def test_fail_closed_without_retry_or_tool_execution(tmp_path, monkeypatch, case):
    h, mod = native(tmp_path, monkeypatch, "http://127.0.0.1:1")
    agent = mod.Agent(h)
    agent.start()
    sent = []

    def reply(*args):
        sent.append(1)
        assert len(sent) == 1
        if case in ("http", "unsupported"):
            code = "invalid_request_error" if case == "unsupported" else "reasoning_deadline_exceeded"
            raise mod.ModelError(400, json.dumps({"error": {"code": code, "message": "reasoning.persistent"}}))
        if case == "incomplete":
            return {"status": "incomplete", "incomplete_details": {"reason": "reasoning_deadline_exceeded"},
                    "output": [DEADLINE, say("partial")]}
        return {"status": "completed", "output": [call("bash", 1, command="echo no")]}

    agent.call_model = reply
    status, text = agent.submit("begin")
    assert status == "error" and "persistent" in text.lower()
    if case in ("http", "incomplete"):
        assert "expired" in text.lower()
    assert sent == [1] and not agent.meta["tool_calls"]


def test_compaction_keeps_cutoff_without_starting_another_clock(tmp_path, monkeypatch):
    from test_compaction import history

    server = FakeResponses([[say("checkpoint")], [say("done")]])
    try:
        h, mod = native(tmp_path, monkeypatch, server.url, compaction={"enabled": True, "threshold_tokens": 2000,
                                                                     "keep_recent_tokens": 200})
        agent = mod.Agent(h)
        agent.start()
        agent.items = history()
        agent.items.insert(1, DEADLINE)
        agent.save_transcript()
        assert agent.run_turn() == ("done", "done")
        summary, task = server.requests
        assert not summary["tools"] and "reasoning" not in summary
        assert task["input"].count(DEADLINE) == 1 and task["tools"][-1] == {"type": "clock"}
    finally:
        server.close()


def test_unsupported_route_never_starts_a_request(tmp_path, monkeypatch):
    h = make_session(tmp_path, "https://gateway.example/v1", model=MODEL, reasoning_effort="persistent")
    agent = load_runtime(h).Agent(h)
    agent.start()
    monkeypatch.setattr(agent, "_send_request", lambda *args: pytest.fail("unsupported request"))
    status, text = agent.submit("start")
    assert status == "error" and "Persistent" in text


def test_terminal_effort_selection(tmp_path, monkeypatch):
    from repl_driver import Driver, wait_until

    monkeypatch.setattr(session, "credentials_problem", lambda cfg: None)
    session.set_trust(tmp_path, True)
    h = session.create(tmp_path, interactive=True, overrides={"model": MODEL, "auth": "api_key"})
    terminal = Driver(h, tmp_path)
    try:
        terminal.send("/effort persistent\r")
        wait_until(lambda: "Reasoning effort: persistent" in terminal.out)
        assert terminal.app.agent.cfg["reasoning_effort"] == "persistent"
        assert terminal.app.agent.meta["model_calls"] == 0
    finally:
        terminal.quit()


def test_explicit_persistent_is_not_downgraded_when_auth_changes(tmp_path, monkeypatch):
    session.save_setting("model", MODEL)
    session.save_setting("reasoning_effort", "persistent")
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    cfg = session.new_config(tmp_path, interactive=True)
    assert cfg["reasoning_effort"] == "persistent" and "persistent" not in session.model_efforts(cfg)
    assert session.model_changes(cfg, "gpt-6.2-astra")["reasoning_effort"] == "high"
    h, mod = native(tmp_path, monkeypatch, "http://127.0.0.1:1")
    agent = mod.Agent(h)
    agent.start()
    agent.credentials = lambda force_refresh=False: (None, "chatgpt")
    agent._send_request = lambda *a: pytest.fail("must not switch billing source")
    status, text = agent.submit("continue")
    assert status == "error" and "Persistent" in text


def test_new_task_replays_final_phase_and_uses_new_server_deadline(tmp_path, monkeypatch):
    second = {**DEADLINE, "id": "rd_2", "deadline": "2026-12-09T14:00:00Z"}
    server = FakeResponses([[DEADLINE, {**say("One"), "phase": "final_answer"}],
                            [second, call("bash", 1, command="echo ok")], [say("Two")]])
    try:
        h, mod = native(tmp_path, monkeypatch, server.url)
        agent = mod.Agent(h)
        agent.start()
        assert agent.submit("First task") == ("replied", "One")
        assert agent.submit("Second task") == ("replied", "Two")
        assert any(item.get("phase") == "final_answer" for item in server.requests[1]["input"])
        deadlines = [i for i in server.requests[2]["input"] if i["type"] == "reasoning_deadline"]
        assert deadlines == [DEADLINE, second]
    finally:
        server.close()


def test_expired_stream_never_retries(tmp_path, monkeypatch):
    import fakes

    error = {"code": "reasoning_deadline_exceeded", "message": "Deadline exceeded"}
    event = {"type": "response.failed", "response": {"status": "failed", "error": error}}
    monkeypatch.setattr(fakes, "stream_events", lambda resp: [event])
    server = FakeResponses([[]])
    try:
        h, mod = native(tmp_path, monkeypatch, server.url, stream=True)
        agent = mod.Agent(h)
        agent.start()
        agent._sleep = lambda *a: pytest.fail("must not retry after expiry")
        status, text = agent.submit("Check")
        assert status == "error" and "expired" in text.lower()
        assert len(server.requests) == 1
    finally:
        server.close()


def test_empty_reply_keeps_its_reasoning_when_the_api_reports_removed_input(tmp_path, monkeypatch):
    server = FakeResponses([[DEADLINE], [{**say("Done"), "phase": "final_answer"}]])
    try:
        h, mod = native(tmp_path, monkeypatch, server.url)
        monkeypatch.setattr(mod, "RETRY_DELAY_S", 0)
        account = mod.Agent.account

        def with_removals(self, resp):
            if len(server.requests) == 1:
                resp["input_transformations"] = [{"type": "reasoning", "action": "removed", "id": "rs0"}]
            return account(self, resp)

        monkeypatch.setattr(mod.Agent, "account", with_removals)
        agent = mod.Agent(h)
        agent.start()
        assert agent.submit("Verify") == ("replied", "Done")
        retry = server.requests[1]["input"]
        assert [i["encrypted_content"] for i in retry if i["type"] == "reasoning"] == ["enc0"]
        assert [i for i in retry if i["type"] == "reasoning_deadline"] == [DEADLINE]
    finally:
        server.close()


def test_chatgpt_persistent_requires_an_explicit_opt_in(tmp_path, monkeypatch):
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    session.save_setting("experimental_chatgpt_persistent", True)
    cfg = session.new_config(tmp_path, interactive=True, overrides={"model": MODEL})
    assert session.model_efforts(cfg)[-1] == "persistent"
    assert "persistent" not in session.model_efforts(cfg, "gpt-6.2-astra")
    for value in (False, "true", 1):
        assert "persistent" not in session.model_efforts({**cfg, "experimental_chatgpt_persistent": value})
    for other in ({"auth": "none"}, {"api_base": "https://example.invalid"}, {"provider": providers.CHAT}):
        assert "persistent" not in session.model_efforts({**cfg, **other})
    monkeypatch.setattr(cli, "run_print", lambda *a, **kw: 0)
    assert cli.main(["--model", MODEL, "--effort", "persistent", "-p", "verify"]) == 0


@pytest.mark.parametrize("mode", ["chatgpt", "auto"])
def test_opted_in_chatgpt_persistent_replays_clock_without_api_key(tmp_path, isolated_home, monkeypatch, mode):
    from fakes import signed_in_store

    signed_in_store(isolated_home, access="test-plan")
    monkeypatch.setenv("OPENAI_API_KEY", "unused-test-key")
    server = FakeResponses([[DEADLINE, call("bash", 1, command="echo done")], [say("ok")]])
    try:
        h = make_session(tmp_path, server.url, auth=mode, model=MODEL, reasoning_effort="persistent",
                         experimental_chatgpt_persistent=True, stream=False)
        mod = load_runtime(h)
        monkeypatch.setattr(mod._providers.Responses, "api_base", server.url)
        agent = mod.Agent(h)
        agent.start()
        assert agent.submit("check") == ("replied", "ok")
        assert agent.meta["auth"] == "chatgpt"
        assert len(server.requests) == 2 and server.requests[1]["input"].count(DEADLINE) == 1
        for body, headers in zip(server.requests, server.headers):
            assert headers["Authorization"] == "Bearer test-plan"
            assert body["stream"] and body["tools"][-1] == {"type": "clock"}
            assert body["reasoning"] == {"experimental": {"persistent": {"deadline": "24h"}}}
    finally:
        server.close()


def test_plan_rejecting_clock_never_falls_back_to_metered_api(tmp_path, monkeypatch):
    h = make_session(tmp_path, "http://127.0.0.1:1", model=MODEL, auth="chatgpt", reasoning_effort="persistent",
                     experimental_chatgpt_persistent=True)
    mod = load_runtime(h)
    monkeypatch.setattr(mod._providers.Responses, "api_base", "http://127.0.0.1:1")
    agent = mod.Agent(h)
    agent.start()
    sent = []
    agent.credentials = lambda force_refresh=False: (None, "chatgpt")

    def reject(token, kind):
        sent.append(kind)
        raise mod._providers.HTTPStatusError(400, '{"error":{"message":"Unsupported tool: clock"}}')

    agent._send_request = reject
    status, text = agent.submit("check")
    assert status == "error" and "No API key was used" in text and "/effort high" in text
    assert sent == ["chatgpt"] and not agent.meta["tool_calls"]


def test_persistent_auto_does_not_switch_from_plan_to_api_key_on_resume(tmp_path, monkeypatch):
    h, mod = native(tmp_path, monkeypatch, "http://127.0.0.1:1", experimental_chatgpt_persistent=True)
    agent = mod.Agent(h)
    agent.start()
    agent.cfg["auth"] = "auto"
    agent.meta["auth"] = "chatgpt"
    agent._send_request = lambda *a: pytest.fail("must not switch billing source")
    status, text = agent.submit("continue")
    assert status == "error" and "billing source" in text


def test_first_persistent_request_pins_plan_before_an_interruption(tmp_path, monkeypatch):
    h, mod = native(tmp_path, monkeypatch, "http://127.0.0.1:1", experimental_chatgpt_persistent=True)
    agent = mod.Agent(h)
    agent.start()
    agent.cfg["auth"] = "auto"
    monkeypatch.setattr(mod, "plan_signs", lambda cfg: True)
    agent.credentials = lambda force_refresh=False: (None, "chatgpt")

    def interrupt(token, kind):
        assert kind == "chatgpt"
        raise KeyboardInterrupt

    agent._send_request = interrupt
    with pytest.raises(KeyboardInterrupt):
        agent.call_model()
    monkeypatch.setattr(mod, "plan_signs", lambda cfg: False)
    resumed = mod.Agent(h)
    resumed.start()
    resumed.cfg["auth"] = "auto"
    resumed._send_request = lambda *a: pytest.fail("must not switch billing source after interruption")
    with pytest.raises(mod.ModelError, match="billing source"):
        resumed.call_model()
