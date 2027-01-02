"""The tool-output limit is inherited from the user settings and registered as an advanced setting."""
from __future__ import annotations

import json

import pytest

from freehand import session, workbench
from freehand.runtime.agent import Agent


@pytest.mark.parametrize("interactive", [True, False])
def test_new_sessions_inherit_the_tool_output_limit(tmp_path, interactive):
    settings = {"tool_output_max_chars": 16000}
    session.write_settings(settings)
    directory = session.create(tmp_path, interactive=interactive)
    session.write_settings({})

    agent = Agent(directory)
    agent.load_config()
    assert agent.cfg["tool_output_max_chars"] == 16000


def test_tool_output_limit_keeps_defaults_and_honors_overrides(tmp_path):
    agent = Agent(session.create(tmp_path, interactive=False))
    agent.load_config()
    assert agent.cfg["tool_output_max_chars"] == 40000

    cfg = session.new_config(tmp_path, interactive=False, overrides={"tool_output_max_chars": 8000})
    assert cfg["tool_output_max_chars"] == 8000


def test_tool_output_limit_is_a_registered_advanced_setting(tmp_path):
    from test_server import Client

    client = Client(tmp_path / "workbench")
    try:
        session.create(client.hub.cwd, interactive=True)
        values = {"tool_output_max_chars": 16000}
        assert client.request("/api/workbench/advanced", {"values": values})[0] == 200
        assert session.read_settings()["tool_output_max_chars"] == 16000
        for value in (True, "16000", 0, 1000001):
            assert client.request("/api/workbench/advanced", {"values": {"tool_output_max_chars": value}})[0] == 400
        new = json.loads((session.create(client.hub.cwd, interactive=True) / "config.json").read_text())
        assert new["tool_output_max_chars"] == 16000
    finally:
        client.close()


def test_validator_bounds_the_tool_output_limit():
    workbench.validate_advanced({"tool_output_max_chars": 16000})
    for value in (True, "16000", 0, 1000001):
        with pytest.raises(workbench.WorkbenchError):
            workbench.validate_advanced({"tool_output_max_chars": value})
