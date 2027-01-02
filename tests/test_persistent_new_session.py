"""A new session must not start with a saved `persistent` effort its default model cannot run."""
from __future__ import annotations

from freehand import connections, session
from freehand.runtime import auth, providers

MODEL = "gpt-6.3-astra"
OTHER = "gpt-6.1-sol"


def native_settings(monkeypatch, model):
    monkeypatch.setattr(providers.Responses, "api_base", providers.Responses.api_base)
    monkeypatch.setattr(auth.Store, "has_login", lambda self: False)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    session.save_setting("api_base", providers.Responses.api_base)
    session.save_setting("provider", providers.Responses.name)
    session.save_setting("model", model)
    session.save_setting("reasoning_effort", "persistent")


def test_new_session_fits_persistent_when_the_saved_default_model_does_not_take_it(tmp_path, monkeypatch):
    native_settings(monkeypatch, OTHER)
    cfg = session.new_config(tmp_path, interactive=True)
    assert cfg["model"] == OTHER and cfg["reasoning_effort"] != "persistent"
    assert cfg["reasoning_effort"] in session.model_efforts(cfg)


def test_connection_activation_with_another_model_does_not_start_new_sessions_broken(tmp_path, monkeypatch):
    native_settings(monkeypatch, MODEL)
    settings = connections.materialize(session.read_settings())
    cid = settings["active_connection"]
    settings["connections"][cid]["config"].update(
        {"model": MODEL, "reasoning_effort": "persistent", "provider": providers.Responses.name,
         "auth": "api_key", "api_base": providers.Responses.api_base})
    connections.activate(settings, cid)
    session.write_settings(settings)
    assert session.read_settings()["reasoning_effort"] == "persistent"

    # The grouped model picker on a fresh chat activates the default connection with only the model changed.
    connections.mutate({"operation": "activate", "id": cid, "model": OTHER})
    saved = session.read_settings()
    assert saved["model"] == OTHER and saved["reasoning_effort"] == "persistent"

    cfg = session.new_config(tmp_path, interactive=True)
    assert cfg["model"] == OTHER and cfg["reasoning_effort"] != "persistent"
    assert cfg["reasoning_effort"] in session.model_efforts(cfg)


def test_explicit_override_persistent_on_a_non_persistent_model_is_also_fitted(tmp_path, monkeypatch):
    native_settings(monkeypatch, MODEL)
    cfg = session.new_config(tmp_path, interactive=True,
                             overrides={"model": OTHER, "reasoning_effort": "persistent"})
    assert cfg["reasoning_effort"] != "persistent"
    assert cfg["reasoning_effort"] in session.model_efforts(cfg)


def test_persistent_still_keeps_persistent_for_its_model_even_when_auth_changes(tmp_path, monkeypatch):
    native_settings(monkeypatch, MODEL)
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)   # ChatGPT sign-in now: plan_signs true
    cfg = session.new_config(tmp_path, interactive=True)
    assert cfg["model"] == MODEL and cfg["reasoning_effort"] == "persistent"
