"""The environment child processes get (`shell_environment_policy`). Standard library only.

Freehand does not sandbox commands, so this is not a security boundary; it keeps API keys and tokens out of commands
for people who ask for that, so the model does not see them in a command's output by accident.
"""
from __future__ import annotations

import fnmatch
import os
import sys
from typing import Any

CORE_ENV = {"HOME", "LANG", "LC_ALL", "LC_CTYPE", "LOGNAME", "PATH", "SHELL", "TERM", "TMPDIR", "USER", "TZ",
            "FREEHAND_HOME", "FREEHAND_SESSION"}
DEFAULT_ENV_EXCLUDES = ("*KEY*", "*SECRET*", "*TOKEN*")


def _inside(path: str, root: str) -> bool:
    # A relative entry is resolved by the loader against cwd, not against the bundle root. Bare LD_PRELOAD names
    # such as libfoo.so must survive even when the process happens to run inside a bundle.
    if not os.path.isabs(path):
        return False
    try:
        return os.path.commonpath((os.path.realpath(path), root)) == root
    except ValueError:
        return False


def _bundle_roots(env: dict[str, str]) -> list[str]:
    roots: list[str] = []
    appdir = env.get("APPDIR")
    if appdir:
        roots.append(os.path.realpath(appdir))
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if isinstance(meipass, str) and meipass:
            root = os.path.realpath(meipass)
            if root not in roots:
                roots.append(root)
    return roots


def clean_bundle_env(env: dict[str, str]) -> dict[str, str]:
    """Drop library paths that belong to a mounted AppImage or a frozen Python bundle.

    An AppImage prepends its payload to LD_LIBRARY_PATH, and PyInstaller prepends ``sys._MEIPASS`` in every frozen
    Linux build (AppImage, deb, rpm and unpacked). A system binary started from that environment then loads the
    bundle's older libraries; the 0.1.5 AppImage ships readline 8.2, for example, and system bash 5.3 aborts with
    "undefined symbol: rl_print_keybinding" before it can run a command. Only entries inside a bundle root are
    removed, so a person's own library paths survive.

    LD_LIBRARY_PATH_ORIG is cleaned too: nested frozen processes overwrite it with the already-polluted value, so
    restoring it would reintroduce the bundle path, while filtering its absolute entries works at every depth.
    """
    out = dict(env)
    roots = _bundle_roots(out)
    if not roots:
        return out
    for key in ("LD_LIBRARY_PATH", "LD_LIBRARY_PATH_ORIG", "LD_PRELOAD", "LD_AUDIT"):
        value = out.get(key)
        if not value:
            continue
        if key == "LD_PRELOAD":
            parts = value.replace(os.pathsep, " ").split()
            separator = " "
        else:
            parts = value.split(os.pathsep)
            separator = os.pathsep
        kept = [part for part in parts if part and not any(_inside(part, root) for root in roots)]
        if kept:
            out[key] = separator.join(kept)
        else:
            out.pop(key, None)
    return out


def filter_env(env: dict[str, str], env_policy: dict[str, Any] | None = None) -> dict[str, str]:
    """Subprocess environment filtering according to `shell_environment_policy`.

    Defaults to inherit="all" with ignore_default_excludes=True so user workflows keep working out of the box;
    setting ignore_default_excludes=False drops variables matching *KEY*, *SECRET*, *TOKEN* (case-insensitive).
    """
    out = clean_bundle_env(env)
    if not isinstance(env_policy, dict) or not env_policy:
        return out
    inherit = str(env_policy.get("inherit") or "all").lower()
    if inherit == "none":
        out = {}
    elif inherit == "core":
        out = {k: v for k, v in out.items() if k in CORE_ENV}
    ignore_defaults = env_policy.get("ignore_default_excludes", True)
    excludes = list(DEFAULT_ENV_EXCLUDES) if ignore_defaults is False else []
    excludes += [str(p) for p in (env_policy.get("exclude") or []) if isinstance(p, str)]
    if excludes:
        pats = [p.upper() for p in excludes]
        out = {k: v for k, v in out.items() if not any(fnmatch.fnmatchcase(k.upper(), p) for p in pats)}
    only = [str(p).upper() for p in (env_policy.get("include_only") or []) if isinstance(p, str)]
    if only:
        out = {k: v for k, v in out.items() if any(fnmatch.fnmatchcase(k.upper(), p) for p in only)}
    for k, v in (env_policy.get("set") or {}).items():
        if isinstance(k, str) and v is not None:
            out[k] = str(v)
    return out
