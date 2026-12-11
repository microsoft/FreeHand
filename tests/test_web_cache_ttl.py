"""The Anthropic prompt-cache TTL control in connection settings."""
from __future__ import annotations

import json

import pytest

from freehand import session, ui
from test_web_model_settings import choose, loaded, open_models, save
from test_web_workbench import start
import test_web_e2e as e2e
import test_workbench as wb

client = wb.client
chrome_page = e2e.chrome_page
CACHE_TTL = '[data-section=models] select[aria-label="Prompt cache TTL"]'


@pytest.fixture(autouse=True)
def offline_models(monkeypatch):
    monkeypatch.setattr(ui, "_fetch_models", lambda cfg: ["claude-opus-5-5"])


def test_cache_ttl_round_trip_and_protocol_switch_clears_it(client, chrome_page):
    session.save_setting("provider", "anthropic")
    session.save_setting("model", "claude-opus-5-5")
    start(chrome_page, client, wb.create(client))
    open_models(chrome_page)
    assert not chrome_page.eval(f"document.querySelector({json.dumps(CACHE_TTL)}).closest('.card').hidden")

    choose(chrome_page, "Prompt cache TTL", "1h")
    save(chrome_page)
    loaded(chrome_page)
    assert session.read_settings()["cache_ttl"] == "1h"
    assert session.new_config(client.hub.cwd, interactive=True)["cache_ttl"] == "1h"
    assert chrome_page.eval(f"document.querySelector({json.dumps(CACHE_TTL)}).value") == "1h"

    choose(chrome_page, "Prompt cache TTL", "")
    save(chrome_page)
    loaded(chrome_page)
    assert "cache_ttl" not in session.read_settings()

    choose(chrome_page, "Prompt cache TTL", "1h")
    choose(chrome_page, "Protocol", "openai-responses")
    assert chrome_page.eval(f"document.querySelector({json.dumps(CACHE_TTL)}).closest('.card').hidden")
    save(chrome_page)
    loaded(chrome_page)
    assert "cache_ttl" not in session.read_settings() and not chrome_page.exceptions
