"""Local context changes and server compute rates, without real inference."""
import json
from types import SimpleNamespace
from http.server import BaseHTTPRequestHandler

import pytest

from freehand import session, ui
from freehand.runtime import modelinfo, performance, providers
from fakes import load_runtime, make_session, send_json
from test_runtime import serve


@pytest.mark.parametrize("value", [None, "192000", 0, -1, True, 1.5, {}, [], 100_000_001])
def test_invalid_metadata_is_not_a_context_limit(value):
    assert modelinfo.context_window({"meta": {"context_length": value}}) is None


def test_context_metadata_fallback_and_precedence():
    assert modelinfo.context_window({"meta": {"context_length": 192000}}) == 192000
    assert modelinfo.context_window({"context_length": 100, "meta": {"context_length": 192000}}) == 100
    assert modelinfo.context_window({"context_length": "bad", "meta": {"context_length": 192000}}) == 192000
    assert modelinfo.context_window({"meta": "bad"}) is None


def test_live_local_context_refresh_decreases_and_keeps_manual_limits(tmp_path):
    limit = [192000]
    gets = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            gets.append(self.path)
            send_json(self, 200, {"data": [{"id": "sushi-test", "meta": {"context_length": limit[0]}}]})

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            send_json(self, 200, {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url, provider="openai-chat", model="sushi-test", auth="none",
                         model_defaults={"context_window": None})
        agent = load_runtime(h).Agent(h)
        agent.start()
        assert agent.cfg["context_window"] == 192000
        limit[0] = 64000
        assert agent.submit("hello")[0] == "replied"
        assert agent.cfg["context_window"] == 64000
        assert json.loads((h / "config.json").read_text()).get("context_window") is None
        agent.cfg["model_defaults"]["context_window"] = 32000
        agent.cfg["context_window"] = 32000
        agent.refresh_local_context()
        assert agent.cfg["context_window"] == 32000
        assert len(gets) == 2
        listed = session.refresh_models("", url, providers.CHAT)
        assert listed[0]["context_window"] == 64000
    finally:
        server.shutdown()
        server.server_close()


def test_remote_discovery_is_not_polled_and_failures_keep_the_limit():
    cfg = {"provider": "openai-chat", "api_base": "https://example.test/v1", "model": "x",
           "model_defaults": {}, "context_window": 100}
    def fail(url):
        raise AssertionError("remote endpoint must not be polled")
    modelinfo.refresh_local(cfg, fail)
    cfg["api_base"] = "http://127.0.0.1:12345/v1"
    def offline(url):
        raise OSError("offline")
    modelinfo.refresh_local(cfg, offline)
    assert cfg["context_window"] == 100


TIMINGS = {"prompt_n": 1000, "cached_n": 800, "prompt_ms": 100, "predicted_n": 60, "predicted_ms": 2000}


def test_server_compute_rates_exclude_cache_and_request_wait():
    p = performance.metrics({"timings": TIMINGS, "usage": {"output_tokens": 60}, "_latency_s": 10})
    assert p == {"generation_tps": 30, "prefill_tps": 2000, "request_tps": 6}
    agent = SimpleNamespace(meta={"performance": p})
    assert ui.performance_text(agent) == "gen 30.0 tok/s · prefill 2000.0 tok/s"
    assert "request 6.0" in ui.performance_text(SimpleNamespace(meta={"performance": {"request_tps": 6}}))


@pytest.mark.parametrize("bad", [None, True, -1, 0, "fast", float("nan"), float("inf")])
def test_invalid_timings_are_hidden(bad):
    assert performance.metrics({"timings": {"predicted_per_second": bad, "prompt_per_second": bad}}) == {}


def test_json_and_final_sse_timings_are_preserved():
    chat = providers.Chat()
    data = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "timings": TIMINGS}
    assert chat.from_json(data)["timings"] == TIMINGS
    chunk = {"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}], "timings": TIMINGS,
             "usage": {"prompt_tokens": 1000, "completion_tokens": 60}}
    lines = ["data: " + json.dumps(chunk), "", "data: [DONE]", ""]
    agent = SimpleNamespace(_on_stream=lambda *args: None)
    out = chat.read_stream([line.encode() for line in lines], agent)
    assert out["timings"] == TIMINGS
    assert performance.metrics(out)["generation_tps"] == 30


def test_same_model_id_has_independent_endpoint_limits(monkeypatch):
    monkeypatch.setattr(session.auth, "get_json", lambda url, *args, **kw: {
        "data": [{"id": "shared-private-model", "meta": {"context_length": 192000 if "one" in url else 64000}}]})
    for base in ("http://one/v1", "http://two/v1"):
        session.refresh_models("", base, providers.CHAT)
    for base, expected in (("http://one/v1", 192000), ("http://two/v1", 64000)):
        assert session.context_window("shared-private-model", api_base=base, provider=providers.CHAT) == expected
        cfg = {"provider": providers.CHAT, "api_base": base, "model_defaults": {}}
        assert session.model_changes(cfg, "shared-private-model")["context_window"] == expected


def test_compaction_does_not_replace_last_user_visible_speed(tmp_path):
    h = make_session(tmp_path, "http://127.0.0.1:1")
    agent = load_runtime(h).Agent(h)
    agent.start()
    response = {"usage": {"input_tokens": 1000, "output_tokens": 60}, "timings": TIMINGS, "_latency_s": 10}
    agent.account(response)
    assert agent.meta["performance"]["generation_tps"] == 30
    agent._compacting = True
    agent.account({"usage": {"input_tokens": 100, "output_tokens": 10}, "_latency_s": 100})
    assert agent.meta["performance"]["generation_tps"] == 30
    agent._compacting = False
    agent.account({"usage": {"input_tokens": 100, "output_tokens": 10}, "_latency_s": 10})
    assert agent.meta["performance"] == {"request_tps": 1}
