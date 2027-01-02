"""An interactive Bash call can yield its wait without abandoning the process or consuming a steer."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import time

import pytest

from fakes import FakeResponses, call, make_session, say
from freehand import control, export, session, ui
from freehand.runtime.agent import Agent, Cancelled
from repl_driver import Driver, wait_until


@pytest.fixture
def agent(tmp_path):
    a = Agent(make_session(tmp_path, "http://127.0.0.1:1"))
    a.start()
    try:
        yield a
    finally:
        a.close_background_commands()


def result(a):
    return next(e for e in export.journal(a.h) if e["kind"] == "tool_result")


def test_steer_reaches_next_request_while_same_process_keeps_running(tmp_path):
    # The command cannot finish until the test releases it after the reply.
    cmd = "echo ready; touch started; until test -f release; do sleep 0.1; done; echo finished; exit 7"
    srv = FakeResponses([[call("bash", 1, command=cmd)], [say("steered")], [say("follow-up")]])
    session.save_setting("bash_background_on_steer_after_s", 0)
    d = session.create(tmp_path, interactive=True, overrides={"api_base": srv.url})
    c = control.Controller(d, tmp_path)
    events, hooks = [], []
    c.listeners.append(events.append)
    c.agent.post_bash_hook = lambda *args: hooks.append(args)
    try:
        c.send("build")
        wait_until((tmp_path / "started").exists, what="command to start")
        proc = c.agent._proc
        c.send("separate turn", mode="queue")
        assert not c.agent.has_background_commands
        c.send("change direction")
        wait_until(lambda: not c.busy, timeout=5, what="both replies before releasing the command")
        assert len(srv.requests) == 3 and not hooks
        items = srv.requests[1]["input"]
        assert "change direction" in json.dumps(items) and "separate turn" not in json.dumps(items)
        receipt = next(i["output"] for i in items if i.get("type") == "function_call_output")
        assert proc.poll() is None and c.agent._proc is None and c.agent.has_background_commands
        assert receipt.startswith("ready\n") and f"[backgrounded, pid {proc.pid}," in receipt
        r = result(c.agent)
        assert r["exit_code"] is None and r["output"] in receipt and r["status_file"] in receipt
        status = Path(r["status_file"])
        assert not status.exists()
        live = next(e for e in events if e["type"] == "tool_end")
        replay = next(e for e in control.history(d) if e["type"] == "tool")
        assert live["ok"] and replay["ok"] and "backgrounded" in live["status"] and "backgrounded" in replay["status"]
        assert "backgrounded" in session.export_markdown(d) and "backgrounded" in export.export_html(d)
        (tmp_path / "release").touch()
        wait_until(lambda: not c.agent.has_background_commands, what="real exit status")
        assert proc.poll() == 7 and len(hooks) == 1 and hooks[0][:2] == (cmd, 7)
        assert json.loads(status.read_text())["exit_code"] == 7
        assert Path(r["output"]).read_text().endswith("ready\nfinished\n")
    finally:
        c.interrupt()
        c.closed = True
        if c.worker:
            c.worker.join(5)
        srv.close()


def test_terminal_enter_steers_and_quitting_reaps_the_background_command(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="sleep 30")], [say("New direction.")]])
    try:
        d = session.create(tmp_path, interactive=True, overrides={"api_base": srv.url,
                                                                 "bash_background_on_steer_after_s": 0})
        drv = Driver(d, tmp_path)
        try:
            drv.send("start work\r")
            wait_until(lambda: drv.app.agent._proc is not None, what="command to start")
            proc = drv.app.agent._proc
            drv.send("change course\r")
            drv.wait_idle(timeout=5)
            assert "New direction." in drv.out and "backgrounded" in drv.out and "failed" not in drv.out
            assert proc.poll() is None and len(srv.requests) == 2
        finally:
            drv.quit()
        assert proc.poll() is not None
    finally:
        srv.close()


def test_maximum_hands_off_without_a_steer_and_keeps_original_deadline(agent):
    agent.cfg.update(bash_max_foreground_s=0.6, bash_background_on_steer_after_s=0)
    text = agent.tool_bash({"command": "sleep 30", "timeout_s": 1}, 1)
    assert ui.bash_parts(text)[1] and "[backgrounded," in text
    r = result(agent)
    assert r["duration_s"] >= 0.6
    wait_until(lambda: not agent.has_background_commands, timeout=3, what="original timeout")
    final = json.loads(Path(r["status_file"]).read_text())
    assert final["killed"] and final["exit_code"] != 0 and 1 <= final["duration_s"] < 1.6


def test_early_steer_waits_for_command_age_and_session_close_reaps_it(agent):
    agent.cfg.update(bash_max_foreground_s=10, bash_background_on_steer_after_s=0.2)
    agent.queue_message("steer")
    start = time.monotonic()
    text = agent.tool_bash({"command": "sleep 30"}, 1)
    assert 0.2 <= time.monotonic() - start < 5 and "[backgrounded," in text
    assert agent.take_inbox() == ["steer"] and agent.has_background_commands
    agent.close_background_commands()
    assert not agent.has_background_commands
    assert json.loads(Path(result(agent)["status_file"]).read_text())["exit_code"] != 0


def test_stopping_a_later_command_only_kills_the_foreground_process(agent):
    agent.cfg["bash_max_foreground_s"] = 0
    assert "[backgrounded," in agent.tool_bash({"command": "sleep 30"}, 1)
    status = Path(result(agent)["status_file"])
    agent.cfg["bash_max_foreground_s"] = None
    with ThreadPoolExecutor(1) as pool:
        foreground = pool.submit(agent.tool_bash, {"command": "sleep 30"}, 2)
        wait_until(lambda: agent._proc is not None, what="foreground command")
        agent.cancel()
        with pytest.raises(Cancelled):
            foreground.result(timeout=5)
    assert agent.has_background_commands and not status.exists()


def test_no_handoff_by_default_or_for_a_withdrawn_steer(agent):
    assert agent.cfg["bash_max_foreground_s"] is agent.cfg["bash_background_on_steer_after_s"] is None
    agent.queue_message("wait")
    assert "[exit 0," in agent.tool_bash({"command": "echo first"}, 1)
    agent.cfg.update(bash_background_on_steer_after_s=0)
    assert agent.unqueue("wait")
    agent.queue_message("shell output", shared=True)
    assert "[exit 0," in agent.tool_bash({"command": "echo second"}, 2)
    assert agent.take_inbox() == ["shell output"]
    assert not agent.has_background_commands


def test_hard_timeout_wins_ties(agent):
    agent.cfg.update(bash_max_foreground_s=1, bash_background_on_steer_after_s=1)
    agent.queue_message("steer")
    assert "[killed after 1s timeout]" in agent.tool_bash({"command": "sleep 30", "timeout_s": 1}, 1)
    assert not agent.has_background_commands


def test_headless_keeps_waiting(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="echo done")], [say("ok")]])
    try:
        agent = Agent(make_session(tmp_path, srv.url, bash_max_foreground_s=0))
        assert agent.run() == 0 and result(agent)["exit_code"] == 0
    finally:
        srv.close()


@pytest.mark.parametrize("key", ["bash_max_foreground_s", "bash_background_on_steer_after_s"])
def test_settings_accept_null_zero_and_fractions_but_not_negative_or_invalid_values(tmp_path, key):
    for value in (None, 0, 0.25):
        session.write_settings({key: value})
        assert session.new_config(tmp_path, interactive=True)[key] == value
    for value in (-1, False, "0", float("inf"), float("nan")):
        session.write_settings({key: value})
        with pytest.raises(session.SettingsError, match=key):
            session.read_settings()


@pytest.mark.parametrize("key", ["bash_max_foreground_s", "bash_background_on_steer_after_s"])
def test_foreground_warning_uses_the_default_timeout_and_warns_on_ties(key):
    for limit in (None, 0, 119.9):
        assert session.bash_foreground_warning({key: limit}) is None
    for limit in (120, 300):
        warning = session.bash_foreground_warning({key: limit})
        assert f"{key} ({limit}s)" in warning and "bash_timeout_s (120s)" in warning
    assert session.bash_foreground_warning({key: 300, "bash_timeout_s": 3600}) is None
    assert session.bash_foreground_warning({key: 10, "bash_timeout_s": 10.5})  # Bash takes whole seconds


def test_terminal_warns_once_per_session_without_warning_the_model(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="echo hello", timeout_s=30)], [say("done")], [say("again")]])
    try:
        cfg = {"api_base": srv.url, "bash_timeout_s": 10, "bash_max_foreground_s": 10,
               "bash_background_on_steer_after_s": 20}
        d = session.create(tmp_path, interactive=True, overrides=cfg)
        drv = Driver(d, tmp_path, width=240)
        try:
            assert "bash_max_foreground_s (10s)" in drv.out and "bash_background_on_steer_after_s (20s)" in drv.out
            drv.turn("run it")
            drv.turn("continue")
            assert drv.out.count("bash_timeout_s (10s)") == 1
            assert len(srv.requests) == 3 and "[exit 0," in json.dumps(srv.requests[1])
            assert "bash_timeout_s (10s)" not in json.dumps(srv.requests)
            assert "bash_timeout_s (10s)" not in (d / "transcript.json").read_text(encoding="utf-8")
        finally:
            drv.quit()
    finally:
        srv.close()
