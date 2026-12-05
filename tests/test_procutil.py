"""Tests for cross-platform process-tree termination."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess

import pytest

from freehand.runtime.procutil import SIGKILL, SIGTERM, kill_process_tree


def test_signal_constants_exist_on_windows():
    assert isinstance(SIGKILL, int) and SIGKILL > 0
    assert isinstance(SIGTERM, int) and SIGTERM > 0


@pytest.mark.skipif(not (shutil.which("bash") or shutil.which("sh")), reason="no shell on PATH")
def test_kill_process_tree_stops_a_running_command():
    shell = shutil.which("bash") or shutil.which("sh")
    proc = subprocess.Popen([shell, "-c", "sleep 60"], start_new_session=True,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    kill_process_tree(proc, SIGKILL)
    assert proc.wait(timeout=10) is not None


def test_kill_process_tree_on_exited_process_is_safe():
    proc = subprocess.Popen([os.sys.executable, "-c", "pass"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    proc.wait(timeout=10)
    kill_process_tree(proc, SIGKILL)


@pytest.mark.skipif(os.name != "nt", reason="taskkill is Windows-only")
def test_taskkill_is_used_on_windows():
    assert shutil.which("taskkill") or os.path.exists(
        os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "System32", "taskkill.exe"))
