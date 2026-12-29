"""OpenCode Zen and OpenCode Go: one key, Chat Completions presets, a session header Go requires, and Go's allowances.
Nothing here reaches opencode.ai: requests are captured or answered by stand-ins."""
from __future__ import annotations

import io
import json
import sys
import urllib.error
from types import SimpleNamespace

import pytest

import test_workbench
from freehand import cli, connections, limits, server, session, ui
from freehand.runtime import auth, providers

KEY = "opencode-key-never-shown"
ZEN = "https://opencode.ai/inference/openai/v1"
GO = "https://opencode.ai/inference/go/openai/v1"
GO_ANTHROPIC = "https://opencode.ai/inference/go/anthropic"
GO_FORMATS = [(providers.CHAT, GO), (providers.RESPONSES, GO), (providers.ANTHROPIC, GO_ANTHROPIC)]
SID = "00000000000040008000000000000001"
client = test_workbench.client          # the fixture, under its own name here


@pytest.fixture(autouse=True)
def no_opencode_key(monkeypatch):
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)


def login(monkeypatch, *args):
    monkeypatch.setattr(sys, "stdin", io.StringIO(KEY + "\n"))
    return cli.main(["login", *args])


def new_config(tmp_path):
    return json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())


def test_login_opencode_go_saves_one_key_that_zen_shares(tmp_path, monkeypatch, capsys):
    assert login(monkeypatch, "opencode-go") == 0
    out = capsys.readouterr().out
    assert "New sessions use OpenCode Go" in out and KEY not in out
    assert auth.Store().api_keys()["OPENCODE_API_KEY"] == KEY
    cfg = new_config(tmp_path)
    assert (cfg["provider"], cfg["api_base"], cfg["api_key_env"], cfg["model"]) == (
        providers.CHAT, GO, "OPENCODE_API_KEY", "kimi-k3.1-pro")
    assert session.service_settings("opencode") == {"api_base": ZEN, "api_key_env": "OPENCODE_API_KEY",
                                                    "model": "kimi-k3.1-pro"}


def test_each_service_is_recognized_and_go_is_named_as_a_plan():
    go = {"provider": providers.CHAT, "api_base": GO, "api_key_env": "OPENCODE_API_KEY"}
    zen = {**go, "api_base": ZEN}
    assert (connections.label(go), connections.label(zen)) == ("OpenCode Go", "OpenCode Zen")
    assert (server.Hub.current_service(go), server.Hub.current_service(zen)) == ("opencode-go", "opencode")
    assert ui.service_text(go) == "OpenCode Go plan" and "OpenCode Go plan" in ui.PLAN_SERVICES
    assert ui.service_text(zen) == "OpenCode Zen API" and "OpenCode Zen API" not in ui.PLAN_SERVICES
    assert session.service_of(providers.CHAT, "https://opencode.ai.evil.com/inference/go/openai/v1") is None


def test_the_page_offers_both_presets_without_the_plan_marker_in_their_settings():
    presets = {p["id"]: p for p in connections.overview()["presets"]}
    for name, base in (("opencode", ZEN), ("opencode-go", GO)):
        config = presets[name]["config"]
        assert config["api_base"] == base and "plan" not in config
        assert connections.validate(config)["api_key_env"] == "OPENCODE_API_KEY"


@pytest.mark.parametrize("base, sent", [
    (GO, True), (ZEN, True), ("https://opencode.ai/inference/anthropic", True), ("https://api.opencode.ai/v1", True),
    ("https://opencode.ai.evil.com/v1", False), ("https://notopencode.ai/v1", False),
    ("https://openrouter.ai/api/v1", False), ("", False)])
def test_the_session_header_goes_only_to_opencode(base, sent):
    expected = {"x-opencode-session": "00000000-0000-4000-8000-000000000001"} if sent else {}
    assert providers.session_headers(base, SID) == expected


class Captured(Exception):
    pass


def agent(base, model="kimi-k3.1-pro"):
    return SimpleNamespace(cfg={"model": model, "api_base": base, "reasoning_effort": "high", "stream": True},
                           prompt="You are a test agent.", items=[{"role": "user", "content": "hi"}],
                           tools=[], meta={"session_id": SID}, request_ends=[], sending=lambda *a, **k: None)


@pytest.mark.parametrize("prov, model", [(providers.Chat, "kimi-k3.1-pro"), (providers.Responses, "gpt-6-luna")])
def test_chat_and_responses_send_the_session_header_to_go(monkeypatch, prov, model):
    seen = {}

    def post(agent, url, headers, body, read):
        seen.update(url=url, headers=headers)
        raise Captured
    monkeypatch.setattr(providers, "_post", post)
    a = agent(GO, model)
    if prov is providers.Responses:
        a.items = [{"role": "user", "content": [{"type": "input_text", "text": "hi"}]}]
    with pytest.raises(Captured):
        prov().send(a, KEY, "api_key")
    assert seen["url"].startswith(GO + "/")
    assert seen["headers"]["x-opencode-session"] == "00000000-0000-4000-8000-000000000001"
    assert seen["headers"]["Authorization"] == f"Bearer {KEY}"


def test_messages_send_the_session_header_through_the_sdk_client(monkeypatch):
    seen, real = {}, providers.anthropic_client

    def client(*args, **kwargs):
        seen.update(kwargs)
        raise Captured
    monkeypatch.setattr(providers, "anthropic_client", client)
    with pytest.raises(Captured):
        providers.Anthropic().send(agent("https://opencode.ai/inference/go/anthropic", "claude-haiku-5-5"),
                                   KEY, "api_key")
    assert seen["headers"] == {"x-opencode-session": "00000000-0000-4000-8000-000000000001"}
    sdk = real(KEY, "https://opencode.ai/inference/go/anthropic", headers=seen["headers"])
    assert sdk.default_headers["x-opencode-session"] == "00000000-0000-4000-8000-000000000001"
    assert "x-opencode-session" not in real(KEY, "https://api.anthropic.com").default_headers


LISTING = {"object": "list", "data": [
    {"id": "kimi-k3.1-pro", "type": "chat", "cost": {"text": {"input": {"price": 3}, "output": {"price": 15}}}},
    {"id": "claude-haiku-5-5", "type": "chat", "cost": {"text": {"input": {"price": 0.1}, "output": {"price": 0.5}}}},
    {"id": "big-pickle", "type": "chat", "cost": {"text": {"input": {"price": 0}, "output": {"price": 0}}}},
    {"id": "beam-contributor", "type": "chat", "cost": {"text": {"input": {"price": 0}, "output": {"price": 0}}}},
    {"id": "text-embedding-3-small", "type": "embedding"},
    {"id": "jev-1.14", "type": "decision"},
    {"id": "unpriced", "type": "chat"}]}


def test_the_model_list_keeps_chat_models_and_leaves_out_zens_free_ones(monkeypatch):
    monkeypatch.setattr(auth, "get_json", lambda url, token=None, timeout=60: LISTING)

    def ids(base):
        return [m["slug"] for m in auth.list_models(KEY, base)]
    assert ids(ZEN) == ["kimi-k3.1-pro", "claude-haiku-5-5", "unpriced"]
    assert ids(GO) == ["kimi-k3.1-pro", "claude-haiku-5-5", "big-pickle", "beam-contributor", "unpriced"]
    assert len(ids("https://llm.example/v1")) == len(LISTING["data"])       # another service's list is left alone
    listed = session.refresh_models(KEY, ZEN, timeout=5)                  # the list `check` and the caches use
    assert [m["slug"] for m in listed] == ids(ZEN)


def test_opencodes_context_limit_is_kept_as_the_models_context_window(monkeypatch):
    listing = {"data": [{"id": "kimi-k3.1-pro", "type": "chat", "limit": {"context": 262144, "output": 32768}}]}
    monkeypatch.setattr(auth, "get_json", lambda url, token=None, timeout=60: listing)
    assert session.refresh_models(KEY, GO, timeout=5)[0]["context_window"] == 262144
    assert session.models_cache()["models"]["kimi-k3.1-pro"]["context_window"] == 262144


def test_model_lists_are_asked_for_with_freehands_name_not_urllibs(monkeypatch):
    seen = {}

    def urlopen(request, timeout=None):
        seen["agent"] = request.get_header("User-agent")
        return Reply(json.dumps(LISTING).encode())
    monkeypatch.setattr(auth, "api_opener", lambda: SimpleNamespace(open=urlopen))
    assert auth.list_models(KEY, GO) and seen["agent"] == auth.USER_AGENT


class Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


USAGE = {"usage": {"rolling": {"status": "ok", "percent": 12, "resetsAt": "2026-12-06T20:33:13.154Z"},
                   "weekly": {"status": "ok", "percent": 41, "resetsAt": "2026-12-07T00:00:00.000Z"},
                   "monthly": {"status": "rate-limited", "percent": 100, "resetsAt": "2026-12-26T08:43:31.000Z"}}}


def test_go_allowances_become_three_windows_read_with_the_saved_key(monkeypatch):
    seen = {}

    def urlopen(request, timeout=None):
        seen.update(url=request.full_url, auth=request.get_header("Authorization"))
        return Reply(json.dumps(USAGE).encode())
    monkeypatch.setattr(auth, "api_opener", lambda: SimpleNamespace(open=urlopen))
    assert limits.opencode_go(None)["state"] == "error" and not seen       # no key: nothing is asked
    auth.Store().set_api_key("OPENCODE_API_KEY", KEY)
    got = limits.read("opencode-go", fresh=True)
    assert seen == {"url": "https://opencode.ai/inference/go/v1/usage", "auth": f"Bearer {KEY}"}
    assert got["state"] == "ok" and "plan" not in got and got["service"] == ui.service_text(
        {"provider": providers.CHAT, "api_base": GO}) and KEY not in json.dumps(got)
    assert [(w["id"], w["minutes"], w["used_percent"]) for w in got["windows"]] == [
        ("rolling", 300, 12.0), ("weekly", 10080, 41.0), ("monthly", 43200, 100.0)]
    assert got["windows"][1]["resets_at"] == 1796601600.0


def test_go_usage_rejects_a_malformed_key_before_sending_it(monkeypatch):
    monkeypatch.setenv("OPENCODE_API_KEY", KEY + "\ninvalid")
    monkeypatch.setattr(auth, "get_json", lambda *a, **kw: pytest.fail("Unexpected usage request"))
    result = limits.read("opencode-go", fresh=True)
    assert result["state"] == "error" and "Invalid API key" in result["detail"]
    assert KEY not in json.dumps(result)


def test_go_forbidden_is_shown_only_for_the_active_go_connection(client, monkeypatch):
    monkeypatch.setenv("OPENCODE_API_KEY", KEY)
    monkeypatch.setattr(limits, "_cache", {})
    real = auth.api_opener().open
    requests = []

    def urlopen(request, timeout=None):
        if getattr(request, "full_url", "") == limits.OPENCODE_USAGE:
            requests.append(request.full_url)
            if request.get_header("Authorization") == f"Bearer {KEY}":
                raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {},
                                             io.BytesIO(b'{"error": {"type": "EntitlementError"}}'))
            return Reply(json.dumps(USAGE).encode())
        return real(request, timeout=timeout)
    monkeypatch.setattr(auth, "api_opener", lambda: SimpleNamespace(open=urlopen))
    zen = {"provider": providers.CHAT, "api_base": ZEN, "api_key_env": "OPENCODE_API_KEY"}
    session.write_settings(zen)
    assert not any(r["id"] == "opencode-go" for r in test_workbench.get(client, "limits")[1]["items"])
    session.write_settings({**zen, "api_base": GO})
    row = next(r for r in test_workbench.get(client, "limits")[1]["items"] if r["id"] == "opencode-go")
    assert row["state"] == "error" and "403" in row["detail"] and "subscription" in row["detail"]
    assert row["manage"] == limits.OPENCODE_CONSOLE and KEY not in json.dumps(row)
    session.write_settings(zen)
    assert not any(r["id"] == "opencode-go" for r in test_workbench.get(client, "limits")[1]["items"])
    assert requests == [limits.OPENCODE_USAGE]

    monkeypatch.setenv("OPENCODE_API_KEY", "different-test-key")
    session.write_settings({**zen, "api_base": GO})
    row = next(r for r in test_workbench.get(client, "limits")[1]["items"] if r["id"] == "opencode-go")
    assert row["state"] == "ok"


@pytest.mark.parametrize("provider, base", GO_FORMATS, ids=["chat", "responses", "messages"])
def test_go_session_and_limits_use_the_plan_for_every_format(client, monkeypatch, provider, base):
    from test_no_project import record

    monkeypatch.setattr(limits, "_cache", {})
    real = auth.api_opener().open

    def urlopen(request, timeout=None):
        if getattr(request, "full_url", "") == limits.OPENCODE_USAGE:
            assert request.get_header("Authorization") == f"Bearer {KEY}"
            return Reply(json.dumps(USAGE).encode())
        return real(request, timeout=timeout)
    monkeypatch.setattr(auth, "api_opener", lambda: SimpleNamespace(open=urlopen))
    config = {"provider": provider, "api_base": base, "model": "claude-haiku-5-5"}
    status, result = test_workbench.post(client, "connection", name="Go", config=config, key=KEY, default=True)
    assert status == 200, result
    sid = test_workbench.create(client, True)
    record(client.hub.controller(sid).dir, "A task", 1)

    row = next(r for r in test_workbench.get(client, "usage")[1]["items"] if r["id"] == sid)
    assert (row["service"], row["plan"]) == ("OpenCode Go plan", True)
    assert client.hub.current_service(session.load_settings()) == "opencode-go"
    card = next(r for r in test_workbench.get(client, "limits")[1]["items"] if r["id"] == "opencode-go")
    assert card["state"] == "ok" and card["service"] == row["service"]


def test_the_limits_page_shows_go_once_a_key_is_there(client, monkeypatch):
    real = auth.api_opener().open

    def urlopen(request, timeout=None):                  # the page's own requests reach the test server
        if getattr(request, "full_url", "") == limits.OPENCODE_USAGE:
            return Reply(json.dumps(USAGE).encode())
        return real(request, timeout=timeout)
    monkeypatch.setattr(auth, "api_opener", lambda: SimpleNamespace(open=urlopen))
    assert not any(r["id"] == "opencode-go" for r in test_workbench.get(client, "limits")[1]["items"])
    monkeypatch.setenv("OPENCODE_API_KEY", KEY)
    rows = {r["id"]: r for r in test_workbench.get(client, "limits", fresh=1)[1]["items"]}
    assert rows["opencode-go"]["name"] == "OpenCode Go" and "plan" not in rows["opencode-go"]
    assert "opencode" not in rows                                          # Zen bills a balance: no allowances


@pytest.mark.parametrize("provider, base", GO_FORMATS)
def test_go_usage_never_defaults_to_the_provider_key(client, monkeypatch, provider, base):
    monkeypatch.setenv(providers.get(provider).api_key_env, "provider-only")
    monkeypatch.setenv("OPENCODE_API_KEY", KEY)
    monkeypatch.setattr(limits, "_cache", {})
    seen = []
    monkeypatch.setattr(limits, "opencode_go", lambda key: seen.append(key) or {"state": "ok"})
    session.write_settings({"provider": provider, "api_base": base})
    test_workbench.get(client, "limits")
    assert seen == [KEY]
