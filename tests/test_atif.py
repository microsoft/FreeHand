import json
import asyncio
import importlib
import os
import shutil
import types

import pytest

from freehand import atif, cli
from freehand.runtime import calltrace
from freehand.runtime.providers import Chat


def _session(tmp_path):
    root = tmp_path / "session"
    (root / "log").mkdir(parents=True)
    (root / ".state").mkdir()
    (root / "prompt.md").write_text("System instructions.", encoding="utf-8")
    (root / "task.md").write_text("Make it work: café.", encoding="utf-8")
    (root / "config.json").write_text('{"api_key":"never-export-this"}', encoding="utf-8")
    (root / "session.json").write_text('{"id":"session-id"}', encoding="utf-8")
    (root / ".state" / "meta.json").write_text(
        '{"version":"1.2.3","session_id":"session-id","status":"done"}', encoding="utf-8")
    (root / "log" / "journal.jsonl").write_text(
        '{"ts":100,"kind":"finish","status":"done","summary":"ok"}\n', encoding="utf-8")
    return root, calltrace.Trace(calltrace.trace_dir(root))


def _request(trace, model, input_items, output, usage, turn=1):
    n = trace.request({"model": model, "instructions": "System instructions.", "input": input_items},
                      "input", turn)
    trace.response(n, True, status="completed", model=model, output=output, usage=usage, ts=turn * 10)
    return n


def _message(text):
    return [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}]


def test_tokens_preserve_unknowns_and_do_not_double_count_cache(tmp_path):
    root, trace = _session(tmp_path)
    user = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Hi"}]}]
    _request(trace, "model-a", user, _message("café"),
             {"input_tokens": 100, "output_tokens": 8, "input_tokens_details": {"cached_tokens": 40}})
    next_input = user + _message("café")
    _request(trace, "model-b", next_input, _message("done"),
             {"input_tokens": 120, "output_tokens": 6})

    trajectory = atif.export_trajectory(root)
    agents = [step for step in trajectory["steps"] if step["source"] == "agent"]
    assert [step["metrics"] for step in agents] == [
        {"prompt_tokens": 100, "completion_tokens": 8, "cached_tokens": 40},
        {"prompt_tokens": 120, "completion_tokens": 6},
    ]
    assert trajectory["final_metrics"] == {
        "total_steps": 5, "total_prompt_tokens": 220, "total_completion_tokens": 14,
    }
    assert "café" in atif.serialize(trajectory)
    assert atif.serialize(trajectory) == atif.serialize(atif.export_trajectory(root))


def test_duplicate_journal_rows_do_not_override_trace_usage(tmp_path):
    root, trace = _session(tmp_path)
    user = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Summarize."}]}]
    _request(trace, "model", user, _message("Summary."),
             {"input_tokens": 30, "output_tokens": 6, "input_tokens_details": {"cached_tokens": 5}})
    with (root / "log" / "journal.jsonl").open("a", encoding="utf-8") as journal:
        for _ in range(2):
            event = {"ts": 10, "kind": "model_call", "request": 1,
                     "input_tokens": 30, "output_tokens": 6, "cached_tokens": 5,
                     "usage_reported": {"input_tokens": True, "output_tokens": True, "cached_tokens": True},
                     "purpose": "compaction"}
            journal.write(json.dumps(event) + "\n")
    trajectory = atif.export_trajectory(root)
    agent = next(step for step in trajectory["steps"] if step["source"] == "agent")
    assert agent["llm_call_count"] == 1
    assert agent["extra"]["freehand"]["purpose"] == "compaction"
    assert agent["metrics"] == {"prompt_tokens": 30, "completion_tokens": 6, "cached_tokens": 5}
    assert trajectory["final_metrics"]["total_prompt_tokens"] == 30


def test_explicit_zero_usage_is_known_but_legacy_zero_defaults_are_not():
    explicit = {"input_tokens": 0, "output_tokens": 0, "input_tokens_details": {"cached_tokens": 0}}
    normalized = {"input_tokens": 0, "output_tokens": 0,
                  "input_tokens_details": {"cached_tokens": 0}, "_reported": {
                      "input_tokens": True, "output_tokens": True, "cached_tokens": True}}
    assert atif._usage_metrics(explicit, raw_responses=True)[0] == {
        "prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0,
    }
    assert atif._usage_metrics(normalized)[0] == {
        "prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0,
    }
    assert atif._usage_metrics(explicit)[0] == {}


def test_explicit_zero_counts_are_emitted_and_invalid_counts_are_omitted(tmp_path):
    root, trace = _session(tmp_path)
    _request(trace, "model", [], _message(""),
             {"input_tokens": 0, "output_tokens": 0, "input_tokens_details": {"cached_tokens": 0}})
    trajectory = atif.export_trajectory(root)
    assert trajectory["final_metrics"]["total_prompt_tokens"] == 0
    assert trajectory["final_metrics"]["total_completion_tokens"] == 0
    assert trajectory["final_metrics"]["total_cached_tokens"] == 0
    invalid = {"input_tokens": 10, "output_tokens": -1, "input_tokens_details": {"cached_tokens": 11}}
    assert atif._usage_metrics(invalid, raw_responses=True)[0] == {"prompt_tokens": 10}


def test_empty_native_trace_proves_zero_final_token_totals(tmp_path):
    root, _trace = _session(tmp_path)
    trace_dir = calltrace.trace_dir(root)
    (trace_dir / "requests.jsonl").write_text("", encoding="utf-8")
    trajectory = atif.export_trajectory(root)
    assert trajectory["final_metrics"] == {
        "total_steps": 2, "total_prompt_tokens": 0, "total_completion_tokens": 0, "total_cached_tokens": 0,
    }


def test_managed_session_uses_home_trace_directory(tmp_path):
    source, source_trace = _session(tmp_path)
    user = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Hi"}]}]
    _request(source_trace, "model", user, _message("Done."),
             {"input_tokens": 10, "output_tokens": 2, "input_tokens_details": {"cached_tokens": 0}})
    home = tmp_path / "home"
    managed = home / "sessions" / "managed-id"
    managed.parent.mkdir(parents=True)
    shutil.copytree(source, managed)
    trace_dir = calltrace.trace_dir(managed)
    trace_dir.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source_trace.dir, trace_dir)
    trajectory = atif.export_trajectory(managed)
    assert trajectory["schema_version"] == "ATIF-v1.7"
    assert any(step["source"] == "agent" for step in trajectory["steps"])


@pytest.fixture
def harbor_validator():
    name = "harbor.utils.trajectory_validator"
    module = importlib.import_module(name) if os.getenv("FREEHAND_REQUIRE_HARBOR") else pytest.importorskip(name)
    return module.TrajectoryValidator()


def test_cli_export_passes_harbor_validator(tmp_path, monkeypatch, capsysbinary, harbor_validator):
    root, trace = _session(tmp_path)
    user = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Hi"}]}]
    _request(trace, "model", user, _message("Done."),
             {"input_tokens": 10, "output_tokens": 2, "input_tokens_details": {"cached_tokens": 0}})
    monkeypatch.setattr(cli.sys, "platform", "linux")
    assert cli.main(["sessions", "export", "--session-dir", str(root), "--format", "atif"]) == 0
    data = capsysbinary.readouterr().out
    assert "café" in data.decode("utf-8")
    assert harbor_validator.validate(json.loads(data)), harbor_validator.get_errors()


def test_chat_normalization_keeps_usage_presence_without_changing_counters():
    absent = Chat.usage({})
    zero = Chat.usage({"prompt_tokens": 0, "completion_tokens": 0,
                       "prompt_tokens_details": {"cached_tokens": 0}})
    assert absent["_reported"] == {
        "input_tokens": False, "output_tokens": False, "cached_tokens": False,
    }
    assert zero["_reported"] == {
        "input_tokens": True, "output_tokens": True, "cached_tokens": True,
    }
    assert (absent["input_tokens"], absent["output_tokens"], zero["input_tokens"]) == (0, 0, 0)


@pytest.mark.parametrize("provider", ["chat", "anthropic"])
def test_provider_response_shapes_export_text_calls_and_usage(tmp_path, provider):
    root, trace = _session(tmp_path)
    usage = Chat.usage({"prompt_tokens": 4, "completion_tokens": 1, "prompt_cache_hit_tokens": 0})
    if provider == "chat":
        output = {"role": "assistant", "content": "Visible", "reasoning_content": "Summary", "tool_calls": [
            {"id": "c", "function": {"name": "bash", "arguments": '{"command":"echo hi"}'}}]}
        result = {"role": "tool", "tool_call_id": "c", "content": "hi"}
    else:
        output = [{"type": "text", "text": "Visible"},
                  {"type": "tool_use", "id": "c", "name": "bash", "input": {"command": "echo hi"}}]
        result = {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c", "content": "hi"}]}
    n = trace.request({"model": "m", "messages": []}, "messages", 1)
    trace.response(n, True, output=output, usage=usage, model="recorded")
    trace.request({"model": "m", "messages": [result]}, "messages", 2)
    step = next(s for s in atif.export_trajectory(root)["steps"] if s["source"] == "agent")
    assert step["message"] == "Visible"
    assert step["model_name"] == "recorded"
    assert step["metrics"] == {"prompt_tokens": 4, "completion_tokens": 1, "cached_tokens": 0}
    assert step["observation"]["results"] == [{"source_call_id": step["tool_calls"][0]["tool_call_id"],
                                               "content": "hi"}]


def test_unknown_evidence_does_not_establish_empty_run(tmp_path):
    root = tmp_path / "session"
    (root / "log").mkdir(parents=True)
    journal = root / "log" / "journal.jsonl"
    journal.write_text('{"kind":"unknown_attempt"}\n', encoding="utf-8")
    trace = calltrace.Trace(calltrace.trace_dir(root))
    trace.requests.touch()
    with pytest.raises(atif.ExportError, match="no usable"):
        atif.export_trajectory(root)
    (root / "task.md").write_text("Task", encoding="utf-8")
    assert atif.export_trajectory(root)["final_metrics"] == {"total_steps": 1}


def test_trace_user_recovery_skips_retries_and_edited_context(tmp_path):
    root, trace = _session(tmp_path)
    (root / "task.md").unlink()
    (root / "log" / "journal.jsonl").unlink()
    user = {"role": "user", "content": "same"}
    replacement = {"role": "user", "content": "replacement"}
    _request(trace, "m", [user], _message("one"), {})
    trace.request({"model": "m", "input": [user, user]}, "input", 2)
    _request(trace, "m", [user, user], _message("two"), {}, turn=2)
    trace.edit(2, "mid-turn", [user, user], [replacement])
    _request(trace, "m", [replacement, user], _message("three"), {}, turn=3)
    assert [s["message"] for s in atif.export_trajectory(root)["steps"] if s["source"] == "user"] == ["same"] * 3


def test_malformed_cache_points_keep_independent_valid_steps(tmp_path):
    root, trace = _session(tmp_path)
    for turn in (1, 2):
        _request(trace, "m", [], _message(f"reply {turn}"), {}, turn=turn)
    records = [json.loads(line) for line in trace.requests.read_text(encoding="utf-8").splitlines()]
    records[2]["cache_points"] = [999]
    trace.requests.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    trajectory = atif.export_trajectory(root)
    assert [s["message"] for s in trajectory["steps"] if s["source"] == "agent"] == ["reply 1", "reply 2"]
    assert any(d["code"] == "unreconstructed_request" and d["request"] == 2
               for d in trajectory["extra"]["freehand"]["diagnostics"])


@pytest.mark.parametrize("source", ["explicit", "legacy", "ambiguous", "outside"])
def test_journal_only_tool_result_recovers_only_supported_evidence(tmp_path, source):
    root, trace = _session(tmp_path)
    legacy_output = root / "log" / "outputs" / "t001_c1.txt"
    legacy_output.parent.mkdir()
    legacy_output.write_bytes(b"$ echo hi\nhi\n")
    call = {"type": "function_call", "call_id": "c", "name": "bash", "arguments": '{"command":"echo hi"}'}
    _request(trace, "m", [], [call], {})
    if source == "explicit":
        events = [{"kind": "tool_return", "request": 1, "call_id": "c", "occurrence": 1, "text": "hi\n"}]
    else:
        events = [{"kind": "tool_result", "turn": 1, "tool": "bash", "chars": 3,
                   "output": "/old/run/log/outputs/t001_c1.txt"}]
        if source == "ambiguous":
            _request(trace, "m", [], [call], {})
        if source == "outside":
            outside = tmp_path / "elsewhere.txt"
            legacy_output.replace(outside)
            try:
                legacy_output.symlink_to(outside)
            except OSError:
                pytest.skip("symlinks not available")
    with (root / "log" / "journal.jsonl").open("a", encoding="utf-8") as journal:
        for event in events:
            journal.write(json.dumps(event) + "\n")
    result = atif.export_trajectory(root)
    step = next(s for s in result["steps"] if s.get("tool_calls"))
    if source in ("explicit", "legacy"):
        assert step["observation"]["results"] == [{"source_call_id": step["tool_calls"][0]["tool_call_id"],
                                                   "content": "hi\n"}]
    else:
        assert "observation" not in step
        assert any(d["code"] == "unmatched_tool_call" for d in result["extra"]["freehand"]["diagnostics"])


def test_tool_calls_and_results_are_linked_by_native_call_id(tmp_path):
    root, trace = _session(tmp_path)
    user = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Run it."}]}]
    call = {"type": "function_call", "id": "item-1", "call_id": "call-1", "name": "bash",
            "arguments": '{"command":"echo hi"}'}
    usage = {"input_tokens": 20, "output_tokens": 4, "input_tokens_details": {"cached_tokens": 0}}
    _request(trace, "model", user, [call], usage)
    result = {"type": "function_call_output", "call_id": "call-1", "output": "hi\\n[exit 0, 0.1s]"}
    _request(trace, "model", user + [call, result], _message("Finished."), usage, turn=2)
    with (root / "log" / "journal.jsonl").open("a", encoding="utf-8") as journal:
        journal.write('{"ts":11,"kind":"tool_call","tool":"bash","args":"{\\"command\\":\\"echo hi\\"}"}\\n')

    trajectory = atif.export_trajectory(root)
    step = next(step for step in trajectory["steps"] if step.get("tool_calls"))
    tool_call = step["tool_calls"][0]
    assert tool_call["function_name"] == "bash"
    assert step["observation"]["results"] == [
        {"source_call_id": tool_call["tool_call_id"], "content": "hi\\n[exit 0, 0.1s]"}
    ]
    assert not [item for item in trajectory["extra"]["freehand"]["diagnostics"]
                if item["code"] == "unmatched_tool_event"]


def test_reused_tool_call_ids_are_correlated_by_request_and_order(tmp_path):
    root, trace = _session(tmp_path)
    user = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Run both."}]}]
    calls = [
        {"type": "function_call", "call_id": "reused", "name": "bash", "arguments": '{"command":"first"}'},
        {"type": "function_call", "call_id": "reused", "name": "bash", "arguments": '{"command":"second"}'},
    ]
    usage = {"input_tokens": 20, "output_tokens": 4}
    _request(trace, "model", user, calls, usage)
    results = [
        {"type": "function_call_output", "call_id": "reused", "output": "first result"},
        {"type": "function_call_output", "call_id": "reused", "output": "second result"},
    ]
    _request(trace, "model", user + calls + results, _message("Finished."), usage, turn=2)

    trajectory = atif.export_trajectory(root)
    step = next(step for step in trajectory["steps"] if step.get("tool_calls"))
    assert len({call["tool_call_id"] for call in step["tool_calls"]}) == 2
    assert step["observation"]["results"] == [
        {"source_call_id": step["tool_calls"][0]["tool_call_id"], "content": "first result"},
        {"source_call_id": step["tool_calls"][1]["tool_call_id"], "content": "second result"},
    ]
    assert not [item for item in trajectory["extra"]["freehand"]["diagnostics"]
                if item["code"] in {"unmatched_tool_call", "unmatched_tool_result"}]


def test_context_edit_is_emitted_as_a_system_marker_with_native_references(tmp_path):
    root, trace = _session(tmp_path)
    trace.edit(1, "compaction", [{"role": "user", "content": "old"}],
               [{"role": "user", "content": "new"}])

    trajectory = atif.export_trajectory(root)

    (step,) = [step for step in trajectory["steps"]
               if step.get("extra", {}).get("freehand", {}).get("marker") == "context_edit"]
    assert step["source"] == "system"
    assert step["extra"]["freehand"]["turn"] == 1
    assert step["extra"]["freehand"]["when"] == "compaction"
    assert step["extra"]["freehand"]["removed"]
    assert step["extra"]["freehand"]["added"]


def test_failed_request_is_partial_and_does_not_publish_success_totals(tmp_path):
    root, trace = _session(tmp_path)
    trace.request({"model": "model", "input": []}, "input", 1)
    trace.response(1, False, status=503, error="do not export this")
    (root / ".state" / "meta.json").write_text(
        '{"version":"1.2.3","session_id":"session-id","status":"error"}', encoding="utf-8")
    (root / "log" / "journal.jsonl").write_text('{"kind":"finish","status":"error"}\n', encoding="utf-8")
    trajectory = atif.export_trajectory(root)
    assert "total_prompt_tokens" not in trajectory["final_metrics"]
    assert trajectory["extra"]["freehand"]["complete"] is False
    assert trajectory["extra"]["freehand"]["terminal_status"] == "error"
    diagnostic = next(item for item in trajectory["extra"]["freehand"]["diagnostics"]
                     if item["code"] == "unresolved_request")
    assert diagnostic["status"] == 503
    assert "do not export" not in json.dumps(trajectory)
    assert "never-export-this" not in json.dumps(trajectory)


def test_invalid_utf8_journal_line_is_reported_as_partial(tmp_path):
    root, _trace = _session(tmp_path)
    journal = root / "log" / "journal.jsonl"
    journal.write_bytes(journal.read_bytes() + b"\xff\n")

    trajectory = atif.export_trajectory(root)

    assert trajectory["extra"]["freehand"]["complete"] is False
    assert any(item["code"] == "journal_truncated" for item in trajectory["extra"]["freehand"]["diagnostics"])


def test_terminal_metadata_preserves_finished_status_without_a_journal_finish_event(tmp_path):
    root, trace = _session(tmp_path)
    _request(trace, "model", [], _message("Done."),
             {"input_tokens": 0, "output_tokens": 0, "input_tokens_details": {"cached_tokens": 0}})
    (root / "log" / "journal.jsonl").write_text("", encoding="utf-8")

    trajectory = atif.export_trajectory(root)

    assert trajectory["extra"]["freehand"]["finished"] is True
    assert trajectory["extra"]["freehand"]["complete"] is True
    assert trajectory["extra"]["freehand"]["terminal_status"] == "done"


def test_unreadable_source_without_usable_evidence_is_rejected(tmp_path):
    root = tmp_path / "empty"
    root.mkdir()
    with pytest.raises(atif.ExportError):
        atif.export_trajectory(root)


def test_reader_reports_truncated_trace_lines(tmp_path):
    root, trace = _session(tmp_path)
    trace.request({"model": "model", "input": []}, "input", 1)
    trace.requests.write_text(trace.requests.read_text(encoding="utf-8") + '{"kind":"response"', encoding="utf-8")
    reader = calltrace.Reader(trace.dir)
    assert reader.gaps and reader.gaps[0]["code"] == "trace_truncated"
    assert not atif.export_trajectory(root)["extra"]["freehand"]["complete"]


def test_missing_blob_is_reported_without_discarding_the_trajectory(tmp_path):
    root, trace = _session(tmp_path)
    user = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Hi"}]}]
    _request(trace, "model", user, _message("Still visible."),
             {"input_tokens": 10, "output_tokens": 2, "input_tokens_details": {"cached_tokens": 0}})
    raw = trace.blobs.read_text(encoding="utf-8").splitlines()
    trace.blobs.write_text(raw[0] + "\n", encoding="utf-8")
    trajectory = atif.export_trajectory(root)
    assert any(step["source"] == "agent" for step in trajectory["steps"])
    assert any(item["code"] == "missing_blob" for item in trajectory["extra"]["freehand"]["diagnostics"])
    assert trajectory["final_metrics"]["total_prompt_tokens"] == 10
    assert trajectory["final_metrics"]["total_cached_tokens"] == 0


def test_atomic_write_leaves_previous_output_on_replace_failure(tmp_path, monkeypatch):
    output = tmp_path / "trajectory.json"
    output.write_text("previous", encoding="utf-8")

    def fail_replace(_source, _destination):
        raise OSError("replace failed")

    monkeypatch.setattr(atif.os, "replace", fail_replace)
    with pytest.raises(OSError):
        atif.write_atomic(output, '{"schema_version":"ATIF-v1.7"}\n')
    assert output.read_text(encoding="utf-8") == "previous"


def test_cli_stdout_file_and_selector_validation(tmp_path, monkeypatch, capsys):
    root, trace = _session(tmp_path)
    user = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Hi"}]}]
    _request(trace, "model", user, _message("Done."),
             {"input_tokens": 10, "output_tokens": 2, "input_tokens_details": {"cached_tokens": 0}})
    monkeypatch.setattr(cli.sys, "platform", "linux")
    monkeypatch.setattr("freehand.session.find", lambda _sid: root)

    assert cli.main(["sessions", "export", "sess", "--format", "atif"]) == 0
    output = capsys.readouterr()
    assert json.loads(output.out)["schema_version"] == "ATIF-v1.7"
    assert not output.err

    destination = tmp_path / "out.json"
    assert cli.main(["sessions", "export", "sess", "--format", "atif", "-o", str(destination)]) == 0
    assert json.loads(destination.read_text(encoding="utf-8"))["schema_version"] == "ATIF-v1.7"
    capsys.readouterr()
    assert cli.main(["sessions", "export", "sess", "--format", "atif", "--html"]) == 1
    assert "cannot be combined" in capsys.readouterr().err
    assert cli.main(["sessions", "export", "--format", "atif"]) == 1
    assert "exactly one" in capsys.readouterr().err
    assert cli.main(["sessions", "export", "--session-dir", str(root), "--format", "atif"]) == 0
    assert json.loads(capsys.readouterr().out)["schema_version"] == "ATIF-v1.7"
    native = root / "log" / "journal.jsonl"
    before = native.read_text(encoding="utf-8")
    assert cli.main(["sessions", "export", "sess", "--format", "atif", "-o", str(native)]) == 1
    assert native.read_text(encoding="utf-8") == before
    capsys.readouterr()
    previous = destination.read_bytes()

    def fail_replace(_source, _destination):
        raise OSError("replace failed")

    monkeypatch.setattr(atif.os, "replace", fail_replace)
    assert cli.main(["sessions", "export", "sess", "--format", "atif", "-o", str(destination)]) == 1
    assert destination.read_bytes() == previous
    capsys.readouterr()


def test_managed_prefix_and_existing_export_formats(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    monkeypatch.setenv("FREEHAND_HOME", str(home))
    monkeypatch.setattr(cli.sys, "platform", "linux")
    source, trace = _session(tmp_path)
    _request(trace, "m", [], _message("Done."), {})
    root = home / "sessions" / "managed-id"
    root.parent.mkdir(parents=True)
    shutil.copytree(source, root)
    trace_dir = calltrace.trace_dir(root)
    trace_dir.parent.mkdir()
    shutil.copytree(trace.dir, trace_dir)
    assert cli.main(["sessions", "export", "managed", "--format", "atif"]) == 0
    assert json.loads(capsys.readouterr().out)["session_id"] == "session-id"
    from freehand import export, session
    markdown = tmp_path / "trajectory.md"
    html = tmp_path / "trajectory.html"
    assert cli.main(["sessions", "export", "managed", "-o", str(markdown)]) == 0
    assert cli.main(["sessions", "export", "managed", "-o", str(html)]) == 0
    assert markdown.read_text(encoding="utf-8") == session.export_markdown(root)
    assert html.read_text(encoding="utf-8") == export.export_html(root)


def test_cli_returns_success_for_valid_partial_export(tmp_path, monkeypatch, capsys):
    root, trace = _session(tmp_path)
    user = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Hi"}]}]
    _request(trace, "model", user, _message("Done."), {"input_tokens": 10, "output_tokens": 2})
    monkeypatch.setattr(cli.sys, "platform", "linux")
    monkeypatch.setattr("freehand.session.find", lambda _sid: root)
    assert cli.main(["sessions", "export", "sess", "--format", "atif"]) == 0
    output = capsys.readouterr()
    assert json.loads(output.out)["schema_version"] == "ATIF-v1.7"
    assert "partial ATIF" in output.err


@pytest.mark.parametrize("interrupted", [False, True])
def test_harbor_collects_sibling_trace_and_publishes_valid_atif(tmp_path, harbor_validator, interrupted):
    adapter = importlib.import_module("freehand.integrations.harbor")

    remote = tmp_path / "remote"
    remote_root, trace = _session(remote)
    user = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Hi"}]}]
    _request(trace, "model", user, _message("Done."),
             {"input_tokens": 10, "output_tokens": 2, "input_tokens_details": {"cached_tokens": 0}})
    if interrupted:
        trace.request({"model": "model", "input": []}, "input", 2)
        (remote_root / "log" / "journal.jsonl").write_text('{"kind":"finish","status":"interrupted"}\n',
                                                          encoding="utf-8")
    remote_trace = calltrace.trace_dir(remote_root)
    logs = tmp_path / "agent-logs"
    logs.mkdir()
    agent = adapter.FreehandAgent(logs, session_root=str(remote_root))
    original = asyncio.CancelledError("original interruption")

    class Environment:
        async def exec(self, command, **_kwargs):
            if command.startswith("bash ") and interrupted:
                raise original
            return types.SimpleNamespace(return_code=0, stdout="", stderr="")

        async def upload_dir(self, *_args):
            pass

        async def upload_file(self, *_args):
            pass

        async def download_dir(self, source, destination):
            shutil.copytree(source, destination)

    run = agent.run("task", Environment(), object())
    if interrupted:
        with pytest.raises(asyncio.CancelledError) as caught:
            asyncio.run(run)
        assert caught.value is original
    else:
        asyncio.run(run)
    published = json.loads((logs / "trajectory.json").read_text(encoding="utf-8"))
    assert harbor_validator.validate(published), harbor_validator.get_errors()
    assert published["extra"]["freehand"]["complete"] is not interrupted
    assert adapter.FreehandAgent.SUPPORTS_ATIF is True
    assert (logs / "harness" / "log" / "journal.jsonl").is_file()
    assert atif.export_trajectory(logs / "harness") == published
    assert remote_trace.is_dir()


def test_harbor_rejected_export_preserves_previous_file(tmp_path, monkeypatch, harbor_validator):
    adapter = importlib.import_module("freehand.integrations.harbor")
    logs = tmp_path / "agent"
    logs.mkdir()
    root, trace = _session(tmp_path)
    _request(trace, "m", [], _message("Done."), {})
    shutil.copytree(root, logs / "harness")
    shutil.copytree(trace.dir, calltrace.trace_dir(logs / "harness"))
    agent = adapter.FreehandAgent(logs)
    previous = logs / "trajectory.json"
    previous.write_bytes(b"previous")
    original = atif.export_trajectory

    def invalid(*args):
        trajectory = original(*args)
        trajectory.pop("agent")
        return trajectory

    monkeypatch.setattr(atif, "export_trajectory", invalid)
    agent._export_trajectory()
    assert previous.read_bytes() == b"previous"
