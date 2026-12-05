"""Cross-platform process-tree termination for the one bash tool.

Standard library only, Python 3.9-compatible: this module also runs inside task containers.
"""

from __future__ import annotations

import os
import signal
import subprocess
from typing import Any

# Windows has no SIGKILL in the signal module. taskkill /F is its equivalent.
SIGKILL = getattr(signal, "SIGKILL", 9)
SIGTERM = getattr(signal, "SIGTERM", 15)


def _taskkill(pid: int, sig: int) -> None:
    """Terminate a Windows process and its descendants with taskkill."""
    argv = ["taskkill", "/T", "/F", "/PID", str(pid)]
    try:
        subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        # Fall back to killing only the parent when taskkill is unavailable.
        try:
            os.kill(pid, sig)
        except OSError:
            pass


def kill_process_tree(proc: Any, sig: int | None = None) -> None:
    """Kill *proc* and its children. Safe to call when the process already exited.

    On POSIX the command runs in its own session (start_new_session=True), so the
    whole group is killed with killpg. On Windows there is no killpg: taskkill /T
    walks the process tree instead.
    """
    sig = sig if sig is not None else SIGKILL
    if hasattr(os, "killpg") and os.name != "nt":
        try:
            os.killpg(proc.pid, sig)
            return
        except (ProcessLookupError, PermissionError, OSError):
            return
    if os.name == "nt":
        _taskkill(proc.pid, sig)
        return
    try:
        os.kill(proc.pid, sig)
    except OSError:
        pass
