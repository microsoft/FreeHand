"""Named service profiles preserve settings, isolate discovery and never invoke model inference."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from freehand import connections, session, ui
from freehand.runtime import auth
import test_workbench as wb

client = wb.client


def post(client, **data):
    return wb.post(client, "connection", **data)


def state(client):
    status, data = wb.get(client, "connections")
    assert status == 200, data
    return data


def add(client, name="Work", config=None, **extra):
    config = config or {"provider": "openai-chat", "api_base": "https://work.example/v1", "model": "custom"}
    status, data = post(client, name=name, config=config, **extra)
    assert status == 200, data
    return data["id"]


def test_read_only_migration_and_legacy_settings_are_preserved(client):
    session.write_settings({"provider": "openai-chat", "model": "legacy", "auth": "none",
                            "api_base": "http://localhost:9000/v1", "bash_timeout_s": 39, "unknown": "keep"})
    before = session.settings_path().read_bytes()
    profiles = state(client)
    assert len(profiles["items"]) == 1 and profiles["active"] == "current"
    assert session.settings_path().read_bytes() == before
    cid = add(client)
    settings = session.read_settings()
    assert settings["model"] == "legacy" and settings["unknown"] == "keep" and settings["bash_timeout_s"] == 39
    assert settings["connections"]["current"]["config"]["model"] == "legacy"
    assert post(client, id=cid, operation="activate")[0] == 200
    assert session.new_config(client.hub.cwd, interactive=True)["model"] == "custom"
    assert post(client, id="current", operation="activate")[0] == 200
    assert session.new_config(client.hub.cwd, interactive=True)["model"] == "legacy"


def test_finish_preset_preserves_newer_edits_including_fields_supplied_by_preset(client):
    cfg = {"provider": "anthropic", "auth": "api_key", "api_key_env": "TEAM_KEY", "model": "old"}
    cid = add(client, "Work", cfg)
    edited = dict(cfg, model="new", context_window=64000)
    assert post(client, id=cid, name="Updated", config=edited)[0] == 200
    assert post(client, id=cid, name="Work", config=cfg, preset={"model": "preset"}, default=True)[0] == 200
    saved = session.read_settings()
    assert saved["connections"][cid] == {"name": "Updated", "config": edited}
    assert saved["active_connection"] == cid and saved["model"] == "new" and saved["context_window"] == 64000


def test_finish_preset_rejects_replaced_or_deleted_target_before_saving_key(client):
    cfg = {"provider": "anthropic", "auth": "api_key", "api_key_env": "TEAM_KEY", "model": "old"}
    cid = add(client, "Work", cfg)
    stale = dict(id=cid, name="Work", config=cfg, preset=cfg, key="fixture-only-key", default=True)
    assert post(client, id=cid, name="Updated", config=dict(cfg, api_key_env="NEW_KEY"))[0] == 200
    before = session.read_settings()
    assert post(client, **stale)[0] == 409
    assert session.read_settings() == before
    assert post(client, id=cid, operation="delete", confirm=True)[0] == 200
    assert post(client, **stale)[0] == 404
    assert cid not in session.read_settings()["connections"]
    assert not auth.Store().api_keys()


def test_same_model_in_two_connections_is_not_ambiguous(client):
    a = add(client, "A", {"provider": "openai-chat", "api_base": "https://a.example/v1", "model": "shared"},
            key="fake-a")
    b = add(client, "B", {"provider": "openai-chat", "api_base": "https://b.example/v1", "model": "shared"},
            key="fake-b")
    rows = {p["id"]: p for p in state(client)["items"]}
    assert rows[a]["config"]["api_key_env"] != rows[b]["config"]["api_key_env"]
    assert rows[a]["credential"]["source"] == "saved"
    assert "fake-a" not in json.dumps(rows) and "fake-b" not in session.settings_path().read_text()
    if os.name != "nt":                # there the file is private through the user profile's access list, not a mode
        if os.name != "nt":  # no mode bits on Windows: the profile directory keeps it private
            assert (auth.home() / "auth.json").stat().st_mode & 0o777 == 0o600
    for cid, host in [(a, "a"), (b, "b"), (a, "a")]:
        assert post(client, operation="activate", id=cid)[0] == 200
        cfg = session.new_config(client.hub.cwd, interactive=True)
        assert cfg["connection_id"] == cid and cfg["api_base"] == f"https://{host}.example/v1"


def test_profile_save_and_advanced_and_cli_default_writes_stay_in_sync(client):
    cid = add(client, default=True)
    assert wb.post(client, "advanced", values={"model": "advanced", "reasoning_effort": "low"})[0] == 200
    session.save_setting("model", "cli")
    assert post(client, operation="activate", id="current")[0] == 200
    assert post(client, operation="activate", id=cid)[0] == 200
    assert session.read_settings()["model"] == "cli"
    assert session.read_settings()["reasoning_effort"] == "low"


def test_builtin_default_switch_restores_previously_saved_connection(client):
    client.hub.use_service("deepseek")
    session.save_setting("model", "my-deepseek")
    session.save_setting("request_extra", {"temperature": 0.4})
    client.hub.use_service("anthropic")
    assert not session.read_settings().get("request_extra")
    client.hub.use_service("deepseek")
    assert session.read_settings()["model"] == "my-deepseek"
    assert session.read_settings()["request_extra"] == {"temperature": 0.4}


def test_delete_requires_nondefault_and_keeps_shared_keys_and_sessions(client):
    cid = add(client, key="fake-key", default=True)
    sid = wb.create(client)
    before = client.hub.controller(sid).agent.cfg.copy()
    assert post(client, operation="delete", id=cid, confirm=True)[0] == 409
    assert post(client, operation="activate", id="current")[0] == 200
    assert post(client, operation="delete", id=cid)[0] == 400
    assert post(client, operation="delete", id=cid, confirm=True)[0] == 200
    assert client.hub.controller(sid).agent.cfg == before
    assert "fake-key" in auth.Store().api_keys().values()


@pytest.mark.parametrize("config", [
    {"provider": "typo"}, {"api_base": "http://remote.example/v1"},
    {"auth": "chatgpt", "api_base": "https://proxy.example/v1"},
    {"provider": "openai-chat", "auth": "chatgpt"}, {"api_key_env": "BAD NAME"},
    {"context_window": True}, {"max_output_tokens": 0},
    {"model_options": {"private": {"headers": {"secret": "not-supported"}}}},
    {"model_options": {"private": {"context_window": -1}}},
    {"image_max_bytes": 4_000_001},
    {"model_options": {"private": {"image_max_bytes": False}}},
])
def test_invalid_profiles_do_not_modify_config_or_credentials(client, config):
    before = session.read_settings()
    assert post(client, name="Broken", config=config, key="fake-key")[0] == 400
    assert session.read_settings() == before
    assert "fake-key" not in auth.Store().api_keys().values()


def test_explicit_discovery_uses_selected_saved_connection_not_active_gateway(client, monkeypatch):
    session.save_setting("gateway", {"api_base": "https://gateway.example/v1", "api_key_env": "GW_KEY"})
    cfg = {"provider": "openai-chat", "api_base": "http://localhost:9000/v1", "auth": "none", "model": "local"}
    cid = add(client, "Local", cfg)
    calls = []
    monkeypatch.setattr(ui, "models_now", lambda config: calls.append(config.copy()) or ["local", "other"])
    monkeypatch.setattr(ui, "list_models", ui.models_now)
    assert wb.post(client, "connection-models", id=cid)[1]["models"] == ["local", "other"]
    assert len(calls) == 1 and calls[0]["api_base"] == cfg["api_base"]
    assert calls[0]["gateway"] is None and calls[0]["auth"] == "none"
    assert session.read_settings()["gateway"]["api_key_env"] == "GW_KEY"


def test_discovery_errors_do_not_echo_secret_response_content(client, monkeypatch):
    cid = add(client)
    def fail(config):
        raise RuntimeError("header Bearer fake-secret")
    monkeypatch.setattr(ui, "models_now", fail)
    monkeypatch.setattr(ui, "list_models", ui.models_now)
    status, result = wb.post(client, "connection-models", id=cid)
    assert status == 502 and "fake-secret" not in json.dumps(result)
    assert "manually" in result["error"]


def test_model_options_apply_to_new_sessions_and_switch_without_sticky_limits(client):
    cfg = {"provider": "openai-chat", "api_base": "http://localhost:9000/v1", "auth": "none", "model": "small",
           "reasoning_effort": "low", "max_output_tokens": 800, "image_max_bytes": 3_000_000,
           "model_options": {"small": {"context_window": 32000, "max_output_tokens": 300, "image_max_bytes": 500_000,
                                       "request_extra": {"temperature": 0.2}},
                             "large": {"context_window": 200000, "reasoning_effort": "high"}}}
    add(client, config=cfg, default=True)
    sid = wb.create(client)
    c = client.hub.controller(sid)
    assert c.agent.cfg["context_window"] == 32000 and c.agent.cfg["max_output_tokens"] == 300
    assert c.state()["image_max_bytes"] == 500_000
    c.configure("model", "large")
    assert c.state()["image_max_bytes"] == 3_000_000
    assert c.agent.cfg["context_window"] == 200000 and c.agent.cfg["max_output_tokens"] == 800
    assert c.agent.cfg["request_extra"] is None and c.agent.cfg["reasoning_effort"] == "high"
    c.configure("model", "small")
    assert c.agent.cfg["max_output_tokens"] == 300 and c.agent.cfg["reasoning_effort"] == "low"


def test_existing_session_gateway_and_discovery_cache_are_not_global(client):
    session.save_setting("gateway", {"api_base": "https://old.example/v1", "api_key_env": "OLD_KEY"})
    original = session.new_config(Path.cwd(), interactive=True)
    key = ui.models_key(original)
    session.save_setting("gateway", {"api_base": "https://new.example/v1", "api_key_env": "NEW_KEY"})
    assert ui.models_key(original) == key
    cid = add(client, config={"provider": "openai-chat", "auth": "none", "model": "local",
                             "api_base": "http://localhost:9000/v1"}, default=True)
    cfg = session.new_config(Path.cwd(), interactive=True)
    assert cfg["gateway"] is None and cfg["connection_id"] == cid
    assert ui.models_key(cfg) != key


def test_discovery_does_not_send_chatgpt_token_to_custom_or_api_key_connection(client, monkeypatch):
    calls = []
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    monkeypatch.setattr(auth.Store, "access_token", lambda self: pytest.fail("must not access ChatGPT token"))
    monkeypatch.setattr(auth, "list_models", lambda token, base: calls.append((token, base)) or [{"slug": "x"}])
    auth.Store().set_api_key("WORK_KEY", "fake-work")
    for mode, base, expected in [("auto", "https://work.example/v1", "fake-work"),
                                 ("api_key", "https://api.openai.com/v1", "fake-work"),
                                 ("none", "https://work.example/v1", None)]:
        assert ui._fetch_models({"provider": "openai-responses", "api_base": base,
                                 "api_key_env": "WORK_KEY", "auth": mode, "gateway": None}) == ["x"]
        assert calls[-1] == (expected, base)


def test_credential_source_environment_precedes_saved_and_remove_only_removes_saved(client, monkeypatch):
    monkeypatch.setenv("PROFILE_TEST_KEY", "fake-env")
    config = {"provider": "openai-chat", "api_key_env": "PROFILE_TEST_KEY", "api_base": "https://work.example/v1"}
    cid = add(client, config=config, key="fake-saved")
    assert next(p for p in state(client)["items"] if p["id"] == cid)["credential"]["source"] == "environment"
    assert post(client, id=cid, name="Work", config=config, remove_key=True)[0] == 200
    assert "PROFILE_TEST_KEY" not in auth.Store().api_keys()
    assert connections.credential(config)["source"] == "environment"


def test_selecting_model_in_old_connection_does_not_overwrite_new_default(client):
    a = add(client, "A", {"provider": "openai-chat", "api_base": "http://localhost:9001/v1", "model": "a"},
            default=True)
    sid = wb.create(client)
    b = add(client, "B", {"provider": "openai-chat", "api_base": "http://localhost:9002/v1", "model": "b"},
            default=True)
    client.hub.controller(sid).configure("model", "a-next")
    cfg = session.new_config(client.hub.cwd, interactive=True)
    assert cfg["connection_id"] == b and cfg["model"] == "b"
    assert session.read_settings()["connections"][a]["config"]["model"] == "a"


def test_current_snapshot_does_not_update_default_after_same_profile_endpoint_changes(client):
    cid = add(client, config={"provider": "openai-chat", "api_base": "http://localhost:9001/v1", "model": "old"},
              default=True)
    sid = wb.create(client)
    assert post(client, id=cid, name="Updated", config={"provider": "openai-chat", "model": "new",
                                                       "api_base": "http://localhost:9002/v1"})[0] == 200
    c = client.hub.controller(sid)
    c.configure("model", "old-only")
    assert c.agent.cfg["api_base"] == "http://localhost:9001/v1"
    assert session.read_settings()["model"] == "new"


def test_legacy_profile_activation_sets_explicit_provider(client):
    session.write_settings({"model": "custom-gpt"})
    client.hub.use_service("anthropic")
    client.hub.use_service("chatgpt")
    assert session.read_settings()["provider"] == "openai-responses"
    assert session.read_settings()["model"] == "custom-gpt"


def test_builtin_account_action_reuses_ui_saved_api_key_profile(client):
    spec = {**session.SERVICES["deepseek"], "auth": "api_key", "model": "custom-deepseek"}
    spec.pop("label")
    cid = add(client, "Saved DeepSeek", spec)
    client.hub.use_service("deepseek")
    assert session.read_settings()["active_connection"] == cid
    assert session.read_settings()["model"] == "custom-deepseek"


def test_key_failure_prevents_config_mutation_and_config_failure_is_explicit(client, monkeypatch):
    def fail(*args):
        raise OSError("fixture disk failure")
    before = session.read_settings()
    with monkeypatch.context() as m:
        m.setattr(auth.Store, "set_api_key", fail)
        status, _ = post(client, name="Fail", config={"model": "should-not-save"}, key="fake-key")
        assert status == 500 and session.read_settings() == before
    with monkeypatch.context() as m:
        m.setattr(session, "write_settings", fail)
        status, result = post(client, name="Fail", config={"model": "should-not-save"}, key="fake-key")
        assert status == 500 and "may already be saved" in result["error"]
        assert session.read_settings() == before
    assert "fake-key" in auth.Store().api_keys().values()


def test_official_endpoint_status_uses_selected_key_variable_not_builtin_row(client):
    add(client, config={"provider": "openai-responses", "api_key_env": "CUSTOM_OFFICIAL_KEY", "auth": "api_key"},
        key="fake-custom", default=True)
    status, data = client.request("/api/settings")
    assert status == 200 and data["connection_credential"]["source"] == "saved"
    assert data["connection_credential"]["variable"] == "CUSTOM_OFFICIAL_KEY"


def test_model_switch_without_overrides_preserves_explicit_session_effort(client):
    sid = wb.create(client)
    c = client.hub.controller(sid)
    c.configure("reasoning_effort", "low")
    c.configure("model", "another-model")
    assert c.agent.cfg["reasoning_effort"] == "low"


def test_saved_profile_readiness_distinguishes_missing_key_from_explicit_no_auth(client):
    config = {"provider": "openai-chat", "api_base": "http://localhost:9000/v1", "model": "local", "auth": "api_key"}
    cid = add(client, config=config, default=True)
    assert client.request("/api/state")[1]["ready"] is False
    config["auth"] = "none"
    assert post(client, id=cid, name="Local", config=config)[0] == 200
    assert client.request("/api/state")[1]["ready"] is True


def test_gateway_model_options_apply_even_when_route_uses_another_protocol(client):
    add(client, config={"provider": "openai-responses", "model": "claude-private",
                        "gateway": {"api_base": "https://gateway.example/v1", "api_key_env": "GW_KEY"},
                        "model_options": {"claude-private": {"context_window": 48000, "max_output_tokens": 500}}},
        default=True)
    cfg = session.new_config(client.hub.cwd, interactive=True)
    assert cfg["provider"] == "anthropic" and cfg["context_window"] == 48000
    assert cfg["max_output_tokens"] == 500


def test_gateway_model_providers_follow_the_connection_and_live_switches(client):
    gw = {"api_base": "https://gateway.example/v1", "model_providers": {"custom": "openai-chat"}}
    cid = add(client, config={"model": "custom", "gateway": gw}, default=True)
    assert connections.picker_config(cid, client.hub.cwd)["provider"] == "openai-chat"
    c = client.hub.controller(wb.create(client))
    assert c.agent.provider.name == "openai-chat"
    c.configure("model", "other")
    assert c.agent.provider.name == "openai-responses"
    c.configure("model", "custom")
    assert c.agent.provider.name == "openai-chat"
    assert session.gateway_route("custom", {"api_base": gw["api_base"]})["provider"] == "openai-responses"


@pytest.mark.parametrize("rules", [[], {"": "openai-chat"}, {"a*b": "anthropic"}, {"x": "copilot"}, {"x": {}}])
def test_gateway_rejects_invalid_model_providers(client, rules):
    gw = {"api_base": "https://gateway.example/v1", "model_providers": rules}
    assert post(client, name="Bad", config={"gateway": gw})[0] == 400
    with pytest.raises(session.SettingsError, match="model_providers"):
        session.gateway_route("x", gw)


def test_send_reasoning_setting_reaches_new_sessions(client):
    session.save_setting("send_reasoning", True)
    assert session.new_config(client.hub.cwd, interactive=True)["send_reasoning"] is True


def test_connection_icon_is_optional_and_survives_profile_edits(client):
    cid = add(client)
    before = session.read_settings()
    icon = {"text": "LP", "color": "#7744ee"}
    for invalid in ("other", [], {}, {**icon, "color": "url(example)"}, {**icon, "text": "ABC"},
                    {**icon, "text": "\n"}, {**icon, "text": 1}, {**icon, "other": 1}):
        assert post(client, operation="icon", id=cid, icon=invalid)[0] == 400
    assert session.read_settings() == before
    status, result = post(client, operation="icon", id=cid, icon=icon)
    assert status == 200 and not result["check_required"]
    before["connections"][cid]["icon"] = icon
    assert session.read_settings() == before
    add(client, "Renamed", id=cid)
    assert next(p for p in state(client)["items"] if p["id"] == cid)["icon"] == icon
    assert post(client, operation="icon", id=cid, icon=None)[0] == 200
    assert "icon" not in session.read_settings()["connections"][cid]


def test_request_headers_round_trip_edit_clear_and_profile_isolation(client):
    alpha = {"provider": "openai-chat", "api_base": "https://alpha.example/v1", "model": "alpha", "auth": "none",
             "request_headers": {"X-Project": "alpha", "X-Session": "{session_id}", "X-Token": "${ALPHA_TOKEN}"}}
    beta = {"provider": "openai-chat", "api_base": "https://beta.example/v1", "model": "beta", "auth": "none",
            "request_headers": {"X-Project": "beta"}}
    ca, cb = add(client, "Alpha", alpha), add(client, "Beta", beta)
    items = {p["id"]: p for p in state(client)["items"]}
    assert items[ca]["config"]["request_headers"] == alpha["request_headers"]
    assert items[cb]["config"]["request_headers"] == beta["request_headers"]
    edited = {**alpha, "request_headers": {"X-Project": "alpha-2"}}
    assert post(client, id=ca, name="Alpha", config=edited)[0] == 200
    items = {p["id"]: p for p in state(client)["items"]}
    assert items[ca]["config"]["request_headers"] == {"X-Project": "alpha-2"}
    assert items[cb]["config"]["request_headers"] == beta["request_headers"]
    cleared = dict(edited)
    cleared.pop("request_headers")
    assert post(client, id=ca, name="Alpha", config=cleared)[0] == 200
    saved = session.read_settings()
    assert "request_headers" not in saved["connections"][ca]["config"]
    assert saved["connections"][cb]["config"]["request_headers"] == beta["request_headers"]


def test_request_headers_connection_snapshot_survives_profile_edits(client):
    original = {"provider": "openai-chat", "api_base": "https://active.example/v1", "model": "active",
                "auth": "none", "request_headers": {"X-Project": "original", "X-Session": "{session_id}"}}
    cid = add(client, "Active", original, default=True)
    before = session.new_config(client.hub.cwd, interactive=True)
    assert before["request_headers"] == original["request_headers"]
    old_session = session.create(client.hub.cwd, interactive=True, config=before)
    changed = {**original, "request_headers": {"X-Project": "changed"}}
    assert post(client, id=cid, name="Active", config=changed)[0] == 200
    after = session.new_config(client.hub.cwd, interactive=True)
    assert after["request_headers"] == {"X-Project": "changed"}
    assert json.loads((old_session / "config.json").read_text(encoding="utf-8"))["request_headers"] == \
        original["request_headers"]


@pytest.mark.parametrize("config", [
    {"request_headers": ["X-Project"]},
    {"request_headers": {"Bad Name": "v"}},
    {"request_headers": {"Host": "evil.example"}},
    {"request_headers": {"Authorization": "Bearer x"}},
    {"request_headers": {"X-Foo": "a", "x-foo": "b"}},
    {"request_headers": {"X-Test": "line1\r\nInjected: 1"}},
    {"request_headers": {"X-Flag": True}},
    {"provider": "openai-responses", "request_headers": {"session_id": "x"}},
    {"provider": "anthropic", "auth": "api_key", "model": "claude-opus-5-5",
     "request_headers": {"x-api-key": "x"}},
    {"provider": "copilot", "auth": "auto", "request_headers": {"X-Project": "x"}},
])
def test_invalid_request_headers_are_rejected_without_partial_save(client, config):
    before = session.read_settings()
    bad = {"provider": "openai-chat", "api_base": "https://work.example/v1", "model": "custom", "auth": "none",
           **config}
    status, data = post(client, name="Bad", config=bad)
    assert status == 400 and data["error"]
    assert session.read_settings() == before
