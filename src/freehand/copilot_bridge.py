"""One-turn adapter for the official Copilot SDK, isolated from the Python 3.9 agent runtime.

No tools execute here. Each request imports Freehand's current transcript into a fresh SDK session; the SDK's
pending tool calls are returned to Freehand, then the disposable session is aborted and deleted.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
from typing import Any, Callable

from freehand.runtime import auth
from freehand.runtime.copilot import (
    CopilotError, FUSION_EFFORTS, FUSION_MODEL, FUSION_NAME, INSTALL, resolve_model, storage,
)


def history(items: list[dict]) -> list[dict]:
    events = []
    for index, item in enumerate(items):
        role, content = item.get("role"), item.get("content") or ""
        attachments = []
        if isinstance(content, list):
            text = []
            for part in content:
                if part.get("type") == "text":
                    text.append(part.get("text", ""))
                elif part.get("type") == "image_url":
                    url = (part.get("image_url") or {}).get("url", "")
                    if not url.startswith("data:") or ";base64," not in url:
                        raise CopilotError("Copilot image inputs must be inline data URLs, not remote URLs or paths.")
                    head, data = url.split(";base64,", 1)
                    attachments.append({"type": "blob", "mimeType": head[5:], "data": data,
                                        "displayName": "image"})
                else:
                    raise CopilotError("Unsupported Copilot message content; use text or inline images.")
            content = "".join(text)
        if role == "user":
            events.append({"type": "user.message", "data": {"content": content, "attachments": attachments}})
        elif role == "assistant":
            calls = [{"toolCallId": c["id"], "name": c["function"]["name"],
                      "arguments": json.loads(c["function"].get("arguments") or "{}")}
                     for c in item.get("tool_calls") or []]
            events.append({"type": "assistant.message", "data": {"messageId": f"freehand-{index}",
                           "content": content, "toolRequests": calls}})
            events.extend({"type": "tool.execution_start", "data": {"toolCallId": c["toolCallId"],
                           "toolName": c["name"], "arguments": c["arguments"]}} for c in calls)
        elif role == "tool":
            events.append({"type": "tool.execution_complete", "data": {"toolCallId": item["tool_call_id"],
                           "success": True, "result": {"content": content}}})
        else:
            raise CopilotError("Unsupported Copilot transcript role; expected user, assistant or tool.")
    return events


def check_policy(snapshot: Any) -> None:
    data = snapshot if isinstance(snapshot, dict) else snapshot.to_dict() if snapshot is not None else None
    if (not data or data.get("failClosed", True) or data.get("managedKeys")
            or data.get("bypassPermissionsDisabled") or data.get("policyHelperFailure")
            or data.get("sandboxEnabledByUndeterminedPolicy")):
        raise CopilotError("This Copilot connection has managed settings or unresolved policy. "
                           "Freehand's external tool loop cannot enforce those controls; use an approved "
                           "Copilot client instead.", 403)


def _usage(data: dict, cached_key: str = "cacheReadTokens") -> dict:
    return {"input_tokens": data.get("inputTokens") or 0,
            "output_tokens": data.get("outputTokens") or 0,
            "input_tokens_details": {"cached_tokens": data.get(cached_key) or 0,
                                     "cache_write_tokens": data.get("cacheWriteTokens") or 0}}


def _chunks_complete(messages: list[dict]) -> bool:
    if not messages:
        return False
    last = messages[-1]
    return (last.get("chunkIndex") or 0) + 1 >= (last.get("chunkCount") or 1)


class Turn:
    def __init__(self, emit: Callable[[dict], Any]):
        self.emit = emit
        self.done = asyncio.Event()
        self.messages: list[dict] = []
        self.usage: dict | None = None
        self.error: CopilotError | None = None
        self.finish = ""
        self.refusal = False
        self.reasoning = False
        self.streamed_text = False
        self.started = False
        self.active = False
        self.staged_fusion = False
        self.fusion_done = False
        self.complete = False

    def _reset_output(self) -> None:
        self.messages = []
        self.usage = None
        self.finish = ""
        self.refusal = False

    def event(self, event: Any) -> None:
        event = event if isinstance(event, dict) else event.to_dict()
        kind, data = event.get("type") or "", event.get("data") or {}
        if event.get("agentId") or data.get("agentId"):
            return
        if kind == "session.managed_settings_resolved":
            try:
                check_policy(data)
            except CopilotError as exc:
                self.error = exc
                self.done.set()
        fusion = data.get("fusion")
        in_fusion = isinstance(fusion, dict)
        root_fusion = in_fusion and fusion.get("conversationScope") == "root"
        if ".fusion_" in kind:
            self.started = True
        if (root_fusion or kind in ("assistant.fusion_phase_started", "session.fusion_commit_started")
                or (kind == "session.fusion_resolved" and data.get("pattern") not in (None, "single"))):
            self.staged_fusion = True
        if in_fusion and not root_fusion:
            return
        if kind == "assistant.turn_start":
            self.started = True
            self.active = True
            if self.staged_fusion and not self.complete:
                self._reset_output()
            return
        if kind == "assistant.fusion_phase_started":
            if data.get("conversationScope") == "root" and not self.complete:
                self._reset_output()
            return
        if kind == "assistant.message_delta" and self.active and not in_fusion:
            delta = data.get("deltaContent", "")
            if delta:
                self.streamed_text = True
            self.emit({"event": "response.output_text.delta", "data": {"delta": delta}})
        elif kind == "assistant.reasoning_delta" and self.active and not in_fusion:
            if not self.reasoning:
                self.emit({"event": "response.reasoning_summary_part.added", "data": {}})
                self.reasoning = True
            self.emit({"event": "response.reasoning_summary_text.delta",
                       "data": {"delta": data.get("deltaContent", "")}})
        elif kind == "assistant.message" and (self.active or root_fusion) and not self.complete:
            self.messages.append(data)
        elif kind == "assistant.usage" and (self.active or root_fusion) and not self.complete:
            if not self.fusion_done:
                self.usage = _usage(data)
            self.finish = data.get("finishReason") or ""
            self.refusal = bool(data.get("contentFilterTriggered")) or self.finish == "content_filter"
        elif kind == "session.fusion_completed" and data.get("outcome") not in ("failed", "cancelled"):
            self.fusion_done = True
            self.usage = _usage(data, "cachedTokens")
            if self.refusal and not self.messages:
                self.done.set()
        elif (kind == "external_tool.requested" and (self.active or self.staged_fusion) and not self.complete
              and any(m.get("toolRequests") for m in self.messages)
              and _chunks_complete(self.messages)):
            self.usage = self.usage or {}
            self.complete = True
            self.done.set()
        elif kind == "session.error":
            # The deliberate one-turn SDK limit is the handoff to Freehand, not a failed model response.
            if data.get("errorType") == "max_tool_turns" and self.complete:
                return
            status = data.get("statusCode") or 400
            # Service exceptions can contain headers, URLs or tokens. Only a fixed explanation crosses the pipe.
            self.error = CopilotError("Copilot could not complete the request. Check the selected model, "
                                      "subscription, organization policies and network.", status)
            self.done.set()
        elif kind == "session.idle" and self.started:
            self.done.set()
        if (not self.complete and (not self.staged_fusion or self.fusion_done)
                and self.messages and self.usage is not None and _chunks_complete(self.messages)):
            self.complete = True
            self.done.set()

    def result(self, model: str) -> dict:
        if self.error:
            raise self.error
        if self.refusal:
            return {"output": {}, "usage": self.usage or {}, "status": "completed", "model": model,
                    "refusal": {"type": "content_filter"}}
        if not self.messages:
            raise CopilotError("Copilot ended the request without an assistant response.")
        calls, seen = [], set()
        for message in self.messages:
            for call in message.get("toolRequests") or []:
                if call["toolCallId"] not in seen:
                    seen.add(call["toolCallId"])
                    calls.append({"id": call["toolCallId"], "type": "function", "function": {
                        "name": call["name"], "arguments": json.dumps(call.get("arguments") or {})}})
        output = {"role": "assistant", "content": "".join(m.get("content") or "" for m in self.messages)}
        if calls:
            output["tool_calls"] = calls
        if self.reasoning:
            self.emit({"event": "response.reasoning_summary_part.done", "data": {}})
        if output["content"] and not self.streamed_text:
            self.emit({"event": "response.output_text.delta", "data": {"delta": output["content"]}})
        self.emit({"event": "response.output_item.done", "data": {}})
        self.emit({"event": "response.completed", "data": {}})
        return {"output": output, "usage": self.usage or {}, "model": model,
                "status": "incomplete" if self.finish in ("length", "max_tokens") else "completed",
                "incomplete_details": {"reason": "max_output_tokens"} if self.finish in ("length", "max_tokens")
                else None}


async def list_models(client: Any, sdk: Any) -> list[dict[str, Any]]:
    await client.start()
    catalog = await client.rpc.models.list(sdk.ModelsListRequest())
    efforts: list[str] = []
    for tier in (catalog.auto.tiers if catalog.auto is not None else ()):
        tier_status = getattr(tier, "status", None)
        if (tier.fusion_tier in FUSION_EFFORTS and tier.fusion_tier not in efforts
                and tier_status is not None and tier_status.enabled and tier_status.picker_visible is not False):
            efforts.append(tier.fusion_tier)
    if not efforts:
        return [{"slug": model.id, "name": model.name} for model in catalog.models]
    fusion = {"slug": FUSION_MODEL, "name": FUSION_NAME, "efforts": efforts}
    models: list[dict[str, Any]] = []
    placed = False
    for model in catalog.models:
        if model.id in ("auto", FUSION_MODEL):
            if not placed:
                models.append(fusion)
                placed = True
            continue
        models.append({"slug": model.id, "name": model.name})
    if not placed:
        models.insert(0, fusion)
    return models


def options() -> dict:
    # Disable all ambient instruction/tool discovery: the existing Freehand prompt and tool schemas are authoritative.
    return {"enable_config_discovery": False, "instructions": {"skip_custom_instructions": True},
            "hooks": {"enable_repository_hooks": False, "enable_host_hooks": False},
            "state": {"infinite_sessions": {"enabled": False}, "memory": {"enabled": False},
                      "enable_cross_session_store": False, "skip_embedding_retrieval": True},
            "skills": {"enabled": False}, "execution": {"max_tool_turns": 1,
            "autopilot": {"continuation_enabled": False, "max_continues": 0}},
            "github": {"fetch_managed_settings": True}, "events": {"streaming": True}}


async def call(client: Any, sdk: Any, request: dict, emit: Callable[[dict], Any]) -> dict:
    from copilot.tools import Tool
    turn = Turn(emit)
    model_id, fusion_tier = resolve_model(request["model"], request.get("effort"))
    auto_route = model_id == "auto"
    params = options()
    if auto_route:
        params["execution"].pop("max_tool_turns", None)
    params.update(model=model_id, system_message={"mode": "replace", "content": request["prompt"]},
                  tools={"definitions": [Tool(name=t["name"], description=t["description"],
                         parameters=t["parameters"], handler=None, skip_permission=True,
                         defer="never", overrides_built_in_tool=True)
                         for t in request["tools"]],
                         "available_tools": [f"custom:{t['name']}" for t in request["tools"]]})
    if fusion_tier is not None:
        params.setdefault("github", {}).setdefault("capi", {})["fusion_tier"] = fusion_tier
    if request.get("effort") and not auto_route:
        model = next((m for m in await client.list_models() if m.id == model_id), None)
        supports = model.capabilities.supports if model is not None else None
        if supports is not None and supports.reasoning_effort:
            params.setdefault("inference", {})["reasoning_effort"] = request["effort"]
    session = await client.create_session(**params)
    unsubscribe = session.on(turn.event)
    try:
        check_policy(await session.rpc.managed_settings.get())
        imported = sdk.SessionHistoryImportConversationRequest.from_dict({"events": history(request["items"])})
        await session.rpc.history.import_conversation(imported)
        send_req = (sdk.SendMessagesRequest(messages=[]) if auto_route
                    else sdk.SendMessagesRequest(messages=[], max_tool_turns=1))
        await session.rpc.send_messages(send_req)
        await turn.done.wait()
        check_policy(await session.rpc.managed_settings.get())
        return turn.result(request["model"])
    finally:
        unsubscribe()
        # A declaration-only tool has no handler. Abort it rather than submitting a made-up tool result.
        with contextlib.suppress(Exception):
            await asyncio.wait_for(session.abort(), 5)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(client.delete_session(session.session_id), 5)


async def status(client: Any) -> dict:
    info = await client.get_auth_status()
    return {"authenticated": info.is_authenticated, "login": info.login or ""}


def storage_decision(request: dict) -> bool:
    # Only an explicit true is consent to a credential file; anything else leaves the sign-in unsaved.
    return request.get("allow_plaintext") is True


async def login(client: Any, sdk: Any, internal: Any, emit: Callable[[dict], Any],
                allow_plaintext: bool = False) -> dict:
    # mode="empty" turns the runtime's keychain off, so a device login always ends by asking whether the sign-in may
    # be kept in a file. The session-scoped login API has no field for that answer; this server-scoped one does.
    # *internal* is its entry point, which the SDK does not export: the pinned version is checked by a test.
    api = internal(await client._started_client()).account.device_code_login
    flow, answered = None, False
    try:
        flow = await api._begin(sdk.AccountDeviceCodeLoginBeginRequest(host="https://github.com"))
        step = flow.step
        while True:
            data = step.to_dict()
            kind, outcome = data.get("kind"), (data.get("result") or {}).get("status")
            if kind == "completed" and outcome == "completed":
                flow = None                     # the runtime has closed it; cancelling now is a failed request
                return await status(client)
            decision = None
            if outcome == "needs-plaintext-consent":
                if not allow_plaintext or answered:
                    raise CopilotError(
                        "GitHub authorized the sign-in, but it was not saved. Freehand runs the Copilot runtime with "
                        f"its system keychain turned off, so the sign-in can only be kept in a file under {storage()}"
                        ", and that needs your agreement. Run `freehand login copilot` and agree, or use a supported "
                        "environment token; see docs/copilot.md.")
                decision = answered = True
            elif kind == "device-code":
                if str(data.get("verificationUri") or "").rstrip("/") != "https://github.com/login/device":
                    raise CopilotError("Copilot returned an unexpected GitHub verification address.")
                emit({"login": {"url": data["verificationUri"], "code": data["userCode"]}})
            elif kind != "awaiting":
                if kind == "error":
                    raise CopilotError("GitHub authorization failed or expired. Run `freehand login copilot` again.")
                if outcome == "declined":
                    raise CopilotError("The GitHub sign-in was declined; nothing was saved.")
                if outcome == "needs-account-selection":
                    raise CopilotError("Copilot found several GitHub accounts and Freehand cannot choose between "
                                       "them. Use a supported environment token instead; see docs/copilot.md.")
                raise CopilotError("Copilot sign-in stopped at a step Freehand cannot answer. Use a supported "
                                   "environment token instead; see docs/copilot.md.")
            try:
                step = await api._advance(sdk.AccountDeviceCodeLoginAdvanceRequest(flow_id=flow.flow_id,
                                                                                  allow_plaintext=decision))
            except Exception as exc:
                # The runtime reports an expired code by failing the request, not with an error step. Its text
                # only selects the message here; it is never shown, because it may carry service details.
                if decision is None and "expired" in str(exc).lower():
                    raise CopilotError("The GitHub device code expired before it was authorized. "
                                       "Run `freehand login copilot` again.") from None
                raise
    finally:
        if flow:
            with contextlib.suppress(Exception):
                await api._cancel(sdk.AccountDeviceCodeLoginRequest(flow_id=flow.flow_id))


async def serve(emit: Callable[[dict], Any]) -> None:
    try:
        from copilot import CopilotClient, RuntimeConnection
        import copilot.rpc as sdk
        from copilot._generated.rpc import _InternalServerRpc
    except (ImportError, SyntaxError):
        emit({"error": INSTALL})
        return
    client = CopilotClient(mode="empty", runtime=RuntimeConnection.for_inprocess(
        base_directory=str(auth.home() / "copilot-sdk")))
    try:
        while line := await asyncio.to_thread(sys.stdin.readline):
            try:
                request = json.loads(line)
                operation = request["operation"]
                if operation == "login":
                    result = await login(client, sdk, _InternalServerRpc, emit, storage_decision(request))
                elif operation == "logout":
                    await client.start()
                    await client.rpc.account.logout_current()
                    result = await status(client)
                elif operation == "status":
                    result = await status(client)
                else:
                    info = await status(client)
                    if not info["authenticated"]:
                        raise CopilotError("Not signed in with GitHub Copilot. Run `freehand login copilot`.", 401)
                    if operation == "models":
                        result = {"status": info, "models": await list_models(client, sdk)}
                    elif operation == "call":
                        result = await call(client, sdk, request, emit)
                    else:
                        raise CopilotError("Unknown Copilot adapter operation.")
                emit({"result": result})
            except CopilotError as exc:
                emit({"error": str(exc), "status": exc.status})
            except Exception:
                emit({"error": "The Copilot SDK could not complete this operation. Check its runtime installation, "
                      "sign-in, model access and network; see docs/copilot.md.", "status": 400})
    finally:
        await client.stop()


def main() -> None:
    output = sys.stdout
    # SDK diagnostics must not share the protocol stream, and may contain service-provided sensitive details.
    with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink):
        def emit(message: dict) -> None:
            output.write(json.dumps(message) + "\n")
            output.flush()
        asyncio.run(serve(emit))


if __name__ == "__main__":
    main()
