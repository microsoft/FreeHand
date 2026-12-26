"""A persistent daemon serves its server's calls at once: a parked call does not block pings, other calls,
or the daemon's own life. The bug this pins down: a busy daemon failed the 2s liveness ping, so clients
unlinked the socket and forked a replacement daemon with an empty server behind it — the call parked on
the first daemon was orphaned from every call made to the second."""
from __future__ import annotations

import queue
import socket
import sys
import threading
import time

import pytest

from freehand import cli, mcp, session

SLOW_SERVER = r'''
import json, sys, threading, time

out_lock = threading.Lock()

def answer(mid, res):
    with out_lock:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\n")
        sys.stdout.flush()

def fail(mid, message):
    with out_lock:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid,
                                     "error": {"code": -32602, "message": message}}) + "\n")
        sys.stdout.flush()

def handle(m):
    method = m.get("method")
    if method == "initialize":
        answer(m["id"], {"protocolVersion": m["params"]["protocolVersion"], "capabilities": {"tools": {}}})
    elif method == "tools/list":
        answer(m["id"], {"tools": [{"name": "slow", "description": "Sleep, then answer."},
                                    {"name": "fast", "description": "Answer at once."}]})
    elif method == "tools/call":
        params = m["params"]
        name = params["name"]
        if name == "slow":
            time.sleep(float(params["arguments"].get("seconds", 2)))
            answer(m["id"], {"content": [{"type": "text", "text": "slept"}]})
        elif name == "fast":
            answer(m["id"], {"content": [{"type": "text", "text": "fast"}]})
        else:
            fail(m["id"], f"Unknown tool: {name}")

for line in sys.stdin:
    m = json.loads(line)
    # One thread per request: a real server answers requests while one is still running, and a test that
    # needs concurrency must not be foiled by a fake that sleeps holding the whole loop.
    threading.Thread(target=handle, args=(m,), daemon=True).start()
'''


def _stop_daemon(sock) -> None:
    if sock.exists():
        try:
            mcp._sock_call(sock, {"op": "stop"}, timeout=2.0)
        except Exception:
            pass


@pytest.fixture()
def slow_server(tmp_path, capsys):
    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("Unix sockets required")
    script = tmp_path / "slow_mcp.py"
    script.write_text(SLOW_SERVER)
    assert cli.main(["mcp", "add", "slow", "--persistent", "--", sys.executable, str(script)]) == 0
    capsys.readouterr()
    spec = session.load_settings()["mcp_servers"]["slow"]
    sock = mcp._socket_path("slow", spec)
    try:
        yield spec, sock
    finally:
        _stop_daemon(sock)


def test_ping_and_other_calls_are_answered_while_a_call_is_parked(slow_server):
    spec, sock = slow_server
    with mcp.PersistentClient("slow", spec, timeout=10) as warm:   # starts the daemon
        assert mcp.result_text(warm.call("fast", {})) == "fast"

    done = threading.Event()

    def park() -> None:
        mcp._sock_call(sock, {"op": "call", "tool": "slow", "arguments": {"seconds": 3}, "timeout": 20},
                       timeout=25)
        done.set()

    threading.Thread(target=park, daemon=True).start()
    time.sleep(1.0)                                    # the slow call now occupies the daemon

    started = time.time()
    assert mcp._sock_call(sock, {"op": "ping"}, timeout=2.0).get("ok") is True
    assert time.time() - started < 1.0                 # the ping that used to fork a replacement daemon

    fast = mcp._sock_call(sock, {"op": "call", "tool": "fast", "arguments": {}, "timeout": 10}, timeout=15)
    assert mcp.result_text(fast["result"]) == "fast"

    assert done.wait(10), "the parked call never came back"


def test_two_long_calls_run_at_once(slow_server):
    spec, sock = slow_server
    with mcp.PersistentClient("slow", spec, timeout=10) as warm:   # starts the daemon
        assert mcp.result_text(warm.call("fast", {})) == "fast"
    results: dict[str, str] = {}

    def run(key: str, seconds: float) -> None:
        res = mcp._sock_call(sock, {"op": "call", "tool": "slow", "arguments": {"seconds": seconds},
                                    "timeout": 20}, timeout=25)
        results[key] = mcp.result_text(res["result"])

    threads = [threading.Thread(target=run, args=(f"t{i}", 2)) for i in range(2)]
    start = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join(15)
    elapsed = time.time() - start
    assert results == {"t0": "slept", "t1": "slept"}
    assert elapsed < 3.5, f"the two calls ran one after another: {elapsed:.1f}s"


def test_daemon_outlives_idle_while_a_call_is_parked(slow_server):
    spec, sock = slow_server
    # A daemon with a 1-second idle window: a 3-second parked call must keep it alive, and it must exit
    # afterwards, once it is truly idle.
    daemon = threading.Thread(target=mcp.serve_daemon, args=("slow", spec, 1.0), daemon=True)
    daemon.start()
    deadline = time.time() + 10
    while time.time() < deadline and not sock.exists():
        time.sleep(0.05)

    parked = threading.Thread(target=lambda: mcp._sock_call(
        sock, {"op": "call", "tool": "slow", "arguments": {"seconds": 3}, "timeout": 20}, timeout=25),
        daemon=True)
    parked.start()
    time.sleep(1.0)
    assert daemon.is_alive()
    parked.join(15)
    assert not parked.is_alive()                       # the parked call finished...
    assert daemon.is_alive()                           # ...past the 1-second idle window it had been in
    time.sleep(2.5)
    daemon.join(5.0)
    assert not daemon.is_alive()                       # and now, truly idle, it exits
    assert not sock.exists()


def test_client_answers_two_calls_at_once(slow_server):
    spec, _ = slow_server
    with mcp.Client("slow", spec) as client:
        results: dict[str, str] = {}

        def run(key: str) -> None:
            results[key] = mcp.result_text(client.call("slow", {"seconds": 2}))

        threads = [threading.Thread(target=run, args=(f"c{i}",)) for i in range(2)]
        start = time.time()
        for t in threads:
            t.start()
        for t in threads:
            t.join(15)
        assert results == {"c0": "slept", "c1": "slept"}
        assert time.time() - start < 3.5, "the two calls ran one after another"

def test_a_repeated_answer_neither_duplicates_nor_stalls_routing():
    """A misbehaving server answering one id twice must not wedge the single dispatcher: the repeat is dropped
    like any other unwanted answer, and routing goes on to the server's own requests behind it."""

    class Stub:
        def __init__(self):
            self.incoming = [{"jsonrpc": "2.0", "id": 1, "result": {"n": "first"}},
                             {"jsonrpc": "2.0", "id": 1, "result": {"n": "second"}},
                             {"jsonrpc": "2.0", "id": 9, "method": "ping"}]
            self.sent: list[dict] = []

        def receive(self, timeout):
            if self.incoming:
                return self.incoming.pop(0)
            raise mcp.McpError("the script ended")       # not a Stdio: the loop closes down after the last message

        def send(self, message):
            self.sent.append(message)

        def close(self):
            pass

        def said(self):
            return ""

    client = mcp.Client("stub", {"command": sys.executable, "args": ["-c", "pass"]}, timeout=2.0)
    client.transport = Stub()                            # never speaks to a real process
    slot: queue.Queue = queue.Queue(maxsize=1)
    with client._ids_lock:
        client._pending[1] = slot                        # as request() would have registered it
    client._dispatch = threading.Thread(target=client._dispatch_loop, daemon=True)
    client._dispatch.start()
    client._dispatch.join(5)
    assert not client._dispatch.is_alive()               # nothing blocked the loop on the repeat
    assert slot.qsize() == 1 and slot.get_nowait()["result"] == {"n": "first"}   # the first answer, once only
    assert any(m.get("id") == 9 and m.get("result") == {} for m in client.transport.sent)   # the ping went through
