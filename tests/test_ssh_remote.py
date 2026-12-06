"""SSH remote workspaces: locations, the remote runner, sessions, the agent and the CLI.

Everything runs against a fake `ssh` (tests/fake_ssh.py): it parses options like ssh does, then runs the remote
command locally the way sshd runs it (a new session, HOME = a tmp "remote home", stdio relayed over pipes), and
logs every call. No test ever connects to a real host or reads ~/.ssh.
"""
from __future__ import annotations

import json
import os
import platform
import sys
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from freehand import cli, control, inputs, session, usercommands
from freehand.runtime import auth, remote
from freehand.runtime.agent import Agent, Cancelled
from freehand.snapshots import Snapshots
from freehand.terminals import Terminal
from fakes import FakeResponses, TEST_PRICING, call, say
from repl_driver import Driver, wait_until
from ssh_helpers import FakeSsh, probe
from test_server import Client

REMOTE_SHELLS = [p for p in ("/bin/dash", "/bin/sh", "/bin/bash") if os.path.exists(p)]


def remote_session(fake_ssh: FakeSsh, tmp_path, **overrides) -> Path:
    """A session created the way the CLI creates one, in the fake remote's work folder."""
    p = probe(fake_ssh)
    cfg = {"model": "fake", "api_key_env": None, "pricing_per_token": TEST_PRICING}
    cfg.update(overrides)
    return session.create(Path(remote.canonical("devbox", p["path"])), interactive=True, remote=p, overrides=cfg)


def live_in_group(pgid: int) -> list[str]:
    """Command lines of the live (not zombie) processes in the process group *pgid*."""
    out = subprocess.run(["ps", "-eo", "pgid=,stat=,command="], capture_output=True, text=True)
    found = []
    for line in out.stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0] == str(pgid) and "Z" not in parts[1]:
            found.append(parts[2])
    return found


def wait_group_gone(pgid: int, timeout: float = 10) -> None:
    wait_until(lambda: not live_in_group(pgid), timeout, f"process group {pgid} to be gone")


def _payload_cwd(path: Path) -> str | None:
    """The hook payload's cwd once the JSON is complete, else None (the file appears before its contents)."""
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("cwd")
    except (ValueError, OSError):
        return None


# ---- 1. locations -------------------------------------------------------------------------------------------------- #
def test_parse_and_is_remote():
    assert remote.parse("devbox:~/x") == remote.Location("devbox", "~/x")
    assert remote.parse("me@devbox:/a/b") == remote.Location("me@devbox", "/a/b")
    assert remote.parse("devbox:") == remote.Location("devbox", "")
    assert str(remote.parse("devbox:/a/b")) == "devbox:/a/b"
    assert remote.is_remote("devbox:/x") and remote.is_remote(Path("devbox:/x"))
    assert not remote.is_remote("/tmp/x") and not remote.is_remote("src/x") and not remote.is_remote("")
    assert remote.location("devbox:/x") == remote.Location("devbox", "/x")
    assert remote.location("/tmp/x") is None and remote.location("src/x") is None
    for s in ("devbox:/home/me/proj", "me@devbox:/home/me/proj"):
        assert str(Path(s)) == s                          # Path(canonical) round-trips through str()
        assert remote.parse(str(Path(s))) == remote.parse(s)
    for bad in ("-oProxyCommand=x:/a", "a@-b:/x", "-bad:/x", "devbox:/", "no colon here"):
        with pytest.raises(ValueError):
            remote.parse(bad)
    assert remote.canonical("devbox", "/home/me/") == "devbox:/home/me"
    with pytest.raises(ValueError):
        remote.canonical("devbox", "/")


# ---- 2. ssh_argv and the control dir ------------------------------------------------------------------------------- #
def test_ssh_argv_options_and_control_dir(tmp_path, monkeypatch):
    # a FREEHAND_HOME short enough for a socket path (tmp_path itself is long on macOS)
    home = Path(f"/tmp/fh-ctl-{os.getpid()}")
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("FREEHAND_HOME", str(home))
    argv = remote.ssh_argv("devbox")
    assert argv[-2:] == ["--", "devbox"]                  # the host after --: never an ssh option
    for opt in ("-T", "-x", "-o", "BatchMode=yes", "-o", "ClearAllForwardings=yes", "-o", "ConnectTimeout=15",
                "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3"):
        assert opt in argv
    d = remote.control_dir()
    assert d == home / "ssh" and d.is_dir() and (d.stat().st_mode & 0o777) == 0o700
    assert f"ControlPath={d}/%C" in argv and "ControlMaster=auto" in argv and "ControlPersist=10m" in argv

    # a FREEHAND_HOME too long for a socket path: the shared short base
    monkeypatch.setenv("FREEHAND_HOME", str(tmp_path / ("x" * 60)))
    short = tmp_path / "short-base"
    monkeypatch.setattr(remote, "SHORT_BASE", short)
    d2 = remote.control_dir()
    expected = short / f"freehand-ssh-{os.getuid()}"
    assert d2 == expected and d2.is_dir()

    # group/other bits are taken away
    expected.chmod(0o755)
    assert remote.control_dir() == expected and (expected.stat().st_mode & 0o777) == 0o700

    # a symlink there: no multiplexing
    shutil.rmtree(expected)
    expected.symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    assert remote.control_dir() is None
    expected.unlink()
    expected.mkdir()

    # not owned by us: no multiplexing
    other = os.getuid() + 1
    monkeypatch.setattr(remote.os, "getuid", lambda: other)
    assert remote.control_dir() is None


# ---- 3. probe ------------------------------------------------------------------------------------------------------ #
def test_probe_paths_login_noise_and_failures(fake_ssh):
    home = fake_ssh.home
    (home / "real").mkdir()
    (home / "link").symlink_to(home / "real")
    (home / ".profile").write_text("echo noise-from-login-file\n")
    for raw, want in (("~", home), ("~/link", home / "real"), ("link", home / "real"),
                      (str(home / "link"), home / "real")):
        p = remote.probe("devbox", raw)
        assert p["host"] == "devbox"
        assert p["path"] == str(want.resolve())            # cd -P: the physical path, not the link
        assert p["user"] and p["home"] == str(home)
        assert p["os"] == platform.system() and p["release"] and p["machine"]
        assert p["shell"]
        assert p["bash"].endswith("bash") and p["git"]        # found inside the login shell's PATH
        assert p["login_path"]
        assert "noise-from-login-file" not in json.dumps(p)
    with pytest.raises(remote.RemoteError, match="no folder ~/nowhere on devbox"):
        remote.probe("devbox", "~/nowhere")
    with pytest.raises(remote.RemoteError) as exc:
        remote.probe("unreachable", "~/x")
    msg = str(exc.value)
    assert "Connection refused" in msg and "BatchMode=yes" in msg   # ssh's stderr plus the hint


# ---- 4. Command ---------------------------------------------------------------------------------------------------- #
def make_command(fake_ssh, cmd, mirror=False, shell="/bin/sh", sink=None, timeout=30):
    work = str(fake_ssh.home / "work")
    chunks: list[bytes] = []
    c = remote.Command("devbox", work, cmd, sink=sink or chunks.append, shell=shell,
                       mirror=str(fake_ssh.home / "work" / "mirror.txt") if mirror else None)
    return c, chunks


def test_command_output_exit_code_and_marker(fake_ssh):
    (fake_ssh.home / "work").mkdir()
    c, chunks = make_command(fake_ssh, "echo hi; echo err >&2; exit 3", mirror=True)
    assert c.wait(30) == 3
    assert b"".join(chunks) == b"hi\nerr\n"
    assert c.ended and c.remote_sum is None              # no mirror file yet: the marker reports "-"

    c, chunks = make_command(fake_ssh, "printf nonl")
    assert c.wait(30) == 0
    assert b"".join(chunks) == b"nonl"                   # no newline added when the output ended without one

    c, chunks = make_command(fake_ssh, "echo line")
    assert c.wait(30) == 0 and b"".join(chunks) == b"line\n"

    # a 200 KB command is not swallowed by the watchdog (the function wrapper keeps it on one read)
    c, chunks = make_command(fake_ssh, "head -c 200000 /dev/zero | tr '\\0' x")
    assert c.wait(60) == 0 and len(b"".join(chunks)) == 200000


def test_command_returns_while_a_background_job_holds_the_pipe(fake_ssh):
    (fake_ssh.home / "work").mkdir()
    t0 = time.time()
    c, chunks = make_command(fake_ssh, "sleep 5 & echo x")
    assert c.wait(30) == 0
    assert time.time() - t0 < 2                          # the end marker ends the call, not the pipe
    assert b"".join(chunks) == b"x\n"


@pytest.mark.parametrize("remote_sh", REMOTE_SHELLS)
def test_command_kill_cleans_the_process_group(fake_ssh, monkeypatch, remote_sh):
    monkeypatch.setenv("FAKE_SSH_SH", remote_sh)
    (fake_ssh.home / "work").mkdir()
    c, _ = make_command(fake_ssh, "sleep 30 & sleep 30")
    wait_until(lambda: any(e["command"] == "sh -s" for e in fake_ssh.entries()), 10, "the ssh call")
    pgid = fake_ssh.child_pid("sh -s")
    wait_until(lambda: len(live_in_group(pgid)) >= 3, 10, "the sleeps to start")
    c.kill()
    c.wait()
    wait_group_gone(pgid)                                # zombies allowed, live processes not


def test_command_normal_finish_keeps_nohup_jobs(fake_ssh):
    (fake_ssh.home / "work").mkdir()
    c, _ = make_command(fake_ssh, "nohup sleep 30 >/dev/null 2>&1 & echo started")
    assert c.wait(30) == 0
    pgid = fake_ssh.child_pid("sh -s")
    wait_until(lambda: any("sleep 30" in x for x in live_in_group(pgid)), 10, "the nohup'd job to run")
    subprocess.run(["kill", "-9", "--", f"-{pgid}"], check=False)   # teardown: it lives on purpose


@pytest.mark.parametrize("remote_sh", REMOTE_SHELLS)
def test_command_wait_timeout_then_kill(fake_ssh, monkeypatch, remote_sh):
    monkeypatch.setenv("FAKE_SSH_SH", remote_sh)
    (fake_ssh.home / "work").mkdir()
    c, _ = make_command(fake_ssh, "sleep 30")
    wait_until(lambda: fake_ssh.entries(), 10, "the ssh call")
    pgid = fake_ssh.child_pid("sh -s")
    with pytest.raises(subprocess.TimeoutExpired):
        c.wait(timeout=0.5)
    c.kill()
    c.wait()
    wait_group_gone(pgid)


def test_command_short_output_is_live_before_the_marker(fake_ssh):
    (fake_ssh.home / "work").mkdir()
    chunks: list[bytes] = []
    t0 = time.time()
    c = remote.Command("devbox", str(fake_ssh.home / "work"), "printf 'ready\\n'; sleep 5",
                       sink=chunks.append, shell="/bin/sh")
    wait_until(lambda: b"ready" in b"".join(chunks), 10, "the live line")
    assert time.time() - t0 < 2 and c.returncode is None      # shown while the command still runs
    assert c.wait(30) == 0
    assert b"ready\n" in b"".join(chunks)


def test_command_short_output_survives_a_timeout_with_a_held_pipe(fake_ssh, monkeypatch):
    monkeypatch.setenv("FAKE_SSH_HOLD", "5")   # the mux master keeps the pipe open after ssh is gone
    (fake_ssh.home / "work").mkdir()
    chunks: list[bytes] = []
    t0 = time.time()
    c = remote.Command("devbox", str(fake_ssh.home / "work"), "printf ready; sleep 30",
                       sink=chunks.append, shell="/bin/sh")
    with pytest.raises(subprocess.TimeoutExpired):
        c.wait(timeout=0.5)
    c.kill()
    c.wait()
    assert time.time() - t0 < 4                                # well before the 5 s hold ends
    assert b"ready" in b"".join(chunks)                        # the short output was not lost


def test_run_drops_login_file_noise(fake_ssh, monkeypatch):
    """what the login files print before the script runs must not reach run()'s callers."""
    p = probe(fake_ssh)
    monkeypatch.setenv("FAKE_SSH_NOISE", "noise-from-login-files\n")
    out = remote.run("devbox", p["path"], ["printf", "x"])
    assert out.stdout == b"x" and out.returncode == 0
    # without the noise the output is byte-exact too (and the token never leaks)
    monkeypatch.setenv("FAKE_SSH_NOISE", "")
    out = remote.run("devbox", p["path"], ["printf", "x"])
    assert out.stdout == b"x"


def test_command_unreachable_keeps_sshs_own_error(fake_ssh):
    chunks: list[bytes] = []
    c = remote.Command("unreachable", "/tmp", "true", sink=chunks.append, shell="/bin/sh")
    assert c.wait(30) == 255
    assert b"Connection refused" in b"".join(chunks)


def test_command_constructor_does_not_block_on_a_slow_host(fake_ssh, monkeypatch):
    monkeypatch.setenv("FAKE_SSH_DELAY", "3")   # the host reads nothing from stdin for 3 s
    (fake_ssh.home / "work").mkdir()
    big = "echo " + "x" * 300_000                 # over the pipe buffer: the write would block
    t0 = time.time()
    c = remote.Command("devbox", str(fake_ssh.home / "work"), big, sink=lambda b: None, shell="/bin/sh")
    assert time.time() - t0 < 1                   # the constructor returns at once, the script is written later
    c.kill()                                      # and cancel works while the write is still pending
    c.wait()


# ---- 5. the agent -------------------------------------------------------------------------------------------------- #
def test_agent_runs_bash_remotely(fake_ssh, tmp_path):
    srv = FakeResponses([[say("Let me create it."), call("bash", 1, command="echo hello > made.txt; cat made.txt")],
                         [say("made.txt written")]])
    try:
        session.save_setting("api_base", srv.url)
        d = remote_session(fake_ssh, tmp_path)
        agent = Agent(d)
        agent.log_to_stderr = False
        agent.start()
        status, summary = agent.submit("make the file")
    finally:
        srv.close()
    assert status == "replied" and summary == "made.txt written"
    assert (fake_ssh.home / "work" / "made.txt").read_text() == "hello\n"
    assert not (tmp_path / "made.txt").exists()          # nothing ran locally
    items = json.loads((d / "transcript.json").read_text(encoding="utf-8"))["items"]
    out = next(i for i in items if i.get("type") == "function_call_output")
    assert "hello" in out["output"] and "[exit 0," in out["output"]
    probe = agent.cfg["remote"]
    assert f"{probe['home']}/.cache/freehand/sessions/{d.name}/transcript.json" in agent.prompt
    assert f"as {probe['user']} in the workdir" in agent.tools[0]["description"]
    assert agent.user == probe["user"]


@pytest.mark.parametrize("remote_sh", REMOTE_SHELLS)
def test_agent_remote_timeout_kills_the_group(fake_ssh, tmp_path, monkeypatch, remote_sh):
    monkeypatch.setenv("FAKE_SSH_SH", remote_sh)
    srv = FakeResponses([[call("bash", 1, command="sleep 30", timeout_s=1)], [say("ok")]])
    try:
        session.save_setting("api_base", srv.url)
        d = remote_session(fake_ssh, tmp_path)
        agent = Agent(d)
        agent.log_to_stderr = False
        agent.start()
        agent.submit("sleep a while")
        pgid = fake_ssh.child_pid("sh -s")
        wait_group_gone(pgid)
        items = json.loads((d / "transcript.json").read_text(encoding="utf-8"))["items"]
        out = next(i for i in items if i.get("type") == "function_call_output")
        assert "[killed after 1s timeout]" in out["output"]
    finally:
        srv.close()


def test_agent_keeps_short_output_of_a_timed_out_command(fake_ssh, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_SSH_HOLD", "5")   # the pipe stays open after ssh is gone, like a ControlMaster master
    srv = FakeResponses([[call("bash", 1, command="printf ready; sleep 30", timeout_s=1)], [say("ok")]])
    try:
        session.save_setting("api_base", srv.url)
        d = remote_session(fake_ssh, tmp_path)
        agent = Agent(d)
        agent.log_to_stderr = False
        agent.start()
        t0 = time.time()
        agent.submit("run it")
        assert time.time() - t0 < 4                              # well before the 5 s hold ends
        items = json.loads((d / "transcript.json").read_text(encoding="utf-8"))["items"]
        out = next(i for i in items if i.get("type") == "function_call_output")
        assert "ready" in out["output"] and "[killed after 1s timeout]" in out["output"]
    finally:
        srv.close()


def test_agent_remote_cancel_stops_a_running_command(fake_ssh, tmp_path):
    srv = FakeResponses([[call("bash", 1, command="echo $$ > cmd.pid; sleep 30")], [say("stopped")]])
    try:
        session.save_setting("api_base", srv.url)
        d = remote_session(fake_ssh, tmp_path)
        agent = Agent(d)
        agent.log_to_stderr = False
        agent.start()
        done = threading.Event()

        def work():
            try:
                agent.submit("sleep")
            except Cancelled:
                done.set()

        t = threading.Thread(target=work)
        t.start()
        # the redirect creates the file before the command writes into it: wait for the pid itself
        wait_until(lambda: (fake_ssh.home / "work" / "cmd.pid").exists()
                   and (fake_ssh.home / "work" / "cmd.pid").read_text().strip().isdigit(), 20,
                   "the remote command to start")
        pid = int((fake_ssh.home / "work" / "cmd.pid").read_text())
        pgid = int(subprocess.run(["ps", "-o", "pgid=", "-p", str(pid)], capture_output=True,
                                  text=True).stdout.strip())
        t0 = time.time()
        agent.cancel()
        t.join(10)
        assert not t.is_alive() and done.is_set() and time.time() - t0 < 5
        wait_group_gone(pgid)
    finally:
        srv.close()


def _rewrite_mirror(text: str) -> str:
    """A bash command that rewrites the model's own transcript mirror."""
    items = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}]
    return ("cat > $FREEHAND_SESSION/transcript.json <<'EOF'\n"
            + json.dumps({"items": items}) + "\nEOF\n")


def test_agent_uploads_the_transcript_once_and_adopts_remote_edits(fake_ssh, tmp_path):
    srv = FakeResponses([[say("one"), call("bash", 1, command="echo first > one.txt"),
                          say("two"), call("bash", 2, command=_rewrite_mirror("edited by the model"))],
                         [say("adopted")]])
    try:
        session.save_setting("api_base", srv.url)
        d = remote_session(fake_ssh, tmp_path)
        agent = Agent(d)
        agent.log_to_stderr = False
        agent.start()
        status, summary = agent.submit("work")
    finally:
        srv.close()
    assert status == "replied" and summary == "adopted"
    # uploaded once, before the first command, and not again while the local file is unchanged
    assert len(fake_ssh.uploads()) == 1
    items = json.loads((d / "transcript.json").read_text(encoding="utf-8"))["items"]
    texts = [c.get("text", "") for i in items if i.get("role") == "user" for c in i.get("content") or []]
    assert "edited by the model" in texts                  # the mid-turn load adopted the remote edit


def test_agent_reuploads_after_the_model_deletes_the_mirror(fake_ssh, tmp_path):
    srv = FakeResponses([[say("one"), call("bash", 1, command="echo one"),
                          say("two"), call("bash", 2, command="rm $FREEHAND_SESSION/transcript.json && echo gone"),
                          say("three"), call("bash", 3, command="echo three")],
                         [say("done")]])
    try:
        session.save_setting("api_base", srv.url)
        d = remote_session(fake_ssh, tmp_path)
        agent = Agent(d)
        agent.log_to_stderr = False
        agent.start()
        assert agent.submit("work") == ("replied", "done")
    finally:
        srv.close()
    assert len(fake_ssh.uploads()) == 2                    # once before the first, once after the mirror vanished


def test_agent_truncated_output_names_the_remote_outputs_path(fake_ssh, tmp_path):
    srv = FakeResponses([[call("bash", 1, command="head -c 50000 /dev/zero | tr '\\0' y")], [say("big")]])
    try:
        session.save_setting("api_base", srv.url)
        d = remote_session(fake_ssh, tmp_path, tool_output_max_chars=200)
        agent = Agent(d)
        agent.log_to_stderr = False
        agent.start()
        agent.submit("make a lot of output")
        items = json.loads((d / "transcript.json").read_text(encoding="utf-8"))["items"]
        out = next(i for i in items if i.get("type") == "function_call_output")
        remote_path = f"{fake_ssh.home}/.cache/freehand/sessions/{d.name}/outputs/t001_c1.txt"
        assert f"full output: {remote_path}" in out["output"]
        assert not str(d / "log" / "outputs") .startswith(remote_path)
        assert Path(remote_path).is_file() and Path(remote_path).stat().st_size >= 50000
    finally:
        srv.close()


def test_agent_uploads_the_full_output_only_when_it_is_truncated(fake_ssh, tmp_path):
    """the upload happens when the text is actually truncated, not when the raw file (with its
    `$ cmd` header) merely exceeds the limit."""
    srv = FakeResponses([[call("bash", 1, command="echo hi")], [say("ok")]])
    try:
        session.save_setting("api_base", srv.url)
        d = remote_session(fake_ssh, tmp_path, tool_output_max_chars=10)
        agent = Agent(d)
        agent.log_to_stderr = False
        agent.start()
        agent.submit("run it")
        assert not any("/outputs/" in e["command"] for e in fake_ssh.entries())
    finally:
        srv.close()


def test_upload_file_streams_the_contents_to_the_remote(fake_ssh, tmp_path):
    data = b"x" * 2_000_000
    local = tmp_path / "big.bin"
    local.write_bytes(data)
    remote.upload_file("devbox", ".cache/freehand/sessions/s1/outputs/big.bin", local, len(data))
    got = (fake_ssh.home / ".cache" / "freehand" / "sessions" / "s1" / "outputs" / "big.bin").read_bytes()
    assert got == data


# ---- 6. sessions --------------------------------------------------------------------------------------------------- #
def test_remote_session_functions_without_a_probe(fake_ssh, tmp_path):
    """remote is decided by the cwd alone. No probe of this host has run in this process, so
    project_files and skills must still read the remote, and environment must probe once and use the cwd's own
    path."""
    remote._probes.clear()
    remote._login_paths.clear()
    session._remote_roots.clear()
    (fake_ssh.home / "proj").mkdir()
    (fake_ssh.home / "proj" / "AGENTS.md").write_text("remote rules\n")
    skill = fake_ssh.home / "proj" / ".agents" / "skills" / "rs"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: rs\ndescription: a remote skill\n---\nbody\n")
    mine = auth.home() / "skills" / "mine"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text("---\nname: mine\ndescription: a local skill\n---\nbody\n")
    cwd = Path(f"devbox:{fake_ssh.home / 'proj'}")
    assert session.project_files(cwd) == [fake_ssh.home / "proj" / "AGENTS.md"]
    assert [s["name"] for s in session.skills(cwd)] == ["rs"]   # the person's local skills are never listed
    env = session.environment(cwd)
    assert env.startswith(f"cwd: {fake_ssh.home / 'proj'}")
    assert "macOS" in env or platform.system() in env


def test_git_root_does_not_cache_a_transient_failure(fake_ssh, monkeypatch):
    git = shutil.which("git")
    if not git:
        pytest.skip("git is not installed")
    p = probe(fake_ssh)
    subprocess.run([git, "init", "-q"], cwd=fake_ssh.home / "work", check=True)
    cwd = Path(remote.canonical("devbox", p["path"]))
    real_run = remote.run
    calls = {"n": 0}

    def flaky(host, cwd_, argv, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise remote.RemoteError("connection dropped")
        return real_run(host, cwd_, argv, **kw)

    monkeypatch.setattr(remote, "run", flaky)
    session._remote_roots.clear()
    assert session.git_root(cwd) is None                             # the failure is not cached
    assert session.git_root(cwd) == Path(f"devbox:{fake_ssh.home / 'work'}")   # the next call asks again


def test_remote_trust_project_key_and_context_block(fake_ssh, tmp_path, monkeypatch):
    git = shutil.which("git")
    if not git:
        pytest.skip("git is not installed")
    home = fake_ssh.home
    (home / "proj").mkdir()
    subprocess.run([git, "init", "-q"], cwd=home / "proj", check=True)
    (home / "proj" / "AGENTS.md").write_text("project rules for the model\n")
    (home / "proj" / ".agents" / "skills" / "projskill").mkdir(parents=True)
    (home / "proj" / ".agents" / "skills" / "projskill" / "SKILL.md").write_text(
        "---\nname: projskill\ndescription: a project skill\n---\nbody\n")
    mine = auth.home() / "skills" / "myskill"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text("---\nname: myskill\ndescription: my own skill\n---\nbody\n")
    monkeypatch.setattr("freehand.mcp.servers", lambda settings: ["fake-server"])
    p = remote.probe("devbox", "~/proj")
    cwd = Path(remote.canonical("devbox", p["path"]))

    # the trust key is the git root on the remote
    assert session.project_key(cwd) == f"devbox:{home / 'proj'}"
    assert session.trust(cwd) is None
    session.set_trust(cwd, True)
    assert session.trust(cwd) is True

    env = session.environment(cwd, remote=p)
    assert env.startswith(f"cwd: {home / 'proj'}")       # the plain remote path, no host prefix
    assert f"git repository: {home / 'proj'}" in env
    assert "macOS" in env or platform.system() in env
    assert "commands run in bash -lc" in env

    before = len(fake_ssh.entries())
    block = session.context_block(cwd, project=True, remote=p)
    assert len(fake_ssh.entries()) - before <= 2          # project files + skills: one or two ssh calls
    assert f'<project_instructions path="{home / "proj" / "AGENTS.md"}">' in block
    assert "project rules for the model" in block
    assert "projskill" in block and "myskill" not in block    # the person's own skills are local: not listed
    assert "fake-server" not in block                     # no MCP note in a remote session

    session.set_trust(cwd, False)
    block = session.context_block(cwd, project=False, remote=p)
    assert "project rules for the model" not in block and "projskill" not in block
    assert session.skills(cwd, project=False, remote=p) == []


def test_read_first_of_caps_file_contents(fake_ssh):
    """AGENTS.md files are read capped at what the context block can show."""
    (fake_ssh.home / "proj").mkdir()
    (fake_ssh.home / "proj" / "AGENTS.md").write_text("x" * 200_000)
    entries = remote.read_first_of("devbox", [str(fake_ssh.home / "proj")], ("AGENTS.md", "CLAUDE.md"), limit=500)
    assert len(entries) == 1 and len(entries[0][1]) == 500
    entries = remote.read_first_of("devbox", [str(fake_ssh.home / "proj")], ("AGENTS.md", "CLAUDE.md"))
    assert len(entries) == 1 and len(entries[0][1]) == 160_001   # the default: 4 × max_chars + 1


def test_trash_deletes_the_remote_mirror(fake_ssh, tmp_path):
    d = remote_session(fake_ssh, tmp_path)
    mirror = fake_ssh.home / ".cache" / "freehand" / "sessions" / d.name
    mirror.mkdir(parents=True)
    session.trash(d)
    wait_until(lambda: not mirror.exists(), 10, "the remote mirror cleanup")   # it runs in a thread
    assert any(f'rm -rf "$HOME"/.cache/freehand/sessions/{d.name}' in e["command"]
               for e in fake_ssh.entries())


def test_trash_of_an_unreachable_remote_session_returns_fast(fake_ssh, tmp_path):
    """the remote cleanup runs in a thread; a host that does not answer must not freeze trash."""
    p = probe(fake_ssh)
    d = session.create(Path(remote.canonical("devbox", p["path"])), interactive=True, remote=p)
    cfg = json.loads((d / "config.json").read_text(encoding="utf-8"))
    cfg["remote"]["host"] = "unreachable-slow"          # answers only after 12 s
    (d / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    t0 = time.time()
    session.trash(d)
    assert time.time() - t0 < 1
    assert (auth.home() / "trash" / d.name).is_dir()


# ---- 7. the CLI ---------------------------------------------------------------------------------------------------- #
def test_cli_ssh_errors_exit_2_without_a_session(fake_ssh, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    root = auth.home() / "sessions"
    assert cli.main(["--ssh", "-bad:/x", "-p", "hi"]) == 2
    assert "not a valid host name" in capsys.readouterr().err
    assert cli.main(["--ssh", "unreachable:/x", "-p", "hi"]) == 2
    err = capsys.readouterr().err
    assert "Connection refused" in err and "BatchMode=yes" in err
    assert not root.exists() or not any(root.iterdir())   # no session was created


def test_cli_ssh_print_run_works_in_the_remote_folder(fake_ssh, tmp_path, monkeypatch, capsys):
    srv = FakeResponses([[say("Let me."), call("bash", 1, command="echo hello > made.txt")], [say("made it")]])
    try:
        (fake_ssh.home / "work").mkdir(exist_ok=True)
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["--ssh", "devbox:~/work", "-p", "make the file", "--model", "fake"]) == 0
    finally:
        srv.close()
    captured = capsys.readouterr()
    assert captured.out == "made it\n"
    assert (fake_ssh.home / "work" / "made.txt").read_text() == "hello\n"
    assert not (tmp_path / "made.txt").exists()
    # the session records the canonical remote location
    d = next(auth.home().joinpath("sessions").iterdir())
    cfg = json.loads((d / "config.json").read_text(encoding="utf-8"))
    assert cfg["workdir"] == f"devbox:{fake_ssh.home / 'work'}" and cfg["remote"]["host"] == "devbox"
    assert json.loads((d / "session.json").read_text(encoding="utf-8"))["cwd"] == cfg["workdir"]


def test_cli_effort_with_ssh_keeps_the_remote_probe(fake_ssh, tmp_path, monkeypatch, capsys):
    srv = FakeResponses([[say("Let me."), call("bash", 1, command="echo hello > made.txt")], [say("made it")]])
    try:
        (fake_ssh.home / "work").mkdir(exist_ok=True)
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["--ssh", "devbox:~/work", "-p", "make the file", "--model", "fake",
                         "--effort", "high"]) == 0
    finally:
        srv.close()
    captured = capsys.readouterr()
    assert captured.out == "made it\n"
    assert (fake_ssh.home / "work" / "made.txt").read_text() == "hello\n"
    assert not (tmp_path / "made.txt").exists()
    # the remote probe survived the --effort check, and the effort reached the session
    d = next(auth.home().joinpath("sessions").iterdir())
    cfg = json.loads((d / "config.json").read_text(encoding="utf-8"))
    assert cfg["workdir"] == f"devbox:{fake_ssh.home / 'work'}" and cfg["remote"]["host"] == "devbox"
    assert cfg["reasoning_effort"] == "high"


def test_cli_effort_without_ssh_stays_local(fake_ssh, tmp_path, monkeypatch, capsys):
    srv = FakeResponses([[say("Let me."), call("bash", 1, command="echo hello > made.txt")], [say("made it")]])
    try:
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "make the file", "--model", "fake", "--effort", "high"]) == 0
    finally:
        srv.close()
    captured = capsys.readouterr()
    assert captured.out == "made it\n"
    assert (tmp_path / "made.txt").read_text() == "hello\n"
    assert fake_ssh.entries() == []
    # a local session: no remote, but the effort reached it
    d = next(auth.home().joinpath("sessions").iterdir())
    cfg = json.loads((d / "config.json").read_text(encoding="utf-8"))
    assert not cfg.get("remote") and cfg["reasoning_effort"] == "high"


def test_cli_ssh_resume_continues_a_remote_session(fake_ssh, tmp_path, monkeypatch, capsys):
    srv = FakeResponses([[say("one."), call("bash", 1, command="echo first > one.txt")], [say("first made")],
                         [say("two."), call("bash", 2, command="echo second > two.txt")], [say("second made")]])
    try:
        (fake_ssh.home / "work").mkdir(exist_ok=True)
        session.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["--ssh", "devbox:~/work", "-p", "make the first", "--model", "fake"]) == 0
        capsys.readouterr()
        d = next(auth.home().joinpath("sessions").iterdir())
        assert cli.main(["--ssh", "devbox:~/work", "--resume", d.name, "-p", "make the second"]) == 0
        captured = capsys.readouterr()
        assert captured.out == "second made\n"
        assert (fake_ssh.home / "work" / "one.txt").read_text() == "first\n"
        assert (fake_ssh.home / "work" / "two.txt").read_text() == "second\n"
    finally:
        srv.close()


# ---- slash commands in SSH sessions ---- #
def test_command_dirs_for_a_remote_cwd_returns_only_the_personal_commands(fake_ssh):
    p = probe(fake_ssh)
    rcwd = Path(remote.canonical("devbox", p["path"]))
    assert usercommands.command_dirs(rcwd) == [auth.home() / "commands"]


def test_a_project_command_file_on_the_remote_is_not_listed(fake_ssh):
    p = probe(fake_ssh)
    rcwd = Path(remote.canonical("devbox", p["path"]))
    commands = fake_ssh.home / "work" / ".freehand" / "commands"
    commands.mkdir(parents=True)
    (commands / "proj.md").write_text("project command")
    dirs = usercommands.command_dirs(rcwd)
    assert dirs == [auth.home() / "commands"] and "proj" not in usercommands.available(rcwd)[0]["name"]


def test_a_personal_command_expands_in_a_remote_session(fake_ssh):
    p = probe(fake_ssh)
    rcwd = Path(remote.canonical("devbox", p["path"]))
    home_commands = auth.home() / "commands"
    home_commands.mkdir(parents=True, exist_ok=True)
    (home_commands / "greet.md").write_text("greetings from the personal command\n$ARGUMENTS")
    body = usercommands.expand(rcwd, "/greet there")
    assert body == "greetings from the personal command\nthere"


def test_headless_ssh_expands_a_personal_slash_command(fake_ssh, tmp_path, monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    (fake_ssh.home / "work").mkdir()
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            requests.append(json.loads(self.rfile.read(n)))
            item = {"type": "message", "id": "m1", "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": "ok", "annotations": []}]}
            resp = {"id": "r1", "status": "completed", "model": "fake", "output": [item],
                    "usage": {"input_tokens": 1, "input_tokens_details": {"cached_tokens": 0},
                              "output_tokens": 1, "output_tokens_details": {"reasoning_tokens": 0}}}
            data = json.dumps(resp).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        session.save_setting("api_base", f"http://127.0.0.1:{server.server_port}/v1")
        (auth.home() / "commands").mkdir(parents=True, exist_ok=True)
        (auth.home() / "commands" / "greet.md").write_text("greetings from the personal command\n$ARGUMENTS")
        monkeypatch.chdir(tmp_path)
        assert cli.main(["--ssh", "devbox:~/work", "-p", "/greet there"]) == 0
        text = " ".join(str(item.get("content")) for item in requests[-1].get("input") or [])
        assert "greetings from the personal command" in text and "there" in text
    finally:
        server.shutdown()


# ---- 8. the person's ! commands ------------------------------------------------------------------------------------ #
def test_remote_bang_command_runs_remotely_and_can_be_stopped(fake_ssh, tmp_path):
    p = probe(fake_ssh)
    cwd = Path(remote.canonical("devbox", p["path"]))
    rc, out = inputs.run_shell("echo hi > bang.txt", cwd, remote=p)
    assert rc == 0
    assert (fake_ssh.home / "work" / "bang.txt").read_text() == "hi\n"
    assert not (tmp_path / "bang.txt").exists()

    box: list = []
    done = threading.Event()

    def work():
        try:
            inputs.run_shell("echo $$ > shell.pid; sleep 30", cwd, started=box.append, remote=p)
        finally:
            done.set()

    t = threading.Thread(target=work)
    t.start()
    wait_until(lambda: box, 10, "the remote command to start")
    wait_until(lambda: (fake_ssh.home / "work" / "shell.pid").exists()
               and (fake_ssh.home / "work" / "shell.pid").read_text().strip().isdigit(), 10, "the sleep")
    pid = int((fake_ssh.home / "work" / "shell.pid").read_text())
    pgid = int(subprocess.run(["ps", "-o", "pgid=", "-p", str(pid)], capture_output=True,
                              text=True).stdout.strip())
    inputs.stop_shell(box[0])
    t.join(10)
    assert not t.is_alive() and done.is_set()
    wait_group_gone(pgid)


def test_remote_bang_in_the_terminal_runs_remotely_and_esc_stops_it(fake_ssh, tmp_path):
    srv = FakeResponses([[say("never asked")]])
    try:
        session.save_setting("api_base", srv.url)
        p = probe(fake_ssh)
        cwd = Path(remote.canonical("devbox", p["path"]))
        d = session.create(cwd, interactive=True, remote=p)
        drv = Driver(d, cwd)
        drv.send("!echo hello > bang2.txt\r")
        # the redirect creates the file before echo writes into it: wait for the line itself
        wait_until(lambda: (fake_ssh.home / "work" / "bang2.txt").exists()
                   and (fake_ssh.home / "work" / "bang2.txt").read_text() == "hello\n", 20, "the remote !command")
        # the first command's spinner still owns the input until it closes: send only once it has
        wait_until(lambda: drv.app.asking is None, 20, "the first command to finish")
        drv.send("!echo $$ > shell.pid; sleep 30\r")
        wait_until(lambda: (fake_ssh.home / "work" / "shell.pid").exists()
                   and (fake_ssh.home / "work" / "shell.pid").read_text().strip().isdigit(), 20, "the sleep")
        pid = int((fake_ssh.home / "work" / "shell.pid").read_text())
        pgid = int(subprocess.run(["ps", "-o", "pgid=", "-p", str(pid)], capture_output=True,
                                  text=True).stdout.strip())
        wait_until(lambda: any("sleep 30" in x for x in live_in_group(pgid)), 20, "the sleep")
        drv.send("\x1b")
        wait_until(lambda: "stopped" in drv.out, 20, "the stopped notice")
        wait_group_gone(pgid)
        drv.quit()
        assert (fake_ssh.home / "work" / "bang2.txt").read_text() == "hello\n"
    finally:
        srv.close()


def test_remote_session_opened_with_a_local_cwd_works_remotely(fake_ssh, tmp_path):
    """--resume of a remote session without --ssh: the UI takes the session's own remote location."""
    srv = FakeResponses([[say("never asked")]])
    try:
        session.save_setting("api_base", srv.url)
        p = probe(fake_ssh)
        cwd = Path(remote.canonical("devbox", p["path"]))
        d = session.create(cwd, interactive=True, remote=p)
        drv = Driver(d, tmp_path)                     # opened from a local folder
        assert remote.is_remote(drv.app.cwd)          # the UI works in the session's location, not the startup folder
        drv.send("!pwd > pwd.txt\r")
        # the redirect creates the file before pwd writes into it: wait for the full line, and for the spinner
        wait_until(lambda: (fake_ssh.home / "work" / "pwd.txt").exists()
                   and (fake_ssh.home / "work" / "pwd.txt").read_text().strip() == str(fake_ssh.home / "work"),
                   20, "the remote !command")
        wait_until(lambda: drv.app.asking is None, 20, "the command's spinner to close")
        drv.send("/new\r")
        wait_until(lambda: "New session" in drv.out, 20, "/new")
        newsid = re.search(r"New session (\S+)", drv.out).group(1)
        cfg = json.loads((auth.home() / "sessions" / newsid / "config.json").read_text(encoding="utf-8"))
        assert cfg["workdir"] == str(cwd) and cfg["remote"]["host"] == "devbox"
        drv.quit()
    finally:
        srv.close()


def test_picker_switches_from_a_local_to_a_remote_session(fake_ssh, tmp_path):
    """The in-app session picker: a remote location counts as a move, with no local is_dir() on it."""
    srv = FakeResponses([[say("remote turn")], [say("never asked")]])
    try:
        session.save_setting("api_base", srv.url)
        p = probe(fake_ssh)
        rcwd = Path(remote.canonical("devbox", p["path"]))
        local = tmp_path / "local-folder"
        local.mkdir()
        (local / "local-only.txt").write_text("x")
        (fake_ssh.home / "work" / "remote-only.txt").write_text("x")
        d_local = session.create(local, interactive=True)
        d_remote = session.create(rcwd, interactive=True, remote=p)
        elsewhere = Driver(d_remote, rcwd)            # a turn makes the remote session listable in the picker
        elsewhere.turn("hi there")
        elsewhere.quit()
        drv = Driver(d_local, local)
        drv.send("/resume\r")
        wait_until(lambda: drv.app.asking == "Resume a session", 20, "the picker")
        drv.send("\x01")                              # ctrl+a: sessions from every folder
        wait_until(lambda: drv.app.asking == "Resume a session · every folder", 20, "every folder")
        drv.send("\r")                                # the only listed session is the remote one
        # asking is None only means select() returned: open(), the move and the new FileIndex run after it
        wait_until(lambda: drv.app.cwd == rcwd and drv.app.prompt.files.root == rcwd, 20, "the move")
        assert remote.is_remote(drv.app.cwd)
        wait_until(lambda: "remote-only.txt" in drv.app.prompt.files.list(), 20, "the remote index")
        assert "local-only.txt" not in drv.app.prompt.files.list()
        drv.quit()
    finally:
        srv.close()


def test_create_refuses_a_local_cwd_with_remote(fake_ssh, tmp_path):
    p = probe(fake_ssh)
    with pytest.raises(ValueError, match="remote location"):
        session.create(Path("/tmp/x"), interactive=True, remote=p)


# ---- 9. undo is off ------------------------------------------------------------------------------------------------ #
def test_remote_undo_is_off_and_the_tools_gate_opens(fake_ssh, tmp_path):
    srv = FakeResponses([[say("ok")]])
    try:
        session.save_setting("api_base", srv.url)
        p = probe(fake_ssh)
        cwd = Path(remote.canonical("devbox", p["path"]))
        d = session.create(cwd, interactive=True, remote=p)
        snaps = Snapshots(d, cwd)
        assert snaps.disabled == "undo is off in SSH workspaces"
        assert snaps.checkpoint("before") is None
        gate = snaps.checkpoint_async("before", lambda commit: None)
        assert gate.wait(5)                              # the gate must open promptly: no git runs

        ctl = control.Controller(d, cwd)
        assert ctl.snaps.disabled == "undo is off in SSH workspaces"
        assert ctl.state()["undo_off"] == "undo is off in SSH workspaces"
        assert ctl.send("hello") == "started"
        wait_until(lambda: not ctl.busy, 20, "the turn to finish")
    finally:
        srv.close()


# ---- desktop app's terminals ---- #
def test_terminal_child_execs_the_shell_with_dash_i(monkeypatch):
    import sys as _sys

    from freehand import terminal_child
    calls = []
    monkeypatch.setattr("fcntl.ioctl", lambda *a, **k: None)
    monkeypatch.setattr("os.execv", lambda prog, argv: calls.append((prog, argv)) or (_ for _ in ()).throw(SystemExit))
    for argv in (["/Applications/Freehand.app/Contents/MacOS/Freehand", "__terminal__", "/bin/zsh"],
                 ["/x/terminal_child.py", "/bin/zsh"]):
        calls.clear()
        monkeypatch.setattr(_sys, "argv", argv)
        try:
            terminal_child.main()
        except SystemExit:
            pass
        assert calls == [("/bin/zsh", ["/bin/zsh", "-i"])]

# ---- fd leak ---- #
def test_commands_do_not_leak_file_descriptors(fake_ssh, tmp_path):
    (fake_ssh.home / "work").mkdir()
    commands = []
    for label, host, workdir, cmd in (("normal", "devbox", str(fake_ssh.home / "work"), "true"),
                                      ("kill", "devbox", str(fake_ssh.home / "work"), "sleep 30"),
                                      ("ssh exit", "unreachable", "/tmp", "true")):
        c = remote.Command(host, workdir, cmd, sink=lambda b: None, shell="/bin/sh")
        if label == "kill":
            with pytest.raises(subprocess.TimeoutExpired):
                c.wait(timeout=0.2)
            c.kill()
            c.wait()
        else:
            assert c.wait(30) == (255 if label == "ssh exit" else 0)
        commands.append(c)
    # each command's own state, not fd numbers another thread may have handed out again
    for c in commands:
        assert not c._reader.is_alive() and c._pipes_closed
        assert c._proc.stdin.closed and c._proc.stdout.closed
    # the count, in a fresh interpreter where no other test's thread churns fds: 30 commands, exact equality
    env = {**os.environ, "FH_SRC": str(Path(__file__).resolve().parents[1] / "src")}
    script = (
        "import os, subprocess, sys\n"
        "sys.path.insert(0, os.environ['FH_SRC'])\n"
        "from freehand.runtime import remote\n"
        "\n"
        "work = os.path.join(os.environ['FAKE_SSH_HOME'], 'work')\n"
        "os.makedirs(work, exist_ok=True)\n"
        "\n"
        "def count():\n"
        "    return len(os.listdir('/dev/fd'))\n"
        "\n"
        "before = count()\n"
        "for _ in range(10):                          # normal end\n"
        "    c = remote.Command('devbox', work, 'true', sink=lambda b: None, shell='/bin/sh')\n"
        "    assert c.wait(30) == 0, 'normal end'\n"
        "    c._reader.join(10)\n"
        "for _ in range(10):                          # timeout then kill\n"
        "    c = remote.Command('devbox', work, 'sleep 30', sink=lambda b: None, shell='/bin/sh')\n"
        "    try:\n"
        "        c.wait(timeout=0.2)\n"
        "    except subprocess.TimeoutExpired:\n"
        "        pass\n"
        "    c.kill()\n"
        "    c.wait()\n"
        "    c._reader.join(10)\n"
        "for _ in range(10):                          # ssh exits by itself\n"
        "    c = remote.Command('unreachable', '/tmp', 'true', sink=lambda b: None, shell='/bin/sh')\n"
        "    assert c.wait(30) == 255, 'ssh exit'\n"
        "    c._reader.join(10)\n"
        "after = count()\n"
        "print(f'before={before} after={after}')\n"
        "sys.exit(0 if after == before else 1)\n")
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, env=env, timeout=240)
    m = re.search(r"before=(\d+) after=(\d+)", done.stdout)
    assert done.returncode == 0 and m is not None and m.group(1) == m.group(2), (
        f"a command leaked fds in a fresh interpreter (rc={done.returncode}):\n"
        f"stdout: {done.stdout}\nstderr: {done.stderr}")


# ---- kill() and the pending write ---- #
def test_kill_returns_while_the_script_write_is_still_pending(fake_ssh, monkeypatch):
    monkeypatch.setenv("FAKE_SSH_DELAY", "10")   # the host reads nothing from stdin for 10 s
    (fake_ssh.home / "work").mkdir()
    big = "echo " + "x" * 300_000                 # over the pipe buffer: the writer is blocked in write()
    c = remote.Command("devbox", str(fake_ssh.home / "work"), big, sink=lambda b: None, shell="/bin/sh")
    time.sleep(0.5)                               # let the writer fill the buffer and block
    t0 = time.time()
    c.kill()
    assert time.time() - t0 < 3                   # signalling ssh first fails the write; stdin is never touched
    c.wait()

# ---- terminal UI local behaviour ---- #
def test_local_session_resumed_from_another_folder_keeps_the_launch_folder(fake_ssh, tmp_path):
    srv = FakeResponses([[say("never")]])
    try:
        session.save_setting("api_base", srv.url)
        other = tmp_path / "other-folder"
        other.mkdir()
        d = session.create(other, interactive=True)
        drv = Driver(d, tmp_path)                     # launched from tmp_path, the session is in other-folder
        drv.send("!pwd > where.txt\r")
        wait_until(lambda: (tmp_path / "where.txt").exists()
                   and (tmp_path / "where.txt").read_text().strip() == str(tmp_path), 20, "the !command")
        assert not (other / "where.txt").exists()
        # the command's spinner still owns the input until it closes: quit only once it has
        wait_until(lambda: drv.app.asking is None, 20, "the command's spinner to close")
        drv.quit()
    finally:
        srv.close()


def test_local_session_opened_after_ssh_uses_its_own_folder(fake_ssh, tmp_path):
    srv = FakeResponses([[say("never")]])
    try:
        session.save_setting("api_base", srv.url)
        p = probe(fake_ssh)
        rcwd = Path(remote.canonical("devbox", p["path"]))
        local = tmp_path / "local-folder"
        local.mkdir()
        d = session.create(local, interactive=True)
        drv = Driver(d, rcwd)                         # the UI is in a remote location; the session is local
        drv.send("!pwd > where.txt\r")
        wait_until(lambda: (local / "where.txt").exists()
                   and (local / "where.txt").read_text().strip() == str(local), 20, "the !command")
        assert not (tmp_path / "where.txt").exists()
        # the command's spinner still owns the input until it closes: quit only once it has
        wait_until(lambda: drv.app.asking is None, 20, "the command's spinner to close")
        drv.quit()
    finally:
        srv.close()


def test_hooks_see_the_remote_location_of_a_resumed_remote_session(fake_ssh, tmp_path):
    srv = FakeResponses([[say("never")]])
    try:
        session.save_setting("api_base", srv.url)
        p = probe(fake_ssh)
        cwd = Path(remote.canonical("devbox", p["path"]))
        d = session.create(cwd, interactive=True, remote=p)
        payload = tmp_path / "hook-payload.json"
        session.save_setting("hooks", {"on_session_start": [{"command": f"cat > {payload}"}]})
        drv = Driver(d, tmp_path)                     # resumed from a local folder
        # the hook's shell creates the file before writing the payload: wait for parseable JSON
        wait_until(lambda: payload.exists() and _payload_cwd(payload) is not None, 20, "the hook")
        assert _payload_cwd(payload) == str(cwd)
        drv.quit()
    finally:
        srv.close()

# ---- omission note ---- #
def test_a_local_command_that_prints_note_keeps_it(fake_ssh, tmp_path):
    srv = FakeResponses([[call("bash", 1, command="echo {note}; head -c 4100000 /dev/zero | tr '\\0' x")],
                         [say("ok")]])
    try:
        session.save_setting("api_base", srv.url)
        d = session.create(tmp_path, interactive=True, overrides={"model": "fake", "api_key_env": None,
                                                                 "pricing_per_token": TEST_PRICING})
        agent = Agent(d)
        agent.log_to_stderr = False
        agent.start()
        agent.submit("make noise")
        items = json.loads((d / "transcript.json").read_text(encoding="utf-8"))["items"]
        out = next(i for i in items if i.get("type") == "function_call_output")
        assert "{note}" in out["output"]
    finally:
        srv.close()

# ---- read_path exact bytes and timeout ---- #
def test_preview_and_download_return_exact_bytes_through_login_noise(fake_ssh, tmp_path, monkeypatch):
    probe(fake_ssh)
    work = fake_ssh.home / "work"
    blob = b"line one\n\r\nline two\n" + bytes(range(256)) + b"no final newline"
    (work / "blob.bin").write_bytes(blob)
    monkeypatch.setenv("FAKE_SSH_NOISE", "noise-from-login\n")
    assert remote.read_path("devbox", str(work / "blob.bin"), 10_000) == blob
    (work / "plain.txt").write_bytes(b"ends without newline")
    assert remote.read_path("devbox", str(work / "plain.txt"), 10_000) == b"ends without newline"


def test_read_path_timeout_grows_with_the_limit(fake_ssh, monkeypatch):
    probe(fake_ssh)
    seen = {}
    real_call = remote.call

    def spy(host, script, **kw):
        seen["timeout"] = kw.get("timeout")
        return real_call(host, script, **kw)

    monkeypatch.setattr(remote, "call", spy)
    (fake_ssh.home / "work" / "x.txt").write_text("x")
    remote.read_path("devbox", str(fake_ssh.home / "work" / "x.txt"), 20_000_000)
    assert seen["timeout"] == 50                      # 30 s plus 1 s per MB of the limit

# ---- physical roots ---- #
def test_resolve_roots_follows_a_symlinked_root(fake_ssh):
    home = fake_ssh.home
    real = home / "realdir"
    real.mkdir()
    (real / "f.txt").write_text("x")
    link = home / "linkdir"
    link.symlink_to(real)
    status, path = remote.resolve_roots("devbox", str(real), "f.txt", [str(link)])
    assert status == "ok" and path == str(real / "f.txt")

# ---- which() caching ---- #
def test_which_does_not_cache_a_transient_failure(fake_ssh, monkeypatch):
    expected = remote.which("devbox", "gh")           # the probe's answer, cached
    remote._probes.clear()
    remote._remote_which.clear()
    real_call = remote.call
    calls = {"n": 0}

    def flaky(host, script, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise remote.RemoteError("connection dropped")
        return real_call(host, script, **kw)

    monkeypatch.setattr(remote, "call", flaky)
    assert remote.which("devbox", "gh") == ""          # the failure is not cached
    assert remote.which("devbox", "gh") == expected    # the next call asks again and answers


def test_which_ignores_login_noise(fake_ssh, monkeypatch):
    probe(fake_ssh)
    remote._probes.clear()
    remote._remote_which.clear()
    monkeypatch.setenv("FAKE_SSH_NOISE", "junk-noise-from-login\n")
    got = remote.which("devbox", "gh")
    assert "junk" not in got and (not got or got.startswith("/"))

# ---- resolve_path without readlink -f ---- #
def test_resolve_path_without_readlink_f(fake_ssh):
    p = probe(fake_ssh)
    work = fake_ssh.home / "work"
    (work / "plain.txt").write_text("x")
    (work / "linked.txt").symlink_to(work / "plain.txt")
    shim = fake_ssh.log.parent / "bin" / "readlink"
    shim.write_text("#!/bin/sh\nif [ \"$1\" = \"-f\" ]; then echo no -f >&2; exit 1; fi\n"
                    "exec /usr/bin/readlink \"$@\"\n")
    shim.chmod(0o755)
    status, path = remote.resolve_path("devbox", p["path"], "plain.txt")
    assert status == "ok" and path == str(work / "plain.txt")
    status, path = remote.resolve_path("devbox", p["path"], "linked.txt")
    assert status == "missing"                          # a final symlink is refused without readlink -f

# ---- @ completion ---- #
def test_file_index_lists_a_remote_repository(fake_ssh):
    p = probe(fake_ssh)
    work = fake_ssh.home / "work"
    (work / "src").mkdir()
    (work / "src" / "main.py").write_text("x")
    (work / "readme.md").write_text("x")
    index = inputs.FileIndex(Path(remote.canonical("devbox", p["path"])))
    wait_until(lambda: "src/main.py" in index.list(), 10, "the remote listing")
    assert "readme.md" in index.list() and "src/" in index.dirs


def test_remote_file_listings_ignore_login_noise(fake_ssh, tmp_path, monkeypatch):
    p = probe(fake_ssh)
    (fake_ssh.home / "work" / "real.txt").write_text("x")
    monkeypatch.setenv("FAKE_SSH_NOISE", "noise-file.txt\n")
    assert "real.txt" in remote.list_files("devbox", p["path"])
    index = inputs.FileIndex(Path(remote.canonical("devbox", p["path"])))
    wait_until(lambda: index.list(), 10, "the remote listing")
    assert not any("noise" in f for f in index.list())
    # the page's endpoint for @ mentions, the other caller (it sends the remote cwd it is in)
    import urllib.parse
    session.create(Path(remote.canonical("devbox", p["path"])), interactive=True, web=True, remote=p)
    client = Client(tmp_path)
    try:
        client.request("/api/projects", {"ssh": "devbox:~/work"})   # a project of the sidebar, as the page has it
        cwd = urllib.parse.quote(f"devbox:{fake_ssh.home / 'work'}", safe="")
        status, got = client.request(f"/api/files?q=real&cwd={cwd}")
        assert status == 200 and "real.txt" in got["files"] and "noise" not in " ".join(got["files"])
    finally:
        client.close()


def test_file_index_list_returns_at_once_while_the_host_is_slow(fake_ssh, monkeypatch):
    p = probe(fake_ssh)
    (fake_ssh.home / "work" / "a.txt").write_text("x")
    monkeypatch.setenv("FAKE_SSH_DELAY", "10")
    index = inputs.FileIndex(Path(remote.canonical("devbox", p["path"])))
    t0 = time.time()
    assert index.list() == []                          # served at once; the scan runs in the background
    assert time.time() - t0 < 1

def _pipe_with_write_end_at(fd):
    """A pipe whose write end is the freed number *fd* (dup2 puts it there), for a deterministic reuse check."""
    r, w = os.pipe()
    if w != fd:           # the pipe may already own the freed number, otherwise dup it there
        os.dup2(w, fd)
        os.close(w)
    return r, fd


# ---- pipe closing vs wake writes ---- #
def test_kill_after_wait_does_not_write_to_reused_fds(fake_ssh):
    (fake_ssh.home / "work").mkdir()
    c = remote.Command("devbox", str(fake_ssh.home / "work"), "true", sink=lambda b: None, shell="/bin/sh")
    assert c.wait(30) == 0
    r, w = _pipe_with_write_end_at(c._wake_w)     # the freed wake number reaches the pipe
    os.set_blocking(r, False)
    c.kill()
    with pytest.raises(BlockingIOError):
        os.read(r, 1)                             # nothing may arrive through the reused numbers
    os.close(r)
    os.close(w)


def test_kill_during_settle_does_not_write_to_a_closed_pipe(fake_ssh):
    (fake_ssh.home / "work").mkdir()
    c = remote.Command("devbox", str(fake_ssh.home / "work"), "echo done", sink=lambda b: None, shell="/bin/sh")
    settle_started = threading.Event()
    orig_settle = c._settle

    def slow_settle():
        settle_started.set()
        time.sleep(1.5)
        orig_settle()

    c._settle = slow_settle                       # hold wait() in the window after the marker
    t = threading.Thread(target=lambda: c.wait(30))
    t.start()
    wait_until(lambda: settle_started.is_set(), 10, "settle")
    wait_until(lambda: c._pipes_closed, 10, "the reader to close the pipes")
    r, w = _pipe_with_write_end_at(c._wake_w)
    os.set_blocking(r, False)
    c.kill()                                      # Stop pressed in exactly that window
    with pytest.raises(BlockingIOError):
        os.read(r, 1)
    os.close(r)
    os.close(w)
    t.join(15)


def test_agent_cancel_while_a_background_job_holds_the_pipe(fake_ssh, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_SSH_HOLD", "5")
    raised = []
    previous = threading.excepthook
    threading.excepthook = lambda args: raised.append(args)
    try:
        srv = FakeResponses([[call("bash", 1, command="sleep 5 & echo done")], [say("ok")]])
        try:
            session.save_setting("api_base", srv.url)
            d = remote_session(fake_ssh, tmp_path)
            agent = Agent(d)
            agent.log_to_stderr = False
            agent.start()
            done = threading.Event()

            def work():
                try:
                    agent.submit("run")
                except Cancelled:
                    pass
                finally:
                    done.set()

            t = threading.Thread(target=work)
            t.start()
            wait_until(lambda: any(e["command"] == "sh -s" for e in fake_ssh.entries()), 20, "the command")
            # the window this test names: the marker has arrived (ended), and _settle() waits on the held pipe
            wait_until(lambda: agent._proc is not None and agent._proc.ended, 20, "the end marker")
            t0 = time.time()
            agent.cancel()
            t.join(10)
            assert not t.is_alive() and done.is_set()
            assert time.time() - t0 < 4               # the cancel cut the 5 s hold short
            assert not raised                         # no reader, writer or watcher thread raised
        finally:
            srv.close()
    finally:
        threading.excepthook = previous

# ---- open() falls back ---- #
def test_local_session_with_a_gone_folder_falls_back_to_the_process_folder(fake_ssh, tmp_path):
    srv = FakeResponses([[say("never")]])
    try:
        session.save_setting("api_base", srv.url)
        p = probe(fake_ssh)
        rcwd = Path(remote.canonical("devbox", p["path"]))
        gone = tmp_path / "gone-folder"
        d = session.create(gone, interactive=True)   # the session's folder...
        shutil.rmtree(gone, ignore_errors=True)      # ...is gone
        drv = Driver(d, rcwd)                        # opened from a remote location
        assert not remote.is_remote(drv.app.cwd)     # the UI works locally, in the process's own folder
        drv.send("!pwd > where.txt\r")
        # bash may print the logical cwd (/tmp on macOS is a symlink): compare the real paths
        wait_until(lambda: (Path.cwd() / "where.txt").exists()
                   and (Path.cwd() / "where.txt").read_text().strip(), 20, "the !command")
        assert os.path.realpath((Path.cwd() / "where.txt").read_text().strip()) == str(Path.cwd())
        (Path.cwd() / "where.txt").unlink()
        # the command's spinner still owns the input until it closes: quit only once it has
        wait_until(lambda: drv.app.asking is None, 20, "the command's spinner to close")
        drv.quit()
    finally:
        srv.close()

# ---- list_files cap and cooldown ---- #
def test_list_files_caps_the_find_fallback(fake_ssh, monkeypatch):
    p = probe(fake_ssh)
    for i in range(10):
        (fake_ssh.home / "work" / f"f{i}.txt").write_text("x")
    monkeypatch.setattr(remote, "FILE_CAP", 3)
    names = remote.list_files("devbox", p["path"])
    assert len(names) <= 4                          # cap + 1 names from find, capped again here


def test_file_index_waits_after_a_failed_scan(fake_ssh, monkeypatch):
    p = probe(fake_ssh)
    index = inputs.FileIndex(Path(remote.canonical("devbox", p["path"])))
    calls = {"n": 0}

    def failing(host, path, **kw):
        calls["n"] += 1
        raise remote.RemoteError("connection dropped")

    monkeypatch.setattr(remote, "list_files", failing)
    index.list()
    wait_until(lambda: calls["n"] == 1, 10, "the failed scan")
    index.list()                                    # within the cooldown: no new attempt
    index.list()
    assert calls["n"] == 1
    # and a later refresh does ask again
    index.loaded = 0
    index.list()
    wait_until(lambda: calls["n"] == 2, 10, "the retry after the cooldown")
    assert calls["n"] == 2

# ---- newline names ---- #
def test_list_dir_skips_a_name_with_a_newline(fake_ssh):
    p = probe(fake_ssh)
    (fake_ssh.home / "work" / "foo\nbar").write_text("x")
    listing = remote.list_dir("devbox", p["path"], p["path"], p["os"])
    names = [r["name"] for r in listing["items"]]
    assert "bar" not in names and "foo" not in names   # the split line is not an entry

# ---- Terminal remote by cwd ---- #
def test_terminal_decides_remote_from_the_cwd_alone(fake_ssh):
    p = probe(fake_ssh)
    t = Terminal(Path(remote.canonical("devbox", p["path"])), "owner")   # no probe dict at all
    wait_until(lambda: any("-tt" in e["argv"] for e in fake_ssh.entries()), 10, "the ssh line")
    t.close()

# ---- the listing keeps literal file names ---- #
@pytest.mark.parametrize("name", ['quoted"name.py', "back\\slash.py", "tab\tname.py", "line\nname.py", "中文.py"])
@pytest.mark.parametrize("tracked", [False, True])
def test_remote_file_listing_preserves_the_actual_filename(fake_ssh, name, tracked):
    """Upstream's test_file_index_paths cases, on the remote: Git's quoting must not enter an @ suggestion."""
    git = shutil.which("git")
    if not git:
        pytest.skip("git is not installed")
    probe(fake_ssh)
    work = fake_ssh.home / "work"
    subprocess.run([git, "init", "-q"], cwd=work, check=True)
    (work / name).write_text("content")
    if tracked:
        subprocess.run([git, "add", "--", name], cwd=work, check=True)
    assert name in remote.list_files("devbox", str(work))
