"""Offline checks for web-only, opt-in failover between ChatGPT profiles."""
from __future__ import annotations

import json
import time

import pytest

from fakes import signed_in_store
from freehand.runtime import agent, auth, providers
import test_server

client = test_server.client


@pytest.fixture
def profiles(isolated_home):
    signed_in_store(isolated_home)
    store = auth.Store()
    record = store.active()
    accounts = {k: dict(record, subject=k, access_token=k) for k in ("one", "two", "three")}
    store.save({"active": "three", "accounts": accounts})
    return store


def policy(client, enabled=True):
    ids = [row["id"] for row in client.hub.chatgpt_accounts()]
    assert client.request("/api/chatgpt/auto-switch", {"enabled": enabled, "ids": ids})[0] == 200


def runtime(tmp_path):
    a = agent.Agent(tmp_path)
    a.web_accounts = True
    a.meta = {}
    a.cfg = {"provider": providers.RESPONSES, "auth": "chatgpt", "api_base": auth.RESOURCE,
             "stream_max_retries": 0, "unbounded_connection_retries": False}
    return a


def limit():
    error = {"code": agent.USAGE_LIMIT_CODE, "resets_in_seconds": 120}
    return providers.HTTPStatusError(429, json.dumps({"error": error}), None)


def test_opt_in_is_checked_on_the_next_request_in_an_open_chat(client, profiles, tmp_path):
    a = runtime(tmp_path)
    seen, changes = [], []
    a.observe = lambda kind, **kw: changes.append(kind)

    def send(profile, kind):
        seen.append(profile)
        if profile == "three":
            raise limit()
        return {"ok": True}

    a._send_request = send
    assert not client.hub.web_auto_switch()
    with pytest.raises(agent.ModelError):
        a.call_model()
    assert seen == ["three"]
    row = client.hub.chatgpt_accounts()[-1]
    assert row["limited_until"] > time.time() and not row.get("signin")
    path = "/api/chatgpt/auto-switch"
    assert client.request(path, {"enabled": True, "ids": []})[0] == 409
    assert client.request(path, {"enabled": True}, token=False)[0] == 403
    policy(client)
    assert a.call_model()["ok"] and a.call_model()["ok"]
    assert seen == ["three", "one", "one"]
    assert changes == ["account_switched"] and auth.Store().load()["active"] == "one"


@pytest.mark.parametrize("case", ["empty", "text", "tool", "withdraw", "re-enable", "manual", "cancel", "all",
                                  "other-429", "off", "gateway", "cli"])
def test_only_retry_an_early_plan_limit_with_current_consent(client, profiles, tmp_path, case):
    a = runtime(tmp_path)
    if case != "off":
        policy(client)
    if case == "gateway":
        a.cfg["gateway"] = True
    if case == "cli":
        a.web_accounts = False
    seen = []

    def send(profile, kind):
        seen.append(profile)
        if profile != "three" and case != "all":
            return {"ok": True}
        if case in ("withdraw", "re-enable"):
            policy(client, False)
            if case == "re-enable":
                policy(client)
        elif case == "manual":
            assert profiles.select("two") and profiles.select("three")
        elif case == "cancel":
            a.cancel()
        elif case == "other-429":
            raise providers.HTTPStatusError(429, '{"error":{"code":"other"}}', None)
        elif case == "tool":
            a._on_stream("response.output_item.added", {"item": {"type": "function_call"}})
        elif case in ("empty", "text"):
            a._on_stream("response.output_text.delta", {"delta": "" if case == "empty" else "hello"})
            raise providers.StreamFailure(agent.USAGE_LIMIT_CODE, limit().body)
        raise limit()

    a._send_request = send
    if case == "empty":
        assert a.call_model()["ok"] and seen == ["three", "one"]
        return
    with pytest.raises(agent.Cancelled if case == "cancel" else agent.ModelError):
        a.call_model()
    if case == "all":
        with pytest.raises(agent.ModelError) as failure:
            a.call_model()
        assert failure.value.web_accounts_unavailable
    assert seen == (["three", "one", "two"] if case == "all" else ["three"])
    assert profiles.load()["active"] == "three"
