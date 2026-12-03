"""Catalog limit pre-fill never applies to GitHub Copilot connections; every other connection is unchanged
(browser part). Real bundled metadata; model discovery is scripted; no model calls (requests go to fake endpoints).
"""
from __future__ import annotations

from freehand import session, ui
from freehand.runtime import providers
import test_web_e2e as e2e
import test_web_model_metadata as md
import test_web_model_settings as settings
import test_workbench as wb
from test_web_workbench import start

client = wb.client
chrome_page = e2e.chrome_page


def open_saved_connection(client, page, monkeypatch, config, listed):
    monkeypatch.setattr(ui, "_fetch_models", lambda cfg: list(listed))   # never the Copilot SDK or a network
    sid = wb.create(client)
    status, data = wb.post(client, "connection", name="Reviewed", default=True, config=config)
    assert status == 200, data
    start(page, client, sid)
    settings.open_models(page)
    return data["id"]


def no_suggestion(page):
    md.limits(page, "", "")
    page.wait_for("document.querySelector('.model-limit-note')?.textContent.includes('keeps its own limits')")


def test_saving_a_copilot_connection_pins_no_output_limit(client, chrome_page, monkeypatch):
    cid = open_saved_connection(client, chrome_page, monkeypatch,
                                {"provider": providers.COPILOT, "auth": "auto", "model": "gpt-5"}, ["gpt-5"])
    no_suggestion(chrome_page)
    settings.save(chrome_page)                     # the person changed nothing; must not be refused by validate
    settings.loaded(chrome_page)
    saved = session.read_settings()["connections"][cid]["config"]
    cfg = session.new_config(client.hub.cwd, interactive=True)
    # Copilot refuses any max_output_tokens; an untouched Save must not write the catalog's automatic values.
    assert not saved.get("model_options"), saved.get("model_options")
    assert not cfg.get("max_output_tokens"), cfg.get("max_output_tokens")
    assert not chrome_page.exceptions


def test_switching_protocol_to_copilot_drops_the_suggestion_and_back_restores_it(client, chrome_page, monkeypatch):
    monkeypatch.setattr(ui, "_fetch_models", lambda cfg: ["gpt-5"])
    start(chrome_page, client, wb.create(client))
    settings.open_models(chrome_page)
    settings.click(chrome_page, "Add connection")
    chrome_page.wait_for("Boolean(document.querySelector('[aria-label=\"Service preset\"]'))")
    settings.choose(chrome_page, "Service preset", "custom")
    chrome_page.wait_for("Boolean(document.querySelector('[aria-label=\"Default model\"]'))")
    settings.edit(chrome_page, "Default model", "gpt-5")
    expected = session.model_metadata("gpt-5")
    md.limits(chrome_page, expected["context_window"], expected["max_output_tokens"])
    settings.choose(chrome_page, "Protocol", "copilot")
    settings.choose(chrome_page, "Authentication", "auto")
    no_suggestion(chrome_page)                     # the boxes that are not manual follow the switch
    settings.edit(chrome_page, "Connection name", "Copilot via protocol")
    settings.save(chrome_page)
    chrome_page.wait_for("[...document.querySelectorAll('.toast')].some(n => n.textContent.includes('saved'))")
    profile = next(p for p in session.read_settings()["connections"].values()
                   if p["name"] == "Copilot via protocol")
    # Nothing the person typed may be stored: validate would refuse auto-filled limits on a Copilot connection.
    assert profile["config"]["provider"] == "copilot" and not profile["config"].get("model_options")
    # Switching back to another protocol suggests the catalog values again.
    settings.choose(chrome_page, "Protocol", "openai-chat")
    md.limits(chrome_page, expected["context_window"], expected["max_output_tokens"])
    assert not chrome_page.exceptions


def test_a_stored_copilot_output_limit_is_refused_until_cleared(client, chrome_page, monkeypatch):
    # Unreleased #80 could have stored a per-model output limit before this branch's refusal existed.
    status, data = wb.post(client, "connection", name="Reviewed", default=True,
                           config={"provider": providers.COPILOT, "auth": "auto", "model": "gpt-5"})
    assert status == 200, data
    cid = data["id"]
    stored = session.read_settings()
    stored["connections"][cid]["config"]["model_options"] = {"gpt-5": {"max_output_tokens": 128000}}
    session.write_settings(stored)
    monkeypatch.setattr(ui, "_fetch_models", lambda cfg: ["gpt-5"])
    start(chrome_page, client, wb.create(client))
    settings.open_models(chrome_page)
    md.limits(chrome_page, "", 128000)             # the saved override row still fills the box
    settings.save(chrome_page)
    chrome_page.wait_for("$('notice')?.textContent.includes('not supported')")
    assert session.read_settings()["connections"][cid]["config"]["model_options"] == {
        "gpt-5": {"max_output_tokens": 128000}}
    settings.edit(chrome_page, "Override max_output_tokens", "")
    settings.save(chrome_page)
    chrome_page.wait_for("[...document.querySelectorAll('.toast')].some(n => n.textContent.includes('saved'))")
    saved = session.read_settings()["connections"][cid]["config"]
    assert saved["model_options"] == {"gpt-5": {}}
    cfg = session.new_config(client.hub.cwd, interactive=True)
    assert not cfg.get("max_output_tokens"), cfg.get("max_output_tokens")
    assert not chrome_page.exceptions


def test_a_named_service_keeps_the_catalog_suggestion_and_saves_it_per_model(client, chrome_page, monkeypatch):
    cid = open_saved_connection(client, chrome_page, monkeypatch, {
        "provider": "openai-chat", "auth": "api_key", "api_key_env": "DEEPSEEK_API_KEY",
        "api_base": "https://api.deepseek.com/v1", "model": "deepseek-v4-pro"}, ["deepseek-v4-pro"])
    expected = session.model_metadata("deepseek-v4-pro")
    md.limits(chrome_page, expected["context_window"], expected["max_output_tokens"])
    settings.save(chrome_page)                     # the person changed nothing
    settings.loaded(chrome_page)
    saved = session.read_settings()["connections"][cid]["config"]
    # The named services keep #80's behaviour: the catalog's limits are pre-filled and saved per model.
    assert saved["model_options"] == {"deepseek-v4-pro": {
        "context_window": expected["context_window"], "max_output_tokens": expected["max_output_tokens"]}}
    assert not saved.get("context_window")
    assert not chrome_page.exceptions


def test_a_custom_connection_still_prefills_and_saves_limits_per_model(client, chrome_page, monkeypatch):
    cid = open_saved_connection(client, chrome_page, monkeypatch, {
        "provider": "openai-chat", "api_base": "https://custom.example/v1", "auth": "none",
        "model": "my-model"}, ["my-model"])
    settings.edit(chrome_page, "Default model", "deepseek-v4-pro")
    expected = session.model_metadata("deepseek-v4-pro")
    md.limits(chrome_page, expected["context_window"], expected["max_output_tokens"])
    settings.save(chrome_page)
    settings.loaded(chrome_page)
    saved = session.read_settings()["connections"][cid]["config"]
    assert saved["model_options"] == {"deepseek-v4-pro": {
        "context_window": expected["context_window"], "max_output_tokens": expected["max_output_tokens"]}}
    assert not saved.get("context_window")
    cfg = session.new_config(client.hub.cwd, interactive=True)
    assert cfg["model"] == "deepseek-v4-pro"
    assert cfg["max_output_tokens"] == expected["max_output_tokens"]
    assert not chrome_page.exceptions
