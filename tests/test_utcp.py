"""UTCP configuration and CLI plumbing, without contacting a real manual."""
from __future__ import annotations

import json

from freehand import cli, session, utcp


def test_utcp_manuals_are_listed_from_config(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FREEHAND_HOME", str(tmp_path / "home"))
    session.save_setting("utcp_servers", {
        "weather": {"call_template_type": "http", "url": "https://example.test/utcp"},
    })
    assert cli.main(["utcp"]) == 0
    assert capsys.readouterr().out == "weather  http: https://example.test/utcp\n"


def test_utcp_config_and_output_helpers_expand_only_at_call_time(monkeypatch):
    monkeypatch.setenv("UTCP_TOKEN", "secret")
    config = utcp._client_config("docs", {
        "call_template_type": "http",
        "url": "${DOCS_URL}",
        "headers": {"Authorization": "Bearer ${UTCP_TOKEN}"},
    })
    assert config["manual_call_templates"][0]["name"] == "docs"
    assert config["manual_call_templates"][0]["headers"]["Authorization"] == "Bearer secret"
    assert "${DOCS_URL}" not in json.dumps(config)
    assert utcp.result_text({"answer": 1}) == '{\n "answer": 1\n}'
