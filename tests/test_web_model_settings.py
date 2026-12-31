"""One model configuration surface, explicit discovery and no inference calls."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path

import pytest

from freehand import session, ui
from freehand.runtime import auth
import test_web_e2e as e2e
import test_workbench as wb
from test_web_workbench import start

client = wb.client
chrome_page = e2e.chrome_page


@pytest.fixture(autouse=True)
def offline_discovery(monkeypatch):
    monkeypatch.setattr(ui, "_fetch_models", lambda cfg: [])


def open_models(page):
    page.eval("void openSettings('account', 'advanced')")
    page.wait_for("Boolean(document.querySelector('[data-section=models] input[aria-label=\"Default model\"]'))")


def fill(page, label, value):
    selector = f"[data-section=models] [aria-label={json.dumps(label)}]"
    page.eval(f"document.querySelector({json.dumps(selector)}).value = {json.dumps(value)}")


def save(page):
    page.eval("window.savingModelInput = document.querySelector('[aria-label=\"Default model\"]'); "
              "[...document.querySelectorAll('[data-section=models] button')]"
              ".find(b => b.textContent === 'Save').click()")


def loaded(page):
    page.wait_for("!window.savingModelInput?.isConnected && [...document.querySelectorAll('.toast')]"
                  ".some(n => n.textContent.includes('Defaults saved')) "
                  "&& Boolean(document.querySelector('[data-section=models] input[aria-label=\"Default model\"]'))")


def test_models_edits_defaults_without_changing_existing_session_or_other_settings(client, chrome_page, monkeypatch):
    session.save_setting("image_max_bytes", 2_000_000)
    session.save_setting("model_options", {"smaller": {"image_max_bytes": 500_000}})
    session.save_setting("bash_timeout_s", 43)
    session.save_setting("shell_environment_policy", {"inherit": "none"})
    sid = wb.create(client)
    c = client.hub.controller(sid)
    before = dict(c.agent.cfg)
    calls = []
    monkeypatch.setattr(ui, "models_now", lambda cfg: calls.append(cfg.copy()) or ["alpha", "beta"])
    monkeypatch.setattr(ui, "list_models", ui.models_now)
    start(chrome_page, client, sid)
    chrome_page.wait_for("!view.modelsLoading")
    calls.clear()
    open_models(chrome_page)
    assert calls == []
    assert chrome_page.eval("document.querySelector('[data-section=models] input[aria-label=\"Default model\"]'"
                            ").placeholder") == before["model"]
    assert chrome_page.eval("getComputedStyle(document.querySelector('[data-section=models] .card'))"
                            ".borderTopLeftRadius") == "16px"
    fill(chrome_page, "Default model", "my-private-model")
    fill(chrome_page, "Reasoning effort", "max")
    save(chrome_page)
    loaded(chrome_page)
    assert session.read_settings()["model"] == "my-private-model"
    assert session.read_settings()["reasoning_effort"] == "max"
    assert session.read_settings()["image_max_bytes"] == 2_000_000
    assert session.read_settings()["model_options"]["smaller"]["image_max_bytes"] == 500_000
    assert session.read_settings()["bash_timeout_s"] == 43
    assert session.read_settings()["shell_environment_policy"] == {"inherit": "none"}
    assert c.agent.cfg == before
    assert client.request("/api/settings")[1]["model"] == "my-private-model"
    chrome_page.wait_for("document.querySelector('.svc-current')?.textContent.includes('my-private-model')")
    assert calls == []
    assert c.agent.meta["model_calls"] == 0


def test_load_models_is_explicit_uses_saved_defaults_and_accepts_custom_ids(client, chrome_page, monkeypatch):
    calls = []
    monkeypatch.setattr(ui, "models_now", lambda cfg: calls.append(cfg.copy()) or ["alpha", "beta"])
    monkeypatch.setattr(ui, "list_models", ui.models_now)
    start(chrome_page, client, wb.create(client))
    chrome_page.wait_for("!view.modelsLoading")
    calls.clear()
    open_models(chrome_page)
    assert calls == []
    chrome_page.eval("[...document.querySelectorAll('[data-section=models] button')]"
                     ".find(b => b.textContent === 'Load models').click()")
    chrome_page.wait_for("document.querySelector('[aria-label=\"Available models\"]')?.options.length === 3")
    assert len(calls) == 1
    assert chrome_page.eval("[...document.querySelector('[aria-label=\"Available models\"]').options]"
                            ".map(o=>o.value)") \
        == ["", "alpha", "beta"]
    chrome_page.eval("(() => {const s = document.querySelector('[aria-label=\"Available models\"]'); "
                     "s.value='beta'; s.dispatchEvent(new Event('change'));})()")
    assert chrome_page.eval("document.querySelector('[aria-label=\"Default model\"]').value") == "beta"
    chrome_page.eval("document.querySelector('[data-section=models] details').open=true")
    fill(chrome_page, "Endpoint", "http://localhost:9000/v1")
    chrome_page.eval("[...document.querySelectorAll('[data-section=models] button')]"
                     ".find(b => b.textContent === 'Load models').click()")
    chrome_page.wait_for("[...document.querySelectorAll('.toast')]"
                         ".some(n => n.textContent.includes('Save connection'))")
    assert len(calls) == 1
    fill(chrome_page, "Default model", "not-in-catalog")
    fill(chrome_page, "Authentication", "none")
    fill(chrome_page, "Protocol", "openai-chat")
    save(chrome_page)
    loaded(chrome_page)
    assert session.read_settings()["model"] == "not-in-catalog"
    assert session.read_settings()["auth"] == "none"


def test_custom_connection_key_gateway_and_extra_parameters_round_trip(client, chrome_page):
    start(chrome_page, client, wb.create(client))
    open_models(chrome_page)
    # the default connection is the one being edited, its endpoint folded away until asked for
    assert chrome_page.eval("document.querySelector('.connection-row.selected').classList.contains('svc-current')")
    assert not chrome_page.eval("document.querySelector('[data-section=models] details').open")
    chrome_page.eval("document.querySelector('[data-section=models] details').open = true")
    for label, value in [("Protocol", "openai-chat"), ("Default model", "local-coder"),
                         ("Endpoint", "http://localhost:9000/v1"), ("Key variable", "MY_MODEL_KEY"),
                         ("Authentication", "api_key"), ("API key", "fixture-only-key"),
                         ("Extra request parameters (JSON)", '{"temperature":0.4,"top_p":0.9}')]:
        fill(chrome_page, label, value)
    save(chrome_page)
    loaded(chrome_page)
    saved = session.read_settings()
    assert saved["api_base"] == "http://localhost:9000/v1"
    assert saved["api_key_env"] == "MY_MODEL_KEY" and saved["auth"] == "api_key"
    assert saved["request_extra"] == {"temperature": 0.4, "top_p": 0.9}
    assert "fixture-only-key" not in json.dumps(saved)
    assert auth.Store().api_keys()["MY_MODEL_KEY"] == "fixture-only-key"
    assert "fixture-only-key" not in json.dumps(client.request("/api/workbench/advanced")[1])
    assert chrome_page.eval("document.querySelector('[aria-label=\"API key\"]').value") == ""
    chrome_page.eval("document.querySelector('[data-section=models] details').open=true")
    gateway = {"api_base": "https://gateway.example/v1", "api_key_env": "GATEWAY_KEY", "accounts": {"gw-": "team"}}
    fill(chrome_page, "Gateway (JSON)", json.dumps(gateway))
    save(chrome_page)
    chrome_page.wait_for("document.querySelector('.svc-current')?.textContent.includes('local-coder')")
    loaded(chrome_page)
    assert session.read_settings()["gateway"] == gateway


def test_invalid_json_and_failed_save_preserve_draft_and_do_not_change_settings(client, chrome_page):
    start(chrome_page, client, wb.create(client))
    open_models(chrome_page)
    before = session.read_settings()
    chrome_page.eval("document.querySelector('[data-section=models] details').open=true")
    fill(chrome_page, "Default model", "unsaved-model")
    fill(chrome_page, "API key", "draft-fixture-key")
    fill(chrome_page, "Extra request parameters (JSON)", '[1,2]')
    save(chrome_page)
    chrome_page.wait_for("$('notice').textContent.includes('must be a JSON object')")
    assert session.read_settings() == before and not auth.Store().api_keys()
    assert chrome_page.eval("document.querySelector('[aria-label=\"Default model\"]').value") == "unsaved-model"
    assert chrome_page.eval("document.querySelector('[aria-label=\"API key\"]').value") == "draft-fixture-key"
    fill(chrome_page, "Extra request parameters (JSON)", '{}')
    fill(chrome_page, "Endpoint", "https://user:password@example.invalid/v1")
    save(chrome_page)
    chrome_page.wait_for("$('notice').textContent.includes('Invalid endpoint URL')")
    assert session.read_settings() == before and not auth.Store().api_keys()
    assert chrome_page.eval("document.querySelector('[aria-label=\"Default model\"]').value") == "unsaved-model"


def test_general_keeps_limits_and_environment_folded_and_saves_only_them(client, chrome_page):
    session.save_setting("model", "kept-model")
    start(chrome_page, client, wb.create(client))
    chrome_page.eval("void openSettings('defaults')")
    chrome_page.wait_for("Boolean(document.querySelector('[data-section=limits] details.more-settings'))")
    assert not chrome_page.eval("document.querySelector('[data-section=limits] details').open")
    assert chrome_page.eval("Boolean(document.querySelector('[data-section=limits] "
                            "textarea[aria-label=\"Shell environment policy\"]'))")
    chrome_page.eval("document.querySelector('[data-section=limits] details').open = true; "
                     "document.querySelector('[data-section=limits] [aria-label=\"Command timeout\"]').value = '77'; "
                     "[...document.querySelectorAll('[data-section=limits] button')].find(b => b.textContent === 'Save')"
                     ".click()")
    chrome_page.wait_for("[...document.querySelectorAll('.toast')].some(t => t.textContent.includes('Saved'))")
    settings = session.read_settings()
    assert settings["bash_timeout_s"] == 77 and settings["model"] == "kept-model"
    # there is no Advanced page any more: the model and connection parts are each connection's Advanced settings
    assert not chrome_page.eval("Boolean(document.querySelector('#dialog nav button[data-tab=connections]'))")


@pytest.mark.parametrize("values", [
    {"auth": "invalid"}, {"auth": True}, {"api_key_env": "not a variable"}, {"api_key_env": 42},
])
def test_invalid_connection_settings_do_not_partially_save(client, values):
    before = session.read_settings()
    status, data = wb.post(client, "advanced", values={"model": "should-not-save", **values})
    assert status == 400 and data["error"]
    assert session.read_settings() == before


@pytest.mark.parametrize("name, outcome", [("", "done"), ("東京 🌿 e\u0301" * 240, "done"), ("Lab", "declined"),
                                          ("Other", "late_start")])
def test_cancelled_signin_preserves_the_next_connection_form(client, chrome_page, monkeypatch, name, outcome):
    page = chrome_page
    start(page, client, wb.create(client))
    before = session.read_settings()
    client.hub.signin = {"service": "chatgpt", "done": False}
    monkeypatch.setattr(client.hub, "sign_in", lambda: client.hub.signin)
    page.eval("void openSettings('account', 'chatgpt')")
    page.wait_for("Boolean(document.querySelector('.models-simple button.ink'))")
    if outcome == "late_start":
        page.eval("""const request = window.fetch;
            window.fetch = (url, ...args) => String(url).includes('/api/login')
                ? new Promise(resolve => { window.resumeLogin = () => resolve(request(url, ...args)); })
                : request(url, ...args)""")
    page.eval("window.loginButton = document.querySelector('.models-simple button.ink'); loginButton.click()")
    page.wait_for("!!window.resumeLogin" if outcome == "late_start" else "!!document.querySelector('.signin-notice')")
    heading = "document.querySelector('.models-simple .section-head button')"
    page.eval(f"{heading}.click()")  # Cancel
    page.eval(f"{heading}.click()")  # Add connection
    page.eval("document.querySelector('.service-tile[data-service=custom]').click()")
    page.eval("window.nameBox = document.querySelector('.models-simple input[type=text]'); nameBox.focus()")
    if name:
        page.call("Input.insertText", {"text": name})
    assert page.eval("nameBox.value") == name
    client.hub.signin.update(error="declined" if outcome == "declined" else None, done=outcome != "declined")
    if outcome == "late_start":
        page.eval("resumeLogin()")
    page.wait_for("!loginButton.disabled")
    assert page.eval("nameBox.isConnected && nameBox.value") == name
    assert not page.eval("Boolean(document.querySelector('.signin-notice'))")
    assert session.read_settings() == before


def test_empty_model_and_effort_restore_defaults_and_custom_chatgpt_auth_is_rejected(client, chrome_page):
    session.save_setting("model", "old-model")
    session.save_setting("reasoning_effort", "low")
    start(chrome_page, client, wb.create(client))
    open_models(chrome_page)
    fill(chrome_page, "Default model", "")
    fill(chrome_page, "Reasoning effort", "")
    save(chrome_page)
    loaded(chrome_page)
    assert "model" not in session.read_settings() and "reasoning_effort" not in session.read_settings()
    assert client.request("/api/settings")[1]["model"] == session.DEFAULT_MODELS["openai-responses"]
    chrome_page.eval("document.querySelector('[data-section=models] details').open=true")
    before = session.read_settings()
    fill(chrome_page, "Authentication", "chatgpt")
    fill(chrome_page, "Endpoint", "https://example.invalid/v1")
    save(chrome_page)
    chrome_page.wait_for("$('notice').textContent.includes('only for the official')")
    assert session.read_settings() == before


def test_model_discovery_failure_keeps_custom_input_and_mobile_layout_fits(client, chrome_page, monkeypatch):
    def unavailable(cfg):
        raise RuntimeError("Fixture endpoint does not list models")

    monkeypatch.setattr(ui, "models_now", unavailable)
    monkeypatch.setattr(ui, "list_models", ui.models_now)
    start(chrome_page, client, wb.create(client))
    chrome_page.wait_for("!view.modelsLoading")
    open_models(chrome_page)
    fill(chrome_page, "Default model", "my-model")
    chrome_page.eval("[...document.querySelectorAll('[data-section=models] button')]"
                     ".find(b => b.textContent === 'Load models').click()")
    chrome_page.wait_for("$('notice').textContent.includes('may not support model discovery')")
    assert chrome_page.eval("document.querySelector('[aria-label=\"Default model\"]').value") == "my-model"
    chrome_page.eval("document.querySelector('[data-section=models] details').open=true")
    chrome_page.set_viewport(390, 844)
    assert chrome_page.eval("document.querySelector('.settings-page').scrollWidth "
                            "<= document.querySelector('.settings-page').clientWidth")
    assert chrome_page.eval("(() => {const input = document.querySelector('[aria-label=\"Default model\"]'); "
                            "return input.getBoundingClientRect().top >= input.closest('.card')"
                            ".querySelector('.what').getBoundingClientRect().bottom;})()")
    if os.environ.get("FREEHAND_MODEL_SCREENSHOTS"):
        folder = Path(os.environ["FREEHAND_MODEL_SCREENSHOTS"])
        folder.mkdir(parents=True, exist_ok=True)
        for width, height, size in [(390, 844, "mobile"), (1440, 1000, "desktop")]:
            chrome_page.set_viewport(width, height)
            for theme in ("light", "dark"):
                chrome_page.eval(f"applyTheme('{theme}'); $('notice').replaceChildren(); "
                                 "document.querySelector('.settings-page').scrollTop=0")
                image = chrome_page.call("Page.captureScreenshot", {"format": "png"})
                (folder / f"models-{size}-{theme}.png").write_bytes(base64.b64decode(image["data"]))



def test_gateway_can_configure_the_runtime_supported_anthropic_endpoint(client):
    gateway = {"api_base": "https://gateway.example/v1", "anthropic_api_base": "https://claude.example"}
    assert wb.post(client, "advanced", values={"gateway": gateway})[0] == 200
    assert wb.get(client, "advanced")[1]["values"]["gateway"] == gateway
    before = session.read_settings()
    gateway["anthropic_api_base"] = "https://user:password@example.invalid"
    assert wb.post(client, "advanced", values={"gateway": gateway})[0] == 400
    assert session.read_settings() == before


def test_slow_discovery_does_not_replace_choices_after_connection_changes(client, chrome_page):
    start(chrome_page, client, wb.create(client))
    chrome_page.wait_for("!view.modelsLoading")
    open_models(chrome_page)
    chrome_page.eval("window.originalApi = api; api = (path, body) => "
                     "path.startsWith('/api/workbench/connection-models') "
                     "? new Promise(resolve => {window.finishModelList = resolve}) : originalApi(path, body)")
    chrome_page.eval("[...document.querySelectorAll('[data-section=models] button')]"
                     ".find(b => b.textContent === 'Load models').click()")
    chrome_page.wait_for("typeof window.finishModelList === 'function'")
    fill(chrome_page, "Endpoint", "http://localhost:9001/v1")
    fill(chrome_page, "Default model", "my-new-service-model")
    chrome_page.eval("window.finishModelList({models:['old-service-model']})")
    chrome_page.wait_for("![...document.querySelectorAll('[data-section=models] button')]"
                         ".find(b => b.textContent === 'Load models').disabled")
    assert not chrome_page.eval("Boolean(document.querySelector('[aria-label=\"Available models\"]'))")
    assert chrome_page.eval("document.querySelector('[aria-label=\"Default model\"]').value") == "my-new-service-model"


def test_key_save_failure_is_explicit_and_unlocks_form_without_losing_key(client, chrome_page):
    start(chrome_page, client, wb.create(client))
    open_models(chrome_page)
    chrome_page.eval("document.querySelector('[data-section=models] details').open=true")
    fill(chrome_page, "Default model", "saved-model")
    fill(chrome_page, "API key", "unsaved-fixture-key")
    chrome_page.eval("window.originalApi = api; api = async (path, body) => { "
                     "if (path === '/api/workbench/connection') throw new Error('fixture write failed'); "
                     "return originalApi(path, body); }")
    save(chrome_page)
    chrome_page.wait_for("$('notice').textContent.includes('fixture write failed')")
    assert session.read_settings().get("model") != "saved-model" and not auth.Store().api_keys()
    assert chrome_page.eval("document.querySelector('[aria-label=\"API key\"]').value") == "unsaved-fixture-key"
    assert not chrome_page.eval("document.querySelector('[aria-label=\"Default model\"]').disabled")
    assert "unsaved-fixture-key" not in chrome_page.eval("$('notice').textContent")


def test_advanced_can_load_new_connection_models_immediately_after_saving(client, chrome_page, monkeypatch):
    requests = []
    monkeypatch.setattr(ui, "models_now", lambda cfg: requests.append(cfg.copy()) or ["new-service-model"])
    monkeypatch.setattr(ui, "list_models", ui.models_now)
    start(chrome_page, client, wb.create(client))
    chrome_page.wait_for("!view.modelsLoading")
    requests.clear()
    open_models(chrome_page)                          # the default connection's Advanced settings
    chrome_page.eval("document.querySelector('[data-section=models] [aria-label=Endpoint]')"
                     ".value='http://localhost:9001/v1'")
    save(chrome_page)
    loaded(chrome_page)
    chrome_page.eval("[...document.querySelectorAll('[data-section=models] button')]"
                     ".find(b => b.textContent === 'Load models').click()")
    chrome_page.wait_for("document.querySelector('[aria-label=\"Available models\"]')?.options.length === 2")
    assert len(requests) == 1 and requests[0]["api_base"] == "http://localhost:9001/v1"


def test_model_configuration_has_chinese_labels_without_translating_model_ids(client, chrome_page):
    session.save_setting("model", "my-model-id")
    sid = wb.create(client)
    start(chrome_page, client, sid)
    chrome_page.eval("keep('freehand.appearance', {...recall('freehand.appearance',{}),language:'zh'})")
    start(chrome_page, client, sid)
    chrome_page.eval("void openSettings('account', 'advanced')")
    chrome_page.wait_for("Boolean(document.querySelector('[data-section=models] [aria-label=默认模型]'))")
    chrome_page.wait_for("document.querySelector('.svc-current')?.textContent.includes('需要密钥')")
    assert chrome_page.eval("document.querySelector('[aria-label=默认模型]').value") == "my-model-id"
    chrome_page.wait_for("document.querySelector('.page-head p').textContent === "
                         "'新会话使用的模型，以及 Freehand 如何连接它。已打开的会话保持不变。'")
    # the page's words are put into Chinese as it draws, a moment after it is there
    chrome_page.wait_for("document.querySelector('[data-section=models] summary').textContent === '接口与认证'")
    chrome_page.wait_for("Boolean(document.querySelector('[data-section=models] [aria-label=认证方式]'))")


def test_save_locks_the_submitted_form_until_defaults_are_written(client, chrome_page):
    start(chrome_page, client, wb.create(client))
    open_models(chrome_page)
    fill(chrome_page, "Default model", "submitted-model")
    chrome_page.eval("window.originalApi = api; api = (path, body) => "
                     "path === '/api/workbench/connection' && body ? new Promise((resolve, reject) => { "
                     "window.finishDefaults = () => originalApi(path, body).then(resolve, reject); "
                     "}) : originalApi(path, body)")
    save(chrome_page)
    chrome_page.wait_for("typeof window.finishDefaults === 'function'")
    assert chrome_page.eval("document.querySelector('[aria-label=\"Default model\"]').disabled")
    assert chrome_page.eval("document.querySelector('[aria-label=Authentication]').disabled")
    assert chrome_page.eval("[...document.querySelectorAll('[data-section=models] button')].every(b=>b.disabled)")
    chrome_page.eval("void window.finishDefaults()")
    loaded(chrome_page)
    assert session.read_settings()["model"] == "submitted-model"
    assert not chrome_page.eval("document.querySelector('[aria-label=\"Default model\"]').disabled")


def click(page, title, scope="[data-section=models]"):
    page.wait_for(f"[...document.querySelectorAll({json.dumps(scope + ' button')})]"
                  f".some(b => b.textContent === {json.dumps(title)} && !b.disabled)")
    page.eval(f"[...document.querySelectorAll({json.dumps(scope + ' button')})]"
              f".find(b => b.textContent === {json.dumps(title)}).click()")


def edit(page, label, value):
    fill(page, label, value)
    selector = f"[data-section=models] [aria-label={json.dumps(label)}]"
    page.eval(f"document.querySelector({json.dumps(selector)}).dispatchEvent(new Event('input', {{bubbles:true}}))")


def choose(page, label, value):
    selector = f"[data-section=models] [aria-label={json.dumps(label)}]"
    page.eval(f"(() => {{const s = document.querySelector({json.dumps(selector)}); s.value={json.dumps(value)};"
              " s.dispatchEvent(new Event('change', {bubbles:true}));})()")


def pick(page, cid):
    """Click a saved connection's row, as a person picks the one to edit."""
    page.eval(f"document.querySelector('[data-connection={json.dumps(cid)}]').click()")


def wait_editor(page, name):
    page.wait_for(f"document.querySelector('[aria-label=\"Connection name\"]')?.value === {json.dumps(name)}")


def test_add_edit_discover_and_switch_independent_connections(client, chrome_page, monkeypatch):
    calls = []
    monkeypatch.setattr(ui, "models_now", lambda cfg: calls.append(cfg.copy()) or ["local-a", "local-b"])
    monkeypatch.setattr(ui, "list_models", ui.models_now)
    sid = wb.create(client)
    before = client.hub.controller(sid).agent.cfg.copy()
    start(chrome_page, client, sid)
    chrome_page.wait_for("!view.modelsLoading")
    calls.clear()
    open_models(chrome_page)
    click(chrome_page, "Add connection")
    chrome_page.wait_for("Boolean(document.querySelector('[aria-label=\"Service preset\"]'))")
    choose(chrome_page, "Service preset", "deepseek")
    wait_editor(chrome_page, "DeepSeek")
    assert chrome_page.eval("document.querySelector('[aria-label=Endpoint]').value") == "https://api.deepseek.com/v1"
    edit(chrome_page, "Connection name", "Work DeepSeek")
    edit(chrome_page, "Default model", "work-model")
    edit(chrome_page, "API key", "fake-work-key")
    click(chrome_page, "Save")
    chrome_page.wait_for("[...document.querySelectorAll('.toast')].some(n=>n.textContent.includes('Connection saved'))")
    wait_editor(chrome_page, "Work DeepSeek")
    settings = session.read_settings()
    work = next(cid for cid, p in settings["connections"].items() if p["name"] == "Work DeepSeek")
    assert settings["active_connection"] == "current"
    assert chrome_page.eval("document.querySelector('.connection-row.selected').dataset.connection") == work
    assert chrome_page.eval("document.querySelector('[aria-label=\"API key\"]').value") == ""
    click(chrome_page, "Add connection")
    chrome_page.wait_for("Boolean(document.querySelector('[aria-label=\"Service preset\"]'))")
    choose(chrome_page, "Service preset", "ollama")
    wait_editor(chrome_page, "Ollama (local)")
    edit(chrome_page, "Default model", "local-a")
    click(chrome_page, "Save")
    chrome_page.wait_for("!document.querySelector('[aria-label=\"Service preset\"]')")
    chrome_page.wait_for("document.querySelector('.connection-check-status')?.textContent"
                         ".includes('2 models found')")
    assert len(calls) == 2
    click(chrome_page, "Load models")
    chrome_page.wait_for("document.querySelector('[aria-label=\"Available models\"]')?.options.length === 3")
    assert calls[-1]["api_base"] == "http://localhost:11434/v1" and calls[-1]["auth"] == "none"
    choose(chrome_page, "Available models", "local-b")
    click(chrome_page, "Save")
    chrome_page.wait_for("!document.querySelector('[aria-label=\"Available models\"]')")
    click(chrome_page, "Make default", "[data-section=models] .connection-row.selected")
    chrome_page.wait_for("document.querySelector('.svc-current')?.textContent.includes('Ollama (local)')")
    assert session.read_settings()["model"] == "local-b"
    pick(chrome_page, work)
    wait_editor(chrome_page, "Work DeepSeek")
    assert chrome_page.eval("document.querySelector('[aria-label=\"Default model\"]').value") == "work-model"
    click(chrome_page, "Make default", "[data-section=models] .connection-row.selected")
    chrome_page.wait_for("document.querySelector('.svc-current')?.textContent.includes('Work DeepSeek')")
    assert session.read_settings()["model"] == "work-model"
    assert client.hub.controller(sid).agent.cfg == before
    assert not chrome_page.exceptions


def test_finishing_connection_keeps_edits_saved_while_form_was_open(client, chrome_page, monkeypatch):
    import test_connections as connections

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    cfg = {"provider": "anthropic", "auth": "api_key", "model": "old", "context_window": 32000}
    cid = connections.add(client, "Work", cfg)
    page = chrome_page
    start(page, client, wb.create(client))
    page.eval("void openSettings('account', 'anthropic')")
    page.wait_for("Boolean(document.querySelector('.models-simple input[type=password]'))")
    page.eval("document.querySelector('.models-simple .switch').click()")
    # A second window saves the profile before the first window submits the Add connection form.
    edited = dict(cfg, model="new", context_window=64000)
    assert connections.post(client, id=cid, name="Work 東京", config=edited)[0] == 200
    page.eval("document.querySelector('.models-simple .settings-actions button.ink').click()")
    page.wait_for(f"document.querySelector('.model-conn.open')?.dataset.connection === {json.dumps(cid)}")
    settings = session.read_settings()
    saved = settings["connections"][cid]
    assert saved["name"] == "Work 東京"
    assert saved["config"]["model"] == "new" and saved["config"]["context_window"] == 64000
    assert settings["active_connection"] == "current"
    assert not page.exceptions


def test_model_override_editor_roundtrips_and_removal_restores_connection_limits(client, chrome_page):
    start(chrome_page, client, wb.create(client))
    open_models(chrome_page)
    edit(chrome_page, "Default model", "private-model")
    edit(chrome_page, "Output token limit", "800")
    click(chrome_page, "Add model override")
    edit(chrome_page, "Override model ID", "private-model")
    edit(chrome_page, "Override context_window", "96000")
    edit(chrome_page, "Override max_output_tokens", "400")
    edit(chrome_page, "Override reasoning_effort", "low")
    save(chrome_page)
    loaded(chrome_page)
    cfg = session.new_config(client.hub.cwd, interactive=True)
    assert cfg["context_window"] == 96000 and cfg["max_output_tokens"] == 400
    assert cfg["reasoning_effort"] == "low"
    assert chrome_page.eval("document.querySelector('[aria-label=\"Override model ID\"]').value") == "private-model"
    chrome_page.set_viewport(390, 844)
    chrome_page.eval("document.querySelectorAll('[data-section=models] details').forEach(n => n.open = true)")
    assert chrome_page.eval("document.querySelector('.settings-page').scrollWidth "
                            "<= document.querySelector('.settings-page').clientWidth")
    if os.environ.get("FREEHAND_MODEL_SCREENSHOTS"):
        folder = Path(os.environ["FREEHAND_MODEL_SCREENSHOTS"])
        folder.mkdir(parents=True, exist_ok=True)
        chrome_page.eval("document.querySelector('.connection-model-row').scrollIntoView({block:'center'})")
        image = chrome_page.call("Page.captureScreenshot", {"format": "png"})
        (folder / "models-overrides-mobile.png").write_bytes(base64.b64decode(image["data"]))
    click(chrome_page, "Remove model override")
    save(chrome_page)
    loaded(chrome_page)
    assert not chrome_page.eval("Boolean(document.querySelector('[aria-label=\"Override model ID\"]'))")
    assert session.new_config(client.hub.cwd, interactive=True)["max_output_tokens"] == 800
    assert not session.read_settings().get("model_options")


def test_dirty_switch_can_be_cancelled_without_losing_key_or_draft(client, chrome_page):
    status, created = wb.post(client, "connection", name="Other", config={"provider": "openai-chat", "model": "other"})
    assert status == 200
    start(chrome_page, client, wb.create(client))
    open_models(chrome_page)
    edit(chrome_page, "Default model", "draft-model")
    edit(chrome_page, "API key", "fake-draft-key")
    pick(chrome_page, created["id"])
    chrome_page.wait_for("Boolean(document.querySelector('dialog.stacked[open]'))")
    click(chrome_page, "Cancel", "dialog.stacked")
    assert chrome_page.eval("document.querySelector('[aria-label=\"Default model\"]').value") == "draft-model"
    assert chrome_page.eval("document.querySelector('[aria-label=\"API key\"]').value") == "fake-draft-key"
    assert chrome_page.eval("document.querySelector('.connection-row.selected').dataset.connection") == "current"
    pick(chrome_page, created["id"])
    chrome_page.wait_for("Boolean(document.querySelector('dialog.stacked[open]'))")
    click(chrome_page, "Discard changes", "dialog.stacked")
    wait_editor(chrome_page, "Other")
    assert chrome_page.eval("document.querySelector('[aria-label=\"Default model\"]').value") == "other"
    assert "fake-draft-key" not in auth.Store().api_keys().values()


def test_nondefault_delete_requires_confirmation_and_preserves_saved_key(client, chrome_page):
    status, created = wb.post(client, "connection", name="Disposable", key="fake-kept-key",
                              config={"provider": "openai-chat", "model": "disposable"})
    assert status == 200
    start(chrome_page, client, wb.create(client))
    open_models(chrome_page)
    assert not chrome_page.eval("[...document.querySelectorAll('[data-section=models] button')]"
                                ".some(b=>b.textContent === 'Delete connection')")
    pick(chrome_page, created["id"])
    wait_editor(chrome_page, "Disposable")
    click(chrome_page, "Delete connection")
    chrome_page.wait_for("Boolean(document.querySelector('dialog.stacked[open]'))")
    click(chrome_page, "Cancel", "dialog.stacked")
    assert created["id"] in session.read_settings()["connections"]
    click(chrome_page, "Delete connection")
    chrome_page.wait_for("Boolean(document.querySelector('dialog.stacked[open]'))")
    click(chrome_page, "Delete connection", "dialog.stacked")
    chrome_page.wait_for("document.querySelector('.connection-row.selected')?.dataset.connection === 'current'")
    assert created["id"] not in session.read_settings()["connections"]
    assert "fake-kept-key" in auth.Store().api_keys().values()
    assert not chrome_page.exceptions


def test_models_page_lists_each_connection_with_its_model_and_key_and_edits_the_one_picked(client, chrome_page):
    status, created = wb.post(client, "connection", name="Work", key="fake-row-key",
                              config={"provider": "openai-chat", "model": "work-model"})
    assert status == 200
    start(chrome_page, client, wb.create(client))
    open_models(chrome_page)
    rows = chrome_page.eval("[...document.querySelectorAll('.connection-row')].map(r => [r.dataset.connection, "
                            "r.querySelector('b').textContent, "
                            "[...r.querySelectorAll('.svc-line > span')].map(s => s.textContent), "
                            "r.classList.contains('selected'), r.classList.contains('svc-current')])")
    assert rows == [["current", "OpenAI", ["gpt-6.1-sol", "Needs a key"], True, True],
                    [created["id"], "Work", ["work-model", "Key saved"], False, False]]
    # one place says what new conversations use: no separate summary card or Configure button above the list
    assert not chrome_page.eval("[...document.querySelectorAll('dialog.settings button')]"
                                ".some(b => b.textContent === 'Configure…')")
    # Load models sits under the model's name, so the model box lines up with the boxes around it
    lefts = chrome_page.eval("['Connection name', 'Default model', 'Reasoning effort', 'API key'].map(l => "
                             "document.querySelector(`[data-section=models] [aria-label='${l}']`)"
                             ".getBoundingClientRect().left)")
    assert len(set(lefts)) == 1
    assert chrome_page.eval("Boolean(document.querySelector('.model-row .what .load-models'))")
    # the footer is one row: cancel beside save
    tops = chrome_page.eval("[...document.querySelectorAll('[data-section=models] .settings-actions button')]"
                            ".map(b => b.getBoundingClientRect().top)")
    assert len(tops) == 2 and abs(tops[0] - tops[1]) < 1
    pick(chrome_page, created["id"])
    wait_editor(chrome_page, "Work")
    assert chrome_page.eval("document.querySelector('.connection-row.selected').dataset.connection") == created["id"]
    assert chrome_page.eval("document.querySelector('[data-section=models] [aria-label=\"API key\"]').placeholder") \
        == "Leave empty to keep the saved key"
    assert not chrome_page.exceptions


@pytest.mark.parametrize("same_service", [False, True])
def test_preset_match_uses_service_not_display_name(client, chrome_page, same_service, monkeypatch):
    import test_connections as connections

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    name = "Work 東京" if same_service else "Ollama (local)"
    cid = connections.add(client, name, {"provider": "anthropic", "auth": "api_key", "model": "saved"})
    before = session.read_settings()["connections"][cid]
    page = chrome_page
    start(page, client, wb.create(client))
    service = "anthropic" if same_service else "ollama"
    page.eval(f"void openSettings('account', '{service}')")
    page.wait_for("Boolean(document.querySelector('.models-simple .switch'))")
    page.eval("document.querySelector('.models-simple .switch').click(); "
              "document.querySelector('.models-simple .settings-actions button.ink').click()")
    page.wait_for("Boolean(document.querySelector('.model-conn.open'))")
    selected = page.eval("document.querySelector('.model-conn.open').dataset.connection")
    profiles = session.read_settings()["connections"]
    if same_service:
        assert selected == cid and profiles[cid]["name"] == name
    else:
        assert selected != cid and profiles[cid] == before
        assert profiles[selected]["config"]["api_base"] == "http://localhost:11434/v1"
    assert not page.exceptions


def test_gateway_icon_is_generated_or_chosen_without_changing_the_model(client, chrome_page, monkeypatch):
    import test_connections as connections

    page = chrome_page
    model = "copilot/gemini-flash"
    monkeypatch.setattr(ui, "models_now", lambda *args: [model])
    cid = connections.add(client, "LLM Proxy", {
        "provider": "openai-chat", "model": model,
        "gateway": {"api_base": "http://127.0.0.1:18765/v1", "api_key_env": "DEMO_GATEWAY_KEY"},
    }, key="fixture-only", default=True)
    start(page, client, wb.create(client))
    assert page.eval("$('service').textContent") == "LLM Proxy"
    row = f"document.querySelector('.model-conn[data-connection=\"{cid}\"]')"
    mark = f"{row}.querySelector('.svc-mark').innerHTML"
    page.eval("void openSettings('account')")
    page.wait_for(f"Boolean({row})")
    generated = page.eval(mark)
    glyph = f"{row}.querySelector('.connection-glyph')"
    assert page.eval(f"{glyph}.textContent") == "L"
    assert page.eval(f"getComputedStyle({glyph}).color") == "rgb(255, 255, 255)"
    assert page.eval(f"{glyph}.offsetWidth === {glyph}.offsetHeight && {glyph}.offsetWidth >= 24")
    page.eval(f"{row}.click()")
    page.wait_for("document.querySelector('.models-hero .model-logo') !== null")
    hero = page.eval("document.querySelector('.models-hero .model-logo').outerHTML")
    letters = "document.querySelector('.connection-icons input[type=text]')"
    color = "document.querySelector('.connection-icons input[type=color]')"
    page.eval(f"{letters}.value = 'LP'; {letters}.dispatchEvent(new Event('change'))")
    page.eval("document.querySelector('.connection-icons [aria-label=Violet]').click()")
    page.wait_for(f"{glyph}.textContent === 'LP' && {glyph}.style.backgroundColor === 'rgb(124, 58, 237)'")
    page.eval(f"{color}.value = '#ffee88'; {color}.dispatchEvent(new Event('change'))")
    page.wait_for(f"{glyph}.style.backgroundColor === 'rgb(255, 238, 136)'")
    assert page.eval(f"getComputedStyle({glyph}).color") == "rgb(255, 255, 255)"
    chosen = page.eval(mark)
    assert chosen != generated
    assert page.eval("document.querySelector('.models-hero .model-logo').outerHTML") == hero
    page.eval("void openSettings('account', 'advanced')")
    advanced = f"document.querySelector('.connection-row[data-connection=\"{cid}\"] .svc-mark')"
    page.wait_for(f"Boolean({advanced})")
    assert page.eval(f"{advanced}.innerHTML") == chosen
    page.eval("void openSettings('account')")
    page.wait_for(f"Boolean({row})")
    assert page.eval(mark) == chosen
    page.eval(f"if ({row}.ariaExpanded !== 'true') {row}.click()")
    page.eval(f"{letters}.value = '代理'; {letters}.dispatchEvent(new Event('change'))")
    page.wait_for(f"{glyph}.textContent === '代理'")
    page.eval("document.querySelector('.connection-icons [aria-label=Auto]').click()")
    page.wait_for(f"{mark} === {json.dumps(generated)}")


def test_request_headers_round_trip_clear_validation_and_draft_preservation(client, chrome_page):
    start(chrome_page, client, wb.create(client))
    open_models(chrome_page)
    headers_label = "HTTP request headers (JSON)"
    body_label = "Extra request parameters (JSON)"
    assert chrome_page.eval(f"Boolean(document.querySelector('[data-section=models] "
                            f"[aria-label={json.dumps(headers_label)}]'))")
    assert chrome_page.eval(f"Boolean(document.querySelector('[data-section=models] "
                            f"[aria-label={json.dumps(body_label)}]'))")
    chrome_page.eval("document.querySelector('[data-section=models] details').open = true")
    headers = {"X-Project": "frontend", "CommandCode-Session-Id": "{session_id}"}
    for label, value in [("Protocol", "openai-chat"), ("Default model", "header-model"),
                         ("Endpoint", "https://gateway.example/v1"), ("Authentication", "none"),
                         (headers_label, json.dumps(headers)),
                         (body_label, '{"temperature":0.4}')]:
        fill(chrome_page, label, value)
    save(chrome_page)
    loaded(chrome_page)
    saved = session.read_settings()
    assert saved["request_headers"] == headers and saved["request_extra"] == {"temperature": 0.4}
    chrome_page.eval("document.querySelector('[data-section=models] details').open = true")
    field = f"document.querySelector('[data-section=models] [aria-label={json.dumps(headers_label)}]')"
    assert json.loads(chrome_page.eval(f"{field}.value")) == headers

    before = session.settings_path().read_bytes()
    fill(chrome_page, headers_label, "[1,2]")
    save(chrome_page)
    chrome_page.wait_for("$('notice').textContent.includes('must be a JSON object')")
    assert session.settings_path().read_bytes() == before
    assert chrome_page.eval(f"{field}.value") == "[1,2]"

    fill(chrome_page, headers_label, '{"Host":"evil.example"}')
    save(chrome_page)
    chrome_page.wait_for("$('notice').textContent.includes('cannot be set in request_headers')")
    assert session.settings_path().read_bytes() == before
    assert chrome_page.eval(f"{field}.value") == '{"Host":"evil.example"}'

    chrome_page.eval("document.querySelector('[data-section=models] details').open = true")
    fill(chrome_page, headers_label, "")
    save(chrome_page)
    loaded(chrome_page)
    cleared = session.read_settings()
    assert "request_headers" not in cleared
    assert cleared["request_extra"] == {"temperature": 0.4}
    chrome_page.eval("document.querySelector('[data-section=models] details').open = true")
    assert chrome_page.eval(f"{field}.value") == ""


def test_editing_request_headers_requires_saving_before_load_models(client, chrome_page, monkeypatch):
    calls = []
    monkeypatch.setattr(ui, "models_now", lambda cfg: calls.append(cfg.copy()) or ["alpha"])
    monkeypatch.setattr(ui, "list_models", ui.models_now)
    start(chrome_page, client, wb.create(client))
    chrome_page.wait_for("!view.modelsLoading")
    calls.clear()
    open_models(chrome_page)
    chrome_page.eval("document.querySelector('[data-section=models] details').open = true")
    fill(chrome_page, "HTTP request headers (JSON)", '{"X-Project":"frontend"}')
    chrome_page.eval("[...document.querySelectorAll('[data-section=models] button')]"
                     ".find(b => b.textContent === 'Load models').click()")
    chrome_page.wait_for("[...document.querySelectorAll('.toast')]"
                         ".some(n => n.textContent.includes('Save connection changes before loading models'))")
    assert calls == []
