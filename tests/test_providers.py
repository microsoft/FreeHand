"""Anthropic (through the official SDK) and OpenAI-compatible Chat Completions, against scripted fake services."""
from __future__ import annotations

import json
from types import SimpleNamespace

import httpx2
import pytest

from fake_providers import FakeAnthropic, FakeChat, text, thinking, tool_use
from fakes import expected_prompt, load_runtime, make_session, meta, transcript
from freehand import session
from freehand.runtime import providers


def anthropic_session(tmp_path, url, monkeypatch, **cfg):
    monkeypatch.setenv("FH_ANTHROPIC_KEY", "sk-ant-test")
    cfg = {"model": "claude-opus-5-5", **cfg}
    return make_session(tmp_path, url, provider="anthropic", api_key_env="FH_ANTHROPIC_KEY", pricing_per_token=None, **cfg)


# ---- Anthropic ---------------------------------------------------------------------------------------------------- #
def test_anthropic_loop_sends_the_documented_request_and_keeps_thinking_verbatim(tmp_path, monkeypatch):
    srv = FakeAnthropic([[thinking("Check the file first.", "sig-abc"), tool_use("bash", 1, command="echo hi")],
                         [text("printed hi")]])
    try:
        h = anthropic_session(tmp_path, srv.url, monkeypatch)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert srv.paths[0].startswith("/v1/messages")
    hdr = srv.headers[0]
    assert hdr["x-api-key"] == "sk-ant-test"
    assert "anthropic-beta" not in hdr                                     # no block_binding, no server-side fallback
    body = srv.requests[0]
    assert body["model"] == "claude-opus-5-5" and body["max_tokens"] == 128000 and body["stream"] is True
    assert body["system"] == expected_prompt(h, "an image block")
    assert "To view an image, add it as an image block to " in body["system"]
    assert body["thinking"] == {"type": "adaptive"} and "fallbacks" not in body and "tool_choice" not in body
    assert body["output_config"] == {"effort": "high"} and body["cache_control"] == {"type": "ephemeral"}
    assert [t["name"] for t in body["tools"]] == ["bash"]
    bash = body["tools"][0]
    assert bash["name"] == "bash" and bash["eager_input_streaming"] is True and "command" in bash["input_schema"]["properties"]

    second = srv.requests[1]["messages"]
    assistant = second[1]
    assert assistant["role"] == "assistant"
    assert assistant["content"][0] == {"type": "thinking", "thinking": "Check the file first.", "signature": "sig-abc"}
    assert assistant["content"][1]["type"] == "tool_use" and assistant["content"][1]["input"] == {"command": "echo hi"}
    result = second[2]["content"][0]
    assert result["type"] == "tool_result" and result["tool_use_id"] == "toolu_bash_1" and "hi" in result["content"]
    assert second[3]["role"] == "system" and second[3]["content"].startswith("[harness] turn 1")   # Opus 5.5 takes it
    # a prompt-cache breakpoint where the first request ended; the transcript itself stays unmarked
    assert second[0]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in json.dumps(transcript(h))
    m = meta(h)
    assert m["status"] == "done" and m["finish_summary"] == "printed hi"
    assert m["input_tokens"] == 2 * 1000 and m["cached_tokens"] == 2 * 850 and m["cache_write_tokens"] == 2 * 50
    expected = 2 * (100 * 4 + 850 * 0.20 + 50 * 5 + 40 * 20) / 1e6
    assert m["cost_usd"] == pytest.approx(expected, rel=1e-6)


@pytest.mark.parametrize("message", [
    "output_config.effort: unsupported value xhigh for adaptive thinking",
    "reasoning_effort does not support xhigh with this model",
])
def test_rejected_effort_preserves_the_selection_and_earlier_thinking(tmp_path, monkeypatch, message):
    srv = FakeAnthropic([[thinking("Keep this reasoning.", "valid-sig"), tool_use("bash", 1, command="true")],
                         ("error", 400, {"error": {"type": "invalid_request_error", "message": message}})])
    try:
        h = anthropic_session(tmp_path, srv.url, monkeypatch, reasoning_effort="xhigh")
        assert load_runtime(h).Agent(h).run() != 0
    finally:
        srv.close()
    assert len(srv.requests) == 2
    assert all(body["output_config"]["effort"] == "xhigh" for body in srv.requests)
    assert json.loads((h / "config.json").read_text())["reasoning_effort"] == "xhigh"
    blocks = [b for item in transcript(h) if item.get("role") == "assistant" for b in item["content"]]
    assert thinking("Keep this reasoning.", "valid-sig") in blocks
    assert message in meta(h)["finish_summary"]


def test_a_rejected_thinking_signature_is_stripped_and_the_turn_retried(tmp_path, monkeypatch):
    def reject_thinking(body):
        if any(b.get("type") == "thinking" for msg in body["messages"] if isinstance(msg["content"], list)
               for b in msg["content"]):
            return ("error", 400, {"type": "error", "error": {"type": "invalid_request_error", "message":
                                   "messages.1.content.0: Invalid `signature` in `thinking` block."}})
        return [text("recovered")]

    srv = FakeAnthropic([[thinking("t", "bad"), tool_use("bash", 1, command="true")], reject_thinking, reject_thinking])
    try:
        h = anthropic_session(tmp_path, srv.url, monkeypatch)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 3 and meta(h)["status"] == "done"
    assert not any(b.get("type") == "thinking" for i in transcript(h) if isinstance(i.get("content"), list)
                   for b in i["content"])


def test_overloaded_and_rate_limited_calls_are_retried(tmp_path, monkeypatch):
    srv = FakeAnthropic([("error", 529, {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}),
                         ("error", 429, {"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}}),
                         [text("ok")]])
    try:
        h = anthropic_session(tmp_path, srv.url, monkeypatch)
        mod = load_runtime(h)
        mod.RETRY_DELAY_S = 0.01
        agent = mod.Agent(h)
        assert agent.run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 3 and meta(h)["throttle_waits"] == 2


@pytest.mark.parametrize("failure", [httpx2.ReadError, httpx2.ReadTimeout, httpx2.RemoteProtocolError])
def test_anthropic_retries_a_broken_read_after_a_tool_without_running_it_again(tmp_path, monkeypatch, failure):
    srv = FakeAnthropic([[tool_use("bash", 1, command="echo once >> ran")], ("cut", [text("partial")]), [text("done")]])
    read = httpx2.Response.iter_bytes

    def broken_read(response):
        yield from read(response)
        if len(srv.requests) == 2:
            raise failure("connection reset by peer")

    monkeypatch.setattr(httpx2.Response, "iter_bytes", broken_read)
    try:
        h = anthropic_session(tmp_path, srv.url, monkeypatch, request_max_retries=0, stream_max_retries=1)
        agent = load_runtime(h).Agent(h)
        agent.start()
        events = []
        agent.observer = lambda kind, data: events.append((kind, data))
        assert agent.submit("start") == ("replied", "done")
    finally:
        srv.close()
    assert [e["layer"] for k, e in events if k == "retry"] == ["stream"]
    assert len(srv.requests) == 3 and srv.requests[1] == srv.requests[2]
    assert (tmp_path / "work" / "ran").read_text().splitlines() == ["once"]
    assert "partial" not in json.dumps(transcript(h))


@pytest.mark.parametrize("stop", [False, True])
def test_anthropic_read_error_respects_the_retry_limit_and_stop(tmp_path, monkeypatch, stop):
    srv = FakeAnthropic([("cut", [text("partial")])] * 2)
    read = httpx2.Response.iter_bytes

    def broken_read(response):
        yield from read(response)
        if stop:
            agent.cancel()
        raise httpx2.ReadError("connection reset by peer")

    monkeypatch.setattr(httpx2.Response, "iter_bytes", broken_read)
    try:
        h = anthropic_session(tmp_path, srv.url, monkeypatch, stream_max_retries=1)
        mod = load_runtime(h)
        agent = mod.Agent(h)
        agent.start()
        if stop:
            with pytest.raises(mod.Cancelled):
                agent.submit("start")
        else:
            status, summary = agent.submit("start")
            assert status == "error" and "connection was cut" in summary
    finally:
        srv.close()
    assert len(srv.requests) == (1 if stop else 2)
    assert meta(h)["status"] == ("idle" if stop else "error")
    journal = [json.loads(line) for line in (h / "log" / "journal.jsonl").read_text().splitlines()]
    assert [e["kind"] for e in journal] == ["user", "interrupt" if stop else "turn_end"]


def test_a_tool_call_cut_off_by_max_tokens_is_not_run(tmp_path, monkeypatch):
    srv = FakeAnthropic([([tool_use("bash", 1, command="touch should-not-exist")], "max_tokens"),
                         [text("ok")]])
    try:
        h = anthropic_session(tmp_path, srv.url, monkeypatch)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert not (tmp_path / "work" / "should-not-exist").exists()
    result = srv.requests[1]["messages"][2]["content"][0]
    assert "cut off" in result["content"] and "not run" in result["content"]


def test_a_refusal_ends_the_interactive_turn_with_an_explanation(tmp_path, monkeypatch):
    srv = FakeAnthropic([([], "refusal")])
    try:
        h = anthropic_session(tmp_path, srv.url, monkeypatch, model="claude-opus-4-8")
        agent = load_runtime(h).Agent(h)
        agent.start()
        status, reply = agent.submit("hello")
    finally:
        srv.close()
    assert status == "stopped_refusal" and "declined" in reply


def test_a_refusal_stops_the_run_and_nothing_from_it_is_kept_or_run(tmp_path, monkeypatch):
    """No retry and no other model, whatever the model and the classifier's category."""
    cyber = ([tool_use("bash", 1, command="touch refused")], "refusal", {"type": "refusal", "category": "cyber"})
    srv = FakeAnthropic([[tool_use("bash", 0, command="true")], cyber, [text("never asked")]])
    try:
        h = anthropic_session(tmp_path, srv.url, monkeypatch, model="my-gateway-claude-opus-5-5")
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert [r["model"] for r in srv.requests] == ["my-gateway-claude-opus-5-5"] * 2
    assert not (tmp_path / "work" / "refused").exists() and "touch refused" not in json.dumps(transcript(h))
    m = meta(h)
    assert m["status"] == "stopped_refusal" and "claude_refusal_fallback" not in m


def test_anthropic_without_a_key_says_which_variable_to_set(tmp_path, monkeypatch):
    monkeypatch.delenv("FH_ANTHROPIC_KEY", raising=False)
    h = make_session(tmp_path, "http://127.0.0.1:1", provider="anthropic", model="claude-opus-5-5",
                     api_key_env="FH_ANTHROPIC_KEY")
    assert load_runtime(h).Agent(h).run() == 1
    assert "FH_ANTHROPIC_KEY" in meta(h)["finish_summary"]


def test_anthropic_transcript_helpers():
    p = providers.Anthropic()
    msg = p.user([{"type": "input_text", "text": "look"}, {"type": "input_image", "image_url": "data:image/png;base64,QUJD"}])
    assert msg == {"role": "user", "content": [{"type": "text", "text": "look"},
                                                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}]}
    items = [msg, {"role": "assistant", "content": [thinking("x", "s"), tool_use("bash", 1, command="a"), tool_use("bash", 2, command="b")]},
             p.tool_result("toolu_bash_1", "ok"),
             {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "x", "content": [msg["content"][1]]}]}]
    assert p.open_calls(items) == ["toolu_bash_2"]
    assert p.strip_images(items) == 2 and '"type": "image"' not in json.dumps(items)
    assert p.strip_reasoning(items) == 1 and all(b["type"] != "thinking" for b in items[1]["content"])
    def agent(model, items=()):
        return type("A", (), {"cfg": {"model": model, "reasoning_effort": "high"}, "prompt": "p", "items": list(items),
                              "tools": []})()
    haiku = providers.Anthropic().params(agent("claude-haiku-4-5"))
    assert "thinking" not in haiku and "output_config" not in haiku and "betas" not in haiku and haiku["max_tokens"] == 64000
    # notes: a system message after a user message, merged into one that ends the list; user text where not taken
    a = agent("claude-opus-5-5", [{"role": "user", "content": "hi"}])
    p.add_note(a, "one")
    p.add_note(a, "two")
    assert a.items[1:] == [{"role": "system", "content": "one\ntwo"}]
    s5 = agent("claude-sonnet-5", [{"role": "user", "content": "hi"}, {"role": "system", "content": "old"}])
    p.add_note(s5, "three")
    assert s5.items[-1] == {"role": "user", "content": [{"type": "text", "text": "three"}]}
    assert providers.Anthropic().params(s5)["messages"][1] == {"role": "user", "content": "old"}   # on the wire only
    # a system message must precede an assistant message or end the list: one followed by a user message goes as user
    o = agent("claude-opus-5-5", [{"role": "user", "content": "hi"}, {"role": "system", "content": "status"},
                                  {"role": "user", "content": "next"}, {"role": "system", "content": "last"}])
    sent = providers.Anthropic().params(o)["messages"]
    assert [m["role"] for m in sent] == ["user", "user", "user", "system"] and o.items[1]["role"] == "system"
    o.items.append({"role": "assistant", "content": [{"type": "text", "text": "ok"}]})
    assert providers.Anthropic().params(o)["messages"][3]["role"] == "system"
    # a tool call left without a result gets an error result right after its assistant message
    calls = [{"role": "user", "content": "go"}, {"role": "assistant", "content": [tool_use("bash", 1, command="a")]},
             {"role": "system", "content": "status"}]
    assert p.pair_calls(calls, "none") == 1 and p.pair_calls(calls, "none") == 0
    assert calls[2] == {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_bash_1", "content": "none",
                                                      "is_error": True}]}
    # cache breakpoints: where earlier requests ended, never on the last message or a thinking block
    msgs = [{"role": "user", "content": [{"type": "text", "text": "a"}]},
            {"role": "assistant", "content": [thinking("t", "s")]},
            {"role": "user", "content": [{"type": "text", "text": "b"}]},
            {"role": "user", "content": [{"type": "text", "text": "c"}]}]
    assert providers.Anthropic.cache_points([2, 3, 4], msgs) == [0, 2]


def strict_pairing(reply):
    """An Anthropic-compatible endpoint that does not join consecutive user messages: every tool_use needs its
    tool_result in the one message right after it (the wording is the Messages API's own)."""
    def respond(body):
        msgs = body["messages"]
        for i, m in enumerate(msgs):
            calls = [b["id"] for b in m["content"] if b.get("type") == "tool_use"] \
                if m["role"] == "assistant" and isinstance(m.get("content"), list) else []
            after = msgs[i + 1]["content"] if i + 1 < len(msgs) and msgs[i + 1]["role"] == "user" else []
            answered = {b.get("tool_use_id") for b in after if isinstance(b, dict) and b.get("type") == "tool_result"}
            missing = [c for c in calls if c not in answered]
            if missing:
                return "error", 400, {"type": "error", "error": {"type": "invalid_request_error", "message":
                                      f"messages.{i + 1}: `tool_use` ids were found without `tool_result` blocks "
                                      f"immediately after: {', '.join(missing)}. Each `tool_use` block must have a "
                                      "corresponding `tool_result` block in the next message."}}
        return reply
    return respond


def result_ids(message):
    return [b.get("tool_use_id") for b in message["content"] if b.get("type") == "tool_result"]


def test_anthropic_parallel_tool_results_go_out_in_one_message(tmp_path, monkeypatch):
    # #298: one user message per result is fine for Anthropic, which joins them; a compatible endpoint answers 400.
    srv = FakeAnthropic([[tool_use("bash", 1, command="echo one"), tool_use("bash", 2, command="echo two")],
                         strict_pairing([text("both ran")])])
    try:
        h = anthropic_session(tmp_path, srv.url, monkeypatch, model="deepseek-v4-pro", status_line=False)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 2 and meta(h)["finish_summary"] == "both ran"
    sent = srv.requests[1]["messages"]
    at = next(i for i, m in enumerate(sent) if m["role"] == "assistant")
    assert result_ids(sent[at + 1]) == ["toolu_bash_1", "toolu_bash_2"]
    # The transcript keeps its shape: one message per result.
    assert [result_ids(m) for m in transcript(h) if m["role"] == "user" and result_ids(m)] == [
        ["toolu_bash_1"], ["toolu_bash_2"]]


def test_anthropic_session_stuck_on_split_tool_results_continues(tmp_path, monkeypatch):
    # A transcript written before the fix: the session was refused on every request and could not go on.
    srv = FakeAnthropic([strict_pairing([text("back")])])
    stuck = [{"role": "assistant", "content": [tool_use("bash", 1, command="a"), tool_use("bash", 2, command="b")]},
             {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_bash_1", "content": "a"}]},
             {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_bash_2", "content": "b"}]},
             {"role": "user", "content": [text("go on")]}]
    try:
        h = anthropic_session(tmp_path, srv.url, monkeypatch, model="deepseek-v4-pro", status_line=False)
        agent = load_runtime(h).Agent(h)
        agent.start()
        agent.items.extend(stuck)
        agent.save_transcript()
        agent.save_meta()
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 1 and meta(h)["finish_summary"] == "back"


def test_anthropic_result_added_after_a_crash_joins_the_ones_already_there(tmp_path, monkeypatch):
    # The process stopped between two parallel calls: the repaired result must not sit in a message of its own.
    srv = FakeAnthropic([strict_pairing([text("resumed")])])
    crashed = [{"role": "assistant", "content": [tool_use("bash", 1, command="a"), tool_use("bash", 2, command="b")]},
               {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_bash_1", "content": "a"}]}]
    try:
        h = anthropic_session(tmp_path, srv.url, monkeypatch, model="deepseek-v4-pro", status_line=False)
        agent = load_runtime(h).Agent(h)
        agent.start()
        agent.items.extend(crashed)
        agent.save_transcript()
        agent.save_meta()
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 1 and meta(h)["finish_summary"] == "resumed"
    sent = srv.requests[0]["messages"]
    at = next(i for i, m in enumerate(sent) if m["role"] == "assistant")
    assert sorted(result_ids(sent[at + 1])) == ["toolu_bash_1", "toolu_bash_2"]


def test_anthropic_joins_only_messages_made_of_tool_results():
    result = lambda n: {"type": "tool_result", "tool_use_id": f"toolu_bash_{n}", "content": str(n)}  # noqa: E731
    items = [{"role": "user", "content": [text("task")]},
             {"role": "user", "content": [text("more")]},
             {"role": "assistant", "content": [tool_use("bash", n, command="x") for n in (1, 2, 3)]},
             {"role": "user", "content": [result(1)]},
             {"role": "user", "content": [result(2)]},
             {"role": "user", "content": [result(3), text("a note the model wrote next to its result")]},
             {"role": "user", "content": [text("status")]}]
    before = json.dumps(items)
    agent = SimpleNamespace(items=items, cfg={"model": "claude-opus-5-5", "workdir": "/tmp"}, prompt="p", tools=[])
    sent = providers.Anthropic().params(agent)["messages"]
    assert [len(m["content"]) for m in sent] == [1, 1, 3, 2, 2, 1]
    assert sent[3]["content"] == [result(1), result(2)] and sent[4] == items[5]
    assert json.dumps(items) == before                          # the transcript is not rewritten


def test_responses_and_chat_repair_tool_calls_without_a_result():
    r = providers.Responses()
    items = [{"type": "message", "role": "user", "content": []},
             {"type": "function_call", "call_id": "a"}, {"type": "function_call", "call_id": "b"},
             {"type": "function_call_output", "call_id": "a", "output": "ok"},
             {"type": "message", "role": "developer", "content": []}]
    assert r.pair_calls(items, "none") == 1
    assert items[4] == {"type": "function_call_output", "call_id": "b", "output": "none"} and r.open_calls(items) == []
    c = providers.Chat()
    msgs = [{"role": "assistant", "content": None, "tool_calls": [{"id": "a"}, {"id": "b"}]},
            {"role": "tool", "tool_call_id": "a", "content": "ok"}, {"role": "user", "content": "next"}]
    assert c.pair_calls(msgs, "none") == 1 and msgs[1] == {"role": "tool", "tool_call_id": "b", "content": "none"}
    assert c.open_calls(msgs) == []


# ---- OpenAI-compatible Chat Completions ------------------------------------------------------------------------- #
def chat_session(tmp_path, url, **cfg):
    cfg = {"model": "some/model", "pricing_per_token": None, **cfg}
    return make_session(tmp_path, url + "/v1", provider="openai-chat", **cfg)


def test_chat_loop_streams_tool_calls_and_keeps_reasoning_out_of_requests(tmp_path):
    srv = FakeChat([{"reasoning": "let me look", "content": "Checking.", "tool_calls": [("bash", {"command": "echo hi"})]},
                    {"content": "said hi"}])
    try:
        h = chat_session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert srv.paths[0] == "/v1/chat/completions"
    first = srv.requests[0]
    assert first["messages"][0]["role"] == "system" and first["stream_options"] == {"include_usage": True}
    assert first["tools"][0] == {"type": "function", "function": {"name": "bash", "description": first["tools"][0]["function"]["description"],
                                                                  "parameters": first["tools"][0]["function"]["parameters"]}}
    second = srv.requests[1]["messages"]
    assistant = second[2]
    assert assistant["role"] == "assistant" and assistant["content"] == "Checking." and "reasoning_content" not in assistant
    assert json.loads(assistant["tool_calls"][0]["function"]["arguments"]) == {"command": "echo hi"}
    assert second[3]["role"] == "tool" and second[3]["tool_call_id"] == assistant["tool_calls"][0]["id"] and "hi" in second[3]["content"]
    stored = [i for i in transcript(h) if i.get("role") == "assistant"][0]
    assert stored["reasoning_content"] == "let me look"           # kept in the transcript, not sent back by default
    m = meta(h)
    assert m["status"] == "done" and m["cached_tokens"] == 1600 and m["reasoning_tokens"] == 10


def test_chat_service_that_ignores_stream_still_works(tmp_path):
    srv = FakeChat([("json", {"content": "json ok"})])
    try:
        h = chat_session(tmp_path, srv.url, request_extra={"reasoning": {"effort": "low"}})
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert meta(h)["finish_summary"] == "json ok" and srv.requests[0]["reasoning"] == {"effort": "low"}


def test_chat_transcript_helpers():
    p = providers.Chat()
    assert p.user([{"type": "input_text", "text": "hi"}]) == {"role": "user", "content": "hi"}
    img = p.user([{"type": "input_text", "text": "see"}, {"type": "input_image", "image_url": "data:image/png;base64,QQ=="}])
    assert img["content"][1] == {"type": "image_url", "image_url": {"url": "data:image/png;base64,QQ=="}}
    items = [{"role": "assistant", "content": None, "reasoning_content": "r",
              "tool_calls": [{"id": "a", "function": {}}, {"id": "b", "function": {}}]}, p.tool_result("a", "ok"), img]
    assert p.open_calls(items) == ["b"] and p.strip_images(items) == 1 and p.strip_reasoning(items) == 1


# ---- sessions -------------------------------------------------------------------------------------------------- #
def test_sessions_take_defaults_from_their_provider(tmp_path):
    session.save_setting("model", "gpt-6.1-sol")                  # set for the default provider
    session.save_setting("reasoning_effort", "medium")
    cfg = json.loads((session.create(tmp_path, interactive=True, overrides={"provider": "anthropic"}) / "config.json").read_text())
    assert cfg["provider"] == "anthropic" and cfg["model"] == "claude-opus-5-5"
    assert cfg["api_base"] == "https://api.anthropic.com" and cfg["api_key_env"] == "ANTHROPIC_API_KEY"
    assert cfg["context_window"] == 1000000 and cfg["reasoning_effort"] == "medium"
    plain = json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())
    assert plain["provider"] == "openai-responses" and plain["model"] == "gpt-6.1-sol"


# ---- one gateway, two APIs: /model between GPT and Claude --------------------------------------------------------- #
def test_transcripts_convert_between_responses_and_messages():
    img = "data:image/png;base64,QUJD"
    responses = [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "look"},
                                                        {"type": "input_image", "image_url": img}]},
        {"type": "reasoning", "id": "rs_1", "encrypted_content": "enc", "summary": []},
        {"type": "message", "role": "assistant", "id": "msg_1", "content": [{"type": "output_text", "text": "Checking."}]},
        {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "bash", "arguments": '{"command": "ls"}'},
        {"type": "function_call_output", "call_id": "call_1", "output": "a.txt\n[exit 0, 0.0s]"},
        {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "[harness] turn 1"}]},
    ]
    claude = providers.convert(responses, providers.RESPONSES, providers.ANTHROPIC)
    assert claude == [
        {"role": "user", "content": [
            {"type": "text", "text": "look"},
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}]},
        {"role": "assistant", "content": [
            {"type": "text", "text": "Checking."},
            {"type": "tool_use", "id": "call_1", "name": "bash", "input": {"command": "ls"}}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "call_1", "content": "a.txt\n[exit 0, 0.0s]"}]},
        {"role": "system", "content": "[harness] turn 1"},
    ]
    claude[1]["content"].insert(0, thinking("hmm", "sig"))
    back = providers.convert(claude, providers.ANTHROPIC, providers.RESPONSES)
    assert back == [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "look"},
                                                        {"type": "input_image", "image_url": img}]},
        {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Checking."}]},
        {"type": "function_call", "call_id": "call_1", "name": "bash", "arguments": '{"command": "ls"}'},
        {"type": "function_call_output", "call_id": "call_1", "output": "a.txt\n[exit 0, 0.0s]"},
        {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "[harness] turn 1"}]},
    ]
    chat = providers.convert(back, providers.RESPONSES, providers.CHAT)
    assert chat == [
        {"role": "user", "content": [{"type": "text", "text": "look"},
                                     {"type": "image_url", "image_url": {"url": img}}]},
        {"role": "assistant", "content": "Checking.", "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": "bash", "arguments": '{"command": "ls"}'}}]},
        {"role": "tool", "tool_call_id": "call_1", "content": "a.txt\n[exit 0, 0.0s]"},
        {"role": "user", "content": "[harness] turn 1"},
    ]
    assert providers.convert(chat, providers.CHAT, providers.ANTHROPIC) == [
        {"role": "user", "content": [
            {"type": "text", "text": "look"},
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}]},
        {"role": "assistant", "content": [
            {"type": "text", "text": "Checking."},
            {"type": "tool_use", "id": "call_1", "name": "bash", "input": {"command": "ls"}}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "call_1", "content": "a.txt\n[exit 0, 0.0s]"}]},
        {"role": "user", "content": [{"type": "text", "text": "[harness] turn 1"}]},
    ]
    assert providers.convert(back, providers.RESPONSES, "unknown") is None


def test_to_anthropic_sanitizes_tool_call_ids_that_violate_messages_api_pattern():
    bad_id = "call_abc|item_xyz_" + "0" * 80
    items = [{"type": "function_call", "call_id": bad_id, "name": "bash", "arguments": '{"command": "pwd"}'},
             {"type": "function_call_output", "call_id": bad_id, "output": "/tmp"}]
    claude = providers.convert(items, providers.RESPONSES, providers.ANTHROPIC)
    tid = claude[0]["content"][0]["id"]
    assert len(tid) <= 64 and "|" not in tid and claude[1]["content"][0]["tool_use_id"] == tid


def test_deepseek_interleaved_thinking_sends_reasoning_content_and_fills_missing_field(tmp_path):
    """DeepSeek thinking mode requires `reasoning_content` on assistant messages with tool_calls."""
    def second_turn(body):
        assert body.get("thinking") == {"type": "enabled"}
        assistants = [m for m in body["messages"] if m["role"] == "assistant"]
        if any("reasoning_content" not in m or m["content"] is None for m in assistants):
            return ("error", 400, {"error": {"message": "Missing `reasoning_content` field in assistant message"}})
        assert assistants[0]["reasoning_content"] == "step 1"
        return {"tool_calls": [("bash", {"command": "echo two"})]}   # no reasoning emitted on this hop

    def third_turn(body):
        assistants = [m for m in body["messages"] if m["role"] == "assistant"]
        if any("reasoning_content" not in m for m in assistants):
            return ("error", 400, {"error": {"message": "Missing `reasoning_content` field in assistant message"}})
        assert assistants[1]["reasoning_content"] == "" and assistants[1]["content"] == ""
        return {"content": "all done"}

    srv = FakeChat([{"reasoning": "step 1", "tool_calls": [("bash", {"command": "echo one"})]},
                    second_turn, third_turn])
    try:
        h = chat_session(tmp_path, srv.url, model="deepseek-reasoner", reasoning_effort="high")
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert meta(h)["finish_summary"] == "all done"


def test_gemini_thought_signature_on_tool_calls_is_preserved_across_turns(tmp_path):
    """Gemini 2.5/3 thinking models attach `extra_content.google.thought_signature` to tool_calls and reject the next
    request with HTTP 400 if it is stripped."""
    sig = {"extra_content": {"google": {"thought_signature": "gem-sig-123"}}}

    def verify_signature(body):
        assert body.get("reasoning_effort") == "high"
        tc = next(m["tool_calls"][0] for m in body["messages"] if m["role"] == "assistant")
        if tc.get("extra_content") != sig["extra_content"]:
            return ("error", 400, {"error": {"message": "Function call is missing a thought_signature"}})
        return {"content": "gemini ok"}

    srv = FakeChat([{"tool_calls": [("bash", {"command": "echo gem"}, sig)]}, verify_signature])
    try:
        h = chat_session(tmp_path, srv.url, model="gemini-2.5-pro", reasoning_effort="high")
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert meta(h)["finish_summary"] == "gemini ok"


def test_openrouter_reasoning_details_and_mistral_quirks_and_stream_options_fallback(tmp_path):
    details = [{"type": "reasoning.encrypted", "data": "enc-xyz", "index": 0}]

    def first_rejects_stream_options(body):
        if "stream_options" in body:
            return ("error", 400, {"error": {"message": "Unknown parameter: stream_options"}})
        return {"reasoning_details": details, "tool_calls": [("bash", {"command": "echo ok"})]}

    def second_checks_mistral_and_details(body):
        assert "stream_options" not in body
        msgs = body["messages"]
        assistant = next(m for m in msgs if m["role"] == "assistant" and m.get("tool_calls"))
        tid = assistant["tool_calls"][0]["id"]
        assert len(tid) == 9 and tid.isalnum()                        # Mistral requires 9-char alphanumeric IDs
        assert assistant.get("reasoning_details") == details          # OpenRouter encrypted reasoning preserved
        tool_idx = next(i for i, m in enumerate(msgs) if m["role"] == "tool")
        assert msgs[tool_idx]["tool_call_id"] == tid
        assert msgs[tool_idx + 1]["role"] == "assistant"              # Mistral forbids user directly after tool
        return {"content": "mistral ok"}

    srv = FakeChat([first_rejects_stream_options, first_rejects_stream_options, second_checks_mistral_and_details],
                   usage={"prompt_tokens": 100, "completion_tokens": 20, "cost": 0.00125})
    try:
        h = chat_session(tmp_path, srv.url, model="mistralai/devstral-2512")
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    m = meta(h)
    assert m["finish_summary"] == "mistral ok" and len(srv.requests) == 3
    assert m["cost_known"] is True and m["cost_usd"] == 0.0025


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("router_fee", [0, 0.00001])
def test_openrouter_byok_spend_counts_toward_the_session_limit(tmp_path, stream, router_fee):
    usage = {"prompt_tokens": 10, "completion_tokens": 2, "cost": router_fee, "is_byok": True,
             "cost_details": {"upstream_inference_cost": 0.00007}}
    answer = {"content": "done"}
    srv = FakeChat([answer if stream else ("json", answer)], usage=usage)
    try:
        h = chat_session(tmp_path, srv.url, model="anthropic/claude-sonnet-5.5", stream=stream, max_cost_usd=0.00006)
        agent = load_runtime(h).Agent(h)
        agent.start()
        assert agent.submit("first")[0] == "replied"
        assert agent.submit("second")[0] == "stopped_max_cost"
    finally:
        srv.close()
    assert len(srv.requests) == 1
    assert meta(h)["cost_known"] is True
    assert meta(h)["cost_usd"] == pytest.approx(0.00007 + router_fee)


def test_service_presets_configure_chat_sessions(tmp_path, monkeypatch, capsys):
    import io
    import sys
    from freehand import cli
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO("ds-secret-key\n"))
    assert cli.main(["login", "deepseek"]) == 0
    assert "New sessions use DeepSeek" in capsys.readouterr().out
    cfg = json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())
    assert cfg["provider"] == "openai-chat" and cfg["api_base"] == "https://api.deepseek.com/v1"
    assert cfg["api_key_env"] == "DEEPSEEK_API_KEY" and cfg["model"] == "deepseek-v4-pro"
    assert cfg["context_window"] == 1048576


def test_vendor_request_fields_and_thinking_switches():
    p = providers.Chat()

    class Stub:
        prompt = "sys"
        tools = []
        items = [{"role": "user", "content": "hi"},
                 {"role": "assistant", "content": "", "tool_calls": [
                     {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]},
                 {"role": "tool", "tool_call_id": "c1", "content": "ok"}]

        def __init__(self, api_base, model, effort="medium"):
            self.cfg = {"api_base": api_base, "model": model, "reasoning_effort": effort, "send_reasoning": "auto"}

    ds = p.body(Stub("https://api.deepseek.com/v1", "deepseek-v4-pro", "medium"))
    assert ds["thinking"] == {"type": "enabled"} and ds["reasoning_effort"] == "medium"
    assert ds["messages"][2]["reasoning_content"] == ""

    k3 = p.body(Stub("https://api.moonshot.cn/v1", "kimi-k3.1-pro", "max"))
    assert k3["reasoning_effort"] == "max" and "thinking" not in k3 and k3["messages"][2]["reasoning_content"] == ""
    k27 = p.body(Stub("https://api.moonshot.ai/v1", "kimi-k2.7-code", "none"))
    assert k27["thinking"] == {"type": "enabled"}
    k26 = p.body(Stub("https://api.moonshot.ai/v1", "kimi-k2.6", "none"))
    assert k26["thinking"] == {"type": "disabled"}

    mm3 = p.body(Stub("https://api.minimax.cn/v1", "MiniMax-M3", "high"))
    assert mm3["thinking"] == {"type": "adaptive"}
    mm3_off = p.body(Stub("https://api.minimax.io/v1", "MiniMax-M3", "none"))
    assert mm3_off["thinking"] == {"type": "disabled"}
    mm31 = p.body(Stub("https://api.minimax.io/v1", "MiniMax-M3.1-Flash", "none"))
    assert "thinking" not in mm31 and "reasoning_effort" not in mm31

    qw = p.body(Stub("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen3.8-max", "high"))
    assert qw["enable_thinking"] is True and qw["reasoning_effort"] == "high"
    qw_off = p.body(Stub("https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "qwen3.8-max", "none"))
    assert qw_off["enable_thinking"] is False and "reasoning_effort" not in qw_off

    glm53 = p.body(Stub("https://open.bigmodel.cn/api/paas/v4", "glm-5.3", "low"))
    assert glm53["thinking"] == {"type": "enabled"} and glm53["reasoning_effort"] == "low"
    glm5 = p.body(Stub("https://api.z.ai/api/paas/v4", "glm-5", "none"))
    assert glm5["thinking"] == {"type": "disabled"}

    gem4 = p.body(Stub("https://generativelanguage.googleapis.com/v1beta/openai", "gemini-4-neon", "xhigh"))
    assert gem4["reasoning_effort"] == "xhigh"
    gem4c = p.body(Stub("https://generativelanguage.googleapis.com/v1beta/openai", "gemini-4-carbon", "xhigh"))
    assert gem4c["reasoning_effort"] == "xhigh"
    mis4 = p.body(Stub("https://api.mistral.ai/v1", "mistral-large-4", "medium"))
    assert mis4["reasoning_effort"] == "medium"
    groq_oss = p.body(Stub("https://api.groq.com/openai/v1", "openai/gpt-oss-120b", "low"))
    assert groq_oss["reasoning_effort"] == "low"
    assert providers.takes_system("claude-fable-5-2") is True


def test_glm_5_2_and_later_receive_the_reasoning_effort():
    # Z.ai documents reasoning_effort from GLM-5.2; GLM-5.3 and later always think, GLM-5.2 can still turn it off.
    def body(model, effort, host="https://api.z.ai/api/paas/v4"):
        return providers.Chat().body(_glm_stub(host, model, effort))

    for model in ("glm-5.4", "glm-5.3-flash", "glm-5.3", "glm-6"):
        on = body(model, "high", "https://open.bigmodel.cn/api/paas/v4")
        assert on["thinking"] == {"type": "enabled"} and on["reasoning_effort"] == "high"
        off = body(model, "none")
        assert off["thinking"] == {"type": "enabled"} and "reasoning_effort" not in off
    glm52 = body("glm-5.2", "max")
    assert glm52["thinking"] == {"type": "enabled"} and glm52["reasoning_effort"] == "max"
    glm52_off = body("glm-5.2", "none")
    assert glm52_off["thinking"] == {"type": "disabled"} and "reasoning_effort" not in glm52_off
    for model in ("glm-5.1", "glm-5", "glm-4.7"):
        older = body(model, "high")
        assert older["thinking"] == {"type": "enabled"} and "reasoning_effort" not in older


def _glm_stub(api_base, model, effort):
    class Stub:
        cfg = {"api_base": api_base, "model": model, "reasoning_effort": effort, "send_reasoning": "auto"}
        prompt = "sys"
        tools: list = []
        items = [{"role": "user", "content": "hi"}]
    return Stub()


def test_the_gateway_setting_picks_the_api_from_the_model_name(tmp_path):
    session.save_setting("gateway", {"api_base": "http://127.0.0.1:4000/v1", "api_key_env": "GW_KEY"})
    session.save_setting("model", "gw-gpt-6-astra")
    gpt = json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())
    assert (gpt["provider"], gpt["api_base"], gpt["api_key_env"], gpt["auth"]) == (
        "openai-responses", "http://127.0.0.1:4000/v1", "GW_KEY", "api_key")
    claude = json.loads((session.create(tmp_path, interactive=True, overrides={
        "model": "my-gateway-claude-opus-5-5"}) / "config.json").read_text())
    assert (claude["provider"], claude["api_base"], claude["model"]) == (
        "anthropic", "http://127.0.0.1:4000", "my-gateway-claude-opus-5-5")
    assert claude["context_window"] == 1000000                    # found under the name without the gateway prefix
    gemini = json.loads((session.create(tmp_path, interactive=True, overrides={
        "model": "gw-gemini-4-carbon"}) / "config.json").read_text())
    assert (gemini["provider"], gemini["api_base"]) == ("openai-chat", "http://127.0.0.1:4000/v1")
    session.save_setting("gateway", {"api_base": "http://127.0.0.1:4000/v1", "api_key_env": "GW_KEY",
                                     "accounts": {"gw-": "team-a"}})
    pinned = json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())
    assert pinned["model"] == "gw-gpt-6-astra" and pinned["accounts"] == {"gw-": "team-a"}


def test_gateway_prefixed_kimi_uses_chat_without_retrying_responses(tmp_path, monkeypatch):
    monkeypatch.setenv("GW_KEY", "k")
    srv = FakeChat([{"content": "ok"}])
    try:
        session.save_setting("gateway", {"api_base": srv.url + "/v1", "api_key_env": "GW_KEY",
                                         "accounts": {"gw-": "team-a"}})
        d = session.create(tmp_path, interactive=False, overrides={"model": "gw-prod-kimi-k3.1-pro"})
        assert json.loads((d / "config.json").read_text())["provider"] == "openai-chat"
        agent = session.Agent(d)
        assert agent.run() == 0
        assert agent.provider.name == "openai-chat"
    finally:
        srv.close()
    assert srv.paths == ["/v1/chat/completions"]
    assert srv.requests[0]["model"] == "gw/prod-kimi-k3.1-pro@team-a"


@pytest.mark.parametrize("service", ["gemini", "deepseek", "kimi", "qwen", "zai", "minimax", "xai", "groq",
                                     "mistral", "bedrock-openai"])
def test_gateway_defaults_match_chat_service_presets(service):
    preset = session.SERVICES[service]
    assert session.gateway_provider("gw-prod-" + preset["model"], {}) == preset["provider"] == "openai-chat"


@pytest.mark.parametrize("model", ["vendor/DeepSeek-R1", "gw-Qwen3-Coder", "team/GLM-5", "gw-MiniMax-M4",
                                   "meta-llama/Llama-3.3-70B-Instruct", "llama3.2:latest", "google/gemma-3-27b-it",
                                   "mistralai/Codestral-2501", "gw-devstral-2512", "mixtral-8x7b", "moonshot-v1-8k",
                                   "qwq-32b", "microsoft/Phi-4", "openai/gpt-oss-20b"])
def test_gateway_chat_families_allow_overrides(model):
    assert session.gateway_provider(model, {}) == "openai-chat"
    assert session.gateway_provider(model, {"model_providers": {model: "openai-responses"}}) == "openai-responses"


@pytest.mark.parametrize("model", ["gw-gpt-6.3-astra", "openai/o3", "notqwen3", "gw-llamatic", "ophi-4",
                                   "deepseek-team/gpt-6", "private@team-minimax", "gw-unlisted"])
def test_gateway_keeps_responses_for_unknown_names_and_unrelated_substrings(model):
    assert session.gateway_provider(model, {}) == "openai-responses"


def test_gateway_model_providers_prefer_exact_ids_then_longest_prefix_then_defaults():
    gw = {"api_base": "https://gateway.example/v1/", "anthropic_api_base": "https://messages.example",
          "model_providers": {"gw-*": "openai-chat", "gw-private-*": "anthropic",
                              "gw-private-kimi-k3": "openai-responses"}}
    for model, provider in [("gw-claude-custom", "openai-chat"), ("gw-private-a", "anthropic"),
                            ("gw-private-kimi-k3", "openai-responses"), ("unlisted", "openai-responses")]:
        route = session.gateway_route(model, gw)
        assert route["provider"] == provider
        assert route["api_base"] == ("https://messages.example" if provider == "anthropic"
                                     else "https://gateway.example/v1")
    gw["model_providers"]["*"] = "openai-chat"
    assert session.gateway_route("unlisted", gw)["provider"] == "openai-chat"
    assert session.gateway_route("gw-private-a", gw)["provider"] == "anthropic"


def test_model_switches_a_live_session_from_gpt_to_claude_and_back(tmp_path, monkeypatch):
    from fakes import FakeResponses, call, say
    from repl_driver import Driver, wait_until
    monkeypatch.setenv("GW_KEY", "k")
    gpt = FakeResponses([[call("bash", 1, command="echo hi")], [say("GPT here.")], [say("GPT again.")]])
    claude = FakeAnthropic([[text("Claude here.")]])
    try:
        session.save_setting("gateway", {"api_base": gpt.url + "/v1", "api_key_env": "GW_KEY",
                                         "anthropic_api_base": claude.url})
        session.save_setting("model", "gpt-6-astra")
        d = session.create(tmp_path, interactive=True)
        drv = Driver(d, tmp_path)
        drv.turn("run something")
        drv.send("/model claude-opus-5-5\r")
        wait_until(lambda: "Model: claude-opus-5-5" in drv.out, what="the switch")
        drv.turn("your turn, Claude")
        drv.send("/model gpt-6-astra\r")
        wait_until(lambda: "Model: gpt-6-astra" in drv.out, what="the switch back")
        drv.turn("and GPT again")
        drv.quit()
    finally:
        gpt.close()
        claude.close()
    body = claude.requests[0]
    assert body["model"] == "claude-opus-5-5" and "add it as an image block to" in body["system"]
    msgs = body["messages"]
    tool_use = [b for m in msgs if m["role"] == "assistant" for b in m["content"] if b.get("type") == "tool_use"]
    assert tool_use and tool_use[0]["id"] == "call_bash_1"
    sent = json.dumps(msgs)
    assert '"tool_result"' in sent and "was converted to the Anthropic Messages API format" in sent
    assert "encrypted_content" not in sent and "reasoning" != msgs[0].get("type")
    back = gpt.requests[-1]
    assert "add it as an input_image part to" in back["instructions"]
    assert any(i.get("type") == "function_call" and i["call_id"] == "call_bash_1" for i in back["input"])
    assert "Claude here." in json.dumps(back["input"]) and "converted to the OpenAI Responses API format" in json.dumps(back["input"])
    assert json.loads((d / "config.json").read_text())["provider"] == "openai-responses"
    assert session.load_settings()["model"] == "gpt-6-astra" and "Claude here." in drv.out


def test_cancel_cuts_urllib_and_anthropic_during_ttft_before_headers_arrive(tmp_path, monkeypatch):
    """Clicking Stop while a model is still thinking (before HTTP response headers arrive) must abort at once."""
    import http.server
    import threading
    import time

    arrived = threading.Event()
    release = threading.Event()

    class SlowHeaderHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n:
                self.rfile.read(n)
            arrived.set()
            release.wait(30)
            try:
                self.send_response(200)
                self.end_headers()
            except OSError:
                pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), SlowHeaderHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

    try:
        # 1. urllib (_post / Chat Completions) blocked before response headers arrive
        arrived.clear()
        chat_dir = tmp_path / "chat"
        chat_dir.mkdir()
        h_chat = chat_session(chat_dir, f"http://127.0.0.1:{port}/v1", model="gpt-5.4")
        mod = load_runtime(h_chat)
        ag_chat = mod.Agent(h_chat)
        ag_chat.start()

        def cancel_when_arrived(agent):
            assert arrived.wait(5), "request never reached server"
            agent.cancel()

        t = threading.Thread(target=cancel_when_arrived, args=(ag_chat,), daemon=True)
        t.start()
        t0 = time.monotonic()
        with pytest.raises(mod.Cancelled):
            ag_chat.submit("think for a long time")
        assert time.monotonic() - t0 < 2.0
        t.join(2)

        # 2. Anthropic SDK blocked before response headers arrive
        arrived.clear()
        ant_dir = tmp_path / "ant"
        ant_dir.mkdir()
        h_ant = anthropic_session(ant_dir, f"http://127.0.0.1:{port}", monkeypatch, model="claude-opus-5-5")
        mod_ant = load_runtime(h_ant)
        ag_ant = mod_ant.Agent(h_ant)
        ag_ant.start()
        t = threading.Thread(target=cancel_when_arrived, args=(ag_ant,), daemon=True)
        t.start()
        t0 = time.monotonic()
        with pytest.raises(mod_ant.Cancelled):
            ag_ant.submit("think for a long time")
        assert time.monotonic() - t0 < 2.0
        t.join(2)
    finally:
        release.set()
        srv.shutdown()
        srv.server_close()


def test_cancel_cuts_websocket_during_handshake(tmp_path, monkeypatch):
    """Cancel while a WebSocket upgrade handshake is stalling must raise Cancelled immediately without _ws_off."""
    import socket as _socket
    import threading
    import time

    arrived = threading.Event()
    release = threading.Event()
    listener = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(2)
    port = listener.getsockname()[1]

    def accept_and_stall():
        try:
            conn, _ = listener.accept()
            conn.recv(4096)
            arrived.set()
            release.wait(30)
            conn.close()
        except OSError:
            pass

    threading.Thread(target=accept_and_stall, daemon=True).start()
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    try:
        d = tmp_path / "ws"
        d.mkdir()
        (d / "config.json").write_text(json.dumps({
            "model": "gpt-6-astra", "provider": "openai-responses", "api_base": f"http://127.0.0.1:{port}/v1",
            "auth": "api_key", "workdir": str(tmp_path), "mid_turn_steering": "on",
        }))
        (d / "prompt.md").write_text("You are a test agent.\n")
        mod = load_runtime(d)
        ag = mod.Agent(d)
        ag.steerable = True
        ag.start()

        def cancel_soon():
            assert arrived.wait(5), "ws handshake never reached server"
            ag.cancel()

        t = threading.Thread(target=cancel_soon, daemon=True)
        t.start()
        t0 = time.monotonic()
        with pytest.raises(mod.Cancelled):
            ag.submit("hello ws")
        assert time.monotonic() - t0 < 2.0
        assert ag._ws_off is False
        t.join(2)
    finally:
        release.set()
        listener.close()


def test_a_tool_result_written_as_content_parts_goes_out_as_a_string():
    # A model may keep a tool result as content parts; a gateway that wants a string refuses it with HTTP 422.
    chat = providers.Chat()
    parts = [{"type": "input_text", "text": "README.md"}, {"type": "output_text", "text": " done"}]
    items = [
        {"role": "user", "content": [{"type": "input_text", "text": "list files"}]},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "call_1", "content": parts},
        {"role": "user", "content": [{"type": "input_text", "text": "thanks"}]},
    ]
    agent = SimpleNamespace(cfg={"api_base": "https://gateway.example/v1", "model": "m", "send_reasoning": "auto"},
                            prompt="sys", items=items, tools=[])
    sent = [m for m in chat.body(agent)["messages"] if m["role"] == "tool"]
    assert sent == [{"role": "tool", "tool_call_id": "call_1", "content": "README.md done"}]
    assert items[2]["content"] == parts                      # the transcript is not rewritten


def test_a_tool_result_that_is_already_a_string_goes_out_unchanged():
    chat = providers.Chat()
    items = [{"role": "tool", "tool_call_id": "call_1", "content": "README.md"}]
    agent = SimpleNamespace(cfg={"api_base": "https://gateway.example/v1", "model": "m", "send_reasoning": "auto"},
                            prompt="sys", items=items, tools=[])
    assert [m for m in chat.body(agent)["messages"] if m["role"] == "tool"] == items


def test_responses_digest_preserves_nonempty_message_phase():
    resp = {"output": [
        {"type": "message", "role": "assistant", "id": "rs_1", "phase": "commentary",
         "content": [{"type": "output_text", "text": "Working on it."}]},
        {"type": "message", "role": "assistant", "id": "msg_2", "phase": "final_answer",
         "content": [{"type": "output_text", "text": "Done."}]},
        {"type": "message", "role": "assistant", "id": "msg_3", "phase": None,
         "content": [{"type": "output_text", "text": "Plain."}]},
        {"type": "message", "role": "assistant", "id": "msg_4", "phase": "",
         "content": [{"type": "output_text", "text": "Empty."}]},
    ]}
    kept, calls, text = providers.Responses().digest(resp)
    assert calls == [] and text == "Working on it.Done.Plain.Empty."
    assert [m.get("phase") for m in kept] == ["commentary", "final_answer", None, None]
    assert "phase" not in kept[2] and "phase" not in kept[3]


def test_responses_replays_assistant_message_phase_without_id(tmp_path):
    from fakes import FakeResponses, call, say

    commentary = {"type": "message", "id": "rs_commentary_1", "role": "assistant", "status": "completed",
                  "phase": "commentary", "content": [{"type": "output_text", "text": "Checking files."}]}
    srv = FakeResponses([[commentary, call("bash", 1, command="true")], [say("done")]])
    try:
        h = make_session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    replayed = [m for m in srv.requests[1]["input"] if m.get("type") == "message" and m.get("role") == "assistant"]
    assert len(replayed) == 1
    assert replayed[0]["phase"] == "commentary"
    assert "id" not in replayed[0]


def test_responses_prune_transformations_drops_only_removed_reasoning():
    items = [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "go"}]},
        {"type": "reasoning", "id": "rs_org", "summary": [], "encrypted_content": "e1"},
        {"type": "reasoning", "id": "rs_pfx", "summary": [], "encrypted_content": "e2"},
        {"type": "reasoning", "id": "rs_keep", "summary": [], "encrypted_content": "e3"},
        {"type": "reasoning", "id": "rs_new", "summary": [], "encrypted_content": "e4"},
        {"type": "reasoning", "summary": [], "encrypted_content": "e_noid"},
        {"type": "message", "role": "assistant", "id": "rs_org", "content": [{"type": "output_text", "text": "ok"}]},
    ]
    entries = [
        {"type": "reasoning", "id": "rs_org", "action": "removed", "reason": "organization_mismatch"},
        {"type": "reasoning", "id": "rs_pfx", "action": "removed", "reason": "prefix_mismatch"},
        {"type": "reasoning", "id": "rs_keep", "action": "kept"},
        {"type": "reasoning", "id": "rs_new", "action": "removed", "reason": "prefix_mismatch"},
        {"type": "message", "id": "rs_org", "action": "removed"},
        {"type": "reasoning", "id": "", "action": "removed"},
        "malformed",
    ]
    dropped = providers.Responses.prune_transformations(items, entries, keep_ids={"rs_new"})
    assert dropped == 2
    remaining = [(it.get("type"), it.get("id")) for it in items]
    assert remaining == [
        ("message", None),
        ("reasoning", "rs_keep"),
        ("reasoning", "rs_new"),
        ("reasoning", None),
        ("message", "rs_org"),
    ]


def test_official_astra_caches_instructions_only_in_the_outgoing_prefix():
    api = providers.Responses()
    user = api.user([{"type": "input_text", "text": "hello"}])
    status = api.note("[harness] turn 1")
    agent = SimpleNamespace(cfg={"model": "gpt-6.3-astra", "api_base": "https://gateway.example/v1"},
                            prompt="fixed", tools=[], items=[user, status], meta={"session_id": "same"})
    original = api.body(agent, plan=True)
    assert original["instructions"] == "fixed" and original["input"] == [user, status]
    expected = dict(original, instructions="", input=[api.note("fixed"), user, status])
    agent.cfg["api_base"] = api.api_base + "/"
    for plan in (True, False, True):
        assert api.body(agent, plan) == expected
        assert agent.items == [user, status]
    agent.cfg["cache_instructions"] = False  # A session saved before automatic caching.
    assert api.body(agent, plan=True) == expected


@pytest.mark.parametrize("overrides,summary", [
    ({"model": "gpt-6.2-astra"}, False), ({"model": "gpt-6.2-sol"}, False), ({"model": "gpt-6.1-sol"}, False),
    ({"model": "gpt-5"}, False), ({"model": "custom/gpt-6.3-astra"}, False),
    ({"reasoning_effort": "persistent"}, False), ({}, True),
    ({"api_base": "https://gateway.example/v1"}, False), ({"api_base": "https://api.openai.com/v1/custom"}, False),
    ({"gateway": {"api_base": "https://api.openai.com/v1"}}, False),
])
def test_other_requests_keep_top_level_instructions(overrides, summary):
    api = providers.Responses()
    cfg = {"model": "gpt-6.3-astra", "api_base": api.api_base, **overrides}
    agent = SimpleNamespace(cfg=cfg, prompt="fixed", tools=[], items=[api.user([{"type": "input_text", "text": "hi"}])],
                            meta={"session_id": "same"}, _compacting=summary)
    for plan in (True, False):
        agent.cfg.pop("cache_instructions", None)
        body = api.body(agent, plan)
        assert body["instructions"] == "fixed" and body["input"] == agent.items
        before = json.dumps(body)
        agent.cfg["cache_instructions"] = True
        assert json.dumps(api.body(agent, plan)) == before


@pytest.mark.parametrize("interactive", [True, False])
def test_new_astra_sessions_need_no_instruction_setting(tmp_path, monkeypatch, interactive):
    monkeypatch.setenv("FREEHAND_HOME", str(tmp_path))
    settings = {"provider": "openai-responses", "model": "gpt-6.3-astra"}
    path = tmp_path / "config.json"
    path.write_text(json.dumps(settings))
    cfg = session.new_config(tmp_path, interactive=interactive)
    assert "cache_instructions" not in cfg
    path.write_text(json.dumps({**settings, "cache_instructions": True}))
    assert session.new_config(tmp_path, interactive=interactive) == cfg
    api = providers.Responses()
    agent = SimpleNamespace(cfg=cfg, prompt="fixed", tools=[], items=[], meta={"session_id": "same"})
    assert api.body(agent, plan=False)["input"] == [api.note("fixed")]


@pytest.mark.parametrize("stop", ["max_tokens", "model_context_window_exceeded"])
def test_anthropic_only_continues_an_output_limit(tmp_path, monkeypatch, stop):
    first = [text("unfinished")]
    if stop != "max_tokens":
        first.append(tool_use("bash", 7, command="touch should-not-run"))
    srv = FakeAnthropic([(first, stop), [text("continued")]])
    try:
        h = anthropic_session(tmp_path, srv.url, monkeypatch, context_window=200000)
        a = load_runtime(h).Agent(h)
        a.start()
        status, answer = a.submit("start")
    finally:
        srv.close()
    if stop == "max_tokens":
        assert (status, answer) == ("replied", "continued")
        assert len(srv.requests) == 2 and "unfinished" in str(srv.requests[-1]["messages"])
    else:
        assert not (tmp_path / "work" / "should-not-run").exists()
        assert status == "context_full" and "200,000" in answer
        assert len(srv.requests) == meta(h)["model_calls"] == 1
        assert meta(h)["tool_calls"] == 0 and meta(h)["output_tokens"] > 0
        assert transcript(h) == srv.requests[0]["messages"]


def test_programmatic_tool_calling_is_opt_in_and_marks_only_bash():
    api = providers.Responses()
    bash = {"type": "function", "name": "bash", "description": "run", "parameters": {"type": "object"}}
    ask = {"type": "function", "name": "request_user_input", "description": "ask", "parameters": {"type": "object"}}
    tools = [bash, ask]
    agent = SimpleNamespace(cfg={"model": "gpt-6.2-sol"}, prompt="sys", tools=tools,
                            items=[api.user([{"type": "input_text", "text": "go"}])],
                            meta={"session_id": "same"})
    default_body = api.body(agent, plan=False)
    assert default_body["tools"] == tools
    assert all("allowed_callers" not in t for t in default_body["tools"])
    assert not any(t.get("type") == "programmatic_tool_calling" for t in default_body["tools"])

    agent.cfg["programmatic_tool_calling"] = True
    enabled_body = api.body(agent, plan=False)
    assert enabled_body["tools"][0]["allowed_callers"] == ["direct", "programmatic"]
    assert "allowed_callers" not in enabled_body["tools"][1]
    assert enabled_body["tools"][2] == {"type": "programmatic_tool_calling"}
    assert "allowed_callers" not in bash
    assert tools == [bash, ask]

    agent._compacting = True
    compact_body = api.body(agent, plan=False)
    assert compact_body["tools"] == tools


def test_programmatic_tool_calling_two_calls_program_only_continuation_and_replay(tmp_path):
    from fakes import FakeResponses, meta, say

    log_file = tmp_path / "work" / "runs.log"
    caller = {"type": "program", "caller_id": "call_prog_1"}
    prog = {"type": "program", "id": "prog_1", "call_id": "call_prog_1",
            "code": "const a = await tools.bash({command:'...'});", "fingerprint": "fp_opaque_1"}
    call_1 = {"type": "function_call", "id": "fc_1", "call_id": "call_b1", "name": "bash", "caller": caller,
              "arguments": json.dumps({"command": f"echo one >> '{log_file.as_posix()}' && echo alpha"})}
    call_2 = {"type": "function_call", "id": "fc_2", "call_id": "call_b2", "name": "bash", "caller": caller,
              "arguments": json.dumps({"command": f"echo two >> '{log_file.as_posix()}' && echo beta"})}
    prog_out = {"type": "program_output", "id": "prog_out_1", "call_id": "call_prog_1",
                "result": json.dumps({"diff": ["alpha", "beta"]}), "status": "completed"}

    srv = FakeResponses([[prog, call_1, call_2], [prog_out], [say("diff is alpha vs beta")]])
    try:
        h = make_session(tmp_path, srv.url, programmatic_tool_calling=True)
        rc = load_runtime(h).Agent(h).run()
    finally:
        srv.close()

    assert rc == 0
    m = meta(h)
    assert m["status"] == "done" and m["finish_summary"] == "diff is alpha vs beta"
    assert m["model_calls"] == 3 and m["bash_calls"] == 2
    assert log_file.read_text().splitlines() == ["one", "two"]

    req0_tools = srv.requests[0]["tools"]
    assert {"type": "programmatic_tool_calling"} in req0_tools
    bash_tool = next(t for t in req0_tools if t.get("name") == "bash")
    assert bash_tool["allowed_callers"] == ["direct", "programmatic"]
    assert srv.requests[0]["store"] is False

    req1_input = srv.requests[1]["input"]
    assert prog in req1_input
    replayed_calls = [it for it in req1_input if it.get("type") == "function_call"]
    assert [(it["call_id"], it["caller"], "id" in it) for it in replayed_calls] == [
        ("call_b1", caller, False), ("call_b2", caller, False),
    ]
    outs = [it for it in req1_input if it.get("type") == "function_call_output"]
    assert len(outs) == 2
    assert outs[0]["call_id"] == "call_b1" and outs[0]["caller"] == caller and "alpha" in outs[0]["output"]
    assert outs[1]["call_id"] == "call_b2" and outs[1]["caller"] == caller and "beta" in outs[1]["output"]

    req2_input = srv.requests[2]["input"]
    assert prog in req2_input
    assert prog_out in req2_input
    assert [it["call_id"] for it in req2_input if it.get("type") == "function_call_output"] == ["call_b1", "call_b2"]
    assert all(it["caller"] == caller for it in req2_input if it.get("type") == "function_call_output")
    assert "retrying" not in (h / "log" / "harness.log").read_text()


def test_program_output_incomplete_continues_without_empty_retry(tmp_path):
    from fakes import FakeResponses, meta, say

    prog = {"type": "program", "id": "prog_inc", "call_id": "call_prog_inc",
            "code": "await tools.bash({command:'echo hi'});", "fingerprint": "fp_inc"}
    prog_out = {"type": "program_output", "id": "prog_out_inc", "call_id": "call_prog_inc",
                "result": "timed out", "status": "incomplete"}
    srv = FakeResponses([[prog, prog_out], [say("program did not finish")]])
    try:
        h = make_session(tmp_path, srv.url, programmatic_tool_calling=True)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()

    m = meta(h)
    assert m["status"] == "done" and m["finish_summary"] == "program did not finish" and m["model_calls"] == 2
    assert prog in srv.requests[1]["input"] and prog_out in srv.requests[1]["input"]
    assert "retrying" not in (h / "log" / "harness.log").read_text()


def test_programmatic_caller_permission_and_direct_caller_echo(tmp_path):
    from fakes import FakeResponses, say

    marker = tmp_path / "work" / "should_not_exist"
    prog_caller = {"type": "program", "caller_id": "call_prog_9"}
    direct_caller = {"type": "direct"}
    bad_caller = {"type": "program", "caller_id": ""}
    fc_prog = {"type": "function_call", "id": "fc_p", "call_id": "call_p", "name": "bash", "caller": prog_caller,
               "arguments": json.dumps({"command": f"echo bad > '{marker.as_posix()}'"})}
    fc_empty_id = {"type": "function_call", "id": "fc_e", "call_id": "call_e", "name": "bash", "caller": bad_caller,
                   "arguments": json.dumps({"command": f"echo bad > '{marker.as_posix()}'"})}
    fc_direct = {"type": "function_call", "id": "fc_d", "call_id": "call_d", "name": "bash", "caller": direct_caller,
                 "arguments": json.dumps({"command": "echo direct-ok"})}
    srv = FakeResponses([[fc_prog, fc_empty_id, fc_direct], [say("done")]])
    try:
        h = make_session(tmp_path, srv.url, programmatic_tool_calling=False)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()

    assert not marker.exists()
    outs = {it["call_id"]: it for it in srv.requests[1]["input"] if it.get("type") == "function_call_output"}
    assert outs["call_p"]["caller"] == prog_caller and "not allowed" in outs["call_p"]["output"]
    assert outs["call_e"]["caller"] == bad_caller and "not allowed" in outs["call_e"]["output"]
    assert outs["call_d"]["caller"] == direct_caller and "direct-ok" in outs["call_d"]["output"]


def test_programmatic_caller_cannot_invoke_request_user_input(tmp_path):
    from fakes import FakeResponses, say

    asked = []

    class FakeAsk:
        spec = {"type": "function", "name": "request_user_input", "description": "ask",
                "parameters": {"type": "object"}}

        def __call__(self, *args, **kwargs):
            asked.append(args)
            return "answered"

    prog_caller = {"type": "program", "caller_id": "call_prog_u"}
    fc_ask = {"type": "function_call", "id": "fc_u", "call_id": "call_u", "name": "request_user_input",
              "caller": prog_caller, "arguments": json.dumps({"questions": [{"title": "Pick?"}]})}
    srv = FakeResponses([[fc_ask], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, programmatic_tool_calling=True)
        agent = load_runtime(h).Agent(h)
        agent.start()
        agent.user_input = FakeAsk()
        status, reply = agent.submit("go", interactive=True)
    finally:
        srv.close()

    assert (status, reply) == ("replied", "ok")
    assert asked == []
    assert "request_user_input" in [t.get("name") for t in srv.requests[0]["tools"]]
    ask_tool = next(t for t in srv.requests[0]["tools"] if t.get("name") == "request_user_input")
    assert "allowed_callers" not in ask_tool
    out = next(it for it in srv.requests[1]["input"] if it.get("type") == "function_call_output")
    assert out["call_id"] == "call_u" and out["caller"] == prog_caller and "not allowed" in out["output"]


def test_pair_calls_and_interrupted_preserve_caller(tmp_path):
    api = providers.Responses()
    caller = {"type": "program", "caller_id": "call_prog_r"}
    items = [
        {"type": "program", "id": "p1", "call_id": "call_prog_r", "code": "", "fingerprint": "fp"},
        {"type": "function_call", "call_id": "call_1", "name": "bash", "arguments": "{}", "caller": caller},
        {"type": "program_output", "id": "po1", "call_id": "call_prog_r", "result": "ok", "status": "completed"},
    ]
    assert api.pair_calls(items, "lost") == 1
    assert items[2]["type"] == "function_call_output"
    assert items[2]["call_id"] == "call_1" and items[2]["caller"] == caller
    assert items[2]["caller"] is not items[1]["caller"]

    h = make_session(tmp_path, "http://127.0.0.1:1", programmatic_tool_calling=True)
    agent = load_runtime(h).Agent(h)
    agent.start()
    agent.items = [
        {"type": "function_call", "call_id": "call_int", "name": "bash", "arguments": "{}", "caller": caller},
    ]
    agent.interrupted()
    out = next(it for it in agent.items if it.get("type") == "function_call_output")
    assert out["call_id"] == "call_int" and out["caller"] == caller
    assert out["caller"] is not agent.items[0]["caller"]


def test_config_rejects_non_bool_programmatic_tool_calling(tmp_path, monkeypatch):
    monkeypatch.setenv("FREEHAND_HOME", str(tmp_path))
    settings = {"provider": "openai-responses", "model": "gpt-6.2-sol"}
    path = tmp_path / "config.json"
    path.write_text(json.dumps(settings))
    assert not session.new_config(tmp_path, interactive=False).get("programmatic_tool_calling")
    path.write_text(json.dumps({**settings, "programmatic_tool_calling": True}))
    assert session.new_config(tmp_path, interactive=False)["programmatic_tool_calling"] is True

    h = make_session(tmp_path / "bad", "http://127.0.0.1:1", programmatic_tool_calling="yes")
    agent = load_runtime(h).Agent(h)
    agent.load_config()
    assert any("programmatic_tool_calling must be true or false" in note for note in agent.notes)


def test_is_program_only_helper():
    is_po = providers.Responses._is_program_only
    po = {"type": "program_output", "id": "po1", "call_id": "p1", "result": "ok", "status": "completed"}
    msg = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "done"}]}
    blank = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "  "}]}
    fc = {"type": "function_call", "call_id": "c1", "name": "bash", "arguments": "{}"}
    assert is_po([po]) is True
    assert is_po([{"type": "reasoning", "encrypted_content": "e"}, po, blank]) is True
    assert is_po([po, msg]) is False
    assert is_po([po, fc]) is False
    assert is_po([{"type": "reasoning", "encrypted_content": "e"}]) is False


def test_a_steer_in_flight_at_a_program_only_response_waits_in_the_inbox(tmp_path):
    import threading

    from fake_ws import FakeResponsesWS
    from fakes import say

    caller = {"type": "program", "caller_id": "call_prog_1"}
    prog = {"type": "program", "id": "prog_1", "call_id": "call_prog_1",
            "code": "await tools.bash({command: 'echo hi'});", "fingerprint": "fp_opaque_1"}
    fc = {"type": "function_call", "id": "fc_1", "call_id": "call_b1", "name": "bash", "caller": caller,
          "arguments": json.dumps({"command": "echo hi"})}
    prog_out = {"type": "program_output", "id": "po_1", "call_id": "call_prog_1",
                "result": json.dumps({"hi": "hi"}), "status": "completed"}
    srv = FakeResponsesWS([
        [prog, fc],                                               # the program starts and calls bash
        {"output": [prog_out], "hold": True, "continue": None},   # it completes while a steer is in flight
        [say("Noted, and done.")],
    ])
    try:
        h = make_session(tmp_path, srv.url, mid_turn_steering=True, programmatic_tool_calling=True)
        agent = load_runtime(h).Agent(h)
        agent.start()
        agent.steerable = True

        def steer():
            srv.holding.wait(10)            # the program-only response is held for the message the person typed
            agent.queue_message("also note this")

        threading.Thread(target=steer, daemon=True).start()
        status, reply = agent.submit("run it")
    finally:
        srv.close()

    assert (status, reply) == ("replied", "Noted, and done.")
    assert len(srv.creates) == 3 and len(srv.steers) == 1
    assert srv.steers[0]["input"] == "also note this"
    # The receive loop ends like at a tool call: the program's result is replayed on the next call, and the steer
    # waits in the inbox for that call instead of a continuation the service never sends.
    assert prog_out in srv.creates[2]["input"]
    assert "also note this" in json.dumps(srv.creates[2]["input"])
    assert agent.take_inbox() == [] and meta(h)["model_calls"] == 3


def test_compaction_keeps_program_span_whole():
    from freehand.runtime import compaction

    u1 = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "first " * 80}]}
    prog = {"type": "program", "id": "p1", "call_id": "cp1", "code": "x", "fingerprint": "fp"}
    fc = {"type": "function_call", "call_id": "c1", "name": "bash", "arguments": "{}",
          "caller": {"type": "program", "caller_id": "cp1"}}
    fco = {"type": "function_call_output", "call_id": "c1", "output": "ok",
           "caller": {"type": "program", "caller_id": "cp1"}}
    po = {"type": "program_output", "id": "po1", "call_id": "cp1", "result": "ok", "status": "completed"}
    a_end = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "final " * 20}]}
    assert compaction.prepare([u1, prog, fc, fco], keep_tokens=10) is None
    plan = compaction.prepare([u1, prog, fc, fco, po, a_end], keep_tokens=10)
    assert plan is not None and plan["kept"] == [a_end]
    api = providers.Responses()
    summary = compaction.serialize([u1, prog, fc, fco, po], api)
    assert "[Assistant program]: x" in summary
    assert "[Tool result]: ok" in summary
    assert "[Program result]: ok" in summary
    unfinished = {"type": "program_output", "id": "po2", "call_id": "cp2", "result": "timed out",
                  "status": "incomplete"}
    assert "[program incomplete]" in compaction.serialize([unfinished], api)
    huge = {"type": "program_output", "id": "po3", "call_id": "cp3", "result": "r" * 2500, "status": "completed"}
    assert "truncated" in compaction.serialize([huge], api)



def test_programmatic_result_is_checkpointed_with_caller_before_tool_end(tmp_path):
    from fakes import FakeResponses, say

    caller = {"type": "program", "caller_id": "program_checkpoint"}
    call = {"type": "function_call", "call_id": "checkpoint_call", "name": "bash",
            "arguments": json.dumps({"command": "echo checkpoint"}), "caller": caller}
    srv = FakeResponses([[call], [say("done")]])
    saved = []
    try:
        h = make_session(tmp_path, srv.url, programmatic_tool_calling=True)
        agent = load_runtime(h).Agent(h)

        def observe(kind, payload):
            if kind == "tool_end":
                saved.extend(it for it in transcript(h) if it.get("type") == "function_call_output")

        agent.observer = observe
        assert agent.run() == 0
    finally:
        srv.close()
    assert len(saved) == 1
    assert saved[0]["call_id"] == "checkpoint_call" and saved[0]["caller"] == caller
    assert "checkpoint" in saved[0]["output"]


def test_context_exhaustion_does_not_run_or_replay_partial_program_calls(tmp_path, monkeypatch):
    from fakes import FakeResponses

    caller = {"type": "program", "caller_id": "program_overflow"}
    output = {"type": "program_output", "call_id": "program_overflow", "result": "partial", "status": "incomplete"}
    call = {"type": "function_call", "call_id": "partial_call", "name": "bash",
            "arguments": json.dumps({"command": "echo partial"}), "caller": caller}
    srv = FakeResponses([[output, call]])
    ran = []
    try:
        h = make_session(tmp_path, srv.url, programmatic_tool_calling=True)
        agent = load_runtime(h).Agent(h)
        original = agent.call_model

        def exhausted():
            response = original()
            response.update(status="incomplete", incomplete_details={"reason": "context_window_exceeded"})
            return response

        monkeypatch.setattr(agent, "call_model", exhausted)
        monkeypatch.setattr(agent, "tool_bash", lambda *args: ran.append(args))
        agent.start()
        status, _ = agent.submit("start")
    finally:
        srv.close()
    assert status == "context_full"
    assert not ran and len(srv.requests) == 1
    assert all(it.get("type") not in ("function_call", "program_output") for it in agent.items)
