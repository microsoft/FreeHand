"""Unit tests for sandbox policy, validation, CLI flags, Seatbelt/bwrap compilation, and fail-closed selection."""
from __future__ import annotations

import json
import sys

import pytest

from freehand import cli, sandbox, session
from freehand.runtime.agent import Agent
from freehand.sandbox.backend import SandboxBackend, SandboxError
from freehand.sandbox.linux import _landlock_ro_paths, build_bwrap_argv
from freehand.sandbox.macos import _sbpl_quote, build_seatbelt_profile


def test_parse_and_validate_sandbox_config():
    assert sandbox.parse_config(None) == sandbox.SandboxConfig(mode="off")
    assert sandbox.parse_config(False) == sandbox.SandboxConfig(mode="off")
    assert sandbox.parse_config(True) == sandbox.SandboxConfig(mode="workspace")
    assert sandbox.parse_config("read-only") == sandbox.SandboxConfig(mode="read-only")

    cfg = sandbox.parse_config({
        "mode": "workspace",
        "backend": "bwrap",
        "network": "allowlist",
        "allowed_domains": ["pypi.org", "*.github.com"],
        "writable_paths": ["/tmp/extra"],
        "denied_read_paths": ["~/secrets"],
        "protect_git": False,
        "allow_env_secrets": True,
    })
    assert cfg.enabled() is True
    assert cfg.backend == "bwrap"
    assert cfg.network == "allowlist"
    assert cfg.allowed_domains == ("pypi.org", "*.github.com")
    assert cfg.protect_git is False
    assert cfg.allow_env_secrets is True

    for bad in (
        "invalid-mode",
        123,
        {"mode": "bogus"},
        {"backend": "docker"},
        {"network": "unrestricted"},
        {"unknown_key": True},
        {"allowed_domains": "pypi.org"},
        {"protect_git": "yes"},
        {"allow_env_secrets": 1},
    ):
        with pytest.raises(ValueError):
            sandbox.validate(bad)


def test_session_read_settings_rejects_invalid_sandbox_config(tmp_path, monkeypatch):
    monkeypatch.setenv("FREEHAND_HOME", str(tmp_path))
    (tmp_path / "config.json").write_text(json.dumps({"sandbox": {"mode": "typo"}}), encoding="utf-8")
    with pytest.raises(session.SettingsError, match="sandbox.mode"):
        session.read_settings()


def test_build_policy_protects_git_and_freehand_home(tmp_path):
    fh = tmp_path / "fh"
    sdir = fh / "sessions" / "s1"
    (sdir / "log" / "outputs").mkdir(parents=True)
    work = tmp_path / "repo"
    (work / ".git" / "hooks").mkdir(parents=True)
    (work / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (work / ".gitmodules").write_text("", encoding="utf-8")
    tdir = tmp_path / "tmp"
    tdir.mkdir()

    cfg = sandbox.parse_config({"mode": "workspace", "network": "off"})
    pol = sandbox.build_policy(cfg, workdir=work, session_dir=sdir, freehand_home=fh, tmpdir=tdir,
                               home_dir=tmp_path, platform_name="darwin")
    assert work.resolve() in pol.writable_paths
    assert tdir.resolve() in pol.writable_paths
    assert (work / ".git" / "hooks").resolve() in pol.readonly_paths
    assert (work / ".git" / "config").resolve() in pol.readonly_paths
    assert (work / ".gitmodules").resolve() in pol.readonly_paths
    assert (sdir / "config.json").resolve() in pol.readonly_paths
    assert (sdir / ".state").resolve() in pol.readonly_paths
    assert fh.resolve() in pol.denied_read_paths
    assert (tmp_path / ".ssh").resolve() in pol.denied_read_paths
    assert (tmp_path / "Library" / "Keychains").resolve() in pol.denied_read_paths
    assert (tmp_path / "Library" / "Application Support" / "Google" / "Chrome").resolve() in pol.denied_read_paths
    assert (tmp_path / "Library" / "Cookies").resolve() in pol.denied_read_paths

    ro_cfg = sandbox.parse_config({"mode": "read-only", "denied_read_paths": [".env", "secrets"]})
    ro_pol = sandbox.build_policy(ro_cfg, workdir=work, session_dir=sdir, freehand_home=fh, tmpdir=tdir,
                                  home_dir=tmp_path, platform_name="linux")
    assert work.resolve() not in ro_pol.writable_paths
    assert tdir.resolve() in ro_pol.writable_paths
    assert (work / ".env").resolve() in ro_pol.denied_read_paths
    assert (work / "secrets").resolve() in ro_pol.denied_read_paths
    assert (tmp_path / ".local" / "share" / "keyrings").resolve() in ro_pol.denied_read_paths
    assert (tmp_path / ".config" / "google-chrome").resolve() in ro_pol.denied_read_paths
    assert (tmp_path / ".mozilla" / "firefox").resolve() in ro_pol.denied_read_paths


def test_build_policy_protects_git_worktree_pointer(tmp_path):
    work = tmp_path / "wt"
    work.mkdir()
    (work / ".git").write_text("gitdir: ../main/.git/worktrees/wt\n", encoding="utf-8")
    tdir = tmp_path / "tmp"
    tdir.mkdir()
    pol = sandbox.build_policy(sandbox.parse_config("workspace"), workdir=work, session_dir=None,
                               freehand_home=tmp_path / "fh", tmpdir=tdir, home_dir=tmp_path)
    assert (work / ".git").resolve() in pol.readonly_paths


def test_seatbelt_profile_generation_and_rule_order(tmp_path):
    assert _sbpl_quote('/tmp/repo "quoted"\\dir') == '"/tmp/repo \\"quoted\\"\\\\dir"'
    with pytest.raises(SandboxError):
        _sbpl_quote("/tmp/bad\npath")

    fh = tmp_path / "fh"
    sdir = fh / "sessions" / "s1"
    (sdir / "log" / "outputs").mkdir(parents=True)
    work = tmp_path / "repo"
    (work / ".git" / "hooks").mkdir(parents=True)
    tdir = tmp_path / "tmp"
    tdir.mkdir()

    pol = sandbox.build_policy(sandbox.parse_config({"mode": "workspace", "network": "allowlist",
                                                     "allowed_domains": ["github.com"],
                                                     "denied_read_paths": [".env"]}),
                               workdir=work, session_dir=sdir, freehand_home=fh, tmpdir=tdir,
                               home_dir=tmp_path, platform_name="darwin")
    sb = build_seatbelt_profile(pol, proxy_port=45678, mcp_socket=tmp_path / "mcp.sock")
    assert "(version 1)" in sb
    assert "(deny file-write*)" in sb
    assert "(deny file-read* file-write*" in sb
    assert _sbpl_quote(str((work / ".env").resolve())) in sb
    assert "(deny network*)" in sb
    assert '(allow network-outbound (remote tcp "localhost:45678"))' in sb
    # Specific protections must come AFTER broader allows (last matching rule wins in SBPL).
    assert sb.index("(deny file-write*)") < sb.index("transcript.json")
    assert sb.index("(deny file-read*") < sb.index("outputs")
    assert sb.index("transcript.json") < sb.rindex("(deny file-write*")

    # No proxy port -> no TCP allow rule.
    sb_off = build_seatbelt_profile(pol, proxy_port=None)
    assert "remote tcp" not in sb_off


def test_bwrap_argv_compilation(tmp_path):
    fh = tmp_path / "fh"
    sdir = fh / "sessions" / "s1"
    (sdir / "log" / "outputs").mkdir(parents=True)
    (sdir / "config.json").write_text("{}", encoding="utf-8")
    (sdir / ".state").mkdir()
    ssh = tmp_path / ".ssh"
    ssh.mkdir()
    netrc = tmp_path / ".netrc"
    netrc.write_text("machine example.com\n", encoding="utf-8")
    work = tmp_path / "work"
    (work / ".git" / "hooks").mkdir(parents=True)
    tdir = tmp_path / "tmp"
    tdir.mkdir()

    pol = sandbox.build_policy(sandbox.parse_config("workspace"), workdir=work, session_dir=sdir,
                               freehand_home=fh, tmpdir=tdir, home_dir=tmp_path, platform_name="linux")
    argv = build_bwrap_argv(pol, inner_argv=["/bin/bash", "-lc", "echo hi"], cwd=work, bwrap_bin="/usr/bin/bwrap")
    assert argv[0] == "/usr/bin/bwrap"
    for flag in ("--die-with-parent", "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--unshare-net"):
        assert flag in argv
    assert "--ro-bind" in argv
    assert "--bind" in argv
    # Active session directory is bind-mounted while its config.json and .state are overlaid read-only.
    sdir_str = str(sdir.resolve())
    cfg_str = str((sdir / "config.json").resolve())
    hooks_str = str((work / ".git" / "hooks").resolve())
    assert ["--bind", sdir_str, sdir_str] in [argv[i:i + 3] for i in range(len(argv) - 2)]
    assert ["--ro-bind", cfg_str, cfg_str] in [argv[i:i + 3] for i in range(len(argv) - 2)]
    assert ["--ro-bind", hooks_str, hooks_str] in [argv[i:i + 3] for i in range(len(argv) - 2)]
    assert argv[-4:] == ["--", "/bin/bash", "-lc", "echo hi"]


def test_bwrap_argv_masks_workspace_local_denied_paths_after_bind(tmp_path):
    """Workspace-local denied_read_paths (e.g. `.env`, `secrets/`) must be masked AFTER `--bind workdir workdir`."""
    work = tmp_path / "work"
    (work / "secrets").mkdir(parents=True)
    (work / "secrets" / "key.pem").write_text("SECRET\n", encoding="utf-8")
    env_file = work / ".env"
    env_file.write_text("API_KEY=secret\n", encoding="utf-8")
    tdir = tmp_path / "tdir"
    tdir.mkdir()
    cfg = sandbox.parse_config({"mode": "workspace", "denied_read_paths": [".env", "secrets"]})
    pol = sandbox.build_policy(cfg, workdir=work, session_dir=None, freehand_home=tmp_path / "fh",
                               tmpdir=tdir, home_dir=tmp_path, platform_name="linux")
    argv = build_bwrap_argv(pol, inner_argv=["/bin/true"], cwd=work, bwrap_bin="/usr/bin/bwrap")
    triples = [argv[i:i + 3] for i in range(len(argv) - 2)]
    pairs = [argv[i:i + 2] for i in range(len(argv) - 1)]
    bind_idx = triples.index(["--bind", str(work.resolve()), str(work.resolve())])
    env_idx = triples.index(["--ro-bind", "/dev/null", str(env_file.resolve())])
    sec_idx = pairs.index(["--tmpfs", str((work / "secrets").resolve())])
    assert env_idx > bind_idx
    assert sec_idx > bind_idx


def test_landlock_ro_paths_keeps_non_denied_subtrees_under_home(tmp_path, monkeypatch):
    """Landlock descends into ~/.local and ~/.config so toolchains stay readable while nested secrets stay hidden."""
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    (home / ".local" / "share" / "keyrings").mkdir(parents=True)
    (home / ".local" / "share" / "uv").mkdir(parents=True)
    (home / ".config" / "git").mkdir(parents=True)
    (home / ".config" / "gh").mkdir(parents=True)
    (home / ".config" / "google-chrome").mkdir(parents=True)
    (home / ".ssh").mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    tdir = tmp_path / "tdir"
    tdir.mkdir()
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: home))
    pol = sandbox.build_policy(sandbox.parse_config("workspace"), workdir=work, session_dir=None,
                               freehand_home=home / ".freehand", tmpdir=tdir, home_dir=home, platform_name="linux")
    ro = set(_landlock_ro_paths(pol))
    assert str(home / ".local" / "bin") in ro
    assert str(home / ".local" / "share" / "uv") in ro
    assert str(home / ".config" / "git") in ro
    for secret in (
        home / ".ssh",
        home / ".local" / "share" / "keyrings",
        home / ".config" / "gh",
        home / ".config" / "google-chrome",
    ):
        assert str(secret) not in ro
        assert str(home) not in ro
        assert str(home / ".local") not in ro
        assert str(home / ".config") not in ro


def test_bwrap_argv_resolves_symlinked_denied_paths(tmp_path):
    """Symlinked dotfile dirs (Stow, WSL) must mask the resolved target instead of passing a symlink to --tmpfs."""
    real_aws = tmp_path / "real_aws"
    real_aws.mkdir()
    link_aws = tmp_path / ".aws"
    try:
        link_aws.symlink_to(real_aws, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable on this platform")
    work = tmp_path / "work"
    work.mkdir()
    tdir = tmp_path / "tdir"
    tdir.mkdir()
    pol = sandbox.build_policy(sandbox.parse_config("workspace"), workdir=work, session_dir=None,
                               freehand_home=tmp_path / "fh", tmpdir=tdir, home_dir=tmp_path, platform_name="linux")
    argv = build_bwrap_argv(pol, inner_argv=["/bin/true"], cwd=work, bwrap_bin="/usr/bin/bwrap")
    assert ["--tmpfs", str(link_aws)] not in [argv[i:i + 2] for i in range(len(argv) - 1)]
    if not str(real_aws.resolve()).startswith("/tmp"):
        assert ["--tmpfs", str(real_aws.resolve())] in [argv[i:i + 2] for i in range(len(argv) - 1)]


def test_select_backend_fails_closed(monkeypatch):
    class Unavailable(SandboxBackend):
        name = "fake"

        def available(self):
            return False, "not installed"

        def spawn(self, *args, **kwargs):
            raise AssertionError("should not spawn")

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sandbox, "_all_backends", lambda: {"bwrap": Unavailable(), "landlock": Unavailable(),
                                                           "seatbelt": Unavailable()})
    with pytest.raises(SandboxError, match="no working sandbox backend"):
        sandbox.select_backend("auto")
    with pytest.raises(SandboxError, match="not installed"):
        sandbox.select_backend("bwrap")


def test_cli_first_message_keeps_sandbox_value_options():
    rest, first = cli.first_message(["--sandbox", "workspace", "--sandbox-network", "allowlist", "fix bug"], {"web"})
    assert first == "fix bug"
    assert rest == ["--sandbox", "workspace", "--sandbox-network", "allowlist"]


def test_agent_bash_runner_hook_and_cancel(tmp_path):
    """Agent.tool_bash delegates to bash_runner and calls close() and kill_group() cleanly."""
    sdir = tmp_path / "session"
    work = tmp_path / "work"
    work.mkdir()
    agent = Agent(sdir)
    agent.cfg["workdir"] = str(work)
    events: list[str] = []

    class FakeProc:
        def __init__(self, out):
            out.write(b"hello from sandbox\n")
            out.flush()

        def wait(self, timeout=None):
            events.append(f"wait:{timeout}")
            return 0

        def kill_group(self):
            events.append("kill_group")

        def close(self):
            events.append("close")

    def fake_runner(cmd, cwd, env, out):
        events.append(f"run:{cmd}:{cwd}")
        return FakeProc(out)

    agent.bash_runner = fake_runner
    result = agent.tool_bash({"command": "echo hi", "timeout_s": 5}, 1)
    assert "hello from sandbox" in result
    assert "[exit 0," in result
    expected_wait = "wait:0.1" if sys.platform == "win32" else "wait:5"
    assert events == [f"run:echo hi:{work}", expected_wait, "close"]


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS Seatbelt live test")
def test_macos_seatbelt_live_enforcement(tmp_path):
    fh = tmp_path / "fh"
    sdir = fh / "sessions" / "s1"
    (sdir / "log" / "outputs").mkdir(parents=True)
    (fh / "auth.json").write_text('{"token":"secret-value"}\n', encoding="utf-8")
    (sdir / "transcript.json").write_text('{"items":[]}\n', encoding="utf-8")
    (sdir / "config.json").write_text('{"workdir":"x"}\n', encoding="utf-8")
    work = tmp_path / "work"
    (work / ".git" / "hooks").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()

    sbx = sandbox.SandboxSession(sandbox.parse_config("workspace"), workdir=work, session_dir=sdir, freehand_home=fh)
    try:
        agent = Agent(sdir)
        agent.cfg["workdir"] = str(work)
        agent.bash_runner = sbx.run_command

        assert "[exit 0," in agent.tool_bash({"command": "echo ok > ok.txt && cat ok.txt"}, 1)
        assert (work / "ok.txt").read_text(encoding="utf-8").strip() == "ok"

        out_outside = agent.tool_bash({"command": f"touch {outside}/nope.txt"}, 2)
        assert "[exit 0," not in out_outside
        assert not (outside / "nope.txt").exists()

        out_auth = agent.tool_bash({"command": f"cat {fh}/auth.json"}, 3)
        assert "secret-value" not in out_auth

        out_hook = agent.tool_bash({"command": f"echo evil > {work}/.git/hooks/pre-commit"}, 4)
        assert "[exit 0," not in out_hook
        assert not (work / ".git" / "hooks" / "pre-commit").exists()

        out_tr = agent.tool_bash({"command": f"echo '{{\"items\":[1]}}' > {sdir}/transcript.json"}, 5)
        assert "[exit 0," in out_tr
        assert '"items":[1]' in (sdir / "transcript.json").read_text(encoding="utf-8")
    finally:
        sbx.close()
