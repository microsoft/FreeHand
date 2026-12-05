"""Azure OpenAI in the browser: the tile, the address/deployment/key form, and what a saved connection shows."""
from __future__ import annotations

import json

import pytest

from freehand import connections, session
from freehand.runtime import auth, providers
import test_web_model_settings as settings
import test_workbench as wb
from test_web_workbench import start

client = wb.client
chrome_page = settings.chrome_page

AZURE_ADDRESS = "https://my-resource.openai.azure.com/openai/v1"


@pytest.fixture(autouse=True)
def offline_discovery(monkeypatch):
    monkeypatch.setattr("freehand.ui._fetch_models", lambda cfg: [])


def open_models(page):
    page.eval("void openSettings('account')")
    page.wait_for("Boolean(document.querySelector('#dialog .service-tile') || "
                  "[...document.querySelectorAll('#dialog button')]"
                  ".some(b => b.textContent === 'Add connection'))")
    page.eval("[...document.querySelectorAll('#dialog button')]"
              ".find(b => b.textContent === 'Add connection')?.click()")
    page.wait_for("Boolean(document.querySelector('#dialog .service-tile[data-service=\"azure-openai\"]'))")


def open_azure_form(page):
    page.eval("document.querySelector('#dialog .service-tile[data-service=\"azure-openai\"]').click()")
    page.wait_for("Boolean(document.querySelector('#dialog input[type=password]'))")


def save_connection(page):
    page.eval("[...document.querySelectorAll('#dialog button.ink')]"
              ".find(b => b.textContent === 'Add connection').click()")
    page.wait_for("Boolean(document.querySelector('#dialog .model-conn.open'))")


def click_add(page):
    page.eval("[...document.querySelectorAll('#dialog button.ink')]"
              ".find(b => b.textContent === 'Add connection').click()")


def fill_azure(page, address, deployment, key=None):
    page.eval("document.querySelector('#dialog [aria-label=Address]').value = " + json.dumps(address)
              + "; document.querySelector('#dialog [aria-label=Deployment]').value = " + json.dumps(deployment)
              + "; document.querySelector('#dialog input[type=password]').value = " + json.dumps(key or ""))


def test_the_tile_offers_azure_openai(client, chrome_page):
    sid = wb.create(client)
    start(chrome_page, client, sid)
    open_models(chrome_page)
    tile_text = chrome_page.eval("document.querySelector('#dialog .service-tile[data-service=\"azure-openai\"]')"
                              "?.textContent")
    assert tile_text and "Azure OpenAI" in tile_text
    # the bundled azure mark (azure-color) is what the tile shows
    chrome_page.wait_for("Boolean(document.querySelector('#dialog .service-tile[data-service=\"azure-openai\"]'"
                         " + ' .model-logo'))")
    assert chrome_page.eval("document.querySelector('#dialog .service-tile[data-service=\"azure-openai\"]'"
                            " + ' .model-logo').style.getPropertyValue('--logo')").endswith("azure-color.svg\")")
    # with the services that need an address: after the named API-key services, before the local ones and Custom
    order = chrome_page.eval("[...document.querySelectorAll('#dialog .service-tile')]"
                            ".map(t => t.dataset.service)")
    assert order.index("azure-openai") > order.index("openai")
    assert order.index("azure-openai") == order.index("ollama") - 1
    assert chrome_page.eval("$('notice').hidden")


def test_the_form_asks_for_address_deployment_and_key_and_saves(client, chrome_page):
    sid = wb.create(client)
    start(chrome_page, client, sid)
    open_models(chrome_page)
    open_azure_form(chrome_page)
    # the three things a resource needs, plus the default choice
    assert chrome_page.eval("document.querySelector('#dialog [aria-label=Address]').type") == "url"
    assert chrome_page.eval("document.querySelector('#dialog [aria-label=Address]').placeholder") \
        == "https://YOUR-RESOURCE.openai.azure.com/openai/v1"
    assert chrome_page.eval("document.querySelector('#dialog [aria-label=Deployment]').type") == "text"
    assert chrome_page.eval("Boolean(document.querySelector('#dialog input[type=password]'))")
    assert chrome_page.eval("document.querySelector('#dialog [aria-label=\"Use for new conversations\"]')"
                            ".getAttribute('aria-checked')") == "true"
    # both resource host shapes are named in the helper text
    assert ".services.ai.azure.com" in chrome_page.eval("document.querySelector('#dialog [aria-label=Address]')"
                                                        ".closest('.card').textContent")
    chrome_page.eval("document.querySelector('#dialog [aria-label=Address]').value = "
                     + json.dumps(AZURE_ADDRESS))
    chrome_page.eval("document.querySelector('#dialog [aria-label=Deployment]').value = 'my-deployment'; "
                     "document.querySelector('#dialog input[type=password]').value = 'azure-key';")
    save_connection(chrome_page)
    # the saved connection shows the deployment as its model and, under Advanced, the address
    settings_config = session.read_settings()
    assert settings_config["provider"] == providers.RESPONSES
    assert settings_config["api_base"] == AZURE_ADDRESS
    assert settings_config["model"] == "my-deployment"
    assert "azure-key" in auth.Store().api_keys().values()
    chrome_page.wait_for("document.querySelector('#dialog .model-conn.open .svc-detail')"
                         ".title === 'my-deployment'")
    chrome_page.wait_for("document.querySelector('#dialog .models-hero .status')"
                         ".textContent.includes('Ready')")
    chrome_page.eval("[...document.querySelectorAll('#dialog .conn-links button')]"
                     ".find(b => b.textContent === 'Advanced settings').click()")
    chrome_page.wait_for("Boolean(document.querySelector('#dialog [aria-label=Endpoint]'))")
    assert chrome_page.eval("document.querySelector('#dialog [aria-label=Endpoint]').value") == AZURE_ADDRESS
    assert chrome_page.eval("document.querySelector('#dialog [aria-label=\"Default model\"]').value") \
        == "my-deployment"


def test_empty_address_or_deployment_is_refused_with_a_clear_message(client, chrome_page):
    sid = wb.create(client)
    start(chrome_page, client, sid)
    open_models(chrome_page)
    open_azure_form(chrome_page)
    click_add(chrome_page)
    chrome_page.wait_for("!$('notice').hidden && $('notice').textContent.includes('address')")
    chrome_page.eval("document.querySelector('#dialog [aria-label=Address]').value = "
                     + json.dumps(AZURE_ADDRESS))
    click_add(chrome_page)
    chrome_page.wait_for("!$('notice').hidden && $('notice').textContent.includes('deployment')")
    # nothing was saved by either refused attempt
    assert not any(p["name"] == "Azure OpenAI" for p in connections.overview()["items"])
    assert chrome_page.eval("!document.querySelector('#dialog .model-conn')")


def test_an_openai_or_chatgpt_connection_is_not_azure(client, chrome_page):
    for name, config in [
        ("Work", {"provider": providers.RESPONSES, "auth": "api_key",
                  "api_key_env": "OPENAI_API_KEY", "model": "gpt-6.1-sol"}),
        ("Plan", {"provider": providers.RESPONSES, "auth": "chatgpt", "model": "gpt-6.1-sol"}),
    ]:
        connections.mutate({"operation": "save", "name": name, "config": config})
    auth.Store().set_api_key("OPENAI_API_KEY", "sk-openai-test")
    sid = wb.create(client)
    start(chrome_page, client, sid)
    chrome_page.eval("void openSettings('account')")
    chrome_page.wait_for("Boolean(document.querySelector('#dialog .model-conn'))")
    # each keeps its own mark; neither an OpenAI key connection nor a ChatGPT sign-in becomes Azure
    assert chrome_page.eval("[...document.querySelectorAll('#dialog .model-conn')].some(c =>"
                            " c.textContent.includes('Work') && c.querySelector('.svc-openai'))")
    assert chrome_page.eval("[...document.querySelectorAll('#dialog .model-conn')].some(c =>"
                            " c.textContent.includes('Plan') && c.querySelector('.svc-chatgpt'))")
    assert not chrome_page.eval("[...document.querySelectorAll('#dialog .model-conn .svc-azure-openai')].length")
    assert chrome_page.eval("$('notice').hidden")


def test_a_second_azure_resource_is_a_new_connection_not_an_edit(client, chrome_page):
    sid = wb.create(client)
    start(chrome_page, client, sid)
    open_models(chrome_page)
    open_azure_form(chrome_page)
    fill_azure(chrome_page, AZURE_ADDRESS, "first-deployment")
    save_connection(chrome_page)
    # the first resource has no key yet; a second one must not be folded into it
    chrome_page.eval("[...document.querySelectorAll('#dialog button')]"
                     ".find(b => b.textContent === 'Add connection').click()")
    chrome_page.wait_for("Boolean(document.querySelector('#dialog .service-tile[data-service=\"azure-openai\"]'))")
    open_azure_form(chrome_page)
    fill_azure(chrome_page, "https://other-resource.services.ai.azure.com/openai/v1",
               "second-deployment", "azure-key-two")
    save_connection(chrome_page)
    items = connections.overview()["items"]
    first = next(i for i in items if i["config"].get("api_base") == AZURE_ADDRESS)
    second = next(i for i in items
                  if i["config"].get("api_base") == "https://other-resource.services.ai.azure.com/openai/v1")
    assert first["id"] != second["id"]
    assert first["config"]["model"] == "first-deployment" and not first["credential"]["ready"]
    assert second["config"]["model"] == "second-deployment" and second["credential"]["ready"]
    assert second["id"] == connections.overview()["active"]


def test_the_address_gets_openai_v1_when_missing_and_other_paths_are_refused(client, chrome_page):
    sid = wb.create(client)
    start(chrome_page, client, sid)
    open_models(chrome_page)
    open_azure_form(chrome_page)
    # the portal shows the bare resource host; saving appends the path the requests need
    fill_azure(chrome_page, "https://my-resource.openai.azure.com", "my-deployment", "azure-key")
    save_connection(chrome_page)
    assert session.read_settings()["api_base"] == AZURE_ADDRESS
    chrome_page.eval("[...document.querySelectorAll('#dialog button')]"
                     ".find(b => b.textContent === 'Add connection').click()")
    chrome_page.wait_for("Boolean(document.querySelector('#dialog .service-tile[data-service=\"azure-openai\"]'))")
    open_azure_form(chrome_page)
    fill_azure(chrome_page, "https://my-resource.openai.azure.com/other", "my-deployment", "azure-key")
    click_add(chrome_page)
    chrome_page.wait_for("!$('notice').hidden && $('notice').textContent.includes('ends in /openai/v1')")
    # only the first, normalized connection exists
    items = connections.overview()["items"]
    assert [i["config"].get("api_base") for i in items].count(AZURE_ADDRESS) == 1
    assert not any("other" in str(i["config"].get("api_base")) for i in items)


def test_azure_form_labels_in_chinese(client, chrome_page):
    sid = wb.create(client)
    start(chrome_page, client, sid)
    chrome_page.eval("keep('freehand.appearance', {...recall('freehand.appearance',{}),language:'zh'})")
    start(chrome_page, client, sid)
    open_models(chrome_page)
    chrome_page.wait_for("document.querySelector('#dialog .service-tile[data-service=\"azure-openai\"] b')"
                         ".textContent === 'Azure OpenAI'")
    open_azure_form(chrome_page)
    chrome_page.wait_for("Boolean(document.querySelector('#dialog [aria-label=地址]'))")
    chrome_page.wait_for("Boolean(document.querySelector('#dialog [aria-label=部署]'))")
    chrome_page.wait_for("[...document.querySelectorAll('#dialog .card .what b')]"
                        ".some(b => b.textContent === 'API 密钥')")
    assert chrome_page.eval("document.querySelector('#dialog [aria-label=地址]').placeholder") \
        == "https://YOUR-RESOURCE.openai.azure.com/openai/v1"
    assert "以 /openai/v1 结尾" in chrome_page.eval("document.querySelector('#dialog').textContent")
    assert chrome_page.eval("$('notice').hidden")
