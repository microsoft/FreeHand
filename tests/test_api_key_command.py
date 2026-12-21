"""api_key_command runs an external command or script to obtain an API key, caches it, and refreshes it on HTTP 401."""
from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from fake_providers import FakeChat
from fakes import SERVER_POLL_INTERVAL, send_json
from freehand import connections, session, ui, workbench
from freehand.runtime import auth, providers
from freehand.runtime.agent import Agent, ModelError, plan_signs


@pytest.fixture(autouse=True)
def _clear_command_cache():
    providers.clear_command_key_cache()
    yield
    providers.clear_command_key_cache()


def _write_token_script(tmp_path, name: str = "get_token.py"):
    counter_file = tmp_path / "calls.txt"
    script = tmp_path / name
    script.write_text(
        "import os, pathlib, sys\n"
        f"p = pathlib.Path({str(counter_file)!r})\n"
        "n = int(p.read_text()) + 1 if p.exists() else 1\n"
        "p.write_text(str(n))\n"
        "refreshed = os.environ.get('FREEHAND_FORCE_REFRESH', '0')\n"
        "print(f'tok-{n}-r{refreshed}')\n",
        encoding="utf-8",
    )
    return script, counter_file


def _auth_chat_server(valid_tokens: set[str]):
    """Minimal Chat Completions server that accepts only *valid_tokens* and returns 401 otherwise."""
    seen: list[str | None] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(n)
            header = self.headers.get("Authorization")
            seen.append(header)
            token = header.removeprefix("Bearer ") if header and header.startswith("Bearer ") else None
            if token not in valid_tokens:
                send_json(self, 401, {"error": {"message": "token expired", "code": "invalid_token"}})
                return
            send_json(self, 200, {
                "id": "chatcmpl-1",
                "model": "fake",
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": "ok"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2},
            })

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": SERVER_POLL_INTERVAL}, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}", seen


def test_command_key_caches_until_force_refresh_argv_and_shell(tmp_path):
    script, counter = _write_token_script(tmp_path)
    argv = [sys.executable, str(script)]

    first = providers.command_key(argv)
    second = providers.command_key(argv)
    assert first == "tok-1-r0"
    assert second == "tok-1-r0"
    assert counter.read_text() == "1"

    refreshed = providers.command_key(argv, force_refresh=True)
    assert refreshed == "tok-2-r1"
    assert counter.read_text() == "2"

    # Shell string form also works and is cached separately from argv form.
    shell_cmd = f'"{sys.executable}" "{script}"'
    third = providers.command_key(shell_cmd)
    assert third == "tok-3-r0"
    assert providers.command_key(shell_cmd) == "tok-3-r0"
    assert counter.read_text() == "3"


def test_agent_refreshes_command_token_on_401(tmp_path):
    script, counter = _write_token_script(tmp_path)
    httpd, url, seen = _auth_chat_server(valid_tokens={"tok-2-r1"})
    try:
        d = session.create(tmp_path, interactive=True, overrides={
            "provider": "openai-chat",
            "api_base": url,
            "model": "fake-model",
            "stream": False,
            "api_key_command": [sys.executable, str(script)],
        })
        agent = Agent(d)
        agent.start()
        result = agent.submit("hi")
    finally:
        httpd.shutdown()
        httpd.server_close()

    assert result == ("replied", "ok")
    assert seen == ["Bearer tok-1-r0", "Bearer tok-2-r1"]
    assert counter.read_text() == "2"


def test_agent_401_after_refresh_does_not_loop_and_names_command(tmp_path):
    script, counter = _write_token_script(tmp_path)
    httpd, url, seen = _auth_chat_server(valid_tokens=set())
    try:
        d = session.create(tmp_path, interactive=True, overrides={
            "provider": "openai-chat",
            "api_base": url,
            "model": "fake-model",
            "stream": False,
            "api_key_command": [sys.executable, str(script)],
        })
        agent = Agent(d)
        agent.start()
        agent.items.append(agent.provider.user([{"type": "input_text", "text": "hi"}]))
        with pytest.raises(ModelError) as exc_info:
            agent.call_model()
    finally:
        httpd.shutdown()
        httpd.server_close()

    assert exc_info.value.status == 401
    assert seen == ["Bearer tok-1-r0", "Bearer tok-2-r1"]
    assert counter.read_text() == "2"
    assert "api_key_command" in agent.failure_text(exc_info.value)


def test_command_key_error_cases(tmp_path):
    # Non-zero exit code reports stderr without leaking stdout.
    bad = tmp_path / "fail.py"
    bad.write_text(
        "import sys; print('secret-should-not-leak'); "
        "print('token expired', file=sys.stderr); sys.exit(2)\n",
        encoding="utf-8",
    )
    with pytest.raises(auth.NeedLogin) as exc_info:
        providers.command_key([sys.executable, str(bad)])
    assert "token expired" in str(exc_info.value)
    assert "secret-should-not-leak" not in str(exc_info.value)

    # Empty or multiline stdout is rejected without leaking the output.
    empty = tmp_path / "empty.py"
    empty.write_text("print('   ')\n", encoding="utf-8")
    with pytest.raises(auth.NeedLogin):
        providers.command_key([sys.executable, str(empty)])

    multiline = tmp_path / "multi.py"
    multiline.write_text("print('line1\\nline2')\n", encoding="utf-8")
    with pytest.raises(auth.NeedLogin) as exc_info:
        providers.command_key([sys.executable, str(multiline)])
    assert "line1" not in str(exc_info.value)

    # Timeout raises AuthError (retryable).
    slow = tmp_path / "slow.py"
    slow.write_text("import time; time.sleep(5)\n", encoding="utf-8")
    with pytest.raises(auth.AuthError):
        providers.command_key([sys.executable, str(slow)], timeout_s=0.1)

    # Invalid config value raises NeedLogin.
    with pytest.raises(auth.NeedLogin):
        providers.key_command({"api_key_command": []})
    with pytest.raises(auth.NeedLogin):
        providers.key_command({"api_key_command": 123})


def test_api_key_command_precedence_and_integration(tmp_path, monkeypatch):
    monkeypatch.setenv("OTHER_API_KEY", "env-key-ignored")
    script, _ = _write_token_script(tmp_path)
    cmd = [sys.executable, str(script)]

    srv = FakeChat([{"content": "ok"}])
    try:
        d = session.create(tmp_path, interactive=True, overrides={
            "provider": "openai-chat",
            "api_base": srv.url,
            "model": "fake-model",
            "api_key_env": "OTHER_API_KEY",
            "api_key_command": cmd,
        })
        agent = Agent(d)
        agent.start()
        assert agent.submit("hi") == ("replied", "ok")
    finally:
        srv.close()

    assert srv.headers[0]["authorization"] == "Bearer tok-1-r0"
    cfg = json.loads((d / "config.json").read_text())
    assert cfg["api_key_command"] == cmd
    assert plan_signs({"provider": "openai-responses", "api_key_command": cmd}) is False
    assert session.credentials_problem({"provider": "openai-responses", "api_key_command": cmd}) is None
    assert connections.credential({"provider": "openai-chat", "api_base": srv.url,
                                   "api_key_command": cmd})["source"] == "command"
    assert "api_key_command" in ui.plan_text(agent)

    # Gateway routing and workbench validation accept api_key_command.
    route = session.gateway_route("gpt-5", {"api_base": "https://gw.example/v1", "api_key_command": "echo tok"})
    assert route["api_key_command"] == "echo tok"
    workbench.validate_advanced({"api_key_command": "ztoken token -n zllm"})
    workbench.validate_advanced({"api_key_command": ["ztoken", "token", "-n", "zllm"]})
    workbench.validate_advanced({"gateway": {"api_base": "https://gw.example/v1",
                                             "api_key_command": "ztoken token -n zllm"}})
