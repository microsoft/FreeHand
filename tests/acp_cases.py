# not Bend: scripted stdio traffic shared by the Freehand provider integration tests.
import asyncio
import sys

import pytest


STOPS = ("end_turn", "max_tokens", "max_turn_requests", "refusal", "cancelled", "interrupt", "unknown", "missing")

# Send the delta and the stop back-to-back. For a local interrupt, wait for session/cancel
# and then simulate a peer that still reports success.
PEER = '''
import json, sys

prompt = json.loads(sys.stdin.readline())
assert prompt["method"] == "session/prompt"
reason = sys.argv[1]
update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "part"}}
print(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "s", "update": update}}),
      flush=True)
if reason == "interrupt":
    assert json.loads(sys.stdin.readline())["method"] == "session/cancel"
    reason = "end_turn"
result = {} if reason == "missing" else {"stopReason": reason}
print(json.dumps({"jsonrpc": "2.0", "id": prompt["id"], "result": result}), flush=True)
sys.stdin.read()
'''


async def check_turn(bridge, client, tools, reason, monkeypatch):
    events = []
    control = bridge._Control()

    def record(**event):
        events.append(event)
        if reason == "interrupt" and event.get("event") == "response.output_text.delta":
            control.trigger()

    monkeypatch.setattr(bridge, "emit", record)
    monkeypatch.setattr(client, "command", lambda: [sys.executable, "-I", "-c", PEER, reason])
    client.session_id = "s"
    request = {"items": [{"role": "user", "content": "hello"}]}
    try:
        await client.start()
        query = bridge.query(client, request, tools, "test", control=control)
        if reason in ("unknown", "missing"):
            with pytest.raises(bridge.Problem) as exc:
                await asyncio.wait_for(query, timeout=5)
            assert exc.value.status == 422
        else:
            _, output = await asyncio.wait_for(query, timeout=5)
    finally:
        tools.close()
        await client.close()

    assert [e["data"]["delta"] for e in events if e.get("event") == "response.output_text.delta"] == ["part"]
    results = [e["result"] for e in events if "result" in e]
    if reason in ("unknown", "missing"):
        assert not results
    elif reason in ("interrupt", "cancelled"):
        assert not results and output is bridge.INTERRUPTED
        assert [e for e in events if e.get("interrupted")] == [{"interrupted": True}]
    else:
        result, = results
        if reason == "refusal":
            assert output is None and result["output"] == {}
            assert result["refusal"] == {"type": "refusal"}
        else:
            assert output == result["output"] == {"role": "assistant", "content": "part"}
            if reason == "end_turn":
                assert result["status"] == "completed"
            else:
                assert result["status"] == "incomplete"
                assert result["incomplete_details"] == {"reason": reason}
