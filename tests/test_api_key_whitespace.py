"""API keys with stray whitespace: strip the edges so a CRLF-suffixed key still works, and a line break inside a
key fails with a one-line error that names the variable — never echoing the key (issue #667)."""
from __future__ import annotations

import pytest

from fakes import load_runtime, make_session
from freehand.runtime import auth, providers

KEY_ENV = "FH_WHITESPACE_KEY"
DEAD_URL = "http://127.0.0.1:9/v1"          # nothing listens here and these tests never send a request


# ---- api_key(): the environment and the saved-key paths both lose their edge whitespace --------------------------- #
def test_api_key_strips_edge_whitespace_from_the_environment(monkeypatch):
    monkeypatch.setenv(KEY_ENV, "sk-test\r\n")      # a CRLF ending survives `Get-Content key.txt | wsl ...`
    assert providers.api_key(KEY_ENV) == "sk-test"
    monkeypatch.setenv(KEY_ENV, "  sk-space \t")
    assert providers.api_key(KEY_ENV) == "sk-space"


def test_api_key_strips_edge_whitespace_from_a_saved_key(isolated_home, monkeypatch):
    monkeypatch.delenv(KEY_ENV, raising=False)
    auth.Store().set_api_key(KEY_ENV, "sk-saved\n")
    assert providers.api_key(KEY_ENV) == "sk-saved"


def test_an_environment_value_of_only_whitespace_falls_back_to_the_saved_key(isolated_home, monkeypatch):
    monkeypatch.setenv(KEY_ENV, "\r\n")
    auth.Store().set_api_key(KEY_ENV, "sk-saved")
    assert providers.api_key(KEY_ENV) == "sk-saved"


# ---- a line break inside the key must fail loudly, naming the variable, without echoing the key ------------------- #
def test_a_key_with_an_inner_line_break_fails_without_echoing_the_key(tmp_path, monkeypatch):
    monkeypatch.setenv(KEY_ENV, "sk-a\nb")
    h = make_session(tmp_path, DEAD_URL, provider="openai-chat", api_key_env=KEY_ENV)
    runtime = load_runtime(h)
    agent = runtime.Agent(h)
    agent.start()          # config.json's api_key_env (what session.py resolved) only takes effect after start()
    with pytest.raises(runtime.ModelError) as raised:
        agent.credentials()
    body = raised.value.body
    assert KEY_ENV in body and "sk-a" not in body
