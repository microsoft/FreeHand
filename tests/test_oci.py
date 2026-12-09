from __future__ import annotations

import subprocess

import pytest

from freehand.runtime.oci import OCIError, OCIExecutor


def test_oci_executor_starts_restricted_container_and_returns_exec_argv(tmp_path, monkeypatch):
    calls = []

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, stdout="container-id\n", stderr="")

    monkeypatch.setattr("freehand.runtime.oci.subprocess.run", fake_run)
    executor = OCIExecutor(workdir=str(tmp_path), runtime="/usr/bin/docker")
    argv = executor.command("echo hello")
    assert argv[:11] == [
        "/usr/bin/docker", "exec", "--workdir", "/workspace",
        "--env", "HOME=/tmp", "--env", "TMPDIR=/tmp",
        executor.name, "/bin/bash", "-lc",
    ]
    assert "setsid /bin/bash -lc" in argv[11]
    assert argv[-2:] == ["freehand-oci", "echo hello"]
    create = calls[0][0]
    assert "--network" in create and create[create.index("--network") + 1] == "none"
    assert "--read-only" in create
    assert create[create.index("--cap-drop") + 1] == "ALL"
    assert "--security-opt" in create
    assert "--pids-limit" in create
    assert "--memory" in create
    assert "--cpus" in create
    assert f"{tmp_path.resolve()}:/workspace:rw" in create
    assert create[-3:] == ["/bin/sh", "-lc", "test -x /bin/bash && command -v setsid >/dev/null && exec sleep infinity"]
    assert executor.command("pwd")[-1] == "pwd"
    assert len(calls) == 1  # one persistent container per executor
    executor.close()
    assert calls[-1][0][:3] == ["/usr/bin/docker", "stop", "--time"]


def test_oci_executor_rejects_network_modes_outside_allowlist(tmp_path):
    with pytest.raises(OCIError, match="oci_network"):
        OCIExecutor(workdir=str(tmp_path), runtime="/usr/bin/docker", network="host")


def test_oci_executor_fails_closed_when_runtime_is_missing(tmp_path, monkeypatch):
    monkeypatch.setattr("freehand.runtime.oci.shutil.which", lambda _: None)
    with pytest.raises(OCIError, match="requires Docker or Podman"):
        OCIExecutor(workdir=str(tmp_path))


def test_oci_executor_does_not_mark_failed_container_as_started(tmp_path, monkeypatch):
    def fail(args, **kwargs):
        return subprocess.CompletedProcess(args, 125, stdout="", stderr="daemon unavailable")

    monkeypatch.setattr("freehand.runtime.oci.subprocess.run", fail)
    executor = OCIExecutor(workdir=str(tmp_path), runtime="/usr/bin/docker")
    with pytest.raises(OCIError, match="daemon unavailable"):
        executor.command("echo should-not-run")
    assert not executor.started



def test_oci_executor_removes_container_when_start_fails(tmp_path, monkeypatch):
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        if args[1] == "run":
            return subprocess.CompletedProcess(args, 125, stdout="", stderr="image missing setsid")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr("freehand.runtime.oci.subprocess.run", fake_run)
    executor = OCIExecutor(workdir=str(tmp_path), runtime="/usr/bin/docker")
    with pytest.raises(OCIError, match="setsid"):
        executor.command("echo must-not-run")
    assert not executor.started
    assert calls[0][1] == "run"
    assert calls[1] == ["/usr/bin/docker", "rm", "-f", executor.name]



def test_oci_executor_rejects_option_like_or_malformed_image_refs(tmp_path):
    for image in ("--privileged", "-v", "bad image", ""):
        with pytest.raises(OCIError, match="oci_image"):
            OCIExecutor(workdir=str(tmp_path), runtime="/usr/bin/docker", image=image)



def test_oci_executor_accepts_underscores_in_image_references(tmp_path):
    executor = OCIExecutor(
        workdir=str(tmp_path), runtime="/usr/bin/docker", image="registry.example/team/my_image:build_1"
    )
    assert executor.image == "registry.example/team/my_image:build_1"
