"""Sign in with ChatGPT: OpenAI's documented self-serve flow for open-source, locally run apps.

Docs: developers.openai.com/siwc/token-sharing-open-source (sign-in, token-reference, errors-and-recovery).
The first sign-in registers this app with `client_id=dynamic_agent_client`; OpenAI returns an issued client ID bound to
the user and workspace, which every later sign-in and refresh uses. The access token is a Bearer token for the normal
`api.openai.com/v1/responses` endpoint and draws on the user's ChatGPT plan usage.

Device login uses Codex's OAuth client and the Codex backend, with a separate token set in the same store.

Credentials live in $FREEHAND_HOME/auth.json (default ~/.freehand), written atomically with mode 0600. Tokens are never
logged or printed. Standard library only, Python 3.9+.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import importlib.util
import json
import math
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterator

try:
    import fcntl
except ImportError:  # Windows: refreshes are not serialized across processes
    fcntl = None  # type: ignore[assignment]

try:
    from .. import __version__ as _version
except (ImportError, ValueError):  # copied into a container, where the package around it is absent
    _version = ""
# Some gateways refuse urllib's own "Python-urllib/3.x" (Cloudflare answers 403, error 1010).
USER_AGENT = f"freehand/{_version}" if _version else "freehand"

AGENT_NAME = "Freehand"
DYNAMIC_CLIENT_ID = "dynamic_agent_client"
RESOURCE = "https://api.openai.com/v1"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPE = f"openid profile email offline_access resource.invoke {PLAN_SCOPE}"
CALLBACK_PATH = "/auth/callback"
DEFAULT_PORT = 1455
USAGE_URL = "https://chatgpt.com/settings/usage"
CODEX_ISSUER = "https://auth.openai.com"
CODEX_CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
CODEX_API_BASE = "https://chatgpt.com/backend-api/codex"
CODEX_MODEL_CLIENT_VERSION = "0.177.4"  # Older than 0.177.1 omits gpt-6.3-astra from the catalog.
CODEX_LOGIN = "freehand login --device-auth"
CODEX_CLAIMS = "https://api.openai.com/auth"
REFRESH_MARGIN_S = 300           # refresh this close to expiry so no request starts with a token about to lapse
# Refresh errors after which the token set is unusable: clear it and sign in again with the issued client ID.
TERMINAL_REFRESH_ERRORS = {"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
                           "refresh_token_invalidated", "refresh_token_reused"}


class AuthError(Exception):
    """A sign-in or refresh problem; temporary unless it is a NeedLogin."""


class NeedLogin(AuthError):
    """No usable credentials: the user has to run `freehand login`."""


_PRIVATE_HOMES: set[str] = set()


def home() -> Path:
    """$FREEHAND_HOME (default ~/.freehand), kept private to its owner (0700) like ~/.ssh.

    Everything under it (sessions, transcripts, traces, snapshots, logs) is written with the default umask, so the
    directory itself is what keeps other local accounts out. A home created or left wider by an older version is
    tightened the first time this process uses it."""
    path = Path(os.environ.get("FREEHAND_HOME") or (Path.home() / ".freehand"))
    key = str(path)
    if key not in _PRIVATE_HOMES:
        _PRIVATE_HOMES.add(key)
        with contextlib.suppress(OSError):
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
            if path.stat().st_mode & 0o077 and path.stat().st_uid == os.getuid():
                path.chmod(0o700)
    return path


def auth_base() -> str:
    return (os.environ.get("FREEHAND_AUTH_BASE") or "https://auth.openai.com").rstrip("/")


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def jwt_claims(token: str) -> dict[str, Any]:
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        if isinstance(claims, dict):
            return claims
    except (IndexError, ValueError):
        pass
    raise AuthError("malformed JWT") from None


def error_code(body: str) -> str | None:
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    err = data.get("error")
    if isinstance(err, dict):
        return err.get("code") or err.get("type")
    return err if isinstance(err, str) else data.get("code")


def post_form(url: str, fields: dict[str, str], timeout: float = 60) -> dict[str, Any]:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode(), method="POST", headers={
        "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json",
        "User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    return json.loads(raw) if raw.strip() else {}


def get_json(url: str, token: str | None = None, timeout: float = 60) -> Any:
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
        return json.loads(resp.read())


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


def _codex_post(path: str, fields: dict[str, str], *, form: bool = False, timeout: float = 60) -> dict[str, Any]:
    data = urllib.parse.urlencode(fields) if form else json.dumps(fields)
    kind = "application/x-www-form-urlencoded" if form else "application/json"
    req = urllib.request.Request(CODEX_ISSUER + path, data=data.encode(), method="POST", headers={
        "Content-Type": kind, "Accept": "application/json", "User-Agent": USER_AGENT})
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout) as resp:
            raw = resp.read()
            result = json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError:
        raise
    except (OSError, ValueError, HTTPException):
        raise AuthError("could not reach Codex authentication or read its response") from None
    if not isinstance(result, dict):
        raise AuthError("unexpected Codex authentication response")
    return result


def codex_headers(token: str) -> dict[str, str]:
    claims = jwt_claims(token).get(CODEX_CLAIMS)
    account = claims.get("chatgpt_account_id") if isinstance(claims, dict) else None
    if not isinstance(account, str) or not re.fullmatch(r"[\w-]+", account, flags=re.ASCII):
        raise AuthError("Codex access token has no valid ChatGPT workspace")
    return {"Authorization": f"Bearer {token}", "ChatGPT-Account-Id": account}


# ----------------------------------------------------------------------------------------------------------------- #
class Store:
    """Browser registrations, the separate Codex device sign-in and API keys in auth.json."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root else home()
        self.path = self.root / "auth.json"

    def load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {}
        data.setdefault("active", None)
        data.setdefault("accounts", {})
        return data

    def _write_private(self, path: Path, text: str) -> None:
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        os.chmod(path, 0o600)

    def save(self, data: dict[str, Any]) -> None:
        self._write_private(self.path, json.dumps(data, indent=1) + "\n")

    def host_id(self) -> str:
        """Opaque, stable, per-install ID (urn:uuid form), created once before the first sign-in."""
        path = self.root / "host_id"
        try:
            value = path.read_text(encoding="utf-8").strip()
            if value.startswith("urn:uuid:"):
                return value
        except FileNotFoundError:
            pass
        value = f"urn:uuid:{uuid.uuid4()}"
        self._write_private(path, value + "\n")
        return value

    @staticmethod
    def _active(data: dict[str, Any], device_auth: bool) -> dict[str, Any] | None:
        return data.get("codex") if device_auth else data["accounts"].get(data["active"])

    def active(self, *, device_auth: bool = False) -> dict[str, Any] | None:
        return self._active(self.load(), device_auth)

    def has_login(self, *, device_auth: bool = False) -> bool:
        acct = self.active(device_auth=device_auth)
        return bool(acct and acct.get("refresh_token") and acct.get("plan_usage"))

    def api_keys(self) -> dict[str, str]:
        """API keys saved with `freehand login <provider>`, each under the name of the environment variable it
        stands in for (OPENAI_API_KEY, ANTHROPIC_API_KEY, ...)."""
        try:
            keys = self.load().get("api_keys")
        except (OSError, ValueError):
            return {}
        return {k: v for k, v in keys.items() if isinstance(v, str) and v} if isinstance(keys, dict) else {}

    def set_api_key(self, name: str, value: str | None) -> bool:
        """Save a key under *name*, or remove it with None. Returns whether anything changed."""
        with self._locked():
            data = self.load()
            keys = data.get("api_keys") if isinstance(data.get("api_keys"), dict) else {}
            if value is None and name not in keys:
                return False
            if value is None:
                keys.pop(name)
            else:
                keys[name] = value
            data["api_keys"] = keys
            self.save(data)
            return True

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        """Serialize refreshes across processes: refresh tokens rotate, and a race invalidates one of them."""
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(self.root / "auth.lock", "a") as f:
            if fcntl:
                fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                if fcntl:
                    fcntl.flock(f, fcntl.LOCK_UN)

    def access_token(self, force_refresh: bool = False, timeout: float = 60, *, device_auth: bool = False) -> str:
        """A valid access token for the active account, refreshing it when it is near expiry (or when forced)."""
        login_cmd = CODEX_LOGIN if device_auth else "freehand login"
        acct = self._active(self.load(), device_auth)
        if not acct or not acct.get("refresh_token"):
            raise NeedLogin(f"not signed in with ChatGPT; run `{login_cmd}`")
        if not force_refresh and float(acct.get("expires_at") or 0) - REFRESH_MARGIN_S > time.time():
            return acct["access_token"]
        seen = acct.get("access_token")
        with self._locked():
            data = self.load()                       # another process may have refreshed while we waited
            acct = self._active(data, device_auth)
            if not acct or not acct.get("refresh_token"):
                raise NeedLogin(f"not signed in with ChatGPT; run `{login_cmd}`")
            fresh = float(acct.get("expires_at") or 0) - REFRESH_MARGIN_S > time.time()
            if fresh and (not force_refresh or acct.get("access_token") != seen):
                return acct["access_token"]
            fields = {"grant_type": "refresh_token", "client_id": acct["client_id"],
                      "refresh_token": acct["refresh_token"]}
            try:
                if device_auth:
                    token = _codex_post("/oauth/token", fields, timeout=timeout)
                else:
                    token = post_form(f"{auth_base()}/api/accounts/oauth/token", {**fields, "resource": RESOURCE},
                                      timeout=timeout)  # no scope: keep the grant
            except urllib.error.HTTPError as exc:
                try:
                    code = error_code(exc.read().decode("utf-8", "replace"))
                except (OSError, HTTPException):
                    code = None  # An incomplete reply is not proof the refresh token is invalid.
                finally:
                    exc.close()
                if isinstance(code, str) and code in TERMINAL_REFRESH_ERRORS:
                    _clear_tokens(acct)
                    self.save(data)
                    raise NeedLogin(f"the ChatGPT sign-in is no longer valid ({code}); run `{login_cmd}`") from None
                if device_auth:
                    raise AuthError(f"Codex token refresh failed (HTTP {exc.code})") from None
                raise AuthError(f"token refresh failed (HTTP {exc.code}, {code or 'no error code'})") from None
            except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError) as exc:
                raise AuthError(f"token refresh failed ({exc.__class__.__name__})") from None
            if device_auth:
                _apply_codex_tokens(acct, token)
            else:
                _apply_token_response(acct, token)
            self.save(data)
            return acct["access_token"]


def _clear_tokens(acct: dict[str, Any]) -> None:
    for key in ("access_token", "refresh_token", "id_token", "expires_at"):
        acct.pop(key, None)


def _apply_token_response(acct: dict[str, Any], token: dict[str, Any]) -> None:
    """Replace access token, expiry, scopes and (rotated) refresh token together."""
    for field in ("access_token", "refresh_token", "expires_in"):
        if not token.get(field):
            raise AuthError(f"token response is missing {field}")
    scopes = str(token.get("scope") or "").split() or acct.get("scopes") or []
    acct.update(access_token=token["access_token"], refresh_token=token["refresh_token"],
                token_type=token.get("token_type") or "Bearer", expires_at=time.time() + float(token["expires_in"]),
                scopes=scopes, plan_usage=PLAN_SCOPE in scopes, saved_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    if token.get("id_token"):
        acct["id_token"] = token["id_token"]


def _apply_codex_tokens(acct: dict[str, Any], token: dict[str, Any]) -> None:
    access = token.get("access_token")
    refresh = token.get("refresh_token") or acct.get("refresh_token")
    if not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh:
        raise AuthError("Codex did not return usable tokens")
    expiry = jwt_claims(access).get("exp")
    if type(expiry) not in (int, float) or not math.isfinite(expiry) or expiry <= time.time():
        raise AuthError("Codex did not return a valid access token expiration")
    account = codex_headers(access)["ChatGPT-Account-Id"]
    if acct.get("workspace", account) != account:
        raise NeedLogin(f"the Codex refresh changed the ChatGPT workspace; run `{CODEX_LOGIN}` again")
    acct.update(access_token=access, refresh_token=refresh, expires_at=expiry, workspace=account, plan_usage=True)


def _check_device_error(exc: urllib.error.HTTPError, action: str, *, polling: bool = False) -> None:
    """Return only for a pending poll. Never echo a response that could contain the code or verifier."""
    failure = f"Codex {action} failed (HTTP {exc.code})"
    with exc:
        if "text/html" in exc.headers.get("Content-Type", "").lower():
            raise AuthError(f"{failure}: received an HTML page instead of an OAuth response. "
                            "Check this machine's proxy and network access to auth.openai.com.") from None
        try:
            reason = error_code(exc.read(8192).decode("utf-8", "replace"))
        except (OSError, HTTPException):
            raise AuthError(f"{failure}: could not read the error response.") from None
    if reason == "unsupported_country_region_territory":
        raise AuthError(f"{failure}: OpenAI reports an unsupported country, region or territory for the request "
                        "from this machine. Browser approval alone cannot complete sign-in.") from None
    if reason in ("invalid_grant", "expired_token"):
        raise AuthError(f"{failure}: code expired or invalid. Run `{CODEX_LOGIN}` for a new code.") from None
    if reason in ("invalid_client", "unauthorized_client"):
        raise AuthError(f"{failure}: the OAuth client was rejected.") from None
    if reason == "access_denied":
        raise AuthError(f"{failure}: access denied. Check your ChatGPT account and workspace permissions.") from None
    # Codex also uses 403 and 404 while waiting for approval, sometimes without a structured error.
    if polling and exc.code in (403, 404):
        return
    raise AuthError(failure) from None


def login_device(store: Store, *, notify: Callable[[str], Any] = print, timeout: float = 900) -> dict[str, Any]:
    """Authorize the Codex backend using a code the user enters in a browser on any device."""
    path = "/api/accounts/deviceauth"
    try:
        issued = _codex_post(path + "/usercode", {"client_id": CODEX_CLIENT_ID})
    except urllib.error.HTTPError as exc:
        _check_device_error(exc, "device code request")
    code = issued.get("user_code") or issued.get("usercode")
    device_id = issued.get("device_auth_id")
    if (not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9-]{4,32}", code)
            or not isinstance(device_id, str) or not device_id):
        raise AuthError("Codex did not return a valid device code")
    try:
        interval = max(1, int(issued.get("interval", 5)))
    except (ValueError, TypeError, OverflowError):
        raise AuthError("Codex did not return a valid polling interval") from None
    deadline = time.monotonic() + timeout
    notify(f"Open {CODEX_ISSUER}/codex/device in your browser and enter this one-time code:\n{code}\n"
           "Never share the code. Finish approval in the browser, then return here.\n"
           "Waiting for OpenAI to confirm sign-in (Ctrl+C to cancel)...")
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            approved = _codex_post(path + "/token", {"device_auth_id": device_id, "user_code": code},
                                   timeout=min(60, remaining))
            break
        except urllib.error.HTTPError as exc:
            _check_device_error(exc, "device authorization", polling=True)
        time.sleep(max(0, min(interval, deadline - time.monotonic())))
    else:
        raise AuthError(f"timed out waiting for device authorization; run `{CODEX_LOGIN}` again")

    grant = {"grant_type": "authorization_code", "client_id": CODEX_CLIENT_ID,
             "redirect_uri": CODEX_ISSUER + "/deviceauth/callback"}
    for field, key in (("authorization_code", "code"), ("code_verifier", "code_verifier")):
        value = approved.get(field)
        if not isinstance(value, str) or not value:
            raise AuthError("Codex did not return a complete device authorization")
        grant[key] = value
    try:
        token = _codex_post("/oauth/token", grant, form=True)
    except urllib.error.HTTPError as exc:
        # The authorization code may already be consumed. Never retry the token POST.
        _check_device_error(exc, "device code exchange")
    identity = token.get("id_token")
    if not isinstance(identity, str) or not identity:
        raise AuthError("Codex did not return an ID token")
    claims = check_id_token(identity, CODEX_CLIENT_ID, issuer=CODEX_ISSUER)
    acct = {"client_id": CODEX_CLIENT_ID, "subject": claims["sub"], "email": claims.get("email")}
    _apply_codex_tokens(acct, token)
    with store._locked():
        data = store.load()
        data["codex"] = acct
        store.save(data)
    return acct


def logout_device(store: Store) -> bool | None:
    """Revoke the device session and clear it. None means there was no session to clear."""
    with store._locked():
        data = store.load()
        acct = data.get("codex") or {}
        if not acct.get("refresh_token"):
            return None
        try:
            _codex_post("/oauth/revoke", {"token": acct["refresh_token"], "token_type_hint": "refresh_token",
                                         "client_id": CODEX_CLIENT_ID}, timeout=10)
            revoked = True
        except urllib.error.HTTPError as exc:
            exc.close()
            revoked = False
        except AuthError:
            revoked = False
        del data["codex"]
        store.save(data)
        return revoked


# ----------------------------------------------------------------------------------------------------------------- #
class _Callback:
    """Loopback listener for the browser redirect. It is started before the browser opens."""

    def __init__(self, state: str, port: int) -> None:
        self.state = state
        self.result: dict[str, str] = {}
        self.done = threading.Event()
        cb = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                pass

            def _page(self, status: int, text: str) -> None:
                body = (f"<!doctype html><meta charset=utf-8><title>Freehand</title>"
                        f"<body style='font-family:system-ui;padding:3em'><p>{text}</p></body>").encode()
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                url = urllib.parse.urlsplit(self.path)
                if url.path != CALLBACK_PATH:
                    self._page(404, "Not found.")
                    return
                q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
                if q.get("state") != cb.state:              # validate state before anything else
                    self._page(400, "This sign-in link does not match the pending Freehand sign-in.")
                    return
                if q.get("error"):
                    self._page(400, "ChatGPT was not connected. You can close this window.")
                elif not q.get("code"):
                    self._page(400, "The callback did not contain an authorization code.")
                    q = {"error": "missing_code"}
                else:
                    self._page(200, "Signed in. You can close this window and return to the terminal.")
                cb.result = q
                cb.done.set()

        try:
            self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        except OSError:
            if port == 0:
                raise
            self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)   # only the port may vary
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def redirect_uri(self) -> str:
        return f"http://127.0.0.1:{self.port}{CALLBACK_PATH}"   # 127.0.0.1, never localhost

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def check_id_token(id_token: str, client_id: str, nonce: str | None = None, *,
                   issuer: str | None = None) -> dict[str, Any]:
    """Validate the ID token's claims. It comes straight from the token endpoint over TLS, which OpenID Connect Core
    (3.1.3.7) accepts in place of checking the signature; the standard library has no RS256 verifier."""
    claims = jwt_claims(id_token)
    aud = claims.get("aud")
    if claims.get("iss") != (issuer or auth_base()):
        raise AuthError("ID token issuer does not match")
    if client_id not in (aud if isinstance(aud, list) else [aud]):
        raise AuthError("ID token audience does not match the issued client ID")
    exp = claims.get("exp")
    if type(exp) not in (int, float) or not math.isfinite(exp) or exp < time.time() - 60:
        raise AuthError("ID token has expired")
    if nonce is not None and claims.get("nonce") != nonce:
        raise AuthError("ID token nonce does not match this sign-in")
    if not claims.get("sub"):
        raise AuthError("ID token has no subject")
    return claims


def login(store: Store, *, new_account: bool = False, port: int = DEFAULT_PORT,
          open_browser: Callable[[str], Any] | None = None, notify: Callable[[str], Any] = print,
          timeout: float = 600) -> tuple[dict[str, Any], bool]:
    """Run the browser sign-in. Returns (account record, first_sign_in)."""
    host_id = store.host_id()
    existing = None if new_account else store.active()
    reauth = bool(existing and existing.get("client_id"))
    client_id = existing["client_id"] if reauth else DYNAMIC_CLIENT_ID
    verifier = b64url(secrets.token_bytes(32))
    state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    cb = _Callback(state, port)
    try:
        params = {"client_id": client_id, "response_type": "code", "redirect_uri": cb.redirect_uri,
                  "scope": SCOPE, "resource": RESOURCE, "state": state, "nonce": nonce,
                  "code_challenge": b64url(hashlib.sha256(verifier.encode()).digest()),
                  "code_challenge_method": "S256", "ext_agent_host_id": host_id}
        if reauth:
            if existing.get("email"):
                params["login_hint"] = existing["email"]
        else:
            params["agent_name_hint"] = AGENT_NAME          # first registration only
        url = f"{auth_base()}/api/accounts/authorize?{urllib.parse.urlencode(params)}"
        notify(f"Continue with ChatGPT in your browser. If it does not open, visit:\n{url}")
        if open_browser is None:
            import webbrowser
            open_browser = webbrowser.open
        open_browser(url)
        if not cb.done.wait(timeout):
            raise AuthError("timed out waiting for the browser sign-in")
        result = cb.result
    finally:
        cb.close()
    if result.get("error"):
        raise AuthError(f"ChatGPT sign-in was not completed ({result['error']})")
    issued = result.get("client_id")
    if reauth:
        if issued and issued != client_id:
            raise AuthError("the callback returned a different client ID than this registration; not saved")
        issued = client_id
    elif not issued or issued == DYNAMIC_CLIENT_ID:
        raise AuthError("registration incomplete: the callback did not contain an issued client ID")
    try:
        token = post_form(f"{auth_base()}/api/accounts/oauth/token", {
            "grant_type": "authorization_code", "client_id": issued, "code": result["code"],
            "code_verifier": verifier, "redirect_uri": cb.redirect_uri, "resource": RESOURCE})
    except urllib.error.HTTPError as exc:
        code = error_code(exc.read().decode("utf-8", "replace"))
        raise AuthError(f"code exchange failed (HTTP {exc.code}, {code or 'no error code'}); run `freehand login` again") from None
    if not token.get("id_token"):
        raise AuthError("token response did not contain an ID token")
    claims = check_id_token(token["id_token"], issued, nonce)
    if reauth and existing.get("subject") and claims["sub"] != existing["subject"]:
        raise AuthError("signed in as a different account; use `freehand login --new-account` to add it")
    with store._locked():
        data = store.load()
        acct = data["accounts"].get(claims["sub"]) or {}
        first = not acct.get("client_id")
        acct.update(subject=claims["sub"], email=claims.get("email"), issuer=claims.get("iss"),
                    client_id=issued, ext_agent_host_id=host_id)
        _apply_token_response(acct, token)
        data["accounts"][claims["sub"]] = acct
        data["active"] = claims["sub"]
        store.save(data)
    return acct, first


def logout(store: Store) -> bool:
    """Revoke the refresh token, then clear the tokens. Keeps the issued client ID and the host ID.
    Returns whether revocation was confirmed."""
    with store._locked():
        data = store.load()
        acct = store._active(data, False)
        if not acct or not acct.get("refresh_token"):
            return True
        revoked = False
        for attempt in range(3):
            try:
                endpoint = get_json(f"{auth_base()}/.well-known/openid-configuration")["revocation_endpoint"]
                post_form(endpoint, {"token": acct["refresh_token"], "token_type_hint": "refresh_token",
                                     "client_id": acct["client_id"]})
                revoked = True
                break
            except urllib.error.HTTPError as exc:
                if exc.code < 500:
                    break
            except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError, KeyError):
                pass
            time.sleep(1.0 * (attempt + 1))
        _clear_tokens(acct)
        store.save(data)
        return revoked


def model_catalog(token: str | None, api_base: str, timeout: float) -> dict[str, Any]:
    if api_base.rstrip("/") == CODEX_API_BASE and token:
        # The Codex catalog uses a client version to select its compatible model entries.
        req = urllib.request.Request(f"{CODEX_API_BASE}/models?client_version={CODEX_MODEL_CLIENT_VERSION}", headers={
            **codex_headers(token), "Accept": "application/json", "User-Agent": USER_AGENT})
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    return get_json(f"{api_base.rstrip('/')}/models", token, timeout=timeout)


def list_models(token: str | None, api_base: str = RESOURCE, timeout: float = 5) -> list[dict[str, Any]]:
    """Models this credential may use, in the server's order. Plan sign-in returns {"models": [...]} with slug,
    display_name and visibility (show only "list"); an API key returns the standard {"data": [{"id": ...}]}."""
    data = model_catalog(token, api_base, timeout)
    if isinstance(data.get("models"), list):
        return [{"slug": m.get("slug"), "name": m.get("display_name") or m.get("slug")}
                for m in data["models"] if m.get("visibility", "list") == "list" and m.get("slug")]
    return [{"slug": m.get("id"), "name": m.get("id")} for m in data.get("data") or [] if m.get("id")]


# ---- Google Cloud (Vertex AI) -------------------------------------------------------------------------------------- #
# Vertex AI takes no API key: requests carry an access token from the person's Google sign-in (Application Default
# Credentials: `gcloud auth application-default login`, a service account's file, or the metadata server of a Google
# machine). Google's own library reads and refreshes it; it is an optional dependency, imported only here, so that
# this module still imports with nothing but the standard library.
GOOGLE_INSTALL = "Vertex AI needs Google's sign-in library: pip install 'freehand-ai[vertex]'"
GOOGLE_LOGIN = "Not signed in to Google Cloud. Run `gcloud auth application-default login`."
GOOGLE_SCOPES = ("https://www.googleapis.com/auth/cloud-platform",)
_google: dict[str, Any] = {}
_google_lock = threading.Lock()


def google_credentials_file() -> Path | None:
    """Where Application Default Credentials are kept on this machine, when they are; None on a Google machine that
    has only its metadata server."""
    named = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if named:
        return Path(named).expanduser()
    if os.name == "nt":
        root = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "gcloud"
    else:
        root = Path(os.environ.get("CLOUDSDK_CONFIG") or Path.home() / ".config" / "gcloud")
    found = root / "application_default_credentials.json"
    return found if found.is_file() else None


def google_installed() -> bool:
    """Whether Google's sign-in library is there to import (`freehand-ai[vertex]`), without importing it."""
    try:
        return importlib.util.find_spec("google.auth") is not None
    except (ImportError, ValueError):       # no "google" package at all, or one without a spec
        return False


def google_problem() -> str | None:
    """Why there is no Google sign-in to use, in words for the person; None when there seems to be one. Reads files
    only: whether the sign-in still works is learned when a token is asked for."""
    if not google_installed():
        return GOOGLE_INSTALL
    if os.environ.get("GOOGLE_APPLICATION_CREDENTIALS") and not google_credentials_file().is_file():
        return f"GOOGLE_APPLICATION_CREDENTIALS names {google_credentials_file()}, which does not exist."
    return None if google_credentials_file() else GOOGLE_LOGIN


def google_token(force_refresh: bool = False) -> str:
    """An access token from the Google sign-in, refreshed when it is about to expire (they last an hour) or when
    *force_refresh* (the service refused the last one). NeedLogin when there is none to use; AuthError when Google
    could not be reached, which is worth retrying."""
    try:
        import google.auth
        import google.auth.exceptions
        import google.auth.transport.requests
    except ImportError:
        raise NeedLogin(GOOGLE_INSTALL) from None
    with _google_lock:
        try:
            creds = _google.get("credentials")
            if creds is None:
                creds, _ = google.auth.default(scopes=list(GOOGLE_SCOPES))
                _google["credentials"] = creds
            if force_refresh or not creds.valid or not creds.token:
                creds.refresh(google.auth.transport.requests.Request())
        except google.auth.exceptions.DefaultCredentialsError:
            raise NeedLogin(GOOGLE_LOGIN) from None
        except google.auth.exceptions.RefreshError as exc:
            _google.clear()                 # a revoked or expired sign-in: read it again once the person renews it
            raise NeedLogin(f"The Google sign-in could not be refreshed ({exc}). Run "
                            "`gcloud auth application-default login`.") from None
        except google.auth.exceptions.TransportError as exc:
            raise AuthError(f"Google's sign-in service could not be reached: {exc}") from None
        return str(creds.token)
