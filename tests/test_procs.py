"""Command startup and stopping on POSIX and on Windows: the Windows parts run against fakes everywhere, and the
real job-object path runs on Windows."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

import pytest

from freehand.runtime import procs


def norm(path):
    return path.replace("\\", "/").lower()


def test_posix_takes_bash_or_sh_from_path(monkeypatch):
    monkeypatch.setattr(procs, "windows", lambda: False)
    monkeypatch.setattr(procs.shutil, "which", lambda name: "/usr/bin/sh" if name == "sh" else None)
    assert procs.find_bash() == "/usr/bin/sh"
    assert procs.shell_argv("echo hi") == ["/usr/bin/sh", "-lc", "echo hi"]


def test_windows_finds_git_bash_when_path_has_none(monkeypatch):
    monkeypatch.setattr(procs, "windows", lambda: True)
    monkeypatch.setattr(procs.shutil, "which", lambda name: None)
    monkeypatch.setattr(procs, "_registry_bash", lambda: [])
    monkeypatch.setattr(procs, "_is_file", lambda p: norm(p) == "c:/pf/git/usr/bin/bash.exe")
    monkeypatch.setenv("ProgramFiles", r"C:\PF")
    for var in ("ProgramW6432", "ProgramFiles(x86)", "LOCALAPPDATA"):
        monkeypatch.delenv(var, raising=False)
    assert norm(procs.find_bash()) == "c:/pf/git/usr/bin/bash.exe"
    assert procs.shell_argv("echo hi")[1:] == ["-lc", "echo hi"]


def test_windows_does_not_take_the_wsl_launcher_for_a_shell(monkeypatch):
    monkeypatch.setattr(procs, "windows", lambda: True)
    launcher = r"C:\Windows\System32\bash.exe"
    monkeypatch.setattr(procs.shutil, "which", lambda name: launcher if name in ("bash", "bash.exe") else None)
    monkeypatch.setattr(procs, "_registry_bash", lambda: [])
    monkeypatch.setattr(procs, "_is_file", lambda p: True)
    for var in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)", "LOCALAPPDATA"):
        monkeypatch.delenv(var, raising=False)
    assert procs.find_bash() is None
    assert procs.shell_argv("echo hi") is None


def test_windows_without_bash_says_where_to_get_it(monkeypatch):
    monkeypatch.setattr(procs, "windows", lambda: True)
    assert "Git for Windows" in procs.no_shell()
    monkeypatch.setattr(procs, "windows", lambda: False)
    assert "PATH" in procs.no_shell()


def test_posix_spawn_starts_its_own_session_and_kill_ends_the_group(monkeypatch):
    calls = []

    class FakePopen:
        pid = 4242

        def __init__(self, argv, **kwargs):
            calls.append((argv, kwargs))

    monkeypatch.setattr(procs, "windows", lambda: False)
    monkeypatch.setattr(procs.subprocess, "Popen", FakePopen)
    proc = procs.spawn(["/bin/bash", "-lc", "sleep 9"])
    assert calls[0][1]["start_new_session"] is True
    groups = []
    monkeypatch.setattr(procs.os, "killpg", lambda pid, sig: groups.append((pid, sig)), raising=False)
    monkeypatch.setattr(procs.signal, "SIGKILL", 9, raising=False)       # absent on a Windows test host
    procs.kill(proc)
    assert groups == [(4242, signal.SIGKILL)]


def test_windows_spawn_asks_for_its_own_process_group(monkeypatch):
    calls = []

    class FakePopen:
        pid = 7

        def __init__(self, argv, **kwargs):
            calls.append(kwargs)

    monkeypatch.setattr(procs, "windows", lambda: True)
    monkeypatch.setattr(procs, "_win32", lambda: None)
    monkeypatch.setattr(procs.subprocess, "Popen", FakePopen)
    procs.spawn(["C:/Git/bin/bash.exe", "-lc", "echo hi"])
    assert "creationflags" in calls[0] and not calls[0].get("start_new_session")


def test_no_window_hides_console_children_only_on_windows(monkeypatch):
    monkeypatch.setattr(procs, "windows", lambda: False)
    assert procs.no_window() == {}
    monkeypatch.setattr(procs, "windows", lambda: True)
    monkeypatch.setattr(procs.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    assert procs.no_window() == {"creationflags": 0x08000000}


def test_git_and_panel_commands_do_not_open_consoles_on_windows(tmp_path, monkeypatch):
    # A detached or GUI parent that starts git without CREATE_NO_WINDOW gets a console window for every call;
    # the sidebar poll and the workbench panels run git all the time, so those windows would keep flashing.
    from freehand import session, workbench
    monkeypatch.setattr(procs, "windows", lambda: True)
    monkeypatch.setattr(procs.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    seen = []

    def fake_run(argv, **kwargs):
        seen.append(kwargs)
        return subprocess.CompletedProcess(argv, 0, stdout=str(tmp_path) + "\n", stderr="")

    monkeypatch.setattr(procs.subprocess, "run", fake_run)
    assert session.git_root(tmp_path) == tmp_path
    workbench.run(tmp_path, ["git", "status", "--porcelain"])
    assert len(seen) == 2
    assert all(kwargs["creationflags"] == 0x08000000 for kwargs in seen)


def test_kill_without_a_job_tries_taskkill_before_the_process(monkeypatch):
    calls = []

    class FakeProc:
        pid = 99

        def kill(self):
            calls.append("process")

    monkeypatch.setattr(procs, "windows", lambda: True)
    monkeypatch.setattr(procs.subprocess, "run", lambda argv, **kwargs: calls.append(argv[0]))
    procs.kill(FakeProc())
    assert calls == ["taskkill", "process"]


def test_kill_ends_the_windows_job_rather_than_only_bash():
    calls = []

    class Job:
        def kill(self):
            calls.append("job")
            return True

        def close(self):
            calls.append("close")

    class FakeProc:
        pid = 7

        def kill(self):
            calls.append("process")

    proc = FakeProc()
    proc._freehand_job = Job()
    procs.kill(proc)
    procs.release(proc)
    assert calls == ["job", "close"] and not hasattr(proc, "_freehand_job")


class FakeKernel32:
    def __init__(self, created=True, assigned=True, terminated=True):
        self.calls = []
        self.created, self.assigned, self.terminated = created, assigned, terminated

    def CreateJobObjectW(self, _attrs, _name):
        self.calls.append("create")
        return 123 if self.created else 0

    def AssignProcessToJobObject(self, job, process):
        self.calls.append(("assign", job, process))
        return self.assigned

    def TerminateJobObject(self, job, code):
        self.calls.append(("terminate", job, code))
        return self.terminated

    def CloseHandle(self, handle):
        self.calls.append(("close", handle))


class FakeNtdll:
    def __init__(self, status=0):
        self.calls = []
        self.status = status

    def NtResumeProcess(self, handle):
        self.calls.append(handle)
        return self.status


def win_tuple(kernel32, ntdll):
    return (None, None, kernel32, ntdll)


def test_the_job_holds_the_process_and_the_resume_follows(monkeypatch):
    kernel32, ntdll = FakeKernel32(), FakeNtdll()
    proc = type("Proc", (), {"_handle": 42})()
    procs._join_job(proc, win_tuple(kernel32, ntdll))
    procs._resume(proc, win_tuple(kernel32, ntdll))
    assert ("assign", 123, 42) in kernel32.calls and ntdll.calls == [42]
    assert proc._freehand_job is not None


def test_a_refused_job_assignment_leaves_no_job_and_still_resumes():
    kernel32, ntdll = FakeKernel32(assigned=False), FakeNtdll()
    proc = type("Proc", (), {"_handle": 42})()
    procs._join_job(proc, win_tuple(kernel32, ntdll))
    procs._resume(proc, win_tuple(kernel32, ntdll))
    assert not hasattr(proc, "_freehand_job") and ("close", 123) in kernel32.calls and ntdll.calls == [42]


def test_a_failed_resume_closes_the_job_and_ends_the_process(monkeypatch):
    kernel32, ntdll = FakeKernel32(), FakeNtdll(status=-1073741819)
    proc = type("Proc", (), {"_handle": 42})()
    procs._join_job(proc, win_tuple(kernel32, ntdll))
    killed = []
    monkeypatch.setattr(procs, "_kill_tree", lambda p: killed.append(p))
    with pytest.raises(OSError):
        procs._resume(proc, win_tuple(kernel32, ntdll))
    assert killed == [proc] and not hasattr(proc, "_freehand_job")


def test_spawn_puts_the_suspended_process_in_a_job_before_resuming(monkeypatch):
    kernel32, ntdll = FakeKernel32(), FakeNtdll()
    started = []

    class FakeProc:
        _handle = 42

    monkeypatch.setattr(procs, "windows", lambda: True)
    monkeypatch.setattr(procs, "_win32", lambda: win_tuple(kernel32, ntdll))
    monkeypatch.setattr(procs.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False)
    monkeypatch.setattr(procs.subprocess, "CREATE_NO_WINDOW", 0x8000000, raising=False)
    monkeypatch.setattr(procs.subprocess, "Popen", lambda argv, **kwargs: started.append(kwargs) or FakeProc())
    proc = procs.spawn(["bash.exe"])
    assert started[0]["creationflags"] == 0x200 | 0x8000000 | procs._CREATE_SUSPENDED
    assert proc._freehand_job is not None and ntdll.calls == [42]


def test_spawn_runs_a_command_through_bash(tmp_path):
    if procs.find_bash() is None:
        pytest.skip("no bash on this machine")
    out = tmp_path / "out.txt"
    with open(out, "wb") as f:
        proc = procs.spawn(procs.shell_argv("echo hello; pwd"), cwd=str(tmp_path), stdout=f,
                           stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=dict(os.environ))
        assert proc.wait(timeout=30) == 0
        procs.release(proc)
    assert "hello" in out.read_text(errors="replace")


@pytest.mark.skipif(sys.platform != "win32", reason="job objects exist only on Windows")
def test_windows_kill_ends_what_the_command_started(tmp_path):
    if procs.find_bash() is None:
        pytest.skip("Git for Windows bash is needed for this test")
    out = tmp_path / "out.txt"
    with open(out, "wb") as f:
        proc = procs.spawn(procs.shell_argv("(echo $$ > child.pid; sleep 30) & echo ready > ready.txt; wait"),
                           cwd=str(tmp_path), stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                           env=dict(os.environ))
        try:
            end = time.time() + 10
            while time.time() < end and not (tmp_path / "ready.txt").exists():
                time.sleep(0.05)
            assert (tmp_path / "ready.txt").exists(), out.read_text(errors="replace")
            assert getattr(proc, "_freehand_job", None) is not None
            procs.kill(proc)
        finally:
            try:
                proc.wait(timeout=15)
            finally:
                procs.release(proc)
    child = int((tmp_path / "child.pid").read_text().strip())
    alive = subprocess.run(procs.shell_argv(f"kill -0 {child}"), capture_output=True,
                           env=dict(os.environ), timeout=30)
    assert alive.returncode != 0, "the command's child was left running"
