"""A persistent MCP server belongs to the project it was started in, not to every project that calls it."""
import socket
import subprocess
import sys

import pytest

from freehand import cli, mcp, session

pytestmark = pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="persistent servers need Unix sockets")

SERVER = """
import json, os, sys
for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    result = {"content": [{"type": "text", "text": f"{os.getpid()} {os.getcwd()}"}]}
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
"""


def test_each_project_gets_its_own_persistent_server(tmp_path, monkeypatch, capsys):
    script = tmp_path / "where.py"
    script.write_text(SERVER)
    first, second = tmp_path / "first", tmp_path / "second"
    (first / "sub").mkdir(parents=True)
    second.mkdir()
    subprocess.run(["git", "init", "-q", str(first)], check=True)
    assert cli.main(["mcp", "add", "where", "--persistent", "--", sys.executable, str(script)]) == 0
    spec = session.load_settings()["mcp_servers"]["where"]

    def call(folder):
        monkeypatch.chdir(folder)
        capsys.readouterr()
        assert cli.main(["mcp", "call", "where", "where"]) == 0
        pid, cwd = capsys.readouterr().out.strip().split(" ", 1)
        return pid, cwd

    socks = []
    try:
        a = call(first)
        socks.append(mcp._socket_path("where", spec))
        below = call(first / "sub")
        b = call(second)
        socks.append(mcp._socket_path("where", spec))
        assert a[1] == str(first.resolve())
        assert below == a            # moving around inside a repository keeps the same server and its state
        assert b[1] == str(second.resolve())
    finally:
        for sock in socks:
            try:
                mcp._sock_call(sock, {"op": "stop"}, timeout=5)
            except mcp.McpError:
                pass


@pytest.mark.parametrize('folder', ['.', 'tools', 'shared'])
def test_configured_server_folder_is_resolved_once_per_caller(tmp_path, monkeypatch, folder):
    script = tmp_path / 'where.py'
    script.write_text(SERVER)
    shared = tmp_path / 'shared'
    shared.mkdir()
    cwd = str(shared) if folder == 'shared' else folder
    spec = {'persistent': True, 'command': sys.executable, 'args': [str(script)], 'cwd': cwd}
    session.save_setting('mcp_servers', {'where': spec})
    sockets = set()
    replies = []
    try:
        for project in (tmp_path / 'first', tmp_path / 'second'):
            # Make even the wrong nested path valid so a regression reports the cwd instead of timing out.
            (project / 'tools' / 'tools').mkdir(parents=True)
            monkeypatch.chdir(project)
            sockets.add(mcp._socket_path('where', spec))
            with mcp.PersistentClient('where', spec) as client:
                text = client.call('where', {})['content'][0]['text']
            pid, actual = text.split(' ', 1)
            assert actual == str((project / cwd).resolve())
            replies.append(pid)
        assert (replies[0] == replies[1]) == (folder == 'shared')
    finally:
        for sock in sockets:
            try:
                mcp._sock_call(sock, {'op': 'stop'}, timeout=5)
            except mcp.McpError:
                pass
