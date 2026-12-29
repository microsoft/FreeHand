"""How much of a plan is left, for the services that can say.

One reader per service, keyed by the row ID of `Hub.credentials()`; a reader returns the same shape whatever is behind
it, so the page draws every service the same way and a new one is added here only:

    {"state": "ok", "plan": "plus", "source": "Codex CLI",
     "windows": [{"id": "primary", "minutes": 300, "used_percent": 4.0, "resets_at": 1796487151}]}

or a state that says why there is nothing: "missing" (the program that knows is not installed), "signed_out" or
"error", each with a `detail` the page can show. Nothing is estimated: a service without a reader has no row.

ChatGPT: the sign-in's own token cannot read the plan's limits (api.openai.com reports none, checked 2026-12-05), but
the Codex CLI can, through its app server (`account/rateLimits/read`). So that is asked, when it is installed and
signed in; its numbers are those of the account Codex is signed in to.

OpenCode Go: its usage API reports the subscription's 5-hour, weekly and monthly allowances for the saved key.
"""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
import json
import os
import shutil
import subprocess
import threading
import time
import urllib.error
from pathlib import Path
from typing import Any, Callable

from freehand import __version__, session
from freehand.runtime import auth, providers

CODEX_TIMEOUT_S = 15
INSTALL_TIMEOUT_S = 300
CACHE_S = 60                    # the page may be opened often; the service is asked at most this often
CODEX_INSTALL = "npm install -g @openai/codex"
CODEX_LOGIN = "codex login"
OPENCODE_USAGE = f"{session.OPENCODE_GO_BASE}/v1/usage"
OPENCODE_CONSOLE = "https://opencode.ai/console"
OPENCODE_INFO = {"source": "OpenCode Go usage API", "manage": OPENCODE_CONSOLE, "service": "OpenCode Go plan"}
OPENCODE_TIMEOUT_S = 10
# the usage API's meters and their lengths; the monthly one follows the billing period, a month long
OPENCODE_WINDOWS = (("rolling", 300), ("weekly", 10080), ("monthly", 43200))

_cache: dict[str, tuple[float, bytes | None, dict[str, Any]]] = {}
_lock = threading.Lock()


def find_codex() -> str | None:
    """The Codex CLI: on PATH, or where npm puts global programs, which a server started from the desktop (with the
    short PATH of a graphical session) would not find by PATH alone."""
    found = shutil.which("codex")
    if found:
        return found
    places = [Path.home() / ".local" / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")]
    if os.name == "nt":
        places = [Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "npm"]
    node = shutil.which("node")
    if node:
        places.insert(0, Path(os.path.realpath(node)).parent)
    for place in places:
        if os.access(place / _program("codex"), os.X_OK):
            return str(place / _program("codex"))
    return None


def _program(name: str) -> str:
    """The file npm installs for a command: a .cmd on Windows (the file without a suffix beside it is a shell script
    that Windows cannot start)."""
    return name + ".cmd" if os.name == "nt" else name


def find_npm() -> str | None:
    found = shutil.which("npm")
    if found:
        return found
    node = shutil.which("node")
    beside = Path(os.path.realpath(node)).parent / _program("npm") if node else None
    return str(beside) if beside and os.access(beside, os.X_OK) else None


def install_codex() -> dict[str, Any]:
    """Install the Codex CLI with npm, as the person asked with the page's button. The command is fixed: nothing the
    page sends becomes part of it."""
    npm = find_npm()
    if not npm:
        return {"ok": False, "detail": "npm was not found. Install Node.js first, then try again."}
    try:
        done = subprocess.run([npm, *CODEX_INSTALL.split()[1:]], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=INSTALL_TIMEOUT_S, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {"ok": False, "detail": "The installation did not finish in time."}
    except OSError as exc:
        return {"ok": False, "detail": str(exc)[:300]}
    tail = "\n".join((done.stderr or done.stdout or "").strip().splitlines()[-6:])[:600]
    return {"ok": done.returncode == 0 and find_codex() is not None, "detail": tail}


def _rpc(command: list[str], calls: list[tuple[str, dict[str, Any] | None]], timeout: float) -> list[dict[str, Any]]:
    """Run an app server over standard input and output (a JSON object a line) and return the reply to each call."""
    proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            text=True, encoding="utf-8")
    timer = threading.Timer(timeout, proc.kill)         # a server that never answers must not hold the request
    timer.start()
    try:
        def send(obj: dict[str, Any]) -> None:
            assert proc.stdin is not None
            proc.stdin.write(json.dumps(obj) + "\n")
            proc.stdin.flush()

        def reply(want: int) -> dict[str, Any]:
            assert proc.stdout is not None
            for line in proc.stdout:
                try:
                    data = json.loads(line)
                except ValueError:
                    continue
                if isinstance(data, dict) and data.get("id") == want:
                    return data
            raise OSError("the app server closed before it answered")

        send({"id": 0, "method": "initialize", "params": {"clientInfo": {
            "name": "freehand", "title": "Freehand", "version": __version__}}})
        reply(0)
        send({"method": "initialized"})
        out = []
        for n, (method, params) in enumerate(calls, 1):
            send({"id": n, "method": method, **({"params": params} if params is not None else {})})
            out.append(reply(n))
        return out
    finally:
        timer.cancel()
        proc.kill()
        proc.wait()


def _codex_windows(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    windows = []
    for key in ("primary", "secondary"):
        w = snapshot.get(key)
        if not isinstance(w, dict) or not isinstance(w.get("usedPercent"), (int, float)):
            continue
        resets, minutes = w.get("resetsAt"), w.get("windowDurationMins")
        windows.append({"id": key, "used_percent": max(0.0, min(100.0, float(w["usedPercent"]))),
                        "minutes": int(minutes) if isinstance(minutes, (int, float)) and minutes > 0 else None,
                        "resets_at": float(resets) if isinstance(resets, (int, float)) and resets > 0 else None})
    return windows


def chatgpt() -> dict[str, Any]:
    """The ChatGPT plan's limits as the Codex CLI reports them."""
    # "service" is the name ui.service_text gives a session on this plan: how the page pairs the two
    base = {"source": "Codex CLI", "manage": auth.USAGE_URL, "service": "ChatGPT plan"}
    codex = find_codex()
    if not codex:
        return {**base, "state": "missing", "install": CODEX_INSTALL, "login": CODEX_LOGIN,
                "can_install": find_npm() is not None}
    try:
        # account/read first: it refreshes a token that has expired since Codex was last used
        _, limits = _rpc([codex, "app-server"], [("account/read", {"refreshToken": True}),
                                                 ("account/rateLimits/read", None)], CODEX_TIMEOUT_S)
    except (OSError, ValueError) as exc:
        return {**base, "state": "error", "detail": str(exc)[:200]}
    if "error" in limits:
        message = str((limits["error"] or {}).get("message") or "")
        signed_out = any(word in message.lower() for word in ("401", "unauthorized", "not logged in", "auth"))
        return {**base, "state": "signed_out" if signed_out else "error", "login": CODEX_LOGIN,
                "detail": message.splitlines()[0][:200] if message else ""}
    result = limits.get("result") or {}
    snapshot = (result.get("rateLimitsByLimitId") or {}).get("codex") or result.get("rateLimits") or {}
    windows = _codex_windows(snapshot)
    if not windows:
        return {**base, "state": "error", "detail": "Codex returned no limits for this account."}
    return {**base, "state": "ok", "plan": str(snapshot.get("planType") or ""), "windows": windows}


def _instant(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    try:                                       # fromisoformat takes a trailing Z only from Python 3.11
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def opencode_go(key: str | None) -> dict[str, Any]:
    """The OpenCode Go subscription's allowances, as its usage API reports them for this key."""
    base = OPENCODE_INFO
    if not key:
        return {**base, "state": "error", "detail": "No OpenCode API key is saved or set."}
    try:
        data = auth.get_json(OPENCODE_USAGE, key, timeout=OPENCODE_TIMEOUT_S)
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            return {**base, "state": "error", "status": 403,
                    "detail": "Access denied (HTTP 403). Check your Go subscription and API key in OpenCode Console."}
        if exc.code == 401:
            return {**base, "state": "error", "detail": "OpenCode did not accept the saved API key."}
        return {**base, "state": "error", "detail": f"HTTP {exc.code}"}
    except (OSError, ValueError) as exc:
        return {**base, "state": "error", "detail": str(exc)[:200]}
    usage = data.get("usage") if isinstance(data, dict) else None
    windows = []
    for name, minutes in OPENCODE_WINDOWS:
        meter = (usage or {}).get(name) if isinstance(usage, dict) else None
        if not isinstance(meter, dict) or not isinstance(meter.get("percent"), (int, float)):
            continue
        windows.append({"id": name, "minutes": minutes, "used_percent": max(0.0, min(100.0, float(meter["percent"]))),
                        "resets_at": _instant(meter.get("resetsAt"))})
    if not windows:
        return {**base, "state": "error", "detail": "OpenCode returned no allowances for this key."}
    return {**base, "state": "ok", "windows": windows}


INSTALLERS: dict[str, Callable[[], dict[str, Any]]] = {"chatgpt": install_codex}


def install(service: str) -> dict[str, Any]:
    """Install the program that reports *service*'s limits, then forget what was read before it was there."""
    installer = INSTALLERS.get(service)
    if installer is None:
        return {"ok": False, "detail": "Nothing to install for this service."}
    result = installer()
    with _lock:
        _cache.pop(service, None)
    return result


def read(service: str, fresh: bool = False, *, key_env: str | None = None) -> dict[str, Any] | None:
    """Read cached limits. For an active Go connection, *key_env* names its credential and enables 403 reporting."""
    if service not in ("chatgpt", "opencode-go"):
        return None
    go = service == "opencode-go"
    key = None
    if go:
        try:
            key = providers.request_key(key_env or session.SERVICES[service]["api_key_env"])
        except auth.NeedLogin as exc:
            return {**OPENCODE_INFO, "state": "error", "detail": str(exc), "checked": time.time()}
    key_id = sha256(key.encode()).digest() if key else None
    now = time.time()
    with _lock:
        hit = _cache.get(service)
    if hit and not fresh and now - hit[0] < CACHE_S and hit[1] == key_id:
        value = hit[2]
    else:
        raw = opencode_go(key) if go else chatgpt()
        value = {**raw, "checked": now}
        with _lock:
            _cache[service] = (now, key_id, value)
    # The shared key may belong to a Zen-only user, even though credentials() lists it for both services.
    if go and key_env is None and value.get("status") == 403:
        return None
    return value
