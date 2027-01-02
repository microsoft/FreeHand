"""Daily checks, startup notices and background release updates for interactive terminals."""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

import freehand
from freehand import __version__, cli, session
from freehand.runtime import auth

INDEX = f"https://pypi.org/pypi/{cli.DIST}/json"
COMPARE = "https://api.github.com/repos/microsoft/FreeHand/compare"
DAY_S = 24 * 3600
MAX_VERSION_LENGTH = 128


def channel(settings: dict[str, Any] | None = None) -> str:
    if settings is None:
        settings = session.load_settings()
    return "main" if settings.get("update_channel") == "main" else "release"


def _version(text: Any) -> tuple[int, ...] | None:
    """A final release as numbers; None for anything else, which is then neither compared nor shown."""
    if not isinstance(text, str) or len(text) > MAX_VERSION_LENGTH:
        return None
    if not re.fullmatch(r"[0-9]+(\.[0-9]+)+", text):
        return None
    parts = [int(part) for part in text.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _commit(value: Any) -> str | None:
    return value.lower() if isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{40}", value) else None


def _installed_commit() -> str | None:
    origin = cli.install_origin()
    url, vcs = origin.get("url"), origin.get("vcs_info")
    # Never send a private fork's commit to GitHub.
    if not isinstance(url, str) or not isinstance(vcs, dict) or vcs.get("vcs") != "git":
        return None
    repo = url.lower().removeprefix("git+").rstrip("/").removesuffix(".git")
    if repo != cli.SOURCE.removeprefix("git+").lower():
        return None
    return _commit(vcs.get("commit_id"))


def _cache(selected: str) -> Path:
    # Switching channels should neither show the other notice nor postpone the first check.
    return auth.home() / ("update-main.json" if selected == "main" else "update.json")


def _state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _checked_today(state: dict[str, Any]) -> bool:
    at = state.get("checked")
    return isinstance(at, (int, float)) and 0 <= time.time() - at < DAY_S


def _claim_check(path: Path) -> bool:
    """Take today's check. One of several sessions gets it: the lock covers the look and the write."""
    with session._settings_lock():
        state = _state(path)
        if _checked_today(state):
            return False
        session._atomic_write_json(path, {**state, "checked": time.time()})
        return True


def enabled() -> bool:
    """Not turned off by the person, and not a source checkout, which `freehand update` cannot upgrade."""
    return (session.load_settings().get("update_check") is not False
            and not os.environ.get("FREEHAND_NO_UPDATE_CHECK")
            and cli.update_command(Path(sys.prefix), Path(freehand.__file__)) is not None)


def newer(selected: str | None = None) -> str | None:
    """The release or commit the last check found, if it is newer than this build."""
    selected = selected or channel()
    state = _state(_cache(selected))
    latest = state.get("latest")
    if selected == "main":
        tip = _commit(latest)
        base = _commit(state.get("base"))
        return tip if tip and base and tip != base and base == _installed_commit() else None
    found, current = _version(latest), _version(__version__)
    return latest if found and current and found > current else None


def _check_main(path: Path) -> None:
    base = _installed_commit()
    if not base or not _claim_check(path):
        return
    # A different tip alone could also mean the installed commit is ahead or history diverged.
    with urllib.request.urlopen(f"{COMPARE}/{base}...main", timeout=10) as resp:
        result = json.load(resp)
    latest = _commit(result["commits"][-1]["sha"]) if result["status"] == "ahead" else None
    with session._settings_lock():
        session._atomic_write_json(path, {**_state(path), "base": base, "latest": latest})


def _check_release(path: Path) -> None:
    if not _claim_check(path):
        return
    with urllib.request.urlopen(INDEX, timeout=10) as resp:
        latest = json.load(resp)["info"]["version"]
    found, current = _version(latest), _version(__version__)
    if not found:
        return
    with session._settings_lock():
        session._atomic_write_json(path, {**_state(path), "latest": latest})
    if current and found > current:
        from freehand import managed
        if managed.enabled():
            managed.start(latest)
        elif managed.allowed():
            from freehand import pip_updates
            if pip_updates.installation():
                pip_updates.start(latest)


def check_later(*, stop: threading.Event | None = None) -> threading.Thread | None:
    """Check once, or keep checking daily until the interactive session ends."""
    def due() -> bool:
        return not _checked_today(_state(_cache(channel())))

    if not enabled() or (stop is None and not due()):
        return None

    def check() -> None:
        try:
            selected = channel()
            path = _cache(selected)
            if selected == "main":
                _check_main(path)
            else:
                _check_release(path)
        except Exception:  # noqa: BLE001  (offline, or an unexpected response: the next day asks again)
            pass

    def work() -> None:
        check()
        # A full-day monotonic wait can miss time spent asleep. The shared timestamp and lock, not this
        # wake-up interval, decide when one of the running terminals can check again.
        while stop is not None and not stop.wait(15 * 60):
            if not enabled():
                return
            if due():
                check()

    thread = threading.Thread(target=work, name="freehand-update-check", daemon=True)
    thread.start()
    return thread


def notice() -> str | None:
    """The line for the start of a session."""
    if not enabled():
        return None
    selected = channel()
    latest = newer(selected)
    if not latest:
        return None
    if selected == "main":
        return f"Freehand main has a newer commit ({latest[:8]}): freehand update"
    return f"Freehand {latest} is available: freehand update"
