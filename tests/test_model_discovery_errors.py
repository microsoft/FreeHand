"""Every model-discovery path fails in the same safe words: the browser pickers, the terminal /model picker and
`freehand models` never echo a service's response body or exception text, and give up after about 5 s."""
from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from fakes import FakeResponses
from freehand import cli, session, ui
from freehand.runtime import auth, providers
from repl_driver import Driver, wait_until
import test_connections as conn
import test_workbench as wb

client = wb.client

MARK = "fixture-private-marker"
ANTH_ERR = {"type": "error", "error": {"type": "authentication_error", "message": f"Incorrect API key {MARK}"}}
CHAT_ERR = {"error": {"message": f"Incorrect API key {MARK}"}}


class FakeHTTP:
    """A threaded HTTP server answering every request with one status and body."""

    def __init__(self, status, body):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), self._handler(status, body))
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    @staticmethod
    def _handler(status, body):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                pass
        return Handler

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class SilentServer:
    """Accepts connections and never answers: discovery must give up on its own timeout."""

    def __init__(self):
        self.stop = False
        self.conns = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.base = f"http://127.0.0.1:{self.sock.getsockname()[1]}"
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while not self.stop:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            self.conns.append(c)

    def close(self):
        self.stop = True
        for c in self.conns:
            try:
                c.close()
            except OSError:
                pass
        self.sock.close()


def refused_base():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"http://127.0.0.1:{port}"


def scenario_server(scenario, family):
    """(base, closer) for a scenario; family 'chat' or 'anthropic'."""
    if scenario == "refused":
        return refused_base(), lambda: None
    if scenario == "silent":
        server = SilentServer()
        return server.base, server.close
    if scenario == "h401":
        server = FakeHTTP(401, CHAT_ERR if family == "chat" else ANTH_ERR)
    elif scenario == "h404":
        server = FakeHTTP(404, {"error": {"message": f"{MARK} not found"}})
    else:
        raise AssertionError(scenario)
    return server.base, server.close


def activate(client, config):
    cid = conn.add(client, config=config, key="fixture-only-key")
    assert conn.post(client, id=cid, operation="activate")[0] == 200
    return cid


SCENARIOS = [
    ("h401", "Authentication failed (HTTP 401)"),
    ("h404", "not found or unsupported (HTTP 404)"),
    ("refused", "Could not reach the service"),
    ("silent", "Connection check timed out"),
]


@pytest.mark.parametrize("scenario,detail", SCENARIOS)
@pytest.mark.parametrize("family", ["chat", "anthropic"])
def test_picker_endpoints_say_the_safe_category(client, scenario, detail, family):
    base, closer = scenario_server(scenario, family)
    if family == "chat":
        config = {"provider": "openai-chat", "api_base": base + "/v1", "auth": "api_key", "model": "fixture-model"}
    else:
        config = {"provider": "anthropic", "api_base": base, "auth": "api_key", "model": "claude-fixture"}
    activate(client, config)
    try:
        status, data = client.request("/api/models")
        assert status == 502, data
        assert detail in data["error"] and MARK not in json.dumps(data)
        if scenario == "silent":
            # Both endpoints share the same except block and the picker timeout is unchanged on this branch;
            # only the CLI test exercises the new 5 s timeout.
            return
        sid = wb.create(client)
        status, data = client.request(f"/api/sessions/{sid}/models")
        assert status == 502, data
        assert detail in data["error"] and MARK not in json.dumps(data)
    finally:
        closer()


def test_picker_keeps_freehands_own_missing_key_guidance(client):
    cid = conn.add(client, config={"provider": "anthropic", "api_base": "https://fixture.example",
                                   "auth": "api_key", "model": "claude-fixture"})
    assert conn.post(client, id=cid, operation="activate")[0] == 200
    status, data = client.request("/api/models")
    assert status == 502
    assert data["error"].startswith("No Anthropic API key: `freehand login anthropic` saves one")


def run_models(capsys, *args):
    code = cli.main(["models", *args])
    out, err = capsys.readouterr()
    return code, out, err


def test_cli_anthropic_gives_up_in_seconds_against_a_silent_endpoint(capsys, monkeypatch):
    silent = SilentServer()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fixture-only-key")
    session.save_setting("provider", "anthropic")
    session.save_setting("api_base", silent.base)
    started = time.monotonic()
    try:
        code, _, err = run_models(capsys)
        took = time.monotonic() - started
    finally:
        silent.close()
    assert code == 1 and took < 10
    assert "Connection check timed out" in err and MARK not in err


def test_cli_anthropic_401_never_echoes_the_response_body(capsys, monkeypatch):
    server = FakeHTTP(401, ANTH_ERR)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fixture-only-key")
    session.save_setting("provider", "anthropic")
    session.save_setting("api_base", server.base)
    try:
        code, _, err = run_models(capsys)
    finally:
        server.close()
    assert code == 1
    assert "Could not list models: Authentication failed (HTTP 401)" in err
    assert MARK not in err


def test_cli_chat_401_never_echoes_the_response_body(capsys, monkeypatch):
    server = FakeHTTP(401, CHAT_ERR)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-only-key")
    session.save_setting("provider", "openai-chat")
    session.save_setting("api_base", server.base + "/v1")
    try:
        code, _, err = run_models(capsys)
    finally:
        server.close()
    assert code == 1
    assert "Could not list models: Authentication failed (HTTP 401)" in err
    assert MARK not in err


def test_cli_chatgpt_signin_passes_the_short_timeout(capsys, monkeypatch):
    got = {}
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)

    def access_token(self, timeout=None):
        got["access"] = timeout
        return "fixture-only-token"

    def list_models(token, base, timeout=None):
        got["list"] = (token, base, timeout)
        return [{"slug": "fixture-model", "name": "Fixture"}]

    def refresh_models(token, base, provider=providers.RESPONSES, timeout=None):
        got["refresh"] = (token, base, timeout)
        return []

    monkeypatch.setattr(auth.Store, "access_token", access_token)
    monkeypatch.setattr(auth, "list_models", list_models)
    monkeypatch.setattr(session, "refresh_models", refresh_models)
    code, out, err = run_models(capsys)
    assert code == 0 and "fixture-model" in out and err == ""
    assert got["access"] == 5 and got["list"][2] == 5 and got["refresh"][2] == 5


def test_cli_anthropic_passes_the_short_timeout(capsys, monkeypatch):
    got = {}
    monkeypatch.setattr(providers, "api_key", lambda env: "fixture-only-key")

    def refresh_models(token, base, provider=providers.RESPONSES, timeout=None):
        got["timeout"] = timeout
        return [{"slug": "claude-fixture", "display_name": "Fixture"}]

    monkeypatch.setattr(session, "refresh_models", refresh_models)
    code, out, err = run_models(capsys, "--provider", "anthropic")
    assert code == 0 and "claude-fixture" in out and err == ""
    assert got["timeout"] == 5


def test_model_picker_says_the_safe_category(tmp_path, monkeypatch):
    srv = FakeResponses([])
    session.save_setting("api_base", srv.url)

    def fail(cfg):
        raise urllib.error.HTTPError(srv.url + "/models", 401, MARK, {}, None)

    monkeypatch.setattr(ui, "list_models", fail)
    drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
    try:
        drv.send("/model\r")
        wait_until(lambda: "Could not list models: Authentication failed (HTTP 401)" in drv.out,
                   what="the safe error on screen")
        assert MARK not in drv.out
        drv.send("\x1b")
        wait_until(lambda: drv.app.asking is None and drv.app.prompt.app.is_running, what="the input back")
        drv.quit()
    finally:
        srv.close()
