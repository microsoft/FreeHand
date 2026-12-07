"""How long a model took to start answering, and how fast it wrote once it did.

TTFT is the time from sending a request to the first streamed token; the speed is the output tokens of that call over
the time they took after the first one. Both are kept per session beside the token and cost counters.
"""
from __future__ import annotations

import pytest

from fakes import load_runtime
from freehand import ui


def usage(inp=1000, cached=800, written=100, out=100, reasoning=20):
    return {"input_tokens": inp, "output_tokens": out,
            "input_tokens_details": {"cached_tokens": cached, "cache_write_tokens": written},
            "output_tokens_details": {"reasoning_tokens": reasoning}}


def test_a_calls_first_token_and_generation_time_are_kept_for_the_session(tmp_path):
    mod = load_runtime(tmp_path / "s")
    agent = mod.Agent(tmp_path / "s")
    clock = {"now": 10.0}
    mod.now = lambda: clock["now"]

    class Provider:
        def send(self, agent, token, kind):
            clock["now"] = 11.5
            agent._on_stream("response.output_text.delta", {"delta": "Hi"})
            clock["now"] = 14.0
            return {"usage": usage(out=100), "model": "fake"}

    agent.provider = Provider()
    out = agent._send_once(None, "api_key")
    assert out["_ttft_s"] == pytest.approx(1.5)
    assert out["_gen_s"] == pytest.approx(2.5)
    assert out["_latency_s"] == pytest.approx(4.0)

    # a later token of the same call does not move the first-token mark
    clock["now"] = 20.0
    agent._on_stream("response.reasoning_summary_text.delta", {"delta": "again"})
    assert agent._first_token_s == pytest.approx(1.5)

    agent.account(out)
    m = agent.meta
    assert m["ttft_s"] == pytest.approx(1.5)
    assert m["ttft_total_s"] == pytest.approx(1.5) and m["ttft_calls"] == 1
    assert m["generation_s"] == pytest.approx(2.5) and m["generation_tokens"] == 100

    stats = ui.usage_stats(agent)
    assert stats["ttft_s"] == pytest.approx(1.5) and stats["last_ttft_s"] == pytest.approx(1.5)
    assert stats["speed_tps"] == pytest.approx(40.0)
    assert stats["cache_hit"] == pytest.approx(0.8)
    assert stats["input_tokens"] == 1000 and stats["output_tokens"] == 100


def test_a_response_without_streamed_tokens_does_not_invent_a_first_token(tmp_path):
    mod = load_runtime(tmp_path / "s")
    agent = mod.Agent(tmp_path / "s")
    agent.account({"usage": usage(), "_ttft_s": None, "_gen_s": None, "_latency_s": 2.0})
    stats = ui.usage_stats(agent)
    assert stats["ttft_s"] is None and stats["speed_tps"] is None
    assert stats["model_calls"] == 1


def test_status_text_names_the_speed_and_the_first_token(tmp_path):
    mod = load_runtime(tmp_path / "s")
    agent = mod.Agent(tmp_path / "s")
    agent.cfg.update(model="gpt-6.1-sol", context_window=200_000)
    agent.meta.update(input_tokens=1000, cached_tokens=800, output_tokens=100, cost_usd=0.1,
                      ttft_s=1.2, ttft_total_s=2.4, ttft_calls=2, generation_s=4.0, generation_tokens=100)
    text = ui.status_text(agent)
    assert "25 tok/s" in text and "TTFT 1.2s" in text and "$0.10" in text


def test_a_turn_reports_its_usage_to_the_web(tmp_path, isolated_home):
    from fakes import FakeResponses, say
    from freehand import session as sessions
    from repl_driver import wait_until
    from test_server import Client

    srv = FakeResponses([[say("hello")]])
    client = Client(tmp_path / "project")
    sessions.save_setting("api_base", srv.url)
    sessions.set_trust(client.hub.cwd, True)
    try:
        sid, seen = client.request("/api/sessions", {})[1]["id"], []
        client.events(sid, seen)
        client.request(f"/api/sessions/{sid}/message", {"text": "hello"})
        wait_until(lambda: any(e["type"] == "idle" for e in seen), what="the turn to end")
        state = next(e for e in seen if e["type"] == "idle")["state"]
        u = state["usage"]
        assert u["model_calls"] == 1
        assert u["input_tokens"] == 1000 and u["cached_tokens"] == 900 and u["output_tokens"] == 50
        assert u["cache_hit"] == pytest.approx(0.9)
        assert u["ttft_s"] is not None and u["ttft_s"] >= 0
        assert u["speed_tps"] is not None and u["speed_tps"] > 0
    finally:
        client.close()
        srv.close()


def test_a_price_that_arrived_after_the_calls_still_prices_them(tmp_path):
    mod = load_runtime(tmp_path / "s")
    agent = mod.Agent(tmp_path / "s")
    agent.cfg["model"] = "deepseek-flash"                 # the service's alias for DeepSeek-V4.1-Flash
    agent.meta.update(input_tokens=1_000_000, cached_tokens=200_000, output_tokens=100_000,
                      cost_usd=0.0, cost_known=False)
    stats = ui.usage_stats(agent)
    assert stats["cost_known"] is True
    assert stats["cost_usd"] == pytest.approx(0.1806)     # 800K input, 200K cached, 100K output at list rates
