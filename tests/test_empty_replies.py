"""An accepted upstream request without an answer must not finish the person's turn."""
from __future__ import annotations

import json

import pytest

from fake_providers import FakeAnthropic, FakeChat, _Server, _sse, text, thinking, tool_use
from fakes import FakeResponses, call, load_runtime, make_session, meta, say, send_json, transcript


@pytest.fixture(params=["chat-null", "chat-space", "chat-thinking", "chat-json", "responses-empty",
                        "responses-space", "anthropic-empty", "anthropic-thinking"])
def upstream(request, monkeypatch):
    case = request.param
    if case.startswith("chat"):
        empty = {"chat-null": {}, "chat-space": {"content": " \n\t"},
                 "chat-thinking": {"reasoning": "Still thinking."}, "chat-json": ("json", {})}[case]
        return (FakeChat, empty, {"content": "Finished."}, {"tool_calls": [("bash", {"command": "echo checked"})]},
                {"provider": "openai-chat", "model": "gw-gemini-4-carbon"}, "messages")
    if case.startswith("responses"):
        empty = [] if case == "responses-empty" else [say(" \n\t")]
        return (FakeResponses, empty, [say("Finished.")], [call("bash", 1, command="echo checked")],
                {"provider": "openai-responses"}, "input")
    empty = [] if case == "anthropic-empty" else [thinking("Still thinking.", "sig")]
    monkeypatch.setenv("FH_EMPTY_TEST_KEY", "test-key")
    return (FakeAnthropic, empty, [text("Finished.")], [tool_use("bash", 1, command="echo checked")],
            {"provider": "anthropic", "model": "claude-opus-5-5", "auth": "api_key",
             "api_key_env": "FH_EMPTY_TEST_KEY"}, "messages")


def agent_for(tmp_path, srv, config):
    # A scripted server that fails closes the connection. That must fail the test, not be waited out as an outage.
    h = make_session(tmp_path, srv.url, **{"auth": "none", "unbounded_connection_retries": False, **config})
    mod = load_runtime(h)
    mod.RETRY_DELAY_S = 0.01
    return h, mod.Agent(h)


def context(request, key):
    # Claude's cache breakpoints move after an accepted request, even when its conversation has not changed.
    items = json.loads(json.dumps(request[key]))
    for item in items:
        if isinstance(item.get("content"), list):
            for part in item["content"]:
                part.pop("cache_control", None)
    return items


def test_empty_reply_after_a_tool_retries_the_same_context_and_keeps_usage(tmp_path, upstream):
    factory, empty, final, tool, config, key = upstream
    srv = factory([tool, empty, final])
    try:
        h, agent = agent_for(tmp_path, srv, config)
        assert agent.run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 3
    assert context(srv.requests[1], key) == context(srv.requests[2], key)
    saved = meta(h)
    assert saved["status"] == "done" and saved["finish_summary"] == "Finished."
    assert saved["bash_calls"] == 1 and saved["model_calls"] == 3
    journal = [json.loads(line) for line in (h / "log" / "journal.jsonl").read_text().splitlines()]
    calls = [e for e in journal if e["kind"] == "model_call"]
    assert saved["output_tokens"] == sum(e["output_tokens"] for e in calls)
    assert [e["text"] for e in journal if e["kind"] == "assistant"] == ["Finished."]


@pytest.mark.parametrize("interactive", [False, True])
def test_three_empty_replies_fail_instead_of_reporting_success(tmp_path, upstream, interactive):
    factory, empty, final, tool, config, key = upstream
    srv = factory([tool, empty, empty, empty, final])
    try:
        h, agent = agent_for(tmp_path, srv, config)
        if interactive:
            agent.start()
            status, summary = agent.submit("check this")
            assert status == "error" and "no final answer" in summary
        else:
            assert agent.run() == 1
    finally:
        srv.close()
    assert len(srv.requests) == 4
    assert context(srv.requests[1], key) == context(srv.requests[2], key) == context(srv.requests[3], key)
    saved = meta(h)
    assert saved["status"] == "error" and "3 consecutive responses" in saved["finish_summary"]
    assert "/rewind" not in saved["finish_summary"] and "shorten" not in saved["finish_summary"]
    assert saved["bash_calls"] == 1 and saved["model_calls"] == 4
    assert "Finished." not in json.dumps(transcript(h))


@pytest.mark.parametrize("stops, expected", [
    ([None] * 3, "no final answer"),  # incomplete without incomplete_details
    (["other"] * 3, "no final answer"),
    (["completed"] * 3, "no final answer"),
    (["length", "max_output_tokens", "completed"], "token limit"),
])
def test_empty_responses_share_a_retry_limit_and_remember_token_stops(tmp_path, stops, expected):
    def respond(handler, k, body):
        stop = stops[k] if k < len(stops) else stops[-1]
        response = {"status": "completed" if stop == "completed" else "incomplete", "output": [],
                    "usage": {"input_tokens": 8191}}
        if stop and stop != "completed":
            response["incomplete_details"] = {"reason": stop}
        send_json(handler, 200, response)

    paste = "sample log\n" * 2000
    srv = _Server(respond)
    try:
        h, agent = agent_for(tmp_path, srv, {"context_window": 8192, "max_turns": 5})
        agent.start()
        status, message = agent.submit(paste)
    finally:
        srv.close()
    assert status == "error" and "context full" not in message.lower()
    assert expected in message
    assert "/rewind" not in message and "shorten" not in message
    assert ("token limit" in message) == (expected == "token limit")
    original = [agent.provider.user([{"type": "input_text", "text": paste}])]
    assert [request["input"] for request in srv.requests] == [original] * 3
    assert transcript(h) == original and not agent.notes


@pytest.mark.parametrize("provider", ["openai-responses", "anthropic", "openai-chat"])
@pytest.mark.parametrize("case", ["continue", "repeat", "disabled", "unverifiable"])
def test_output_limit_during_reasoning_alone_is_limited_only_when_no_reasoning_goes_back(tmp_path, monkeypatch,
                                                                                         provider, case):
    # Reasoning the service takes back is continued as before, however often it is cut off: the answer comes only
    # once the earlier work and the usual cutoff notes are back. When none of it can go back the model is still
    # told it was cut off, as before, but each try starts over, so three in a row end the turn.
    needed = {"continue": 1, "repeat": 4}.get(case)
    lead = 0

    def resumed(body):
        items = context(body, key)
        return items.count(wire) == needed == json.dumps(items).count("response was cut off")

    if provider == "openai-responses":
        wire = {"type": "reasoning", "summary": [], "encrypted_content": "enc" if case != "unverifiable" else ""}
        kept = {**wire, "id": "rs1"}

        def respond(handler, k, body):
            done = resumed(body)
            reply = {"status": "completed", "output": [say("Finished.")]} if done else {
                "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}, "output": [kept]}
            usage = {"input_tokens": 1000, "output_tokens": 40, "output_tokens_details": {
                "reasoning_tokens": 0 if done else 40}}
            send_json(handler, 200, {**reply, "usage": usage})

        srv = _Server(respond)
        config, key = {"provider": provider, "model": "gpt-6-astra"}, "input"
    elif provider == "anthropic":
        monkeypatch.setenv("FH_EMPTY_TEST_KEY", "test-key")
        block = thinking("Still thinking.", "sig" if case != "unverifiable" else "")
        wire = kept = {"role": "assistant", "content": [block]}
        srv = FakeAnthropic([lambda body: [text("Finished.")] if resumed(body) else ([block], "max_tokens")] * 6)
        config = {"provider": provider, "model": "claude-opus-5-5", "auth": "api_key",
                  "api_key_env": "FH_EMPTY_TEST_KEY"}
        key = "messages"
    else:
        # A service that verifies reasoning_details gets them back. One that only shows its reasoning does not:
        # without content that message is left off the wire, so nothing of the reply would reach the model.
        reasoning = {"reasoning_content": "Still thinking."}
        if case != "unverifiable":
            reasoning["reasoning_details"] = [{"type": "reasoning.encrypted", "data": "enc", "index": 0}]
        wire = kept = {"role": "assistant", "content": "", **reasoning}

        def respond(handler, k, body):
            choice = {"message": {"role": "assistant", "content": None, **reasoning}, "finish_reason": "length"}
            if resumed(body):
                choice = {"message": {"role": "assistant", "content": "Finished."}, "finish_reason": "stop"}
            send_json(handler, 200, {"choices": [choice], "usage": {"prompt_tokens": 1000, "completion_tokens": 40}})

        srv = _Server(respond)
        config, key, lead = {"provider": provider}, "messages", 1  # after the system message
    try:
        h, agent = agent_for(tmp_path, srv, {**config, "max_turns": 8, "context_window": 8192,
                                             "reasoning_effort": "high",
                                             "max_output_tokens": 40, "keep_reasoning_items": case != "disabled"})
        agent.start()
        status, summary = agent.submit("check this")
    finally:
        srv.close()
    original = [agent.provider.user([{"type": "input_text", "text": "check this"}])]
    requests = [context(request, key)[lead:] for request in srv.requests]
    attempts = needed + 1 if needed else 3
    assert len(requests) == attempts and requests[0] == original
    if needed:
        assert (status, summary) == ("replied", "Finished.")
        for before, items in zip(requests, requests[1:]):
            # Append-only: the reasoning, then the note. Nothing is taken back and no blank assistant turn is added.
            assert items[:len(before)] == before and items[len(before)] == wire
            assert json.dumps(items[len(before) + 1:]).count("response was cut off") == 1
            assert items[-1].get("role") != "assistant"  # not an assistant prefill
        assert transcript(h).count(kept) == needed
    else:
        assert status == "error" and "token limit" in summary and "reasoning" in summary
        for k, items in enumerate(requests):
            assert items[0] == original[0] and json.dumps(items).count("response was cut off") == k
            assert wire not in items and "Still thinking" not in json.dumps(items)
        assert json.dumps(transcript(h)).count("response was cut off") == 2
    assert not agent.notes
    saved = meta(h)
    assert saved["model_calls"] == attempts
    assert (saved["input_tokens"], saved["output_tokens"]) == (attempts * 1000, attempts * 40)
    if provider == "openai-responses":
        assert saved["reasoning_tokens"] == 40 * (needed or 3)


@pytest.mark.parametrize("config, sent_back", [
    ({}, False),                                   # a generic server may reject the field: never sent back
    ({"send_reasoning": "on"}, True),
    ({"model": "deepseek-reasoner"}, True),        # expects its reasoning_content back
])
def test_chat_reasoning_cut_off_continues_where_the_service_takes_reasoning_content_back(tmp_path, config, sent_back):
    earlier = {"role": "assistant", "content": "", "reasoning_content": "Still thinking."}

    def respond(handler, k, body):
        choice = {"message": {**earlier, "content": None}, "finish_reason": "length"}
        if earlier in body["messages"]:
            choice = {"message": {"role": "assistant", "content": "Finished."}, "finish_reason": "stop"}
        send_json(handler, 200, {"choices": [choice], "usage": {"prompt_tokens": 1000, "completion_tokens": 40}})

    srv = _Server(respond)
    try:
        h, agent = agent_for(tmp_path, srv, {"provider": "openai-chat", "max_turns": 5, "context_window": 8192,
                                             **config})
        agent.start()
        status, summary = agent.submit("check this")
    finally:
        srv.close()
    first = srv.requests[0]["messages"]
    if sent_back:
        assert (status, summary) == ("replied", "Finished.") and len(srv.requests) == 2
        assert srv.requests[1]["messages"][:len(first) + 1] == [*first, earlier]
        assert json.dumps(srv.requests[1]["messages"]).count("response was cut off") == 1
    else:
        assert status == "error" and "token limit" in summary and "reasoning" in summary
        assert len(srv.requests) == 3 and not agent.notes
        for k, request in enumerate(srv.requests):
            # Told it was cut off, as before, but the reasoning itself stays off the wire.
            assert request["messages"][:len(first)] == first and "Still thinking" not in json.dumps(request)
            assert json.dumps(request["messages"]).count("response was cut off") == k


@pytest.mark.parametrize("provider", ["openai-chat", "anthropic"])
@pytest.mark.parametrize("used", [1000, 8150])
def test_reasoning_that_goes_back_is_limited_only_where_replies_end_at_the_window(tmp_path, monkeypatch, provider,
                                                                                  used):
    # A reasoning model behind a server that silently drops what does not fit: every reply is reasoning that
    # goes back, no request is refused and the reported input never passes the window. With room left that is
    # work in progress, as it always was. At the end of the window there is nowhere to go on to.
    if provider == "anthropic":
        monkeypatch.setenv("FH_EMPTY_TEST_KEY", "test-key")
        block = thinking("Still thinking.", "sig")
        earlier, key = {"role": "assistant", "content": [block]}, "messages"
        srv = FakeAnthropic([([block], "max_tokens")] * 6, usage={"input_tokens": used})    # and 40 tokens out
        config = {"provider": provider, "model": "claude-opus-5-5", "auth": "api_key",
                  "api_key_env": "FH_EMPTY_TEST_KEY"}
    else:
        earlier, key = {"role": "assistant", "content": "", "reasoning_content": "Still thinking."}, "messages"
        srv = _Server(lambda handler, k, body: send_json(handler, 200, {
            "choices": [{"message": {**earlier, "content": None}, "finish_reason": "length"}],
            "usage": {"prompt_tokens": used, "completion_tokens": 40}}))
        config = {"provider": provider, "model": "qwen3:8b"}
    try:
        h, agent = agent_for(tmp_path, srv, {**config, "max_turns": 6, "context_window": 8192})
        agent.start()
        status, summary = agent.submit("sample log\n" * 2000)
    finally:
        srv.close()
    requests = [context(request, key) for request in srv.requests]
    for k, (before, items) in enumerate(zip(requests, requests[1:]), 1):
        assert items[:len(before)] == before and items[len(before)] == earlier       # append-only, as before
        assert items.count(earlier) == k == json.dumps(items).count("response was cut off")
    if used == 1000:
        assert status == "stopped_max_turns" and len(requests) == 6
    else:
        assert status == "error" and "token limit" in summary and "reasoning" not in summary
        assert len(requests) == 3 and meta(h)["model_calls"] == 3
        assert json.dumps(transcript(h)).count("Still thinking.") == 2      # the third ends the turn instead


@pytest.mark.parametrize("provider", ["openai-responses", "openai-chat"])
@pytest.mark.parametrize("inputs, finishes", [
    ([996_000, 996_100, 996_200, 996_300], True),   # thousands of tokens left, and each request counted for more
    ([999_950] * 4, False),                         # the reply fills what is left, and nothing is ever refused
])
def test_reasoning_near_the_end_of_a_large_window_goes_on_while_there_is_room(tmp_path, provider, inputs, finishes):
    # A context meter rounds both to 100% of a million tokens. Only the second has nowhere to continue to.
    def respond(handler, k, body):
        # Answers however often it is asked, so a loop that does not end is counted below instead of failing here.
        used = inputs[min(k, 3)]
        usage = {"input_tokens": used, "output_tokens": 40, "output_tokens_details": {"reasoning_tokens": 40}}
        done = finishes and k >= 3
        if provider == "openai-responses":
            reasoning = {"type": "reasoning", "id": f"rs{k}", "summary": [], "encrypted_content": f"enc{k}"}
            reply = {"status": "completed", "output": [say("Finished.")]} if done else {
                "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}, "output": [reasoning]}
            return send_json(handler, 200, {**reply, "usage": usage})
        message = {"role": "assistant", "content": "Finished."} if done else {
            "role": "assistant", "content": None, "reasoning_content": f"enc{k}"}
        send_json(handler, 200, {
            "choices": [{"message": message, "finish_reason": "stop" if done else "length"}],
            "usage": {"prompt_tokens": used, "completion_tokens": 40,
                      "completion_tokens_details": {"reasoning_tokens": 40}}})

    srv = _Server(respond)
    try:
        config = {"provider": provider, "model": "gpt-6-astra" if provider == "openai-responses" else "qwen3:8b"}
        h, agent = agent_for(tmp_path, srv, {**config, "context_window": 1_000_000, "max_output_tokens": 40,
                                             "max_turns": 8})
        agent.start()
        status, summary = agent.submit("check this")
    finally:
        srv.close()
    key = "input" if provider == "openai-responses" else "messages"
    for k, request in enumerate(srv.requests):
        # Each cutoff's own reasoning went back, in order, with one note each.
        sent = json.dumps(request[key])
        assert [n for n in range(4) if f'"enc{n}"' in sent] == list(range(k))
        assert sent.count("response was cut off") == k
    if finishes:
        assert (status, summary) == ("replied", "Finished.") and len(srv.requests) == 4
    else:
        assert status == "error" and "token limit" in summary and "reasoning" not in summary
        assert len(srv.requests) == 3


@pytest.mark.parametrize("provider", ["openai-responses", "anthropic"])
@pytest.mark.parametrize("details", [None, {"reason": "other"}])
@pytest.mark.parametrize("replayable", [True, False])
def test_reasoning_cut_off_without_a_known_reason_continues_when_it_can_go_back(tmp_path, provider, details,
                                                                                 replayable):
    # Not every relay names why it stopped. Whether there is something to continue from does not depend on the name.
    # Scripted at the loop: Anthropic's own transport reports only a named stop as incomplete.
    h = make_session(tmp_path, "http://127.0.0.1:1", provider=provider, max_turns=6, context_window=8192)
    mod = load_runtime(h)
    mod.RETRY_DELAY_S = 0.01
    agent = mod.Agent(h)
    agent.start()
    if provider == "openai-responses":
        kept = {"type": "reasoning", "summary": [], "encrypted_content": "enc" if replayable else ""}
        output, final = [kept], [say("Finished.")]
    else:
        output, final = [thinking("Still thinking.", "sig" if replayable else "")], [text("Finished.")]
        kept = {"role": "assistant", "content": output}
    sent = []

    def respond():
        wire = agent.provider.sendable(agent.items)
        sent.append(wire)
        # The answer comes only once the earlier reasoning and one cutoff note are back.
        if wire.count(kept) == 1 == json.dumps(wire).count("response was cut off"):
            return {"status": "completed", "output": final, "usage": {"input_tokens": 1100, "output_tokens": 5}}
        return {"status": "incomplete", "incomplete_details": details, "output": output,
                "usage": {"input_tokens": 1000, "output_tokens": 40}}

    agent.call_model = respond
    status, summary = agent.submit("check this")
    original = [agent.provider.user([{"type": "input_text", "text": "check this"}])]
    if replayable:
        assert (status, summary) == ("replied", "Finished.")
        assert len(sent) == 2 and sent[0] == original and sent[1][:2] == [*original, kept]
        saved = transcript(h)
        assert saved.count(kept) == 1 and json.dumps(saved).count("response was cut off") == 1
    else:
        assert status == "error" and "no final answer" in summary and "token limit" not in summary
        assert len(sent) == 3 and all(wire[0] == original[0] and kept not in wire for wire in sent)
        assert [json.dumps(wire).count("response was cut off") for wire in sent] == [0, 1, 2]
    assert not agent.notes and agent.meta["model_calls"] == len(sent)


@pytest.mark.parametrize("provider", ["openai-responses", "anthropic"])
@pytest.mark.parametrize("script, ends", [
    ("EEWA", "replied"),     # the first reasoning to go back is continued, whatever came before it
    ("EEWWW", "error"),      # but not for ever: the third in a row to end at the window ends the turn
    ("WWEEE", "error"),
    ("EWEWE", "error"),      # and neither kind of reply starts the other's count again
])
def test_empty_replies_do_not_use_up_the_continuation_of_reasoning_cut_off_at_the_window(tmp_path, provider, script,
                                                                                        ends):
    # E: a completed reply with nothing in it. W: reasoning that goes back, cut off where the window ends.
    h = make_session(tmp_path, "http://127.0.0.1:1", provider=provider, max_turns=8, context_window=200000)
    mod = load_runtime(h)
    mod.RETRY_DELAY_S = 0
    agent = mod.Agent(h)
    agent.start()
    if provider == "openai-responses":
        kept = {"type": "reasoning", "summary": [], "encrypted_content": "enc"}
        output, final = [kept], [say("Finished.")]
    else:
        output, final = [thinking("Still thinking.", "sig")], [text("Finished.")]
        kept = {"role": "assistant", "content": output}
    sent = []

    def respond():
        sent.append(agent.provider.sendable(agent.items))
        step = script[min(len(sent), len(script)) - 1]     # the last step again, should the loop not stop
        if step == "W":
            return {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}, "output": output,
                    "usage": {"input_tokens": 180000, "output_tokens": 20000}}
        return {"status": "completed", "output": final if step == "A" else [], "usage": {"input_tokens": 180000}}

    agent.call_model = respond
    status, summary = agent.submit("check this")
    assert status == ends and len(sent) == len(script) == agent.meta["model_calls"]
    original = [agent.provider.user([{"type": "input_text", "text": "check this"}])]
    for k, wire in enumerate(sent):
        # Each cutoff before this request went back with one note. An empty reply added nothing.
        back = script[:k].count("W")
        assert wire[:1] == original and wire.count(kept) == back == json.dumps(wire).count("response was cut off")
    if ends == "replied":
        assert summary == "Finished." and sent[3][:2] == [*original, kept]
    else:
        assert "token limit" in summary and "reasoning" not in summary
    assert not agent.notes


def test_empty_replies_after_a_continued_reasoning_cutoff_are_still_limited(tmp_path):
    h = make_session(tmp_path, "http://127.0.0.1:1", max_turns=6, context_window=8192)
    mod = load_runtime(h)
    mod.RETRY_DELAY_S = 0.01
    agent = mod.Agent(h)
    agent.start()
    follow = agent.provider.user([{"type": "input_text", "text": "also this"}])
    reasoning = {"type": "reasoning", "summary": [], "encrypted_content": "enc"}
    cutoff = {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}
    replies = iter([
        {**cutoff, "output": [reasoning, follow], "_steered": ["also this"]},
        {**cutoff, "output": []},
        {"status": "incomplete", "output": []},
        {"status": "completed", "output": []},
    ])
    sent = []

    def respond():
        sent.append(list(agent.items))
        if len(sent) == 1:
            agent.queue_message("also this")
        return next(replies)

    agent.call_model = respond
    status, summary = agent.submit("check this")
    assert status == "error" and "token limit" in summary and "reasoning" not in summary and len(sent) == 4
    # Only the first cutoff had something to continue from. The three after it retry the same request.
    assert sent[1] == sent[2] == sent[3] == transcript(h)
    assert sent[1][:3] == [*sent[0], reasoning, follow] and not agent.take_inbox()
    assert json.dumps(sent[1]).count("response was cut off") == 1


def test_another_tool_resets_the_empty_reply_count(tmp_path):
    srv = FakeChat([{}, {}, {"tool_calls": [("bash", {"command": "echo checked"})]},
                    {}, {}, {"content": "Finished."}])
    try:
        h, agent = agent_for(tmp_path, srv, {"provider": "openai-chat"})
        assert agent.run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 6 and meta(h)["bash_calls"] == 1
    assert meta(h)["finish_summary"] == "Finished."


def test_an_empty_response_keeps_a_message_delivered_mid_call(tmp_path, monkeypatch):
    h = make_session(tmp_path, "http://127.0.0.1:9", auth="none")
    mod = load_runtime(h)
    mod.RETRY_DELAY_S = 0.01
    agent = mod.Agent(h)
    agent.start()
    sent = []

    def respond():
        sent.append(list(agent.items))
        if len(sent) == 1:
            agent.queue_message("also check this")
            return {"status": "completed", "_steered": ["also check this"], "output": [
                agent.provider.user([{"type": "input_text", "text": "also check this"}])]}
        return {"status": "completed", "output": [say("Finished.")]}

    monkeypatch.setattr(agent, "call_model", respond)
    assert agent.submit("check this") == ("replied", "Finished.")
    delivered = [item for item in sent[1] if "also check this" in json.dumps(item)]
    assert len(delivered) == 1 and delivered[0]["role"] == "user"
    assert agent.take_inbox() == []


@pytest.mark.parametrize("kind", ["responses", "responses-filter", "chat-json", "chat-stream",
                                  "chat-filter-json", "chat-filter-stream"])
def test_explicit_refusals_are_not_retried_as_empty_replies(tmp_path, kind):
    if kind == "responses":
        msg = say("")
        msg["content"] = [{"type": "refusal", "refusal": "Declined."}]
        srv = FakeResponses([[msg]])
        config = {"provider": "openai-responses"}
    elif kind == "responses-filter":
        srv = _Server(lambda handler, k, body: send_json(handler, 200, {
            "status": "incomplete", "incomplete_details": {"reason": "content_filter"},
            "output": [], "usage": {"input_tokens": 8191}}))
        config = {"provider": "openai-responses", "context_window": 8192, "max_turns": 5}
    else:
        finish = "content_filter" if "filter" in kind else "stop"
        delta = {} if "filter" in kind else {"refusal": "Declined."}

        def respond(handler, k, body):
            if kind.endswith("json"):
                send_json(handler, 200, {"choices": [{"finish_reason": finish,
                                                     "message": {"role": "assistant", "content": None, **delta}}]})
            else:
                _sse(handler, [(None, {"choices": [{"delta": delta, "finish_reason": finish}]}), (None, "[DONE]")])

        srv = _Server(respond)
        config = {"provider": "openai-chat"}
    try:
        h, agent = agent_for(tmp_path, srv, config)
        agent.start()
        status, summary = agent.submit("check this")
    finally:
        srv.close()
    assert len(srv.requests) == 1 and status == "stopped_refusal" and "declined" in summary
    assert meta(h)["status"] == "stopped_refusal"
    assert len(transcript(h)) == 1 and not agent.notes
