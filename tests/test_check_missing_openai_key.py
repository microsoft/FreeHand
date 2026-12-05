"""A Responses connection without a usable key reports it, instead of answering "no models" (issue #44)."""
from __future__ import annotations

import http.server
import json
import threading

from freehand import session
from freehand.runtime import auth
import test_connections as conn
import test_workbench as wb

client = wb.client


class Fake:
    """A local HTTP server that records every request it is asked."""

    def __init__(self):
        self.seen = []
        lock = threading.Lock()
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def serve(self):
                with lock:
                    fake.seen.append((self.command, self.path))
                raw = json.dumps({"error": {"message": "fixture-private"}}).encode()
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = serve

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def test_missing_key_on_the_official_address_is_reported_with_login_advice(client, monkeypatch):
    calls = []
    monkeypatch.setattr(auth, "get_json", lambda *a, **k: calls.append(a) or {"data": []})
    cid = conn.add(client, config={"provider": "openai-responses", "auth": "api_key",
                                   "api_key_env": "OPENAI_API_KEY"})
    status, result = wb.post(client, "connection-models", id=cid)
    assert status == 502 and result["code"] == "discovery_credentials"
    assert "freehand login openai" in result["error"] and "OPENAI_API_KEY" in result["error"]
    assert calls == [], "the check must not ask the service when the key is missing"


def test_missing_key_on_another_responses_address_names_settings_not_login(client):
    srv = Fake()
    try:
        cid = conn.add(client, config={"provider": "openai-responses", "api_base": srv.url + "/v1",
                                       "auth": "api_key", "api_key_env": "OPENAI_API_KEY"})
        status, result = wb.post(client, "connection-models", id=cid)
        assert status == 502 and result["code"] == "discovery_credentials"
        assert "Settings → Models" in result["error"] and "OPENAI_API_KEY" in result["error"]
        assert "freehand login openai" not in result["error"], "a third-party address gets no OpenAI login advice"
        assert srv.seen == [], "Freehand's own guidance: nothing was asked of the service"
    finally:
        srv.close()


def test_the_composer_route_reports_the_same(client):
    session.write_settings({"provider": "openai-responses", "auth": "api_key"})
    status, result = client.request("/api/models")
    assert status == 502 and result["code"] == "discovery_credentials"
    assert "freehand login openai" in result["error"] and "OPENAI_API_KEY" in result["error"]


def test_a_saved_key_lists_models_as_before(client, monkeypatch):
    calls = []

    def get_json(url, token=None, timeout=None):
        calls.append((url, token, timeout))
        return {"data": [{"id": "fixture-model"}]}

    monkeypatch.setattr(auth, "get_json", get_json)
    cid = conn.add(client, config={"provider": "openai-responses", "auth": "api_key",
                                   "api_key_env": "OPENAI_API_KEY"}, key="fixture-only")
    status, result = wb.post(client, "connection-models", id=cid)
    assert status == 200 and result["models"] == ["fixture-model"]
    assert calls == [("https://api.openai.com/v1/models", "fixture-only", 5)]


def test_openai_chat_without_a_key_still_asks_the_service(client, monkeypatch):
    calls = []

    def get_json(url, token=None, timeout=None):
        calls.append((url, token))
        return {"data": [{"id": "fixture-model"}]}

    monkeypatch.setattr(auth, "get_json", get_json)
    cid = conn.add(client, config={"provider": "openai-chat", "api_base": "https://fixture.example/v1",
                                   "auth": "api_key"})
    status, result = wb.post(client, "connection-models", id=cid)
    assert status == 200 and result["models"] == ["fixture-model"] and calls


def test_auth_none_still_asks_the_service(client, monkeypatch):
    calls = []

    def get_json(url, token=None, timeout=None):
        calls.append((url, token))
        return {"data": [{"id": "fixture-model"}]}

    monkeypatch.setattr(auth, "get_json", get_json)
    cid = conn.add(client, config={"provider": "openai-responses", "api_base": "https://fixture.example/v1",
                                   "auth": "none"})
    status, result = wb.post(client, "connection-models", id=cid)
    assert status == 200 and result["models"] == ["fixture-model"] and calls
