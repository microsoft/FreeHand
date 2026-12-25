"""DeepInfra: an OpenAI-compatible chat preset listed next to AI/ML API in More services."""
from __future__ import annotations

import io
import json
import sys

import pytest

from fake_providers import FakeChat
from fakes import load_runtime, make_session, meta
from freehand import cli, connections, modelicons, server, session, ui
from freehand.runtime import auth, providers

KEY = "deepinfra-key-never-shown"
MODEL = "deepseek-ai/DeepSeek-V4.1-Flash-1214"
BASE = "https://api.deepinfra.com/v1/openai"


@pytest.fixture(autouse=True)
def no_deepinfra_key(monkeypatch):
    monkeypatch.delenv("DEEPINFRA_API_KEY", raising=False)


def login(monkeypatch, *args):
    monkeypatch.setattr(sys, "stdin", io.StringIO(KEY + "\n"))
    return cli.main(["login", *args])


def new_config(tmp_path):
    return json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())


def test_login_deepinfra_saves_key_and_uses_chat_endpoint_without_changing_default_login(tmp_path, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(auth, "login", lambda *a, **kw: seen.append(True) or ({"email": "u@example.com",
                                                                              "plan_usage": True}, True))
    assert cli.main(["login"]) == 0 and seen == [True]
    capsys.readouterr()
    assert login(monkeypatch, "deepinfra") == 0
    out = capsys.readouterr().out
    assert "New sessions use DeepInfra" in out and KEY not in out
    assert auth.Store().api_keys()["DEEPINFRA_API_KEY"] == KEY
    cfg = new_config(tmp_path)
    assert cfg["provider"] == providers.CHAT and cfg["api_key_env"] == "DEEPINFRA_API_KEY"
    assert cfg["api_base"] == BASE
    assert cfg["model"] == MODEL
    assert session.credentials_problem(cfg) is None


def test_login_deepinfra_keeps_existing_default_unless_default_flag_is_passed(monkeypatch, capsys):
    auth.Store().set_api_key("OPENAI_API_KEY", "sk-ope...ting")
    session.set_default_provider(providers.RESPONSES)
    assert login(monkeypatch, "deepinfra") == 0
    out = capsys.readouterr().out
    assert "freehand login deepinfra --default" in out
    assert session.load_settings().get("provider", providers.RESPONSES) == providers.RESPONSES
    assert login(monkeypatch, "deepinfra", "--default") == 0
    assert session.load_settings()["provider"] == providers.CHAT
    assert session.load_settings()["api_base"] == BASE


def test_deepinfra_is_listed_after_deepseek_in_presets():
    presets = connections.overview()["presets"]
    ids = [p["id"] for p in presets]
    assert ids.index("deepinfra") == ids.index("deepseek") + 1
    preset = next(p for p in presets if p["id"] == "deepinfra")
    assert preset["name"] == "DeepInfra"
    assert preset["config"] == {
        "provider": providers.CHAT, "api_key_env": "DEEPINFRA_API_KEY",
        "api_base": BASE, "model": MODEL, "auth": "api_key",
    }
    assert modelicons.icon_for("deepinfra") == "deepinfra-color"
    assert connections.label(preset["config"]) == "DeepInfra"
    assert server.Hub.current_service(preset["config"]) == "deepinfra"
    saved = connections.mutate({"name": "DeepInfra", "key": KEY, "default": True, "config": preset["config"]})
    assert saved["ok"] and auth.Store().api_keys()["DEEPINFRA_API_KEY"] == KEY
    settings = session.load_settings()
    assert settings["provider"] == providers.CHAT and settings["api_base"] == BASE
    assert settings["api_key_env"] == "DEEPINFRA_API_KEY" and settings["model"] == MODEL


def test_deepinfra_sends_bearer_key_to_chat_completions(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPINFRA_API_KEY", KEY)
    srv = FakeChat([{"content": "deepinfra ok"}])
    try:
        h = make_session(tmp_path, srv.url + "/v1", provider=providers.CHAT,
                         api_key_env="DEEPINFRA_API_KEY", model=MODEL, pricing_per_token=None)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert meta(h)["finish_summary"] == "deepinfra ok"
    assert srv.paths[0] == "/v1/chat/completions" and srv.headers[0]["authorization"] == f"Bearer {KEY}"
    assert srv.requests[0]["model"] == MODEL


def test_model_list_asks_deepinfra_for_this_apps_order(monkeypatch):
    seen = []
    listing = {"data": [{"id": MODEL, "metadata": {"context_length": 1048576, "tags": ["chat"]}}]}
    monkeypatch.setattr(auth, "get_json", lambda url, *a, **kw: seen.append(url) or listing)
    models = session.refresh_models(KEY, BASE, providers.CHAT)
    assert seen == [BASE + "/models?sort_by=freehand&filter=with_meta"]
    assert models == [{"slug": MODEL, "display_name": None, "context_window": 1048576}]
    assert session.models_cache()["models"][MODEL]["context_window"] == 1048576


def test_other_services_list_models_at_the_plain_address(monkeypatch):
    seen = []
    monkeypatch.setattr(auth, "get_json", lambda url, *a, **kw: seen.append(url) or {"data": [{"id": "m"}]})
    session.refresh_models(KEY, "https://api.example.com/v1", providers.CHAT)
    session.refresh_models(KEY, "https://api.deepseek.com/v1", providers.CHAT)
    assert seen == ["https://api.example.com/v1/models", "https://api.deepseek.com/v1/models"]


def test_model_list_pickers_send_the_same_query(monkeypatch):
    seen = []
    monkeypatch.setattr(auth, "get_json", lambda url, *a, **kw: seen.append(url) or {"data": [{"id": MODEL}]})
    cfg = {"provider": providers.CHAT, "api_base": BASE, "api_key_env": "DEEPINFRA_API_KEY", "model": MODEL}
    monkeypatch.setenv("DEEPINFRA_API_KEY", KEY)
    assert ui.list_models(cfg) == [MODEL]
    assert seen == [BASE + "/models?sort_by=freehand&filter=with_meta"]
