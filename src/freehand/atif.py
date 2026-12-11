"""Export native Freehand artifacts as Agent Trajectory Interchange Format."""
from __future__ import annotations

import json
import os
import re
import tempfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from freehand.runtime import calltrace, compaction
from freehand.runtime.agent import truncate_middle


class ExportError(ValueError):
    """The source does not contain enough readable evidence to create a trajectory."""


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None


def _journal(path: Path) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    records: list[dict[str, Any]] = []
    gaps: list[dict[str, str]] = []
    try:
        with path.open("rb") as stream:
            for line_no, line in enumerate(stream, 1):
                try:
                    value = json.loads(line.decode("utf-8"))
                except (UnicodeError, ValueError):
                    gaps.append({"code": "journal_truncated", "message": f"Invalid journal record at line {line_no}."})
                    continue
                if isinstance(value, dict):
                    records.append(value)
                else:
                    gaps.append({"code": "journal_invalid_record",
                                 "message": f"Invalid journal record at line {line_no}."})
    except FileNotFoundError:
        gaps.append({"code": "missing_journal", "message": "The native event journal is missing."})
    except OSError:
        gaps.append({"code": "unreadable_journal", "message": "The native event journal could not be read."})
    return records, gaps


def _timestamp(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError):
        return None


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(_text(part) for part in value)
    if not isinstance(value, dict):
        return ""
    kind = value.get("type")
    if kind in ("image", "input_image", "image_url", "audio", "input_audio", "output_audio",
                "audio_url", "video", "file"):
        return ""
    if kind in ("text", "input_text", "output_text", "refusal", "summary_text"):
        text = value.get("text", value.get("refusal"))
        return text if isinstance(text, str) else ""
    return _text(value.get("content"))


def _usage_metrics(usage: Any, raw_responses: bool = False) -> tuple[dict[str, int], dict[str, bool]]:
    if not isinstance(usage, dict):
        return {}, {}
    details = usage.get("input_tokens_details")
    details = details if isinstance(details, dict) else {}
    reported = usage.get("_reported")
    if isinstance(reported, dict):
        known = {key: reported.get(key) is True for key in ("input_tokens", "output_tokens", "cached_tokens")}
    else:
        # Older normalized records replaced omitted counts with zero. Positive values prove presence; zeroes do not.
        known = {
            "input_tokens": type(usage.get("input_tokens")) is int and usage["input_tokens"] > 0,
            "output_tokens": type(usage.get("output_tokens")) is int and usage["output_tokens"] > 0,
            "cached_tokens": type(details.get("cached_tokens")) is int and details["cached_tokens"] > 0,
        }
        # Responses records retain the provider's raw field-presence distinction.
        if raw_responses:
            known["input_tokens"] = "input_tokens" in usage
            known["output_tokens"] = "output_tokens" in usage
            known["cached_tokens"] = "cached_tokens" in details
    values = {
        "prompt_tokens": usage.get("input_tokens"),
        "completion_tokens": usage.get("output_tokens"),
        "cached_tokens": details.get("cached_tokens"),
    }
    metrics: dict[str, int] = {}
    for key, value in values.items():
        field = {"prompt_tokens": "input_tokens", "completion_tokens": "output_tokens",
                 "cached_tokens": "cached_tokens"}[key]
        if known.get(field) and type(value) is int and value >= 0:
            metrics[key] = value
        elif known.get(field):
            known[field] = False
    if "cached_tokens" in metrics and "prompt_tokens" in metrics:
        if metrics["cached_tokens"] > metrics["prompt_tokens"]:
            del metrics["cached_tokens"]
            known["cached_tokens"] = False
    return metrics, known


def _tool_calls(output: Any, request: int, diagnostics: list[dict[str, Any]]) -> list[dict[str, Any]]:
    raw_calls: list[dict[str, Any]] = []
    if isinstance(output, list):
        raw_calls.extend(item for item in output if isinstance(item, dict) and item.get("type") == "function_call")
        raw_calls.extend(item for item in output if isinstance(item, dict) and item.get("type") == "tool_use")
    elif isinstance(output, dict):
        if isinstance(output.get("tool_calls"), list):
            raw_calls.extend(call for call in output["tool_calls"] if isinstance(call, dict))
        if output.get("type") == "tool_use":
            raw_calls.append(output)
    calls: list[dict[str, Any]] = []
    for index, call in enumerate(raw_calls, 1):
        function = call.get("function") if isinstance(call.get("function"), dict) else {}
        name = call.get("name") or function.get("name")
        raw_id = call.get("call_id") or call.get("id")
        arguments = call.get("arguments", function.get("arguments", call.get("input")))
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except ValueError:
                arguments = None
        if not isinstance(arguments, dict) or not isinstance(name, str) or not name or not isinstance(raw_id, str):
            diagnostics.append({"code": "invalid_tool_call",
                               "message": "A tool call had no valid object arguments, name, or ID.",
                               "request": request})
            continue
        try:
            json.dumps(arguments, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except ValueError:
            diagnostics.append({"code": "invalid_tool_call", "message": "Tool arguments are not valid UTF-8 JSON.",
                                "request": request})
            continue
        calls.append({"tool_call_id": f"freehand-{request}-{index}-{raw_id}",
                      "function_name": name, "arguments": arguments, "_native_id": raw_id, "_occurrence": index})
    return calls


def _tool_results(body: Any) -> list[tuple[str, str]]:
    results: list[tuple[str, str]] = []

    def visit(value: Any) -> None:
        if isinstance(value, list):
            for item in value:
                visit(item)
        elif isinstance(value, dict):
            kind = value.get("type")
            source_id = value.get("call_id") or value.get("tool_call_id") or value.get("tool_use_id")
            if kind in ("function_call_output", "tool_result") and isinstance(source_id, str):
                results.append((source_id, _text(value.get("output", value.get("content")))))
            if value.get("role") == "tool" and isinstance(value.get("tool_call_id"), str):
                results.append((value["tool_call_id"], _text(value.get("content"))))
            for item in value.values():
                visit(item)

    visit(body)
    return results


def _user_text(item: Any) -> str:
    if not isinstance(item, dict) or item.get("role") != "user":
        return ""
    content = item.get("content")
    if isinstance(content, list) and any(
        isinstance(block, dict) and block.get("type") == "tool_result" for block in content
    ):
        return ""
    text = _text(content)
    return "" if text.startswith(("[harness]", compaction.PREFIX)) else text


def _trace_users(reader: calltrace.Reader, bodies: dict[int, dict[str, Any]], purposes: dict[int, str],
                 journal_users: list[dict[str, Any]], task: str,
                 diagnostics: list[dict[str, Any]]) -> Iterator[tuple[Any, str]]:
    journal_position = 0
    task_pending = bool(task)
    previous: list[str] = []
    edited = None
    last_key = None
    for event in reader.events:
        if event.get("kind") == "edit":
            edited = event.get("after")
        if event.get("kind") != "request" or type(event.get("n")) is not int:
            continue
        n = event["n"]
        body = bodies.get(n)
        if event is not reader.requests.get(n) or purposes.get(n) == "compaction":
            continue
        if body is None:
            previous = event.get("list", previous)
            edited = None
            continue
        key = event["key"]
        hashes = event["list"]
        prefix = edited if isinstance(edited, list) else previous
        start = 0
        for old, new in zip(prefix, hashes):
            if old != new:
                break
            start += 1
        ambiguous = start < len(prefix) or (last_key is not None and key != last_key)
        previous, edited, last_key = hashes, None, key
        for item in body[key][start:]:
            text = _user_text(item)
            if not text:
                continue
            if task_pending:
                task_pending = False
                if text == task:
                    continue
            match = next((index for index in range(journal_position, len(journal_users))
                          if journal_users[index]["text"] == text and not journal_users[index].get("steered")
                          and (_timestamp(journal_users[index].get("ts")) is None
                               or _timestamp(event.get("ts")) is None
                               or journal_users[index]["ts"] <= event["ts"])), None)
            if match is not None:
                journal_position = match + 1
                continue
            if ambiguous:
                diagnostics.append({"code": "ambiguous_user_input", "message": "Could not identify a new user turn.",
                                    "request": n})
            else:
                yield event.get("ts"), text


def _legacy_result(root: Path, event: dict[str, Any], turn: int, occurrence: int,
                   call: dict[str, Any]) -> str | None:
    output = event.get("output")
    filename = f"t{turn:03d}_c{occurrence}.txt"
    command = call["arguments"].get("command")
    parts = re.split(r"[/\\]", output) if isinstance(output, str) else []
    if (event.get("tool") != "bash" or not isinstance(command, str) or ".." in parts
            or parts[-3:] != ["log", "outputs", filename]):
        return None
    directory = root / "log" / "outputs"
    path = directory / filename
    try:
        resolved = directory.resolve()
        if resolved != root.resolve() / "log" / "outputs" or path.resolve() != resolved / filename:
            return None
        if not path.is_file():
            return None
        with path.open("rb") as stream:
            raw = stream.read(4_000_001)
    except (OSError, ValueError, RuntimeError):
        return None
    if len(raw) > 4_000_000:
        return None
    prefix = f"$ {command}\n"
    text = raw.decode("utf-8", errors="replace")
    if not text.startswith(prefix):
        return None
    content = text[len(prefix):]
    if event.get("chars") != len(content):
        return None
    return truncate_middle(content, 40000, None)


def export_trajectory(root: Path, trace_directory: Path | None = None) -> dict[str, Any]:
    root = Path(root)
    if not root.is_dir():
        raise ExportError("The session directory is not readable.")
    trace_path = Path(trace_directory) if trace_directory else calltrace.trace_dir(root)
    reader = calltrace.Reader(trace_path)
    journal, journal_gaps = _journal(root / "log" / "journal.jsonl")
    meta = _read_json(root / ".state" / "meta.json") or {}
    session = _read_json(root / "session.json") or {}
    prompt_path, task_path = root / "prompt.md", root / "task.md"
    prompt = _read_text(prompt_path) or ""
    task = _read_text(task_path) or ""
    bodies = {}
    diagnostics = list(reader.gaps) + journal_gaps
    for n in reader.requests:
        try:
            bodies[n] = reader.body(n)
        except (KeyError, TypeError, ValueError):
            diagnostics.append({"code": "unreconstructed_request",
                                "message": "A model request could not be fully reconstructed.", "request": n})
    model_events = defaultdict(list)
    for event in journal:
        if event.get("kind") == "model_call" and type(event.get("request")) is int:
            model_events[event["request"]].append(event)
    purposes = {n: "compaction" for n, events in model_events.items()
                if all(event.get("purpose") == "compaction" for event in events)}
    for n, body in bodies.items():
        if compaction.SYSTEM in (_text(body.get("instructions")), _text(body.get("system"))) or any(
            isinstance(item, dict) and item.get("role") == "system" and _text(item.get("content")) == compaction.SYSTEM
            for item in body[reader.requests[n]["key"]][:1]
        ):
            purposes[n] = "compaction"
    first_request = next((n for n in reader.requests if purposes.get(n) != "compaction"), None)
    first_body = bodies.get(first_request, {})
    if first_body:
        initial_prompt = _text(first_body.get("instructions") or first_body.get("system") or first_body.get("prompt"))
        if not initial_prompt and isinstance(first_body.get("messages"), list):
            initial_prompt = next((_text(message.get("content")) for message in first_body["messages"]
                                   if isinstance(message, dict) and message.get("role") == "system"), None)
        if initial_prompt:
            prompt = initial_prompt

    if not (root / ".state" / "meta.json").is_file() or not meta:
        diagnostics.append({"code": "missing_metadata", "message": "Native session metadata is missing or unreadable."})
    if prompt_path.exists() and not prompt:
        diagnostics.append({"code": "unreadable_prompt", "message": "The system instruction file could not be read."})
    if task_path.exists() and not task:
        diagnostics.append({"code": "unreadable_task", "message": "The initial task file could not be read."})
    if not (trace_path / "requests.jsonl").is_file():
        diagnostics.append({"code": "missing_trace", "message": "No native model request trace was available."})
    steps: list[tuple[float, int, dict[str, Any]]] = []
    sequence = 0

    def add_step(timestamp: Any, source: str, message: str, **fields: Any) -> None:
        nonlocal sequence
        if (not message and not fields.get("tool_calls") and not fields.get("extra")
                and not fields.get("llm_call_count") and not fields.get("metrics")):
            return
        sequence += 1
        step: dict[str, Any] = {"step_id": 0, "source": source, "message": message}
        step.update(fields)
        time_text = _timestamp(timestamp)
        numeric_time = timestamp if time_text else 0
        if time_text:
            step["timestamp"] = time_text
        steps.append((numeric_time, sequence, step))

    if prompt:
        add_step(None, "system", prompt)
    user_events = [event for event in journal if event.get("kind") == "user" and isinstance(event.get("text"), str)]
    if task:
        add_step(None, "user", task)
    for event in user_events:
        add_step(event.get("ts"), "user", event["text"])
    for timestamp, text in _trace_users(reader, bodies, purposes, user_events, task, diagnostics):
        add_step(timestamp, "user", text)

    trace_requests = set(reader.requests)
    calls_by_request: dict[int, list[tuple[str, dict[str, Any]]]] = {}
    call_identity = {}
    pending_calls: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    request_steps: dict[int, dict[str, Any]] = {}
    accepted_metrics: list[dict[str, int]] = []
    unresolved = bool(journal_gaps or any(gap.get("code") != "missing_blob" for gap in reader.gaps)
                      or model_events.keys() - reader.requests.keys())
    usable_attempt = False
    for n in sorted(model_events.keys() - reader.requests.keys()):
        diagnostics.append({"code": "untraced_model_call", "message": "A journal model call has no traced request.",
                            "request": n})
    for n in sorted(reader.requests):
        request = reader.requests[n]
        responses = reader.responses.get(n, [])
        successful = next((response for response in reversed(responses) if response.get("ok")), None)
        if successful is None:
            usable_attempt |= n in bodies or bool(responses) or "list" in request
            response = responses[-1] if responses else {}
            status = response.get("status")
            diagnostics.append({"code": "unresolved_request",
                                "message": "A model request has no successful recorded response.", "request": n,
                                **({"status": status} if type(status) is int or isinstance(status, str) else {})})
            unresolved = True
            continue
        output = reader.response_output(successful)
        if output is None:
            output = []
            code = "missing_blob" if isinstance(successful.get("output"), list) else "missing_response_output"
            diagnostics.append({"code": code, "message": "A response output could not be reconstructed.",
                                "request": n})
        visible = _text([item for item in output if not isinstance(item, dict) or item.get("role") != "user"]
                        if isinstance(output, list) else output)
        summary = "\n\n".join(event["text"] for event in reader.notes
                              if event.get("kind") == "summary" and event.get("n") == n
                              and isinstance(event.get("text"), str))
        if not summary and isinstance(output, list):
            summary = "\n\n".join(filter(None, (_text(item.get("summary")) for item in output
                                  if isinstance(item, dict) and item.get("type") == "reasoning")))
        calls = _tool_calls(output, n, diagnostics)
        for call in calls:
            native_id = call.pop("_native_id")
            call_identity[n, native_id, call.pop("_occurrence")] = call
            calls_by_request.setdefault(n, []).append((native_id, call))
        body = bodies.get(n, {})
        metrics, _ = _usage_metrics(successful.get("usage"), raw_responses=request.get("key") == "input")
        accepted_metrics.append(metrics)
        if len(responses) > 1:
            unresolved = True
            diagnostics.append({"code": "ambiguous_response", "message": "Multiple outcomes share a request number.",
                                "request": n})
        for field in ("prompt_tokens", "completion_tokens", "cached_tokens"):
            if field not in metrics:
                diagnostics.append({"code": "missing_usage",
                                    "message": f"The provider did not report trustworthy {field} for this call.",
                                    "request": n})
        observed_models = {e["model"] for e in model_events[n] if isinstance(e.get("model"), str)}
        model = successful.get("model") or (next(iter(observed_models)) if len(observed_models) == 1 else None)
        model = model or body.get("model")
        details: dict[str, Any] = {}
        if successful.get("status") == "incomplete":
            details["status"] = "incomplete"
        if successful.get("refusal"):
            details["refusal"] = True
        elif any(event.get("kind") == "refusal" and event.get("n") == n for event in reader.notes):
            details["refusal"] = True
        purpose = purposes.get(n)
        extra: dict[str, Any] = {}
        if details:
            extra.update(details)
        if purpose:
            extra["purpose"] = purpose
        fields: dict[str, Any] = {"llm_call_count": 1}
        if model:
            fields["model_name"] = str(model)
        if summary:
            fields["reasoning_content"] = summary
        elif isinstance(output, dict):
            reasoning = output.get("reasoning_content") or output.get("reasoning")
            if isinstance(reasoning, str) and reasoning:
                fields["reasoning_content"] = reasoning
        if calls:
            fields["tool_calls"] = calls
        if metrics:
            fields["metrics"] = metrics
        if extra:
            fields["extra"] = {"freehand": extra}
        timestamp = successful.get("ts") or request.get("ts")
        add_step(timestamp, "agent", visible, **fields)
        request_steps[n] = steps[-1][2] if steps else {}

    for n in sorted(trace_requests):
        try:
            record = reader.requests[n]
            body = bodies.get(n, {})
            key = record.get("key")
            items = body.get(key, []) if isinstance(key, str) else []
            if not isinstance(items, list):
                continue
            start = record.get("keep", 0)
            if type(start) is not int:
                continue
            results = _tool_results(items[start:])
        except (KeyError, TypeError, ValueError):
            continue
        result_groups: dict[str, list[str]] = {}
        for native_id, content in results:
            result_groups.setdefault(native_id, []).append(content)
        for native_id, contents in result_groups.items():
            candidates = [entry for entry in pending_calls.get(native_id, []) if entry[0] < n]
            source_requests = {entry[0] for entry in candidates}
            if len(source_requests) != 1 or len(candidates) != len(contents):
                diagnostics.append({"code": "unmatched_tool_result",
                                    "message": "A tool result has no unambiguous originating call.", "request": n})
                continue
            for (call_n, call), content in zip(candidates, contents):
                pending_calls[native_id].remove((call_n, call))
                request_steps[call_n].setdefault("observation", {"results": []})["results"].append(
                    {"source_call_id": call["tool_call_id"], "content": content})
        for native_id, call in calls_by_request.get(n, []):
            pending_calls.setdefault(native_id, []).append((n, call))
    returned = defaultdict(set)
    legacy = defaultdict(list)
    candidates_by_turn = defaultdict(list)
    for (n, native_id, occurrence), call in call_identity.items():
        turn = reader.requests[n].get("turn")
        if type(turn) is int and call["function_name"] == "bash":
            candidates_by_turn[turn, occurrence].append((n, native_id, call))
    for event in journal:
        kind = event.get("kind")
        request, call_id, occurrence = event.get("request"), event.get("call_id"), event.get("occurrence")
        if kind == "tool_return" and type(request) is int and isinstance(call_id, str) and type(occurrence) is int:
            if isinstance(event.get("text"), str):
                returned[request, call_id, occurrence].add(event["text"])
        elif kind == "tool_result" and type(event.get("turn")) is int and isinstance(event.get("output"), str):
            legacy[event["turn"], re.split(r"[/\\]", event["output"])[-1]].append(event)
    for (n, native_id, occurrence), call in call_identity.items():
        if (n, call) not in pending_calls[native_id]:
            continue
        texts = returned.get((n, native_id, occurrence), set())
        content = next(iter(texts)) if len(texts) == 1 else None
        turn = reader.requests[n].get("turn")
        if (not texts and not reader.gaps and call["function_name"] == "bash" and type(turn) is int
                and len(candidates_by_turn[turn, occurrence]) == 1):
            events = legacy.get((turn, f"t{turn:03d}_c{occurrence}.txt"), [])
            if len(events) == 1:
                content = _legacy_result(root, events[0], turn, occurrence, call)
        if content is not None:
            request_steps[n].setdefault("observation", {"results": []})["results"].append(
                {"source_call_id": call["tool_call_id"], "content": content})
            pending_calls[native_id].remove((n, call))
    for calls in pending_calls.values():
        for request, _call in calls:
            diagnostics.append({"code": "unmatched_tool_call",
                                "message": "A tool call has no unambiguous recorded result.", "request": request})

    for edit in reader.edits:
        extra = {"marker": "context_edit"}
        for key in ("removed", "added", "after"):
            value = edit.get(key)
            extra[key] = [h for h in value if isinstance(h, str) and re.fullmatch(r"[a-f0-9]{64}", h)] \
                if isinstance(value, list) else []
        if type(edit.get("turn")) is int:
            extra["turn"] = edit["turn"]
        if isinstance(edit.get("when"), str):
            extra["when"] = edit["when"]
        add_step(edit.get("ts"), "system", "Freehand context edit.", extra={"freehand": extra})
    trace_edit_keys = [(edit.get("turn"), edit.get("when")) for edit in reader.edits]

    linked_tool_calls: dict[str, int] = {}
    for calls in calls_by_request.values():
        for _native_id, call in calls:
            signature = json.dumps([call["function_name"], call["arguments"]], ensure_ascii=False, sort_keys=True)
            linked_tool_calls[signature] = linked_tool_calls.get(signature, 0) + 1
    for event in journal:
        if event.get("kind") == "tool_call":
            identity = (event.get("request"), event.get("call_id"), event.get("occurrence"))
            if (type(identity[0]) is int and isinstance(identity[1], str) and type(identity[2]) is int
                    and identity in call_identity):
                continue
            try:
                args = json.loads(event.get("args") or "")
            except (TypeError, ValueError):
                args = None
            signature = json.dumps([event.get("tool"), args], ensure_ascii=False, sort_keys=True)
            if linked_tool_calls.get(signature, 0):
                linked_tool_calls[signature] -= 1
            else:
                diagnostics.append({"code": "unmatched_tool_event",
                                    "message": "A journal tool call could not be linked."})
        elif event.get("kind") in ("tool_error", "tool_result_repair"):
            diagnostics.append({"code": "tool_result_gap", "message": "A tool result is missing or was repaired."})
        elif event.get("kind") not in ("user", "assistant", "model_call", "tool_result", "tool_call", "tool_return",
                                      "tool_error", "tool_result_repair", "finish", "transcript_edit", "reasoning",
                                      "compaction", "compaction_start", "compaction_failed", "api_switch",
                                      "turn_end", "interrupt", "input_transformations", "refusal",
                                      "progress_reminder", "retry", "transcript_revert", "image_strip",
                                      "reasoning_strip"):
            diagnostics.append({"code": "unsupported_event", "message": "An unsupported journal event was omitted."})
            unresolved = True
        elif event.get("kind") == "compaction" and (event.get("turn"), "compaction") not in trace_edit_keys:
            add_step(event.get("ts"), "system", "Freehand context edit or compaction.",
                     extra={"freehand": {"marker": event.get("kind"), "turn": event.get("turn"),
                                         "when": event.get("when")}})
            diagnostics.append({"code": "missing_edit_trace",
                                "message": "A compaction marker has no corresponding trace context edit."})
        elif event.get("kind") == "transcript_edit" and (event.get("turn"), event.get("when")) not in trace_edit_keys:
            add_step(event.get("ts"), "system", "Freehand context edit.",
                     extra={"freehand": {"marker": "context_edit", "turn": event.get("turn"),
                                         "when": event.get("when")}})
            diagnostics.append({"code": "missing_edit_trace",
                                "message": "A context edit marker has no corresponding trace references."})

    for event in reader.events:
        if event.get("kind") not in ("request", "response", "edit", "summary", "refusal"):
            diagnostics.append({"code": "unsupported_trace_record",
                                "message": "An unsupported trace record was omitted.",
                                **({"request": event["n"]} if type(event.get("n")) is int else {})})
            unresolved = True

    steps.sort(key=lambda item: (item[0], item[1]))
    for index, (_, _, step) in enumerate(steps, 1):
        step["step_id"] = index

    totals: dict[str, int] = {}
    terminal_statuses = ("done", "error", "stopped_usage_limit", "interrupted", "cancelled", "stopped_refusal",
                         "stopped_max_turns", "stopped_max_cost")
    terminal_status = next((event.get("status") for event in reversed(journal)
                            if event.get("kind") == "finish" and event.get("status") in terminal_statuses), None)
    if terminal_status is None and meta.get("status") in terminal_statuses:
        terminal_status = meta["status"]
    terminal = terminal_status is not None
    accounted = meta.get("model_calls")
    if type(accounted) is int and accounted > len(accepted_metrics):
        diagnostics.append({"code": "missing_call_evidence",
                            "message": "Session metadata records more calls than the trace."})
        unresolved = True
    if not reader.requests and terminal and (trace_path / "requests.jsonl").is_file() and not unresolved:
        totals = {"total_prompt_tokens": 0, "total_completion_tokens": 0, "total_cached_tokens": 0}
    elif accepted_metrics and not unresolved:
        for source, target in (("prompt_tokens", "total_prompt_tokens"),
                               ("completion_tokens", "total_completion_tokens"),
                               ("cached_tokens", "total_cached_tokens")):
            if all(source in metrics for metrics in accepted_metrics):
                totals[target] = sum(metrics[source] for metrics in accepted_metrics)
    if not (steps or usable_attempt or terminal_status):
        raise ExportError("The source contains no usable trajectory evidence.")
    complete = not unresolved and not diagnostics and terminal
    freehand_extra: dict[str, Any] = {"complete": complete, "finished": terminal, "diagnostics": diagnostics}
    if terminal_status:
        freehand_extra["terminal_status"] = terminal_status
    trajectory: dict[str, Any] = {
        "schema_version": "ATIF-v1.7",
        "agent": {"name": "freehand", "version": str(meta.get("version") or "unknown")},
        "steps": [step for _, _, step in steps],
        "final_metrics": {"total_steps": len(steps), **totals},
        "extra": {"freehand": freehand_extra},
    }
    session_id = meta.get("session_id") or session.get("id")
    if isinstance(session_id, str) and session_id:
        trajectory["session_id"] = session_id
    if first_request:
        initial_model = first_body.get("model")
        if isinstance(initial_model, str) and initial_model:
            trajectory["agent"]["model_name"] = initial_model
    _validate(trajectory)
    return trajectory


def _validate(trajectory: dict[str, Any]) -> None:
    if trajectory.get("schema_version") != "ATIF-v1.7":
        raise ExportError("The exported trajectory has an unsupported schema version.")
    if not isinstance(trajectory.get("agent"), dict) or not all(
            isinstance(trajectory["agent"].get(key), str) for key in ("name", "version")):
        raise ExportError("The exported trajectory has invalid agent metadata.")
    steps = trajectory.get("steps")
    if not isinstance(steps, list):
        raise ExportError("The exported trajectory has no step list.")
    if any(not isinstance(step, dict) or step.get("step_id") != index
           or step.get("source") not in ("system", "user", "agent")
           or not isinstance(step.get("message"), str) for index, step in enumerate(steps, 1)):
        raise ExportError("The exported trajectory contains an invalid step.")
    for step in steps:
        calls = step.get("tool_calls", [])
        if not isinstance(calls, list) or any(
                not isinstance(call, dict)
                or not all(isinstance(call.get(key), str) for key in ("tool_call_id", "function_name"))
                or not isinstance(call.get("arguments"), dict) for call in calls):
            raise ExportError("The exported trajectory contains an invalid tool call.")
        observation = step.get("observation")
        if observation is not None and (not isinstance(observation, dict)
                                        or not isinstance(observation.get("results"), list)
                                        or any(not isinstance(result, dict)
                                               for result in observation.get("results", []))):
            raise ExportError("The exported trajectory contains an invalid observation.")
        if observation:
            ids = {call["tool_call_id"] for call in step.get("tool_calls", [])}
            if any(result.get("source_call_id") not in ids for result in observation["results"]
                   if result.get("source_call_id") is not None):
                raise ExportError("The exported trajectory contains an unlinked tool observation.")
        metrics = step.get("metrics")
        if metrics is not None and (not isinstance(metrics, dict) or any(
                type(value) is not int or value < 0 for value in metrics.values())):
            raise ExportError("The exported trajectory contains invalid token metrics.")
        if "llm_call_count" in step and (type(step["llm_call_count"]) is not int or step["llm_call_count"] < 1):
            raise ExportError("The exported trajectory contains an invalid LLM call count.")
        if (metrics and "prompt_tokens" in metrics
                and metrics.get("cached_tokens", 0) > metrics["prompt_tokens"]):
            raise ExportError("The exported cached token count exceeds its prompt token count.")
    final_metrics = trajectory.get("final_metrics")
    if not isinstance(final_metrics, dict) or final_metrics.get("total_steps") != len(steps):
        raise ExportError("The exported trajectory has invalid final metrics.")
    if any(type(value) is not int or value < 0 for key, value in final_metrics.items() if key != "total_steps"):
        raise ExportError("The exported trajectory has invalid final token totals.")


def serialize(trajectory: dict[str, Any]) -> str:
    return json.dumps(trajectory, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def write_atomic(path: Path, text: str) -> None:
    path = Path(path)
    if not path.parent.is_dir():
        raise OSError(f"Output directory does not exist: {path.parent}")
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=path.parent,
                                         prefix=f".{path.name}.", suffix=".tmp", delete=False) as stream:
            temp_path = Path(stream.name)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
