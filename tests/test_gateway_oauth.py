"""A gateway's own sign-in (auth "oauth"): the OAuth device flow (RFC 8628) against endpoints the gateway names at
its own origin (RFC 8414), tokens kept in auth.json under that origin, and the access token sent back to it, and
only to it, as a Bearer. Anthropic's Claude apps gateway is one; this fake stands in for it."""
from __future__ import annotations

import json
import stat
import time
import urllib.parse

import pytest

from fake_providers import FakeAnthropic, text, tool_use
from fakes import fake_jwt, load_runtime, make_session, meta, send_json
from freehand import cli, connections, session, ui
from freehand.runtime import auth, providers
from freehand.workbench import WorkbenchError


class FakeGateway(FakeAnthropic):
    """The Messages API of FakeAnthropic, plus the gateway's discovery document, device authorization, token
    endpoint (device grant and refresh) and model list, all at the one origin."""

    def __init__(self, script=(), pending=1):
        super().__init__(script)
        self.pending = pending                # polls answered authorization_pending before the person approves
        self.deny = None                      # an error code to end the device flow with instead
        self.refresh_status = None            # e.g. 400 to end the sign-in on the next refresh
        self.rotate = True                    # whether a refresh hands out a new refresh token
        self.discovery = None                 # a discovery document to serve instead of the gateway's own
        self.device: dict = {}                # fields that replace those of the device authorization response
        self.expires_in = 3600                # what a token response says about its lifetime
        self.forms: list[tuple[str, dict]] = []
        self.model_headers: list[dict] = []
        self.issued = 0
        base, gw = self.httpd.RequestHandlerClass, self

        class Handler(base):
            def do_GET(self):
                if self.path == "/.well-known/oauth-authorization-server":
                    send_json(self, 200, gw.discovery or {
                        "issuer": gw.url, "device_authorization_endpoint": gw.url + "/oauth/device_authorization",
                        "token_endpoint": gw.url + "/oauth/token",
                        "grant_types_supported": [auth.DEVICE_GRANT, "refresh_token"]})
                elif self.path.startswith("/v1/models"):
                    gw.model_headers.append({k.lower(): v for k, v in self.headers.items()})
                    send_json(self, 200, {"data": [{"type": "model", "id": "claude-opus-5-5",
                                                    "display_name": "Claude Opus 5.5",
                                                    "created_at": "2026-01-01T00:00:00Z"}],
                                          "has_more": False, "first_id": "claude-opus-5-5",
                                          "last_id": "claude-opus-5-5"})
                else:
                    send_json(self, 404, {"error": "not found"})

            def do_POST(self):
                if not self.path.startswith("/oauth/"):
                    return base.do_POST(self)
                form = {k: v[0] for k, v in urllib.parse.parse_qs(
                    self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()).items()}
                gw.forms.append((self.path, form))
                if self.path == "/oauth/device_authorization":
                    send_json(self, 200, {"device_code": "device-1", "user_code": "ABCD-EFGH",
                                          "verification_uri": gw.url + "/device",
                                          "verification_uri_complete": gw.url + "/device?user_code=ABCD-EFGH",
                                          "interval": 1, "expires_in": 600, **gw.device})
                elif form.get("grant_type") == auth.DEVICE_GRANT:
                    if gw.deny:
                        send_json(self, 400, {"error": gw.deny})
                    elif gw.pending:
                        gw.pending -= 1
                        send_json(self, 400, {"error": "authorization_pending"})
                    else:
                        self.issue(rotate=True)
                elif form.get("grant_type") == "refresh_token":
                    if gw.refresh_status:
                        send_json(self, gw.refresh_status, {"error": "invalid_grant"})
                    else:
                        self.issue(rotate=gw.rotate)
                else:
                    send_json(self, 400, {"error": "unsupported_grant_type"})

            def issue(self, rotate):
                gw.issued += 1
                send_json(self, 200, {"access_token": fake_jwt({"email": "dev@example.com", "sub": "user-1",
                                                                "n": gw.issued}),
                                      "token_type": "Bearer", "expires_in": gw.expires_in,
                                      **({"refresh_token": f"refresh-{gw.issued}"} if rotate else {})})

        self.httpd.RequestHandlerClass = Handler

    def access(self, n):
        return fake_jwt({"email": "dev@example.com", "sub": "user-1", "n": n})


@pytest.fixture
def gw():
    srv = FakeGateway([[text("through the gateway")]])
    yield srv
    srv.close()


def sign_in(gw, **kw):
    kw = {"open_browser": lambda url: None, "notify": lambda msg: None, "sleep": lambda s: None, **kw}
    return auth.oauth_login(auth.Store(), gw.url, **kw)


def test_the_device_sign_in_keeps_the_tokens_under_the_gateways_own_address(gw):
    opened, told = [], []
    rec = auth.oauth_login(auth.Store(), gw.url + "/", open_browser=opened.append, notify=told.append,
                           sleep=lambda s: None)
    assert rec["email"] == "dev@example.com" and rec["access_token"] == gw.access(1)
    assert opened == [gw.url + "/device?user_code=ABCD-EFGH"] and "ABCD-EFGH" in told[0]
    assert [path for path, _ in gw.forms] == ["/oauth/device_authorization", "/oauth/token", "/oauth/token"]
    assert gw.forms[1][1] == {"grant_type": auth.DEVICE_GRANT, "device_code": "device-1"}
    store = auth.Store()
    saved = json.loads(store.path.read_text())["oauth"]
    assert list(saved) == [gw.url] and saved[gw.url]["refresh_token"] == "refresh-1"
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert store.oauth(gw.url + "/v1") is not None and store.oauth("https://other.example.com") is None


def test_a_refused_sign_in_or_one_whose_endpoints_are_elsewhere_saves_nothing(gw):
    gw.deny = "access_denied"
    with pytest.raises(auth.AuthError, match="access_denied"):
        sign_in(gw)
    gw.deny, gw.forms = None, []
    gw.discovery = {"device_authorization_endpoint": gw.url + "/oauth/device_authorization",
                    "token_endpoint": "https://elsewhere.example.com/oauth/token"}
    with pytest.raises(auth.AuthError, match="another address"):
        sign_in(gw)
    gw.discovery = {"issuer": "https://elsewhere.example.com",
                    "device_authorization_endpoint": gw.url + "/oauth/device_authorization",
                    "token_endpoint": gw.url + "/oauth/token"}
    with pytest.raises(auth.AuthError, match="another issuer"):
        sign_in(gw)
    assert gw.forms == [] and auth.Store().oauth(gw.url) is None


@pytest.mark.parametrize("link", ["file:///etc/passwd", "javascript:alert(1)", "http://phish.example.com/device"])
def test_a_sign_in_link_that_is_not_https_is_neither_shown_nor_opened(gw, link):
    gw.device = {"verification_uri": link, "verification_uri_complete": link}
    opened, said = [], []
    with pytest.raises(auth.AuthError, match="not an https address"):
        sign_in(gw, open_browser=opened.append, notify=said.append)
    assert opened == [] and said == [] and auth.Store().oauth(gw.url) is None
    assert [path for path, _ in gw.forms] == ["/oauth/device_authorization"]


def test_durations_that_are_not_numbers_fall_back_to_the_defaults(gw):
    gw.device, gw.expires_in = {"interval": "soon", "expires_in": None}, "an hour"
    rec = sign_in(gw)
    assert rec["access_token"] == gw.access(1)
    assert rec["expires_at"] - time.time() == pytest.approx(auth.OAUTH_DEFAULT_LIFETIME_S, abs=60)


def test_a_token_is_sent_only_over_https_or_to_this_machine():
    assert auth.oauth_issuer("https://Gateway.Example.com/v1") == "https://gateway.example.com"
    assert auth.oauth_issuer("http://127.0.0.1:4000/v1") == "http://127.0.0.1:4000"
    for bad in ("http://gateway.example.com", "ftp://gateway.example.com", "", "gateway.example.com"):
        with pytest.raises(auth.AuthError):
            auth.oauth_issuer(bad)


def test_an_expiring_token_is_refreshed_and_an_ended_sign_in_asks_to_sign_in_again(gw, monkeypatch):
    sign_in(gw)
    store = auth.Store()
    assert store.oauth_token(gw.url) == gw.access(1) and len(gw.forms) == 3     # still fresh: no refresh
    gw.rotate = False
    assert store.oauth_token(gw.url, force_refresh=True) == gw.access(2)
    assert gw.forms[-1][1] == {"grant_type": "refresh_token", "refresh_token": "refresh-1"}
    assert store.oauth(gw.url)["refresh_token"] == "refresh-1"     # not rotated: the old one is kept
    gw.refresh_status = 400
    with pytest.raises(auth.NeedLogin, match="freehand login oauth"):
        store.oauth_token(gw.url, force_refresh=True)
    assert store.oauth(gw.url) is None
    with pytest.raises(auth.NeedLogin, match="Not signed in"):
        store.oauth_token(gw.url)


def test_claude_through_the_gateway_gets_its_token_as_a_bearer_and_never_the_anthropic_key(tmp_path, monkeypatch):
    srv = FakeGateway([("error", 401, {"type": "error", "error": {"type": "authentication_error",
                                                                 "message": "invalid token"}}),
                       [text("through the gateway")]])
    try:
        sign_in(srv)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-must-not-leave")
        h = make_session(tmp_path, srv.url, provider=providers.ANTHROPIC, auth="oauth", model="claude-opus-5-5",
                         pricing_per_token=None)
        rt = load_runtime(h)
        assert rt.Agent(h).run() == 0
    finally:
        srv.close()
    assert meta(h)["finish_summary"] == "through the gateway"
    assert len(srv.paths) == 2 and all(p.startswith("/v1/messages") for p in srv.paths)
    assert [x["authorization"] for x in srv.headers] == [f"Bearer {srv.access(1)}", f"Bearer {srv.access(2)}"]
    assert all("x-api-key" not in x for x in srv.headers)
    assert srv.forms[-1][1]["grant_type"] == "refresh_token"


def test_the_prompt_cache_keepalive_also_sends_the_token_as_a_bearer(tmp_path, monkeypatch):
    srv = FakeGateway([[tool_use("bash", 1, command="sleep 1.4; echo ready")], [text("done")]])
    try:
        sign_in(srv)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-must-not-leave")
        prices = {"input": 1e-5, "cached_input": 1e-6, "cache_write": 1.25e-5, "output": 5e-5}
        h = make_session(tmp_path, srv.url, provider=providers.ANTHROPIC, auth="oauth", model="claude-opus-5-5",
                         pricing_per_token=prices, cache_keepalive_s=0.3)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert srv.keepalives and meta(h)["cache_keepalives"] == len(srv.keepalives)
    assert {x["authorization"] for x in srv.keepalive_headers} == {f"Bearer {srv.access(1)}"}
    assert all("x-api-key" not in x for x in srv.keepalive_headers)


def test_without_a_sign_in_the_turn_stops_and_names_the_command(tmp_path):
    srv = FakeGateway()
    try:
        h = make_session(tmp_path, srv.url, provider=providers.ANTHROPIC, auth="oauth", model="claude-opus-5-5",
                         pricing_per_token=None)
        assert load_runtime(h).Agent(h).run() != 0
    finally:
        srv.close()
    assert srv.requests == [] and "freehand login oauth" in json.dumps(meta(h))


def test_login_oauth_points_new_sessions_at_the_gateway_and_logout_forgets_it(tmp_path, gw, monkeypatch, capsys):
    monkeypatch.setattr(auth.time, "sleep", lambda s: None)
    assert cli.main(["login", "oauth", "--api-base", gw.url, "--no-browser", "--default"]) == 0
    out = capsys.readouterr().out
    assert f"Signed in to {gw.url} as dev@example.com." in out and "ABCD-EFGH" in out
    cfg = json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())
    assert cfg["provider"] == providers.ANTHROPIC and cfg["auth"] == "oauth" and cfg["api_base"] == gw.url
    assert session.credentials_problem(cfg) is None and connections.credential(cfg)["source"] == "sign-in"
    assert auth.Store().api_keys() == {}
    assert cli.main(["status"]) == 0 and f"Signed in to {gw.url} as dev@example.com" in capsys.readouterr().out
    assert cli.main(["logout", "oauth", "--api-base", gw.url]) == 0
    assert "Removed the sign-in" in capsys.readouterr().out
    assert "freehand login oauth" in session.credentials_problem(cfg)
    assert cli.main(["login", "oauth"]) == 1 and "--api-base" in capsys.readouterr().err


def test_the_models_are_listed_with_the_token_and_a_connection_needs_an_https_gateway(gw):
    cfg = {"provider": providers.ANTHROPIC, "auth": "oauth", "api_base": gw.url}
    with pytest.raises(connections.DiscoveryGuidance, match="freehand login oauth"):
        ui._fetch_models(cfg)
    sign_in(gw)
    assert ui._fetch_models(cfg) == ["claude-opus-5-5"]
    assert gw.model_headers[0]["authorization"] == f"Bearer {gw.access(1)}"
    assert "x-api-key" not in gw.model_headers[0]
    connections.validate(cfg)
    with pytest.raises(WorkbenchError):                 # refused already as an endpoint
        connections.validate({**cfg, "api_base": "http://gateway.example.com"})
    with pytest.raises(WorkbenchError, match="https address"):
        connections.validate({"provider": providers.ANTHROPIC, "auth": "oauth"})
    with pytest.raises(WorkbenchError, match="Messages, Chat or Responses"):
        connections.validate({**cfg, "gateway": {"api_base": gw.url + "/v1", "api_key_env": "GATEWAY_API_KEY"}})
