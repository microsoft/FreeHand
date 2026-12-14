"""A bad transcript edit must not reach the trace, the saved context or the next request."""
from __future__ import annotations

import json

import pytest

from fakes import FakeResponses, call, developer_texts, make_session, say
from freehand.runtime import agent, providers as p, transcript


CALL = call("bash", 1, command="echo first")
RESULT = p.Responses().tool_result(CALL["call_id"], "first")
CHAT_CALL, CHAT_RESULT = p.responses_to_chat([CALL, RESULT])
USE, ANSWER = p.to_anthropic([CALL, RESULT])


@pytest.mark.parametrize("provider", [p.RESPONSES, p.CHAT, p.ANTHROPIC])
def test_edits_must_keep_matching_tool_calls_and_results(provider):
    items = [call("bash", 1, command="first"), call("bash", 2, command="second"),
             {"type": "function_call_output", "call_id": "call_bash_2", "output": "b"},
             {"type": "function_call_output", "call_id": "call_bash_1", "output": "a"}]

    def validate(*indices):
        native = p.convert([items[i] for i in indices], p.RESPONSES, provider)
        transcript.validate(native, provider)

    validate(0, 1, 2, 3)
    validate(1, 2)
    with pytest.raises(ValueError, match="no matching earlier call"):
        validate(1, 2, 3)
    with pytest.raises(ValueError, match="no matching earlier call"):
        validate(3, 0)
    with pytest.raises(ValueError, match="no matching earlier call"):
        validate(0, 3, 3)
    with pytest.raises(ValueError, match="has no result"):
        validate(0, 1, 2)
    with pytest.raises(ValueError, match="duplicate tool call"):
        validate(0, 0, 3)


def saved_agent(tmp_path, provider, url="http://127.0.0.1:1"):
    h = make_session(tmp_path, url, provider=provider)
    a = agent.Agent(h)
    a.start()
    a.items = [a.provider.user([{"type": "input_text", "text": "keep me"}])]
    a.save_transcript()
    a.save_meta()
    return a


@pytest.mark.parametrize("provider,items", [
    (p.RESPONSES, [{}]),
    (p.RESPONSES, [{"type": "image", "source": "broken"}]),
    (p.RESPONSES, [{"role": "user", "content": [CALL, RESULT]}]),
    (p.RESPONSES, [{"role": "user", "content": [{"type": "input_image", "image_url": {}}]}]),
    (p.RESPONSES, [{"type": "reasoning", "content": USE["content"]}, RESULT]),
    (p.RESPONSES, [{"type": "message", "content": "missing role"}]),
    (p.RESPONSES, [{"role": "user", "content": [{}]}]),
    (p.RESPONSES, [{"role": "user", "content": [{"type": "input_text", "text": 1}]}]),
    (p.RESPONSES, [dict(CALL, name=""), RESULT]),
    (p.RESPONSES, [dict(CALL, arguments={}), RESULT]),
    (p.RESPONSES, [CALL, {"type": "function_call_output", "call_id": CALL["call_id"]}]),
    (p.RESPONSES, [CHAT_CALL, RESULT]),
    (p.RESPONSES, [dict(CALL, content=USE["content"]), RESULT, RESULT]),
    (p.RESPONSES, [USE, ANSWER]),
    (p.CHAT, [CALL, CHAT_RESULT]),
    (p.CHAT, [CHAT_CALL, {"role": "user", "content": "summary"}, CHAT_RESULT]),
    (p.CHAT, [dict(CHAT_CALL, role="user"), CHAT_RESULT]),
    (p.CHAT, [dict(CHAT_CALL, tool_calls=[None]), CHAT_RESULT]),
    (p.CHAT, [CHAT_CALL, dict(CHAT_RESULT, content=None)]),
    (p.COPILOT, [CHAT_CALL, {"role": "user", "content": "summary"}, CHAT_RESULT]),
    (p.ANTHROPIC, [USE, dict(ANSWER, role="assistant")]),
    (p.ANTHROPIC, [USE, {"role": "user", "content": "summary"}, ANSWER]),
    (p.ANTHROPIC, [USE, dict(ANSWER, content=[{"type": "text", "text": "late"}, *ANSWER["content"]])]),
    (p.ANTHROPIC, [{"role": "user", "content": [{"type": "image", "source": "broken"}]}]),
])
def test_invalid_edit_is_rejected_before_adoption(tmp_path, monkeypatch, provider, items):
    a = saved_agent(tmp_path, provider)
    previous = list(a.items)
    monkeypatch.setattr(a.trace, "edit", lambda *args: pytest.fail("invalid edit was traced"))
    (a.h / "transcript.json").write_text(json.dumps({"items": items}))
    a.load_transcript_if_edited(when="mid-turn")
    assert a.items == previous and not a.edited_pending and not a.meta["transcript_edits"]
    assert "could not be loaded" in a.notes[-1] and "items[" in a.notes[-1]


@pytest.mark.parametrize("bad", [
    '{"role":"user","content":"first","content":"second"}',
    r'{"role":"user","content":"\ud83d"}',
    '{"role":"user","content":"test","extra":NaN}',
    '{"role":"user","content":"test","extra":Infinity}',
    '{"role":"user","content":"test","extra":1e999}',
])
@pytest.mark.parametrize("resume", [False, True])
def test_unserializable_or_ambiguous_edit_never_reaches_request(tmp_path, bad, resume):
    srv = FakeResponses([[say("done")]])
    try:
        a = saved_agent(tmp_path, p.RESPONSES, srv.url)
        (a.h / "transcript.json").write_text('{"items":[' + bad + ']}')
        if resume:
            a = agent.Agent(a.h)
            a.start()
        assert a.submit("continue") == ("replied", "done")
    finally:
        srv.close()
    assert len(srv.requests) == 1
    sent = srv.requests[0]["input"]
    assert sent[0]["content"][0]["text"] == "keep me"
    assert any("could not be loaded" in t for t in developer_texts(sent))


@pytest.mark.parametrize("provider", [p.RESPONSES, p.CHAT, p.COPILOT, p.ANTHROPIC])
def test_summary_and_parallel_results_survive_edit_and_restart(tmp_path, provider):
    a = saved_agent(tmp_path, provider)
    second = call("bash", 2, command="echo second")
    output = p.Responses().tool_result(second["call_id"], "second")
    items = p.convert([say("summary"), CALL, second, output, RESULT], p.RESPONSES, provider)
    (a.h / "transcript.json").write_text(json.dumps(items))
    a.load_transcript_if_edited()
    assert a.items == items and a.edited_pending
    a.save_transcript()
    a.save_meta()
    resumed = agent.Agent(a.h)
    resumed.start()
    assert resumed.items == items and resumed.edited_pending


def test_parallel_results_cannot_be_split_by_text():
    other = call("bash", 2, command="echo second")
    result = p.Responses().tool_result(other["call_id"], "second")
    calls, first, second = p.to_anthropic([CALL, other, RESULT, result])
    note = {"type": "text", "text": "summary"}
    first["content"].append(note)
    with pytest.raises(ValueError, match="parallel"):
        transcript.validate([calls, first, second], p.ANTHROPIC)
    transcript.validate([calls, dict(first, content=[*ANSWER["content"], *second["content"], note])], p.ANTHROPIC)


def test_invalid_backup_cannot_replace_a_pending_edit(tmp_path, monkeypatch):
    a = saved_agent(tmp_path, p.RESPONSES)
    (a.h / "transcript.json").write_text(json.dumps([say("summary")]))
    backup = a.state_dir / "transcript.last_good.json"
    backup.write_text(json.dumps({"items": [RESULT]}))
    requests = []

    def reject():
        requests.append(list(a.items))
        if len(requests) > 1:
            pytest.fail("attempted to send a damaged backup")
        raise agent.ModelError(400, "invalid history")

    monkeypatch.setattr(a, "call_model", reject)
    status, error = a.run_turn()
    assert status == "error" and "Cannot restore" in error and "items[0]" in error
    assert len(requests) == 1 and a.items == requests[0]
    assert json.loads(backup.read_text()) == {"items": [RESULT]}


def test_responses_accepts_reasoning_and_prior_tool_error():
    items = [dict(CALL, arguments="{"), {"type": "reasoning", "encrypted_content": "opaque"},
             dict(RESULT, output="arguments are not valid JSON")]
    transcript.validate(items, p.RESPONSES)
