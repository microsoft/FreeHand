"""The shell that runs commands, on each platform's own terms. Standard library only.

Freehand has one tool: it runs a command in a shell. On macOS and Linux that is `bash -lc`. On Windows the same
command runs in bash when one is installed (Git for Windows, MSYS2) and in PowerShell otherwise, so that a command
written on one platform still runs on the other. The bash that Windows ships to start WSL is never used: it would
run the command against a different filesystem than the one the session works in.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any

IS_WINDOWS = os.name == "nt"

# Where Windows keeps the bash.exe that starts WSL, which is not a shell to run commands in.
_WSL_FOLDERS = ("System32", "SysWOW64")

# PowerShell 7 is preferred over the 5.1 that Windows ships, for the operators it understands.
_POWERSHELL_LOCATIONS = (
    r"C:\Program Files\PowerShell\7\pwsh.exe",
    r"C:\Program Files\PowerShell\7-preview\pwsh.exe",
)


def _wsl_launcher(path: str) -> bool:
    """True for the bash.exe or sh.exe that Windows ships to start WSL."""
    system = os.environ.get("SystemRoot") or os.environ.get("windir") or r"C:\Windows"
    try:
        resolved = os.path.normcase(os.path.realpath(path))
        for folder in _WSL_FOLDERS:
            base = os.path.normcase(os.path.realpath(os.path.join(system, folder)))
            if resolved.startswith(base + os.sep):
                return True
    except OSError:
        return False
    return False


def find(name: str) -> str | None:
    """The full path of a program on PATH, skipping the WSL launcher on Windows."""
    found = shutil.which(name)
    if found and IS_WINDOWS and _wsl_launcher(found):
        found = None
    if not found and IS_WINDOWS and name in ("bash", "sh"):
        # Check common Git for Windows installation paths
        for base in (
            r"C:\Program Files\Git",
            r"C:\Program Files (x86)\Git",
            os.environ.get("ProgramFiles", r"C:\Program Files") + r"\Git",
            os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)") + r"\Git",
        ):
            for sub in ("bin", "usr/bin"):
                candidate = os.path.join(base, sub, name + ".exe")
                if os.path.isfile(candidate) and not _wsl_launcher(candidate):
                    return candidate
    return found


def _powershell() -> str:
    found = find("pwsh") or find("powershell")
    if found:
        return found
    for location in _POWERSHELL_LOCATIONS:
        if os.path.isfile(location):
            return location
    return "powershell.exe"


def program() -> tuple[str, list[str]]:
    """The shell that runs commands and the flags that make it run one command: (program, prefix)."""
    if not IS_WINDOWS:
        return (find("bash") or find("sh") or "bash"), ["-lc"]
    return _windows_shell()


# A command that only works when the shell can start a child process. Git for Windows' bash can be installed and
# found while being unable to fork, and a shell that cannot fork runs only the simplest commands, so the shell is
# asked to start a child before it is trusted with the model's commands.
_BASH_PROBE = "echo freehand-probe=$(echo a)-$(echo b)-$(echo c)"
_BASH_EXPECTED = "freehand-probe=a-b-c"
_POWERSHELL_PROBE = "Write-Output freehand-probe"
# A broken bash takes seconds to give up on a child process, so the probe is given little time: a shell that
# answers in time works, and one that does not is passed over.
_PROBE_TIMEOUT = 1.5

_windows_choice: tuple[str, list[str]] | None = None
_windows_note: str | None = None
_windows_lock = threading.Lock()


def _win_job_create() -> int:
    if not IS_WINDOWS:
        return 0
    try:
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        return int(kernel32.CreateJobObjectW(None, None) or 0)
    except (OSError, AttributeError):
        return 0


def _win_job_assign(job: int, proc: subprocess.Popen) -> bool:
    if not job:
        return False
    try:
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel32.AssignProcessToJobObject.restype = ctypes.c_int
        return bool(kernel32.AssignProcessToJobObject(ctypes.c_void_p(job), ctypes.c_void_p(int(proc._handle))))
    except (OSError, AttributeError, ValueError):
        return False


def _win_job_close(job: int, terminate: bool) -> None:
    if not job:
        return
    try:
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        if terminate:
            kernel32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            kernel32.TerminateJobObject(ctypes.c_void_p(job), 1)
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle(ctypes.c_void_p(job))
    except (OSError, AttributeError):
        pass


def _probe(shell: str, prefix: list[str], command: str, expected: str) -> tuple[bool, bool]:
    """Return (ok, fork_failed): ok when the shell runs a child-spawning command in time without complaints."""
    # Output goes to files, not pipes (a leaked child keeps pipes open). On Windows the probe runs in a Job Object
    # so timing out a wrapper such as Git's bin/bash.exe terminates its child usr/bin/bash.exe too; an orphaned
    # MSYS bash retrying fork breaks subsequent git commands that invoke sh.exe.
    kwargs = process_group_kwargs()
    if IS_WINDOWS:
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        job = _win_job_create()
        assigned = False
        timed_out = False
        returncode: int | None = None
        proc: subprocess.Popen | None = None
        try:
            proc = subprocess.Popen(
                [shell, *prefix, command],
                stdout=out,
                stderr=err,
                stdin=subprocess.DEVNULL,
                **kwargs,
            )
            assigned = _win_job_assign(job, proc)
            try:
                returncode = proc.wait(timeout=_PROBE_TIMEOUT)
            except subprocess.TimeoutExpired:
                timed_out = True
        except (OSError, subprocess.SubprocessError):
            return False, False
        finally:
            if assigned:
                _win_job_close(job, terminate=True)
            else:
                if proc is not None and proc.poll() is None:
                    kill_group(proc, force=True)
                _win_job_close(job, terminate=False)
            if proc is not None:
                if proc.poll() is None:
                    kill_group(proc, force=True)
                try:
                    proc.wait(timeout=5)
                except subprocess.SubprocessError:
                    pass
        out.seek(0)
        stdout = out.read().decode("utf-8", "replace")
        err.seek(0)
        stderr = err.read().decode("utf-8", "replace")
    fork_failed = "dofork" in stderr or "fork:" in stderr
    if timed_out or returncode != 0 or expected not in stdout or fork_failed:
        return False, fork_failed
    return True, False


def _cache_path() -> Path:
    """Where the shell that works is remembered, in the home that only its owner can read."""
    try:
        from . import auth
    except ImportError:            # copied into a container, or loaded directly by file path
        runtime_dir = str(Path(__file__).resolve().parent)
        if runtime_dir not in sys.path:
            sys.path.insert(0, runtime_dir)
        import auth  # type: ignore[no-redef]
    return auth.home() / "shell.json"


def _cache_key(bash: str | None) -> list:
    """What the choice depends on: the bash that was found, and the file it is."""
    if not bash:
        return []
    try:
        stat = os.stat(bash)
    except OSError:
        return []
    return [bash, stat.st_mtime_ns, stat.st_size]


def _cached(key: list) -> tuple[str, list[str]] | None:
    """The shell that was found to work, when it is still the shell that is installed."""
    try:
        data = json.loads(_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if data.get("key") != key:
        return None
    shell, prefix = data.get("shell"), data.get("prefix")
    if not isinstance(shell, str) or not isinstance(prefix, list) or not all(isinstance(p, str) for p in prefix):
        return None
    if not Path(shell).exists():
        return None
    global _windows_note
    note = data.get("note")
    _windows_note = note if isinstance(note, str) else None
    return shell, prefix


def _remember(key: list, choice: tuple[str, list[str]]) -> None:
    """Keep the shell that works, so that the next process does not have to find out again."""
    temp: Path | None = None
    try:
        path = _cache_path()
        # The file is written under a process-unique name and then put in place, so that concurrent processes on
        # Windows neither collide on the temp path nor read a half-written file.
        temp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
        temp.write_text(
            json.dumps({"key": key, "shell": choice[0], "prefix": list(choice[1]), "note": _windows_note}),
            encoding="utf-8",
        )
        os.replace(temp, path)
    except (OSError, ValueError):
        if temp is not None:
            try:
                temp.unlink()
            except OSError:
                pass


def _choose_windows_shell() -> tuple[str, list[str]]:
    """The shell that runs commands on Windows: bash when it works, PowerShell otherwise."""
    global _windows_note
    bash = find("bash") or find("sh")
    key = _cache_key(bash)
    remembered = _cached(key)
    if remembered:
        return remembered
    candidates: list[tuple[str, list[str], str, str]] = []
    if bash:
        candidates.append((bash, ["-lc"], _BASH_PROBE, _BASH_EXPECTED))
        candidates.append((bash, ["-c"], _BASH_PROBE, _BASH_EXPECTED))
    candidates.append((_powershell(), ["-NoProfile", "-NonInteractive", "-Command"],
                       _POWERSHELL_PROBE, "freehand-probe"))
    skipped_bash = False
    bash_fork_failed = False
    for shell, prefix, command, expected in candidates:
        if shell == bash and bash_fork_failed:
            continue
        ok, fork_failed = _probe(shell, prefix, command, expected)
        if ok:
            if skipped_bash:
                _windows_note = "bash could not start a child process"
            _remember(key, (shell, prefix))
            return shell, prefix
        if shell == bash:
            skipped_bash = True
            if fork_failed:
                bash_fork_failed = True
    if bash:
        _windows_note = "bash is installed but could not start a child process"
        choice = (bash, ["-lc"])
    else:
        _windows_note = "no shell could be started"
        choice = (candidates[-1][0], candidates[-1][1])
    _remember(key, choice)
    return choice


def _windows_shell() -> tuple[str, list[str]]:
    """The shell for Windows, chosen once per process."""
    global _windows_choice
    if _windows_choice is None:
        with _windows_lock:
            if _windows_choice is None:
                _windows_choice = _choose_windows_shell()
    return _windows_choice


def note() -> str | None:
    """Why the shell that was chosen was chosen, when there is something to say about it."""
    if not IS_WINDOWS:
        return None
    _windows_shell()
    return _windows_note


def label() -> str:
    """How the shell is named where the model reads it: `bash -lc` on POSIX, `powershell -Command` on Windows."""
    shell, prefix = program()
    if prefix in (["-lc"], ["-c"]):
        return f"{Path(shell).name} {' '.join(prefix)}"
    return f"{Path(shell).name} -Command"


def command_argv(command: str) -> list[str]:
    """The argv that runs one command in the platform's shell."""
    shell, prefix = program()
    if prefix in (["-lc"], ["-c"]):
        return [shell, *prefix, command]
    # PowerShell exits 0 for a script that ran, whatever the command inside it returned. The exit code is what
    # the model needs to see, so it is asked for by name; a newline keeps a trailing comment from swallowing it.
    return [shell, *prefix, command + "\nexit $LASTEXITCODE"]


def is_bash() -> bool:
    """True when commands run in bash, so that the model is told about bash syntax and not another shell's."""
    return program()[1] in (["-lc"], ["-c"])


def detached_hint() -> str:
    """How a command that keeps running is started, in the syntax of the shell that runs it."""
    if is_bash():
        return "nohup CMD > LOG 2>&1 &"
    return "Start-Process CMD -RedirectStandardOutput LOG -RedirectStandardError LOG"


def process_group_kwargs() -> dict[str, Any]:
    """Popen keywords that put the command in a process group of its own, so that it can be stopped as a whole."""
    if IS_WINDOWS:
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    return {"start_new_session": True}


def detached_kwargs() -> dict[str, Any]:
    """Popen keywords for a background process that outlives the one that started it."""
    if IS_WINDOWS:
        flags = (getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                 | getattr(subprocess, "DETACHED_PROCESS", 0)
                 | getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return {"creationflags": flags}
    return {"start_new_session": True}


def _taskkill(pid: int, force: bool) -> None:
    args = ["taskkill", "/PID", str(pid), "/T"]
    if force:
        args.append("/F")
    try:
        subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    except OSError:
        pass


def kill_group(proc: Any, force: bool = True) -> None:
    """Stop a command and everything it started."""
    if proc is None or proc.poll() is not None:
        return
    if IS_WINDOWS:
        _taskkill(proc.pid, force)
        if proc.poll() is None and force:
            try:
                proc.kill()
            except OSError:
                pass
        return
    import signal
    try:
        os.killpg(proc.pid, signal.SIGKILL if force else signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def stop_group(proc: Any, timeout: float = 2.0) -> None:
    """Stop a command and everything it started, the way a person pressing Ctrl-C would."""
    if proc is None or proc.poll() is not None:
        return
    kill_group(proc, force=False)
    try:
        proc.wait(timeout=timeout)
        return
    except subprocess.TimeoutExpired:
        pass
    kill_group(proc, force=True)
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        pass
