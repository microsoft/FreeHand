"""Starting and ending the commands the bash tool runs, on POSIX and on Windows. Standard library only.

On POSIX a command runs in a session of its own and ends with `os.killpg`. Windows has neither `os.killpg` nor
`SIGKILL`, ignores `start_new_session`, and Git Bash re-parents the processes it starts through MSYS forks, so
`taskkill /T` on the bash process can miss its children. There each command is put in a job object while still
suspended, and `TerminateJobObject` ends bash and everything it started at once.
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

_CREATE_SUSPENDED = 0x00000004
_WINDOWS: Any = None            # (ctypes, wintypes, kernel32, ntdll) or False


def windows() -> bool:
    """True on Windows. A function, so a test can pretend to run on the other platform."""
    return sys.platform == "win32"


def no_shell() -> str:
    """What the model is told when this machine has no bash to run a command in."""
    if windows():
        return ("bash: no bash was found. Install Git for Windows (https://git-scm.com/download/win) and make sure "
                "bash.exe is on PATH; the command was not run.")
    return "bash: no bash or sh executable was found on PATH; the command was not run."


def no_window() -> dict[str, Any]:
    """The subprocess keyword arguments that stop a new console window from opening on Windows.

    A console program (git, npm, a hook's shell) started by a GUI or detached process -- the desktop app's local
    service, a windowed build, a test runner -- gets a console of its own unless CreateProcess is told otherwise,
    and that console flashes for every call. POSIX needs nothing.
    """
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if windows() else 0
    return {"creationflags": flags} if flags else {}


def _is_file(path: str) -> bool:
    try:
        return os.path.isfile(path)
    except OSError:
        return False


def _is_wsl(candidate: str) -> bool:
    """C:\\Windows\\System32\\bash.exe (and its WindowsApps alias) is the WSL launcher: it runs in a Linux
    distribution, not on this machine."""
    parts = [p for p in candidate.replace("\\", "/").split("/") if p]
    return len(parts) >= 2 and parts[-2].lower() in ("system32", "sysnative", "syswow64", "windowsapps")


def _registry_bash() -> list[str]:
    """Git for Windows install folders recorded in the registry; empty off Windows or when it was never registered."""
    found: list[str] = []
    try:
        import winreg
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\GitForWindows") as key:
                    install, _ = winreg.QueryValueEx(key, "InstallPath")
            except OSError:
                continue
            found += [os.path.join(install, "bin", "bash.exe"), os.path.join(install, "usr", "bin", "bash.exe")]
    except ImportError:
        pass
    return found


def _git_bash_candidates() -> list[str]:
    found: list[str] = []

    def add(path: str | None) -> None:
        if path and path not in found and not _is_wsl(path):
            found.append(path)

    add(shutil.which("bash"))
    add(shutil.which("bash.exe"))
    git = shutil.which("git")
    if git:
        root = Path(git).resolve().parent.parent          # ...\Git\cmd\git.exe -> ...\Git
        add(str(root / "bin" / "bash.exe"))
        add(str(root / "usr" / "bin" / "bash.exe"))
    for var in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
        base = os.environ.get(var)
        if base:
            add(os.path.join(base, "Git", "bin", "bash.exe"))
            add(os.path.join(base, "Git", "usr", "bin", "bash.exe"))
    local = os.environ.get("LOCALAPPDATA")
    if local:
        add(os.path.join(local, "Programs", "Git", "bin", "bash.exe"))
        add(os.path.join(local, "Programs", "Git", "usr", "bin", "bash.exe"))
    for candidate in _registry_bash():
        add(candidate)
    add(shutil.which("sh"))
    add(shutil.which("sh.exe"))
    return found


def find_bash() -> str | None:
    """A bash (or sh) for commands: the one on PATH; on Windows also Git for Windows' bash, which a plain cmd or
    PowerShell PATH usually lacks."""
    if not windows():
        return shutil.which("bash") or shutil.which("sh")
    for candidate in _git_bash_candidates():
        if _is_file(candidate):
            return candidate
    return None


def shell_argv(cmd: str) -> list[str] | None:
    """The argv running *cmd* as `bash -lc`; None when this machine has no shell to run it in."""
    bash = find_bash()
    return None if bash is None else [bash, "-lc", cmd]


def _win32() -> Any:
    """The Win32 entry points procs uses, set up once; None when they (or job objects) are not available."""
    global _WINDOWS
    if _WINDOWS is None:
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
            kernel32.CreateJobObjectW.restype = wintypes.HANDLE
            kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
            kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
            kernel32.TerminateJobObject.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            ntdll = ctypes.WinDLL("ntdll")
            ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
            ntdll.NtResumeProcess.restype = ctypes.c_long
            _WINDOWS = (ctypes, wintypes, kernel32, ntdll)
        except (ImportError, AttributeError, OSError, ValueError):
            _WINDOWS = False
    return _WINDOWS or None


class _Job:
    """A Windows job object holding one command and every process it starts; ending the job ends all of them."""

    def __init__(self, kernel32: Any, handle: Any) -> None:
        self._kernel32 = kernel32
        self._handle = handle
        self._lock = threading.Lock()

    def _take(self) -> Any:
        with self._lock:
            handle, self._handle = self._handle, None
        return handle

    def kill(self) -> bool:
        """End the job; False when the OS refused, so the caller can try taskkill as a last resort."""
        handle = self._take()
        if not handle:
            return True
        ok = bool(self._kernel32.TerminateJobObject(handle, 1))
        self._kernel32.CloseHandle(handle)
        return ok

    def close(self) -> None:
        handle = self._take()
        if handle:
            self._kernel32.CloseHandle(handle)


def _join_job(proc: subprocess.Popen, win: Any) -> None:
    _ctypes, _wintypes, kernel32, _ntdll = win
    handle = kernel32.CreateJobObjectW(None, None)
    if not handle:
        return
    try:
        process = int(proc._handle)  # type: ignore[attr-defined]
    except (AttributeError, TypeError, ValueError):
        kernel32.CloseHandle(handle)
        return
    if not kernel32.AssignProcessToJobObject(handle, process):
        kernel32.CloseHandle(handle)         # not in a job (an IDE or sandbox job may forbid nesting): kill tree instead
        return
    proc._freehand_job = _Job(kernel32, handle)  # type: ignore[attr-defined]


def _resume(proc: subprocess.Popen, win: Any) -> None:
    _ctypes, _wintypes, _kernel32, ntdll = win
    try:
        status = ntdll.NtResumeProcess(int(proc._handle))  # type: ignore[attr-defined]
    except (AttributeError, TypeError, ValueError):
        status = -1
    if status != 0:
        release(proc)
        _kill_tree(proc)
        raise OSError(f"could not resume the command process (NTSTATUS {status & 0xFFFFFFFF:#x})")


def _kill_tree(proc: Any) -> None:
    """Best effort when no job object holds the command: taskkill finds the children it can, then the process ends."""
    try:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=10,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


def spawn(argv: list[str], **kwargs: Any) -> subprocess.Popen:
    """Start *argv* so that kill() ends everything it starts: a new session on POSIX; on Windows a process group
    inside a job object, the command created suspended and resumed only once the job holds it."""
    if not windows():
        kwargs.pop("creationflags", None)
        kwargs.setdefault("start_new_session", True)
        return subprocess.Popen(argv, **kwargs)
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    win = _win32()
    if win is None:
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | flags
        return subprocess.Popen(argv, **kwargs)
    kwargs["creationflags"] = kwargs.get("creationflags", 0) | flags | _CREATE_SUSPENDED
    proc = subprocess.Popen(argv, **kwargs)
    try:
        _join_job(proc, win)
    finally:
        _resume(proc, win)
    return proc


def kill(proc: Any) -> None:
    """End *proc* and everything it started; a command that already ended is ignored."""
    job = getattr(proc, "_freehand_job", None)
    if job is not None:
        if job.kill():
            return
        _kill_tree(proc)
        return
    if windows():
        _kill_tree(proc)
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass


def release(proc: Any) -> None:
    """Let go of the job object of a command that ended. Its leftover children are left running, as on POSIX."""
    job = getattr(proc, "_freehand_job", None)
    if job is not None:
        job.close()
        try:
            del proc._freehand_job
        except AttributeError:
            pass
