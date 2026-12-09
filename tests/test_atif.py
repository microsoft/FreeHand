import json
import asyncio
import importlib
import shutil
import sys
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
        "total_steps": 4, "total_prompt_tokens": 220, "total_completion_tokens": 14,
    }
    assert "café" in atif.serialize(trajectory)
    assert atif.serialize(trajectory) == atif.serialize(atif.export_trajectory(root))


def test_usage_totals_include_compaction_and_multiple_inferences_per_request(tmp_path):
    root, trace = _session(tmp_path)
    user = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Summarize."}]}]
    _request(trace, "model", user, _message("Summary."),
             {"input_tokens": 30, "output_tokens": 6, "input_tokens_details": {"cached_tokens": 5}})
    calls = [
        {"input_tokens": 10, "output_tokens": 1, "cached_tokens": 1},
        {"input_tokens": 20, "output_tokens": 5, "cached_tokens": 4},
    ]
    with (root / "log" / "journal.jsonl").open("a", encoding="utf-8") as journal:
        for index, usage in enumerate(calls):
            event = {"ts": 10 + index, "kind": "model_call", "request": 1,
                     "input_tokens": usage["input_tokens"], "output_tokens": usage["output_tokens"],
                     "cached_tokens": usage["cached_tokens"],
                     "usage_reported": {"input_tokens": True, "output_tokens": True, "cached_tokens": True},
                     "purpose": "compaction"}
            journal.write(json.dumps(event) + "\n")
    trajectory = atif.export_trajectory(root)
    agent = next(step for step in trajectory["steps"] if step["source"] == "agent")
    assert agent["llm_call_count"] == 2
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


def test_export_passes_harbor_validator_when_available(tmp_path):
    module = pytest.importorskip("harbor.utils.trajectory_validator")
    root, trace = _session(tmp_path)
    user = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Hi"}]}]
    _request(trace, "model", user, _message("Done."),
             {"input_tokens": 10, "output_tokens": 2, "input_tokens_details": {"cached_tokens": 0}})
    validator = module.TrajectoryValidator()
    assert validator.validate(atif.export_trajectory(root)), validator.get_errors()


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
    assert "total_cached_tokens" not in trajectory["final_metrics"]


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


def test_harbor_collects_sibling_trace_and_publishes_valid_atif(tmp_path, monkeypatch):
    packages = {
        "harbor": types.ModuleType("harbor"),
        "harbor.agents": types.ModuleType("harbor.agents"),
        "harbor.agents.base": types.ModuleType("harbor.agents.base"),
        "harbor.environments": types.ModuleType("harbor.environments"),
        "harbor.environments.base": types.ModuleType("harbor.environments.base"),
        "harbor.models": types.ModuleType("harbor.models"),
        "harbor.models.agent": types.ModuleType("harbor.models.agent"),
        "harbor.models.agent.context": types.ModuleType("harbor.models.agent.context"),
    }
    for package in (packages["harbor"], packages["harbor.agents"], packages["harbor.environments"],
                    packages["harbor.models"], packages["harbor.models.agent"]):
        package.__path__ = []
    packages["harbor.agents.base"].BaseAgent = type("BaseAgent", (), {})
    packages["harbor.environments.base"].BaseEnvironment = type("BaseEnvironment", (), {})
    packages["harbor.models.agent.context"].AgentContext = type("AgentContext", (), {})
    for name, module in packages.items():
        monkeypatch.setitem(sys.modules, name, module)
    adapter = importlib.import_module("freehand.integrations.harbor")

    remote_root, trace = _session(tmp_path / "remote")
    user = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Hi"}]}]
    _request(trace, "model", user, _message("Done."),
             {"input_tokens": 10, "output_tokens": 2, "input_tokens_details": {"cached_tokens": 0}})
    remote_trace = calltrace.trace_dir(remote_root)
    logs = tmp_path / "agent-logs"
    agent = object.__new__(adapter.FreehandAgent)
    agent.logs_dir = logs
    agent.root = str(remote_root)
    agent._context = None

    class Environment:
        async def exec(self, _command):
            return types.SimpleNamespace(return_code=1, stdout="", stderr="")

        async def download_dir(self, source, destination):
            shutil.copytree(source, destination)

    asyncio.run(agent._collect_trajectory(Environment()))
    published = json.loads((logs / "trajectory.json").read_text(encoding="utf-8"))
    atif._validate(published)
    assert adapter.FreehandAgent.SUPPORTS_ATIF is True
    assert (logs / "harness" / "log" / "journal.jsonl").is_file()
    assert remote_trace.is_dir()
