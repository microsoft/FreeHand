"""Validate editable history before adopting it, without rewriting native provider data."""
from __future__ import annotations

import json
from typing import Any

try:
    from .compaction import calls_and_results
    from .providers import ANTHROPIC, CHAT, COPILOT, RESPONSES
except ImportError:  # container mode
    from compaction import calls_and_results
    from providers import ANTHROPIC, CHAT, COPILOT, RESPONSES


_CHAT_ROLES = ("user", "assistant", "system", "developer", "tool")
_ROLES = {CHAT: _CHAT_ROLES, COPILOT: _CHAT_ROLES, ANTHROPIC: ("user", "assistant", "system"),
          RESPONSES: ("user", "assistant", "system", "developer")}
_BLOCK_TYPES = ("tool_use", "tool_result", "text", "image", "input_text", "output_text", "input_image", "image_url")


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key {key!r}")
        obj[key] = value
    return obj


def load(raw: bytes, provider: str, *, tail: list[dict[str, Any]] | None = None,
         allow_unfinished: bool = False) -> list[dict[str, Any]]:
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys)
    items = data.get("items") if isinstance(data, dict) else data
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise ValueError('expected {"items": [ {...}, ... ]}')
    # Python's decoder also accepts lone surrogates and non-finite numbers. Neither can safely round-trip.
    json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
    validate(items + tail if tail else items, provider, allow_unfinished=allow_unfinished)
    return items


def _nonempty(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _function(value: Any) -> None:
    if not isinstance(value, dict) or not _nonempty(value.get("name")):
        raise ValueError("tool call needs a non-empty name")
    # A tool can have returned an error for malformed arguments. Its history is still valid.
    if not isinstance(value.get("arguments"), str):
        raise ValueError("tool call arguments must be a string")


def _content(content: Any, provider: str, role: str) -> None:
    if isinstance(content, str):
        return
    if not isinstance(content, list):
        raise ValueError(f"{role} content must be a string or a list of blocks")
    for i, block in enumerate(content):
        if not isinstance(block, dict) or not _nonempty(block.get("type")):
            raise ValueError(f"content[{i}] needs a block type")
        kind = block["type"]
        if kind in ("function_call", "function_call_output"):
            raise ValueError(f"content[{i}]: {kind} must be a separate Responses item")
        if provider == RESPONSES and kind == "input_image":
            if not _nonempty(block.get("image_url")) and not _nonempty(block.get("file_id")):
                raise ValueError(f"content[{i}] needs an image URL or file ID")
        if kind in ("input_text", "output_text", "text") and not isinstance(block.get("text"), str):
            raise ValueError(f"content[{i}].text must be a string")
        if kind == "image" and "source" in block and not isinstance(block["source"], dict):
            raise ValueError(f"content[{i}].source must be an image source object")
        if kind == "tool_use":
            if provider != ANTHROPIC or role != "assistant":
                raise ValueError("tool_use belongs in an Anthropic assistant message")
            if not _nonempty(block.get("name")) or not isinstance(block.get("input"), dict):
                raise ValueError(f"content[{i}] needs a tool name and an input object")
        if kind == "tool_result":
            if provider != ANTHROPIC or role != "user":
                raise ValueError("tool_result belongs in an Anthropic user message")
            if i and content[i - 1]["type"] != "tool_result":
                raise ValueError("tool results must precede other content")
            _content(block.get("content"), provider, "tool result")


def _item(item: dict[str, Any], provider: str) -> None:
    kind, role = item.get("type"), item.get("role")
    chat = provider in (CHAT, COPILOT)
    calls = item.get("tool_calls")
    if calls is not None:
        if not chat or role != "assistant" or not isinstance(calls, list):
            raise ValueError("tool_calls must be a list in a Chat assistant message")
        for call in calls:
            if not isinstance(call, dict) or call.get("type") != "function":
                raise ValueError("expected a function in tool_calls")
            _function(call.get("function"))
    if "tool_call_id" in item and role != "tool":
        raise ValueError("tool_call_id belongs in a Chat tool message")
    if kind in ("function_call", "function_call_output"):
        if provider != RESPONSES or role is not None or "content" in item:
            raise ValueError(f"{kind} must be a separate Responses item without role or content")
        if kind == "function_call":
            _function(item)
        else:
            _content(item.get("output"), provider, "tool result")
        return
    if kind not in (None, "message"):
        if kind in _BLOCK_TYPES:
            raise ValueError(f"{kind} belongs inside message content")
        # Keep native Responses output items such as encrypted reasoning intact.
        if provider != RESPONSES or role is not None or not _nonempty(kind):
            raise ValueError(f"invalid item type for {provider}")
        if item.get("content") is not None:
            _content(item["content"], provider, kind)
        return
    if role not in _ROLES[provider]:
        raise ValueError(f"invalid or missing message role for {provider}")
    if chat and role == "assistant" and item.get("content") is None:
        return
    _content(item.get("content"), provider, role)


def validate(items: list[dict[str, Any]], provider: str, *, allow_unfinished: bool = False) -> None:
    pending: dict[str, int] = {}
    for index, item in enumerate(items):
        try:
            _item(item, provider)
        except ValueError as exc:
            raise ValueError(f"items[{index}]: {exc}") from exc
        calls, results = calls_and_results(item)
        if pending and provider != RESPONSES and not results:
            raise ValueError(f"items[{index}]: expected results immediately after tool calls")
        for call_id in results:
            if not _nonempty(call_id):
                raise ValueError(f"items[{index}]: tool result needs a non-empty call ID")
            if call_id not in pending:
                raise ValueError(f"items[{index}]: tool result {call_id!r} has no matching earlier call")
            del pending[call_id]
        if provider == ANTHROPIC and results and pending and len(results) != len(item["content"]):
            raise ValueError(f"items[{index}]: text cannot separate parallel tool results")
        for call_id in calls:
            if not _nonempty(call_id):
                raise ValueError(f"items[{index}]: tool call needs a non-empty ID")
            if call_id in pending:
                raise ValueError(f"items[{index}]: duplicate tool call {call_id!r}")
            pending[call_id] = index
    if pending and not allow_unfinished:
        call_id, index = next(iter(pending.items()))
        raise ValueError(f"items[{index}]: tool call {call_id!r} has no result")
