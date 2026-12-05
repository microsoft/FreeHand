"""Azure OpenAI: an address-and-deployment preset that speaks Responses to the resource's /openai/v1 endpoint."""
from __future__ import annotations

from fakes import FakeResponses, say
from freehand import session
from freehand.runtime import auth, providers
import test_connections as conn
import test_workbench as wb

client = wb.client


def azure_preset(client):
    overview = conn.state(client)
    return next(p for p in overview["presets"] if p["id"] == "azure-openai")


def test_overview_offers_azure_openai_without_a_fixed_address_or_key_variable(client):
    preset = azure_preset(client)
    assert preset["name"] == "Azure OpenAI"
    # the address differs per resource and the key per connection: neither belongs in the preset
    assert preset["config"] == {"provider": "openai-responses", "auth": "api_key"}


def test_saving_an_azure_connection_stores_address_deployment_and_an_isolated_key(client):
    config = {"provider": "openai-responses", "auth": "api_key",
              "api_base": "https://my-resource.openai.azure.com/openai/v1", "model": "my-deployment"}
    status, saved = conn.post(client, name="Azure OpenAI", config=config, key="azure-key-one", default=True)
    assert status == 200, saved
    cid = saved["id"]
    settings = session.read_settings()
    profile = settings["connections"][cid]
    env = f"FREEHAND_CONNECTION_{cid.upper()}_API_KEY"
    assert profile["config"] == {**config, "api_key_env": env}
    assert settings["active_connection"] == cid and settings["provider"] == providers.RESPONSES
    assert settings["api_base"] == config["api_base"] and settings["model"] == "my-deployment"
    assert auth.Store().api_keys()[env] == "azure-key-one"
    # two Azure resources must never share (and overwrite) each other's key
    other = {"provider": "openai-responses", "auth": "api_key",
             "api_base": "https://other-resource.services.ai.azure.com/openai/v1", "model": "other-deployment"}
    status, saved = conn.post(client, name="Azure OpenAI 2", config=other, key="azure-key-two")
    assert status == 200, saved
    other_env = session.read_settings()["connections"][saved["id"]]["config"]["api_key_env"]
    assert other_env == f"FREEHAND_CONNECTION_{saved['id'].upper()}_API_KEY" and other_env != env
    keys = auth.Store().api_keys()
    assert keys[env] == "azure-key-one" and keys[other_env] == "azure-key-two"


def test_a_session_on_an_azure_connection_posts_responses_to_the_resource(tmp_path, client):
    srv = FakeResponses([[say("azure ok")]])
    try:
        config = {"provider": "openai-responses", "auth": "api_key",
                  "api_base": srv.url + "/openai/v1", "model": "my-deployment"}
        status, saved = conn.post(client, name="Azure OpenAI", config=config, key="azure-key", default=True)
        assert status == 200, saved
        sid = wb.create(client)
        controller = client.hub.controller(sid)
        assert controller.agent.cfg["provider"] == providers.RESPONSES
        assert controller.agent.cfg["api_base"] == srv.url + "/openai/v1"
        assert controller.agent.cfg["model"] == "my-deployment"
        assert controller.agent.submit("hello") == ("replied", "azure ok")
    finally:
        srv.close()
    # one plain HTTP SSE request on the resource's path: no query string, no WebSocket upgrade
    assert srv.paths == ["/openai/v1/responses"]
    (headers,) = srv.headers
    assert headers.get("Authorization") == "Bearer azure-key"
    assert "api-key" not in {k.lower() for k in headers}
    body = srv.requests[0]
    assert body["model"] == "my-deployment"
    assert body["store"] is False
    assert "reasoning.encrypted_content" in body["include"]
