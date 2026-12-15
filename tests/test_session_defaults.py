"""User defaults are copied at session creation, not reloaded from global settings on resume."""
from __future__ import annotations

import pytest

from freehand import session
from freehand.runtime.agent import Agent


@pytest.mark.parametrize("interactive", [True, False])
def test_new_sessions_inherit_context_settings(tmp_path, interactive):
    settings = {"prompt_cache_key": False, "status_line": False, "tool_output_max_chars": 16000}
    session.write_settings(settings)
    directory = session.create(tmp_path, interactive=interactive)
    session.write_settings({})

    agent = Agent(directory)
    agent.load_config()
    assert {key: agent.cfg[key] for key in settings} == settings


def test_context_settings_preserve_defaults_and_allow_overrides(tmp_path):
    defaults = {"prompt_cache_key": True, "status_line": True, "tool_output_max_chars": 40000}
    agent = Agent(session.create(tmp_path, interactive=False))
    agent.load_config()
    assert {key: agent.cfg[key] for key in defaults} == defaults

    session.write_settings({"prompt_cache_key": False, "status_line": False, "tool_output_max_chars": 16000})
    overrides = {"prompt_cache_key": True, "status_line": True, "tool_output_max_chars": 8000}
    cfg = session.new_config(tmp_path, interactive=False, overrides=overrides)
    assert {key: cfg[key] for key in overrides} == overrides
