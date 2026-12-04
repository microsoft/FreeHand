"""The Amazon Bedrock preset: login, overview, the request it produces, and discovery on its address."""
from __future__ import annotations

import io
import json
import sys
import urllib.error

from fake_providers import FakeChat
from fakes import load_runtime, make_session, meta
from freehand import connections, modelicons, session, ui
from freehand.runtime import providers
import test_connections as conn
import test_workbench as wb

client = wb.client

BEDROCK_BASE = "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1"
BEDROCK_MODEL = "openai.gpt-oss-120b-1:0"
BEDROCK_KEY_ENV = "AWS_BEARER_TOKEN_BEDROCK"


def test_login_bedrock_configures_a_chat_session(tmp_path, monkeypatch, capsys):
    from freehand import cli
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv(BEDROCK_KEY_ENV, raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO("bedrock-secret-key\n"))
    assert cli.main(["login", "bedrock"]) == 0
    assert "New sessions use Amazon Bedrock" in capsys.readouterr().out
    cfg = json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())
    assert cfg["provider"] == providers.CHAT and cfg["api_base"] == BEDROCK_BASE
    assert cfg["api_key_env"] == BEDROCK_KEY_ENV and cfg["model"] == BEDROCK_MODEL
    assert cfg["context_window"] == 131072          # from the bundled models.dev metadata


def test_overview_offers_bedrock_as_a_preset():
    p = next(p for p in connections.overview()["presets"] if p["id"] == "bedrock")
    assert p["name"] == "Amazon Bedrock"
    assert p["config"] == {"provider": providers.CHAT, "api_key_env": BEDROCK_KEY_ENV, "api_base": BEDROCK_BASE,
                           "model": BEDROCK_MODEL, "auth": "api_key"}


def test_a_chat_request_from_the_preset_is_bearer_and_the_preset_model(tmp_path, monkeypatch):
    srv = FakeChat([{"content": "hello from bedrock"}])
    preset = session.SERVICES["bedrock"]
    try:
        monkeypatch.setenv(BEDROCK_KEY_ENV, "bedrock-secret-key")
        h = make_session(tmp_path, srv.url + "/openai/v1", provider=preset["provider"],
                         api_key_env=preset["api_key_env"], model=preset["model"], pricing_per_token=None)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert meta(h)["finish_summary"] == "hello from bedrock"
    assert srv.paths[0] == "/openai/v1/chat/completions"
    headers = srv.headers[0]
    assert headers["authorization"] == "Bearer bedrock-secret-key"
    assert "api-key" not in headers and "x-api-key" not in headers and "x-session-id" not in headers
    assert srv.requests[0]["model"] == BEDROCK_MODEL


def test_bedrock_address_without_a_model_list_reports_unsupported(client, monkeypatch):
    cid = conn.add(client, name="Bedrock", config={"provider": providers.CHAT, "api_base": BEDROCK_BASE,
                                                   "auth": "api_key", "api_key_env": BEDROCK_KEY_ENV,
                                                   "model": BEDROCK_MODEL}, key="bedrock-secret-key")

    def fail(cfg):
        # bedrock-runtime answers GET /models with 404 UnknownOperationException; the error text stays private.
        raise urllib.error.HTTPError(BEDROCK_BASE, 404, "fixture-private", {}, None)

    monkeypatch.setattr(ui, "list_models", fail)
    status, result = wb.post(client, "connection-models", id=cid)
    assert status == 502 and result["code"] == "discovery_unsupported"
    assert "manually" in result["error"] and "fixture-private" not in json.dumps(result)


def test_bedrock_has_a_bundled_brand_icon():
    slug = modelicons.icon_for("bedrock")
    assert slug and modelicons.svg(slug).startswith(b"<svg")
