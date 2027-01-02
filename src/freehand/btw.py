# not Bend: Freehand provider adapters and streaming I/O; claude_side_policy controls native and replay admission.
"""One read-only side answer, via a native control message or a disposable continuation."""
from __future__ import annotations

import copy
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable

from freehand import claude_side_policy as side_policy, promptcache
from freehand.runtime import auth, claude, imagefiles, providers
from freehand.runtime.agent import NETWORK_ERRORS, Agent, ModelError, _connection_problem
from freehand.runtime.compaction import SummaryRequest

TIMEOUT = 120
PROMPT = ("This is a separate, read-only side question. Answer briefly in the question's language, using the "
          "conversation above. Do not continue the task. Tools are unavailable: do not call any, answer in text.\n\n")
UNSUPPORTED = "This connection does not support side questions."
TIMED_OUT = "Stopped after 2 minutes. The answer may be incomplete."
CUT_OFF = "The answer was cut off before it finished."
TOOL_CALL = "The model tried to use a tool instead of answering. Try rephrasing the question."
EMPTY = "No answer was returned."
# What would bring tools back, replace the conversation or force a format. Everything else the person set stays:
# a gateway's routing and data-collection limits matter more here than anywhere, as the whole context is sent.
NOT_SENT = ("tools", "tool_choice", "parallel_tool_calls", "functions", "function_call", "messages", "input", "system",
            "instructions", "response_format", "text")

# Keep the tool schemas in the prefix, but disable selection on the wire where that keeps the prompt cache. Even if a
# service ignores that instruction, the only operation below is _send_once: no agent loop, tool dispatcher, hooks or
# main-session writes.
class _Responses(providers.Responses):
    def body(self, agent: Any, plan: bool) -> dict[str, Any]:
        return {**super().body(agent, plan), "tool_choice": "none"}


# Anthropic drops the cached messages when tool_choice changes, which would bill a long conversation again in full.
# So Claude is first asked with the main turn's tool_choice, and with tools off only if it calls one all the same.
class _Anthropic(providers.Anthropic):
    def params(self, agent: Any) -> dict[str, Any]:
        params = super().params(agent)
        return {**params, "tool_choice": {"type": "none"}} if agent.cfg["request_extra"].get("tool_choice") else params


class _ClaudeSide(providers.ClaudeAgent):
    """Only a disposable replay owns a bridge. Native answers borrow one control operation, never the main queue."""

    def __init__(self, snapshot: Question, automatic: bool):
        super().__init__()
        self.live = snapshot.live
        self.source = self.sdk_body(snapshot)
        self.automatic = automatic
        self.pending_note = snapshot.pending_note

    def send(self, agent: Any, token: str | None, kind: str) -> dict[str, Any]:
        if not claude.valid(agent.cfg):
            raise providers.HTTPStatusError(400, claude.CONFIG_ERROR)
        result = None
        if self.live is not None:
            # CachedOnly compares the original session frame before any automatic request reaches Claude Code.
            if self.automatic:
                agent.sending(self.source, "items")
            body, question = self.source, agent.items[-1]["content"]
            items = body["items"]
            note = self.pending_note
            if side_policy.detach(note is not None, bool(items) and items[-1] == self.note(note or "")):
                body = {**body, "items": items[:-1]}
                question = f"{note}\n\n{question}"
            result = self.live(claude.context_key(body), question, self.automatic, agent._check_cancel)
        if side_policy.replay(self.automatic, result is None, agent._cancel.is_set()):
            return super().send(agent, token, kind)
        agent._check_cancel()
        if result is None:
            raise promptcache.Cold("no matching live Claude Code session")
        if result.get("failed"):
            raise providers.HTTPStatusError(502, "Claude Code could not answer the side question.")
        text = result.get("response")
        synthetic = result.get("synthetic") is not False
        if synthetic or not isinstance(text, str):
            text = ""
        complete = side_policy.usable(bool(text.strip()), synthetic, result.get("unfinished") is not False)
        if text:
            agent._on_stream("response.output_text.delta", {"delta": text})
        return {"output": {"role": "assistant", "content": text}, "status": "completed" if complete else "incomplete",
                "usage": {"input_tokens_details": {"cached_tokens": result.get("cached_tokens")}}}


HTTP_PROVIDERS = {providers.RESPONSES: _Responses, providers.CHAT: providers.Chat, providers.ANTHROPIC: _Anthropic}
PROVIDERS = {**HTTP_PROVIDERS, providers.CLAUDE_AGENT: _ClaudeSide}


class Question:
    """answer() returns the text to show; *note* then says why it is missing or incomplete."""

    def __init__(self, parent: Agent, text: str, earlier: list[tuple[str, str]] | None = None):
        self.cfg = dict(parent.cfg)
        if self.cfg.get("provider") == providers.CLAUDE_AGENT:
            self.live = getattr(getattr(parent.provider, "bridge", None), "side_question", None)
            self.pending_note = getattr(parent.provider, "pending_note", None)
        self.text, self.prompt, self.h = text, parent.prompt, parent.h
        if earlier:
            before = "\n\n".join(f"Question: {q}\nAnswer: {a}" for q, a in earlier)
            self.text = (f"Earlier side questions, for reference:\n\n{before}\n\n"
                         f"The side question to answer now:\n{text}")
        self.session_id = parent.meta["session_id"]
        self.tools = parent.tools
        self.request_ends = list(parent.request_ends)
        # Keep the effective context, including compactions and edits, not a reconstruction from the journal.
        self.items = copy.deepcopy(parent.items[:])
        self.stopped = threading.Event()
        self.expired = False
        self.agent: Agent | None = None
        self.note = ""

    def expire(self) -> None:
        self.expired = True
        self.cancel()

    def cancel(self) -> None:
        self.stopped.set()
        agent = self.agent
        if agent:
            agent.cancel()

    def extra(self) -> dict[str, Any]:
        """The person's own request fields, and no tools (see PROVIDERS for Claude, also behind a gateway)."""
        extra = {k: v for k, v in (self.cfg.get("request_extra") or {}).items() if k not in NOT_SENT}
        return extra if "claude" in str(self.cfg.get("model")).lower() else {**extra, "tool_choice": "none"}

    def prepare(self, agent: Agent, instruction: str, *, automatic: bool = False) -> SummaryRequest:
        """Put the conversation's own request on a disposable agent, never on the live one, with *instruction* and the
        question after it."""
        provider = self.cfg.get("provider") or providers.RESPONSES
        agent.cfg.update(self.cfg)
        if provider == providers.CLAUDE_AGENT:
            agent.cfg.update(workdir=str(agent.h.parent), stream=True, stream_idle_timeout_ms=TIMEOUT * 1000)
            agent.provider = _ClaudeSide(self, automatic)
        else:
            agent.cfg.update(workdir=str(agent.h.parent), stream=True, stream_idle_timeout_ms=TIMEOUT * 1000,
                             request_extra=self.extra())
            if agent.cfg.get("reasoning_effort") == "persistent":  # no autonomous clock on a side question
                agent.cfg["reasoning_effort"] = "low"
            agent.provider = PROVIDERS[provider]()
        agent.meta["session_id"] = self.session_id
        request = agent._summary_request = SummaryRequest(agent)
        request.prompt = self.prompt
        request.request_ends = self.request_ends
        if provider == providers.CLAUDE_AGENT:
            # The SDK's MCP server is built from this list. Leave it empty even if the main model has tools.
            request.items = agent.provider.source["items"][:]
        else:
            request.tools = self.tools
            request.items = imagefiles.outgoing(self, provider)
        agent.provider.pair_calls(request.items, "[still pending in the main conversation]")
        request.items.append(agent.provider.user([{"type": "input_text", "text": instruction + self.text}]))
        return request

    def answer(self, delta: Callable[[str], None] | None = None) -> str:
        provider = self.cfg.get("provider") or providers.RESPONSES
        if provider not in PROVIDERS:
            self.note = UNSUPPORTED
            return ""
        shown: list[str] = []

        def stream(kind: str, data: dict[str, Any]) -> None:
            if kind == "response.output_text.delta" and not self.stopped.is_set():
                shown.append(data.get("delta") or "")
                if delta:
                    delta(shown[-1])

        timer = threading.Timer(TIMEOUT, self.expire)
        timer.daemon = True
        timer.start()
        reply, agent = "", None
        try:
            with tempfile.TemporaryDirectory(prefix="freehand-btw-") as td:
                agent = self.agent = Agent(Path(td) / "request")  # its sibling trace is temporary too
                agent.log_to_stderr = False
                request = self.prepare(agent, PROMPT)
                agent.stream_listener = stream
                if not self.stopped.is_set():
                    token, kind = agent.credentials()
                    agent.meta["auth"] = kind
                    agent._check_cancel()
                    response = agent._send_once(token, kind)
                    _, calls, reply = agent.provider.digest(response, False)
                    if calls and provider in HTTP_PROVIDERS and "tool_choice" not in request.cfg["request_extra"]:
                        # What came before the call announced it ("Let me check…"); it was not the answer.
                        shown.clear()
                        request.cfg["request_extra"] = {**request.cfg["request_extra"], "tool_choice": "none"}
                        agent._check_cancel()
                        response = agent._send_once(token, kind)
                        _, calls, reply = agent.provider.digest(response, False)
                    if response.get("status") != "completed":
                        self.note = CUT_OFF
                    elif not reply.strip():
                        self.note = TOOL_CALL if calls else EMPTY
        except providers.HTTPStatusError as exc:
            # The same words, and the same care with the service's own message, as a failed main turn.
            self.note = agent.failure_text(ModelError(exc.status, exc.body)) if agent else EMPTY
        except providers.StreamFailure as exc:
            self.note = agent.failure_text(ModelError(200, exc.body)) if agent else EMPTY
        except auth.AuthError as exc:
            self.note = str(exc)
        except (providers.StreamInterrupted, *NETWORK_ERRORS) as exc:
            self.note = CUT_OFF if shown or not agent else agent.failure_text(ModelError(0, _connection_problem(exc)))
        except Exception as exc:  # noqa: BLE001 -- the connection, or a fault of ours: never its internals
            self.note = CUT_OFF if shown else f"The side question failed ({type(exc).__name__})."
        finally:
            timer.cancel()
            if agent and isinstance(agent.provider, _ClaudeSide):
                agent.provider.close()
            self.agent = None
        if self.stopped.is_set():
            self.note = TIMED_OUT if self.expired else CUT_OFF
        return (reply or "".join(shown)).strip()
