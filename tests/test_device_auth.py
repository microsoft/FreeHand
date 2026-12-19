"""Exercise device login, Responses requests and logout against a local Codex stand-in."""
from __future__ import annotations

import io
import json
import stat
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlsplit

import pytest

from fakes import SERVER_POLL_INTERVAL, fake_jwt, say, send_json, send_sse, signed_in_store, stream_events
from freehand import cli, connections, server, session, ui
from freehand.runtime import auth, providers
from freehand.runtime.agent import Agent


def access_token(number):
    return fake_jwt({"exp": time.time() + 3600, "jti": str(number),
                     auth.CODEX_CLAIMS: {"chatgpt_account_id": "fixture-workspace"}})


@pytest.fixture()
def codex(monkeypatch, request):
    failure = getattr(request, "param", None)
    requests = []
    tokens = [access_token(n) for n in range(2)]
    pending = True
    rejected = False

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def redirect(self):
            self.send_response(302)
            self.send_header("Location", "/unexpected")
            self.end_headers()

        def do_GET(self):
            requests.append((self.path, None, dict(self.headers)))
            if urlsplit(self.path).path == "/codex/models":
                if failure == "redirect":
                    return self.redirect()
                models = [{"slug": "test-model", "display_name": "Test Model"}]
                version = dict(parse_qsl(urlsplit(self.path).query)).get("client_version", "0")
                if tuple(map(int, version.split("."))) >= (0, 177, 1):
                    models.append({"slug": "gpt-6.3-astra", "visibility": "list"})
                send_json(self, 200, {"models": models})
            else:
                send_json(self, 404, {})

        def do_POST(self):
            nonlocal pending, rejected
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            payload = json.loads(raw) if self.headers["Content-Type"] == "application/json" else dict(
                parse_qsl(raw.decode()))
            requests.append((self.path, payload, dict(self.headers)))
            if failure == "redirect":
                return self.redirect()
            if self.path == "/api/accounts/deviceauth/usercode":
                send_json(self, 200, {"device_auth_id": "fixture-handle", "user_code": "TEST-1234", "interval": "1"})
            elif self.path == "/api/accounts/deviceauth/token":
                if pending:
                    pending = False
                    send_json(self, 403, {})
                else:
                    send_json(self, 200, {"authorization_code": "fixture-grant", "code_verifier": "fixture-verifier"})
            elif self.path == "/oauth/token":
                rotate = payload["grant_type"] == "refresh_token"
                response = {"access_token": tokens[rotate], "refresh_token": f"fixture-refresh-{int(rotate)}"}
                if not rotate:
                    response["id_token"] = fake_jwt({"iss": auth.CODEX_ISSUER, "aud": auth.CODEX_CLIENT_ID,
                                                    "sub": "device-user", "exp": time.time() + 3600})
                send_json(self, 200, response)
            elif self.path == "/oauth/revoke":
                if failure == "truncated":
                    self.send_response(200)
                    self.send_header("Content-Length", "10")
                    self.end_headers()
                    return
                send_json(self, 200, {})
            elif self.path == "/codex/responses":
                if not rejected:
                    rejected = True
                    send_json(self, 401, {"error": {"code": "invalid_token"}})
                else:
                    response = {"id": "fixture-response", "status": "completed", "model": "test-model",
                                "output": [say("device session worked")], "usage": {}}
                    send_sse(self, stream_events(response))
            else:
                send_json(self, 404, {})

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        monkeypatch.setattr(auth, "CODEX_ISSUER", base)
        monkeypatch.setattr(auth, "CODEX_API_BASE", base + "/codex")
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": SERVER_POLL_INTERVAL},
                                  daemon=True)
        thread.start()
        try:
            yield requests, tokens
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize("service", [["chatgpt"], []], ids=["explicit", "shorthand"])
def test_device_login_drives_a_new_session_and_leaves_browser_credentials_separate(
        codex, isolated_home, tmp_path, monkeypatch, capsys, service):
    requests, tokens = codex
    signed_in_store(isolated_home)
    store = auth.Store()
    browser = store.active()
    monkeypatch.chdir(tmp_path)
    assert cli.main(["login", *service, "--device-auth"]) == 0
    assert store.active() == browser and store.has_login(device_auth=True)
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert cli.main(["status"]) == 0
    printed = capsys.readouterr().out
    assert "TEST-1234" in printed.splitlines() and "fixture-handle" not in printed and tokens[0] not in printed
    assert printed.count("TEST-1234") == 1 and "HTTP 403" not in printed
    assert printed.index("Waiting for OpenAI") < printed.index("Signed in with ChatGPT")
    assert "ChatGPT device sign-in: device-user" in printed
    path = "/api/accounts/deviceauth"
    assert requests[0][:2] == (path + "/usercode", {"client_id": auth.CODEX_CLIENT_ID})
    assert [r[:2] for r in requests[1:3]] == [(path + "/token", {"device_auth_id": "fixture-handle",
                                                              "user_code": "TEST-1234"})] * 2
    assert requests[3][:2] == ("/oauth/token", {"grant_type": "authorization_code", "client_id": auth.CODEX_CLIENT_ID,
                                               "code": "fixture-grant", "code_verifier": "fixture-verifier",
                                               "redirect_uri": auth.CODEX_ISSUER + "/deviceauth/callback"})

    cfg = session.new_config(tmp_path, interactive=False)
    assert session.credentials_problem(cfg) is None
    assert ui.list_models(cfg) == ["test-model", "gpt-6.3-astra"]
    assert cli.main(["models"]) == 0
    assert "gpt-6.3-astra" in capsys.readouterr().out.splitlines()
    queries = [r for r in requests if r[0].startswith("/codex/models?")]
    assert len(queries) == 2 and all(r[2]["Chatgpt-Account-Id"] == "fixture-workspace" for r in queries)
    assert cli.main(["--model", "test-model", "-p", "test device sign-in"]) == 0
    calls = [r for r in requests if r[0] == "/codex/responses"]
    assert [r[2]["Authorization"] for r in calls] == ["Bearer " + token for token in tokens]
    assert all(r[2]["Chatgpt-Account-Id"] == "fixture-workspace" and r[1]["stream"] for r in calls)
    refresh = requests[-2]
    assert refresh[:2] == ("/oauth/token", {"client_id": auth.CODEX_CLIENT_ID, "grant_type": "refresh_token",
                                           "refresh_token": "fixture-refresh-0"})
    assert refresh[2]["Content-Type"] == "application/json"

    agent = Agent(tmp_path / "other")
    agent.cfg.update(api_base="https://example.invalid/v1", api_key_env=None)
    assert not providers.codex_signs(agent.cfg) and agent.credentials() == (None, "none")
    assert cli.main(["logout", *service, "--device-auth"]) == 0
    assert requests[-1][:2] == ("/oauth/revoke", {"client_id": auth.CODEX_CLIENT_ID, "token_type_hint": "refresh_token",
                                                "token": "fixture-refresh-1"})
    assert store.active() == browser and store.active(device_auth=True) is None
    assert auth.CODEX_LOGIN in session.credentials_problem(cfg)


def test_device_errors_leave_saved_credentials_untouched(isolated_home, monkeypatch):
    signed_in_store(isolated_home)
    store = auth.Store()
    before = store.load()

    def exchange(path, *args, **kwargs):
        if path.endswith("/usercode"):
            return {"device_auth_id": "private-handle", "user_code": "TEST-1234", "interval": 5}
        raise HTTPError("", 401, "private-handle", {}, io.BytesIO(b"private-handle"))

    monkeypatch.setattr(auth, "_codex_post", exchange)
    with pytest.raises(auth.AuthError, match="HTTP 401") as failure:
        auth.login_device(store, notify=lambda _: None)
    assert "private-handle" not in str(failure.value) and store.load() == before
    with pytest.raises(auth.AuthError, match="timed out"):
        auth.login_device(store, notify=lambda _: None, timeout=0)
    assert store.load() == before


@pytest.fixture()
def device_store(isolated_home):
    signed_in_store(isolated_home)
    store = auth.Store()
    data = store.load()
    data["codex"] = {**store.active(), "subject": "device-user", "email": None, "client_id": auth.CODEX_CLIENT_ID,
                     "access_token": access_token(1), "workspace": "fixture-workspace"}
    store.save(data)
    return store


def test_device_profile_survives_edits_and_switching_between_auth_modes(device_store, tmp_path):
    base = {"api_base": auth.CODEX_API_BASE}
    session.set_default_provider(providers.RESPONSES, {**base, "auth": "api_key"})
    key_id = session.read_settings()["active_connection"]
    session.set_default_provider(providers.RESPONSES, base)
    settings = session.read_settings()
    cid = settings["active_connection"]
    assert cid != key_id
    config = settings["connections"][cid]["config"]
    result = connections.mutate({"id": cid, "name": "Renamed", "config": {**config, "model": "test-model"}})
    assert not result["check_required"]
    cfg = session.new_config(tmp_path, interactive=True)
    assert providers.codex_signs(cfg) and not cfg["api_key_env"]
    assert connections.credential(cfg)["source"] == "sign-in"
    assert session.credentials_problem(cfg) is None
    session.set_default_provider(providers.RESPONSES)
    assert not providers.codex_signs(session.read_settings())
    assert providers.codex_signs(connections.picker_config(cid, tmp_path))
    session.set_default_provider(providers.RESPONSES, base)
    assert session.read_settings()["model"] == "test-model"


def test_device_status_and_logout_distinguish_accounts(device_store, tmp_path, codex):
    app = object.__new__(ui.Interactive)
    app.agent = Agent(tmp_path / "agent")
    app.agent.cfg.update(api_base=auth.CODEX_API_BASE, api_key_env=None)
    app.agent.meta["auth"] = "chatgpt"
    assert [c for c in app.credentials() if "(in use)" in c] == ["ChatGPT device sign-in (device-user) (in use)"]
    assert "device sign-in" in ui.plan_text(app.agent)
    assert ui.service_text(app.agent.cfg) == "ChatGPT plan"
    hub = server.Hub(tmp_path)
    assert hub.current_service(app.agent.cfg) == "chatgpt-device"
    assert next(row for row in hub.credentials() if row["id"] == "chatgpt-device")["detail"] == "device-user"
    app.agent.cfg.update(api_base=auth.RESOURCE)
    assert [c for c in app.credentials() if "(in use)" in c] == ["ChatGPT sign-in (dev@example.com) (in use)"]
    app.agent.cfg.update(api_base=auth.CODEX_API_BASE)
    app.select = lambda title, rows, **kw: rows.index(("ChatGPT device sign-in", "device-user"))
    app.wait = lambda label, work: (True, work())
    messages = []
    app.say = lambda text, *args: messages.append(text)
    app.logout()
    assert device_store.has_login() and not device_store.has_login(device_auth=True)
    assert auth.CODEX_LOGIN in messages[-1] and auth.CODEX_LOGIN in ui.plan_text(app.agent)
    assert codex[0][-1][0] == "/oauth/revoke"


@pytest.mark.parametrize("codex", ["truncated"], indirect=True)
def test_device_only_logout_explains_which_sign_in_remains_and_clears_it_on_truncation(device_store, codex, capsys):
    device_store.save({"codex": device_store.active(device_auth=True)})
    assert cli.main(["status"]) == 0
    status = capsys.readouterr().out
    assert "ChatGPT device sign-in: device-user" in status and "No API keys" in status
    assert cli.main(["logout"]) == 0
    assert "freehand logout --device-auth" in capsys.readouterr().out
    assert not codex[0] and device_store.has_login(device_auth=True)
    assert cli.main(["logout", "--device-auth"]) == 0
    assert "did not confirm revocation" in capsys.readouterr().out
    assert device_store.active(device_auth=True) is None
    assert cli.main(["logout", "--device-auth"]) == 0
    assert len(codex[0]) == 1


def test_web_switch_and_sign_out_leave_browser_signed_in(device_store, codex, tmp_path):
    hub = server.Hub(tmp_path)
    hub.use_service("chatgpt-device")
    assert hub.ready(session.read_settings())
    hub.sign_out("chatgpt-device")
    assert not hub.ready(session.read_settings()) and device_store.has_login()
    hub.use_service("chatgpt")
    assert hub.ready(session.read_settings()) and not providers.codex_signs(session.read_settings())
    assert codex[0][-1][0] == "/oauth/revoke"


@pytest.mark.parametrize("codex", ["redirect"], indirect=True)
def test_device_requests_never_follow_redirects(codex, device_store, tmp_path, monkeypatch):
    requests, tokens = codex
    with pytest.raises(auth.AuthError, match="302"):
        auth.login_device(device_store)
    with pytest.raises(HTTPError, match="302"):
        auth.list_models(tokens[0], auth.CODEX_API_BASE)
    monkeypatch.chdir(tmp_path)
    session.set_default_provider(providers.RESPONSES, {"api_base": auth.CODEX_API_BASE})
    assert cli.main(["-p", "test redirect"]) != 0
    assert [urlsplit(r[0]).path for r in requests] == ["/api/accounts/deviceauth/usercode", "/codex/models",
                                                      "/codex/responses"]


def test_device_credentials_are_not_used_for_overrides(device_store, tmp_path, monkeypatch):
    agent = Agent(tmp_path / "agent")
    agent.cfg.update(api_base=auth.CODEX_API_BASE, api_key_env=None)
    assert agent.credentials()[1] == "chatgpt"
    for override in ({"gateway": {"api_base": auth.CODEX_API_BASE}}, {"auth": "none"}, {"auth": "api_key"},
                     {"api_base": auth.CODEX_API_BASE + "/other"}, {"provider": providers.CHAT}):
        with monkeypatch.context() as m:
            for key, value in override.items():
                m.setitem(agent.cfg, key, value)
            assert agent.credentials()[1] == "none"
    agent.cfg.update(api_key_env="FIXTURE_KEY")
    monkeypatch.setenv("FIXTURE_KEY", "fixture-only")
    assert agent.credentials()[1] == "api_key"


def test_device_refresh_rejects_workspace_change_and_clears_only_invalid_grant(device_store, monkeypatch):
    before = device_store.load()
    other = fake_jwt({"exp": time.time() + 3600, auth.CODEX_CLAIMS: {"chatgpt_account_id": "other"}})
    monkeypatch.setattr(auth, "_codex_post", lambda *a, **kw: {"access_token": other})
    with pytest.raises(auth.NeedLogin, match="workspace"):
        device_store.access_token(True, device_auth=True)
    assert device_store.load() == before

    def invalid(*a, **kw):
        raise HTTPError("", 401, "", {}, io.BytesIO(b'{"error":{"code":"refresh_token_reused"}}'))

    monkeypatch.setattr(auth, "_codex_post", invalid)
    with pytest.raises(auth.NeedLogin, match=auth.CODEX_LOGIN):
        device_store.access_token(True, device_auth=True)
    assert not device_store.has_login(device_auth=True) and device_store.has_login()


def test_cancelled_device_login_preserves_account_and_default(device_store, monkeypatch, capsys):
    before = device_store.load()

    def cancel(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(auth, "_codex_post", cancel)
    assert cli.main(["login", "--device-auth"]) == 1
    assert "cancelled" in capsys.readouterr().err
    assert device_store.load() == before and not session.load_settings()


@pytest.mark.parametrize("claim,wrong", [("iss", "https://example.invalid"), ("aud", "another-client"), ("exp", 0)])
def test_unexpected_device_identity_never_replaces_a_saved_account(device_store, monkeypatch, claim, wrong):
    before = device_store.load()
    claims = {"iss": auth.CODEX_ISSUER, "aud": auth.CODEX_CLIENT_ID, "sub": "unexpected", "exp": time.time() + 3600}
    claims[claim] = wrong
    replies = iter([{"device_auth_id": "fixture-handle", "user_code": "TEST-1234"},
                    {"authorization_code": "fixture-grant", "code_verifier": "fixture-verifier"},
                    {"id_token": fake_jwt(claims), "access_token": access_token(2), "refresh_token": "fixture-only"}])
    monkeypatch.setattr(auth, "_codex_post", lambda *a, **kw: next(replies))
    with pytest.raises(auth.AuthError, match="ID token"):
        auth.login_device(device_store, notify=lambda _: None)
    assert device_store.load() == before


@pytest.mark.parametrize("command", ["login", "logout"])
def test_device_help_names_chatgpt(command, capsys):
    with pytest.raises(SystemExit) as done:
        cli.main([command, "--help"])
    assert done.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    assert "--device-auth ChatGPT only:" in help_text
    if command == "login":
        assert "local browser callback" in help_text and "Codex backend" in help_text


@pytest.mark.parametrize("command", ["login", "logout"])
@pytest.mark.parametrize("options", [["openai"], ["anthropic"], ["copilot"], ["--key-env", "CUSTOM_KEY"]])
def test_invalid_device_options_fail_before_authentication(command, options, device_store, monkeypatch, capsys):
    before = device_store.load()

    def unexpected(*args, **kwargs):
        pytest.fail("Invalid options must not start device authentication or revocation")

    monkeypatch.setattr(auth, "login_device", unexpected)
    monkeypatch.setattr(auth, "logout_device", unexpected)
    assert cli.main([command, "--device-auth", *options]) == 2
    error = capsys.readouterr().err
    reason = "cannot be combined with --key-env" if "--key-env" in options else "supported only for ChatGPT"
    assert reason in error and f"Usage: freehand {command} chatgpt --device-auth" in error
    assert device_store.load() == before and not session.load_settings()


@pytest.mark.parametrize("stage,reason,expected", [
    ("request", "unsupported_country_region_territory", "unsupported country"),
    ("poll", "unsupported_country_region_territory", "unsupported country"),
    ("poll", "html", "HTML page"),
    ("poll", "access_denied", "access denied"),
    ("poll", "expired_token", "expired"),
    ("exchange", "unsupported_country_region_territory", "unsupported country"),
    ("exchange", "html", "HTML page"),
    ("exchange", "invalid_grant", "new code"),
    ("exchange", "unauthorized_client", "OAuth client"),
    ("exchange", "access_denied", "access denied"),
    ("exchange", "fixture-private", "exchange failed (HTTP 403)"),
])
def test_device_rejections_are_redacted_and_never_replayed(
        device_store, monkeypatch, capsys, stage, reason, expected):
    before = device_store.load()
    steps = {"request": "/api/accounts/deviceauth/usercode", "poll": "/api/accounts/deviceauth/token",
             "exchange": "/oauth/token"}
    calls = []

    def post(path, *args, **kwargs):
        assert path not in calls
        calls.append(path)
        if path == steps[stage]:
            kind = "text/html" if reason == "html" else "application/json"
            body = json.dumps({"error": {"code": reason, "message": "fixture-private"}}).encode()
            if reason == "html":
                body = b"<html>fixture-private</html>"
            raise HTTPError("", 403, "fixture-private", {"Content-Type": kind}, io.BytesIO(body))
        if path == steps["request"]:
            return {"device_auth_id": "fixture-private", "user_code": "TEST-1234"}
        return {"authorization_code": "fixture-private", "code_verifier": "fixture-private"}

    monkeypatch.setattr(auth, "_codex_post", post)
    assert cli.main(["login", "chatgpt", "--device-auth"]) == 1
    out, err = capsys.readouterr()
    assert "HTTP 403" in err and expected in err and "fixture-private" not in out + err
    assert calls[-1] == steps[stage] and device_store.load() == before and not session.load_settings()
