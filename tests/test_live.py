"""The external sender can submit text, never terminal commands, to an open conversation."""
import json
import os
import socket
import stat
import tempfile
import uuid
from types import SimpleNamespace
from pathlib import Path

import pytest

from fakes import FakeResponses, call, say
from freehand import live, session
from repl_driver import Driver, wait_until
from test_server import Client

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Unix sockets")


@pytest.fixture(autouse=True)
def runtime(monkeypatch):
    with tempfile.TemporaryDirectory(dir="/tmp") as root:
        monkeypatch.setenv("XDG_RUNTIME_DIR", root)
        yield


def request(path, data):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(5)
        conn.connect(str(path))
        conn.sendall(json.dumps(data).encode() + b"\n")
        with conn.makefile("rb") as file:
            return json.loads(file.readline())


def message(sid):
    return dict(op="send", id=str(uuid.uuid4()), session=sid, text="/quit @secret.txt Привет", reply=False)


def test_terminal_keeps_draft_checks_session_and_removes_socket(tmp_path):
    srv = FakeResponses([[say("Thank you!")]])
    session.save_setting("api_base", srv.url)
    folder = session.create(tmp_path, interactive=True)
    driver = Driver(folder, tmp_path)
    try:
        driver.send("draft")
        wait_until(lambda: driver.app.prompt.buffer.text == "draft")
        path, = live.directory().glob("*.sock")
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        info = request(path, {"op": "info"})
        assert info["session"] == folder.name and info["status"] == "idle"
        data = message(folder.name)
        for bad in ({"session": "another"}, {"text": " "}, {"id": "bad"}, {"reply": "yes"}, {"cmd": "exit"}):
            assert "error" in request(path, {**data, **bad})
        assert not srv.requests
        assert request(path, data) == {"status": "accepted", "id": data["id"]}
        driver.wait_idle()
        assert "Thank you!" in driver.out and driver.app.prompt.buffer.text == "draft"
        assert srv.requests[0]["input"][0]["content"][0]["text"].endswith(data["text"])
    finally:
        driver.send("\x15")
        wait_until(lambda: not driver.app.prompt.buffer.text)
        driver.quit()
        srv.close()
    assert not path.exists()


def test_web_two_tabs_one_listener_and_no_delivery_to_closed_session(tmp_path):
    srv = FakeResponses([[say("Message received.")]])
    session.save_setting("api_base", srv.url)
    session.set_trust(tmp_path, True)
    client = Client(tmp_path)
    try:
        sid = client.request("/api/sessions", {})[1]["id"]
        assert not list(live.directory().glob("*.sock"))
        seen = []
        client.events(sid, seen)
        client.events(sid, [])
        path, = live.directory().glob("*.sock")
        msg = message(sid)
        assert request(path, msg) == {"status": "accepted", "id": msg["id"]}
        wait_until(lambda: any(e["type"] == "idle" for e in seen))
        assert len(srv.requests) == 1
        assert any(e["type"] == "user" and e["text"].endswith(msg["text"]) for e in seen)
    finally:
        client.close()
        srv.close()
    assert not path.exists()


def test_busy_question_cannot_be_answered_by_a_peer():
    out = []
    msg = message("one")
    agent = SimpleNamespace(_background={1: object()})
    assert live.status(agent, busy=True, blocked=True) == "busy"
    assert live.status(agent, busy=True, blocked=False) == "background"
    assert live.receive(Path("one"), "busy", msg, out.append) == {"status": "busy"}
    with pytest.raises(ValueError, match="now"):
        live.receive(Path("one"), "idle", dict(msg, priority="now"), out.append)
    later = dict(msg, priority="later")
    assert live.receive(Path("one"), "background", later, out.append) == {"status": "busy"}
    msg["reply"] = True
    assert live.receive(Path("one"), "busy", msg, out.append) == {"status": "busy"}
    assert not out
    assert live.receive(Path("one"), "background", msg, out.append)["status"] == "accepted"
    assert live.receive(Path("one"), "idle", later, out.append)["status"] == "accepted"
    assert len(out) == 2


def test_private_runtime_directory_required():
    root = live.directory()
    root.mkdir()
    root.chmod(0o755)
    with pytest.raises(PermissionError, match="0700"):
        live.Listener(lambda obj: obj)


@pytest.mark.parametrize("interface", ["terminal", "web"])
def test_peer_mail_during_command_reaches_next_call_without_interrupt(tmp_path, interface):
    cmd = "touch started; while [ ! -e release ]; do sleep .05; done; echo completed"
    srv = FakeResponses([[call("bash", 1, command=cmd, timeout_s=10)], [say("Done.")]])
    session.save_setting("api_base", srv.url)
    session.set_trust(tmp_path, True)
    driver = client = None
    seen = []
    try:
        if interface == "terminal":
            folder = session.create(tmp_path, interactive=True)
            sid = folder.name
            driver = Driver(folder, tmp_path)
            driver.send("start\r")
        else:
            client = Client(tmp_path)
            sid = client.request("/api/sessions", {})[1]["id"]
            client.events(sid, seen)
            assert client.request(f"/api/sessions/{sid}/message", {"text": "start"})[0] == 200
        wait_until(lambda: (tmp_path / "started").exists(), timeout=6)
        path, = live.directory().glob("*.sock")
        assert request(path, {"op": "info"})["accepts_next"] is True
        delayed = dict(message(sid), priority="later")
        assert request(path, delayed) == {"status": "busy"}
        first = message(sid)
        second = dict(message(sid), reply=True, priority="next")
        for msg in (first, second):
            assert request(path, msg) == {"status": "accepted", "id": msg["id"]}
        assert len(srv.requests) == 1
        (tmp_path / "release").touch()
        if driver:
            driver.wait_idle()
        else:
            wait_until(lambda: any(e["type"] == "idle" for e in seen))
        assert len(srv.requests) == 2
        body = json.dumps(srv.requests[1]["input"])
        result, = [item for item in srv.requests[1]["input"] if item["type"] == "function_call_output"]
        assert "completed" in result["output"]
        assert body.index(first["id"]) < body.index(second["id"])
        assert delayed["id"] not in body
    finally:
        (tmp_path / "release").touch()
        if driver:
            driver.wait_idle()
            driver.quit()
        if client:
            client.close()
        srv.close()
