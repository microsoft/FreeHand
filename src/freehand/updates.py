"""Newer releases: a daily check in the background, one line in the terminal, and the update itself when the person
set `"auto_update": true`. Only the interactive terminal session calls this; headless runs never do."""
from __future__ import annotations

import atexit
import hashlib
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

import freehand
from freehand import __version__, cli, installation, session
from freehand.runtime import auth, pylaunch

INDEX = f"https://pypi.org/pypi/{cli.DIST}/json"
DAY_S = 24 * 3600
MAX_VERSION_LENGTH = 128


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


def _state() -> dict[str, Any]:
    """What the last check left: {"checked": time, "latest": version}."""
    try:
        data = json.loads((auth.home() / "update.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(**changes: Any) -> None:
    with session._settings_lock():
        session._atomic_write_json(auth.home() / "update.json", {**_state(), **changes})


def _within_a_day(at: Any) -> bool:
    return isinstance(at, (int, float)) and 0 <= time.time() - at < DAY_S


def _checked_today(state: dict[str, Any]) -> bool:
    return _within_a_day(state.get("checked"))


def _claim_check() -> bool:
    """Take today's check. One of several sessions gets it: the lock covers the look and the write."""
    with session._settings_lock():
        state = _state()
        if _checked_today(state):
            return False
        session._atomic_write_json(auth.home() / "update.json", {**state, "checked": time.time()})
        return True


def _installation_id() -> str:
    return hashlib.sha256(os.fsencode(str(installation.folder()))).hexdigest()[:16]


def _tried() -> Path:
    """Touched when an update of this installation is tried: several installations can share one home."""
    return auth.home() / f"update-{_installation_id()}.tried"


def _log() -> Path:
    """This installation's last automatic update log: several installations can share one home."""
    return auth.home() / f"update-{_installation_id()}.log"


def _tried_today() -> bool:
    try:
        return _within_a_day(_tried().stat().st_mtime)
    except OSError:
        return False


def _command(release: str | None = None) -> list[str] | None:
    where = Path(sys.prefix), Path(freehand.__file__)
    return cli.update_command(*where) if release is None else cli.update_command(*where, release)


def enabled() -> bool:
    """Not turned off by the person, and not a source checkout, which `freehand update` cannot upgrade."""
    return (session.load_settings().get("update_check") is not False
            and not os.environ.get("FREEHAND_NO_UPDATE_CHECK")
            and _command() is not None)


def auto() -> bool:
    """Whether to install too. Not on Windows, which has no lock here and cannot replace a running launcher; nor for
    an installation that follows a source, which is only notified."""
    return (sys.platform != "win32" and session.load_settings().get("auto_update") is True and enabled()
            and _command(newer() or "0") is not None)


def newer(*, require_fresh: bool = False) -> str | None:
    """The latest release the last check saw, when it is newer than this one."""
    state = _state()
    if require_fresh and not _within_a_day(state.get("confirmed")):
        return None
    latest = state.get("latest")
    found, current = _version(latest), _version(__version__)
    return latest if found and current and found > current else None


def check_later() -> threading.Thread | None:
    """Ask for the latest release in the background, at most once a day. The next start shows what it finds."""
    if not enabled() or _checked_today(_state()):
        return None

    def work() -> None:
        try:
            if not _claim_check():
                return
            with urllib.request.urlopen(INDEX, timeout=10) as resp:
                latest = json.load(resp)["info"]["version"]
            if _version(latest):
                _save(latest=latest, confirmed=time.time())
        except Exception:  # noqa: BLE001  (offline, or an index that answers something else: the next day asks again)
            pass
    thread = threading.Thread(target=work, name="freehand-update-check", daemon=True)
    thread.start()
    return thread


def notice() -> str | None:
    """The line for the start of a session."""
    latest = newer()
    if latest is None or not enabled():
        return None
    if auto() and newer(require_fresh=True) == latest and not _tried_today():
        return f"Freehand {latest} is available and will be installed when this session ends"
    return f"Freehand {latest} is available: freehand update"


def _trusted_entry(entry: str, cwd: str) -> bool:
    """An absolute PATH entry that is neither the current folder nor inside it."""
    if not entry or not os.path.isabs(entry):
        return False
    absolute = os.path.abspath(entry)
    real = os.path.realpath(entry)
    if absolute == cwd or real == cwd:
        return False
    if cwd == os.path.abspath(os.sep):
        return True
    for path in (absolute, real):
        try:
            if os.path.commonpath([cwd, path]) == cwd:
                return False
        except ValueError:
            pass
    return True


def _trusted_which(name: str) -> str | None:
    """Resolve an installer command from absolute PATH entries outside the current folder."""
    if os.path.isabs(name):
        return shutil.which(name)
    if not name or os.path.basename(name) != name:
        return None
    raw = os.environ.get("PATH", os.defpath)
    cwd = os.path.realpath(os.getcwd())
    trusted = [entry for entry in raw.split(os.pathsep) if _trusted_entry(entry, cwd)]
    return shutil.which(name, path=os.pathsep.join(trusted)) if trusted else None


def install() -> None:
    """With auto_update on, update and say how it went. Called once the session has ended, and does not return when
    there is something to install: Freehand imports modules as it needs them, so replacing its files under a run, or
    under a thread the session left behind, would mix two versions. Nothing is installed while another Freehand runs
    from the same files, and one that starts meanwhile waits for the installer."""
    latest = newer(require_fresh=True)
    if latest is None or not auto() or _tried_today():
        return
    cmd = _command(latest)
    if cmd is None:
        return
    # `python -m pip` must not import from the working directory or PYTHONPATH.
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    if cmd[:3] == [sys.executable, "-m", "pip"]:
        cmd = pylaunch.module_command("pip", *cmd[3:])
    try:
        executable = _trusted_which(cmd[0])
        if executable is None:
            raise FileNotFoundError(f"{cmd[0]} is not on PATH")
        cmd[0] = os.path.abspath(executable)
        lock = installation.held()
        os.set_inheritable(lock, True)
        program = Path(__file__).with_name("installer.py")
        _become([sys.executable, "-I", str(program), "wait", str(lock), str(installation.LIMIT_S), latest,
                 str(_tried()), str(_log()), str(auth.home()), *cmd], env)
    except OSError as exc:
        _tried().touch()
        print(f"Freehand {latest} was not installed ({exc}). Run: freehand update")


def _become(argv: list[str], env: dict[str, str]) -> None:
    """End this process here, all its threads included, and run *argv* in its place."""
    atexit._run_exitfuncs()                          # exec skips them, and one stops the Copilot adapter
    sys.stdout.flush()
    sys.stderr.flush()
    os.execve(argv[0], argv, env)
