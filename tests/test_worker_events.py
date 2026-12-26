"""Structured worker outcomes from the runtime observer, without a renderer."""
from __future__ import annotations

import pytest

import fakes
from fakes import FakeResponses, call, load_runtime, make_session, say, send_sse


@pytest.fixture()
def worker(tmp_path):
    server = FakeResponses([])
    try:
        root = make_session(tmp_path, server.url, auth="none", stream=True)
        mod = load_runtime(root)
        agent = mod.Agent(root)
        agent.log_to_stderr = False
        agent.start()
        events = []
        agent.observer = lambda kind, data: events.append((kind, data))
        agent._sleep = lambda seconds: None
        yield mod, agent, server, events
    finally:
        server.close()


def test_bash_outcome_only_for_commands_that_ran(worker):
    _, agent, server, events = worker

    def gate(command):
        if command == "error":
            raise OSError("unavailable")
        if command == "blocked":
            return "denied"

    agent.pre_bash_hook = gate
    server.script = [[call("bash", 1, command="exit 7"), call("bash", 2, command="blocked"),
                      call("bash", 3, command="error"), call("bash", 4, command="true", timeout_s=-1),
                      call("bash", 5, command="sleep 5", timeout_s=1)], [say("done")]]
    assert agent.run_turn() == ("done", "done")
    first, blocked, error, invalid, timeout = [data for kind, data in events if kind == "tool_end"]
    assert first["exit_code"] == 7 and first["killed"] is False and first["duration_s"] >= 0
    assert first["result"].startswith("[exit 7,")
    for event in (blocked, error, invalid):
        assert {"exit_code", "duration_s", "killed"}.isdisjoint(event)
    assert timeout["killed"] is True and type(timeout["exit_code"]) is int
    assert timeout["result"] == "[killed after 1s timeout]"


@pytest.mark.parametrize("headers,budget,attempts", [(False, None, 2), (True, None, 2), (True, 0, 1)])
def test_interrupted_http_response_respects_retry_counts(worker, monkeypatch, headers, budget, attempts):
    _, agent, server, events = worker
    agent.cfg.update(request_max_retries=0, stream_max_retries=1, retry_budget_s=budget)

    def interrupt(handler, sequence):
        if len(server.requests) > 2:  # Bound a regression into unlimited network retries.
            send_sse(handler, sequence)
        elif headers:
            send_sse(handler, list(sequence)[:-1])

    monkeypatch.setattr(fakes, "send_sse", interrupt)
    assert agent.run_turn()[0] == "error"
    assert len(server.requests) == attempts
    assert agent.last_error_code == "transport_error"
    retries = [data for kind, data in events if kind == "retry"]
    assert len(retries) == attempts - 1
    for retry in retries:
        assert retry["reason"] and retry["layer"] == "stream"
        assert retry["reason_code"] == "transport_error"


def test_stream_failure_code_survives_http_200_and_recovery(worker, monkeypatch):
    mod, agent, _, events = worker
    attempts = iter([False, True])

    def send(*args):
        if not next(attempts):
            raise mod.StreamFailure("rate_limit_error", "{}")
        return {"status": "completed", "output": [say("ok")]}

    monkeypatch.setattr(agent.provider, "send", send)
    assert agent.run_turn() == ("done", "ok")
    retry, = [data for kind, data in events if kind == "retry"]
    assert retry["reason_code"] == "rate_limited" and retry["status"] == 200
    assert agent.last_error_code is None


@pytest.mark.parametrize("status,expected", [(401, "authentication"), (400, "invalid_request"),
                                             (429, "rate_limited"), (503, "provider_error")])
def test_failure_and_usage_baseline_reset_each_turn(worker, monkeypatch, status, expected):
    mod, agent, server, events = worker
    agent.cfg.update(request_max_retries=1, stream_max_retries=1)

    def fail(*args):
        raise mod._providers.HTTPStatusError(status, "{}", 0 if status == 429 else None)

    with monkeypatch.context() as patch:
        patch.setattr(agent.provider, "send", fail)
        assert agent.run_turn()[0] == "error"
    assert agent.last_error_code == expected
    retries = [data["reason_code"] for kind, data in events if kind == "retry"]
    assert retries == ([expected] if status in (429, 503) else [])
    before = agent.meta.copy()
    server.script = [[say("recovered")]]
    assert agent.run_turn() == ("done", "recovered")
    assert agent.last_error_code is None
    assert agent.turn_start_meta == before and agent.meta["turn"] == before["turn"] + 1


def test_auth_refresh_failure_keeps_its_classification(worker, monkeypatch):
    mod, agent, _, events = worker
    agent.cfg.update(stream_max_retries=1)

    def fail(refresh):
        raise mod._auth.AuthError("refresh failed")

    monkeypatch.setattr(agent, "credentials", fail)
    assert agent.run_turn()[0] == "error"
    retry, = [data for kind, data in events if kind == "retry"]
    assert retry["reason_code"] == agent.last_error_code == "authentication"


def test_empty_reply_has_a_distinct_retry_reason(worker):
    _, agent, server, events = worker
    server.script = [[], [], []]
    assert agent.run_turn()[0] == "error"
    assert [data["reason_code"] for kind, data in events if kind == "retry"] == ["empty_reply"] * 2
    assert agent.last_error_code == "empty_reply"
