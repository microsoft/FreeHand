"""Sign in with ChatGPT: OpenAI's documented self-serve flow for open-source, locally run apps.

Docs: developers.openai.com/siwc/token-sharing-open-source (sign-in, token-reference, errors-and-recovery).
The first sign-in registers this app with `client_id=dynamic_agent_client`; OpenAI returns an issued client ID bound to
the user and workspace, which every later sign-in and refresh uses. The access token is a Bearer token for the normal
`api.openai.com/v1/responses` endpoint and draws on the user's ChatGPT plan usage.

Credentials live in $FREEHAND_HOME/auth.json (default ~/.freehand), written atomically with mode 0600. Tokens are never
logged or printed. Standard library only, Python 3.9+.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import http.client
import importlib.util
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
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
REFRESH_MARGIN_S = 300           # refresh this close to expiry so no request starts with a token about to lapse
# Refresh errors after which the token set is unusable: clear it and sign in again with the issued client ID.
TERMINAL_REFRESH_ERRORS = {"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
                           "refresh_token_invalidated", "refresh_token_reused"}


class AuthError(Exception):
    """A sign-in or refresh problem; temporary unless it is a NeedLogin."""


class AlreadyConnected(AuthError):
    """The registration is redundant. Never reuse its credentials for another subject."""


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
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except Exception as exc:  # noqa: BLE001
        raise AuthError(f"malformed ID token ({exc})") from None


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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def api_opener(*handlers: Any) -> urllib.request.OpenerDirector:
    """Only the configured endpoint may receive an API request, including its headers and body."""
    return urllib.request.build_opener(_NoRedirect, *handlers)


def post_form(url: str, fields: dict[str, str], timeout: float = 60) -> dict[str, Any]:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode(), method="POST", headers={
        "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json",
        "User-Agent": USER_AGENT})
    with api_opener().open(req, timeout=timeout) as resp:
        raw = resp.read()
    return json.loads(raw) if raw.strip() else {}


def get_json(url: str, token: str | None = None, timeout: float = 60) -> Any:
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with api_opener().open(urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
        return json.loads(resp.read())


# ----------------------------------------------------------------------------------------------------------------- #
# Serialize web server threads on Windows, where flock is unavailable.
_store_lock = threading.Lock()


class Store:
    """auth.json: {"active": <subject>, "accounts": {<subject>: record}}, plus a stable per-install host ID."""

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

    def active(self) -> dict[str, Any] | None:
        data = self.load()
        return data["accounts"].get(data["active"]) if data["active"] else None

    def has_login(self) -> bool:
        return self.connected(self.active())

    @staticmethod
    def connected(acct: dict[str, Any] | None) -> bool:
        return bool(acct and acct.get("refresh_token") and acct.get("plan_usage"))

    @classmethod
    def listed(cls, acct: dict[str, Any] | None) -> bool:
        # A rejected refresh is not a sign-out: keep the registration available for repair.
        return cls.connected(acct) or bool(acct and acct.get("needs_signin"))

    @classmethod
    def web_groups(cls, data: dict[str, Any]) -> dict[str, list[str]]:
        """One visible row per profile. Keep the actual grants separate and prefer the active one."""
        accounts = data["accounts"]
        groups: dict[tuple, list[str]] = {}
        for subject, account in accounts.items():
            if cls.listed(account):
                identity = _profile_identity(account)
                groups.setdefault(identity or (subject,), []).append(subject)

        preferred = data.get("web_switch_profiles") or []

        def rank(subject: str) -> tuple:
            record = accounts[subject]
            return (subject == data["active"], subject in preferred, cls.connected(record),
                    bool(record.get("web_primary")), str(record.get("saved_at") or ""))

        return {max(members, key=rank): members for members in groups.values()}

    @classmethod
    def activate(cls, data: dict[str, Any], subject: str) -> None:
        # Preserve the selected grant when leaving a duplicate group. Otherwise a different
        # registration can silently replace its ID, hide a plan pause and invalidate consent.
        previous = data.get("active")
        if previous and previous != subject:
            members = cls.web_groups(data).get(previous, [])
            if len(members) > 1:
                for key in members:
                    data["accounts"][key].pop("web_primary", None)
                data["accounts"][previous]["web_primary"] = True
        data["active"] = subject
        if data.get("web_switch_profiles"):
            data["web_selection_id"] = secrets.token_hex(16)

    @classmethod
    def web_profiles(cls, data: dict[str, Any]) -> list[str]:
        return list(cls.web_groups(data))

    def select(self, subject: str, *, login_id: str | None = None) -> bool:
        """Only change the active pointer; refreshes and key edits use the same lock."""
        with self._locked():
            data = self.load()
            if subject not in self.web_profiles(data) or not self.connected(data["accounts"].get(subject)):
                return False
            if login_id is not None and data["accounts"][subject].get("login_id", "") != login_id:
                return False
            if subject != data["active"]:
                self.activate(data, subject)
                self.save(data)
            return True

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
        if not fcntl:
            with _store_lock:
                yield
            return
        with open(self.root / "auth.lock", "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    def access_token(self, force_refresh: bool = False, timeout: float = 60, *,
                     subject: str | None = None, login_id: str | None = None) -> str:
        """Refresh the requested account even if the active account changes while waiting for the lock."""
        data = self.load()
        subject = subject or data["active"]
        acct = data["accounts"].get(subject)
        if (not acct or not acct.get("refresh_token")
                or (login_id is not None and acct.get("login_id", "") != login_id)):
            raise NeedLogin("not signed in with ChatGPT; run `freehand login`")
        if not force_refresh and float(acct.get("expires_at") or 0) - REFRESH_MARGIN_S > time.time():
            return acct["access_token"]
        seen = acct.get("access_token")
        with self._locked():
            data = self.load()                       # another process may have refreshed while we waited
            acct = data["accounts"].get(subject)
            if (not acct or not acct.get("refresh_token")
                    or (login_id is not None and acct.get("login_id", "") != login_id)):
                raise NeedLogin("not signed in with ChatGPT; run `freehand login`")
            fresh = float(acct.get("expires_at") or 0) - REFRESH_MARGIN_S > time.time()
            if fresh and (not force_refresh or acct.get("access_token") != seen):
                return acct["access_token"]
            try:
                token = post_form(f"{auth_base()}/api/accounts/oauth/token", {
                    "grant_type": "refresh_token", "client_id": acct["client_id"],
                    "refresh_token": acct["refresh_token"], "resource": RESOURCE},
                    timeout=timeout)                # no scope: keep the grant
            except urllib.error.HTTPError as exc:
                code = error_code(exc.read().decode("utf-8", "replace"))
                if code in TERMINAL_REFRESH_ERRORS:
                    label = profile_label(acct)
                    identity = _profile_identity(acct)
                    _clear_tokens(acct)
                    acct.update(needs_signin=True, signin_label=label)
                    if identity:
                        acct["signin_identity"] = identity
                    self.save(data)
                    raise NeedLogin(f"the ChatGPT sign-in is no longer valid ({code}); run `freehand login`") from None
                raise AuthError(f"token refresh failed (HTTP {exc.code}, {code or 'no error code'})") from None
            except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError) as exc:
                raise AuthError(f"token refresh failed ({exc.__class__.__name__})") from None
            _apply_token_response(acct, token)
            if not self.connected(acct):
                data.pop("web_switch_profiles", None)
            self.save(data)
            return acct["access_token"]


def _profile_identity(acct: dict[str, Any]) -> tuple | None:
    """A display/duplicate key only, never proof of authority to use or overwrite a grant.

    Dynamic OAuth registration can issue pairwise subjects for the same verified address.
    Don't collapse different issuers, workspaces or known provider IDs, or guess from names.
    """
    if acct.get("needs_signin") and acct.get("signin_identity"):
        saved = acct["signin_identity"]
        return tuple(saved) if isinstance(saved, (list, tuple)) and all(isinstance(s, str) for s in saved) else None
    if not acct.get("id_token"):
        return None
    try:
        claims = jwt_claims(acct["id_token"])
    except AuthError:
        return None
    if not isinstance(claims, dict) or claims.get("email_verified") is not True:
        return None
    issuer, email = claims.get("iss"), claims.get("email")
    aud = claims.get("aud")
    if (not isinstance(issuer, str) or not issuer or issuer != acct.get("issuer") or not claims.get("sub")
            or claims["sub"] != acct.get("subject") or not acct.get("client_id")
            or acct["client_id"] not in (aud if isinstance(aud, list) else [aud])
            or not isinstance(email, str) or not email.strip()):
        return None
    scope = claims.get("https://api.openai.com/auth") or {}
    fields = ("workspace_id", "organization_id", "account_id", "chatgpt_account_id", "chatgpt_user_id", "user_id")
    if not isinstance(scope, dict):
        return None
    context = tuple(str(source.get(key) or "") for source in (claims, scope) for key in fields)
    return (issuer, email.strip().casefold(), *context)


def profile_label(acct: dict[str, Any]) -> str:
    try:
        claims = jwt_claims(acct.get("id_token") or "")
    except AuthError:
        claims = {}
    name = (claims.get("name") if isinstance(claims, dict) else None) or acct.get("signin_label")
    return name.strip()[:120] if isinstance(name, str) and "@" not in name else ""


def _clear_tokens(acct: dict[str, Any]) -> None:
    for key in ("needs_signin", "signin_label", "signin_identity", "web_limit_until", "web_limit_estimated"):
        acct.pop(key, None)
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
    acct.pop("needs_signin", None)
    acct.pop("signin_label", None)
    acct.pop("signin_identity", None)
    if token.get("id_token"):
        acct["id_token"] = token["id_token"]


# ----------------------------------------------------------------------------------------------------------------- #
class LoginAttempt:
    """Wake a pending browser sign-in and serialize cancellation with the final credential write."""

    def __init__(self) -> None:
        self.ready = threading.Event()
        self._lock = threading.Lock()
        self._cancelled = False
        self._saved = False

    def cancel(self) -> bool:
        with self._lock:
            if self._saved:
                return False
            self._cancelled = True
            self.ready.set()
            return True

    def check(self) -> None:
        if self._cancelled:
            raise AuthError("Sign-in cancelled.")

    def save(self, store: Store, data: dict[str, Any]) -> None:
        with self._lock:
            self.check()  # the token exchange may have finished after cancellation
            store.save(data)
            self._saved = True


class _Callback:
    """Loopback listener for the browser redirect. It is started before the browser opens."""

    def __init__(self, state: str, port: int, ready: threading.Event) -> None:
        self.state = state
        self.result: dict[str, str] = {}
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
                ready.set()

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


def check_id_token(id_token: str, client_id: str, nonce: str) -> dict[str, Any]:
    """Validate the ID token's claims. It comes straight from the token endpoint over TLS, which OpenID Connect Core
    (3.1.3.7) accepts in place of checking the signature; the standard library has no RS256 verifier."""
    claims = jwt_claims(id_token)
    aud = claims.get("aud")
    if claims.get("iss") != auth_base():
        raise AuthError("ID token issuer does not match")
    if client_id not in (aud if isinstance(aud, list) else [aud]):
        raise AuthError("ID token audience does not match the issued client ID")
    if float(claims.get("exp") or 0) < time.time() - 60:
        raise AuthError("ID token has expired")
    if claims.get("nonce") != nonce:
        raise AuthError("ID token nonce does not match this sign-in")
    if not claims.get("sub"):
        raise AuthError("ID token has no subject")
    return claims


def login(store: Store, *, new_account: bool = False, port: int = DEFAULT_PORT,
          open_browser: Callable[[str], Any] | None = None, notify: Callable[[str], Any] = print,
          timeout: float = 600, attempt: LoginAttempt | None = None,
          reauth_subject: str | None = None) -> tuple[dict[str, Any], bool]:
    """Run the browser sign-in. Returns (account record, first_sign_in)."""
    host_id = store.host_id()
    initial = store.load()
    if reauth_subject is not None:
        existing = initial["accounts"].get(reauth_subject)
        if not store.listed(existing) or not existing.get("client_id"):
            raise AuthError("This account is no longer available. Reopen Settings.")
    else:
        existing = None if new_account else initial["accounts"].get(initial["active"])
    web_login = attempt is not None
    reauth = bool(existing and existing.get("client_id"))
    client_id = existing["client_id"] if reauth else DYNAMIC_CLIENT_ID
    verifier = b64url(secrets.token_bytes(32))
    state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    attempt = attempt or LoginAttempt()
    cb = _Callback(state, port, attempt.ready)
    try:
        params = {"client_id": client_id, "response_type": "code", "redirect_uri": cb.redirect_uri,
                  "scope": SCOPE, "resource": RESOURCE, "state": state, "nonce": nonce,
                  "code_challenge": b64url(hashlib.sha256(verifier.encode()).digest()),
                  "code_challenge_method": "S256", "ext_agent_host_id": host_id}
        if reauth:
            if reauth_subject is None and existing.get("email"):
                params["login_hint"] = existing["email"]
        else:
            params["agent_name_hint"] = AGENT_NAME          # first registration only
        url = f"{auth_base()}/api/accounts/authorize?{urllib.parse.urlencode(params)}"
        notify(f"Continue with ChatGPT in your browser. If it does not open, visit:\n{url}")
        if open_browser is None:
            import webbrowser
            open_browser = webbrowser.open
        open_browser(url)
        if not attempt.ready.wait(timeout):
            raise AuthError("timed out waiting for the browser sign-in")
        result = cb.result
    finally:
        cb.close()
    attempt.check()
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
        detail = f"HTTP {exc.code}, {code or 'no error code'}"
        raise AuthError(f"code exchange failed ({detail}); run `freehand login` again") from None
    if not token.get("id_token"):
        raise AuthError("token response did not contain an ID token")
    claims = check_id_token(token["id_token"], issued, nonce)
    if reauth_subject is not None and claims["sub"] != reauth_subject:
        raise AuthError("Different ChatGPT account. Sign in with the selected account or use Add account.")
    if reauth and existing.get("subject") and claims["sub"] != existing["subject"]:
        raise AuthError("signed in as a different account; use `freehand login --new-account` to add it")
    with store._locked():
        data = store.load()
        acct = dict(data["accounts"].get(claims["sub"]) or {})
        if reauth and (not acct or acct.get("client_id") != existing.get("client_id")
                       or acct.get("login_id") != existing.get("login_id")
                       or (store.connected(existing) and not store.connected(acct))):
            raise AuthError("The selected account changed. Sign in again.")
        if reauth_subject is not None and (not store.listed(acct) or acct.get("client_id") != issued):
            raise AuthError("The selected account changed. Sign in again.")
        first = not acct.get("client_id")
        acct.update(subject=claims["sub"], email=claims.get("email"), issuer=claims.get("iss"),
                    client_id=issued, ext_agent_host_id=host_id)
        _apply_token_response(acct, token)
        if not acct["plan_usage"] and (web_login or reauth_subject is not None or (new_account and data["active"])):
            # Even a repeated sign-in to the same account must not replace a working grant.
            raise AuthError("This account did not grant ChatGPT plan access.")
        if not reauth:
            # Recheck under the write lock: a second browser may have finished signing in first.
            attempt.check()
            identity = _profile_identity(acct)
            for key, saved in data["accounts"].items():
                if store.listed(saved) and (key == claims["sub"]
                                            or (identity and _profile_identity(saved) == identity)):
                    raise AlreadyConnected("This ChatGPT account is already connected.")
        # Rotate only on interactive sign-in, never on a background token refresh. A stale Settings
        # confirmation must not revoke a new login to the same subject (even with the same client ID).
        acct.pop("web_limit_until", None)
        acct.pop("web_limit_estimated", None)
        acct["login_id"] = secrets.token_hex(16)
        data["accounts"][claims["sub"]] = acct
        # A different process may have selected an account while the browser was open.
        if not reauth and data["active"] == initial["active"]:
            store.activate(data, claims["sub"])
        # Browser consent applies to the logins originally listed, not to any newly issued grant.
        data.pop("web_switch_profiles", None)
        attempt.save(store, data)
    return acct, first


def disconnect(data: dict[str, Any], subjects: set[str], replacement: str | None, *,
               all_accounts: bool, extra: set[str] | None = None) -> list[dict[str, Any]]:
    """Clear only the confirmed grants in a locked snapshot, retaining their registrations."""
    accounts = data["accounts"]
    groups = Store.web_groups(data)
    connected = set(groups)
    other_grants = {s for key in subjects for s in groups.get(key, []) if s != key}
    if (not subjects or not subjects <= connected or (all_accounts and subjects != connected)
            or other_grants != (extra or set())):
        raise AuthError("The account list changed. Reopen Settings and try again.")
    remaining = {s for s in connected - subjects if Store.connected(accounts[s])}
    if data["active"] in subjects:
        if (remaining and replacement not in remaining) or (not remaining and replacement is not None):
            raise AuthError("Select another connected account before signing out.")
        data["active"] = replacement
    elif replacement is not None:
        raise AuthError("The active account changed. Reopen Settings and try again.")
    data.pop("web_switch_profiles", None)
    subjects = subjects | other_grants
    grants = [accounts[s].copy() for s in subjects if accounts[s].get("refresh_token")]
    for subject in subjects:
        _clear_tokens(accounts[subject])
    return grants


def revoke_grant(acct: dict[str, Any], *, retries: int = 3, timeout: float = 60) -> bool:
    revoked = False
    for attempt in range(retries):
        try:
            url = f"{auth_base()}/.well-known/openid-configuration"
            endpoint = get_json(url, timeout=timeout)["revocation_endpoint"]
            post_form(endpoint, {"token": acct["refresh_token"], "token_type_hint": "refresh_token",
                                 "client_id": acct["client_id"]}, timeout=timeout)
            revoked = True
            break
        except urllib.error.HTTPError as exc:
            if exc.code < 500:
                break
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
            pass
        if attempt + 1 < retries:
            time.sleep(1.0 * (attempt + 1))
    return revoked


def logout(store: Store) -> bool:
    """Clear the active grant before remote I/O. Preserve its registration for the next CLI sign-in."""
    with store._locked():
        data = store.load()
        acct = data["accounts"].get(data["active"])
        if not acct or not acct.get("refresh_token"):
            return True
        data.pop("web_switch_profiles", None)
        grant = acct.copy()
        _clear_tokens(acct)
        store.save(data)
    return revoke_grant(grant)


def list_models(token: str, api_base: str = RESOURCE, timeout: float = 5) -> list[dict[str, Any]]:
    """Models this credential may use, in the server's order. Plan sign-in returns {"models": [...]} with slug,
    display_name and visibility (show only "list"); an API key returns the standard {"data": [{"id": ...}]}."""
    data = get_json(f"{api_base.rstrip('/')}/models", token, timeout=timeout)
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
