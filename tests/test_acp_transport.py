# not Bend: drive Freehand's Python stdio client against an offline JSON-RPC peer.
import asyncio
import os
import sys

import pytest

from freehand.acp_transport import Client, Problem, prompt_stop


PEER = '''
import json, os, sys

def read():
    return json.loads(sys.stdin.readline())

def write(**msg):
    print(json.dumps(dict(jsonrpc="2.0", **msg)), flush=True)

first, second = read(), read()
write(id=True, result={"wrong": 1})
write(id=second["id"], result={"name": os.environ["ACP_TEST"]})
write(id=second["id"], result={"duplicate": True})
for sid in ("stale", "current"):
    write(method="session/update", params={"sessionId": sid, "update": {"toolCallId": sid}})
    write(id=first["id"], method="session/request_permission", params={"sessionId": sid})
    reply = read()
    assert reply["id"] == first["id"] and reply["result"]["outcome"] == {"outcome": "cancelled"}
write(id=first["id"], result={"first": True})
late = read()
cancel = read()
assert cancel == {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "current"}}
write(id=late["id"], result={"late": True})
prompt = read()
assert prompt["method"] == "session/prompt"
assert read() == cancel
write(id=prompt["id"], result={"after": True})
read()
read()
'''


def test_stdio_multiplexing_timeout_and_exit(tmp_path):
    seen = []

    class Peer(Client):
        def command(self):
            return [sys.executable, "-I", "-c", PEER]

        def environment(self):
            return dict(os.environ, ACP_TEST="child")

        def observe(self, update):
            seen.append(update["toolCallId"])

        def decide_permission(self, params):
            seen.append("permission")
            return super().decide_permission(params)

    async def run():
        client = Peer("", str(tmp_path), asyncio.get_running_loop())
        client.session_id = "current"
        await client.start()
        try:
            _, first = client.start_request("one", {})
            assert await client.request("two", {}) == {"name": "child"}
            assert (await first)["result"] == {"first": True}
            assert seen == ["current", "permission"]
            assert client.updates.get_nowait() == {"toolCallId": "current"}
            assert client.updates.empty()

            with pytest.raises(Problem) as exc:
                await client.request("timeout", {}, timeout=0)
            assert exc.value.status == 504
            assert not client._waiters
            client.cancel()
            client.cancel()  # The control hook and the query can observe the same interrupt.
            _, following = client.start_request("session/prompt", {})
            client.cancel()
            assert (await following)["result"] == {"after": True}

            pending = [client.start_request("unfinished", {})[1] for _ in range(2)]
            for future in pending:
                with pytest.raises(Problem) as exc:
                    await future
                assert exc.value.status == 502
            with pytest.raises(Problem, match="disconnected"):
                await client.request("after-exit", {})
        finally:
            await client.close()
        assert client.proc is None and not client._waiters

    asyncio.run(asyncio.wait_for(run(), timeout=10))


@pytest.mark.parametrize("reason", ["max_tokens", "max_turn_requests", "refusal", "cancelled"])
def test_steering_cannot_overwrite_the_prompt_stop(reason):
    assert prompt_stop([reason, "end_turn"]) == prompt_stop(["end_turn", reason]) == reason


def test_missing_stop_is_not_a_normal_answer_even_if_steering_finished():
    with pytest.raises(Problem):
        prompt_stop([None, "end_turn"])
