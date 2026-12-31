"""Recovery budgets and cancellation, using scripted sends rather than a model API."""
from __future__ import annotations

import json
import socket
import ssl
import urllib.error
from email.utils import formatdate

import pytest

from fakes import load_runtime, make_session


@pytest.fixture()
def runner(tmp_path, monkeypatch):
    mod = load_runtime(make_session(tmp_path, "https://example.invalid/v1", auth="none"))
    agent = mod.Agent(tmp_path / "session")
    agent.start()
    agent.log_to_stderr = False
    waits, events, sends = [], [], []
    monkeypatch.setattr(mod.random, "uniform", lambda a, b: 1.0)
    agent._sleep = waits.append
    agent.observer = lambda kind, data: events.append((kind, data))

    def script(outcomes):
        sequence = iter(outcomes)

        def send(agent, token, kind):
            sends.append(list(agent.items))
            out = next(sequence)
            if callable(out):
                out = out(agent)
            if isinstance(out, Exception):
                raise out
            return out
        monkeypatch.setattr(agent.provider, "send", send)

    return mod, agent, waits, events, sends, script


def test_http_retries_end_without_spending_the_stream_budget(runner):
    mod, agent, waits, events, sends, script = runner
    script([mod._providers.HTTPStatusError(503, '{"error":{"message":"busy"}}')] * 5)
    with pytest.raises(mod.ModelError):
        agent.call_model()
    assert len(sends) == 5
    assert waits == pytest.approx([.2, .4, .8, 1.6])
    assert [(e["layer"], e["attempt"], e["max_retries"]) for k, e in events if k == "retry"] == [
        ("request", n, 4) for n in range(1, 5)]


@pytest.mark.parametrize("edited", [False, True])
def test_interrupted_stream_has_five_reconnections_and_preserves_input(runner, edited):
    mod, agent, waits, events, sends, script = runner
    agent.edited_pending = edited
    script([mod.StreamInterrupted("cut")] * 6)
    with pytest.raises(mod.ModelError):
        agent.call_model()
    assert len(sends) == 6 and all(items == sends[0] for items in sends)
    assert waits == pytest.approx([.2, .4, .8, 1.6, 3.2])
    assert all(e["layer"] == "stream" and e["max_retries"] == 5 for k, e in events if k == "retry")


def test_unrelated_stream_validation_keeps_its_retry_budget(runner):
    mod, agent, waits, events, sends, script = runner
    agent.edited_pending = True
    error = {"code": "validation_error", "message": "Unsupported service tier"}
    script([mod.StreamFailure(error["code"], json.dumps({"error": error})), {"output": []}])
    assert agent.call_model()["output"] == []
    assert len(sends) == 2 and sends[0] == sends[1] and waits == [.2]
    assert agent.edited_pending is True


@pytest.mark.parametrize("code,status", [("insufficient_quota", 429), ("quota_exceeded", 503),
                                        ("invalid_request_error", 400), ("invalid_api_key", 401)])
def test_terminal_errors_do_not_retry_even_with_server_advice(runner, code, status):
    mod, agent, waits, events, sends, script = runner
    script([mod._providers.HTTPStatusError(status, json.dumps({"error": {"code": code}}), 10)])
    with pytest.raises(mod.ModelError):
        agent.call_model()
    assert len(sends) == 1 and waits == []


def test_empty_credit_balance_in_the_stream_is_not_retried(runner):
    mod, agent, waits, events, sends, script = runner
    error = {"message": "You have no credits remaining.", "type": "insufficient_quota", "code": "credit_balance_exhausted"}
    script([mod.StreamFailure(error["code"], json.dumps({"error": error}))])
    with pytest.raises(mod.ModelError) as failed:
        agent.call_model()
    assert len(sends) == 1 and waits == []
    text = agent.failure_text(failed.value)
    assert "no credit or quota left" in text and "could not be read" not in text

@pytest.mark.parametrize("code", ["invalid_prompt", "insufficient_quota"])
def test_terminal_stream_error_codes_are_not_retried(runner, code):
    mod, agent, waits, events, sends, script = runner
    error = {"type": "invalid_request_error", "code": code, "message": "Invalid prompt"}
    script([mod.StreamFailure(code, json.dumps({"type": "error", "error": error}))])
    with pytest.raises(mod.ModelError):
        agent.call_model()
    assert len(sends) == 1 and waits == []


@pytest.mark.parametrize("error", [ConnectionError("offline"), urllib.error.URLError(socket.gaierror("DNS"))])
def test_remote_network_waits_past_stream_limit_and_eventually_recovers(runner, error):
    mod, agent, waits, events, sends, script = runner
    agent.cfg.update(request_max_retries=0, stream_max_retries=1)
    script([error] * 6 + [{"output": []}])
    assert agent.call_model()["output"] == []
    assert waits == [5, 10, 20, 40, 60, 60]
    assert all(e["waiting_for_network"] and e["max_retries"] is None for k, e in events if k == "retry")


def test_unbounded_recovery_can_be_disabled_and_timeouts_are_bounded(runner):
    mod, agent, waits, events, sends, script = runner
    agent.cfg.update(request_max_retries=0, stream_max_retries=1, unbounded_connection_retries=False)
    script([ConnectionError("offline")] * 2)
    with pytest.raises(mod.ModelError):
        agent.call_model()
    agent.cfg["unbounded_connection_retries"] = True
    script([TimeoutError("silent server")] * 2)
    with pytest.raises(mod.ModelError):
        agent.call_model()
    assert waits == [.2, .2]


def test_cancel_interrupts_the_network_wait(runner):
    mod, agent, waits, events, sends, script = runner
    agent.cfg["request_max_retries"] = 0
    script([ConnectionError("offline")])
    agent._sleep = lambda seconds: (agent.cancel(), mod.Agent._sleep(agent, seconds))
    with pytest.raises(mod.Cancelled):
        agent.call_model()
    assert len(sends) == 1


def test_certificate_errors_are_terminal(runner):
    mod, agent, waits, events, sends, script = runner
    script([urllib.error.URLError(ssl.SSLCertVerificationError("untrusted certificate"))])
    with pytest.raises(mod.ModelError):
        agent.call_model()
    assert len(sends) == 1 and waits == []


def test_cancellation_takes_precedence_over_a_concurrent_stream_failure(runner):
    mod, agent, waits, events, sends, script = runner

    def cancelled(agent):
        agent.cancel()
        return mod.StreamFailure("insufficient_quota", '{"error":{"code":"insufficient_quota"}}')

    script([cancelled])
    with pytest.raises(mod.Cancelled):
        agent.call_model()
    assert len(sends) == 1 and waits == []


def test_local_io_errors_are_not_retried_as_network_failures(runner):
    mod, agent, waits, events, sends, script = runner
    script([PermissionError("cannot write the call trace")])
    with pytest.raises(PermissionError):
        agent.call_model()
    assert len(sends) == 1 and waits == []


def test_server_advice_is_not_clamped_and_has_a_bounded_retry_count(runner):
    mod, agent, waits, events, sends, script = runner
    agent.cfg.update(request_max_retries=0, stream_max_retries=2)
    script([mod._providers.HTTPStatusError(429, '{"error":{"message":"busy"}}', 600)] * 3)
    with pytest.raises(mod.ModelError):
        agent.call_model()
    assert waits == [600, 600] and len(sends) == 3


def test_explicit_wait_cap_overrides_network_recovery(runner):
    mod, agent, waits, events, sends, script = runner
    agent.cfg.update(request_max_retries=0, retry_budget_s=6)
    script([ConnectionError("offline")] * 2)
    with pytest.raises(mod.ModelError) as failed:
        agent.call_model()
    assert waits == [5] and failed.value.retried_s == 5


def test_websocket_exhaustion_switches_transport_once(runner):
    mod, agent, waits, events, sends, script = runner
    agent.cfg["stream_max_retries"] = 1

    def broken(agent):
        agent._last_transport = "http" if getattr(agent, "_ws_off", False) else "websocket"
        return mod.StreamInterrupted("dropped")
    script([broken] * 4)
    with pytest.raises(mod.ModelError):
        agent.call_model()
    assert agent._ws_off and len(sends) == 4
    assert len([e for k, e in events if k == "transport_fallback"]) == 1
    assert waits == [.2, .2]


@pytest.mark.parametrize("error", [ConnectionResetError("stream reset"), ssl.SSLEOFError("stream reset")])
def test_failure_after_http_headers_uses_stream_retries(runner, error):
    mod, agent, waits, events, sends, script = runner
    agent.cfg["stream_max_retries"] = 1

    def broken(agent):
        agent._response_started = True
        return error
    script([broken] * 2)
    with pytest.raises(mod.ModelError):
        agent.call_model()
    assert len(sends) == 2 and waits == [.2]
    assert [e["layer"] for k, e in events if k == "retry"] == ["stream"]


def test_retry_after_accepts_dates_and_rejects_nonfinite_values(runner, monkeypatch):
    mod, *_ = runner
    provider = mod._providers
    monkeypatch.setattr(provider.time, "time", lambda: 1000)
    assert provider._retry_after({"Retry-After": formatdate(1600, usegmt=True)}) == 600
    assert provider._retry_after({"retry-after": "0"}) == 0
    assert provider._retry_after({"Retry-After": formatdate(900, usegmt=True)}) == 0
    for value in ("nan", "inf", "invalid"):
        assert provider._retry_after({"Retry-After": value}) is None
    assert provider.StreamFailure("busy", '{"error":{"retry_after_ms":0}}').retry_after == 0
    assert provider.StreamFailure("busy", '{"error":{"retry_after_ms":650000}}').retry_after == 650


def test_backoff_jitter_and_retry_configuration_limits(runner, monkeypatch):
    mod, agent, *_ = runner
    monkeypatch.setattr(mod.random, "uniform", lambda a, b: 1.1)
    assert mod.retry_delay(1) == pytest.approx(.44)
    assert mod.retry_delay(4, mod.RATE_LIMIT_DELAY_S, cap=mod.RATE_LIMIT_MAX_DELAY_S) == 60
    agent.cfg["stream_max_retries"] = 900
    assert agent._retry_limit("stream_max_retries") == 100
    agent.cfg["stream_max_retries"] = 0
    assert agent._retry_limit("stream_max_retries") == 0


def test_failed_reasoning_does_not_return_after_reloading_history(runner):
    mod, agent, waits, events, sends, script = runner

    def thinking(agent, text):
        agent._on_stream("response.reasoning_summary_text.delta", {"delta": text})
        agent._on_stream("response.reasoning_summary_part.done", {})

    def cut(agent):
        thinking(agent, "failed thought")
        return mod.StreamInterrupted("cut")

    def done(agent):
        thinking(agent, "accepted thought")
        return {"output": []}

    script([cut, done])
    agent.call_model()
    records = [json.loads(line) for line in (agent.log_dir / "journal.jsonl").read_text().splitlines()]
    assert [r["text"] for r in records if r["kind"] == "reasoning"] == ["accepted thought"]


def test_retry_settings_validate_and_apply_to_new_sessions_only(tmp_path):
    from freehand import session
    from test_server import Client

    client = Client(tmp_path / "project")
    values = {"request_max_retries": 0, "stream_max_retries": 2, "unbounded_connection_retries": False,
              "stream_idle_timeout_ms": 60000, "retry_budget_s": None}
    try:
        existing = session.create(client.hub.cwd, interactive=True)
        before = (existing / "config.json").read_bytes()
        assert client.request("/api/workbench/advanced", {"values": values})[0] == 200
        new = session.create(client.hub.cwd, interactive=True)
        config = json.loads((new / "config.json").read_text())
        assert {k: config[k] for k in values} == values
        assert (existing / "config.json").read_bytes() == before
        # retry_budget_s caps accumulated waits, so 0 and fractional seconds are valid (schema minimum 0),
        # unlike bash_timeout_s; a hand-written config with these values already works at runtime.
        for budget in (0, 0.5):
            assert client.request("/api/workbench/advanced", {"values": {"retry_budget_s": budget}})[0] == 200
            assert session.read_settings()["retry_budget_s"] == budget
        assert client.request("/api/workbench/advanced", {"values": {"retry_budget_s": None}})[0] == 200
        for key, value in [("request_max_retries", -1), ("stream_max_retries", 101),
                           ("request_max_retries", True), ("stream_idle_timeout_ms", 0),
                           ("retry_budget_s", -1), ("retry_budget_s", True),
                           ("unbounded_connection_retries", "false")]:
            assert client.request("/api/workbench/advanced", {"values": {key: value}})[0] == 400
        assert {k: session.read_settings().get(k) for k in values} == values
    finally:
        client.close()


@pytest.mark.parametrize("message", [
    "input_image image_url normalization error: must be a base64 data URL",
    "The image data you provided does not represent a valid image.",
    "invalid_image_url",
])
def test_image_validation_in_a_successful_stream_is_not_blindly_retried(runner, message):
    mod, agent, waits, events, sends, script = runner
    script([mod.StreamFailure("unknown_error", json.dumps({"error": {"message": message}}))])
    with pytest.raises(mod.ModelError) as failed:
        agent.call_model()
    assert failed.value.status == 200 and len(sends) == 1 and waits == []
    assert not [data for kind, data in events if kind == "retry"]


@pytest.mark.parametrize("message", ["image service temporarily unavailable", "Could not process image"])
def test_a_transient_image_service_failure_keeps_the_normal_stream_retry_budget(runner, message):
    mod, agent, waits, events, sends, script = runner
    script([mod.StreamFailure("unknown_error", json.dumps({"error": {"message": message}})),
            {"output": []}])
    assert agent.call_model()["output"] == []
    assert len(sends) == 2 and waits == [.2]
    assert len([data for kind, data in events if kind == "retry"]) == 1


def test_http_5xx_context_overflow_is_not_retried_even_with_retry_after(runner):
    mod, agent, waits, events, sends, script = runner
    agent.cfg.update(request_max_retries=0, stream_max_retries=2)
    body = json.dumps({"error": {"message": "maximum context length exceeded"}})
    script([mod._providers.HTTPStatusError(500, body, 10)] * 3)
    with pytest.raises(mod.ModelError) as failed:
        agent.call_model()
    assert failed.value.status == 500
    assert len(sends) == 1 and waits == []
    assert not [data for kind, data in events if kind == "retry"]


def test_numeric_429_without_retry_after_retries_with_rate_limit_backoff(runner):
    mod, agent, waits, events, sends, script = runner
    body = json.dumps({
        "error": {
            "message": "Provider returned error",
            "code": 429,
            "metadata": {
                "raw": "temporarily rate-limited upstream. Please retry shortly.",
                "provider_name": "Google",
                "is_byok": False,
                "limit_source": "upstream_provider_shared_pool",
            },
        }
    })
    expected = {
        "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "ok"}]}],
    }
    script([mod._providers.HTTPStatusError(429, body, None)] * 2 + [expected])
    assert agent.call_model() == expected
    assert len(sends) == 3
    assert waits == [5, 10]
    assert agent.meta["throttle_waits"] == 2 and agent.meta["throttle_wait_s"] == 15
    retry_events = [data for kind, data in events if kind == "retry"]
    assert [(e["layer"], e["status"], e["attempt"], e["max_retries"]) for e in retry_events] == [
        ("stream", 429, 1, 5), ("stream", 429, 2, 5)]


@pytest.mark.parametrize("body", ["", "Too Many Requests", "{}"])
def test_bare_429_without_retry_after_respects_retry_budget(runner, body):
    mod, agent, waits, events, sends, script = runner
    agent.cfg["retry_budget_s"] = 16
    script([mod._providers.HTTPStatusError(429, body, None)] * 5)
    with pytest.raises(mod.ModelError) as failed:
        agent.call_model()
    assert failed.value.status == 429
    assert len(sends) == 3 and waits == [5, 10] and failed.value.retried_s == 15


def test_bare_429_backoff_caps_and_stops_at_retry_limit(runner):
    mod, agent, waits, events, sends, script = runner
    agent.cfg["stream_max_retries"] = 6
    script([mod._providers.HTTPStatusError(429, "Too Many Requests", None)] * 7)
    with pytest.raises(mod.ModelError) as failed:
        agent.call_model()
    assert failed.value.status == 429
    assert len(sends) == 7 and waits == [5, 10, 20, 40, 60, 60] and failed.value.retried_s == 195


@pytest.mark.parametrize("payload", [
    {"error": {"code": "insufficient_quota", "message": "You exceeded your current quota"}},
    {"error": {"code": "quota_exceeded", "message": "Quota exceeded"}},
    {"error": {"code": "billing_hard_limit_reached", "message": "Billing hard limit reached"}},
    {"error": {"code": "subscription_sharing_usage_limit_exceeded", "message": "Usage limit reached"}},
    {"error": {"code": 429, "type": "insufficient_quota", "message": "You exceeded your current quota"}},
    {"error": {"message": "Provider returned error", "code": 429, "metadata": {
        "raw": json.dumps({"error": {"code": "insufficient_quota", "message": "You exceeded your current quota"}}),
        "provider_name": "OpenAI", "is_byok": True}}},
    {"error": {"code": 429, "message": 'litellm.RateLimitError: {"error":{"code":"quota_exceeded","message":"cap"}}'}},
])
def test_non_retryable_429_codes_are_not_retried(runner, payload):
    mod, agent, waits, events, sends, script = runner
    script([mod._providers.HTTPStatusError(429, json.dumps(payload), None)])
    with pytest.raises(mod.ModelError) as failed:
        agent.call_model()
    assert failed.value.status == 429 and len(sends) == 1 and waits == []


@pytest.mark.parametrize("retry_after", [0, 2])
def test_429_with_retry_after_honors_header_over_default_backoff(runner, retry_after):
    mod, agent, waits, events, sends, script = runner
    body = json.dumps({"error": {"message": "Provider returned error", "code": 429}})
    script([mod._providers.HTTPStatusError(429, body, retry_after), {"output": []}])
    assert agent.call_model()["output"] == []
    assert len(sends) == 2 and waits == [retry_after]


def test_cancel_interrupts_429_rate_limit_backoff(runner):
    mod, agent, waits, events, sends, script = runner
    body = json.dumps({"error": {"message": "Provider returned error", "code": 429}})
    script([mod._providers.HTTPStatusError(429, body, None)])
    agent._sleep = lambda seconds: (agent.cancel(), mod.Agent._sleep(agent, seconds))
    with pytest.raises(mod.Cancelled):
        agent.call_model()
    assert len(sends) == 1


@pytest.mark.parametrize("status", [408, 409])
def test_408_and_409_keep_short_backoff(runner, status):
    mod, agent, waits, events, sends, script = runner
    script([mod._providers.HTTPStatusError(status, '{"error":{"message":"retry"}}', None)] * 2 + [{"output": []}])
    assert agent.call_model()["output"] == []
    assert len(sends) == 3 and waits == pytest.approx([.2, .4])


def test_openrouter_numeric_429_over_http_chat_recovers(tmp_path, monkeypatch):
    from fake_providers import _Server
    from fakes import meta, send_json

    body = {"error": {"message": "Provider returned error", "code": 429,
                      "metadata": {"raw": "temporarily rate-limited upstream. Please retry shortly.",
                                   "provider_name": "Google", "is_byok": False,
                                   "limit_source": "upstream_provider_shared_pool"}}}
    done = {"model": "stub", "usage": {"prompt_tokens": 5, "completion_tokens": 3},
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "recovered"}}]}

    def handle(handler, k, req):
        if k < 2:
            send_json(handler, 429, body)
        else:
            send_json(handler, 200, done)

    srv = _Server(handle)
    try:
        h = make_session(tmp_path, srv.url + "/v1", provider="openai-chat", model="stub-model",
                         auth="none", stream=False)
        mod = load_runtime(h)
        monkeypatch.setattr(mod.random, "uniform", lambda a, b: 1.0)
        waits = []
        agent = mod.Agent(h)
        agent.log_to_stderr = False
        agent._sleep = waits.append
        assert agent.run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 3 and waits == [5, 10]
    m = meta(h)
    assert m["status"] == "done" and m["finish_summary"] == "recovered" and m["throttle_waits"] == 2
