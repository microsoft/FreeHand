"""A call that carries a credential never follows a redirect: urllib keeps Authorization across origins, and httpx
keeps x-api-key. Dummy credentials and two local servers; nothing leaves the machine."""
from __future__ import annotations

import http.server
import threading

import pytest

from freehand.runtime import auth, providers


@pytest.fixture
def servers():
    """(api url, what the other origin received): the API answers every request with a redirect to the other one."""
    got, started = [], []

    class Other(http.server.BaseHTTPRequestHandler):
        def respond(self):
            got.append({k.lower(): v for k, v in self.headers.items()})
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}")
        do_GET = do_POST = respond

        def log_message(self, *args):
            pass

    other = http.server.HTTPServer(("127.0.0.1", 0), Other)

    class Api(Other):
        code = 302

        def respond(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.send_response(self.code)
            self.send_header("Location", f"http://127.0.0.1:{other.server_port}/elsewhere")
            self.end_headers()
        do_GET = do_POST = respond

    api = http.server.HTTPServer(("127.0.0.1", 0), Api)
    for srv in (other, api):
        started.append(srv)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{api.server_port}", got
    for srv in started:
        srv.shutdown()


def test_model_list_does_not_follow_a_redirect(servers):
    url, got = servers
    with pytest.raises(Exception) as err:
        auth.get_json(url + "/models", "dummy-token")
    assert getattr(err.value, "code", None) == 302 and got == []


def test_a_form_post_does_not_follow_a_redirect(servers):
    url, got = servers
    with pytest.raises(Exception) as err:
        auth.post_form(url, {"token": "dummy-token"})
    assert getattr(err.value, "code", None) == 302 and got == []


@pytest.mark.parametrize("bearer", [False, True])
def test_the_anthropic_client_does_not_follow_a_redirect(servers, bearer):
    url, got = servers
    with providers.anthropic_client("dummy-key", url, bearer=bearer) as client:
        with pytest.raises(Exception):
            client.messages.create(model="m", max_tokens=1, messages=[{"role": "user", "content": "hi"}])
    assert got == []
