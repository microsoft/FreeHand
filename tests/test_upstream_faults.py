"""Faulty upstream replies, whatever the service: a reply that is not a finished response is retried, never kept, and
what a transcript cannot send (e.g. left by such a reply in an older session) stays out of the request."""
from __future__ import annotations

import json

import pytest

from fake_providers import FakeAnthropic, _Server, _sse, text, thinking, tool_use
from fakes import load_runtime, make_session, meta, send_json, transcript


def anthropic_session(tmp_path, url, monkeypatch):
    monkeypatch.setenv("FH_ANTHROPIC_KEY", "sk-ant-test")
    return make_session(tmp_path, url, provider="anthropic", api_key_env="FH_ANTHROPIC_KEY", model="claude-opus-5-5",
                        pricing_per_token=None)


def fast(h):
    mod = load_runtime(h)
    mod.RETRY_DELAY_S = 0.01
    return mod


def test_a_claude_stream_cut_before_message_stop_is_retried_not_kept(tmp_path, monkeypatch):
    srv = FakeAnthropic([("cut", [thinking("I'm thinking through how to", "")]),
                         [text("Done."), text("ok")]])
    try:
        h = anthropic_session(tmp_path, srv.url, monkeypatch)
        assert fast(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 2 and meta(h)["status"] == "done"
    blocks = [b for i in transcript(h) if isinstance(i.get("content"), list) for b in i["content"]]
    assert not any(b.get("type") == "thinking" for b in blocks)           # the cut reply never reached the transcript
    assert all(m["role"] != "assistant" or m["content"] for m in srv.requests[1]["messages"])


def test_a_claude_stream_with_zero_events_is_retried_not_kept(tmp_path, monkeypatch):
    def respond(handler, k, body):
        if k == 0:
            _sse(handler, [])
            return
        _sse(handler, [
            ("message_start", {"type": "message_start", "message": {
                "id": "msg_1", "type": "message", "role": "assistant", "model": body.get("model"), "content": [],
                "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 100, "output_tokens": 1}}}),
            ("content_block_start", {"type": "content_block_start", "index": 0,
                                     "content_block": {"type": "text", "text": ""}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                     "delta": {"type": "text_delta", "text": "ok"}}),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                               "usage": {"output_tokens": 5}}),
            ("message_stop", {"type": "message_stop"}),
        ])

    srv = _Server(respond)
    try:
        h = anthropic_session(tmp_path, srv.url, monkeypatch)
        assert fast(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 2 and meta(h)["status"] == "done"


def test_claude_requests_leave_out_what_the_api_rejects(tmp_path, monkeypatch):
    """The sequence a cut stream left in a real session (2026-11-03): a status note, then an assistant message with only
    an unsigned thinking block, then the person's messages. Sent as it was, every later request failed with HTTP 400
    ("messages.94: role 'system' must precede an 'assistant' message")."""
    h = anthropic_session(tmp_path, "http://127.0.0.1:9", monkeypatch)
    agent = load_runtime(h).Agent(h)
    agent.start()
    agent.items = [
        {"role": "user", "content": [text("task")]},
        {"role": "assistant", "content": [thinking("plan", "sig-1"), tool_use("bash", 1, command="ls")]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_bash_1", "content": "a"}]},
        {"role": "system", "content": "[harness] turn 1"},
        {"role": "assistant", "content": [thinking("I'm thinking through", "")]},
        {"role": "user", "content": [text("[harness] turn 2")]},
        {"role": "user", "content": [text(""), text("continue")]},
        {"role": "assistant", "content": [{"type": "redacted_thinking", "data": ""}, text("")]},
        {"role": "user", "content": []},
        {"role": "user", "content": [text("continue")]},
    ]
    sent = agent.provider.params(agent)["messages"]
    assert [m["role"] for m in sent] == ["user", "assistant", "user", "user", "user", "user", "user"]
    assert sent[3] == {"role": "user", "content": "[harness] turn 1"}     # no assistant follows it any more
    assert sent[5]["content"] == [text("continue")]
    blocks = [b for m in sent if isinstance(m["content"], list) for b in m["content"]]
    assert not any(b.get("type") in ("thinking", "redacted_thinking") and not (b.get("signature") or b.get("data"))
                   for b in blocks)
    assert not any(b.get("type") == "text" and not b.get("text") for b in blocks)
    assert agent.items[4]["content"] == [thinking("I'm thinking through", "")]   # the transcript keeps it as it is


def finished(k):
    return {"id": f"resp{k}", "status": "completed", "model": "fake", "output": [
        {"type": "message", "id": f"msg{k}", "role": "assistant", "status": "completed",
         "content": [{"type": "output_text", "text": "ok", "annotations": []}]}],
        "usage": {"input_tokens": 100, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 5}}


def test_responses_200_bodies_that_are_not_a_finished_response_are_retried(tmp_path):
    replies = [{"error": {"code": "server_error", "message": "upstream failed"}},   # failure reported with HTTP 200
               {"id": "resp1", "status": "in_progress", "output": []},           # not finished
               ["not", "a", "response"],
               finished(3)]
    srv = _Server(lambda handler, k, body: send_json(handler, 200, replies[k]))
    try:
        h = make_session(tmp_path, srv.url, stream=False)
        assert fast(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 4 and meta(h)["status"] == "done"


def test_responses_requests_leave_out_reasoning_that_cannot_verify(tmp_path):
    h = make_session(tmp_path, "http://127.0.0.1:9")
    agent = load_runtime(h).Agent(h)
    agent.start()
    agent.items = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "task"}]},
                   {"type": "reasoning", "id": "rs1", "summary": [], "encrypted_content": "enc"},
                   {"type": "reasoning", "id": "rs2", "summary": []},
                   {"type": "reasoning", "summary": [], "encrypted_content": ""}]
    sent = agent.provider.body(agent, False)["input"]
    assert [i.get("encrypted_content") for i in sent if i.get("type") == "reasoning"] == ["enc"]
    assert len(agent.items) == 4


def chat_session(tmp_path, url, monkeypatch):
    monkeypatch.setenv("FH_CHAT_KEY", "k")
    return make_session(tmp_path, url, provider="openai-chat", api_base=url + "/v1", api_key_env="FH_CHAT_KEY",
                        model="some-model")


def test_chat_json_replies_that_are_not_finished_are_retried(tmp_path, monkeypatch):
    done = {"model": "m", "usage": {"prompt_tokens": 10, "completion_tokens": 2}, "choices": [
        {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}]}
    replies = [{"error": "upstream timed out"},
               {"model": "m", "choices": [{"index": 0, "finish_reason": None,
                                           "message": {"role": "assistant", "content": "partial"}}]},
               {"model": "m", "choices": []},
               done]
    srv = _Server(lambda handler, k, body: send_json(handler, 200, replies[k]))
    try:
        h = chat_session(tmp_path, srv.url, monkeypatch)
        assert fast(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 4 and meta(h)["status"] == "done"
    assert not any("partial" in json.dumps(i) for i in transcript(h))


def test_chat_requests_leave_out_empty_assistant_messages(tmp_path, monkeypatch):
    h = chat_session(tmp_path, "http://127.0.0.1:9", monkeypatch)
    agent = load_runtime(h).Agent(h)
    agent.start()
    agent.items = [{"role": "user", "content": "task"},
                   {"role": "assistant", "content": None, "reasoning_content": "cut off"},
                   {"role": "assistant", "content": ""},
                   {"role": "assistant", "content": "ok"},
                   {"role": "user", "content": "continue"}]
    sent = agent.provider.body(agent)["messages"]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "user"]
    assert sent[2]["content"] == "ok"


# ---- replies whose JSON has another shape than the protocol gives it (issue #1434) ---- #
HI = {"model": "m", "choices": [{"index": 0, "delta": {"content": "hi"}}]}
CHAT_STOP = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
CHAT_USAGE = {"prompt_tokens": 7, "completion_tokens": 2}


def ask(tmp_path, monkeypatch, provider, answer):
    """One interactive message to a service that sends *answer* (SSE events, or a dict as one JSON body) every time.
    Returns the outcome, the agent and the number of requests."""
    monkeypatch.setenv("FH_ODD_KEY", "sk-test")
    srv = _Server(lambda handler, k, body: send_json(handler, 200, answer) if isinstance(answer, dict)
                  else _sse(handler, answer))
    try:
        h = make_session(tmp_path, srv.url, provider=provider, api_key_env="FH_ODD_KEY", pricing_per_token=None)
        agent = fast(h).Agent(h)
        agent.start()
        return agent.submit("hello"), agent, len(srv.requests)
    finally:
        srv.close()


def chat_events(*chunks):
    return [(None, c) for c in chunks] + [(None, "[DONE]")]


def claude_events(start=None, delta=None, block=None, **message):
    usage = {} if start is None else {"usage": start}
    return [(e["type"], e) for e in (
        {"type": "message_start", "message": {"id": "msg_1", "type": "message", "role": "assistant", "model": "m",
                                              "content": [], "stop_reason": None, "stop_sequence": None, **usage,
                                              **message}},
        {"type": "content_block_start", "index": 0, "content_block": block or {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "hi"}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
         **({} if delta is None else {"usage": delta})},
        {"type": "message_stop"})]


def responses_events(usage=None, content=None, before=()):
    item = {"type": "message", "role": "assistant", "content": content or [{"type": "output_text", "text": "hi"}]}
    return [*before,
            ("response.output_item.done", {"type": "response.output_item.done", "output_index": 0, "item": item}),
            ("response.completed", {"type": "response.completed",
                                    "response": {"id": "r", "status": "completed", "usage": usage}})]


@pytest.mark.parametrize("provider, answer, tokens", [
    *[("openai-chat", chat_events(odd, HI, {**CHAT_STOP, "usage": CHAT_USAGE}), (7, 2))
      for odd in ("null", "[]", '"ping"', "1", {"choices": [None]}, {"choices": None}, {"choices": [{"delta": None}]})],
    *[("openai-chat", chat_events(HI, {**CHAT_STOP, "usage": usage}), (0, 0)) for usage in ("none", [1], 5)],
    ("openai-chat", chat_events(HI, {**CHAT_STOP, "usage": {**CHAT_USAGE, "prompt_tokens_details": 5,
                                                            "completion_tokens_details": "x"}}), (7, 2)),
    ("openai-chat", chat_events(HI, {**CHAT_STOP, "usage": {"prompt_tokens": "n/a", "completion_tokens": 2}}), (0, 2)),
    ("openai-chat", chat_events(HI, {**CHAT_STOP, "usage": CHAT_USAGE}, {"choices": [], "usage": "none"}), (7, 2)),
    ("openai-chat", {"choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}], "usage": "none"}, (0, 0)),
    ("anthropic", claude_events(None, {"output_tokens": 2}), (0, 2)),
    ("anthropic", claude_events({"input_tokens": 7, "output_tokens": 1}, None), (7, 1)),
    ("anthropic", claude_events(None, None), (0, 0)),
    ("anthropic", claude_events("none", "none"), (0, 0)),
    ("openai-responses", responses_events(before=[(None, "null"), (None, "[]")]), (0, 0)),
    ("openai-responses", responses_events("none"), (0, 0)),
    ("openai-responses", responses_events({"input_tokens": 7, "output_tokens": 2, "input_tokens_details": 3}), (7, 2)),
])
def test_an_answer_with_empty_events_or_odd_usage_is_kept(tmp_path, monkeypatch, provider, answer, tokens):
    (status, summary), agent, requests = ask(tmp_path, monkeypatch, provider, answer)
    assert (status, summary, requests) == ("replied", "hi", 1)
    assert (agent.meta["input_tokens"], agent.meta["output_tokens"]) == tokens


@pytest.mark.parametrize("last, expected", [
    ({"prompt_tokens": None, "completion_tokens": "invalid"}, (7, 2)),
    ({"prompt_tokens": -1, "completion_tokens": "4"}, (7, 4)),
    ({"prompt_tokens": False, "completion_tokens": -0.8}, (7, 2)),
    ({"total_tokens": 9}, (7, 2)),
    ({"prompt_tokens": 7}, (7, 2)),
    ({"completion_tokens": 3}, (7, 3)),
    ({"prompt_tokens": 0, "completion_tokens": 0}, (0, 0)),
])
def test_later_chat_usage_only_replaces_counts_it_reports(tmp_path, monkeypatch, last, expected):
    stream = chat_events(HI, {**CHAT_STOP, "usage": CHAT_USAGE}, {"choices": [], "usage": last})
    reply, agent, requests = ask(tmp_path, monkeypatch, "openai-chat", stream)
    assert reply == ("replied", "hi") and requests == 1
    assert (agent.meta["input_tokens"], agent.meta["output_tokens"]) == expected


@pytest.mark.parametrize("first, last, expected", [
    ({"prompt_cache_hit_tokens": 3}, {"prompt_tokens_details": {"cached_tokens": 0}}, 0),
    ({"prompt_tokens_details": {"cached_tokens": 3}}, {"prompt_cache_hit_tokens": 0}, 0),
    ({"prompt_tokens_details": {"cached_tokens": 3}}, {"prompt_cache_hit_tokens": 5}, 5),
    ({"prompt_cache_hit_tokens": 3}, {"prompt_tokens_details": {"cached_tokens": -1}}, 3),
    ({}, {"prompt_cache_hit_tokens": 3, "prompt_tokens_details": {"cached_tokens": 0}}, 0),
])
def test_chat_stream_merges_both_names_for_cached_tokens(tmp_path, monkeypatch, first, last, expected):
    stream = chat_events(HI, {**CHAT_STOP, "usage": {**CHAT_USAGE, **first}}, {"choices": [], "usage": last})
    reply, agent, requests = ask(tmp_path, monkeypatch, "openai-chat", stream)
    assert reply == ("replied", "hi") and requests == 1
    assert agent.meta["cached_tokens"] == expected


def test_chat_usage_keeps_cache_details_omitted_from_a_later_chunk(tmp_path, monkeypatch):
    usage = {**CHAT_USAGE, "prompt_tokens_details": {"cached_tokens": 3, "cache_write_tokens": 1}}
    last = {"choices": [], "usage": {"prompt_tokens_details": {"cache_write_tokens": 0}}}
    stream = chat_events(HI, {**CHAT_STOP, "usage": usage}, last, {"choices": [], "usage": {"total_tokens": 9}})
    reply, agent, requests = ask(tmp_path, monkeypatch, "openai-chat", stream)
    assert reply == ("replied", "hi") and requests == 1
    assert (agent.meta["cached_tokens"], agent.meta["cache_write_tokens"]) == (3, 0)


@pytest.mark.parametrize("provider, answer", [
    ("openai-chat", chat_events({"choices": {"delta": {"content": "hi"}}}, CHAT_STOP)),
    ("openai-chat", chat_events({"choices": ["hi"]}, CHAT_STOP)),
    ("openai-chat", chat_events({"choices": [{"delta": "hi"}]}, CHAT_STOP)),
    ("openai-chat", {"choices": ["hi"]}),
    ("anthropic", [("message_start", {"type": "message_start"})]),
    ("anthropic", claude_events({"input_tokens": 1}, {"output_tokens": 1}, content=None)),
    ("anthropic", [("message", HI), ("message", CHAT_STOP)]),
    ("openai-responses", responses_events(content="hi")),
    ("openai-responses", responses_events(content=["hi"])),
    ("openai-responses", [("response.completed", {"type": "response.completed", "response": "hi"})]),
    ("openai-responses", {"status": "completed", "output": ["hi"]}),
])
def test_a_reply_in_another_format_says_so_after_one_retry(tmp_path, monkeypatch, provider, answer):
    (status, summary), agent, requests = ask(tmp_path, monkeypatch, provider, answer)
    assert status == "error" and requests == 2
    assert summary.startswith("127.0.0.1 sent a reply that could not be read") and provider in summary
    assert not any(i.get("role") == "assistant" for i in agent.items)


@pytest.mark.parametrize("event", [
    {"type": "error", "error": "model is overloaded"},
    {"type": "response.failed", "response": {"error": "model is overloaded"}},
])
def test_a_responses_failure_given_as_text_reaches_the_person(tmp_path, monkeypatch, event):
    (status, summary), _, _ = ask(tmp_path, monkeypatch, "openai-responses", [(event["type"], event)])
    assert status == "error" and "model is overloaded" in summary
