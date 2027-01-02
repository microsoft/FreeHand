# not Bend: offline SDK peer for the real Freehand worker's stdio, MCP options, and control protocol.
"""Launched instead of the Claude SDK worker, with no dependency on a CLI, SDK, or subscription."""
import asyncio
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace as NS

from freehand import claude_bridge as worker


class Stream(NS):
    pass


class Assistant(NS):
    model = "opus"
    error = None
    usage = {"cache_creation_input_tokens": 10000, "output_tokens": 10}


class Text(NS):
    pass


class Done(NS):
    is_error = False


def record(event, **fields):
    with Path(os.environ["SIDE_RECORD"]).open("a", encoding="utf-8") as out:
        print(json.dumps(dict(event=event, pid=os.getpid(), **fields)), file=out)


class Client:
    def __init__(self, options):
        assert options.tools == [] and options.verbatim_prompts and options.strict_mcp_config
        assert "no-session-persistence" in options.extra_args and not options.setting_sources
        self.main = bool(options.mcp_servers)
        assert self.main == bool(options.allowed_tools) == bool(options.hooks)
        self._query = NS(transport=self, pending_control_results={}, pending_control_responses={})
        self.go = asyncio.Event()
        self.reads = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def get_server_info(self):
        return {"account": {"subscriptionType": "Claude Max", "apiProvider": "firstParty"}}

    async def query(self, message):
        self.message = message if isinstance(message, str) else [row async for row in message]
        record("main" if self.main else "replay", message=self.message)

    async def receive_response(self):
        if self.message == "busy":
            yield Stream(event={"type": "content_block_start", "content_block": {"type": "text"}})
            await self.go.wait()
        answer = "main answer" if self.main else "snapshot answer"
        yield Stream(event={"delta": {"type": "text_delta", "text": answer}})
        yield Assistant(content=[Text(text=answer)])
        yield Done()

    async def write(self, line):
        frame = json.loads(line)
        key = frame["request_id"]
        if frame["type"] == "control_cancel_request":
            record("cancel", key=key)
            return
        assert frame["type"] == "control_request"
        req = frame["request"]
        if req["subtype"] == "get_session_cost":
            result = {"text": f"opus: 1k input, 12 output, {self.reads}k cache read, 1k cache write ($0)"}
            if self.message == "unmetered":
                result = {"text": "unknown format"}
        else:
            assert req["subtype"] == "side_question" and set(req) == {"subtype", "question"}
            text = req["question"]
            record("side", question=text, key=key)
            if text.endswith("hold"):
                return
            if text.endswith("release"):
                self.go.set()
            if self.message != "miss":
                self.reads += 10
            result = {"response": "Run the tests" if "Predict the person" in text else "native answer",
                      "synthetic": text.endswith("synthetic"), "unfinished": text.endswith("partial")}
        self._query.pending_control_results[key] = {"response": result}
        self._query.pending_control_responses[key].set()


if __name__ == "__main__":
    sys.modules["claude_agent_sdk"] = NS(
        ClaudeAgentOptions=NS, ClaudeSDKClient=Client, types=NS(StreamEvent=Stream), AssistantMessage=Assistant,
        TextBlock=Text, ToolUseBlock=type("Tool", (), {}), ResultMessage=Done, CLIConnectionError=ConnectionError,
        HookMatcher=NS, SdkMcpTool=lambda name, *a: NS(name=name), create_sdk_mcp_server=lambda **kw: NS(**kw))
    worker.shutil.which = lambda name: "offline"
    worker.check_version = lambda _: None
    asyncio.run(worker.main())
