"""Z.ai GLM Coding Plan: one subscription key across Chat Completions, Anthropic Messages, and Responses."""

from __future__ import annotations

import io
import json
import sys
from types import SimpleNamespace

import pytest
import test_workbench as wb
from fake_providers import FakeAnthropic, FakeChat, text
from fakes import FakeResponses, load_runtime, make_session, meta, say

from freehand import cli, connections, modelicons, server, session, ui
from freehand.runtime import agent as runtime_agent
from freehand.runtime import auth, providers

client = wb.client

KEY = "zai-coding-key-never-shown"
STD_KEY = "zai-standard-key-never-shown"

ENDPOINTS = [
    ("zai-coding", "Z.ai Coding Plan", providers.CHAT, "https://api.z.ai/api/coding/paas/v4"),
    ("zai-coding-anthropic", "Z.ai Coding Plan (Anthropic)", providers.ANTHROPIC, "https://api.z.ai/api/anthropic"),
    ("zai-coding-responses", "Z.ai Coding Plan (Responses)", providers.RESPONSES, "https://api.z.ai/api/v1"),
]


@pytest.fixture(autouse=True)
def no_zai_keys(monkeypatch):
    for name in ("ZAI_API_KEY", "ZAI_CODING_API_KEY"):
        monkeypatch.delenv(name, raising=False)


def login(monkeypatch, *args, key=KEY):
    monkeypatch.setattr(sys, "stdin", io.StringIO(key + "\n"))
    return cli.main(["login", *args])


def new_config(tmp_path):
    return json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())


@pytest.mark.parametrize("service, label, provider, api_base", ENDPOINTS)
def test_login_configures_each_zai_coding_plan_endpoint(
    tmp_path, monkeypatch, capsys, service, label, provider, api_base
):
    assert login(monkeypatch, service, "--default") == 0
    out = capsys.readouterr().out
    assert f"New sessions use {label}" in out and KEY not in out
    assert auth.Store().api_keys()["ZAI_CODING_API_KEY"] == KEY
    cfg = new_config(tmp_path)
    assert cfg["provider"] == provider and cfg["api_key_env"] == "ZAI_CODING_API_KEY"
    assert cfg["api_base"] == api_base and cfg["model"] == "glm-5.4"
    assert cfg["context_window"] == 1000000
    assert cfg["reasoning_effort"] == "high"
    assert session.model_efforts(cfg) == ["low", "high", "max"]
    assert session.credentials_problem(cfg) is None
    assert runtime_agent.plan_signs(cfg) is False


def test_coding_plan_key_stays_separate_from_standard_zai_key(monkeypatch):
    assert login(monkeypatch, "zai", key=STD_KEY) == 0
    assert login(monkeypatch, "zai-coding", "--default", key=KEY) == 0
    keys = auth.Store().api_keys()
    assert keys["ZAI_API_KEY"] == STD_KEY and keys["ZAI_CODING_API_KEY"] == KEY

    assert cli.main(["logout", "zai-coding"]) == 0
    keys = auth.Store().api_keys()
    assert "ZAI_CODING_API_KEY" not in keys and keys["ZAI_API_KEY"] == STD_KEY


def test_coding_plan_responses_never_uses_chatgpt_sign_in(tmp_path, monkeypatch):
    store = auth.Store()
    store.save({"active": "u", "accounts": {"u": {"refresh_token": "r", "plan_usage": {"primary": {}}}}})
    assert login(monkeypatch, "zai-coding-responses", "--default") == 0
    cfg = new_config(tmp_path)
    assert cfg["provider"] == providers.RESPONSES and cfg["api_base"] == "https://api.z.ai/api/v1"
    assert runtime_agent.plan_signs(cfg) is False


def test_coding_plan_connections_are_recognized_and_classified_as_a_plan():
    for service, label, provider, api_base in ENDPOINTS:
        cfg = {"provider": provider, "api_key_env": "ZAI_CODING_API_KEY", "api_base": api_base, "model": "glm-5.4"}
        assert session.service_of(provider, api_base) == service
        assert connections.label(cfg) == label
        assert server.Hub.current_service(cfg) == service
        assert ui.service_text(cfg) == "Z.ai Coding Plan"
        assert ui.service_text(cfg) in ui.PLAN_SERVICES
        slug = modelicons.icon_for(service)
        assert slug == "zai" and modelicons.svg(slug).startswith(b"<svg")

    standard = {
        "provider": providers.CHAT,
        "api_key_env": "ZAI_API_KEY",
        "api_base": "https://api.z.ai/api/paas/v4",
        "model": "glm-5.3",
    }
    assert session.service_of(providers.CHAT, standard["api_base"]) == "zai"
    assert ui.service_text(standard) == "Z.ai GLM API" and ui.service_text(standard) not in ui.PLAN_SERVICES

    gw = {
        "provider": providers.RESPONSES,
        "api_base": "https://api.z.ai/api/v1",
        "gateway": {"api_base": "https://api.z.ai/api/v1", "api_key_env": "GW_KEY"},
    }
    assert ui.service_text(gw) == "api.z.ai" and server.Hub.current_service(gw) is None

    for provider, bad in (
        (providers.CHAT, "https://api.z.ai.evil.com/api/coding/paas/v4"),
        (providers.ANTHROPIC, "https://evil.example/api/anthropic"),
        (providers.RESPONSES, "https://api.z.ai/api/v1/extra"),
    ):
        assert session.service_of(provider, bad) is None


def test_web_presets_and_credentials_offer_all_three_coding_plan_endpoints(tmp_path):
    presets = {p["id"]: p for p in connections.overview()["presets"]}
    for service, label, provider, api_base in ENDPOINTS:
        preset = presets[service]
        assert preset["name"] == label and "places" not in preset and "deployment" not in preset
        assert preset["config"] == {
            "provider": provider,
            "api_key_env": "ZAI_CODING_API_KEY",
            "api_base": api_base,
            "model": "glm-5.4",
            "auth": "api_key",
        }
        assert connections.validate(preset["config"])

    saved = connections.mutate(
        {"name": "Z.ai Coding Plan", "key": KEY, "default": True, "config": presets["zai-coding"]["config"]}
    )
    assert saved["ok"] and auth.Store().api_keys()["ZAI_CODING_API_KEY"] == KEY
    assert session.load_settings()["api_base"] == "https://api.z.ai/api/coding/paas/v4"

    hub = server.Hub(tmp_path)
    rows = {r["id"]: r for r in hub.credentials()}
    for service, _, provider, _ in ENDPOINTS:
        assert rows[service]["present"] is True and rows[service]["source"] == "saved"
        assert rows[service]["detail"] == "ZAI_CODING_API_KEY" and rows[service]["provider"] == provider
    assert rows["zai"]["present"] is False and rows["zai"]["detail"] == "ZAI_API_KEY"


def test_coding_plan_chat_endpoint_sends_bearer_key_and_glm_reasoning(tmp_path, monkeypatch):
    monkeypatch.setenv("ZAI_CODING_API_KEY", KEY)
    srv = FakeChat([{"content": "coding chat ok"}])
    try:
        h = make_session(
            tmp_path,
            srv.url + "/api/coding/paas/v4",
            provider=providers.CHAT,
            api_key_env="ZAI_CODING_API_KEY",
            model="glm-5.4",
            reasoning_effort="max",
            pricing_per_token=None,
        )
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert meta(h)["finish_summary"] == "coding chat ok"
    assert srv.paths[0] == "/api/coding/paas/v4/chat/completions"
    assert srv.headers[0]["authorization"] == f"Bearer {KEY}"
    assert srv.requests[0]["model"] == "glm-5.4"
    assert srv.requests[0]["thinking"] == {"type": "enabled"}
    assert srv.requests[0]["reasoning_effort"] == "max"


def test_coding_plan_chat_body_preserves_interleaved_reasoning_on_tool_turns():
    stub = SimpleNamespace(
        cfg={
            "api_base": "https://api.z.ai/api/coding/paas/v4",
            "model": "glm-5.4",
            "reasoning_effort": "high",
            "send_reasoning": "auto",
        },
        prompt="sys",
        tools=[],
        items=[
            {"role": "user", "content": "hi"},
            {
                "role": "assistant",
                "content": "",
                "reasoning_content": "plan",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "bash", "arguments": '{"command":"ls"}'},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": "ok"},
        ],
    )
    body = providers.Chat().body(stub)
    assert body["messages"][2]["reasoning_content"] == "plan"
    assert body["thinking"] == {"type": "enabled"} and body["reasoning_effort"] == "high"


def test_coding_plan_anthropic_endpoint_sends_x_api_key_and_adaptive_effort(tmp_path, monkeypatch):
    monkeypatch.setenv("ZAI_CODING_API_KEY", KEY)
    srv = FakeAnthropic([[text("coding anthropic ok")]])
    try:
        h = make_session(
            tmp_path,
            srv.url + "/api/anthropic",
            provider=providers.ANTHROPIC,
            api_key_env="ZAI_CODING_API_KEY",
            model="glm-5.4",
            reasoning_effort="high",
            pricing_per_token=None,
        )
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert meta(h)["finish_summary"] == "coding anthropic ok"
    assert srv.paths[0].startswith("/api/anthropic/v1/messages")
    assert srv.headers[0]["x-api-key"] == KEY
    assert srv.requests[0]["model"] == "glm-5.4"
    assert srv.requests[0]["thinking"]["type"] == "adaptive"
    assert srv.requests[0]["output_config"] == {"effort": "high"}


def test_coding_plan_responses_endpoint_sends_bearer_key_over_http(tmp_path, monkeypatch):
    monkeypatch.setenv("ZAI_CODING_API_KEY", KEY)
    srv = FakeResponses([[say("coding responses ok")]])
    try:
        h = make_session(
            tmp_path,
            srv.url + "/api/v1",
            provider=providers.RESPONSES,
            auth="auto",
            api_key_env="ZAI_CODING_API_KEY",
            model="glm-5.4",
            reasoning_effort="high",
            pricing_per_token=None,
        )
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert meta(h)["finish_summary"] == "coding responses ok"
    assert srv.paths[0] == "/api/v1/responses" and srv.headers[0]["Authorization"] == f"Bearer {KEY}"
    assert srv.requests[0]["model"] == "glm-5.4" and srv.requests[0]["store"] is False
    assert srv.requests[0]["reasoning"]["effort"] == "high"


def test_usage_rows_classify_all_coding_plan_endpoints_as_plan_and_standard_zai_as_api(client):
    from test_no_project import record

    for _, _, provider, api_base in ENDPOINTS:
        sid = wb.create(client, True)
        c = client.hub.controller(sid)
        record(c.dir, "A task", 1)
        cfg = json.loads((c.dir / "config.json").read_text(encoding="utf-8"))
        cfg.update(provider=provider, api_base=api_base, api_key_env="ZAI_CODING_API_KEY", model="glm-5.4")
        (c.dir / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        row = next(r for r in wb.get(client, "usage")[1]["items"] if r["id"] == sid)
        assert (row["service"], row["plan"]) == ("Z.ai Coding Plan", True)

    sid = wb.create(client, True)
    c = client.hub.controller(sid)
    record(c.dir, "Standard", 1)
    cfg = json.loads((c.dir / "config.json").read_text(encoding="utf-8"))
    cfg.update(
        provider=providers.CHAT, api_base="https://api.z.ai/api/paas/v4", api_key_env="ZAI_API_KEY", model="glm-5.3"
    )
    (c.dir / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    row = next(r for r in wb.get(client, "usage")[1]["items"] if r["id"] == sid)
    assert (row["service"], row["plan"]) == ("Z.ai GLM API", False)
