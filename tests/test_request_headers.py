"""Generic custom HTTP request headers on model endpoint requests (offline mock servers only)."""
from __future__ import annotations

import argparse
import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import fake_ws
from fake_providers import FakeAnthropic, FakeChat, text
from fakes import FakeResponses, call, load_runtime, make_session, meta, say
from repl_driver import wait_until
from freehand import __version__, cli, connections, session, suggestions, ui
from freehand.runtime import auth, providers
from freehand.runtime.agent import Agent as RuntimeAgent
from freehand.runtime.calltrace import trace_dir


def lower(headers):
    return {k.lower(): v for k, v in headers.items()}


class CaptureServer:
    """Records every GET/POST (lower-cased headers, JSON body) and returns scripted JSON answers."""

    def __init__(self, respond):
        self.requests: list[dict] = []
        self.headers: list[dict] = []
        self.paths: list[str] = []
        self.methods: list[str] = []
        self._respond = respond
        srv = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def handle_request(self, method):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.loads(raw) if raw else None
                headers = {k.lower(): v for k, v in self.headers.items()}
                index = len(srv.requests)
                srv.methods.append(method)
                srv.paths.append(self.path)
                srv.headers.append(headers)
                srv.requests.append(body)
                status, payload = srv._respond(method, self.path, headers, body, index)
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                if status in (301, 302, 303, 307, 308):
                    self.send_header("Location", payload.get("Location", "/elsewhere"))
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self.handle_request("GET")

            def do_POST(self):
                self.handle_request("POST")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def provider_session(tmp_path, provider, srv_url, *, request_headers=None, **extra):
    cfg = {"provider": provider, "stream": False}
    if request_headers is not None:
        cfg["request_headers"] = request_headers
    if provider == "openai-chat":
        cfg.update(api_key_env="FH_CHAT_KEY", **extra)
    elif provider == "anthropic":
        cfg.update(api_key_env="FH_ANTHROPIC_KEY", model="claude-opus-5-5", **extra)
    else:
        cfg.update(api_key_env="FH_RESPONSES_KEY", **extra)
    return make_session(tmp_path, srv_url, **cfg)


def canonical_sid(h):
    return str(uuid.UUID(meta(h)["session_id"]))


@pytest.mark.parametrize("provider", ["openai-responses", "openai-chat", "anthropic"])
@pytest.mark.parametrize("stream", [False, True])
def test_custom_headers_reach_each_provider_with_session_env_and_user_agent(tmp_path, monkeypatch, provider, stream):
    monkeypatch.setenv("FH_HEADER_TOKEN", "header-secret-value")
    monkeypatch.setenv("FH_CHAT_KEY", "chat-key")
    monkeypatch.setenv("FH_RESPONSES_KEY", "responses-key")
    monkeypatch.setenv("FH_ANTHROPIC_KEY", "anthropic-key")
    request_headers = {
        "X-Project": "frontend",
        "X-Conversation": "{session_id}",
        "X-Header-Token": "${FH_HEADER_TOKEN}",
        "User-Agent": "custom-client/2.0",
    }
    if provider == "openai-responses":
        srv = FakeResponses([[say("ok")]])
    elif provider == "openai-chat":
        srv = FakeChat([{"content": "ok"}])
    else:
        srv = FakeAnthropic([[text("ok")]])
    try:
        h = provider_session(tmp_path, provider, srv.url, request_headers=request_headers, stream=stream)
        rc = load_runtime(h).Agent(h).run()
        assert rc == 0 and meta(h)["finish_summary"] == "ok"
        received = lower(srv.headers[0])
        assert received["x-project"] == "frontend"
        assert received["x-conversation"] == canonical_sid(h)
        assert received["x-header-token"] == "header-secret-value"
        assert received["user-agent"] == "custom-client/2.0"
        if provider == "anthropic":
            assert received["x-api-key"] == "anthropic-key"
        elif provider == "openai-chat":
            assert received["authorization"] == "Bearer chat-key"
        else:
            assert received["authorization"] == "Bearer responses-key"
            assert received["session_id"] == canonical_sid(h)
        assert "header-secret-value" not in json.dumps(srv.requests[0])
        config = (h / "config.json").read_text(encoding="utf-8")
        assert "${FH_HEADER_TOKEN}" in config and "header-secret-value" not in config
        for file in trace_dir(h).rglob("*"):
            if file.is_file():
                assert "header-secret-value" not in file.read_text(encoding="utf-8", errors="replace")
        for file in tmp_path.rglob("*"):
            if file.is_file():
                assert "header-secret-value" not in file.read_text(encoding="utf-8", errors="replace")
    finally:
        srv.close()


def test_request_extra_stays_in_the_json_body_not_headers(tmp_path, monkeypatch):
    monkeypatch.setenv("FH_CHAT_KEY", "chat-key")
    srv = FakeChat([{"content": "ok"}])
    try:
        h = make_session(tmp_path, srv.url, provider="openai-chat", api_key_env="FH_CHAT_KEY",
                         request_extra={"temperature": 0.4, "X-Body-Only": "not-a-header"},
                         request_headers={"X-Project": "frontend"})
        assert load_runtime(h).Agent(h).run() == 0
        received = lower(srv.headers[0])
        assert received["x-project"] == "frontend"
        assert "x-body-only" not in received
        assert srv.requests[0]["temperature"] == 0.4
        assert srv.requests[0]["X-Body-Only"] == "not-a-header"
        assert "frontend" not in json.dumps(srv.requests[0])
    finally:
        srv.close()


def test_custom_headers_absent_leave_default_wire_behavior_unchanged(tmp_path, monkeypatch):
    monkeypatch.setenv("FH_CHAT_KEY", "chat-key")
    srv = FakeChat([{"content": "ok"}])
    try:
        h = make_session(tmp_path, srv.url, provider="openai-chat", api_key_env="FH_CHAT_KEY")
        assert load_runtime(h).Agent(h).run() == 0
        received = lower(srv.headers[0])
        assert received["user-agent"] == f"freehand/{__version__}"
        assert "x-project" not in received and "x-session-id" not in received
    finally:
        srv.close()


def test_session_header_is_stable_across_turns_resume_retries_and_compaction(tmp_path, monkeypatch):
    monkeypatch.setenv("FH_RESPONSES_KEY", "responses-key")
    request_headers = {"X-Conversation": "{session_id}", "X-Project": "frontend"}
    srv = FakeResponses([[call("bash", 1, command="true")], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, request_headers=request_headers)
        assert load_runtime(h).Agent(h).run() == 0
        sid = canonical_sid(h)
        assert len(srv.headers) == 2
        assert all(lower(hd)["x-conversation"] == sid for hd in srv.headers)
        assert all(lower(hd)["x-project"] == "frontend" for hd in srv.headers)
    finally:
        srv.close()
    srv2 = FakeResponses([[say("resumed")]])
    try:
        cfg = json.loads((h / "config.json").read_text(encoding="utf-8"))
        cfg["api_base"] = srv2.url
        (h / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        assert load_runtime(h).Agent(h).run() == 0
        assert lower(srv2.headers[0])["x-conversation"] == sid
        assert lower(srv2.headers[0])["x-project"] == "frontend"
    finally:
        srv2.close()
    attempts = []

    def retry_response(method, path, headers, body, index):
        attempts.append(headers)
        if index == 0:
            return 500, {"error": {"message": "temporary"}}
        return 200, {"id": "r1", "status": "completed", "model": "fake", "output": [say("ok")],
                     "usage": {"input_tokens": 5, "output_tokens": 1}}

    srv3 = CaptureServer(retry_response)
    try:
        h3 = make_session(tmp_path / "retry", srv3.url, request_headers=request_headers, request_max_retries=2)
        mod = load_runtime(h3)
        mod.RETRY_DELAY_S = 0.001
        assert mod.Agent(h3).run() == 0
        assert len(attempts) == 2 and attempts[0]["x-conversation"] == attempts[1]["x-conversation"]
        assert attempts[0]["x-conversation"] == canonical_sid(h3)
    finally:
        srv3.close()


def test_session_header_matches_compaction_requests(tmp_path, monkeypatch):
    monkeypatch.setenv("FH_RESPONSES_KEY", "responses-key")
    srv = FakeResponses([[say("checkpoint")], [say("finished")]])
    try:
        h = make_session(tmp_path, srv.url, request_headers={"X-Conversation": "{session_id}"},
                         compaction={"enabled": True, "threshold_tokens": 2000, "keep_recent_tokens": 200})
        mod = load_runtime(h)
        a = mod.Agent(h)
        a.load_config()
        a.provider = mod._providers.get(providers.RESPONSES)
        a.credentials = lambda force_refresh=False: ("test-key", "api_key")
        a.load_prompt()
        a.items = [a.provider.user([{"type": "input_text", "text": "old request\n" + "x" * 12000}]),
                   say("old progress\n" + "y" * 6000),
                   a.provider.user([{"type": "input_text", "text": "recent request\n" + "z" * 1200}])]
        a.save_transcript()
        a.save_meta()
        assert a.run_turn(interactive=True) == ("replied", "finished")
        assert len(srv.headers) == 2
        sid = str(uuid.UUID(a.meta["session_id"]))
        assert all(lower(hd)["x-conversation"] == sid for hd in srv.headers)
    finally:
        srv.close()


def test_legacy_headless_session_persists_id_before_first_request(tmp_path):
    seen = []
    holder = []
    responses = CaptureServer(lambda method, path, headers, body, index: (
        200, {"id": "r1", "status": "completed", "model": "fake", "output": [say("ok")],
              "usage": {"input_tokens": 5, "output_tokens": 1}}))
    try:
        h = make_session(tmp_path, responses.url, request_headers={"X-Conversation": "{session_id}"})
        holder.append(h)
        original = responses._respond

        def respond(method, path, headers, body, index):
            meta_path = holder[0] / ".state" / "meta.json"
            seen.append(json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else None)
            return original(method, path, headers, body, index)

        responses._respond = respond
        assert load_runtime(h).Agent(h).run() == 0
        assert seen and seen[0] and seen[0].get("session_id")
        assert lower(responses.headers[0])["x-conversation"] == str(uuid.UUID(seen[0]["session_id"]))
    finally:
        responses.close()


def test_websocket_handshake_and_http_fallback_carry_custom_headers(tmp_path):
    srv = fake_ws.FakeResponsesWS([[say("ok")]])
    try:
        h = make_session(tmp_path / "ws", srv.url, mid_turn_steering=True,
                         request_headers={"X-Conversation": "{session_id}", "X-Project": "frontend"})
        a = load_runtime(h).Agent(h)
        assert a.start() in (False, True)
        a.steerable = True
        assert a.submit("go") == ("replied", "ok")
        received = lower(srv.ws_headers[0])
        assert received["x-conversation"] == canonical_sid(h)
        assert received["x-project"] == "frontend"
    finally:
        srv.close()
    srv2 = fake_ws.FakeResponsesWS([[say("ok")]], refuse=404)
    try:
        h2 = make_session(tmp_path / "fallback", srv2.url, mid_turn_steering=True,
                          request_headers={"X-Conversation": "{session_id}", "X-Project": "frontend"})
        a2 = load_runtime(h2).Agent(h2)
        a2.start()
        a2.steerable = True
        assert a2.submit("go") == ("replied", "ok")
        received = lower(srv2.http_headers[0])
        assert received["x-conversation"] == canonical_sid(h2)
        assert received["x-project"] == "frontend"
    finally:
        srv2.close()


def test_conversation_ids_are_distinct_and_isolated_for_identical_prompts_and_concurrency(tmp_path):
    servers = []
    sessions = []
    for i in range(2):
        srv = FakeResponses([[say(f"ok-{i}")]])
        servers.append(srv)
        sessions.append(make_session(tmp_path / f"c{i}", srv.url,
                                     request_headers={"X-Conversation": "{session_id}", "X-Project": f"p{i}"}))
    try:
        from freehand.runtime.agent import Agent as RuntimeAgent
        with ThreadPoolExecutor(max_workers=2) as pool:
            rcs = list(pool.map(lambda h: RuntimeAgent(h).run(), sessions))
        assert rcs == [0, 0]
        ids = [canonical_sid(h) for h in sessions]
        assert ids[0] != ids[1]
        for i, srv in enumerate(servers):
            assert lower(srv.headers[0])["x-conversation"] == ids[i]
            assert lower(srv.headers[0])["x-project"] == f"p{i}"
            assert ids[1 - i] != lower(srv.headers[0])["x-conversation"]
    finally:
        for srv in servers:
            srv.close()


def test_model_discovery_and_cli_models_send_custom_headers(tmp_path, monkeypatch, capsys):
    model_lists = []

    def respond(method, path, headers, body, index):
        model_lists.append(headers)
        return 200, {"data": [{"id": "m1"}]}

    srv = CaptureServer(respond)
    try:
        cfg = {"provider": "openai-chat", "api_base": srv.url, "auth": "none",
               "request_headers": {"X-Project": "discovery", "X-Conversation": "{session_id}"}}
        assert ui._fetch_models(cfg) == ["m1"]
        assert model_lists[0]["x-project"] == "discovery"
        assert str(uuid.UUID(model_lists[0]["x-conversation"]))
        session.save_setting("provider", "openai-chat")
        session.save_setting("api_base", srv.url)
        session.save_setting("auth", "none")
        session.save_setting("request_headers", {"X-Project": "cli", "X-Conversation": "{session_id}",
                                                  "User-Agent": "cli-client/1.0"})
        assert cli.cmd_models(argparse.Namespace(provider=None, sync=False)) == 0
        received = model_lists[-1]
        assert received["x-project"] == "cli" and received["user-agent"] == "cli-client/1.0"
        assert str(uuid.UUID(received["x-conversation"]))
        assert "m1" in capsys.readouterr().out
    finally:
        srv.close()
    direct = []
    srv2 = CaptureServer(lambda method, path, headers, body, index: direct.append(headers) or
                         (200, {"data": [{"id": "m2"}]}))
    try:
        assert auth.get_json(f"{srv2.url}/models", token="k",
                             headers={"X-Project": "p", "User-Agent": "custom/1.0"})["data"][0]["id"] == "m2"
        assert direct[0]["x-project"] == "p" and direct[0]["user-agent"] == "custom/1.0"
        assert direct[0]["authorization"] == "Bearer k"
    finally:
        srv2.close()


def test_auto_title_auxiliary_request_reuses_conversation_id_and_headers(tmp_path, monkeypatch):
    monkeypatch.setenv("FH_RESPONSES_KEY", "responses-key")
    srv = FakeResponses([[say("ok")], [say("A useful title")]])
    try:
        session.save_setting("provider", "openai-responses")
        session.save_setting("api_base", srv.url)
        session.save_setting("api_key_env", "FH_RESPONSES_KEY")
        session.save_setting("request_headers", {"X-Conversation": "{session_id}", "X-Project": "title"})
        d = session.create(tmp_path, interactive=True)
        agent = load_runtime(d).Agent(d)
        agent.start()
        assert agent.submit("hello") == ("replied", "ok")
        sid = str(uuid.UUID(meta(d)["session_id"]))
        assert session.auto_title(d) == "A useful title"
        assert len(srv.headers) == 2
        assert all(lower(hd)["x-conversation"] == sid for hd in srv.headers)
        assert all(lower(hd)["x-project"] == "title" for hd in srv.headers)
    finally:
        srv.close()


def test_next_question_auxiliary_request_reuses_conversation_id_and_headers(tmp_path, monkeypatch):
    monkeypatch.setenv("FH_RESPONSES_KEY", "responses-key")
    srv = FakeResponses([[say("Add a regression test")]])
    monkeypatch.setattr(RuntimeAgent, "credentials", lambda self, force_refresh=False: ("key", "api_key"))
    manager = suggestions.Suggestions(tmp_path / "suggestion.json", lambda _: None)
    sid = uuid.uuid4().hex
    cfg = {"provider": "openai-responses", "api_base": srv.url, "model": "fake", "api_key_env": "FH_RESPONSES_KEY",
           "request_headers": {"X-Conversation": "{session_id}", "X-Project": "suggestion"}}
    entries = [{"type": "user", "text": "Fix this"}, {"type": "assistant", "text": "Fixed."}]
    try:
        manager.request("turn-1", cfg, entries, session_id=sid)
        wait_until(lambda: manager.saved.get("status") != "pending", what="suggestion")
        assert manager.saved == {"turn": "turn-1", "status": "ready", "text": "Add a regression test"}
        received = lower(srv.headers[0])
        assert received["x-conversation"] == str(uuid.UUID(sid))
        assert received["x-project"] == "suggestion"
        assert cfg["request_headers"]["X-Project"] == "suggestion"
    finally:
        manager.cancel()
        srv.close()


def test_missing_env_reference_fails_before_network_without_echoing_value(tmp_path, monkeypatch):
    monkeypatch.delenv("FH_MISSING_HEADER_VAR", raising=False)
    srv = FakeResponses([[say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, request_headers={"X-Key": "${FH_MISSING_HEADER_VAR}"})
        assert load_runtime(h).Agent(h).run() == 1
        assert srv.requests == []
        summary = str(meta(h)["finish_summary"])
        assert "X-Key" in summary and "FH_MISSING_HEADER_VAR" in summary
    finally:
        srv.close()


def test_env_injection_fails_closed_without_echoing_the_value(tmp_path, monkeypatch):
    monkeypatch.setenv("FH_INJECTED_HEADER", "safe\r\nX-Evil: yes")
    srv = FakeResponses([[say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, request_headers={"X-Token": "${FH_INJECTED_HEADER}"})
        assert load_runtime(h).Agent(h).run() == 1
        assert srv.requests == []
        summary = str(meta(h)["finish_summary"])
        assert "X-Token" in summary and "unsupported" in summary.lower()
        assert "X-Evil" not in summary and "safe" not in summary
    finally:
        srv.close()


@pytest.mark.parametrize("spec, fragment", [
    ({"Bad Name": "v"}, "Invalid header name"),
    ({"X-Test": "bad\r\nInjected: 1"}, "Invalid value"),
    ({"X-Test": "null\x00byte"}, "Invalid value"),
    ({"X-Test": "caf\u00e9"}, "Invalid value"),
    ({"Authorization": "Bearer x"}, "cannot be set in request_headers"),
    ({"Host": "evil.example"}, "cannot be set in request_headers"),
    ({"Content-Length": "1"}, "cannot be set in request_headers"),
    ({"Sec-WebSocket-Key": "x"}, "cannot be set in request_headers"),
    ({"session_id": "override"}, "conflicts with a header Freehand sends"),
])
def test_invalid_or_protected_headers_fail_before_network(tmp_path, spec, fragment):
    srv = FakeResponses([[say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, request_headers=spec)
        assert load_runtime(h).Agent(h).run() == 1
        assert srv.requests == []
        summary = str(meta(h)["finish_summary"])
        assert fragment in summary
    finally:
        srv.close()


def test_anthropic_generated_api_key_header_cannot_be_overridden(tmp_path, monkeypatch):
    monkeypatch.setenv("FH_ANTHROPIC_KEY", "anthropic-key")
    srv = FakeAnthropic([[text("ok")]])
    try:
        h = provider_session(tmp_path, "anthropic", srv.url, request_headers={"x-api-key": "override"})
        assert load_runtime(h).Agent(h).run() == 1
        assert srv.requests == []
        assert "x-api-key" in str(meta(h)["finish_summary"])
    finally:
        srv.close()


def test_custom_session_header_on_non_openrouter_chat_is_allowed(tmp_path, monkeypatch):
    monkeypatch.setenv("FH_CHAT_KEY", "chat-key")
    srv = FakeChat([{"content": "ok"}])
    try:
        h = provider_session(tmp_path, "openai-chat", srv.url, request_headers={"x-session-id": "{session_id}"})
        assert load_runtime(h).Agent(h).run() == 0
        assert lower(srv.headers[0])["x-session-id"] == canonical_sid(h)
        assert "session_id" not in lower(srv.headers[0])
    finally:
        srv.close()


def test_custom_headers_do_not_follow_redirects(tmp_path):
    def respond(method, path, headers, body, index):
        if index == 0:
            return 307, {"Location": "/elsewhere"}
        return 200, {"id": "r1", "status": "completed", "model": "fake", "output": [say("ok")],
                     "usage": {"input_tokens": 5, "output_tokens": 1}}

    srv = CaptureServer(respond)
    try:
        h = make_session(tmp_path, srv.url, stream=False, request_headers={"X-Project": "frontend"})
        assert load_runtime(h).Agent(h).run() == 1
        assert srv.paths == ["/responses"]
        assert srv.headers[0]["x-project"] == "frontend"
        assert "final API address" in str(meta(h)["finish_summary"])
    finally:
        srv.close()


@pytest.mark.parametrize("spec", ["not-an-object", ["X-Project"], {"X-Foo": "a", "x-foo": "b"},
                                   {"X-Bad\r\nName": "v"}, {"X-Bad": "v\x7f"}, {"X-Bad": 1},
                                   {"X-Bad": "x" * 8193}, {"X-" + "a" * 256: "v"}])
def test_validation_rejects_malformed_header_maps(spec):
    with pytest.raises(providers.RequestHeaderError):
        providers.validate_request_headers(spec)


def test_validation_bounds_count_and_accepts_valid_names_values():
    assert providers.validate_request_headers(None) == {}
    assert providers.validate_request_headers({"X-Project": "frontend", "User-Agent": "agent/1.0",
                                               "X-Empty": "", "X-Tab": "a\tb"}) == {
        "X-Project": "frontend", "User-Agent": "agent/1.0", "X-Empty": "", "X-Tab": "a\tb"}
    many = {f"X-Header-{i}": "v" for i in range(60)}
    with pytest.raises(providers.RequestHeaderError):
        providers.validate_request_headers(many)
    assert len(providers.validate_request_headers({f"X-Header-{i}": "v" for i in range(50)})) == 50
    with pytest.raises(providers.RequestHeaderError):
        providers.validate_request_headers({f"X-Header-{i}": "v" for i in range(51)})


def test_malicious_corrupted_session_id_in_header_fails_closed(tmp_path):
    srv = FakeResponses([[say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, request_headers={"X-Session": "{session_id}"})
        state = h / ".state"
        state.mkdir(exist_ok=True)
        (state / "meta.json").write_text(json.dumps({"session_id": "ok\r\nX-Evil: 1"}), encoding="utf-8")
        assert load_runtime(h).Agent(h).run() == 1
        assert srv.requests == []
        summary = str(meta(h)["finish_summary"])
        assert "X-Session" in summary and "unsupported" in summary.lower()
        assert "X-Evil" not in summary and "ok" not in summary.replace("X-Session", "")
    finally:
        srv.close()


@pytest.mark.parametrize("provider", ["openai-chat", "openai-responses", "anthropic"])
def test_command_code_mock_requires_configured_session_header(tmp_path, monkeypatch, provider):
    def respond(method, path, headers, body, index):
        header = headers.get("commandcode-session-id")
        if not header or len(header) > 256 or not header.isascii():
            return 400, {"error": {"code": "session_id_required", "message": "Missing session ID"}}
        if provider == "openai-chat":
            return 200, {"id": "c1", "model": "fake", "choices": [{"index": 0, "message": {
                "role": "assistant", "content": "ok"}, "finish_reason": "stop"}], "usage": {}}
        return 200, {"id": "r1", "status": "completed", "model": "fake", "output": [say("ok")],
                     "usage": {"input_tokens": 5, "output_tokens": 1}}

    monkeypatch.setenv("FH_CHAT_KEY", "chat-key")
    monkeypatch.setenv("FH_RESPONSES_KEY", "responses-key")
    monkeypatch.setenv("FH_ANTHROPIC_KEY", "anthropic-key")
    if provider == "anthropic":
        srv = FakeAnthropic([[text("ok")]])
        try:
            h = provider_session(tmp_path, provider, srv.url, request_headers={
                "CommandCode-Session-Id": "{session_id}"})
            assert load_runtime(h).Agent(h).run() == 0
            assert lower(srv.headers[0])["commandcode-session-id"] == canonical_sid(h)
        finally:
            srv.close()
        return
    srv = CaptureServer(respond)
    try:
        h = provider_session(tmp_path, provider, srv.url, request_headers={"CommandCode-Session-Id": "{session_id}"})
        assert load_runtime(h).Agent(h).run() == 0
        assert srv.headers[0]["commandcode-session-id"] == canonical_sid(h)
    finally:
        srv.close()


@pytest.mark.parametrize("provider", ["openai-chat", "openai-responses"])
def test_opencode_go_mock_requires_session_and_client_user_agent(tmp_path, monkeypatch, provider):
    def respond(method, path, headers, body, index):
        if "x-opencode-session" not in headers or headers.get("user-agent", "").startswith(("freehand/", "Python-")):
            return 400, {"type": "error", "error": {"type": "MissingSessionID",
                                                     "message": "Request is missing x-opencode-session"}}
        if provider == "openai-chat":
            return 200, {"id": "c1", "model": "fake", "choices": [{"index": 0, "message": {
                "role": "assistant", "content": "ok"}, "finish_reason": "stop"}], "usage": {}}
        return 200, {"id": "r1", "status": "completed", "model": "fake", "output": [say("ok")],
                     "usage": {"input_tokens": 5, "output_tokens": 1}}

    monkeypatch.setenv("FH_CHAT_KEY", "chat-key")
    monkeypatch.setenv("FH_RESPONSES_KEY", "responses-key")
    srv = CaptureServer(respond)
    try:
        h = provider_session(tmp_path, provider, srv.url, request_headers={
            "x-opencode-session": "{session_id}", "User-Agent": "freehand-acme/1.0"})
        assert load_runtime(h).Agent(h).run() == 0
        assert srv.headers[0]["x-opencode-session"] == canonical_sid(h)
        assert srv.headers[0]["user-agent"] == "freehand-acme/1.0"
    finally:
        srv.close()


def test_opencode_go_header_reaches_anthropic_path_too(tmp_path, monkeypatch):
    monkeypatch.setenv("FH_ANTHROPIC_KEY", "anthropic-key")
    srv = FakeAnthropic([[text("ok")]])
    try:
        h = provider_session(tmp_path, "anthropic", srv.url, request_headers={
            "x-opencode-session": "{session_id}", "User-Agent": "freehand-acme/1.0"})
        assert load_runtime(h).Agent(h).run() == 0
        received = lower(srv.headers[0])
        assert received["x-opencode-session"] == canonical_sid(h)
        assert received["user-agent"] == "freehand-acme/1.0"
        assert received["x-api-key"] == "anthropic-key"
    finally:
        srv.close()


def test_openrouter_attribution_and_enterprise_gateway_headers_are_generic_config(tmp_path, monkeypatch):
    monkeypatch.setenv("FH_GATEWAY_KEY", "gateway-secret-value")
    monkeypatch.setenv("FH_CHAT_KEY", "chat-key")

    def respond(method, path, headers, body, index):
        if path == "/attribution/chat/completions":
            if headers.get("http-referer") != "https://example.org/freehand" or \
                    headers.get("x-openrouter-title") != "Acme Agent":
                return 400, {"error": {"message": "attribution missing"}}
            return 200, {"id": "c1", "model": "fake", "choices": [{"index": 0, "message": {
                "role": "assistant", "content": "ok"}, "finish_reason": "stop"}], "usage": {}}
        if headers.get("x-tenant") != "acme" or headers.get("x-workspace") != "frontend" or \
                headers.get("x-api-key") != "gateway-secret-value":
            return 400, {"error": {"message": "routing header missing"}}
        return 200, {"id": "c2", "model": "fake", "choices": [{"index": 0, "message": {
            "role": "assistant", "content": "ok"}, "finish_reason": "stop"}], "usage": {}}

    srv = CaptureServer(respond)
    try:
        h = make_session(tmp_path / "attr", srv.url + "/attribution", provider="openai-chat",
                         api_key_env="FH_CHAT_KEY", request_headers={
                             "HTTP-Referer": "https://example.org/freehand",
                             "X-OpenRouter-Title": "Acme Agent",
                             "X-OpenRouter-Categories": "cli-agent"})
        assert load_runtime(h).Agent(h).run() == 0
        assert srv.headers[0]["x-openrouter-categories"] == "cli-agent"
        h2 = make_session(tmp_path / "gateway", srv.url + "/gateway", provider="openai-chat",
                          api_key_env=None, auth="none", request_headers={
                              "X-Tenant": "acme", "X-Workspace": "frontend", "X-API-Key": "${FH_GATEWAY_KEY}"})
        assert load_runtime(h2).Agent(h2).run() == 0
        assert srv.headers[1]["x-tenant"] == "acme"
        assert srv.headers[1]["x-workspace"] == "frontend"
        assert srv.headers[1]["x-api-key"] == "gateway-secret-value"
        assert "gateway-secret-value" not in (h2 / "config.json").read_text(encoding="utf-8")
    finally:
        srv.close()


def test_anthropic_model_discovery_sends_custom_headers_and_protects_its_api_key(tmp_path, monkeypatch):
    monkeypatch.setenv("FH_ANTHROPIC_KEY", "anthropic-key")

    def respond(method, path, headers, body, index):
        return 200, {"data": [{"id": "claude-test", "type": "model", "display_name": "Claude Test",
                               "created_at": "2026-01-01T00:00:00Z", "max_input_tokens": 64000}],
                     "has_more": False, "first_id": "claude-test", "last_id": "claude-test"}

    srv = CaptureServer(respond)
    try:
        cfg = {"provider": "anthropic", "api_base": srv.url, "auth": "api_key", "api_key_env": "FH_ANTHROPIC_KEY",
               "request_headers": {"X-Project": "anthropic-discovery", "X-Conversation": "{session_id}",
                                   "User-Agent": "custom-client/1.0"}}
        assert ui._fetch_models(cfg) == ["claude-test"]
        received = srv.headers[0]
        assert received["x-project"] == "anthropic-discovery"
        assert str(uuid.UUID(received["x-conversation"]))
        assert received["user-agent"] == "custom-client/1.0"
        assert received["x-api-key"] == "anthropic-key"
        bad = dict(cfg, request_headers={"x-api-key": "override"})
        with pytest.raises(providers.RequestHeaderError) as error:
            ui._fetch_models(bad)
        assert connections.discovery_error(error.value)[0] == "config"
    finally:
        srv.close()


def test_old_config_without_request_headers_and_provider_override_keep_existing_rules(tmp_path, monkeypatch):
    monkeypatch.setenv("FH_CHAT_KEY", "chat-key")
    srv = FakeChat([{"content": "ok"}])
    try:
        session.write_settings({"provider": "openai-chat", "api_base": srv.url, "api_key_env": "FH_CHAT_KEY",
                                "model": "fake", "request_headers": {"X-Project": "owned-by-chat"}})
        cfg = session.new_config(tmp_path, interactive=True)
        assert cfg["request_headers"] == {"X-Project": "owned-by-chat"}
        other = session.new_config(tmp_path, interactive=True, overrides={"provider": "openai-responses"})
        assert "request_headers" not in other
        legacy = session.new_config(tmp_path, interactive=True, settings={"provider": "openai-chat",
                                                                           "api_base": srv.url,
                                                                           "api_key_env": "FH_CHAT_KEY",
                                                                           "model": "fake"})
        assert legacy.get("request_headers") is None
        h = make_session(tmp_path, srv.url, provider="openai-chat", api_key_env="FH_CHAT_KEY")
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()


def test_gateway_routes_share_configured_request_headers_across_protocols(tmp_path):
    gw = {"api_base": "http://127.0.0.1:4000/v1", "api_key_env": "GATEWAY_KEY"}
    headers = {"X-Tenant": "acme", "X-Session": "{session_id}"}
    session.write_settings({"gateway": gw, "model": "gw-claude-opus-5-5", "request_headers": headers})
    cfg = session.new_config(tmp_path, interactive=True)
    assert cfg["provider"] == providers.ANTHROPIC
    assert cfg["api_base"] == "http://127.0.0.1:4000"
    assert cfg["request_headers"] == headers
    response_cfg = session.new_config(tmp_path, interactive=True, overrides={"model": "gw-gpt-6-astra"})
    assert response_cfg["provider"] == providers.RESPONSES
    assert response_cfg["request_headers"] == headers


def test_fork_keeps_the_copied_conversation_id_for_custom_session_headers(tmp_path, monkeypatch):
    monkeypatch.setenv("FH_RESPONSES_KEY", "responses-key")
    srv = FakeResponses([[say("ok")], [say("branch")]])
    try:
        session.save_setting("provider", "openai-responses")
        session.save_setting("api_base", srv.url)
        session.save_setting("api_key_env", "FH_RESPONSES_KEY")
        session.save_setting("request_headers", {"X-Conversation": "{session_id}", "X-Project": "fork"})
        d = session.create(tmp_path, interactive=True)
        assert load_runtime(d).Agent(d).run() == 0
        sid = canonical_sid(d)
        branch = session.fork(d)
        assert meta(branch)["session_id"] == meta(d)["session_id"]
        assert load_runtime(branch).Agent(branch).run() == 0
        assert lower(srv.headers[0])["x-conversation"] == sid
        assert lower(srv.headers[1])["x-conversation"] == sid
        assert all(lower(hd)["x-project"] == "fork" for hd in srv.headers)
    finally:
        srv.close()


def test_model_cache_keys_include_request_headers():
    base = {"provider": "openai-chat", "api_base": "https://gateway.example/v1", "auth": "none"}
    plain = ui.models_key(base)
    custom = ui.models_key({**base, "request_headers": {"X-Project": "frontend"}})
    other = ui.models_key({**base, "request_headers": {"X-Project": "backend"}})
    assert plain != custom and custom != other
    assert ui.models_scope(base) != ui.models_scope({**base, "request_headers": {"X-Project": "frontend"}})


def test_cli_check_passes_request_headers_to_discovery_and_run_config(monkeypatch, capsys):
    from types import SimpleNamespace

    session.write_settings({"provider": "openai-responses", "api_base": "http://127.0.0.1:1", "model": "fake",
                            "auth": "none", "request_headers": {"X-Project": "check",
                                                                "X-Conversation": "{session_id}"}})
    asked = []
    monkeypatch.setattr(session, "refresh_models",
                        lambda token, base, provider=providers.RESPONSES, **kw: asked.append(
                            (token, base, provider, kw.get("headers"))) or [{"slug": "fake"}])
    run_configs = []

    class FakeAgent:
        user_agent = "freehand/test"

        def __init__(self, folder):
            self.folder = folder
            self.log_to_stderr = True
            self.stream_listener = None
            run_configs.append(json.loads((folder / "config.json").read_text(encoding="utf-8")))

        def run(self):
            state = self.folder / ".state"
            state.mkdir(exist_ok=True)
            (state / "meta.json").write_text(json.dumps({
                "status": "done", "model_calls": 2, "finish_summary": "ok", "input_tokens": 10,
                "cached_tokens": 1, "output_tokens": 2}), encoding="utf-8")
            (self.folder / "transcript.json").write_text(json.dumps({"items": [
                {"type": "function_call_output", "output": "freehand-check ok"}]}), encoding="utf-8")
            self.stream_listener("response.completed", {})
            self.stream_listener("response.output_item.done", {})
            return 0

    monkeypatch.setattr(cli.runtime, "Agent", FakeAgent)
    args = SimpleNamespace(service=None, model=None, session_model=None, provider=None, api_base=None,
                           api_key_env=None, effort="low")
    assert cli.cmd_check(args) == 0
    assert asked and asked[0][3] == {"X-Project": "check", "X-Conversation": asked[0][3]["X-Conversation"]}
    assert str(uuid.UUID(asked[0][3]["X-Conversation"]))
    assert run_configs and run_configs[0]["request_headers"] == {
        "X-Project": "check", "X-Conversation": "{session_id}"}
    assert "All checks passed." in capsys.readouterr().out
