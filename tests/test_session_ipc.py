"""Inter-session IPC over 0600 Unix domain sockets, offline continuation fallback, CLI `sessions`, and TUI `/send`."""
from __future__ import annotations

import fcntl
import json
from pathlib import Path
import socket
import stat
import subprocess
import sys
import threading

import pytest

from fakes import FakeResponses, call, say
from freehand import control, ipc, session
from pty_driver import Pty, environment
from repl_driver import Driver, wait_until


def _run_cli_subproc(argv: list[str], cwd: Path, env: dict[str, str],
                     *, stdin_text: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "freehand", *argv],
        cwd=cwd,
        env=env,
        input=stdin_text,
        text=True,
        capture_output=True,
        timeout=30,
    )


def test_socket_permissions_surfaces_unresponsive_guard_and_ambiguity(tmp_path):
    sid = "20261208-120000-abcdef"
    srv_tui = ipc.SessionServer(sid, lambda req: {"ok": True, "surface": "tui", "busy": False}, surface="tui")
    srv_web = ipc.SessionServer(sid, lambda req: {"ok": True, "surface": "web", "busy": False}, surface="web")
    try:
        path_tui = ipc.socket_path(sid, "tui")
        path_web = ipc.socket_path(sid, "web")
        assert path_tui.exists() and path_web.exists() and path_tui != path_web
        assert stat.S_IMODE(path_tui.lstat().st_mode) == 0o600
        assert stat.S_IMODE(path_tui.parent.lstat().st_mode) == 0o700
        assert ipc.ping_session(sid) == {"ok": True, "surface": "tui", "busy": False}

        # Closing TUI leaves the Web surface reachable (and vice versa).
        srv_tui.close()
        assert not path_tui.exists() and path_web.exists()
        assert ipc.ping_session(sid) == {"ok": True, "surface": "web", "busy": False}

        # A foreground replacement taking over a surface survives the old listener's close().
        srv_web2 = ipc.SessionServer(sid, lambda req: {"ok": True, "surface": "web", "busy": True},
                                     surface="web", replace=True)
        try:
            srv_web.close()
            assert path_web.exists()
            assert ipc.ping_session(sid) == {"ok": True, "surface": "web", "busy": True}
        finally:
            srv_web2.close()
        assert not path_web.exists()
    finally:
        srv_tui.close()
        srv_web.close()

    # A live kernel listener that does not respond within timeout (e.g. Ctrl-Z) must NOT be unlinked.
    sdir = session.create(tmp_path, interactive=True)
    frozen_path = ipc.socket_path(sdir.name, "tui")
    raw_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    raw_sock.bind(str(frozen_path))
    raw_sock.listen(4)
    try:
        ping = ipc.ping_session(sdir.name)
        assert ping is not None and ping.get("unresponsive") is True
        assert frozen_path.exists()
        with pytest.raises(ipc.IpcError, match="not responding"):
            ipc.deliver(sdir, "hello")
    finally:
        raw_sock.close()
        frozen_path.unlink(missing_ok=True)

    # Ambiguous prefix "20" never falls through to an accidental suffix match; oversized payloads fail upfront.
    d1 = session.create(tmp_path, interactive=True)
    assert ipc.resolve_session("") is None
    assert ipc.resolve_session("../trash") is None
    assert ipc.resolve_session("20") is None
    with pytest.raises(ipc.IpcError, match="512 KiB"):
        ipc.deliver(d1, "x" * (ipc.MAX_IPC_BYTES + 1))

    # Default Controller (as used by ACP) does NOT register a web IPC socket unless ipc_listen=True.
    acp_ctl = control.Controller(d1, tmp_path)
    try:
        assert ipc.ping_session(d1.name) is None
    finally:
        acp_ctl.closed = True


def test_live_controller_receive_wait_busy_queue_turn_scoping_and_timeout(tmp_path):
    started = tmp_path / "started"
    gate = tmp_path / "gate"
    srv = FakeResponses([
        [say("pong from web")],
        [call("bash", 1, command=f"touch {started}; while [ ! -f {gate} ]; do sleep 0.05; done")],
        [say("handled both")],
        [say("deferred browser turn 3")],
    ])
    session.save_setting("api_base", srv.url)
    sdir = session.create(tmp_path, interactive=True, web=True)
    ctl = control.Controller(sdir, tmp_path, ipc_listen=True)
    try:
        res = ipc.deliver(sdir, "ping web", sender="peer-a", wait=True)
        assert res["ok"] is True and res["mode"] == "live" and res["delivery"] == "started"
        assert res["reply"] == "pong from web"
        assert "[from peer-a] ping web" in json.dumps(srv.requests[0]["input"])

        ctl.send("hold turn")
        wait_until(started.exists, what="tool command running")

        # Queue a separate deferred browser follow-up (Turn 3) AFTER the current turn.
        ctl.send("browser follow-up", mode="queue")

        with pytest.raises(ipc.IpcError, match="timed out"):
            ipc.deliver(sdir, "impatient", sender="peer-t", wait=True, timeout=0.2)

        before_listeners = len(ctl.listeners)
        box: list[dict] = []
        t = threading.Thread(
            target=lambda: box.append(ipc.deliver(sdir, "steer note", sender="peer-b", wait=True)),
            daemon=True,
        )
        t.start()
        wait_until(lambda: len(ctl.listeners) > before_listeners, what="ipc wait listener registered")
        assert not any("steer note" in q for q in ctl.queued)
        gate.write_text("open")
        t.join(15)
        # Waiter resolves with Turn 2's reply ("handled both"), NOT Turn 3's deferred reply!
        assert box and box[0]["ok"] is True and box[0]["delivery"] == "queued"
        assert box[0]["reply"] == "handled both"
        assert "[from peer-b] steer note" in json.dumps(srv.requests[2]["input"])
        wait_until(lambda: not ctl.busy, what="deferred turn 3 finished")
    finally:
        gate.write_text("open")
        ctl.closed = True
        srv.close()
    assert ipc.ping_session(sdir.name) is None


def test_live_tui_draft_paste_expansion_and_cli_flag_positions(tmp_path, isolated_home):
    work = tmp_path / "work"
    work.mkdir()
    srv = FakeResponses([[say("got message in B")]])
    session.save_setting("api_base", srv.url)
    session.save_setting("session_titles", "off")
    session.set_trust(work, True)
    dir_a = session.create(work, interactive=True)
    dir_b = session.create(work, interactive=True)
    session.set_title(dir_a, "Frontend")
    env = environment(tmp_path, isolated_home, OPENAI_API_KEY="sk-test")

    pty_a = Pty(["--resume", dir_a.name], work, env)
    drv_b = Driver(dir_b, work)
    try:
        pty_a.wait_for("Ask anything")

        # Parent-before-action flags (`sessions --all --json list`) work identically to post-action flags.
        proc_list = _run_cli_subproc(["sessions", "--all", "--json", "list"], work, env)
        assert proc_list.returncode == 0, proc_list.stderr
        listed = {row["id"]: row for row in json.loads(proc_list.stdout)}
        assert listed[dir_a.name]["live"] is True and listed[dir_a.name]["surface"] == "tui"
        assert listed[dir_b.name]["live"] is True and listed[dir_b.name]["surface"] == "tui"

        # Both `sessions -y rm <id>` and `sessions rm -y <id>` parse and refuse while live.
        proc_rm = _run_cli_subproc(["sessions", "-y", "rm", dir_b.name], work, env)
        assert proc_rm.returncode == 1 and "currently open" in proc_rm.stderr

        # User in Session B is mid-typing a draft when Session A runs `/send <b-tail> ...` with a paste placeholder.
        drv_b.send("my unfinished draft")
        wait_until(lambda: drv_b.app.prompt.buffer.text == "my unfinished draft", what="draft in B")

        pty_a.send(f"/send {dir_b.name[-6:]} schema v2 is ready\r")
        pty_a.wait_for(f"Sent to {dir_b.name}")
        wait_until(lambda: "got message in B" in drv_b.out, what="reply rendered in B")
        drv_b.wait_idle()

        assert drv_b.app.prompt.buffer.text == "my unfinished draft"
        sent_to_b = json.dumps(srv.requests[0]["input"])
        assert "Frontend" in sent_to_b and "schema v2 is ready" in sent_to_b

        proc_read = _run_cli_subproc(["sessions", "--json", "read", dir_b.name], work, env)
        assert proc_read.returncode == 0
        assert json.loads(proc_read.stdout)["replies"][-1]["text"] == "got message in B"

        pty_a.send("\x04")
        assert pty_a.wait_exit() == 0
        drv_b.send("\x03")
        wait_until(lambda: drv_b.app.prompt.buffer.text == "", what="draft cleared in B")
        drv_b.quit()
    finally:
        pty_a.close()
        srv.close()


def test_offline_send_context_rewind_literal_slash_credential_hygiene_and_errors(tmp_path, isolated_home, monkeypatch):
    srv = FakeResponses([
        [say("seed caller")],
        [say("fresh offline reply")],
        [say("literal slash reply")],
    ])
    session.save_setting("api_base", srv.url)
    session.set_trust(tmp_path, True)
    (tmp_path / "AGENTS.md").write_text("PROJECT_MARKER_RULE\n", encoding="utf-8")

    # Caller has NO stored title, and its first user message contains a sensitive token.
    caller_dir = session.create(tmp_path, interactive=True)
    d_caller = Driver(caller_dir, tmp_path)
    d_caller.turn("Bearer sk-SUPER-SECRET-TOKEN-DO-NOT-LEAK")
    d_caller.quit()

    # Target is a brand-new unused interactive session on disk.
    target_dir = session.create(tmp_path, interactive=True)
    env = environment(tmp_path, isolated_home, OPENAI_API_KEY="sk-test", FREEHAND_SESSION=str(caller_dir))
    try:
        monkeypatch.setenv("FREEHAND_SESSION", str(caller_dir))
        with pytest.raises(ipc.IpcError, match="cannot --wait on the current session"):
            ipc.deliver(caller_dir, "loopback", wait=True)

        # 1. Unused offline session gets first-message context_block, rewind checkpoint, and ID-only sender attribution.
        proc = _run_cli_subproc(["sessions", "send", target_dir.name[-6:], "status report?"], tmp_path, env)
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.strip() == "fresh offline reply"
        req1 = json.dumps(srv.requests[1]["input"])
        assert "PROJECT_MARKER_RULE" in req1
        assert caller_dir.name in req1
        assert "sk-SUPER-SECRET-TOKEN-DO-NOT-LEAK" not in req1
        msgs = json.loads((target_dir / "messages.json").read_text(encoding="utf-8"))
        assert len(msgs) == 1 and "status report?" in msgs[0]["text"]

        # 2. Slash-prefixed message (`/review`) is sent literally offline without usercommand expansion.
        proc_slash = _run_cli_subproc(["sessions", "send", "--from", "", target_dir.name, "/review"], tmp_path, env)
        assert proc_slash.returncode == 0
        assert proc_slash.stdout.strip() == "literal slash reply"
        req2 = json.dumps(srv.requests[2]["input"])
        assert '"/review"' in req2

        # 3. Stop/error status offline exits 1 with stderr diagnostic and empty stdout.
        session.save_setting("api_base", "http://127.0.0.1:9")
        bad_target = session.create(tmp_path, interactive=True, overrides={"retry_budget_s": 0})
        proc_err = _run_cli_subproc(["sessions", "send", bad_target.name, "will fail"], tmp_path, env)
        assert proc_err.returncode == 1
        assert proc_err.stdout == ""
        assert "Could not complete turn" in proc_err.stderr

        # 4. Held session.lock refuses cleanly.
        lock_file = target_dir / ".state" / "session.lock"
        with open(lock_file, "a+") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                proc_busy = _run_cli_subproc(["sessions", "send", target_dir.name, "while locked"], tmp_path, env)
                assert proc_busy.returncode == 1 and "busy in another process" in proc_busy.stderr
            finally:
                fcntl.flock(lf, fcntl.LOCK_UN)
    finally:
        srv.close()


def test_interrupted_turn_preserves_shared_shell_isolates_peer_ipc_and_fails_cli_wait(tmp_path, isolated_home):
    started = tmp_path / "started"
    gate = tmp_path / "gate"
    srv = FakeResponses([
        [say("turn one reply")],
        [say("preamble before bash"),
         call("bash", 1, command=f"touch {started}; while [ ! -f {gate} ]; do sleep 0.05; done")],
    ])
    session.save_setting("api_base", srv.url)
    sdir = session.create(tmp_path, interactive=True)
    env = environment(tmp_path, isolated_home, OPENAI_API_KEY="sk-test")
    drv = Driver(sdir, tmp_path)
    try:
        drv.turn("first turn")

        # Test collapsed paste expansion end-to-end through `on_paste` -> `send_session_command`.
        peer_target = session.create(tmp_path, interactive=True)
        big_paste = "\n".join(f"pasted-line-{i}" for i in range(25))
        token = drv.app.on_paste(big_paste)
        assert "[Pasted text #1 +25 lines]" in token
        srv.script.insert(1, [say("received big paste")])
        drv.app.send_session_command(f"{peer_target.name} {token}")
        assert "pasted-line-24" in json.dumps(srv.requests[1]["input"])

        drv.send("second turn\r")
        wait_until(started.exists, what="second turn bash running")

        # Simulate user's own shared `!` shell output queued on agent + user's typed follow-up + waited CLI peer send.
        drv.app.agent.queue_message("I ran this command myself:\n$ echo hi\nhi\n[exit 0]")
        drv.send("my own queued follow-up\r")
        wait_until(lambda: "my own queued follow-up" in drv.app.queued, what="user follow-up queued")

        cli_box: list[subprocess.CompletedProcess[str]] = []
        t = threading.Thread(
            target=lambda: cli_box.append(
                _run_cli_subproc(["sessions", "send", "--wait", sdir.name, "peer note"], tmp_path, env)
            ),
            daemon=True,
        )
        t.start()
        wait_until(lambda: len(drv.app._ipc_waiters) == 1, what="peer waiter registered")

        # User presses Esc: neither Turn 1's reply nor Turn 2's preamble leaks to the waited CLI caller,
        # CLI exits 1 with empty stdout, user's own follow-up + shared `!` output return to input, peer note does NOT.
        drv.send("\x1b")
        drv.wait_idle()
        t.join(15)

        buf_text = drv.app.prompt.buffer.text
        assert "my own queued follow-up" in buf_text
        assert "I ran this command myself" in buf_text
        assert "peer note" not in buf_text
        assert cli_box and cli_box[0].returncode == 1
        assert cli_box[0].stdout == ""
        assert "interrupted" in cli_box[0].stderr

        drv.send("\x03")
        wait_until(lambda: drv.app.prompt.buffer.text == "", what="cleared input")
        drv.quit()
    finally:
        gate.write_text("open")
        srv.close()


def test_locked_offline_no_phantom_records_failed_controller_cleanup_and_multiparagraph(tmp_path):
    # 1. Locked offline session leaves messages.json and snapshots.json untouched.
    locked_dir = session.create(tmp_path, interactive=True)
    (locked_dir / ".state").mkdir(exist_ok=True)
    with open(locked_dir / ".state" / "session.lock", "a+") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with pytest.raises(ipc.IpcError, match="busy in another process"):
                ipc.run_offline_turn(locked_dir, "should not write checkpoint")
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)
    assert not (locked_dir / "messages.json").exists()
    assert not (locked_dir / "snapshots.json").exists()

    # 2. Failed Web Controller turn returns structured ok=False and never leaks undelivered IPC into next turn.
    started = tmp_path / "started"
    gate = tmp_path / "gate"

    def step1_fail(_body):
        started.write_text("in_call")
        wait_until(gate.exists, timeout=10, what="gate opened")
        raise ConnectionResetError("simulated drop during step 1")

    srv = FakeResponses([step1_fail])
    session.save_setting("api_base", srv.url)
    web_dir = session.create(tmp_path, interactive=True, web=True, overrides={"retry_budget_s": 0})
    ctl = control.Controller(web_dir, tmp_path, ipc_listen=True)
    try:
        ctl.send("turn that will fail on step 1")
        wait_until(started.exists, what="step 1 model call in flight")

        box: list[dict] = []
        t = threading.Thread(
            target=lambda: box.append(ipc.deliver(web_dir, "queued before api failure", sender="peer", wait=True)),
            daemon=True,
        )
        t.start()
        wait_until(lambda: len(ctl.listeners) == 1, what="wait listener active")

        # Release Step 1 to fail before Agent._loop ever drains _inbox.
        gate.write_text("open")
        t.join(15)
        wait_until(lambda: not ctl.busy, what="controller idle after error")
        assert box and box[0]["ok"] is False and box[0]["mode"] == "live" and box[0]["reply"] == ""

        # Point controller at a healthy server: next turn must NOT contain "queued before api failure".
        srv2 = FakeResponses([[say("clean next turn")]])
        try:
            ctl.agent.cfg["api_base"] = srv2.url
            res_next = ipc.deliver(web_dir, "First para\n\nSecond para", sender="peer2", wait=True)
            assert res_next["ok"] is True and res_next["reply"] == "clean next turn"
            sent_next = json.dumps(srv2.requests[0]["input"])
            assert "queued before api failure" not in sent_next
            assert "First para\\n\\nSecond para" in sent_next
        finally:
            srv2.close()
    finally:
        gate.write_text("open")
        ctl.closed = True
        srv.close()

