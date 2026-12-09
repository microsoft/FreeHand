"""Export native Freehand artifacts as Agent Trajectory Interchange Format."""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from freehand.runtime import calltrace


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
    if kind in ("text", "input_text", "output_text", "refusal"):
        return str(value.get("text") or "")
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


def _journal_usage_metrics(event: dict[str, Any]) -> dict[str, int]:
    reported = event.get("usage_reported")
    usage: dict[str, Any] = {
        "input_tokens": event.get("input_tokens"),
        "output_tokens": event.get("output_tokens"),
        "input_tokens_details": {"cached_tokens": event.get("cached_tokens")},
    }
    if isinstance(reported, dict):
        usage["_reported"] = reported
    return _usage_metrics(usage)[0]


def _tool_calls(output: Any, request: int, diagnostics: list[dict[str, Any]]) -> list[dict[str, Any]]:
    raw_calls: list[dict[str, Any]] = []
    if isinstance(output, list):
        raw_calls.extend(item for item in output if isinstance(item, dict) and item.get("type") == "function_call")
        raw_calls.extend(item for item in output if isinstance(item, dict) and item.get("type") == "tool_use")
    elif isinstance(output, dict):
        raw_calls.extend(call for call in output.get("tool_calls", []) if isinstance(call, dict))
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
        calls.append({"tool_call_id": f"freehand-{request}-{index}-{raw_id}",
                      "function_name": name, "arguments": arguments, "_native_id": raw_id})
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
    first_request = reader.requests.get(min(reader.requests)) if reader.requests else None
    first_body: dict[str, Any] = {}
    if first_request:
        try:
            first_body = reader.body(first_request["n"])
        except (KeyError, TypeError, ValueError):
            pass
        initial_prompt = first_body.get("instructions") or first_body.get("system") or first_body.get("prompt")
        if not initial_prompt and isinstance(first_body.get("messages"), list):
            initial_prompt = next((message.get("content") for message in first_body["messages"]
                                   if isinstance(message, dict) and message.get("role") == "system"), None)
        if isinstance(initial_prompt, str):
            prompt = initial_prompt

    diagnostics = list(reader.gaps) + journal_gaps
    if not (root / ".state" / "meta.json").is_file() or not meta:
        diagnostics.append({"code": "missing_metadata", "message": "Native session metadata is missing or unreadable."})
    if prompt_path.exists() and not prompt:
        diagnostics.append({"code": "unreadable_prompt", "message": "The system instruction file could not be read."})
    if task_path.exists() and not task:
        diagnostics.append({"code": "unreadable_task", "message": "The initial task file could not be read."})
    if not (trace_path / "requests.jsonl").is_file():
        diagnostics.append({"code": "missing_trace", "message": "No native model request trace was available."})
    evidence = bool(reader.events or journal or task or prompt)
    if not evidence:
        raise ExportError("The source contains no usable trajectory evidence.")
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
        numeric_time = timestamp if isinstance(timestamp, (int, float)) and not isinstance(timestamp, bool) else 0
        time_text = _timestamp(timestamp)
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

    trace_requests = set(reader.requests)
    calls_by_request: dict[int, list[tuple[str, dict[str, Any]]]] = {}
    pending_calls: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    request_steps: dict[int, dict[str, Any]] = {}
    accepted_metrics: list[dict[str, int]] = []
    unresolved = bool(journal_gaps or any(gap.get("code") != "missing_blob" for gap in reader.gaps))
    for n in sorted(reader.requests):
        request = reader.requests[n]
        responses = reader.responses.get(n, [])
        successful = next((response for response in reversed(responses) if response.get("ok")), None)
        if successful is None:
            response = responses[-1] if responses else {}
            status = response.get("status")
            diagnostics.append({"code": "unresolved_request",
                                "message": "A model request has no successful recorded response.", "request": n,
                                **({"status": status} if type(status) is int or isinstance(status, str) else {})})
            unresolved = True
            continue
        try:
            output = reader.output(n)
        except (KeyError, TypeError):
            output = None
        if output is None:
            output = []
            code = "missing_blob" if isinstance(successful.get("output"), list) else "missing_response_output"
            diagnostics.append({"code": code, "message": "A response output could not be reconstructed.",
                                "request": n})
        visible = _text(output)
        summary = next((event.get("text") for event in reader.notes
                        if event.get("kind") == "summary" and event.get("n") == n
                        and isinstance(event.get("text"), str)), None)
        calls = _tool_calls(output, n, diagnostics)
        for call in calls:
            calls_by_request.setdefault(n, []).append((call.pop("_native_id"), call))
        body: dict[str, Any] = {}
        try:
            body = reader.body(n)
        except (KeyError, TypeError, ValueError):
            diagnostics.append({"code": "unreconstructed_request",
                                "message": "A model request could not be fully reconstructed.", "request": n})
        if not body:
            body = {}
        journal_model_calls = [event for event in journal if event.get("kind") == "model_call"
                               and event.get("request") == n]
        if len(journal_model_calls) > 1:
            per_call_metrics = [_journal_usage_metrics(event) for event in journal_model_calls]
            accepted_metrics.extend(per_call_metrics)
            metrics = {field: sum(call[field] for call in per_call_metrics)
                       for field in ("prompt_tokens", "completion_tokens", "cached_tokens")
                       if all(field in call for call in per_call_metrics)}
        else:
            metrics, _ = _usage_metrics(successful.get("usage"), raw_responses="input" in body)
            accepted_metrics.append(metrics)
        for field in ("prompt_tokens", "completion_tokens", "cached_tokens"):
            if field not in metrics:
                diagnostics.append({"code": "missing_usage",
                                    "message": f"The provider did not report trustworthy {field} for this call.",
                                    "request": n})
        model = successful.get("model") or body.get("model")
        details: dict[str, Any] = {}
        if successful.get("status") == "incomplete":
            details["status"] = "incomplete"
        if successful.get("refusal"):
            details["refusal"] = True
        purpose = next((event.get("purpose") for event in journal_model_calls if event.get("purpose")), None)
        extra: dict[str, Any] = {}
        if details:
            extra.update(details)
        if purpose:
            extra["purpose"] = purpose
        fields: dict[str, Any] = {"llm_call_count": max(1, len(journal_model_calls))}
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
            body = reader.body(n)
            items = body.get(record.get("key"), [])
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
                                    "message": "A tool result has no unambiguous originating call."})
                continue
            for (call_n, call), content in zip(candidates, contents):
                pending_calls[native_id].remove((call_n, call))
                request_steps[call_n].setdefault("observation", {"results": []})["results"].append(
                    {"source_call_id": call["tool_call_id"], "content": content})
        for native_id, call in calls_by_request.get(n, []):
            pending_calls.setdefault(native_id, []).append((n, call))
    for calls in pending_calls.values():
        for _request, _call in calls:
            diagnostics.append({"code": "unmatched_tool_call",
                                "message": "A tool call has no unambiguous recorded result."})

    for edit in reader.edits:
        extra = {"marker": "context_edit", "turn": edit.get("turn"), "when": edit.get("when"),
                 "removed": edit.get("removed", []), "added": edit.get("added", []), "after": edit.get("after", [])}
        add_step(edit.get("ts"), "system", "Freehand context edit.", extra={"freehand": extra})
    trace_edit_keys = {(edit.get("turn"), edit.get("when")) for edit in reader.edits}

    linked_tool_calls: dict[str, int] = {}
    for calls in calls_by_request.values():
        for _native_id, call in calls:
            signature = json.dumps([call["function_name"], call["arguments"]], ensure_ascii=False, sort_keys=True)
            linked_tool_calls[signature] = linked_tool_calls.get(signature, 0) + 1
    for event in journal:
        if event.get("kind") == "tool_call":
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
        elif event.get("kind") not in {"user", "assistant", "model_call", "tool_result", "tool_call",
                                      "tool_error", "tool_result_repair", "finish", "transcript_edit", "reasoning",
                                      "compaction", "compaction_start", "compaction_failed", "api_switch",
                                      "turn_end", "interrupt", "input_transformations", "refusal",
                                      "progress_reminder", "retry", "transcript_revert", "image_strip",
                                      "reasoning_strip"}:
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
        if event.get("kind") not in {"request", "response", "edit", "summary"}:
            diagnostics.append({"code": "unsupported_trace_record",
                                "message": "An unsupported trace record was omitted.",
                                **({"request": event["n"]} if type(event.get("n")) is int else {})})
            unresolved = True

    steps.sort(key=lambda item: (item[0], item[1]))
    for index, (_, _, step) in enumerate(steps, 1):
        step["step_id"] = index

    totals: dict[str, int] = {}
    if not reader.requests and (trace_path / "requests.jsonl").is_file() and not reader.gaps:
        totals = {"total_prompt_tokens": 0, "total_completion_tokens": 0, "total_cached_tokens": 0}
    elif accepted_metrics and not unresolved:
        for source, target in (("prompt_tokens", "total_prompt_tokens"),
                               ("completion_tokens", "total_completion_tokens"),
                               ("cached_tokens", "total_cached_tokens")):
            if all(source in metrics for metrics in accepted_metrics):
                totals[target] = sum(metrics[source] for metrics in accepted_metrics)
    terminal_statuses = {"done", "error", "stopped_usage_limit", "interrupted", "cancelled"}
    terminal_status = next((event.get("status") for event in reversed(journal)
                            if event.get("kind") == "finish" and event.get("status") in terminal_statuses), None)
    if terminal_status is None and meta.get("status") in terminal_statuses:
        terminal_status = meta["status"]
    terminal = any(event.get("kind") == "finish" for event in journal) or terminal_status is not None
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
    return json.dumps(trajectory, ensure_ascii=False, indent=2) + "\n"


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
