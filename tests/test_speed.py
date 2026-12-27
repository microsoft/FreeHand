"""Terminal speed controls change only the requested tier of the selected model."""
from __future__ import annotations

import io
import json

import pytest
from prompt_toolkit.output import DummyOutput
from rich.console import Console

from fake_providers import FakeChat
from fakes import FakeResponses, say
from freehand import session, ui
from freehand.runtime import providers
from pty_driver import Pty, environment


def terminal(tmp_path, **settings):
    session.write_settings({"model": "one", "auth": "none", "reasoning_effort": "low", **settings})
    directory = session.create(tmp_path, interactive=True)
    app = ui.Interactive(directory, tmp_path, pt_output=DummyOutput(), console=Console(file=io.StringIO(), width=120))
    app.models = lambda: ["one", "two"]
    return app


@pytest.mark.parametrize("provider", [providers.RESPONSES, providers.CHAT])
def test_fast_follows_the_model_on_the_wire_and_in_new_and_resumed_sessions(tmp_path, provider):
    chat = provider == providers.CHAT
    server = FakeChat([{"content": "ok"}] * 5) if chat else FakeResponses([[say("ok")]] * 5)
    try:
        app = terminal(tmp_path, provider=provider, api_base=server.url, request_extra={"temperature": 0.4})
        app.handle("/fast")
        assert "Fast" in app.footer_parts()[0] and "charge more" in app.c.file.getvalue()
        assert session.speed_tier(session.new_config(tmp_path, interactive=False)) == "priority"
        app.open(app.dir)
        for command, model, tier in [("/fast status", "one", "priority"), ("/model two", "two", None),
                                     ("/model one", "one", "priority"), ("/fast", "one", "default"),
                                     ("/speed reset", "one", None)]:
            app.handle(command)
            assert app.agent.cfg["reasoning_effort"] == "low"
            assert session.speed_tier(session.new_config(tmp_path, interactive=True)) == tier
            assert app.agent.submit("hello")[0] == "replied"
            body = server.requests[-1]
            assert body["model"] == model and body.get("service_tier") == tier
            assert ("service_tier" in body) == (tier is not None)
            if chat:
                assert body["temperature"] == 0.4
        assert len(server.requests) == 5
        assert "model_options" not in session.read_settings()
    finally:
        server.close()


def test_picker_and_reset_preserve_model_options_and_inherited_speed(tmp_path, monkeypatch):
    options = {"one": {"max_output_tokens": 512}, "two": {"service_tier": "fast"}}
    app = terminal(tmp_path, service_tier="flex", model_options=options)
    monkeypatch.setattr(app, "select", lambda title, rows, **kw: [name for name, _ in rows].index("Ultrafast"))
    app.handle("/speed")
    assert session.speed_tier(app.agent.cfg) == "ultrafast"
    app.handle("/status")
    assert "Ultrafast (requested)" in app.c.file.getvalue()
    app.handle("/speed reset")
    assert session.speed_tier(app.agent.cfg) == "flex"
    assert session.read_settings()["model_options"] == options
    app.handle("/model two")
    app.handle("/fast")
    assert session.speed_tier(app.agent.cfg) == "default"
    app.handle("/fast on")
    app.handle("/fast off")
    assert session.speed_tier(app.agent.cfg) == "default"


def test_chat_speed_keeps_inheriting_connection_parameters(tmp_path):
    app = terminal(tmp_path, provider=providers.CHAT, api_base="http://localhost:9000/v1",
                   request_extra={"temperature": 0.3, "service_tier": "flex"})
    app.handle("/fast")
    updated = {"temperature": 0.7, "top_p": 0.9, "service_tier": "auto"}
    session.save_setting("request_extra", updated)
    assert session.new_config(tmp_path, interactive=True)["request_extra"] == {**updated, "service_tier": "priority"}
    app.open(app.dir)
    assert app.agent.cfg["request_extra"] == {"temperature": 0.3, "service_tier": "priority"}
    app.handle("/speed reset")
    assert app.agent.cfg["request_extra"] == {"temperature": 0.3, "service_tier": "flex"}
    assert session.new_config(tmp_path, interactive=True)["request_extra"] == updated
    assert "model_options" not in session.read_settings()


def test_speed_changes_merge_with_latest_profile_without_changing_session_snapshot(tmp_path):
    app = terminal(tmp_path, provider=providers.CHAT, api_base="http://localhost:9000/v1",
                   model_options={"one": {"request_extra": {"temperature": 0.1}}})
    session.save_setting("model_options", {"one": {"request_extra": {"temperature": 0.2}},
                                           "two": {"context_window": 4096}})
    app.handle("/speed fast")
    assert app.agent.cfg["request_extra"] == {"temperature": 0.1, "service_tier": "priority"}
    assert session.read_settings()["model_options"] == {
        "one": {"request_extra": {"temperature": 0.2, "service_tier": "priority"}}, "two": {"context_window": 4096}}
    app.handle("/speed reset")
    assert app.agent.cfg["request_extra"] == {"temperature": 0.1}
    session.save_setting("api_base", "http://localhost:9001/v1")
    before = session.read_settings()
    app.handle("/fast")
    assert "this session only" in app.c.file.getvalue()
    assert session.read_settings() == before


def test_resume_with_a_temporary_model_does_not_copy_a_paid_tier(tmp_path):
    app = terminal(tmp_path)
    app.handle("/fast")
    session.apply_run_overrides(app.agent.cfg, {"model": "two", "reasoning_effort": "high"})
    assert session.speed_tier(app.agent.cfg) is None and app.agent.cfg["reasoning_effort"] == "high"
    app.handle("/speed standard")
    saved = json.loads((app.dir / "config.json").read_text())
    assert saved["model"] == "one" and saved["service_tier"] == "priority"
    assert saved["model_options"]["two"]["service_tier"] == "default"


def test_legacy_chat_reset_restores_original_fields_after_resume(tmp_path):
    app = terminal(tmp_path, provider=providers.CHAT, api_base="http://localhost:9000/v1",
                   request_extra={"temperature": 0.3})
    path = app.dir / "config.json"
    legacy = json.loads(path.read_text())
    del legacy["model_defaults"]
    path.write_text(json.dumps(legacy))
    app.open(app.dir)
    app.handle("/fast")
    app.open(app.dir)
    app.handle("/speed reset")
    assert app.agent.cfg["request_extra"] == {"temperature": 0.3}


def test_speed_picker_in_the_terminal(tmp_path, isolated_home):
    session.set_trust(tmp_path, True)
    session.save_setting("auth", "none")
    session.save_setting("api_base", "http://127.0.0.1:1")
    term = Pty([], tmp_path, environment(tmp_path, isolated_home))
    try:
        term.wait_for("Ask anything")
        term.send("/speed\r")
        term.wait_for("Ultrafast")
        term.send("\x1b[B\x1b[B\r")
        term.wait_for("charge more")
        assert session.speed_tier(session.new_config(tmp_path, interactive=True)) == "priority"
        term.send("/fast\r")
        term.wait_for("Standard (this session and new ones)")
        term.send("\x04")
        assert term.wait_exit() == 0 and "Traceback" not in term.text
    finally:
        term.close()


@pytest.mark.parametrize("provider", [providers.RESPONSES, providers.ANTHROPIC, providers.COPILOT])
def test_cancel_status_invalid_and_unsupported_commands_make_no_changes(tmp_path, monkeypatch, provider):
    app = terminal(tmp_path, provider=provider)
    before = session.read_settings()
    path = app.dir / "config.json"
    snapshot = path.read_bytes()
    monkeypatch.setattr(app, "select", lambda *a, **kw: None)
    for command in ("/speed", "/fast status", "/fast typo", "/speed unknown"):
        app.handle(command)
    if provider != providers.RESPONSES:
        app.handle("/fast")
        assert "requires" in app.c.file.getvalue()
    assert path.read_bytes() == snapshot and session.read_settings() == before
    assert not app.agent.items and not app.turns_started
