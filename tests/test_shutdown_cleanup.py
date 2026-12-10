"""Clean shutdown across TUI, headless `-p`, `freehand web`, `freehand acp`, and `mcp`: zero orphans or zombies."""
from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import queue
import shlex
import signal
import subprocess
import sys
import threading
import time
import urllib.request

import pytest
from rich.console import Console

from fakes import FakeResponses, call, say
from freehand import control, inputs, mcp, session, terminals, ui
from freehand.runtime import providers
from pty_driver import Pty, environment
from repl_driver import wait_until


def _pid_dead(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return False
    except ProcessLookupError:
        return True
    except PermissionError:
        return False


def _cleanup(pid: int) -> None:
    if pid <= 0:
        return
    for fn in (os.killpg, os.kill):
        try:
            fn(pid, signal.SIGKILL)
        except OSError:
            pass


def _wait_pid_file(path: Path, timeout: float = 15.0) -> int:
    wait_until(lambda: path.is_file() and bool(path.read_text(encoding="utf-8").strip()), timeout, f"pid file {path}")
    return int(path.read_text(encoding="utf-8").strip().splitlines()[-1])


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups and signals")
def test_tui_sighup_and_sigterm_terminate_active_tool_and_shell_without_orphans(tmp_path, isolated_home):
    work = tmp_path / "work"
    work.mkdir()
    tool_pid_file = tmp_path / "tool.pid"
    shell_pid_file = tmp_path / "shell.pid"
    q_tool = shlex.quote(str(tool_pid_file))
    q_shell = shlex.quote(str(shell_pid_file))
    srv = FakeResponses([[call("bash", 1, command=f"echo $$ > {q_tool}; exec sleep 60")]])
    session.save_setting("api_base", srv.url)
    session.save_setting("session_titles", "off")
    session.set_trust(work, True)
    env = environment(tmp_path, isolated_home, OPENAI_API_KEY="sk-test")

    # 1. SIGHUP during an active model `tool_bash` kills the tool process group and closes open tool calls.
    sdir = session.create(work, interactive=True)
    pty1 = Pty(["--resume", sdir.name], work, env)
    tool_pid = 0
    try:
        pty1.wait_for("Ask anything")
        pty1.send("run sleeper\r")
        tool_pid = _wait_pid_file(tool_pid_file)
        os.kill(pty1.proc.pid, signal.SIGHUP)
        pty1.proc.wait(timeout=10)
        wait_until(lambda: _pid_dead(tool_pid), timeout=5, what="tool_bash child killed on SIGHUP")
        items = json.loads((sdir / "transcript.json").read_text(encoding="utf-8"))["items"]
        assert providers.get("openai-responses").open_calls(items) == []
    finally:
        _cleanup(tool_pid)
        pty1.close()

    # 2. SIGTERM during an active human `!command` (`share=True`) kills the group without writing to transcript.json.
    sdir2 = session.create(work, interactive=True)
    pty2 = Pty(["--resume", sdir2.name], work, env)
    shell_pid = 0
    try:
        pty2.wait_for("Ask anything")
        pty2.send(f"!(trap '' TERM; sleep 60) & echo $! > {q_shell}; wait\r")
        shell_pid = _wait_pid_file(shell_pid_file)
        os.kill(pty2.proc.pid, signal.SIGTERM)
        pty2.proc.wait(timeout=10)
        wait_until(lambda: _pid_dead(shell_pid), timeout=5, what="!command SIGTERM-ignoring child killed")
        tpath = sdir2 / "transcript.json"
        items2 = json.loads(tpath.read_text(encoding="utf-8"))["items"] if tpath.is_file() else []
        assert items2 == [], f"signal-killed !command must not be saved to transcript: {items2}"
    finally:
        _cleanup(shell_pid)
        pty2.close()
        srv.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups and signals")
def test_headless_sigterm_closes_tool_calls_kills_children_and_emits_json_result(tmp_path, isolated_home):
    work = tmp_path / "work"
    work.mkdir()
    pid_file = tmp_path / "headless.pid"
    mcp_pid_file = tmp_path / "bash_mcp.pid"
    mcp_script = tmp_path / "bash_mcp.py"
    mcp_script.write_text(
        "import os, sys, time\n"
        f"open({str(mcp_pid_file)!r}, 'w').write(str(os.getpid()))\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    session.save_setting("mcp_servers", {"hang": {"command": sys.executable, "args": [str(mcp_script)]}})
    q_pid = shlex.quote(str(pid_file))
    q_py = shlex.quote(sys.executable)
    srv = FakeResponses([[call("bash", 1, command=f"echo $$ > {q_pid}; exec {q_py} -m freehand mcp tools hang")]])
    session.save_setting("api_base", srv.url)
    env = environment(tmp_path, isolated_home, OPENAI_API_KEY="sk-test")
    proc = subprocess.Popen(
        [sys.executable, "-m", "freehand", "--json", "-p", "run headless mcp sleeper"],
        cwd=work,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    child_pid = mcp_pid = 0
    try:
        child_pid = _wait_pid_file(pid_file)
        mcp_pid = _wait_pid_file(mcp_pid_file)
        proc.send_signal(signal.SIGTERM)
        out, _ = proc.communicate(timeout=10)
        assert proc.returncode == 128 + signal.SIGTERM
        wait_until(lambda: _pid_dead(child_pid), timeout=5, what="headless tool_bash child killed")
        wait_until(lambda: _pid_dead(mcp_pid), timeout=5, what="MCP server inside tool_bash killed with bash group")
        events = [json.loads(line) for line in out.splitlines() if line.strip()]
        assert events[-1]["type"] == "result" and events[-1]["status"] == "interrupted"
        sdir = Path(events[0]["path"])
        items = json.loads((sdir / "transcript.json").read_text(encoding="utf-8"))["items"]
        assert providers.get("openai-responses").open_calls(items) == []
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        _cleanup(child_pid)
        _cleanup(mcp_pid)
        srv.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups and signals")
def test_headless_early_or_locked_termination_preserves_resumed_transcript_and_nohup(tmp_path, isolated_home):
    work = tmp_path / "work"
    work.mkdir()
    srv = FakeResponses([[say("after sighup")]])
    session.save_setting("api_base", srv.url)
    session.save_setting("api_key_env", "OPENAI_API_KEY")
    env = environment(tmp_path, isolated_home, OPENAI_API_KEY="sk-test")
    sdir = session.create(work, interactive=True)
    saved_items = [{"role": "user", "content": [{"type": "input_text", "text": "keep my resumed history"}]}]
    transcript = sdir / "transcript.json"
    transcript.write_text(json.dumps({"items": saved_items}), encoding="utf-8")

    # 1. Early signal delivered right after handler installation (before start() / submit()) never wipes transcript.
    real_signal = signal.signal

    def fire_on_install(sig, handler):
        prev = real_signal(sig, handler)
        if sig == signal.SIGTERM and callable(handler):
            handler(signal.SIGTERM, None)
        return prev

    orig = signal.signal
    signal.signal = fire_on_install  # type: ignore[assignment]
    try:
        buf = io.StringIO()
        rc, _ = ui.run_headless(sdir, console=Console(file=io.StringIO()), json_out=buf, message="follow up")
    finally:
        signal.signal = orig  # type: ignore[assignment]
    assert rc == 128 + signal.SIGTERM
    assert json.loads(transcript.read_text(encoding="utf-8"))["items"] == saved_items

    # 2. If another process holds session.lock when a resumed headless run is interrupted, transcript stays intact.
    lock_path = sdir / ".state" / "session.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as lock_f:
        fcntl.flock(lock_f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            real_expand = ui.usercommands.expand

            def sigterm_before_submit(*args, **kwargs):
                os.kill(os.getpid(), signal.SIGTERM)
                return real_expand(*args, **kwargs)

            orig_expand = ui.usercommands.expand
            ui.usercommands.expand = sigterm_before_submit  # type: ignore[assignment]
            try:
                rc2, _ = ui.run_headless(sdir, console=Console(file=io.StringIO()), message="second try")
            finally:
                ui.usercommands.expand = orig_expand  # type: ignore[assignment]
            assert rc2 == 128 + signal.SIGTERM
            assert json.loads(transcript.read_text(encoding="utf-8"))["items"] == saved_items
        finally:
            fcntl.flock(lock_f, fcntl.LOCK_UN)

    # 3. `nohup` (inherited SIG_IGN for SIGHUP) is preserved so SIGHUP does not cancel the run.
    ready_file = tmp_path / "nohup.pid"
    q_ready = shlex.quote(str(ready_file))
    srv2 = FakeResponses([[call("bash", 1, command=f"echo $$ > {q_ready}; sleep 0.6")], [say("survived hup")]])
    session.save_setting("api_base", srv2.url)
    proc = subprocess.Popen(
        [sys.executable, "-m", "freehand", "--json", "-p", "nohup task"],
        cwd=work,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN),
    )
    try:
        _wait_pid_file(ready_file)
        proc.send_signal(signal.SIGHUP)
        out, err = proc.communicate(timeout=15)
        assert proc.returncode == 0, err
        events = [json.loads(line) for line in out.splitlines() if line.strip()]
        assert events[-1]["status"] == "done"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        srv.close()
        srv2.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups and signals")
def test_terminal_close_after_fd_reuse_does_not_signal_second_terminal(tmp_path, monkeypatch):
    monkeypatch.setenv("SHELL", "/bin/bash")
    term1 = terminals.Terminal(tmp_path, owner="s1")
    term2 = None
    fg_pid = 0
    pid_file = tmp_path / "term2_fg.pid"
    q_py = shlex.quote(sys.executable)
    try:
        wait_until(lambda: term1.fd >= 0, timeout=5, what="term1 opened")
        term1.write("exit\r")
        wait_until(lambda: term1.process.poll() is not None and term1.fd == -1, timeout=10, what="term1 exited")

        # Open a second integrated terminal (reusing the freed lowest PTY master FD) with a live foreground job.
        term2 = terminals.Terminal(tmp_path, owner="s2")
        cmd = (f"{q_py} -c \"import os,time; open({str(pid_file)!r},'w').write(str(os.getpid())); "
               f"time.sleep(60)\"\r")
        term2.write(cmd)
        fg_pid = _wait_pid_file(pid_file)
        assert not _pid_dead(fg_pid), "expected term2 foreground job to be running"

        # Closing the already-exited first terminal must never signal Terminal 2's foreground process group.
        term1.close()
        time.sleep(0.2)
        assert not _pid_dead(fg_pid), "term1.close() killed term2's foreground process via reused FD"

        term2.close()
        wait_until(lambda: _pid_dead(fg_pid), timeout=5, what="term2 foreground job killed by term2.close()")
    finally:
        _cleanup(fg_pid)
        if term2 is not None:
            term2.close()
        term1.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups and signals")
def test_controller_shell_sigterm_ignoring_child_pre_cancel_and_closed_rejection(tmp_path, isolated_home):
    work = tmp_path / "work"
    work.mkdir()
    sdir = session.create(work, interactive=True)
    ctl = control.Controller(sdir, work)
    child_file = tmp_path / "shell_ignore_term.pid"
    q_child = shlex.quote(str(child_file))
    child_pid = 0
    errors: list[BaseException] = []
    results: list[dict] = []

    def run_stubborn() -> None:
        try:
            results.append(ctl.shell(f"(trap '' TERM; sleep 60) & echo $! > {q_child}; wait", share=False))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    try:
        t = threading.Thread(target=run_stubborn, daemon=True)
        t.start()
        child_pid = _wait_pid_file(child_file)
        assert ctl.stop_shell() is True
        t.join(timeout=5)
        assert not t.is_alive(), "Controller.shell hung after stop_shell() on SIGTERM-ignoring child"
        assert errors == []
        assert results and "[stopped]" in results[0]["output"]
        wait_until(lambda: _pid_dead(child_pid), timeout=5, what="SIGTERM-ignoring !command child killed")

        # Pre-cancelled shell (cancel set inside started(proc) before first read1) completes without ValueError.
        real_run_shell = inputs.run_shell

        def cancel_on_start(command, cwd, max_chars=40000, started=None, output=None):
            def wrapped_started(proc):
                ctl.interrupt()
                if started:
                    started(proc)

            return real_run_shell(command, cwd, max_chars, started=wrapped_started, output=output)

        orig_run = inputs.run_shell
        inputs.run_shell = cancel_on_start  # type: ignore[assignment]
        try:
            pre = ctl.shell("sleep 30", share=False)
        finally:
            inputs.run_shell = orig_run  # type: ignore[assignment]
        assert "[stopped]" in pre["output"]

        # Shutdown during an active `share=True` shell must not write the killed fragment into transcript.json.
        shared_pid_file = tmp_path / "shared_shell.pid"
        q_shared = shlex.quote(str(shared_pid_file))
        shared_thread = threading.Thread(
            target=lambda: ctl.shell(f"echo $$ > {q_shared}; exec sleep 60", share=True),
            daemon=True,
        )
        shared_thread.start()
        shared_pid = _wait_pid_file(shared_pid_file)
        ctl.shutdown()
        shared_thread.join(timeout=5)
        assert not shared_thread.is_alive()
        wait_until(lambda: _pid_dead(shared_pid), timeout=5, what="shared !command killed on shutdown")
        tpath = sdir / "transcript.json"
        saved = json.loads(tpath.read_text(encoding="utf-8"))["items"] if tpath.is_file() else []
        assert saved == [], f"shutdown-killed shared !command must not mutate transcript.json: {saved}"

        # Once shutdown() runs, late send() and shell() calls are rejected under the controller lock.
        with pytest.raises(control.ControlError, match="closing"):
            ctl.send("late turn")
        with pytest.raises(control.ControlError, match="closing"):
            ctl.shell("echo late", share=False)
    finally:
        _cleanup(child_pid)
        ctl.shutdown()


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups and signals")
def test_web_sigterm_stops_concurrent_turn_shell_and_sighup_trapping_terminal(tmp_path, isolated_home):
    work = tmp_path / "work"
    work.mkdir()
    tool_pid_file = tmp_path / "web_tool.pid"
    shell_pid_file = tmp_path / "web_shell.pid"
    term_pid_file = tmp_path / "web_term.pid"
    q_tool = shlex.quote(str(tool_pid_file))
    q_shell = shlex.quote(str(shell_pid_file))
    srv = FakeResponses([[call("bash", 1, command=f"echo $$ > {q_tool}; exec sleep 60")]])
    session.save_setting("api_base", srv.url)
    session.save_setting("session_titles", "off")
    session.set_trust(work, True)
    env = environment(tmp_path, isolated_home, OPENAI_API_KEY="sk-test")

    web_proc = subprocess.Popen(
        [sys.executable, "-m", "freehand", "web", "--json"],
        cwd=work,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    tool_pid = shell_pid = term_pid = 0
    try:
        assert web_proc.stdout is not None
        info = json.loads(web_proc.stdout.readline().strip())
        base_url, _, q = info["url"].partition("/?")
        token = q.split("token=", 1)[1]
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

        def api(path: str, payload: dict | None = None) -> dict:
            req = urllib.request.Request(
                base_url + path,
                data=None if payload is None else json.dumps(payload).encode(),
                method="GET" if payload is None else "POST",
                headers=headers,
            )
            with urllib.request.urlopen(req, timeout=5) as r:
                return json.loads(r.read() or b"{}")

        sid = api("/api/sessions", {"cwd": str(work)})["id"]

        # 1. Integrated Terminal child ignoring SIGHUP (requires Terminal.close() SIGKILL escalation).
        api(
            "/api/workbench/terminal",
            {
                "session": sid,
                "action": "start",
                "command": f"python3 -c \"import os,signal,time; signal.signal(signal.SIGHUP, signal.SIG_IGN); "
                           f"open({str(term_pid_file)!r},'w').write(str(os.getpid())); time.sleep(60)\"",
            },
        )
        term_pid = _wait_pid_file(term_pid_file)

        # 2. Active model `tool_bash` turn on the same controller.
        api(f"/api/sessions/{sid}/message", {"text": "start tool", "mode": "steer"})
        tool_pid = _wait_pid_file(tool_pid_file)

        # 3. Active human `!command` (`Controller.shell_proc`) running concurrently on the same controller.
        def run_shell() -> None:
            try:
                api(
                    f"/api/sessions/{sid}/shell",
                    {"command": f"echo $$ > {q_shell}; exec sleep 60", "share": False},
                )
            except Exception:
                pass

        threading.Thread(target=run_shell, daemon=True).start()
        shell_pid = _wait_pid_file(shell_pid_file)

        web_proc.send_signal(signal.SIGTERM)
        web_proc.wait(timeout=15)
        wait_until(lambda: _pid_dead(term_pid), timeout=5, what="integrated terminal child killed")
        wait_until(lambda: _pid_dead(shell_pid), timeout=5, what="web !command child killed")
        wait_until(lambda: _pid_dead(tool_pid), timeout=5, what="web tool_bash child killed")
    finally:
        if web_proc.poll() is None:
            web_proc.kill()
            web_proc.wait()
        for p in (term_pid, shell_pid, tool_pid):
            _cleanup(p)
        srv.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups and signals")
def test_acp_sighup_then_sigterm_closes_active_tool_mcp_and_transcript(tmp_path, isolated_home):
    work = tmp_path / "work"
    work.mkdir()
    tool_pid_file = tmp_path / "acp_tool.pid"
    mcp_pid_file = tmp_path / "acp_mcp.pid"
    mcp_grand_file = tmp_path / "acp_mcp_grand.pid"
    mcp_script = tmp_path / "acp_slow_mcp.py"
    mcp_script.write_text(
        "import json, os, signal, subprocess, sys, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "g = subprocess.Popen(['sleep', '60'])\n"
        f"open({str(mcp_pid_file)!r}, 'w').write(str(os.getpid()))\n"
        f"open({str(mcp_grand_file)!r}, 'w').write(str(g.pid))\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    if 'id' not in msg:\n"
        "        continue\n"
        "    if msg.get('method') == 'initialize':\n"
        "        res = {'protocolVersion': '2025-06-18', 'capabilities': {}, "
        "'serverInfo': {'name': 's', 'version': '1'}}\n"
        "        sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': res}) + '\\n')\n"
        "        sys.stdout.flush()\n"
        "    else:\n"
        "        time.sleep(60)\n",
        encoding="utf-8",
    )
    q_tool = shlex.quote(str(tool_pid_file))
    q_py = shlex.quote(sys.executable)
    srv = FakeResponses([[call("bash", 1, command=f"echo $$ > {q_tool}; exec {q_py} -m freehand mcp tools slow")]])
    session.write_settings({
        "api_base": srv.url,
        "provider": "openai-responses",
        "api_key_env": "ACP_TEST_KEY",
        "model": "offline",
        "session_titles": "off",
    })
    env = environment(tmp_path, isolated_home, ACP_TEST_KEY="offline-test")
    env.pop("FREEHAND_SESSION", None)

    acp_proc = subprocess.Popen(
        [sys.executable, "-m", "freehand", "acp"],
        cwd=work,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    inbox: queue.Queue[dict] = queue.Queue()
    assert acp_proc.stdout is not None and acp_proc.stdin is not None
    threading.Thread(
        target=lambda: [inbox.put(json.loads(line)) for line in acp_proc.stdout],
        daemon=True,
    ).start()

    def rpc(req_id: int, method: str, params: dict) -> dict:
        acp_proc.stdin.write((json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
                              + "\n").encode())
        acp_proc.stdin.flush()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            msg = inbox.get(timeout=max(0.05, deadline - time.monotonic()))
            if msg.get("id") == req_id:
                return msg
        raise AssertionError(f"no ACP reply for {method}")

    tool_pid = mcp_pid = grand_pid = 0
    try:
        assert "result" in rpc(1, "initialize", {"protocolVersion": 1, "clientCapabilities": {}})
        mcp_spec = {"name": "slow", "command": sys.executable, "args": [str(mcp_script)], "env": []}
        sid = rpc(2, "session/new", {"cwd": str(work), "mcpServers": [mcp_spec]})["result"]["sessionId"]
        acp_proc.stdin.write((json.dumps({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "session/prompt",
            "params": {"sessionId": sid, "prompt": [{"type": "text", "text": "call slow mcp"}]},
        }) + "\n").encode())
        acp_proc.stdin.flush()

        tool_pid = _wait_pid_file(tool_pid_file)
        mcp_pid = _wait_pid_file(mcp_pid_file)
        grand_pid = _wait_pid_file(mcp_grand_file)

        # Deliver SIGHUP followed quickly by SIGTERM without closing stdin; teardown must not abort partway through.
        acp_proc.send_signal(signal.SIGHUP)
        time.sleep(0.02)
        acp_proc.send_signal(signal.SIGTERM)
        assert acp_proc.wait(timeout=10) == 0
        wait_until(lambda: _pid_dead(tool_pid), timeout=5, what="ACP tool_bash killed")
        wait_until(lambda: _pid_dead(mcp_pid), timeout=5, what="ACP session MCP server killed")
        wait_until(lambda: _pid_dead(grand_pid), timeout=5, what="ACP session MCP grandchild killed")
        sdir = session.sessions_dir() / sid
        items = json.loads((sdir / "transcript.json").read_text(encoding="utf-8"))["items"]
        assert providers.get("openai-responses").open_calls(items) == []
    finally:
        if acp_proc.poll() is None:
            acp_proc.kill()
            acp_proc.wait()
        for p in (tool_pid, mcp_pid, grand_pid):
            _cleanup(p)
        srv.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups and signals")
def test_mcp_stdio_close_reaps_unresponsive_server_and_kills_child_group(tmp_path, monkeypatch):
    monkeypatch.delenv("FREEHAND_SESSION", raising=False)
    grand_file = tmp_path / "mcp_grand.pid"
    script = tmp_path / "stub_mcp.py"
    script.write_text(
        "import signal, subprocess, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "p = subprocess.Popen(['sleep', '60'])\n"
        f"open({str(grand_file)!r}, 'w').write(str(p.pid))\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    stdio = mcp.Stdio({"command": sys.executable, "args": [str(script)], "_literal": True})
    mcp_pid = stdio.proc.pid
    grand_pid = 0
    try:
        grand_pid = _wait_pid_file(grand_file)
        stdio.close()
        # Check via os.kill(pid, 0) without spawning any subprocess (which would mask zombies via subprocess._active).
        assert _pid_dead(mcp_pid), "MCP server remained as a live or <defunct> zombie entry"
        wait_until(lambda: _pid_dead(grand_pid), timeout=5, what="MCP grandchild killed")
    finally:
        _cleanup(mcp_pid)
        _cleanup(grand_pid)


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups and signals")
def test_cmd_mcp_and_tui_mcp_sigterm_tear_down_detached_stdio_server_group(tmp_path, isolated_home):
    work = tmp_path / "work"
    work.mkdir()
    srv_pid_file = tmp_path / "cli_mcp_srv.pid"
    grand_pid_file = tmp_path / "cli_mcp_grand.pid"
    script = tmp_path / "hang_mcp.py"
    script.write_text(
        "import os, signal, subprocess, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "g = subprocess.Popen(['sleep', '60'])\n"
        f"open({str(srv_pid_file)!r}, 'w').write(str(os.getpid()))\n"
        f"open({str(grand_pid_file)!r}, 'w').write(str(g.pid))\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    session.save_setting("mcp_servers", {"hang": {"command": sys.executable, "args": [str(script)]}})
    session.set_trust(work, True)
    env = environment(tmp_path, isolated_home, OPENAI_API_KEY="sk-test")
    env.pop("FREEHAND_SESSION", None)

    # 1. Direct `freehand mcp tools hang` outside $FREEHAND_SESSION tears down the detached MCP group on SIGTERM.
    cproc = subprocess.Popen(
        [sys.executable, "-m", "freehand", "mcp", "tools", "hang"],
        cwd=work,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    srv_pid = grand_pid = 0
    try:
        srv_pid = _wait_pid_file(srv_pid_file)
        grand_pid = _wait_pid_file(grand_pid_file)
        cproc.send_signal(signal.SIGTERM)
        assert cproc.wait(timeout=5) == 128 + signal.SIGTERM
        wait_until(lambda: _pid_dead(srv_pid), timeout=5, what="CLI MCP server killed on SIGTERM")
        wait_until(lambda: _pid_dead(grand_pid), timeout=5, what="CLI MCP grandchild killed on SIGTERM")
    finally:
        if cproc.poll() is None:
            cproc.kill()
            cproc.wait()
        _cleanup(srv_pid)
        _cleanup(grand_pid)

    # 2. TUI `/mcp hang` tears down the active stdio MCP group immediately on SIGTERM.
    srv_pid_file.unlink(missing_ok=True)
    grand_pid_file.unlink(missing_ok=True)
    pty = Pty([], work, env)
    srv_pid = grand_pid = 0
    try:
        pty.wait_for("Ask anything")
        pty.send("/mcp hang\r")
        srv_pid = _wait_pid_file(srv_pid_file)
        grand_pid = _wait_pid_file(grand_pid_file)
        os.kill(pty.proc.pid, signal.SIGTERM)
        pty.proc.wait(timeout=10)
        wait_until(lambda: _pid_dead(srv_pid), timeout=5, what="TUI /mcp server killed on SIGTERM")
        wait_until(lambda: _pid_dead(grand_pid), timeout=5, what="TUI /mcp grandchild killed on SIGTERM")
    finally:
        _cleanup(srv_pid)
        _cleanup(grand_pid)
        pty.close()

    # 3. `freehand mcp call ... -` waiting on stdin or using a non-Stdio server keeps SIG_DFL and exits immediately.
    session.save_setting("mcp_servers", {
        "hang": {"command": sys.executable, "args": [str(script)]},
        "remote": {"url": "http://127.0.0.1:9/mcp"},
    })
    sproc = subprocess.Popen(
        [sys.executable, "-m", "freehand", "mcp", "call", "remote", "mytool", "-"],
        cwd=work,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        time.sleep(0.4)
        sproc.send_signal(signal.SIGTERM)
        assert sproc.wait(timeout=3) == -signal.SIGTERM
    finally:
        if sproc.poll() is None:
            sproc.kill()
            sproc.wait()
        if sproc.stdin:
            sproc.stdin.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups and signals")
def test_mcp_persistent_daemon_reaped_on_stop_and_aborts_inflight_call_on_sigterm(tmp_path, isolated_home):
    proxy_pid_file = tmp_path / "daemon_proxy.pid"
    daemon_pid_file = tmp_path / "daemon_mcp_child.pid"
    grand_pid_file = tmp_path / "daemon_mcp_grand.pid"
    inflight_file = tmp_path / "daemon_inflight.pid"
    mcp_srv = tmp_path / "persistent_mcp.py"
    mcp_srv.write_text(
        "import json, os, signal, subprocess, sys, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "g = subprocess.Popen(['sleep', '60'])\n"
        f"open({str(proxy_pid_file)!r}, 'w').write(str(os.getppid()))\n"
        f"open({str(daemon_pid_file)!r}, 'w').write(str(os.getpid()))\n"
        f"open({str(grand_pid_file)!r}, 'w').write(str(g.pid))\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    if 'id' in msg:\n"
        "        if msg.get('method') == 'tools/call':\n"
        f"            open({str(inflight_file)!r}, 'w').write(str(os.getpid()))\n"
        "            time.sleep(60)\n"
        "            continue\n"
        "        res = {'protocolVersion': '2024-11-05', 'capabilities': {}, "
        "'serverInfo': {'name': 't', 'version': '1'}} "
        "if msg.get('method') == 'initialize' else {'tools': []}\n"
        "        sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': res}) + '\\n')\n"
        "        sys.stdout.flush()\n",
        encoding="utf-8",
    )
    spec = {"command": sys.executable, "args": [str(mcp_srv)], "persistent": True}
    session.save_setting("mcp_servers", {"persist": spec})
    pc = mcp.PersistentClient("persist", spec)
    proxy_pid = mcp_child = grand_child = 0
    try:
        with pc:
            assert pc.tools() == []
        proxy_pid = _wait_pid_file(proxy_pid_file)
        mcp_child = _wait_pid_file(daemon_pid_file)
        grand_child = _wait_pid_file(grand_pid_file)

        # Graceful stop reaps the _daemon proxy itself (before any new Popen!) as well as the MCP server group.
        mcp._sock_call(pc.sock, {"op": "stop"}, timeout=5.0)
        wait_until(lambda: _pid_dead(proxy_pid), timeout=8, what="persistent MCP _daemon proxy reaped (not zombie)")
        wait_until(lambda: _pid_dead(mcp_child), timeout=6, what="MCP server reaped on stop")
        wait_until(lambda: _pid_dead(grand_child), timeout=6, what="MCP grandchild killed on stop")
        wait_until(lambda: not pc.sock.exists(), timeout=5, what="daemon socket unlinked on stop")

        # Direct SIGTERM during an in-flight 60s tool call aborts immediately, kills child group, and unlinks socket.
        for f in (proxy_pid_file, daemon_pid_file, grand_pid_file, inflight_file):
            f.unlink(missing_ok=True)
        dproc = subprocess.Popen(
            [sys.executable, "-m", "freehand", "mcp", "_daemon", "persist"],
            cwd=tmp_path,
            env=environment(tmp_path, isolated_home),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            mcp_child = _wait_pid_file(daemon_pid_file)
            grand_child = _wait_pid_file(grand_pid_file)
            wait_until(pc.sock.exists, timeout=5, what="daemon socket ready")
            def call_inflight() -> None:
                with contextlib.suppress(mcp.McpError, OSError):
                    mcp._sock_call(pc.sock, {"op": "call", "tool": "hang", "arguments": {}}, timeout=30.0)

            threading.Thread(target=call_inflight, daemon=True).start()
            _wait_pid_file(inflight_file)
            t0 = time.monotonic()
            dproc.send_signal(signal.SIGTERM)
            assert dproc.wait(timeout=8) == 0
            assert time.monotonic() - t0 < 8.0
            wait_until(lambda: _pid_dead(mcp_child), timeout=5, what="MCP server killed on daemon SIGTERM")
            wait_until(lambda: _pid_dead(grand_child), timeout=5, what="MCP grandchild killed on daemon SIGTERM")
            assert not pc.sock.exists()
        finally:
            if dproc.poll() is None:
                dproc.kill()
                dproc.wait()
    finally:
        pc.sock.unlink(missing_ok=True)
        for p in (proxy_pid, mcp_child, grand_child):
            _cleanup(p)
