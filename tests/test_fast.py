"""`/fast`: the provider's faster processing tier for one session, not for the ones after it."""
from __future__ import annotations

import json

from fake_providers import FakeAnthropic, text
from fakes import FakeResponses, load_runtime, make_session
from freehand import session
from repl_driver import Driver, wait_until
import test_workbench as wb

client = wb.client


def started(tmp_path, script, **settings):
    srv = FakeResponses(script)
    session.save_setting("api_base", srv.url)
    for key, value in settings.items():
        session.save_setting(key, value)
    return srv, Driver(session.create(tmp_path, interactive=True), tmp_path)


def test_anthropic_speed_and_beta_go_with_the_request(tmp_path, monkeypatch):
    srv = FakeAnthropic([[text("ok")]])
    try:
        monkeypatch.setenv("FH_ANTHROPIC_KEY", "test-key")
        h = make_session(tmp_path, srv.url, provider="anthropic", model="claude-opus-5-5",
                         api_key_env="FH_ANTHROPIC_KEY", speed="fast", max_turns=2)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert srv.requests[0]["speed"] == "fast"
    assert "fast-mode-2026-02-01" in srv.headers[0].get("anthropic-beta", "")


def test_anthropic_without_fast_sends_neither(tmp_path, monkeypatch):
    srv = FakeAnthropic([[text("ok")]])
    try:
        monkeypatch.setenv("FH_ANTHROPIC_KEY", "test-key")
        h = make_session(tmp_path, srv.url, provider="anthropic", model="claude-opus-5-5",
                         api_key_env="FH_ANTHROPIC_KEY", max_turns=2)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert "speed" not in srv.requests[0]
    assert "fast-mode" not in srv.headers[0].get("anthropic-beta", "")


def test_fast_toggles_the_responses_tier_for_this_session_only(tmp_path):
    srv, drv = started(tmp_path, [])
    try:
        assert drv.app.agent.cfg.get("service_tier") is None
        drv.send("/fast\r")
        wait_until(lambda: drv.app.agent.cfg.get("service_tier") == "priority", what="fast on")
        wait_until(lambda: "Fast mode: on" in drv.out, what="the notice")
        assert json.loads((drv.app.dir / "config.json").read_text())["service_tier"] == "priority"
        assert session.load_settings().get("service_tier") is None
        drv.send("/fast off\r")
        wait_until(lambda: drv.app.agent.cfg.get("service_tier") is None, what="fast off")
        wait_until(lambda: "Fast mode: off" in drv.out, what="the notice")
        assert json.loads((drv.app.dir / "config.json").read_text())["service_tier"] is None
        drv.quit()
    finally:
        srv.close()


def test_fast_toggles_anthropic_speed(tmp_path):
    srv = FakeAnthropic([])
    session.save_setting("api_base", srv.url)
    drv = Driver(session.create(tmp_path, interactive=True,
                                overrides={"provider": "anthropic", "model": "claude-opus-5-5",
                                           "api_base": srv.url, "auth": "none"}), tmp_path)
    try:
        assert drv.app.agent.provider.name == "anthropic"
        drv.send("/fast\r")
        wait_until(lambda: drv.app.agent.cfg.get("speed") == "fast", what="speed fast")
        wait_until(lambda: "speed fast" in drv.out, what="the notice")
        drv.send("/fast\r")
        wait_until(lambda: drv.app.agent.cfg.get("speed") is None, what="speed unset")
        drv.quit()
    finally:
        srv.close()


def test_fast_says_so_with_a_provider_that_has_no_fast_mode(tmp_path):
    srv, drv = started(tmp_path, [], provider="openai-chat")
    try:
        drv.send("/fast\r")
        wait_until(lambda: "not available with this provider" in drv.out, what="the notice")
        assert drv.app.agent.cfg.get("service_tier") is None and drv.app.agent.cfg.get("speed") is None
        drv.quit()
    finally:
        srv.close()


def test_config_api_sets_fast_for_the_session_only(client):
    sid = wb.create(client)
    controller = client.hub.controller(sid)
    assert controller.state()["service_tier"] is None
    status, data = client.request(f"/api/sessions/{sid}/config", {"key": "service_tier", "value": "priority"})
    assert status == 200 and data["state"]["service_tier"] == "priority"
    assert json.loads((controller.dir / "config.json").read_text())["service_tier"] == "priority"
    assert session.load_settings().get("service_tier") is None
    status, data = client.request(f"/api/sessions/{sid}/config", {"key": "speed", "value": "fast"})
    assert status == 200 and data["state"]["speed"] == "fast"
    status, data = client.request(f"/api/sessions/{sid}/config", {"key": "speed", "value": "slow"})
    assert status == 409 and "fast, or null" in data["error"]
