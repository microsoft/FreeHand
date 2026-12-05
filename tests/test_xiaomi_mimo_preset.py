"""The Xiaomi MiMo preset: login and the Web overview, plus the request fields MiMo's Chat API documents."""
from __future__ import annotations

import io
import json
import sys

import pytest

from freehand import cli, connections, modelicons, session
from freehand.runtime import providers

MIMO_BASE = "https://api.xiaomimimo.com/v1"
TOKEN_PLAN_BASE = "https://token-plan-sgp.xiaomimimo.com/v1"


def test_login_writes_the_preset_and_the_context_window_comes_from_metadata(tmp_path, monkeypatch, capsys):
    for env in {v[2] for v in cli.KEY_SERVICES.values()}:
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO("mimo-secret-key\n"))
    assert cli.main(["login", "xiaomi-mimo"]) == 0
    assert "New sessions use Xiaomi MiMo" in capsys.readouterr().out
    cfg = json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())
    assert cfg["provider"] == "openai-chat" and cfg["api_base"] == MIMO_BASE
    assert cfg["api_key_env"] == "MIMO_API_KEY" and cfg["model"] == "mimo-v2.6-pro"
    assert cfg["context_window"] == 1048560                # from the bundled models.dev metadata, not CONTEXT_WINDOWS


def test_overview_offers_the_preset_and_the_icon_is_bundled():
    preset = next(p for p in connections.overview()["presets"] if p["id"] == "xiaomi-mimo")
    assert preset["name"] == "Xiaomi MiMo"
    assert preset["config"] == {"provider": "openai-chat", "api_key_env": "MIMO_API_KEY", "api_base": MIMO_BASE,
                                "model": "mimo-v2.6-pro", "auth": "api_key"}
    assert modelicons.icon_for("xiaomi-mimo") == "xiaomimimo"


class Stub:
    """The request-body surface Chat.body reads, without a real agent."""

    prompt = "sys"
    tools = []

    def __init__(self, api_base, effort="medium", max_output_tokens=None):
        self.items = [{"role": "user", "content": "hi"},
                      {"role": "assistant", "content": "", "tool_calls": [
                          {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]},
                      {"role": "tool", "tool_call_id": "c1", "content": "ok"}]
        self.cfg = {"api_base": api_base, "model": "mimo-v2.6-pro", "reasoning_effort": effort,
                    "send_reasoning": "auto", "max_output_tokens": max_output_tokens}


@pytest.mark.parametrize("effort", ["low", "medium", "high"])
@pytest.mark.parametrize("base", [MIMO_BASE, TOKEN_PLAN_BASE])
def test_thinking_follows_the_documented_switch(base, effort):
    body = providers.Chat().body(Stub(base, effort=effort))
    assert body["thinking"] == {"type": "enabled"} and "reasoning_effort" not in body


@pytest.mark.parametrize("base", [MIMO_BASE, TOKEN_PLAN_BASE])
def test_none_disables_thinking(base):
    body = providers.Chat().body(Stub(base, effort="none"))
    assert body["thinking"] == {"type": "disabled"} and "reasoning_effort" not in body


@pytest.mark.parametrize("base", [MIMO_BASE, TOKEN_PLAN_BASE])
def test_tool_call_messages_carry_reasoning_content_back(base):
    p = providers.Chat()
    body = p.body(Stub(base))
    assistant = next(m for m in body["messages"] if m["role"] == "assistant" and m.get("tool_calls"))
    assert assistant["reasoning_content"] == ""            # MiMo requires the field on tool-call turns
    stub = Stub(base)
    stub.items[1]["reasoning_content"] = "let me look first"
    body = p.body(stub)
    assistant = next(m for m in body["messages"] if m["role"] == "assistant" and m.get("tool_calls"))
    assert assistant["reasoning_content"] == "let me look first"


@pytest.mark.parametrize("base", [MIMO_BASE, TOKEN_PLAN_BASE])
def test_the_output_limit_uses_mimos_field_name(base):
    body = providers.Chat().body(Stub(base, max_output_tokens=4096))
    assert body["max_completion_tokens"] == 4096 and "max_tokens" not in body


def test_other_hosts_are_unchanged():
    body = providers.Chat().body(Stub("https://gateway.invalid/v1", max_output_tokens=4096))
    assert body["max_tokens"] == 4096 and "max_completion_tokens" not in body
    assert "thinking" not in body and "reasoning_effort" not in body
    assert "reasoning_content" not in body["messages"][2]
