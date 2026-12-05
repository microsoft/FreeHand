"""Copilot's "auto" model is a router choice, not a model: catalog limits must not apply to it."""
from __future__ import annotations

import json

from freehand import modelmetadata, session
from freehand.runtime import auth, providers


def test_the_routing_alias_auto_gets_no_catalog_or_cache_limits(tmp_path):
    # `freehand models --sync` caches every catalog slug, "auto" included; that entry must not leak either.
    home = auth.home()
    home.mkdir(parents=True, exist_ok=True)
    (home / "models.json").write_text(json.dumps({
        "models": {"auto": {"context_window": 99999, "max_output_tokens": 88888},
                   "real-cached-model": {"context_window": 12345}}}))
    assert session.context_window("auto") is None
    assert session.model_metadata("auto") == {}
    # Only the alias is special: cached and bundled entries for real model IDs still resolve.
    assert session.context_window("real-cached-model") == 12345
    assert session.context_window("gpt-5") == modelmetadata.lookup("gpt-5")["context_window"]
    assert session.model_metadata("gpt-5")["max_output_tokens"]


def test_a_copilot_session_on_auto_has_no_catalog_context_window(tmp_path):
    # `freehand login copilot --default` leaves no model in the settings; Copilot sessions then use "auto".
    session.write_settings({"provider": providers.COPILOT, "auth": "auto"})
    cfg = session.new_config(tmp_path, interactive=True)
    assert cfg["model"] == "auto"
    # The status line, the 85% "context is full" warning and compaction all read this number.
    assert cfg.get("context_window") is None, cfg.get("context_window")
