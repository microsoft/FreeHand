"""Opt-in OCI command executor.

Commands run in one disposable, unprivileged container per agent process. Only the
configured workspace is mounted; the container root filesystem is read-only.
This is defense in depth, not a complete defense against a hostile container runtime
or malicious content deliberately written into the mounted workspace.
"""
from __future__ import annotations

import atexit
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path


class OCIError(RuntimeError):
    """The requested OCI execution boundary could not be established."""


class OCIExecutor:
    def __init__(self, *, workdir: str, image: str = "python:3.12",
                 network: str = "none", runtime: str | None = None) -> None:
        self.workdir = Path(workdir).expanduser().resolve()
        self.image = image.strip()
        if (not self.image or not self.image[0].isalnum()
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@+-_]{0,254}", self.image)):
            raise OCIError("oci_image must be a valid image reference and may not begin with an option")
        if network not in {"none", "bridge"}:
            raise OCIError("oci_network must be 'none' or 'bridge'")
        self.network = network
        self.runtime = runtime or shutil.which("docker") or shutil.which("podman")
        if not self.runtime:
            raise OCIError("OCI mode requires Docker or Podman; no host command was run")
        if not self.workdir.is_dir():
            raise OCIError(f"workspace does not exist or is not a directory: {self.workdir}")
        self.name = "freehand-" + uuid.uuid4().hex[:16]
        self.started = False
        atexit.register(self.close)

    def _remove_failed_start(self) -> None:
        # A timed-out run -d may have created the named container before the
        # client timed out. Remove it by its unpredictable name to avoid leaks.
        try:
            subprocess.run([self.runtime, "rm", "-f", self.name], check=False,
                           capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            pass

    def _start(self) -> None:
        if self.started:
            return
        uid = getattr(os, "getuid", lambda: 1000)()
        gid = getattr(os, "getgid", lambda: 1000)()
        args = [
            self.runtime, "run", "-d", "--rm", "--name", self.name,
            "--network", self.network,
            "--read-only",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=256m",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--pids-limit", "128",
            "--memory", "2g",
            "--cpus", "2",
            "--user", f"{uid}:{gid}",
            "--env", "HOME=/tmp",
            "--env", "TMPDIR=/tmp",
            "--volume", f"{self.workdir}:/workspace:rw",
            "--workdir", "/workspace",
            self.image, "/bin/sh", "-lc",
            "test -x /bin/bash && command -v setsid >/dev/null && exec sleep infinity",
        ]
        try:
            result = subprocess.run(args, check=False, capture_output=True, text=True, timeout=180)
        except (OSError, subprocess.TimeoutExpired) as exc:
            self._remove_failed_start()
            raise OCIError(f"could not start OCI container or required /bin/bash, setsid, sleep tools: {exc}") from exc
        if result.returncode:
            detail = (result.stderr or result.stdout or "unknown OCI runtime error").strip()
            self._remove_failed_start()
            raise OCIError(f"could not start isolated container (image must provide /bin/bash, setsid and sleep): {detail[:1200]}")
        self.started = True

    def command(self, command: str) -> list[str]:
        """Return argv for docker/podman exec; no shell interpolation is used by the host."""
        self._start()
        wrapper = (
            'setsid /bin/bash -lc "$1" & child=$!; '
            'printf "%s" "$child" > /tmp/freehand-active-pgid; '
            'wait "$child"; rc=$?; rm -f /tmp/freehand-active-pgid; exit "$rc"'
        )
        return [
            self.runtime, "exec", "--workdir", "/workspace",
            "--env", "HOME=/tmp", "--env", "TMPDIR=/tmp",
            self.name, "/bin/bash", "-lc", wrapper, "freehand-oci", command,
        ]

    def cancel(self) -> None:
        """Kill the active command process group inside the container, if one is recorded."""
        if not self.started:
            return
        script = (
            'if [ -r /tmp/freehand-active-pgid ]; then '
            'p=$(cat /tmp/freehand-active-pgid); '
            'case "$p" in ""|*[!0-9]*) exit 0;; esac; '
            'kill -KILL -- "-$p" 2>/dev/null || true; fi'
        )
        try:
            subprocess.run([self.runtime, "exec", self.name, "/bin/bash", "-lc", script],
                           check=False, capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass

    def close(self) -> None:
        if not self.started:
            return
        self.started = False
        try:
            subprocess.run([self.runtime, "stop", "--time", "2", self.name],
                           check=False, capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            # The runtime may already be stopped; cleanup must not mask the session result.
            pass
