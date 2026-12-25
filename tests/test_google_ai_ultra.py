"""Google Interactions through a Google AI Ultra subscription, against a scripted endpoint."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import socket
import sys
import time
from contextlib import closing
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from fake_providers import FakeChat, FakeInteractions, function_call, model_output, text, thought, use_plan_address
from fakes import expected_prompt, load_runtime, make_session, meta, transcript
from freehand import cli, connections, control, session, snapshots, ui
from freehand.runtime import agent, auth, calltrace, compaction, osutil, providers
from test_anthropic_images import PNG

PROVIDER = "google-ai-ultra"
NEON = "gemini-4-neon"
PATH = "/v1beta/interactions:createPerUserQuota"
IMAGE = {"type": "image", "mime_type": "image/png", "data": base64.b64encode(PNG).decode()}
DATA_URL = "data:image/png;base64," + IMAGE["data"]
DONE = [model_output("done")]


def user(message, *parts):
    return {"type": "user_input", "content": [text(message), *parts]}


def bash(n, command):
    return function_call("bash", n, command=command)


def result(call, value):
    return {"type": "function_result", "call_id": call["id"], "result": value}


def journal(h, kind):
    lines = (h / "log" / "journal.jsonl").read_text(encoding="utf-8").splitlines()
    return [entry for entry in map(json.loads, lines) if entry["kind"] == kind]


def saved(h):
    paths = [h / "transcript.json", h / "config.json", *(h / ".state").glob("*.json"),
             *(h / "log").rglob("*"), *calltrace.trace_dir(h).glob("*")]
    return b"\n".join(p.read_bytes() for p in paths if p.is_file())


def history(a, items):
    a.items = list(items)
    a.save_transcript()
    a.save_meta()


def sign_in(**changes):
    record = {"client_id": "test-client", "access_token": "test-token", "expires_at": time.time() + 3600,
              "refresh_token": "test-refresh", "dpop_key": {"d": "test-private"}, **changes}
    auth.Store().save({"google_ai_ultra": record})


@pytest.fixture
def waits():
    return []


@pytest.fixture
def plan(tmp_path, monkeypatch, isolated_home, waits):
    monkeypatch.setenv("HOME", str(isolated_home))
    monkeypatch.setenv("GEMINI_API_KEY", "paid-key-marker")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setitem(sys.modules, "cryptography", None)
    session.write_settings({"google_ai_ultra_client": {"id": "test-client", "secret": "test-secret"}})
    sign_in()
    srv = FakeInteractions([])
    base = srv.url + "/v1beta"
    resolve = socket.getaddrinfo
    destinations = []

    def local_only(host, port, *args, **kwargs):
        destinations.append((host, port))
        assert (host, int(port)) == srv.httpd.server_address
        return resolve(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", local_only)

    def start(script, model=NEON, **cfg):
        srv.script.extend(script)
        h = make_session(tmp_path, base, provider=PROVIDER, model=model, pricing_per_token=None, **cfg)
        rt = load_runtime(h)
        use_plan_address(monkeypatch, base, rt._providers, providers)
        a = rt.Agent(h)
        a._sleep = waits.append
        a.start()
        return a, srv

    try:
        yield start
    finally:
        srv.close()
    assert all((host, int(port)) == srv.httpd.server_address for host, port in destinations)
    assert srv.paths == [PATH] * len(srv.requests)
    assert "paid-key-marker" not in json.dumps([srv.headers, srv.requests])
    for headers, body in zip(srv.headers, srv.requests):
        assert headers["authorization"] == "Bearer test-token"
        assert not {"dpop", "x-goog-api-key"} & headers.keys()
        assert body["stream"] is True and body["store"] is False
        assert body.keys() <= {"model", "stream", "store", "system_instruction", "tools", "generation_config", "input"}


def test_each_call_sends_the_prompt_tools_and_native_history_in_order(plan):
    first = {**bash(1, "echo first > order"), "signature": "call-sig", "extra": {"z": 2, "a": 1}}
    second = bash(2, "cat order")
    steps = [thought("a+/b==", "Read back the file."), first, second]
    a, srv = plan([steps, DONE], stream=False, parallel_tool_calls=False, service_tier="priority",
                  reasoning_summary="concise", max_output_tokens=4096, context_window=1048576)
    assert a.submit("check") == ("replied", "done")
    for headers, body in zip(srv.headers, srv.requests):
        assert headers["accept"] == "text/event-stream" and headers["content-type"] == "application/json"
        assert headers["user-agent"] == "freehand/" + agent.VERSION
        assert body["model"] == NEON
        assert body["system_instruction"] == a.prompt == expected_prompt(a.h, "an image part")
        assert body["tools"] == agent.tool_specs(a.user)
        assert body["generation_config"] == {"thinking_level": "high", "thinking_summaries": "auto",
                                             "max_output_tokens": 4096}
    one, two = [body["input"] for body in srv.requests]
    assert one == [user("check")]
    assert two[:4] == one + steps
    assert json.dumps(two[2]) == json.dumps(first)
    left, right, meter = two[4:]
    assert left == result(first, left["result"]) and left["result"].startswith("[exit 0,")
    assert right == result(second, right["result"]) and right["result"].startswith("first\n[exit 0,")
    line = meter["content"][0]["text"]
    assert meter == user(line)
    assert re.fullmatch(r"\[harness\] turn 1 \| context 1,000 / 1,048,576 tokens \| total in 1,000 "
                        r"\(cached 800\) out 50 \| \$0\.00 \| \d+\.\d min elapsed", line)
    items = transcript(a.h)
    assert items[:-1] == two + DONE and all("role" not in item for item in items)
    assert meta(a.h)["auth"] == PROVIDER
    assert ui.plan_text(a) == "Using Google AI Ultra plan"


@pytest.mark.parametrize("effort", ["none", "low", "medium", "high", "xhigh", "max", "unlisted", None, ""])
def test_only_configured_generation_options_go_out_and_effort_is_verbatim(plan, effort):
    a, srv = plan([DONE], reasoning_effort=effort, reasoning_summary=None, max_output_tokens=None)
    assert a.submit("go") == ("replied", "done")
    body, = srv.requests
    if effort:
        assert body["generation_config"] == {"thinking_level": effort}
    else:
        assert "generation_config" not in body


def test_a_resumed_session_keeps_signed_steps_when_changing_models_and_back(plan, tmp_path):
    # Effort metadata is indexed by service host, before the test substitutes the loopback address.
    cfg = session.new_config(tmp_path, interactive=False, overrides={"provider": PROVIDER, "reasoning_effort": "max"})
    assert cfg["model"] == NEON and cfg["reasoning_effort"] == "xhigh"
    assert cfg["api_base"] == "https://generativelanguage.googleapis.com/v1beta"
    steps = [thought("A+/9=="), {"type": "future_step", "z": 2, "a": 3}, model_output("one")]
    a, srv = plan([steps, DONE, DONE], reasoning_effort=cfg["reasoning_effort"], status_line=False)
    assert a.submit("first") == ("replied", "one")
    for model in ("gemini-4-carbon", NEON):
        session.apply_run_overrides(cfg, {"model": model})
        (a.h / "config.json").write_text(json.dumps({**cfg, "api_base": srv.url + "/v1beta", "status_line": False}))
        a = type(a)(a.h)
        assert a.start()
        assert a.submit("again") == ("replied", "done")
    assert [r["model"] for r in srv.requests] == [NEON, "gemini-4-carbon", NEON]
    assert [r["generation_config"]["thinking_level"] for r in srv.requests] == ["xhigh", "high", "high"]
    items = transcript(a.h)
    assert items[1:4] == steps
    for body, count in zip(srv.requests, (1, 5, 7)):
        assert json.dumps(body["input"]) == json.dumps(items[:count])


def test_empty_messages_and_unsigned_thoughts_stay_on_disk_only(plan):
    partial = {"type": "thought", "summary": [text("partial")]}
    a, srv = plan([("status", [partial], "incomplete"), DONE], status_line=False)
    old = [user("old"), thought(""), {"type": "user_input", "content": []}, {"type": "model_output"}, thought("ok")]
    history(a, old)
    assert a.submit("more") == ("replied", "done")
    sent = [user("old"), thought("ok"), user("more")]
    note = user('[harness] the model response was cut off: {"reason": "incomplete"}')
    assert [r["input"] for r in srv.requests] == [sent, sent + [note]]
    assert transcript(a.h) == [*old, user("more"), partial, note, *DONE]


def test_turning_off_reasoning_keeps_calls_without_inventing_a_signature(plan):
    call = bash(1, "true")
    a, srv = plan([[thought("private"), call], DONE], keep_reasoning_items=False, status_line=False)
    assert a.submit("go") == ("replied", "done")
    sent = srv.requests[1]["input"]
    assert sent == [user("go"), call, result(call, sent[2]["result"])]
    assert transcript(a.h) == sent + DONE


def test_images_attached_by_the_person_keep_their_order(plan):
    remote = "https://example.invalid/photo.png"
    parts = [{"type": "input_image", "image_url": url} for url in (DATA_URL, remote)]
    a, srv = plan([DONE])
    assert a.submit("look", parts) == ("replied", "done")
    assert srv.requests[0]["input"] == [user("look", IMAGE, {"type": "image", "uri": remote})]


def test_an_image_appended_by_bash_follows_the_calls_and_counts_as_a_view(plan):
    added = user("screen", IMAGE)
    edited = json.dumps({"items": [user("look"), added]})
    call = bash(1, f'cat > "$FREEHAND_SESSION/transcript.json" <<EOF\n{edited}\nEOF')
    a, srv = plan([[thought("sig"), call], DONE], status_line=False)
    assert a.submit("look") == ("replied", "done")
    sent = srv.requests[1]["input"]
    assert sent[:5] == [user("look"), thought("sig"), call, result(call, sent[3]["result"]), added]
    assert sent[5:] == [user("[harness] loaded your edited transcript.json (1 -> 2 items).")]
    edit, = journal(a.h, "transcript_edit")
    assert edit["viewed"] == [{"kb": 0, "w": 4, "h": 4}]


def test_an_image_added_to_a_tool_result_counts_as_a_view(plan):
    old = bash(1, "true")
    edited = [user("look"), old, result(old, [text("ok"), IMAGE]), user("go")]
    command = f'cat > "$FREEHAND_SESSION/transcript.json" <<EOF\n{json.dumps({"items": edited})}\nEOF'
    a, srv = plan([[bash(2, command)], DONE])
    history(a, [user("look"), old, result(old, "ok")])
    assert a.submit("go") == ("replied", "done")
    assert srv.requests[1]["input"][:4] == edited
    edit, = journal(a.h, "transcript_edit")
    assert edit["viewed"] == [{"kb": 0, "w": 4, "h": 4}]


def test_local_images_are_frozen_in_messages_and_results_only(plan, tmp_path):
    a, srv = plan([DONE, DONE])
    path = tmp_path / "work" / "shot.png"
    path.write_bytes(PNG)
    call = bash(1, "true")
    local = {"type": "image", "uri": path.name}
    other = {"type": "model_output", "content": [local]}
    history(a, [user("look", {**local, "resolution": "low"}), call,
                result(call, [text("ok"), {"type": "image", "path": path.name}]), other])
    ref = {"type": "image", "uri": "freehand-image:" + hashlib.sha256(PNG).hexdigest()}
    look = user("look", {**ref, "resolution": "low"})
    assert transcript(a.h) == [look, call, result(call, [text("ok"), ref]), other]
    assert a.submit("go") == ("replied", "done")
    path.write_bytes(b"changed")
    assert a.submit("again") == ("replied", "done")
    for body in srv.requests:
        assert body["input"][:4] == [user("look", {**IMAGE, "resolution": "low"}), call,
                                     result(call, [text("ok"), IMAGE]), other]
    assert transcript(a.h)[0] == look


def test_an_image_outside_the_allowed_directories_is_replaced_with_a_note(plan, tmp_path):
    a, srv = plan([DONE])
    outside = tmp_path.anchor + "outside-freehand.png"
    history(a, [user("look", {"type": "image", "uri": outside})])
    assert a.submit("go") == ("replied", "done")
    note = text("[harness] image not sent: image is outside the working, attachment and temporary directories.")
    assert srv.requests[0]["input"][0] == transcript(a.h)[0] == user("look", note)


def start(index, step):
    return {"event_type": "step.start", "index": index, "step": step}


def delta(index, kind, **parts):
    return {"event_type": "step.delta", "index": index, "delta": {"type": kind, **parts}}


def stop(index, **fields):
    return {"event_type": "step.stop", "index": index, **fields}


def completed(status="completed", **fields):
    return {"event_type": "interaction.completed", "interaction": {"status": status, **fields}}


def stream_error(code, message):
    return {"event_type": "error", "error": {"code": code, "message": message}}


def test_interleaved_steps_keep_start_content_and_join_deltas_by_index(plan):
    call = bash(1, "echo hello")
    events = [
        start(1, model_output("Read")), start(0, thought("a", "Check")), {"event_type": "new.event", "index": "x"},
        delta(0, "thought_summary", content=text(" the")), delta(1, "text", text="ing"),
        delta(0, "thought_summary", content=text(" file.")), delta(0, "thought_summary", content=IMAGE),
        delta(0, "thought_signature", signature="b"), delta(1, "future"), delta(1, "text", text="."),
        start(3, bash(2, "true")), start(2, function_call("bash", 1)),
        delta(2, "arguments_delta", arguments='{"comm'), delta(0, "thought_signature", signature="c"),
        delta(2, "arguments_delta", arguments='and":"echo '), stop(1), stop(0), stop(3),
        delta(2, "arguments_delta", arguments='hello"}'), stop(2), completed("requires_action"),
    ]
    a, srv = plan([("events", events), DONE])
    shown = []
    a.stream_listener = lambda kind, data: shown.append((kind, data.get("delta")))
    assert a.submit("go") == ("replied", "done")
    summary = {**thought("abc"), "summary": [text("Check the file."), IMAGE]}
    assert srv.requests[1]["input"][1:5] == [summary, model_output("Reading."), call, bash(2, "true")]
    assert [s for kind, s in shown if kind == "response.output_text.delta"][:3] == ["Read", "ing", "."]
    assert [r["text"] for r in journal(a.h, "reasoning")] == ["Check the file."]


@pytest.mark.parametrize("broken", [
    ("cut", [thought("cut", "lost"), model_output("partial"), bash(1, "false")]),
    ("events", [start(0, model_output("partial")), stop(0), "[DONE]"]),
    ("events", [start(0, model_output("partial")), "bad json", stop(0), completed()]),
    ("events", [start(0, model_output("partial")), stop(0), completed("failed")]),
    ("events", [start(0, model_output("partial")), stream_error("malformed_function_call", "bad")]),
    ("events", [delta(0, "text", text="partial"), completed()]),
    ("events", [start(0, model_output("a")), stop(0), start(0, bash(1, "false")), completed("requires_action")]),
    ("events", [start(0, model_output("a")), stop(0), delta(0, "text", text="b"), completed()]),
    ("events", [start(0, bash(1, "false")), {"event_type": "step.stop"}, completed("requires_action")]),
    ("events", [start(0, bash(1, "false")), stop(0.9), completed("requires_action")]),
    ("events", [start(0, bash(1, "false")), {"event_type": "error", "error": {}}, stop(0), completed()]),
    ("events", [start(0, function_call("bash", 1)), delta(0, "arguments_delta", arguments='{"command": "fal'),
                delta(0, "arguments_delta", arguments=None), delta(0, "arguments_delta", arguments='se"}'), stop(0),
                completed("requires_action")]),
    ("error", 200, {"status": "completed"}),
    ("error", 200, {"status": "completed", "output": [bash(1, "false")], "_calls": {}}),
])
def test_an_interrupted_or_failed_stream_retries_the_original_input(plan, broken, waits):
    a, srv = plan([broken, DONE], stream_max_retries=1, status_line=False)
    assert a.submit("go") == ("replied", "done")
    assert [r["input"] for r in srv.requests] == [[user("go")]] * 2 and len(waits) == 1
    assert transcript(a.h) == [user("go"), *DONE]
    assert not journal(a.h, "reasoning") and meta(a.h)["bash_calls"] == 0


@pytest.mark.parametrize("status", ["completed", "requires_action", "incomplete", "requires_continuation"])
def test_only_finished_calls_run_even_when_the_reply_is_incomplete(plan, status):
    good, open_call = bash(1, "echo yes"), bash(2, "echo no")
    events = [start(0, good), stop(0), start(1, open_call), completed(status)]
    a, srv = plan([("events", events), DONE], status_line=False)
    assert a.submit("go") == ("replied", "done")
    sent = srv.requests[1]["input"]
    assert sent[1:3] == [good, open_call] and meta(a.h)["bash_calls"] == 1
    assert sent[3] == result(good, sent[3]["result"]) and sent[3]["result"].startswith("yes\n")
    assert sent[4] == result(open_call, "the response was cut off before this call was complete; it was not run")
    notes = [user('[harness] the model response was cut off: ' + json.dumps({"reason": status}))]
    assert sent[5:] == (notes if status in ("incomplete", "requires_continuation") else [])


@pytest.mark.parametrize("raw, explanation", [
    ('{"command":', "bash: arguments are not valid JSON ("),
    ('["echo no"]', "bash: arguments must be a JSON object; nothing was run"),
    ("", "bash: missing or invalid argument(s) command; nothing was run"),
])
def test_invalid_arguments_get_a_result_but_never_run_or_leak_into_history(plan, raw, explanation):
    call = function_call("bash", 1)
    events = [start(0, bash(1, "echo no")), delta(0, "arguments_delta", arguments=raw), stop(0), completed()]
    a, srv = plan([("events", events), DONE])
    assert a.submit("go") == ("replied", "done")
    sent = srv.requests[1]["input"]
    assert sent[1] == call and sent[2] == result(call, sent[2]["result"])
    assert sent[2]["result"].startswith(explanation) and meta(a.h)["bash_calls"] == 0
    assert transcript(a.h)[1:3] == sent[1:3]
    assert b'"_calls"' not in saved(a.h) and '"_calls"' not in json.dumps(srv.requests)


@pytest.mark.parametrize("stage", ["before", "thought", "text", "call"])
def test_stop_keeps_just_the_reply_text_already_shown(plan, tmp_path, monkeypatch, stage):
    a, srv = plan([])
    # The display owns the partial reply. Keep snapshots and the cross-window watcher out of this turn.
    monkeypatch.setattr(control.Controller, "watch", lambda self: None)
    a.add_user_context("earlier")
    screen = control.Controller(a.h, tmp_path / "work")
    gate = snapshots.CheckpointGate(screen.snaps, lambda commit: None)
    gate.finish(None)
    monkeypatch.setattr(screen.snaps, "checkpoint_async", lambda *args, **kwargs: gate)

    def answer(body):
        if stage == "before":
            screen.agent.cancel()
            return "events", []
        return [{"thought": thought("sig", "thinking"), "text": model_output("seenmore"),
                 "call": bash(1, "false")}[stage], model_output("later")]

    def stop_here(event):
        if event["type"] == {"thought": "reasoning", "text": "text", "call": "block_end"}.get(stage):
            screen.agent.cancel()

    srv.script.append(answer)
    screen.listeners.append(stop_here)
    screen.turn("stop", [])
    assert len(srv.requests) == 1 and journal(a.h, "interrupt")
    kept = [model_output("seen")] if stage == "text" else []
    assert transcript(a.h) == [user("earlier"), user("stop"), *kept]
    assert meta(a.h)["bash_calls"] == 0


def test_stop_during_bash_closes_every_open_call(plan, monkeypatch):
    calls = [bash(1, "true"), bash(2, "true")]
    original, srv = plan([calls, DONE])
    a = agent.Agent(original.h)
    a.start()

    def cancel(proc, timeout):
        a.cancel()
        return proc.wait(timeout=timeout)

    monkeypatch.setattr(osutil, "wait", cancel)
    with pytest.raises(agent.Cancelled):
        a.submit("go")
    assert a.submit("again") == ("replied", "done")
    results = [result(call, "[interrupted by the user before this finished]") for call in calls]
    assert srv.requests[1]["input"] == [user("go"), *calls, *results,
                                        user("[harness] the user interrupted your previous turn."), user("again")]


@pytest.mark.parametrize("between, answered", [([], 1), ([thought("sig")], 0)])
def test_restart_repairs_a_crash_partway_through_parallel_calls(plan, between, answered):
    a, srv = plan([DONE])
    calls = [bash(1, "true"), bash(2, "false")]
    old = [user("go"), calls[0], *between, calls[1], *(result(call, "ok") for call in calls[:answered])]
    history(a, old + [user("[harness] turn 1")])
    assert type(a)(a.h).run() == 0
    stopped = "[harness] this tool call has no result: the agent process stopped before it returned"
    missing = [{**result(call, stopped), "is_error": True} for call in calls[answered:]]
    note = user(f"[harness] {len(missing)} tool call(s) had no result because the agent process stopped before they "
                "returned; each got an error result. Re-run them if still needed.")
    assert srv.requests[0]["input"] == [*old, *missing, user("[harness] turn 1"), note]


@pytest.mark.parametrize("model, plain, cached, output", [
    (NEON, 3, 0.15, 15), ("gemini-4-hydrogen", 1.5, 0.075, 7.5), ("gemini-helium", 1.5, 0.075, 7.5),
    ("gemini-3.5-flash-lite", 0.30, 0.03, 2.5), ("gemini-flash-lite-latest", 0.30, 0.03, 2.5),
])
def test_each_model_counts_cached_input_and_thinking_at_its_own_rates(plan, model, plain, cached, output):
    a, srv = plan([DONE] * 3, model=model, context_window=session.context_window(model))
    assert a.submit("go") == ("replied", "done")
    assert "context 1,000 / 1,048,576 tokens" in transcript(a.h)[-1]["content"][0]["text"]
    m = meta(a.h)
    assert m["cost_known"] and m["cost_usd"] == pytest.approx((200 * plain + 800 * cached + 50 * output) / 1e6)
    assert m["reasoning_tokens"] == 20 and m["cache_write_tokens"] == 0
    # Isolate the rates: one blended price alone cannot distinguish a cache discount from cheaper output.
    srv.usage = {"total_input_tokens": 1000, "total_tokens": 1000}
    assert a.submit("uncached") == ("replied", "done")
    srv.usage = {"total_input_tokens": 1000, "total_cached_tokens": 1000, "total_tokens": 1000}
    assert a.submit("cached") == ("replied", "done")
    costs = [r["cost_usd"] for r in journal(a.h, "model_call")]
    assert costs[1:] == pytest.approx([plain / 1000, cached / 1000])
    assert [r["model"] for r in srv.requests] == [model] * 3


TOTAL = {"total_input_tokens": 400, "total_output_tokens": 7, "total_thought_tokens": 3, "total_tokens": 410}


@pytest.mark.parametrize("end", [
    [stop(0, usage=TOTAL)],
    [stop(0), {"event_type": "interaction.status_update", "usage": TOTAL}],
    [stop(0, metadata={"total_usage": TOTAL})],
])
def test_a_complete_running_total_can_stand_in_for_missing_final_usage(plan, end):
    events = [start(0, model_output("ok")), delta(0, "text", text="."), *end, completed()]
    a, _ = plan([("events", events)])
    assert a.submit("go") == ("replied", "ok.")
    m = meta(a.h)
    assert m["cost_known"] and m["last_context_tokens"] == 400
    assert m["input_tokens"] == 400 and m["output_tokens"] == 10 and m["reasoning_tokens"] == 3


@pytest.mark.parametrize("last", [stop(0), stop(0, step_usage=TOTAL), stop(0, usage={**TOTAL, "total_tokens": 500})])
def test_stale_or_inconsistent_usage_preserves_context_and_checkpoint_but_hides_cost(plan, last):
    events = [start(0, model_output("ok")), {"event_type": "interaction.status_update", "usage": TOTAL},
              delta(0, "text", text="."), last, completed()]
    a, srv = plan([DONE, ("events", events)], compaction={"enabled": True}, max_cost_usd=1)
    assert a.submit("go") == ("replied", "done")
    checkpoint = meta(a.h)["compaction_usage"]
    assert a.submit("more") == ("replied", "ok.")
    line = transcript(a.h)[-1]["content"][0]["text"]
    assert "context 1,000 tokens | total in 1,000 (cached 800) out 50" in line and "$" not in line
    assert meta(a.h)["compaction_usage"] == checkpoint and not meta(a.h)["cost_known"]
    assert a.submit("again")[0] == "stopped_max_cost" and len(srv.requests) == 2


def error(status, message, code="invalid_request", **fields):
    return "error", status, {"error": {"code": code, "message": message, **fields}}


def edit(a):
    old = [user("original"), thought("signed"), model_output("old answer")]
    history(a, old)
    (a.h / "transcript.json").write_text(json.dumps({"items": [old[1], user("edited")]}))
    return old


def test_a_rejected_edit_restores_the_last_accepted_history_and_explains_why(plan):
    bad = error(400, "Invalid step.", details=[{"field": "internal"}])
    a, srv = plan([bad, DONE])
    old = edit(a)
    assert a.submit("go") == ("replied", "done")
    first, retry = [body["input"] for body in srv.requests]
    assert first[:2] == [thought("signed"), user("edited")]
    assert first[2:] == [user("[harness] loaded your edited transcript.json (3 -> 2 items)."), user("go")]
    assert retry[:len(old)] == old and transcript(a.h)[:len(retry)] == retry
    note = retry[-1]["content"][0]["text"]
    assert retry[-1] == user(note)
    prefix = "[harness] the API rejected your edited transcript (HTTP 400); the last accepted transcript was restored. "
    assert note.startswith(prefix + "Error: ")
    assert json.loads(note.split("Error: ", 1)[1]) == error(400, "Invalid step.")[2]


def quota(**values):
    return [{"@type": "type.googleapis.com/google.rpc.QuotaFailure",
             "violations": [{"quotaId": name, "quotaValue": value} for name, value in values.items()]}]


@pytest.mark.parametrize("failure, explanation", [
    (error(400, "Invalid thinking_level."), "thinking_level"),
    (error(400, "Unsupported thinking level."), "thinking level"),
    (error(400, "thinking_level 'max' isn't supported for this request."), "HTTP 400"),
    (error(400, "User location is not supported."), "refused the request (HTTP 403): User location"),
    (error(400, "Model not supported for per-user quota."), "Pick another model"),
    (error(400, "This model isn't supported for this request."), "Pick another model"),
    (error(404, "Unknown model.", "model_not_found"), "Pick another model"),
    (error(429, "Rate limit exceeded for model X (limit: 0 requests per day)", 429), "Pick another model"),
    (error(429, "Unavailable.", 429, details=quota(RequestsPerDay="0")), "Pick another model"),
    (error(429, "Please upgrade your tier.", 429), "Pick another model"),
])
def test_an_effort_or_eligibility_error_preserves_the_pending_edit_and_thoughts(plan, failure, explanation, waits):
    a, srv = plan([failure])
    edit(a)
    status, message = a.submit("continue")
    assert status == "error" and explanation in message and not waits
    body, = srv.requests
    assert transcript(a.h) == body["input"] and body["input"][:2] == [thought("signed"), user("edited")]
    assert meta(a.h)["transcript_edit_pending"]


DENIED = {"error": {"code": 403, "status": "PERMISSION_DENIED", "message": "No subscription."}}


@pytest.mark.parametrize("status, body", [
    (403, {"error": {"code": "permission_denied", "message": "No subscription."}}),
    (403, DENIED), (403, [DENIED]), (403, "event: error\ndata: " + json.dumps(DENIED) + "\n\n"),
    (403, "No subscription."), (200, DENIED),
])
def test_all_error_envelopes_report_the_same_refusal_without_falling_back(plan, status, body):
    a, srv = plan([("error", status, body)])
    assert a.submit("go") == ("error", "Google refused this account for the AI Ultra plan (HTTP 403): "
                              "No subscription. The plan works only with a personal account that has its "
                              "own Google AI Ultra subscription.")
    assert len(srv.requests) == 1


@pytest.mark.parametrize("failure, explanation", [
    (error(401, "Expired.", 401),
     "did not accept the sign-in (HTTP 401): Expired. Run `freehand login google-ai-ultra`"),
    (error(404, "Method not found.", "not_found"), "Google may not have approved this app yet"),
    (("error", 404, "<html><title>Error 404 (Not Found)!!1</title><p>No such URL.</html>"),
     "answered HTTP 404: Error 404 (Not Found)!!1. Google may"),
    (error(402, "Unpaid.", "payment_required"), "refused this account for the AI Ultra plan (HTTP 402): Unpaid."),
    (error(403, "Missing.", 403, details=[{"reason": "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}]), "allow access"),
    (error(403, "OAuth client is not authorized.", 403), "not available in Freehand at the moment"),
    (error(403, "Disabled.", 403, details=[{"reason": "SERVICE_DISABLED"}]), "not available in Freehand at the moment"),
])
def test_access_errors_end_the_turn_with_a_specific_explanation(plan, failure, explanation, waits):
    a, srv = plan([failure])
    status, message = a.submit("go")
    assert status == "error" and explanation in message
    assert len(srv.requests) == 1 and not waits


@pytest.mark.parametrize("failure, reset", [
    (error(429, "You've reached your monthly coding allowance.", 429, details=quota(RequestsPerDay=0)), ""),
    (error(429, "You reached today's usage limit.", 429) + ({"Retry-After": "30"},), ""),
    (error(429, "Rate limit exceeded (tokens per month)", 429), ""),
    (error(429, "Too many calls.", 429, details=quota(RequestsPerMonth=100)), ""),
    (error(429, "Too many calls.", 429, details=quota(TokensPerWeek=100)), ""),
    (error(429, "Too many calls.", 429, details=quota(RequestsPerMinute=0, RequestsPerDay=100)), ""),
    (error(429, "Exhausted.", "quota_exceeded"), ""),
    (error(429, "Slow down.", 429) + ({"Retry-After": "300"},), " It resets in about 5 minutes."),
    (error(429, "Slow down.", 429) + ({"Retry-After": "10800"},), " It resets in about 3 hours."),
])
def test_a_used_up_allowance_stops_without_waiting_or_switching_to_a_key(plan, failure, reset, waits):
    a, srv = plan([failure])
    status, message = a.submit("go")
    assert status == "stopped_usage_limit" and "allowance for other apps is used up" in message
    assert message.endswith(reset) and ("resets in about" in message) == bool(reset)
    assert len(srv.requests) == 1 and not waits


def test_an_upgrade_hint_with_a_retry_time_is_a_short_limit(plan, waits):
    a, _ = plan([error(429, "Please upgrade your tier. Please retry in 5s.", 429), DONE])
    assert a.submit("go") == ("replied", "done")
    assert waits == [15]


@pytest.mark.parametrize("status, headers, count, delay", [
    (429, {}, 3, 15), (429, {"Retry-After": "17"}, 3, 17),
    (503, {}, 2, None), (503, {"Retry-After": "7"}, 6, 7),
])
def test_retries_obey_both_limits_and_retry_after(plan, waits, status, headers, count, delay):
    failure = error(status, "Busy.", status) + (headers,)
    a, srv = plan([failure] * count, request_max_retries=1, stream_max_retries=2)
    assert a.submit("go")[0] == "error"
    assert len(srv.requests) == count and len(waits) == count - 1
    assert len(calltrace.Reader(calltrace.trace_dir(a.h)).requests) == count
    if delay is not None:
        assert waits == [delay] * (count - 1)


def test_disabling_loop_retries_prevents_all_waits_and_repeats(plan, waits, monkeypatch):
    a, srv = plan([error(429, "Busy.", 429)], request_max_retries=0, stream_max_retries=0)
    monkeypatch.setattr(time, "sleep", waits.append)
    assert a.submit("go")[0] == "error"
    assert not waits and len(srv.requests) == 1


@pytest.mark.parametrize("code, expected, detail", [
    (400, "error", "HTTP 400"), ("invalid_request", "error", "HTTP 400"),
    ("permission_denied", "error", "HTTP 403"), ("quota_exceeded", "stopped_usage_limit", "allowance"),
    ("request_entity_too_large", "context_full", "context"), ("content_too_large", "context_full", "context"),
    ("payload_too_large", "context_full", "context"), ("uri_too_long", "error", "HTTP 414"),
    ("request_uri_too_long", "error", "HTTP 414"), ("unprocessable_entity", "error", "HTTP 422"),
    ("unprocessable_content", "error", "HTTP 422"), ("request_timeout", "replied", "done"),
])
def test_stream_errors_follow_the_http_rules_even_for_status_names(plan, code, expected, detail, waits):
    events = [start(0, model_output("discard")), stream_error(code, "Rejected.")]
    a, srv = plan([("events", events), DONE])
    status, message = a.submit("go")
    assert status == expected and detail in message
    assert len(srv.requests) == (2 if expected == "replied" else 1)
    assert len(waits) == len(srv.requests) - 1 and "discard" not in json.dumps(transcript(a.h))


@pytest.mark.parametrize("blocked", [
    error(400, "Blocked.", "safety"),
    ("events", [start(0, model_output("discard")), stop(0), start(1, bash(1, "false")), stop(1),
                stream_error("recitation", "Blocked.")]),
])
def test_a_block_discards_the_reply_but_accepts_the_edit_and_keeps_the_meter(plan, blocked):
    a, srv = plan([DONE, blocked])
    assert a.submit("first") == ("replied", "done")
    before = meta(a.h)
    edit(a)
    status, message = a.submit("again")
    assert status == "stopped_refusal" and "declined" in message and len(srv.requests) == 2
    assert transcript(a.h) == srv.requests[-1]["input"] and user("edited") in transcript(a.h)
    after = meta(a.h)
    assert not after["transcript_edit_pending"] and not after["bash_calls"] and after["cost_known"]
    assert after["cost_usd"] == before["cost_usd"] and after["last_context_tokens"] == before["last_context_tokens"]


def test_rejected_images_are_removed_from_messages_and_results_with_an_explanation(plan):
    a, srv = plan([error(400, "Invalid image data."), DONE])
    call = bash(1, "true")
    history(a, [user("look", IMAGE), call, result(call, [text("keep"), IMAGE])])
    assert a.submit("go") == ("replied", "done")
    before, after = [r["input"] for r in srv.requests]
    assert before[0] == user("look", IMAGE) and before[2]["result"] == [text("keep"), IMAGE]
    removed = text("[harness] an attached image was removed because the API rejected it as invalid image data]")
    assert after[:-1] == [user("look", removed), call, result(call, [text("keep"), removed]), user("go")]
    assert "the API rejected an attached image (HTTP 400)" in after[-1]["content"][0]["text"]
    assert transcript(a.h)[:len(after)] == after


def test_removing_images_leaves_the_history_before_a_compaction_as_it_was():
    call = bash(1, "true")
    old = [user("look", IMAGE), result(call, [IMAGE])]
    kept = [item.copy() for item in old]
    assert providers.GoogleInteractions().strip_images(kept) == 2
    assert kept[1]["result"][0]["type"] == "text"
    assert old == [user("look", IMAGE), result(call, [IMAGE])]


@pytest.mark.parametrize("again", [False, True])
def test_a_bad_signature_drops_only_thoughts_and_retries_once(plan, again):
    bad = error(400, "Invalid thought signature.")
    a, srv = plan([bad, bad if again else DONE])
    call = {**bash(1, "true"), "signature": "keep"}
    history(a, [user("look"), thought("bad"), call, result(call, "ok"), thought("older")])
    assert a.submit("go")[0] == ("error" if again else "replied")
    before, after = [r["input"] for r in srv.requests]
    assert thought("bad") in before
    assert after[:-1] == [user("look"), call, result(call, "ok"), user("go")]
    assert "the API rejected earlier reasoning items (HTTP 400)" in after[-1]["content"][0]["text"]
    assert transcript(a.h)[:len(after)] == after


@pytest.mark.parametrize("overflow, keep, expected", [
    (False, 500, "replied"), (True, 200, "replied"), (True, 500, "context_full"),
])
def test_compaction_summarizes_tool_history_once_and_keeps_whole_replies(plan, overflow, keep, expected):
    earlier, left, right = bash(1, "cat old"), bash(2, "one"), bash(3, "two")
    old = [user("task"), thought("secret"), model_output("checking"), earlier, result(earlier, "output" * 2000)]
    group = [thought("recent"), model_output("progress"), left, right, result(left, "a"), result(right, "b" * 1200)]
    recent = user("next" + "z" * 2400)
    # A cut inside a turn also summarizes its prefix. Leave just one turn in that case.
    prefix = old + ([recent] if keep == 500 else [user("[harness] turn 1")])
    full = error(400, "input token count 1200000 exceeds the maximum")
    script = ([full] if overflow else []) + [[model_output("checkpoint")], DONE if expected == "replied" else full]
    a, srv = plan(script, compaction={"enabled": True, "threshold_tokens": 500000 if overflow else 2000,
                                     "keep_recent_tokens": keep})
    history(a, prefix + group)
    assert a.submit("go")[0] == expected
    assert len(srv.requests) == len(script)
    summary, retry = srv.requests[-2:]
    assert "tools" not in summary and retry["tools"] == a.tools
    content = summary["input"][0]["content"][0]["text"]
    assert "[Assistant]: checking" in content and "[Assistant tool call]: bash(" in content and "cat old" in content
    assert "[Tool result]: output" in content and "secret" not in content
    note = retry["input"][0]["content"][0]["text"]
    assert note.startswith(compaction.PREFIX) and "checkpoint" in note and note.endswith(compaction.SUFFIX)
    kept = ([recent] if keep == 500 else []) + group + [user("go")]
    assert retry["input"] == [user(note), *kept]


def test_thoughts_rejected_after_compaction_are_removed_without_a_second_summary(plan):
    script = [[model_output("checkpoint")], error(400, "Invalid thought signature."), DONE]
    a, srv = plan(script, compaction={"enabled": True, "threshold_tokens": 2000, "keep_recent_tokens": 500},
                  status_line=False)
    recent = [user("next" + "z" * 2400), thought("recent"), model_output("progress")]
    history(a, [user("task"), model_output("old" * 4000), *recent])
    assert a.submit("go") == ("replied", "done")
    _, rejected, repaired = [r["input"] for r in srv.requests]
    assert thought("recent") in rejected
    assert repaired[:-1] == [step for step in rejected if step["type"] != "thought"]
    assert "the API rejected earlier reasoning items (HTTP 400)" in repaired[-1]["content"][0]["text"]


def test_conversion_keeps_images_and_call_ids_but_omits_thoughts():
    ref = "freehand-image:" + "a" * 64
    image = {"type": "image", "uri": ref}
    first, second = bash(1, "ls"), bash(2, "pwd")
    items = [user("look", IMAGE), thought("sig"), model_output("ok"), first, second, result(first, "one"),
             result(second, [text("two"), image]), user("[harness] turn 1")]
    converted = providers.interactions_to_responses(items)
    for step, call in zip(converted[2:4], [first, second]):
        assert json.loads(step["arguments"]) == call["arguments"]
        step["arguments"] = json.dumps(call["arguments"])
    assert converted == [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "look"},
                                                       {"type": "input_image", "image_url": DATA_URL}]},
        {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "ok"}]},
        {"type": "function_call", "name": "bash", "call_id": first["id"], "arguments": '{"command": "ls"}'},
        {"type": "function_call", "name": "bash", "call_id": second["id"], "arguments": '{"command": "pwd"}'},
        {"type": "function_call_output", "call_id": first["id"], "output": "one"},
        {"type": "function_call_output", "call_id": second["id"], "output": "two"},
        {"type": "message", "role": "user", "content": [{"type": "input_image", "image_url": ref}]},
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "[harness] turn 1"}]},
    ]


def test_titles_rewind_and_context_distinguish_notes_from_user_messages(plan):
    a, _ = plan([])
    call = bash(1, "echo hello")
    items = [user("[harness] hello"), user("<context>work</context>\nhello"), thought("sig", "think"),
             model_output("checking"), call, result(call, "answer")]
    history(a, items)
    assert session.first_user_text(a.h) == "hello"
    assert ui.Interactive.cut_point(SimpleNamespace(agent=a), None, "hello", 0) == 1
    summaries = [control.item_summary(item) for item in transcript(a.h)]
    assert [s["kind"] for s in summaries] == ["note", "user", "reasoning", "assistant", "call", "result"]
    assert [s["preview"] for s in summaries[2:]] == ["think", "checking", "echo hello", "answer"]


def test_steps_the_model_wrote_in_another_shape_are_still_read(plan):
    call = bash(1, "true")
    assert control.item_summary({**call, "arguments": ["true"]})["preview"] == "['true']"
    assert ui.user_item_text({"type": "user_input", "content": "[harness] turn 1"}) == ""
    output, = providers.interactions_to_responses([result(call, {"lines": 2})])
    assert output["output"] == '{"lines": 2}'


def test_check_runs_bash_and_streams_without_fetching_a_model_list(plan, capsys):
    _, srv = plan([[bash(1, "echo freehand-check")], DONE])
    assert cli.main(["check", "--provider", PROVIDER, "--api-base", srv.url + "/v1beta", "--model", NEON]) == 0
    assert "All checks passed." in capsys.readouterr().out
    assert srv.paths == [PATH, PATH]


@pytest.mark.parametrize("setting, value", [
    ("api_base", "/elsewhere"), ("gateway", {"api_base": "/gateway"}), ("auth", "api_key"),
    ("api_key_env", "GEMINI_API_KEY"), ("request_extra", {"store": True}), ("model", "gemini-2.5-pro"),
])
def test_incompatible_settings_are_refused_before_any_request(plan, setting, value):
    a, srv = plan([])
    if setting == "api_base":
        value = srv.url + value
    if setting == "gateway":
        value = {"api_base": srv.url + "/gateway"}
    a.cfg[setting] = value
    status, message = a.submit("go")
    assert status == "error" and message == session.credentials_problem(a.cfg)
    if setting == "model":
        assert message.startswith(f"{value} is not available on the Google AI Ultra plan. Choose one of:")
        assert NEON in message
    else:
        assert message == ("The Google AI Ultra plan works only with its own sign-in at Google's plan address. "
                           f"Remove {setting} from this connection.")
    assert not srv.paths


@pytest.mark.parametrize("problem, message", [
    ("no client", "needs a Google client ID"), ("signed out", "Not signed in with a Google AI Ultra plan"),
    ("missing token", "Not signed in with a Google AI Ultra plan"),
    ("damaged token", "Not signed in with a Google AI Ultra plan"), ("expired", "sign-in has ended"),
    ("changed client", "Google client ID has changed"),
])
def test_an_unusable_sign_in_never_uses_an_api_key(plan, problem, message):
    a, srv = plan([])
    assert session.credentials_problem({"provider": PROVIDER}) is None
    if problem == "no client":
        session.write_settings({})
    elif problem == "signed out":
        auth.Store().save({})
    elif problem == "missing token":
        sign_in(access_token="")
    elif problem == "damaged token":                # an HTTP header error would quote it in the trace
        sign_in(access_token="test-token\n")
    elif problem == "expired":
        sign_in(expires_at=time.time() - 1)
    else:
        sign_in(client_id="old-client")
    status, reason = a.submit("go")
    assert status == "error" and message in reason and not srv.paths
    assert session.credentials_problem({"provider": PROVIDER}) == reason
    if problem != "no client":
        assert "freehand login google-ai-ultra" in reason


def test_a_gateway_in_the_settings_does_not_take_over_the_plan(plan, tmp_path):
    _, srv = plan([])
    session.write_settings({"provider": PROVIDER, "gateway": {"api_base": srv.url, "api_key_env": "GEMINI_API_KEY"}})
    cfg = session.new_config(tmp_path, interactive=False)
    assert cfg["provider"] == PROVIDER and cfg["api_key_env"] is None
    assert "Remove gateway from this connection." in session.credentials_problem(cfg)


def test_a_saved_plan_connection_with_a_gateway_is_refused_instead_of_using_its_key(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "paid-key-marker")
    gateway = {"api_base": "https://gateway.invalid", "api_key_env": "GEMINI_API_KEY"}
    session.write_settings({"connections": {
        "plan": {"name": "Plan", "config": {"provider": PROVIDER, "gateway": gateway}}}})
    for use in (lambda: connections.picker_config("plan", tmp_path),
                lambda: connections.session_route("plan", NEON, tmp_path)):
        with pytest.raises(ValueError, match="Remove gateway from this connection"):
            use()


@pytest.mark.parametrize("provider", ["openai-responses", "openai-chat", "anthropic"])
def test_a_conversation_does_not_move_to_another_connection(plan, provider):
    a, _ = plan([DONE])
    assert a.submit("go") == ("replied", "done")
    before, cfg = transcript(a.h), dict(a.cfg)
    with pytest.raises(ValueError, match="cannot move from google-ai-ultra"):
        connections.move_session(a, {"provider": provider, "model": "other", "connection_id": "other"}, [])
    assert transcript(a.h) == before and a.cfg == cfg and a.provider.name == PROVIDER


@pytest.mark.parametrize("setting", [{"api_key_env": "GEMINI_API_KEY"}, {"auth": "none"}])
def test_listing_the_models_sends_no_request(plan, setting, capsys):
    a, srv = plan([])
    session.write_settings({"provider": PROVIDER, "api_base": a.cfg["api_base"], **setting})
    names = list(providers.GoogleInteractions.MODELS)
    assert ui.list_models({**a.cfg, **setting}) == names
    assert cli.main(["models"]) == 0 and capsys.readouterr().out.split() == names
    assert not srv.paths


def test_a_redirect_does_not_forward_the_token(plan):
    a, srv = plan([("error", 302, "", {"Location": "/other"})])
    assert a.submit("go")[0] == "error"
    assert srv.paths == [PATH]


def test_a_model_refresh_keeps_to_the_address_it_was_started_for(plan, monkeypatch):
    a, _ = plan([])
    openai = {"provider": "openai-responses", "api_base": "https://api.openai.com/v1", "model": "gpt-6.1-sol"}
    screen, asked = SimpleNamespace(agent=SimpleNamespace(cfg=dict(openai))), []

    def switch_meanwhile(self):
        screen.agent.cfg.update(a.cfg)               # the person picks the plan while the token is renewed
        return "chat-token"

    monkeypatch.setattr(ui, "plan_signs", lambda cfg: cfg["provider"] == "openai-responses")
    monkeypatch.setattr(auth.Store, "access_token", switch_meanwhile)
    monkeypatch.setattr(session, "refresh_models", lambda token, base: asked.append(base))
    monkeypatch.setattr(ui, "threading", SimpleNamespace(Thread=lambda target, **kwargs: SimpleNamespace(start=target)))
    ui.Interactive.refresh_models_later(screen)
    assert asked == [openai["api_base"]]


def test_terminal_model_refresh_never_sends_a_chatgpt_token_to_google(plan, monkeypatch):
    a, srv = plan([DONE])
    expires = time.time() + 3600
    chat = {"access_token": "chat-marker", "refresh_token": "refresh", "expires_at": expires, "plan_usage": True}
    auth.Store().save({"active": "local", "accounts": {"local": chat},
                       "google_ai_ultra": {"client_id": "test-client", "access_token": "test-token",
                                           "expires_at": expires}})
    # Finish the background refresh before inspecting the fake's GET log.
    def immediate(target, **kwargs):
        return SimpleNamespace(start=target)

    monkeypatch.setattr(ui, "threading", SimpleNamespace(Thread=immediate))
    ui.Interactive.refresh_models_later(SimpleNamespace(agent=a))
    assert a.submit("go") == ("replied", "done")
    assert srv.paths == [PATH] and "chat-marker" not in json.dumps([srv.headers, srv.requests])


def test_a_valid_token_needs_no_crypto_package_and_secrets_stay_out_of_session_data(plan, tmp_path):
    cmd = "if env | grep -Eq 'test-(client|secret)'; then echo leaked; else echo clean; fi"
    a, srv = plan([[bash(1, cmd)], DONE])
    assert a.run() == 0
    assert srv.requests[1]["input"][2]["result"].startswith("clean\n")
    trace = calltrace.Reader(calltrace.trace_dir(a.h))
    assert [trace.body(n) for n in trace.requests] == srv.requests
    settings = session.read_settings()
    created = session.create(tmp_path, interactive=False, project=False, overrides={"provider": PROVIDER})
    profiles = connections.materialize({**settings, "provider": PROVIDER})["connections"]
    data = saved(a.h) + (created / "config.json").read_bytes() + json.dumps(profiles).encode()
    for marker in (b"test-client", b"test-secret", b"test-private", b"test-refresh", b"test-token"):
        assert marker not in data


def test_the_gemini_preset_keeps_its_key_and_address_beside_the_plan(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "key-marker")
    session.write_settings({"google_ai_ultra_client": {"id": "test-client"}})
    sign_in()
    preset = session.SERVICES["gemini"]
    base = urlsplit(preset["api_base"]).path
    with closing(FakeChat([{"content": "ok"}])) as srv:
        h = make_session(tmp_path, srv.url + base, provider=preset["provider"], model=preset["model"],
                         api_key_env=preset["api_key_env"])
        a = agent.Agent(h)
        a.start()
        assert a.submit("go") == ("replied", "ok")
    assert srv.paths == [base + "/chat/completions"]
    assert srv.headers[0]["authorization"] == "Bearer key-marker"
