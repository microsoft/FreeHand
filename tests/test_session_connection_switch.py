"""Switching a running session to another saved connection across terminal, controller, and resume."""
from __future__ import annotations

import json

import pytest

from fake_providers import FakeAnthropic, FakeChat, text
from fakes import FakeResponses, call, say
from freehand import connections, session, stats
from freehand.control import ControlError
from freehand.server import Hub
from repl_driver import wait_until
import test_connections as conn
import test_terminal as term
import test_workbench as wb

client = wb.client


def _journal(d):
    return [json.loads(line) for line in (d / "log" / "journal.jsonl").read_text(encoding="utf-8").splitlines()]


def test_responses_to_chat_completions_move_and_resume(client, tmp_path, monkeypatch):
    monkeypatch.setenv("CHAT_TEST_KEY", "fake-chat-key")
    resp_srv = FakeResponses([
        [call("bash", 1, command="echo step-one")],
        [say("Responses turn done.")],
    ])
    chat_srv = FakeChat([
        {"content": "Continued on Chat Completions."},
        {"content": "Resumed on Chat Completions."},
    ])
    try:
        a = conn.add(client, "OpenAI Primary", {
            "provider": "openai-responses",
            "api_base": resp_srv.url + "/v1",
            "auth": "none",
            "model": "gpt-6.1-sol",
            "service_tier": "priority",
        }, default=True)
        b = conn.add(client, "DeepSeek Backup", {
            "provider": "openai-chat",
            "api_base": chat_srv.url + "/v1",
            "api_key_env": "CHAT_TEST_KEY",
            "auth": "api_key",
            "model": "deepseek-v4-pro",
            "model_options": {
                "deepseek-v4-pro": {
                    "context_window": 64000,
                    "max_output_tokens": 900,
                    "request_extra": {"temperature": 0.1},
                    "reasoning_effort": "low",
                },
            },
        })
        session.set_trust(tmp_path, True)
        sid = wb.create(client)
        seen = []
        client.events(sid, seen)
        assert client.request(f"/api/sessions/{sid}/message", {"text": "run step one"})[0] == 200
        wait_until(lambda: any(e["type"] == "idle" for e in seen), what="turn 1 idle")

        c = client.hub.controller(sid)
        assert c.state()["connection"] == a
        assert c.state()["connection_name"] == "OpenAI Primary"
        assert any(it.get("type") == "reasoning" for it in c.agent.items)

        status, switched = client.request(f"/api/sessions/{sid}/config", {"key": "connection", "value": b})
        assert status == 200, switched
        st = switched["state"]
        assert st["connection"] == b
        assert st["connection_name"] == "DeepSeek Backup"
        assert st["provider"] == "openai-chat"
        assert st["model"] == "deepseek-v4-pro"
        assert st["reasoning_effort"] == "low"

        # Settings' active connection for new chats is untouched.
        assert session.read_settings()["active_connection"] == a

        cfg = json.loads((c.dir / "config.json").read_text(encoding="utf-8"))
        assert cfg["connection_id"] == b
        assert cfg["provider"] == "openai-chat"
        assert cfg["api_base"] == chat_srv.url + "/v1"
        assert cfg["api_key_env"] == "CHAT_TEST_KEY"
        assert cfg["auth"] == "api_key"
        assert cfg["context_window"] == 64000
        assert cfg["max_output_tokens"] == 900
        assert cfg["request_extra"] == {"temperature": 0.1}
        assert cfg.get("service_tier") is None

        transcript = json.loads((c.dir / "transcript.json").read_text(encoding="utf-8"))
        items = transcript["items"]
        assert all(it.get("type") != "reasoning" for it in items)
        assert all(it.get("role") in ("user", "assistant", "tool", "system", "developer") for it in items)

        switches = [ev for ev in _journal(c.dir) if ev.get("kind") == "api_switch"]
        assert len(switches) == 1
        assert switches[0]["before"] == "openai-responses" and switches[0]["after"] == "openai-chat"
        assert switches[0]["connection_before"] == a and switches[0]["connection_after"] == b

        assert client.request(f"/api/sessions/{sid}/message", {"text": "continue here"})[0] == 200
        wait_until(lambda: sum(e["type"] == "idle" for e in seen) == 2, what="turn 2 idle")

        assert len(chat_srv.requests) == 1
        req1 = chat_srv.requests[0]
        assert req1["model"] == "deepseek-v4-pro"
        assert req1["temperature"] == 0.1
        assert chat_srv.headers[0]["authorization"] == "Bearer fake-chat-key"
        messages_json = json.dumps(req1["messages"])
        assert "Responses turn done." in messages_json
        assert "switched the model from gpt-6.1-sol to deepseek-v4-pro" in messages_json
        assert "enc0" not in messages_json

        # Resuming the session later keeps using the switched connection and overrides.
        c.closed = True
        resumed_hub = Hub(tmp_path)
        resumed = resumed_hub.controller(sid)
        try:
            assert resumed.agent.cfg["connection_id"] == b
            assert resumed.agent.cfg["provider"] == "openai-chat"
            assert resumed.agent.cfg["model"] == "deepseek-v4-pro"
            assert resumed.agent.cfg["max_output_tokens"] == 900
            resumed.send("after resume")
            resumed.worker.join(20)
        finally:
            resumed.closed = True
        assert len(chat_srv.requests) == 2

        # Usage and cost attribute each call to the model and connection that ran it.
        calls = [ev for ev in _journal(c.dir) if ev.get("kind") == "model_call"]
        assert [(ev["request_model"], ev["connection_id"], ev["provider"]) for ev in calls] == [
            ("gpt-6.1-sol", a, "openai-responses"),
            ("gpt-6.1-sol", a, "openai-responses"),
            ("deepseek-v4-pro", b, "openai-chat"),
            ("deepseek-v4-pro", b, "openai-chat"),
        ]
        by: dict[str, stats.Totals] = {}
        stats.freehand(0, by)
        assert by["Freehand|gpt-6.1-sol"].calls == 2
        assert by["Freehand|deepseek-v4-pro"].calls == 2
    finally:
        resp_srv.close()
        chat_srv.close()


def test_chat_completions_to_anthropic_move(client, tmp_path, monkeypatch):
    monkeypatch.setenv("ANT_TEST_KEY", "fake-ant-key")
    chat_srv = FakeChat([
        {"reasoning": "thinking on chat", "tool_calls": [("bash", {"command": "echo chat-step"})]},
        {"content": "Chat reply."},
    ])
    ant_srv = FakeAnthropic([
        [text("Anthropic reply.")],
    ])
    try:
        a = conn.add(client, "Chat Service", {
            "provider": "openai-chat",
            "api_base": chat_srv.url + "/v1",
            "auth": "none",
            "model": "deepseek-v4-pro",
        }, default=True)
        b = conn.add(client, "Claude Service", {
            "provider": "anthropic",
            "api_base": ant_srv.url,
            "api_key_env": "ANT_TEST_KEY",
            "auth": "api_key",
            "model": "claude-opus-5-5",
        })
        session.set_trust(tmp_path, True)
        sid = wb.create(client)
        seen = []
        client.events(sid, seen)
        assert client.request(f"/api/sessions/{sid}/message", {"text": "start in chat"})[0] == 200
        wait_until(lambda: any(e["type"] == "idle" for e in seen), what="chat turn idle")

        status, switched = client.request(f"/api/sessions/{sid}/config", {"key": "connection", "value": b})
        assert status == 200, switched
        assert switched["state"]["provider"] == "anthropic"
        assert switched["state"]["connection"] == b
        assert switched["state"]["connection_name"] == "Claude Service"

        c = client.hub.controller(sid)
        assert len([ev for ev in _journal(c.dir) if ev.get("kind") == "api_switch"]) == 1
        assert "thinking on chat" not in (c.dir / "transcript.json").read_text(encoding="utf-8")

        assert client.request(f"/api/sessions/{sid}/message", {"text": "now in claude"})[0] == 200
        wait_until(lambda: sum(e["type"] == "idle" for e in seen) == 2, what="anthropic turn idle")
        assert len(ant_srv.requests) == 1
        assert ant_srv.headers[0]["x-api-key"] == "fake-ant-key"
        assert ant_srv.requests[0]["model"] == "claude-opus-5-5"
        assert "Chat reply." in json.dumps(ant_srv.requests[0]["messages"])
        assert "switched the model from deepseek-v4-pro to claude-opus-5-5" in json.dumps(
            ant_srv.requests[0]["messages"]
        )
        assert a != b
    finally:
        chat_srv.close()
        ant_srv.close()


def test_queued_connection_switch_applies_at_turn_end_and_reports_unconvertible(client, tmp_path):
    resp_srv = FakeResponses([
        [call("bash", 1, command="sleep 1.2; echo slow")],
        [say("First turn stayed on Responses.")],
        [call("bash", 2, command="sleep 1.2; echo slow2")],
        [say("Turn before failed switch.")],
    ])
    chat_srv = FakeChat([{"content": "Second turn on Chat."}])
    try:
        a = conn.add(client, "Responses Conn", {
            "provider": "openai-responses",
            "api_base": resp_srv.url + "/v1",
            "auth": "none",
            "model": "gpt-6.1-sol",
        }, default=True)
        b = conn.add(client, "Chat Conn", {
            "provider": "openai-chat",
            "api_base": chat_srv.url + "/v1",
            "auth": "none",
            "model": "deepseek-v4-pro",
        })
        # Inject a connection whose provider has no conversion path in providers.PROVIDERS.
        with session._settings_lock():
            data = connections.materialize(session.read_settings())
            data["connections"]["bad-proto"] = {
                "name": "Unsupported Proto",
                "config": {"provider": "future-proto", "model": "future-1"},
            }
            session.write_settings(data)

        session.set_trust(tmp_path, True)
        sid = wb.create(client)
        seen = []
        client.events(sid, seen)
        assert client.request(f"/api/sessions/{sid}/message", {"text": "run slow"})[0] == 200
        wait_until(lambda: any(e["type"] == "tool_start" for e in seen), what="slow bash starts")

        # Queueing an unconvertible connection while busy finishes the turn, reports problem, leaves session untouched.
        status, mid_bad = client.request(f"/api/sessions/{sid}/config", {"key": "connection", "value": "bad-proto"})
        assert status == 200 and mid_bad["state"]["pending"] == {"connection": "bad-proto"}
        assert mid_bad["state"]["connection"] == a
        wait_until(lambda: any(e["type"] == "idle" for e in seen), what="turn 1 idle")
        idle1 = next(e for e in seen if e["type"] == "idle")
        assert "start a new one with /new" in idle1.get("problem", "")
        assert idle1["state"]["connection"] == a and idle1["state"]["provider"] == "openai-responses"
        assert idle1["state"]["pending"] == {}

        # Queueing a valid switch while busy keeps the active turn on Responses and switches at idle.
        assert client.request(f"/api/sessions/{sid}/message", {"text": "run slow two"})[0] == 200
        wait_until(lambda: sum(e["type"] == "tool_start" for e in seen) == 2, what="second slow bash starts")
        status, mid = client.request(f"/api/sessions/{sid}/config", {"key": "connection", "value": b})
        assert status == 200 and mid["state"]["connection"] == a and mid["state"]["pending"] == {"connection": b}
        wait_until(lambda: sum(e["type"] == "idle" for e in seen) == 2, what="turn 2 idle")
        idle2 = [e for e in seen if e["type"] == "idle"][1]
        assert not idle2.get("problem")
        assert idle2["state"]["connection"] == b
        assert idle2["state"]["connection_name"] == "Chat Conn"
        assert idle2["state"]["provider"] == "openai-chat"
        assert idle2["state"]["model"] == "deepseek-v4-pro"
        assert idle2["state"]["pending"] == {}
        assert len(resp_srv.requests) == 4

        assert client.request(f"/api/sessions/{sid}/message", {"text": "now chat"})[0] == 200
        wait_until(lambda: sum(e["type"] == "idle" for e in seen) == 3, what="turn 3 idle")
        assert len(chat_srv.requests) == 1
    finally:
        resp_srv.close()
        chat_srv.close()


def test_unconvertible_connection_when_idle_leaves_session_untouched(client):
    a = conn.add(client, "Responses Conn", {
        "provider": "openai-responses",
        "api_base": "http://127.0.0.1:9001/v1",
        "auth": "none",
        "model": "gpt-6.1-sol",
    }, default=True)
    with session._settings_lock():
        data = connections.materialize(session.read_settings())
        data["connections"]["bad-proto"] = {
            "name": "Unsupported Proto",
            "config": {"provider": "future-proto", "model": "future-1"},
        }
        session.write_settings(data)

    sid = wb.create(client)
    c = client.hub.controller(sid)
    before_cfg = (c.dir / "config.json").read_text(encoding="utf-8")
    status, data = client.request(f"/api/sessions/{sid}/config", {"key": "connection", "value": "bad-proto"})
    assert status == 409
    assert "start a new one with /new" in data["error"]
    assert (c.dir / "config.json").read_text(encoding="utf-8") == before_cfg
    assert c.agent.cfg["connection_id"] == a
    with pytest.raises(ControlError, match="start a new one with /new"):
        c.configure("connection", "bad-proto")


def test_terminal_connection_command_status_and_banner(tmp_path, monkeypatch):
    resp_srv = FakeResponses([[say("Terminal turn one.")]])
    chat_srv = FakeChat([{"content": "Terminal turn two."}])
    try:
        with session._settings_lock():
            data = connections.materialize(session.read_settings())
            data["connections"] = {
                "conn-a": {
                    "name": "Alpha Responses",
                    "config": {
                        "provider": "openai-responses",
                        "api_base": resp_srv.url + "/v1",
                        "auth": "none",
                        "model": "gpt-6.1-sol",
                    },
                },
                "conn-b": {
                    "name": "Beta Chat",
                    "config": {
                        "provider": "openai-chat",
                        "api_base": chat_srv.url + "/v1",
                        "auth": "none",
                        "model": "deepseek-v4-pro",
                    },
                },
                "conn-bad": {
                    "name": "Gamma Unknown",
                    "config": {"provider": "future-proto", "model": "future-1"},
                },
            }
            connections.activate(data, "conn-a")
            session.write_settings(data)

        session.set_trust(tmp_path, True)
        d = session.create(tmp_path, interactive=True)
        drv = term.Session(d, tmp_path)
        try:
            drv.back()
            drv.send("hello on alpha\r")
            term.said(drv, "Terminal turn one.")
            wait_until(lambda: not drv.app.busy, what="turn one idle")
            drv.back()

            # Unconvertible target prints the standard message and changes nothing.
            drv.send("/connection Gamma Unknown\r")
            term.said(drv, "start a new one with /new")
            drv.back()
            assert drv.app.agent.cfg["connection_id"] == "conn-a"

            # Interactive /connection picker lists connections and switches to Beta Chat.
            drv.send("/connection\r")
            drv.asked("Connection")
            drv.send("\x1b[B\r")
            term.said(drv, "Connection: Beta Chat · deepseek-v4-pro")
            drv.back()

            assert drv.app.agent.cfg["connection_id"] == "conn-b"
            assert drv.app.agent.cfg["provider"] == "openai-chat"
            assert session.read_settings()["active_connection"] == "conn-a"

            # /status and banner show the new connection name.
            drv.send("/status\r")
            term.said(drv, "Beta Chat")
            drv.back()

            from io import StringIO
            from rich.console import Console
            buf = StringIO()
            drv.app.print_banner(Console(file=buf, force_terminal=False, width=120))
            assert "Beta Chat" in buf.getvalue()

            drv.send("hello on beta\r")
            term.said(drv, "Terminal turn two.")
            wait_until(lambda: not drv.app.busy, what="turn two idle")
            drv.back()
            assert len(chat_srv.requests) == 1
        finally:
            drv.quit()
    finally:
        resp_srv.close()
        chat_srv.close()
