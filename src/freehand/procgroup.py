"""Process-group helpers that work on POSIX and Windows."""
from __future__ import annotations

import os
import signal
import subprocess
from typing import Any


def new_group_kwargs() -> dict[str, Any]:
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def detached_kwargs() -> dict[str, Any]:
    """Popen arguments for a child that outlives its parent."""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | 0x00000008 | 0x08000000}
    return {"start_new_session": True}


def kill_group(p: "subprocess.Popen", sig: int | None = None) -> None:
    """Kill a process and its children: taskkill /T on Windows, killpg elsewhere (default SIGKILL)."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
        return
    os.killpg(p.pid, sig if sig is not None else signal.SIGKILL)
