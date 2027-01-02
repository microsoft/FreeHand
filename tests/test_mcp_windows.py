"""Persistent MCP uses local pipes on native Windows, without changing remote or one-shot servers."""
import os
import sys

import pytest

from freehand import cli, mcp, session
from test_mcp_persistent_crash import CRASHABLE_SERVER, _parse_pid_count


def test_windows_persistent_stdio_does_not_need_unix_sockets(monkeypatch):
    monkeypatch.setattr(mcp, "socket", object())
    monkeypatch.setattr(mcp.osutil, "WINDOWS", True)
    monkeypatch.setattr(mcp, "Stdio", lambda spec: None)
    spec = {"command": "counter", "persistent": True}
    assert isinstance(mcp.open_client("demo", spec), mcp.PersistentClient)
    assert isinstance(mcp.open_client("demo", dict(spec, persistent=False)), mcp.Client)
    assert isinstance(mcp.open_client("demo", dict(spec, url="https://example.com")), mcp.Client)


@pytest.mark.skipif(os.name != "nt", reason="native Windows named pipes")
def test_windows_counter_survives_calls_and_restarts_after_crash(tmp_path, capsys):
    script = tmp_path / "counter.py"
    script.write_text(CRASHABLE_SERVER)
    assert cli.main(["mcp", "add", "counter", "--persistent", "--", sys.executable, str(script)]) == 0
    capsys.readouterr()
    spec = session.load_settings()["mcp_servers"]["counter"]
    address = mcp._socket_path("counter", spec)

    def ping():
        assert cli.main(["mcp", "call", "counter", "ping_pid"]) == 0
        return _parse_pid_count(capsys.readouterr().out)

    try:
        pid, count = ping()
        assert count == 1 and ping() == (pid, 2)
        assert cli.main(["mcp", "call", "counter", "crash"]) == 1
        assert "stopped" in capsys.readouterr().err
        new, count = ping()
        assert new != pid and count == 1
    finally:
        mcp._sock_call(address, {"op": "stop"}, 5)


def test_windows_pipe_identity_includes_home_and_full_server_name(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp.osutil, "WINDOWS", True)
    home = tmp_path / ("long" * 25)
    monkeypatch.setattr(mcp.auth, "home", lambda: home)
    spec = {"command": "counter", "cwd": str(tmp_path)}
    name = "same prefix" * 3
    path = mcp._socket_path(name, spec)
    assert path.parent == home / "mcp"
    assert mcp._socket_path(name + "2", spec) != path
    home = tmp_path / "other"
    assert mcp._socket_path(name, spec) != path


@pytest.mark.skipif(os.name != "nt", reason="native Windows named pipes")
def test_pipe_checks_owner_and_preserves_large_messages(tmp_path, monkeypatch):
    from contextlib import closing
    from freehand import mcp_pipe

    path = tmp_path / "demo.pipe"
    payload = b"a" * 65536
    with closing(mcp_pipe.Listener(path)) as listener, closing(mcp_pipe.connect(path, 3)) as client:
        with closing(listener.accept(3)) as server:
            client.sendall(payload)
            assert server.recv(len(payload)) == payload
            with pytest.raises(TimeoutError):
                client.recv(1)
            server.sendall(b"ok")
            assert client.recv(2) == b"ok"
            monkeypatch.setattr(mcp_pipe, "_user", lambda: "different account")
            with pytest.raises(PermissionError):
                mcp_pipe._verify_owner(client.handle)
