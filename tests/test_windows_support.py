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
        term.write("Write-Output WIN_CONPTY_HELLO\r")
        end = time.time() + 12
        while time.time() < end and "WIN_CONPTY_HELLO" not in term.read()["output"]:
            time.sleep(0.05)
        assert "WIN_CONPTY_HELLO" in term.read()["output"]
        term.resize(36, 110)
        term.write("Start-Sleep -Seconds 30\r")
        time.sleep(0.4)
        term.write("\x03")
        time.sleep(0.2)
        term.write("Write-Output WIN_CONPTY_AFTER_CTRLC\r")
        end = time.time() + 12
        while time.time() < end and "WIN_CONPTY_AFTER_CTRLC" not in term.read()["output"]:
            time.sleep(0.05)
        assert "WIN_CONPTY_AFTER_CTRLC" in term.read()["output"]
    finally:
        term.close()
    assert term.read()["exit"] is not None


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
    assert "Windows user ACL" in out and "clipboard=windows" in out


def test_web_path_helpers_handle_windows_and_posix_paths():
    root = Path(__file__).resolve().parents[1]
    script = f"""
const fs = require('node:fs');
const vm = require('node:vm');
const appSrc = fs.readFileSync({str(root / 'src/freehand/web/app.js')!r}, 'utf8');
const mdSrc = fs.readFileSync({str(root / 'src/freehand/web/md.js')!r}, 'utf8');
const helpers = appSrc.slice(appSrc.indexOf('const pathSep ='), appSrc.indexOf('const plural ='));
const baseNameLine = appSrc.match(/const baseName = [^;]+;/)[0];
const langOfBlock = mdSrc.slice(mdSrc.indexOf('const EXT_LANG ='), mdSrc.indexOf('function diffHtml'));
const ctx = {{ view: {{ overview: {{ home: 'C:\\\\Users\\\\Alice' }} }} }};
const exportsLine = 'globalThis.exports = {{ pathSep, joinPath, normPath, pathInside, short, baseName, langOf }};';
vm.runInNewContext(helpers + '\\n' + baseNameLine + '\\n' + langOfBlock + '\\n' + exportsLine, ctx);
const e = ctx.exports;
const assert = require('node:assert/strict');
assert.equal(e.baseName('C:\\\\Users\\\\Alice\\\\repo'), 'repo');
assert.equal(e.baseName('/Users/alice/repo'), 'repo');
assert.equal(e.short('c:\\\\users\\\\alice\\\\repo'), '~\\\\repo');
assert.equal(e.short('C:\\\\Users\\\\AliceTwo\\\\repo'), 'C:\\\\Users\\\\AliceTwo\\\\repo');
assert.equal(e.joinPath('C:\\\\repo', 'src/a.py'), 'C:\\\\repo\\\\src\\\\a.py');
assert.equal(e.joinPath('/repo', 'src/a.py'), '/repo/src/a.py');
assert.equal(e.pathInside('c:\\\\users\\\\alice\\\\skills\\\\foo\\\\SKILL.md', 'C:\\\\Users\\\\Alice\\\\skills'), true);
assert.equal(e.pathInside('C:\\\\Users\\\\Alice\\\\skills2\\\\foo', 'C:\\\\Users\\\\Alice\\\\skills'), false);
assert.equal(e.langOf('C:\\\\repo\\\\src\\\\main.py'), 'py');
console.log('WEB_PATH_HELPERS_OK');
"""
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8")
    assert res.returncode == 0, res.stderr
    assert "WEB_PATH_HELPERS_OK" in res.stdout
