"""Cached connection checks are invalidated by credential changes, and "Load models" always asks again (issue #44)."""
from __future__ import annotations

import pytest

from fakes import signed_in_store
from freehand import ui
from freehand.runtime import auth
import test_connections as conn
import test_web_model_settings as settings
import test_workbench as wb

client = wb.client
chrome_page = settings.chrome_page
STATUS = "document.querySelector('.connection-check-status')?.textContent"
INTERCEPT = ("window.checks = []; window.originalApi = api; api = (path, body) => "
             "path === '/api/workbench/connection-models' ? new Promise((resolve, reject) => "
             "checks.push({body, resolve, reject})) : originalApi(path, body)")


def reject(page, index, code, message):
    page.eval(f"checks[{index}].reject(Object.assign(new Error({message!r}), {{code: {code!r}}}))")


@pytest.fixture
def page(client, chrome_page, monkeypatch):
    monkeypatch.setattr(ui, "_fetch_models", lambda cfg: [])
    sid = wb.create(client)
    settings.start(chrome_page, client, sid)
    chrome_page.wait_for("!view.modelsLoading")
    yield chrome_page
    assert client.hub.controller(sid).agent.meta["model_calls"] == 0


def save_address(page, address="http://localhost:9001/v1"):
    settings.edit(page, "Endpoint", address)
    settings.save(page)
    settings.loaded(page)


def test_a_key_saved_for_one_connection_rechecks_connections_sharing_it(client, page):
    shared = {"provider": "openai-chat", "api_base": "http://localhost:9001/v1",
              "api_key_env": "FIXTURE_SHARED_KEY", "model": "m"}
    a = conn.add(client, name="A", config=dict(shared), key="fixture-old")
    b = conn.add(client, name="B", config=dict(shared))
    settings.open_models(page)
    page.eval(INTERCEPT)
    for index, (cid, name) in enumerate([(a, "A"), (b, "B")]):
        settings.pick(page, cid)
        settings.wait_editor(page, name)
        settings.click(page, "Check connection")
        page.wait_for(f"checks.length === {index + 1}")
        reject(page, index, "discovery_unauthorized", "Authentication failed (HTTP 401). Check the API key.")
        page.wait_for(STATUS + ".includes('Authentication failed')")
    # The person fixes the shared key on A; B's cached 401 belongs to the old key and must not linger.
    settings.pick(page, a)
    settings.wait_editor(page, "A")
    settings.edit(page, "API key", "fixture-new")
    settings.click(page, "Save")
    page.wait_for("checks.length === 3")
    page.eval("checks[2].resolve({models: ['m1', 'm2']})")
    page.wait_for(STATUS + ".includes('2 models found')")
    assert auth.Store().api_keys()["FIXTURE_SHARED_KEY"] == "fixture-new"
    settings.pick(page, b)
    settings.wait_editor(page, "B")
    page.wait_for(STATUS + " && !" + STATUS + ".includes('Authentication failed')")
    settings.click(page, "Load models")
    page.wait_for("checks.length === 4")
    page.eval("checks[3].resolve({models: ['fresh-b']})")
    page.wait_for("document.querySelector('[aria-label=\"Available models\"]')?.options.length === 2")
    assert page.eval("[...document.querySelector('[aria-label=\"Available models\"]').options]"
                     ".map(o => o.value)") == ["", "fresh-b"]


def test_signing_in_after_a_failed_check_checks_again(client, page, isolated_home):
    conn.add(client, name="Local", config={"provider": "openai-chat", "api_base": "http://localhost:9001/v1",
                                           "auth": "none", "model": "m"})   # one ready connection: list view
    cid = conn.add(client, name="Plan", config={"provider": "openai-responses", "auth": "chatgpt"})
    page.eval("void openSettings('account')")
    row = f"document.querySelector('#dialog .model-conn[data-connection=\"{cid}\"]')"
    page.wait_for(f"Boolean({row})")
    page.eval(INTERCEPT)
    page.eval(f"{row}.click()")
    page.wait_for("Boolean(document.querySelector('.model-conn.open'))")
    settings.click(page, "Check connection", "#dialog")
    page.wait_for("checks.length === 1")
    reject(page, 0, "discovery_credentials", "Credentials are unavailable. Check the key variable or sign in again.")
    page.wait_for(STATUS + ".includes('Credentials are unavailable')")
    signed_in_store(isolated_home)                       # what a completed ChatGPT sign-in leaves behind
    page.eval("void openSettings('account')")            # the sign-in callback re-reads connections and redraws
    page.wait_for(f"Boolean({row})")
    page.eval(f"if (!{row}.classList.contains('open')) {row}.click()")
    page.wait_for("[...document.querySelectorAll('#dialog .conn-sub .what')]"
                  ".some(n => n.textContent.includes('Signed in with your ChatGPT plan'))")
    page.wait_for("checks.length === 2")                 # the dropped cached check is checked again as the row opens
    page.eval("checks[1].resolve({models: ['plan-model']})")
    page.wait_for(STATUS + ".includes('1 models found')")
    page.wait_for(STATUS + " && !" + STATUS + ".includes('Credentials are unavailable')")


def test_load_models_asks_again_instead_of_reserving_a_failed_check(client, page):
    settings.open_models(page)
    page.eval(INTERCEPT)
    save_address(page)
    page.wait_for("checks.length === 1")
    reject(page, 0, "discovery_unauthorized", "Authentication failed (HTTP 401). Check the API key.")
    page.wait_for(STATUS + ".includes('Authentication failed')")
    settings.click(page, "Load models")
    page.wait_for("checks.length === 2")
    page.eval("checks[1].resolve({models: ['fresh']})")
    page.wait_for("document.querySelector('[aria-label=\"Available models\"]')?.options.length === 2")
    assert page.eval("document.querySelector('[aria-label=\"Available models\"]').options[1].value") == "fresh"
    page.wait_for(STATUS + ".includes('1 models found')")


def test_a_key_saved_for_the_openai_preset_rechecks_the_default_connection(client, page):
    # A fresh install's default connection names no key variable of its own; it relies on the provider default.
    settings.open_models(page)                          # the default connection's Advanced settings
    page.eval(INTERCEPT)
    settings.click(page, "Check connection")
    page.wait_for("checks.length === 1")
    reject(page, 0, "discovery_unauthorized", "Authentication failed (HTTP 401). Check the API key.")
    page.wait_for(STATUS + ".includes('Authentication failed')")
    # An added OpenAI preset connection shares the effective variable OPENAI_API_KEY: saving its key must drop the
    # default connection's stale 401 even though that connection's config has no api_key_env.
    settings.click(page, "Add connection")
    page.wait_for("Boolean(document.querySelector('[aria-label=\"Service preset\"]'))")
    settings.choose(page, "Service preset", "openai")
    settings.wait_editor(page, "OpenAI")
    settings.edit(page, "API key", "fixture-new")
    settings.click(page, "Save")
    page.wait_for("checks.length === 2")               # the new connection's own check
    page.eval("checks[1].resolve({models: ['gpt-fixture']})")
    page.wait_for(STATUS + ".includes('1 models found')")
    # The default connection now has a saved key and no cached check: opening it checks again.
    page.eval("void openSettings('account')")
    current = "document.querySelector('#dialog .model-conn[data-connection=\"current\"]')"
    page.wait_for(f"Boolean({current})")
    page.eval(f"if (!{current}.classList.contains('open')) {current}.click()")
    page.wait_for("checks.length === 3")
    page.eval("checks[2].resolve({models: ['default-model']})")
    page.wait_for(STATUS + ".includes('1 models found')")
    page.wait_for(STATUS + " && !" + STATUS + ".includes('Authentication failed')")
