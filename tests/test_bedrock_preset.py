"""The Amazon Bedrock preset: login, the request it produces, and discovery on its address.

bedrock-runtime serves OpenAI-compatible Chat Completions with no model-list operation (AWS documents GET /models as
404 UnknownOperationException there), so a Bedrock address is never probed: discovery on one is local advice, and the
model ID (account/region enabled, colon included) is used exactly as typed.
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import time

import pytest

from fake_providers import FakeChat
from fakes import load_runtime, make_session, meta, transcript
from freehand import connections, modelicons, session, ui
from freehand.runtime import auth, providers
import test_connections as conn
import test_workbench as wb

client = wb.client

BEDROCK_BASE = "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1"
BEDROCK_FIPS_BASE = "https://bedrock-runtime-fips.us-east-1.amazonaws.com/openai/v1"
BEDROCK_MODEL = "openai.gpt-oss-120b-1:0"
BEDROCK_KEY_ENV = "AWS_BEARER_TOKEN_BEDROCK"
COLON_MODEL = "us.anthropic.claude-sonnet-4-5-20250929-v1:0"


def bedrock_config(base=BEDROCK_BASE, model=BEDROCK_MODEL):
    return {"provider": providers.CHAT, "api_base": base, "auth": "api_key", "api_key_env": BEDROCK_KEY_ENV,
            "model": model}


def test_login_bedrock_configures_a_chat_session(tmp_path, monkeypatch, capsys):
    from freehand import cli
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
    monkeypatch.delenv(BEDROCK_KEY_ENV, raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO("bedrock-secret-key\n"))
    assert cli.main(["login", "bedrock"]) == 0
    assert "New sessions use Amazon Bedrock" in capsys.readouterr().out
    cfg = json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())
    assert cfg["provider"] == providers.CHAT and cfg["api_base"] == BEDROCK_BASE
    assert cfg["api_key_env"] == BEDROCK_KEY_ENV and cfg["model"] == BEDROCK_MODEL
    assert cfg["context_window"] == 131072          # from the bundled models.dev metadata


def test_login_bedrock_asks_for_region_and_model_and_stores_them_verbatim(tmp_path, monkeypatch, capsys):
    from freehand import cli
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
    monkeypatch.delenv(BEDROCK_KEY_ENV, raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"bedrock-secret-key\neu-west-1\n{COLON_MODEL}\n"))
    assert cli.main(["login", "bedrock"]) == 0
    cfg = json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())
    assert cfg["api_base"] == "https://bedrock-runtime.eu-west-1.amazonaws.com/openai/v1"
    assert cfg["model"] == COLON_MODEL


def test_login_bedrock_region_defaults_to_aws_environment_and_takes_a_model_flag(tmp_path, monkeypatch, capsys):
    from freehand import cli
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-central-1")
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.delenv(BEDROCK_KEY_ENV, raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO("bedrock-secret-key\n\n"))
    assert cli.main(["login", "bedrock", "--model", COLON_MODEL]) == 0
    cfg = json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())
    assert cfg["api_base"] == "https://bedrock-runtime.eu-central-1.amazonaws.com/openai/v1"
    assert cfg["model"] == COLON_MODEL


def test_login_bedrock_rejects_a_region_that_is_not_one(tmp_path, monkeypatch, capsys):
    from freehand import cli
    monkeypatch.delenv(BEDROCK_KEY_ENV, raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO("bedrock-secret-key\n"))
    before = auth.Store().api_keys()
    assert cli.main(["login", "bedrock", "--region", "us-east"]) == 1
    out = capsys.readouterr()
    assert "not an AWS region" in out.err and "Saved" not in out.out
    assert out.err.rstrip().endswith("Nothing was saved.")
    assert auth.Store().api_keys() == before          # nothing was saved for a region AWS would not accept


def test_login_bedrock_ctrl_c_at_the_region_question_saves_nothing(tmp_path, monkeypatch, capsys):
    from freehand import cli

    class Stdin:
        def __init__(self):
            self.reads = 0

        def isatty(self):
            return False

        def readline(self):
            self.reads += 1
            if self.reads == 1:
                return "bedrock-secret-key\n"
            raise KeyboardInterrupt

    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
    monkeypatch.delenv(BEDROCK_KEY_ENV, raising=False)
    monkeypatch.setattr(sys, "stdin", Stdin())
    assert cli.main(["login", "bedrock"]) == 1
    out = capsys.readouterr()
    assert "saved" not in (out.out + out.err).lower()
    assert auth.Store().api_keys() == {}              # the key was never stored either
    assert not session.settings_path().exists()


def test_login_bedrock_flags_cover_scripts_without_questions(tmp_path, monkeypatch, capsys):
    from freehand import cli
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
    monkeypatch.delenv(BEDROCK_KEY_ENV, raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO("bedrock-secret-key\n"))
    assert cli.main(["login", "bedrock", "--region", "ap-southeast-2", "--model", COLON_MODEL]) == 0
    cfg = json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())
    assert cfg["api_base"] == "https://bedrock-runtime.ap-southeast-2.amazonaws.com/openai/v1"
    assert cfg["model"] == COLON_MODEL


def test_login_bedrock_hint_names_the_typed_model_when_bedrock_is_not_the_default(tmp_path, monkeypatch, capsys):
    from freehand import cli
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-other")    # another credential: Bedrock is not made the default
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
    monkeypatch.delenv(BEDROCK_KEY_ENV, raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO("bedrock-secret-key\n"))
    assert cli.main(["login", "bedrock", "--region", "eu-west-1", "--model", COLON_MODEL]) == 0
    out = capsys.readouterr().out
    assert "New sessions use" not in out
    assert "--api-base https://bedrock-runtime.eu-west-1.amazonaws.com/openai/v1" in out
    assert f"--model {COLON_MODEL}" in out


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


def test_a_bedrock_connection_is_named_for_the_service_in_any_region():
    for base in (BEDROCK_BASE, BEDROCK_FIPS_BASE, "https://bedrock-runtime.eu-west-1.amazonaws.com/openai/v1"):
        assert connections.label(bedrock_config(base)) == "Amazon Bedrock"
    other = {"provider": providers.CHAT, "api_base": "https://work.example/v1", "model": "custom"}
    assert connections.label(other) != "Amazon Bedrock"


@pytest.mark.parametrize("base", [BEDROCK_BASE, BEDROCK_FIPS_BASE])
def test_bedrock_address_lists_no_models_and_explains_instead(client, monkeypatch, base):
    def fail(token, address):
        raise AssertionError(f"a model-list request was made to {address}")

    monkeypatch.setattr(auth, "list_models", fail)
    cid = conn.add(client, name="Bedrock", config=bedrock_config(base), key="bedrock-secret-key")
    status, result = wb.post(client, "connection-models", id=cid)
    assert status == 502 and result["code"] == "discovery_bedrock"
    assert result["error"] == connections.BEDROCK_MODELS_NOTE


def test_other_chat_addresses_still_list_models(client, monkeypatch):
    calls = []
    monkeypatch.setattr(auth, "list_models",
                        lambda token, base: calls.append(base) or [{"slug": "m", "name": "m"}])
    cid = conn.add(client, name="Compatible", config={"provider": providers.CHAT, "auth": "api_key",
                                                      "api_base": "https://work.example/v1", "model": "m"},
                   key="fixture-only")
    status, result = wb.post(client, "connection-models", id=cid)
    assert status == 200 and result["models"] == ["m"]
    assert calls == ["https://work.example/v1"]


def test_freehand_models_for_a_bedrock_address_explains_and_makes_no_request(client, monkeypatch, capsys):
    from freehand import cli

    def fail(token, address):
        raise AssertionError(f"a model-list request was made to {address}")

    monkeypatch.setattr(auth, "list_models", fail)
    conn.add(client, name="Bedrock", config=bedrock_config(), key="bedrock-secret-key", default=True)
    assert cli.cmd_models(argparse.Namespace(provider=None, sync=False)) == 1
    out = capsys.readouterr()
    assert not out.out and out.err.strip() == connections.BEDROCK_MODELS_NOTE


def test_bedrock_warmup_never_probes_the_address(monkeypatch):
    hits = []

    def fail(token, address):
        hits.append(address)
        return []

    monkeypatch.setattr(auth, "list_models", fail)
    monkeypatch.setattr(ui, "WARM", True)
    cfg = bedrock_config()
    ui.warm_models(cfg)
    deadline = time.time() + 10
    while ui._models_warming and time.time() < deadline:
        time.sleep(0.02)
    assert not ui._models_warming and not hits           # the guidance fires locally; the address is never called
    assert ui.models_key(cfg) not in ui._models_seen


def test_bedrock_stream_text_and_tool_call_use_the_exact_model_and_never_probe_models(tmp_path, monkeypatch):
    srv = FakeChat([{"content": "Creating the file.", "tool_calls": [
                        ("bash", {"command": "printf hello > hello.txt", "timeout_s": 5})]},
                    {"content": "hello.txt created."}])

    def fail(token, address):
        raise AssertionError(f"a model-list request was made to {address}")

    monkeypatch.setattr(auth, "list_models", fail)
    preset = session.SERVICES["bedrock"]
    try:
        monkeypatch.setenv(BEDROCK_KEY_ENV, "bedrock-secret-key")
        h = make_session(tmp_path, srv.url + "/openai/v1", provider=preset["provider"],
                         api_key_env=preset["api_key_env"], model=COLON_MODEL, pricing_per_token=None)
        with pytest.raises(connections.DiscoveryGuidance) as raised:
            ui.list_models(bedrock_config())
        assert raised.value.category == "bedrock"
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert srv.paths == ["/openai/v1/chat/completions"] * 2      # never a /models probe
    assert all(r["model"] == COLON_MODEL for r in srv.requests)  # the colon ID reaches the body verbatim
    calls = [c for it in transcript(h) if it.get("role") == "assistant" for c in it.get("tool_calls") or []]
    assert any(c["function"]["name"] == "bash"
               and json.loads(c["function"]["arguments"])["command"] == "printf hello > hello.txt" for c in calls)
    assert meta(h)["finish_summary"] == "hello.txt created."
    assert (tmp_path / "work" / "hello.txt").read_text() == "hello"


def test_bedrock_has_a_bundled_brand_icon():
    slug = modelicons.icon_for("bedrock")
    assert slug and modelicons.svg(slug).startswith(b"<svg")
