"""On Windows the CLI runs natively instead of refusing with WSL2 instructions."""
from __future__ import annotations

import sys

import pytest

from fakes import FakeResponses, say
from freehand import cli, session


def test_the_cli_runs_a_headless_turn_on_windows_instead_of_refusing(tmp_path, isolated_home, monkeypatch, capsys):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.chdir(tmp_path)
    session.set_trust(tmp_path, True)
    srv = FakeResponses([[say("running on windows")]])
    try:
        session.save_setting("api_base", srv.url)
        rc = cli.main(["-p", "hello"])
    finally:
        srv.close()
    captured = capsys.readouterr()
    assert rc == 0, captured.err
    assert "running on windows" in captured.out
    assert "WSL2" not in captured.err


def test_version_still_works_on_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0


def test_acp_says_it_needs_macos_or_linux_on_windows(monkeypatch, capsys, isolated_home):
    monkeypatch.setattr(sys, "platform", "win32")
    assert cli.main(["acp"]) == 2
    assert "ACP mode requires macOS or Linux" in capsys.readouterr().err


def test_mcp_list_inside_a_session_does_not_need_acp_on_windows(tmp_path, isolated_home, monkeypatch, capsys):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("FREEHAND_SESSION", str(tmp_path / "session"))
    assert cli.main(["mcp", "list"]) == 0
    assert "No MCP servers" in capsys.readouterr().out


def test_redirected_windows_streams_are_reconfigured_for_utf8(monkeypatch):
    import io
    streams = {}
    for name in ("stdin", "stdout", "stderr"):
        stream = io.TextIOWrapper(io.BytesIO(), encoding="gbk")
        streams[name] = stream
        monkeypatch.setattr(sys, name, stream)
    monkeypatch.setattr(cli.os, "name", "nt")
    cli.utf8_when_redirected()
    for name, stream in streams.items():
        assert stream.encoding.lower() in ("utf-8", "utf-8-sig") and stream.errors == "replace"


def test_a_new_session_prompt_has_lf_line_endings(tmp_path, isolated_home):
    h = session.create(tmp_path, interactive=True)
    assert b"\r\n" not in (h / "prompt.md").read_bytes()


def test_core_environment_keeps_windows_names_whatever_their_case(monkeypatch):
    from freehand.runtime import shellenv
    monkeypatch.setattr(shellenv.os, "name", "nt")
    env = {"Path": r"C:\Windows", "SystemRoot": r"C:\Windows", "TEMP": r"C:\Temp", "USERNAME": "me",
           "SYSTEMDRIVE": "C:", "SHLVL": "1", "SECRET_KEY": "x"}
    assert shellenv.filter_env(env, {"inherit": "core"}) == {
        "Path": r"C:\Windows", "SystemRoot": r"C:\Windows", "TEMP": r"C:\Temp", "USERNAME": "me",
        "SYSTEMDRIVE": "C:"}


def test_doctor_survives_a_console_that_cannot_encode_its_marks(tmp_path):
    import os
    import subprocess
    env = {**os.environ, "FREEHAND_HOME": str(tmp_path / "home"), "PYTHONIOENCODING": "gbk", "PYTHONUTF8": "0"}
    run = subprocess.run([sys.executable, "-m", "freehand", "doctor"], env=env, capture_output=True, timeout=120)
    assert run.returncode in (0, 1)
    assert b"UnicodeEncodeError" not in run.stderr and b"Traceback" not in run.stderr


def test_a_windows_config_without_workdir_runs_in_the_current_folder(tmp_path, monkeypatch):
    import json
    import os
    from fakes import load_runtime, make_session
    h = make_session(tmp_path, "http://127.0.0.1:1")
    config = json.loads((h / "config.json").read_text())
    config.pop("workdir")
    (h / "config.json").write_text(json.dumps(config))
    runtime = load_runtime(h)
    monkeypatch.setattr(runtime._osutil, "WINDOWS", True)
    agent = runtime.Agent(h)
    agent.load_config()
    assert agent.cfg["workdir"] == os.getcwd()
