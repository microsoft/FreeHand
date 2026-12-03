"""Copilot never stores limits its provider refuses, even inside model_options."""
from __future__ import annotations

import pytest

from freehand import session
from freehand.runtime import providers
import test_workbench as wb

client = wb.client


def copilot(client, **extra):
    config = {"provider": providers.COPILOT, "auth": "auto", "model": "gpt-5", **extra}
    return wb.post(client, "connection", name="Copilot", default=True, config=config)


@pytest.mark.parametrize("options, refused", [
    ({"max_output_tokens": 128000}, "max_output_tokens"),
    ({"request_extra": {"temperature": 0.5}}, "request_extra"),
    ({"max_output_tokens": 128000, "request_extra": {}}, "max_output_tokens"),
])
def test_copilot_refuses_per_model_options_its_provider_refuses(client, options, refused):
    before = session.read_settings()
    status, data = copilot(client, model_options={"gpt-5": options})
    # Copilot.send raises HTTP 400 before every request when these reach the session config; storing them must fail.
    assert status == 400 and refused in data["error"], (status, data)
    assert session.read_settings() == before


def test_copilot_keeps_per_model_context_window(client):
    # context_window is shown and used for compaction only; Copilot.send does not refuse it.
    status, data = copilot(client, model_options={"gpt-5": {"context_window": 200000}})
    assert status == 200, data
    cfg = session.new_config(client.hub.cwd, interactive=True)
    assert cfg["context_window"] == 200000 and not cfg.get("max_output_tokens")


def test_a_saved_copilot_config_never_yields_an_output_limit(client, tmp_path):
    # What the editor now sends for a Copilot connection saved with the prefilled limits untouched: no limits.
    status, data = copilot(client)
    assert status == 200, data
    cfg = session.new_config(tmp_path, interactive=True)
    assert cfg["model"] == "gpt-5"
    assert not cfg.get("max_output_tokens"), cfg.get("max_output_tokens")
