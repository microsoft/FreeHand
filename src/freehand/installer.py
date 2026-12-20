"""Runs an automatic update. A session that has ended turns its own process into this program (updates.install), so no
thread of it can go on using files that are being replaced. Run by path, and standard library only, for the same reason.

    installer.py wait LOCK LIMIT LATEST TRIED LOG HOME COMMAND...   in the terminal: start it and say how it went
    installer.py guard LIMIT COMMAND...                             in the background: run it, at most LIMIT seconds
"""
from __future__ import annotations

import fcntl
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def _ping(path: Path) -> bool:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            s.connect(str(path))
            s.sendall(b'{"op":"ping"}\n')
            s.shutdown(socket.SHUT_WR)
            data = b""
            while not data.endswith(b"\n"):
                chunk = s.recv(4096)
                if not chunk:
                    break
                data += chunk
        reply = json.loads(data.decode("utf-8", "replace"))
        return isinstance(reply, dict) and reply.get("ok") is True
    except (OSError, ValueError):
        return False


def _stop(path: Path) -> bool:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            s.connect(str(path))
            s.sendall(b'{"op":"stop"}\n')
            s.shutdown(socket.SHUT_WR)
            while s.recv(4096):
                pass
        return True
    except OSError:
        return False


def _stop_idle_daemons(home: str) -> bool:
    """Ask idle persistent MCP daemons to exit, freeing the installation lock. Active daemons are left running."""
    uid = os.getuid() if hasattr(os, "getuid") else 0
    sockets: list[Path] = []
    mcp_dir = Path(home) / "mcp"
    if mcp_dir.is_dir():
        sockets += list(mcp_dir.glob("*.sock"))
    sockets += list(Path(tempfile.gettempdir()).glob(f"fh-mcp-{uid}-*.sock"))
    found = False
    for path in sockets:
        if _ping(path):
            found = True
            _stop(path)
    return found


def _acquire(lock: int, home: str) -> bool:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        if not _stop_idle_daemons(home):
            return False
        deadline = time.time() + 5.0                  # a daemon may wait for its MCP server to exit
        while time.time() < deadline:
            time.sleep(0.05)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            except BlockingIOError:
                pass
        return False


def wait(lock: str, limit: str, latest: str, tried: str, log: str, home: str, *command: str) -> None:
    try:
        # Given up first: some systems keep a share that cannot be made exclusive, and two sessions that end together
        # would then refuse each other.
        fcntl.flock(int(lock), fcntl.LOCK_UN)
        if not _acquire(int(lock), home):
            print(f"Freehand {latest} was not installed: another Freehand is using this installation")
            return
    except OSError as exc:
        Path(tried).touch()
        print(f"Freehand {latest} was not installed: its folder cannot be locked ({exc}). Run: freehand update")
        return
    try:
        try:
            tried_today = 0 <= time.time() - Path(tried).stat().st_mtime < 24 * 3600
        except OSError:
            tried_today = False
        if tried_today:
            return
        Path(tried).touch()
        with open(log, "wb") as out:                 # its own session: the installer does not get the Ctrl-C
            guard = subprocess.Popen([sys.executable, "-I", __file__, "guard", limit, *command],
                                     cwd=str(Path(log).resolve().parent), stdin=subprocess.DEVNULL, stdout=out,
                                     stderr=subprocess.STDOUT, start_new_session=True, pass_fds=(int(lock),))
            os.close(int(lock))                      # the guard holds the lock alone; a stopped waiter cannot keep it
    except OSError as exc:
        print(f"Freehand {latest} was not installed ({exc}). Run: freehand update")
        return
    try:
        print(f"Installing Freehand {latest} · Ctrl-C stops waiting for it", flush=True)
        code = guard.wait()
    except KeyboardInterrupt:
        print(f"The update goes on in the background · log: {log}")
        return
    print("The update finished" if code == 0 else f"The update failed (exit {code})", f"· log: {log}")


def guard(limit: str, *command: str) -> None:
    """Holds the lock for the installer, also once the terminal is gone. One that hangs, on a download or a Git clone
    for instance, is killed with everything it started, so that Freehand can start again."""
    try:
        sys.exit(subprocess.call(command, timeout=int(limit)))
    except subprocess.TimeoutExpired:
        print("Stopped: not finished after", limit, "seconds", flush=True)
        os.killpg(0, signal.SIGKILL)


if __name__ == "__main__":
    try:
        {"wait": wait, "guard": guard}[sys.argv[1]](*sys.argv[2:])
    except KeyboardInterrupt:                        # before the installer had started
        sys.exit(130)
