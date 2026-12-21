"""Native Windows support tests: OS primitives, PowerShell execution, ConPTY, quoting, paths and web helpers."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

import pytest

from fakes import FakeResponses, call, say
from freehand import cli, session, snapshots, terminals, tui, workbench
from freehand.runtime import agent as rt
from freehand.runtime import osutil, shellenv


def test_file_lock_blocks_concurrent_acquisition_and_releases(tmp_path):
    lock = tmp_path / "sub" / "test.lock"
    assert not osutil.is_file_locked(lock)
    with osutil.file_lock(lock, exclusive=True, blocking=False):
        assert osutil.is_file_locked(lock)
        with pytest.raises(BlockingIOError):
            with osutil.file_lock(lock, exclusive=True, blocking=False):
                pass
    assert not osutil.is_file_locked(lock)


def test_replace_file_retries_transient_windows_sharing_violation(tmp_path, monkeypatch):
    src = tmp_path / "a.tmp"
    dst = tmp_path / "a.json"
    src.write_bytes(b"new\n")
    dst.write_bytes(b"old\n")
    monkeypatch.setattr(osutil, "IS_WINDOWS", True)
    attempts = {"n": 0}
    real_replace = os.replace

    def flaky_replace(a, b):
        attempts["n"] += 1
        if attempts["n"] < 3:
            err = PermissionError("sharing violation")
            err.winerror = 32
            raise err
        return real_replace(a, b)

    monkeypatch.setattr(osutil.os, "replace", flaky_replace)
    monkeypatch.setattr(osutil.time, "sleep", lambda _: None)
    osutil.replace_file(src, dst)
    assert attempts["n"] == 3
    assert dst.read_bytes() == b"new\n"


def test_atomic_write_cleans_up_temp_file_on_failure(tmp_path, monkeypatch):
    target = tmp_path / "out.json"
    monkeypatch.setattr(osutil, "replace_file", mock.Mock(side_effect=OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        osutil.atomic_write_text(target, '{"ok": true}\n')
    assert list(tmp_path.iterdir()) == []


def test_write_json_retries_only_replace_on_transient_reader_and_bounds_persistent_reader(tmp_path, monkeypatch):
    """Regression coverage (PR #201 / Loop3373): transient sharing conflicts retry only os.replace (never re-running
    the model or tool), while a persistent reader stays time-bounded, preserves the old file, and removes the temp."""
    monkeypatch.setattr(osutil, "IS_WINDOWS", True)
    sleeps: list[float] = []
    monkeypatch.setattr(osutil.time, "sleep", lambda dt: sleeps.append(dt))

    # 1. Transient open reader released after the first denied replace: write_json succeeds with no leftover temp file.
    path = tmp_path / "transcript.json"
    original = rt.write_json(path, {"items": []})
    real_replace = os.replace
    calls = {"n": 0}

    def fail_once(src, dst):
        calls["n"] += 1
        if calls["n"] == 1:
            err = PermissionError("access denied by open reader")
            err.winerror = 5
            raise err
        return real_replace(src, dst)

    monkeypatch.setattr(osutil.os, "replace", fail_once)
    updated = {"items": [{"role": "user", "content": "test"}]}
    assert rt.write_json(path, updated) == path.read_bytes()
    assert calls["n"] == 2
    assert len(sleeps) == 1
    assert [p.name for p in tmp_path.iterdir()] == ["transcript.json"]

    # 2. Persistent open reader: wait is bounded, original file stays intact, temp file is cleaned up.
    sleeps.clear()
    persistent_calls = {"n": 0}

    def always_denied(src, dst):
        persistent_calls["n"] += 1
        err = PermissionError("persistent reader")
        err.winerror = 5
        raise err

    monkeypatch.setattr(osutil.os, "replace", always_denied)
    before = path.read_bytes()
    with pytest.raises(PermissionError):
        rt.write_json(path, {"items": [{"role": "user", "content": "never"}]})
    assert persistent_calls["n"] == 20
    assert len(sleeps) == 19 and sum(sleeps) < 2.5
    assert path.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["transcript.json"]
    assert before != original


def test_agent_transient_write_json_conflict_does_not_repeat_command_or_model_call(tmp_path, monkeypatch):
    """A transient WinError 5 when saving transcript.json retries only os.replace, never repeating the command."""
    from fakes import py_cmd

    monkeypatch.setattr(osutil, "IS_WINDOWS", True)
    monkeypatch.setattr(osutil.time, "sleep", lambda _: None)
    counter = tmp_path / "runs.txt"
    cmd = py_cmd(f"from pathlib import Path; p = Path({str(counter)!r}); "
                 "p.write_text((p.read_text() if p.exists() else '') + 'x', encoding='utf-8')")
    srv = FakeResponses([[call("bash", 1, command=cmd)], [say("done")]])
    real_replace = os.replace
    injected = {"done": False}

    def deny_first_transcript_replace(src, dst):
        if not injected["done"] and Path(dst).name == "transcript.json" and Path(dst).exists():
            injected["done"] = True
            err = PermissionError("antivirus or concurrent reader")
            err.winerror = 5
            raise err
        return real_replace(src, dst)

    monkeypatch.setattr(osutil.os, "replace", deny_first_transcript_replace)
    try:
        d = session.create(tmp_path, interactive=False, overrides={"api_base": srv.url})
        (d / "task.md").write_text("run once\n", encoding="utf-8")
        a = rt.Agent(d)
        a.log_to_stderr = False
        assert a.run() == 0
    finally:
        srv.close()
    assert injected["done"] is True
    assert counter.read_text(encoding="utf-8") == "x"
    assert len(srv.requests) == 2


def test_shellenv_windows_core_env_is_case_insensitive_and_deduplicates_set(monkeypatch):
    monkeypatch.setattr(shellenv.os, "name", "nt")
    env = {
        "Path": r"C:\Windows\System32",
        "SystemRoot": r"C:\Windows",
        "ComSpec": r"C:\Windows\System32\cmd.exe",
        "UserProfile": r"C:\Users\alice",
        "OPENAI_API_KEY": "secret",
        "EXTRA": "drop-me",
    }
    filtered = shellenv.filter_env(env, {"inherit": "core", "set": {"PATH": r"C:\Tools"}})
    assert filtered["PATH"] == r"C:\Tools"
    assert "Path" not in filtered
    assert filtered["SystemRoot"] == r"C:\Windows"
    assert filtered["ComSpec"] == r"C:\Windows\System32\cmd.exe"
    assert filtered["UserProfile"] == r"C:\Users\alice"
    assert "OPENAI_API_KEY" not in filtered and "EXTRA" not in filtered


def test_tool_specs_and_environment_stay_posix_on_posix_and_powershell_on_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(osutil, "IS_WINDOWS", False)
    posix_spec = rt.tool_specs("alice")[0]
    assert posix_spec["name"] == "bash"
    assert "bash -lc" in posix_spec["description"]
    assert "nohup CMD > LOG 2>&1 &" in posix_spec["description"]
    assert "(commands run in bash -lc)" in session.environment(tmp_path)

    monkeypatch.setattr(osutil, "IS_WINDOWS", True)
    monkeypatch.setattr(osutil, "find_shell", lambda: r"C:\Program Files\PowerShell\7\pwsh.exe")
    win_spec = rt.tool_specs("alice")[0]
    assert win_spec["name"] == "bash"
    assert "PowerShell" in win_spec["description"] and "pwsh" in win_spec["description"]
    assert "(commands run in PowerShell)" in session.environment(tmp_path)


def test_windows_editor_and_mcp_parsing_preserve_backslashes(monkeypatch):
    monkeypatch.setattr(osutil, "IS_WINDOWS", True)
    monkeypatch.setattr(osutil, "resolve_executable", lambda p: p)
    monkeypatch.setenv("EDITOR", r'"C:\Program Files\Neovim\bin\nvim.exe" -u NONE')
    argv = tui.editor_command(r"C:\tmp\msg.md", "hello")
    assert argv == [r"C:\Program Files\Neovim\bin\nvim.exe", "-u", "NONE", "+normal! G$", r"C:\tmp\msg.md"]

    cmd, env = workbench.parse_mcp(r'"C:\Tools\mcp.exe" --root C:\Repo', r'DATA="C:\My Data"')
    assert cmd == [r"C:\Tools\mcp.exe", "--root", r"C:\Repo"]
    assert env == {"DATA": r"C:\My Data"}


def test_refused_here_matches_windows_winerror_10061():
    exc = ConnectionError("Anthropic API connection failed ([WinError 10061] No connection could be made)")
    assert rt.refused_here(exc, "http://127.0.0.1:4000/v1")
    assert not rt.refused_here(exc, "https://api.anthropic.com")


def test_enable_windows_console_reconfigures_stdin_stdout_and_stderr(monkeypatch):
    calls: list[tuple[str, str, str]] = []

    class FakeStream:
        def __init__(self, name: str):
            self.name = name

        def reconfigure(self, *, encoding: str, errors: str) -> None:
            calls.append((self.name, encoding, errors))

    monkeypatch.setattr(osutil, "IS_WINDOWS", True)
    monkeypatch.setattr(sys, "stdin", FakeStream("stdin"))
    monkeypatch.setattr(sys, "stdout", FakeStream("stdout"))
    monkeypatch.setattr(sys, "stderr", FakeStream("stderr"))
    if not hasattr(osutil, "_kernel32"):
        monkeypatch.setattr(osutil, "_kernel32", mock.Mock(GetStdHandle=mock.Mock(return_value=0)), raising=False)
        monkeypatch.setattr(osutil, "_STD_OUTPUT_HANDLE", 0xFFFFFFF5, raising=False)
        monkeypatch.setattr(osutil, "_STD_ERROR_HANDLE", 0xFFFFFFF4, raising=False)
    else:
        monkeypatch.setattr(osutil._kernel32, "GetStdHandle", mock.Mock(return_value=0))
    osutil.enable_windows_console()
    assert calls == [
        ("stdin", "utf-8", "replace"),
        ("stdout", "utf-8", "replace"),
        ("stderr", "utf-8", "replace"),
    ]


def test_prepare_shell_command_measures_escaped_utf16_length_and_writes_utf8_bom(monkeypatch):
    monkeypatch.setattr(osutil, "IS_WINDOWS", True)
    monkeypatch.setattr(osutil, "find_shell", lambda: r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe")
    # 17,000 double quotes are < 20,000 raw chars, but list2cmdline escapes each quote so argv exceeds 32,767 UTF-16.
    cmd = 'Write-Output "héllo 世界" # ' + ('"' * 17000)
    argv, script_path = osutil.prepare_shell_command(cmd)
    try:
        assert script_path is not None and script_path.is_file()
        assert "-File" in argv and str(script_path) in argv
        raw = script_path.read_bytes()
        assert raw.startswith(b"\xef\xbb\xbf")
        assert "héllo 世界" in raw.decode("utf-8-sig")
    finally:
        if script_path is not None:
            script_path.unlink(missing_ok=True)


def test_kill_process_tree_falls_back_to_taskkill_when_job_not_assigned(monkeypatch):
    monkeypatch.setattr(osutil, "IS_WINDOWS", True)
    monkeypatch.setattr(osutil, "_assigned_jobs", set())
    fake_k32 = mock.Mock()
    monkeypatch.setattr(osutil, "_kernel32", fake_k32, raising=False)
    fake_run = mock.Mock()
    monkeypatch.setattr(osutil.subprocess, "run", fake_run)
    monkeypatch.setattr(osutil.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    proc = mock.Mock(pid=4321)

    osutil.kill_process_tree(proc, job=9999)
    fake_k32.TerminateJobObject.assert_not_called()
    assert fake_run.call_args.args[0] == ["taskkill", "/F", "/T", "/PID", "4321"]
    proc.kill.assert_called_once()


@pytest.mark.skipif(not osutil.IS_WINDOWS, reason="Native Windows Win32 clipboard test")
def test_windows_win32_copy_sets_unicode_clipboard_with_owner_window():
    import ctypes
    from ctypes import wintypes

    u32 = ctypes.WinDLL("user32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    u32.OpenClipboard.argtypes = [wintypes.HWND]
    u32.OpenClipboard.restype = wintypes.BOOL
    u32.GetClipboardData.argtypes = [wintypes.UINT]
    u32.GetClipboardData.restype = wintypes.HANDLE
    u32.CloseClipboard.argtypes = []
    u32.CloseClipboard.restype = wintypes.BOOL
    k32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    k32.GlobalLock.restype = wintypes.LPVOID
    k32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    k32.GlobalUnlock.restype = wintypes.BOOL

    def read_clipboard() -> str | None:
        if not u32.OpenClipboard(None):
            return None
        try:
            handle = u32.GetClipboardData(13)  # CF_UNICODETEXT
            if not handle:
                return None
            ptr = k32.GlobalLock(handle)
            if not ptr:
                return None
            try:
                return ctypes.wstring_at(ptr)
            finally:
                k32.GlobalUnlock(handle)
        finally:
            u32.CloseClipboard()

    previous = read_clipboard()
    marker = "freehand-win32-clip-héllo-世界"
    try:
        assert tui._win32_copy(marker) is True
        assert read_clipboard() == marker
    finally:
        if previous is not None:
            tui._win32_copy(previous)


@pytest.mark.skipif(not osutil.IS_WINDOWS, reason="Native Windows PowerShell & Job Object tests")
def test_windows_powershell_utf8_exit_codes_crlf_and_long_script(tmp_path, isolated_home):
    srv = FakeResponses([
        [call("bash", 1, command='Write-Output "héllo 世界"')],
        [call("bash", 2, command=f'& {osutil.quote_shell_arg(sys.executable)} -c "import sys; sys.exit(42)"')],
        [call("bash", 3, command="Write-Output 'ok' # " + ("x" * 21000))],
        [say("all done")],
    ])
    try:
        d = session.create(tmp_path, interactive=False, overrides={"api_base": srv.url})
        (d / "task.md").write_text("check\n", encoding="utf-8")
        a = rt.Agent(d)
        a.log_to_stderr = False
        assert a.run() == 0
        outs = [it["output"] for it in a.items if it.get("type") == "function_call_output"]
        assert "héllo 世界" in outs[0] and "\r" not in outs[0] and "[exit 0," in outs[0]
        assert "[exit 42," in outs[1]
        assert "ok" in outs[2] and "[exit 0," in outs[2]
    finally:
        srv.close()


@pytest.mark.skipif(not osutil.IS_WINDOWS, reason="Native Windows Job Object tree kill test")
def test_windows_timeout_kills_descendant_process_tree(tmp_path, isolated_home):
    pid_file = tmp_path / "child.pid"
    py = osutil.quote_shell_arg(sys.executable)
    child_code = (
        f"import os, subprocess, sys, time; "
        f"c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
        f"open({str(pid_file)!r}, 'w').write(str(c.pid)); "
        f"time.sleep(30)"
    )
    srv = FakeResponses([
        [call("bash", 1, command=f"& {py} -c {osutil.quote_shell_arg(child_code)}", timeout_s=2)],
        [say("timed out cleanly")],
    ])
    try:
        d = session.create(tmp_path, interactive=False, overrides={"api_base": srv.url})
        (d / "task.md").write_text("timeout\n", encoding="utf-8")
        a = rt.Agent(d)
        a.log_to_stderr = False
        assert a.run() == 0
        outs = [it["output"] for it in a.items if it.get("type") == "function_call_output"]
        assert "[killed after 2s timeout]" in outs[0]
        assert pid_file.is_file()
        child_pid = int(pid_file.read_text(encoding="utf-8").strip())
        # Verify the grandchild process was terminated by the Job Object, not orphaned.
        check = subprocess.run(["tasklist", "/FI", f"PID eq {child_pid}", "/NH"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
        assert str(child_pid) not in check.stdout
    finally:
        srv.close()


@pytest.mark.skipif(not osutil.IS_WINDOWS, reason="Native Windows ConPTY test")
def test_windows_conpty_integrated_terminal_io_resize_interrupt_and_close(tmp_path):
    term = terminals.Terminal(tmp_path, "owner-1")
    try:
        # Build markers dynamically so echoed input alone cannot satisfy the assertions.
        term.write("Write-Output ('WIN_CONPTY_' + 'HELLO')\r")
        end = time.time() + 12
        while time.time() < end and "WIN_CONPTY_HELLO" not in term.read()["output"]:
            time.sleep(0.05)
        assert "WIN_CONPTY_HELLO" in term.read()["output"]
        term.resize(36, 110)
        term.write("Start-Sleep -Seconds 30\r")
        time.sleep(0.4)
        term.write("\x03")
        time.sleep(0.2)
        term.write("Write-Output ('WIN_CONPTY_' + 'AFTER_CTRLC')\r")
        end = time.time() + 12
        while time.time() < end and "WIN_CONPTY_AFTER_CTRLC" not in term.read()["output"]:
            time.sleep(0.05)
        assert "WIN_CONPTY_AFTER_CTRLC" in term.read()["output"]
    finally:
        term.close()
    assert term.read()["exit"] is not None


@pytest.mark.skipif(not osutil.IS_WINDOWS, reason="Native Windows ConPTY close drain test")
def test_windows_conpty_close_drains_unread_output_without_hanging(tmp_path):
    from freehand import winpty

    proc = winpty.ConPtyProcess(
        [osutil.find_shell(), "-NoLogo", "-NoProfile", "-Command", "1..200 | ForEach-Object { 'line-' + $_ }"],
        tmp_path,
        os.environ,
    )
    time.sleep(0.4)
    start = time.monotonic()
    # Close without ever calling proc.read(); close() must drain out_read so ClosePseudoConsole cannot deadlock.
    proc.close()
    assert time.monotonic() - start < 5.0


@pytest.mark.skipif(not osutil.IS_WINDOWS, reason="Native Windows doctor and drive root test")
def test_windows_doctor_and_drive_root_snapshot_guard(tmp_path, isolated_home, capsys, monkeypatch):
    # Drive root must disable snapshots on Windows just like '/' on POSIX.
    drive_root = Path(tmp_path.anchor)
    snaps = snapshots.Snapshots(tmp_path / "sess", drive_root)
    assert snaps.disabled is not None

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    (isolated_home / "auth.json").parent.mkdir(parents=True, exist_ok=True)
    (isolated_home / "auth.json").write_text("{}", encoding="utf-8")
    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "Windows ACL not verified" in out and "clipboard=windows" in out


def test_web_path_helpers_handle_windows_and_posix_paths():
    root = Path(__file__).resolve().parents[1]
    script = f"""
const fs = require('node:fs');
const vm = require('node:vm');
const appSrc = fs.readFileSync({str(root / 'src/freehand/web/app.js')!r}, 'utf8');
const mdSrc = fs.readFileSync({str(root / 'src/freehand/web/md.js')!r}, 'utf8');
const helpers = appSrc.slice(appSrc.indexOf('const isWinPath ='), appSrc.indexOf('const plural ='));
const baseNameBlock = appSrc.slice(appSrc.indexOf('const baseName ='), appSrc.indexOf('// "none" is thinking off'));
const langOfBlock = mdSrc.slice(mdSrc.indexOf('const EXT_LANG ='), mdSrc.indexOf('function diffHtml'));
const ctx = {{ view: {{ overview: {{ home: 'C:\\\\Users\\\\Alice' }} }} }};
const exportsLine = 'globalThis.exports = {{'
  + ' isWinPath, pathSep, joinPath, normPath, pathInside, short, baseName, langOf }};';
vm.runInNewContext(helpers + '\\n' + baseNameBlock + '\\n' + langOfBlock + '\\n' + exportsLine, ctx);
const e = ctx.exports;
const assert = require('node:assert/strict');
assert.equal(e.baseName('C:\\\\Users\\\\Alice\\\\repo'), 'repo');
assert.equal(e.baseName('/Users/alice/repo'), 'repo');
assert.equal(e.baseName('/repo/back\\\\slash.py'), 'back\\\\slash.py');
assert.equal(e.normPath('/repo/back\\\\slash.py'), '/repo/back\\\\slash.py');
assert.equal(e.joinPath('/repo', 'back\\\\slash.py'), '/repo/back\\\\slash.py');
assert.equal(e.pathSep('/repo/back\\\\slash.py'), '/');
assert.equal(e.pathSep('\\\\\\\\server\\\\share'), '\\\\');
assert.equal(e.short('c:\\\\users\\\\alice\\\\repo'), '~\\\\repo');
assert.equal(e.short('C:\\\\Users\\\\AliceTwo\\\\repo'), 'C:\\\\Users\\\\AliceTwo\\\\repo');
assert.equal(e.joinPath('C:\\\\repo', 'src/a.py'), 'C:\\\\repo\\\\src\\\\a.py');
assert.equal(e.joinPath('C:\\\\'), 'C:\\\\');
assert.equal(e.joinPath('/repo', 'src/a.py'), '/repo/src/a.py');
assert.equal(e.pathInside('c:\\\\users\\\\alice\\\\skills\\\\foo\\\\SKILL.md', 'C:\\\\Users\\\\Alice\\\\skills'), true);
assert.equal(e.pathInside('C:\\\\Users\\\\Alice\\\\skills2\\\\foo', 'C:\\\\Users\\\\Alice\\\\skills'), false);
assert.equal(e.pathInside('/repo/back\\\\slash.py', '/repo'), true);
assert.equal(e.langOf('C:\\\\repo\\\\src\\\\main.py'), 'py');
console.log('WEB_PATH_HELPERS_OK');
"""
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8")
    assert res.returncode == 0, res.stderr
    assert "WEB_PATH_HELPERS_OK" in res.stdout


def test_ci_parallel_reads_utf8_child_output_without_pythonutf8(monkeypatch):
    """Regression coverage (PR #201 / konkomaji): ci.py parallel must pass encoding='utf-8' to subprocess.run."""
    import importlib.util

    ci_path = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "ci.py"
    spec = importlib.util.spec_from_file_location("freehand_ci_script_under_test", ci_path)
    assert spec and spec.loader
    ci_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ci_mod)

    seen_kwargs: list[dict[str, object]] = []

    def fake_run(cmd, **kwargs):
        seen_kwargs.append(kwargs)
        return subprocess.CompletedProcess(cmd, 0, stdout="ok ✓ héllo\n")

    monkeypatch.setattr(ci_mod.subprocess, "run", fake_run)
    assert ci_mod.run_parallel(1, ["pytest"]) == 0
    assert seen_kwargs[0].get("encoding") == "utf-8"
    assert seen_kwargs[0].get("errors") == "replace"


def test_find_shell_skips_windowsapps_store_alias(monkeypatch, tmp_path):
    """Avoid Microsoft Store WindowsApps\\pwsh.exe aliases that launch outside Win32 Job Objects."""
    monkeypatch.setattr(osutil, "IS_WINDOWS", True)
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "pf"))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "pf86"))
    monkeypatch.setenv("SystemRoot", str(tmp_path / "win"))

    def fake_which(name: str):
        if name == "pwsh":
            return r"C:\Users\alice\AppData\Local\Microsoft\WindowsApps\pwsh.EXE"
        if name == "powershell.exe":
            return r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
        return None

    monkeypatch.setattr(osutil.shutil, "which", fake_which)
    assert osutil.find_shell() == r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"

    # When a direct Program Files PowerShell 7 binary exists, prefer it over both WindowsApps and PowerShell 5.1.
    direct = tmp_path / "pf" / "PowerShell" / "7" / "pwsh.exe"
    direct.parent.mkdir(parents=True)
    direct.write_bytes(b"")
    assert osutil.find_shell() == str(direct)
