"""Thinking reaches the displays and the journal however a Responses or chat gateway spells it."""
from __future__ import annotations

import io
import json

import pytest

from fakes import load_runtime, make_session
from freehand.ui import JsonEvents

CREATED = {"type": "response.created", "response": {"id": "r"}}
COMPLETED = {"type": "response.completed", "response": {"output": []}}


def raw(kind, **fields):
    return {"type": f"response.reasoning_text.{kind}", **fields}


def summary(kind, **fields):
    return {"type": f"response.reasoning_summary_{kind}", **fields}


def item(**fields):
    return {"type": "reasoning", **fields}


def item_done(output_index=None, **fields):
    index = {} if output_index is None else {"output_index": output_index}
    return {"type": "response.output_item.done", "item": item(**fields), **index}


def sse(events):
    return io.BytesIO(b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events))


@pytest.fixture()
def seen():
    """The names of the stream events that reached the displays."""
    return []


@pytest.fixture()
def run(tmp_path, monkeypatch, seen):
    """Send one model call through the provider's parser: (`--json` thinking text, journaled thoughts, reply)."""
    mod = load_runtime(make_session(tmp_path, "https://example.invalid/v1", auth="none"))
    agent = mod.Agent(tmp_path / "session")
    agent.start()
    agent.log_to_stderr = False
    agent.journal("user", text="hi")
    agent.stream_listener = lambda kind, data: seen.append(kind)

    def call(parse):
        out = io.StringIO()
        agent.observer = JsonEvents(out)
        monkeypatch.setattr(agent.provider, "send", lambda *a: parse(mod._providers, agent))
        reply = agent.call_model()
        shown = [json.loads(line) for line in out.getvalue().splitlines()]
        records = [json.loads(line) for line in (agent.log_dir / "journal.jsonl").read_text("utf-8").splitlines()]
        return ("".join(e["delta"] for e in shown if e["type"] == "reasoning"),
                [r["text"] for r in records if r["kind"] == "reasoning"], reply["output"])
    return call


@pytest.fixture()
def responses(run):
    def call(*events):
        # A WebSocket chain passes several responses to one call, so each terminal event ends one parse.
        def parse(providers, agent):
            stream, out = sse(events), {}
            for _ in range(sum(e["type"] in ("response.completed", "response.incomplete") for e in events)):
                out = providers.read_stream(stream, agent._on_stream)
            return out
        return run(parse)[:2]
    return call


@pytest.fixture()
def chat(run):
    def call(*deltas):
        chunks = [{"choices": [{"delta": d}]} for d in deltas]
        chunks.append({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]})
        return run(lambda providers, agent: providers.Chat().read_stream(sse(chunks), agent))
    return call


def test_raw_reasoning_is_shown_and_journaled_once(responses):
    done = item_done(summary=[{"type": "summary_text", "text": "look around"}])
    final = {"type": "response.completed", "response": {"output": [done["item"]]}}
    assert responses(CREATED, raw("delta", delta="look "), raw("delta", delta="around"),
                     raw("done", text="look around"), done, final) == ("look around", ["look around"])


def test_raw_reasoning_without_a_done_event_is_journaled(responses):
    assert responses(CREATED, raw("delta", delta="a"), item_done(), COMPLETED) == ("a", ["a"])


@pytest.mark.parametrize("events,expected", [
    ([summary("text.delta", delta="short"), raw("delta", delta="long"), raw("done", text="long"),
      summary("text.done", text="short"), summary("part.done")], "short"),
    ([raw("delta", delta="long"), summary("text.delta", delta="short"), summary("text.done", text="short"),
      summary("part.done"), raw("done", text="long")], "long"),
])
def test_the_first_channel_wins_when_a_gateway_sends_both(responses, events, expected):
    assert responses(CREATED, *events, item_done(), COMPLETED) == (expected, [expected])


def test_a_chained_response_can_switch_channels(responses):
    assert responses(CREATED, summary("text.delta", delta="one"), summary("part.done"), item_done(), COMPLETED,
                     CREATED, raw("delta", delta="two"), raw("done", text="two"), item_done(), COMPLETED,
                     CREATED, item_done(summary=[{"text": "three"}]), COMPLETED,
                     ) == ("onetwothree", ["one", "two", "three"])


@pytest.mark.parametrize("events", [
    [raw("done", text="one"), raw("done", text="two")],
    [summary("text.done", text="one"), summary("part.done"), summary("text.done", text="two"), summary("part.done")],
])
def test_done_text_is_used_when_there_were_no_deltas(responses, events):
    assert responses(CREATED, *events, item_done(summary=[{"text": "one"}, {"text": "two"}]),
                     COMPLETED) == ("onetwo", ["one", "two"])


@pytest.mark.parametrize("fields", [
    {"summary": [{"type": "summary_text", "text": "one"}, {"type": "summary_text", "text": "two"}],
     "content": [{"type": "reasoning_text", "text": "raw"}]},
    {"summary": [], "content": [{"type": "reasoning_text", "text": "one"}, {"type": "reasoning_text", "text": "two"}]},
])
@pytest.mark.parametrize("last", ["response.completed", "response.incomplete"])
@pytest.mark.parametrize("with_item_done", [True, False])
def test_the_reasoning_item_is_used_when_nothing_streamed(responses, fields, last, with_item_done):
    events = [item_done(**fields)] if with_item_done else []
    assert responses(CREATED, *events, {"type": last, "response": {"output": [item(**fields)]}},
                     ) == ("onetwo", ["one", "two"])


def test_an_item_without_deltas_does_not_hide_a_later_one_that_streams(responses):
    assert responses(CREATED, item_done(summary=[{"text": "one"}]), raw("delta", delta="two"),
                     raw("done", text="two"), item_done(content=[{"text": "two"}]),
                     COMPLETED) == ("onetwo", ["one", "two"])


def test_a_replayed_item_is_shown_once(responses):
    done = item_done(output_index=0, summary=[{"text": "one"}])
    assert responses(CREATED, done, done, COMPLETED) == ("one", ["one"])


def test_an_item_that_only_arrives_finished_is_shown_after_one_that_streamed(responses):
    assert responses(CREATED, raw("delta", delta="one", output_index=0), raw("done", text="one", output_index=0),
                     item_done(output_index=0, content=[{"text": "one"}]),
                     item_done(output_index=2, content=[{"text": "two"}]), COMPLETED) == ("onetwo", ["one", "two"])


@pytest.mark.parametrize("events", [
    [raw("delta", delta="one", item_id="rs_1"), raw("done", text="one", item_id="rs_1"),
     raw("done", text="two", item_id="rs_2")],
    [raw("delta", delta="one", output_index=0, content_index=0), raw("done", text="two", output_index=0,
                                                                   content_index=1)],
    [summary("text.delta", delta="one", summary_index=0), summary("text.done", text="one", summary_index=0),
     summary("part.done", summary_index=0), summary("part.added", summary_index=1),
     summary("text.done", text="two", summary_index=1), summary("part.done", summary_index=1)],
    [summary("text.delta", delta="one"), summary("text.done", text="one"), summary("text.done", text="two")],
])
def test_a_part_that_only_arrives_finished_is_shown_after_one_that_streamed(responses, events):
    assert responses(CREATED, *events, item_done(), COMPLETED) == ("onetwo", ["one", "two"])


def test_interleaved_parts_do_not_repeat_their_done_text(responses):
    parts = [{"output_index": 0, "content_index": i} for i in (0, 1)]
    shown, _ = responses(CREATED, raw("delta", delta="one", **parts[0]), raw("delta", delta="two", **parts[1]),
                         raw("done", text="one", **parts[0]), raw("done", text="two", **parts[1]),
                         item_done(output_index=0, content=[{"text": "one"}, {"text": "two"}]), COMPLETED)
    assert shown == "onetwo"


@pytest.mark.parametrize("first,replay", [({"output_index": 0}, {}), ({}, {"output_index": 0})])
@pytest.mark.parametrize("streamed", [True, False])
def test_a_replay_that_changes_whether_it_has_an_index_is_shown_once(responses, first, replay, streamed):
    events = [raw("delta", delta="one", **first), raw("done", text="one", **first)] if streamed else []
    fields = {"content": [{"text": "one"}]}
    assert responses(CREATED, *events, item_done(**first, **fields), item_done(**replay, **fields),
                     COMPLETED) == ("one", ["one"])


@pytest.mark.parametrize("last", ["response.completed", "response.incomplete"])
def test_a_chained_response_without_a_created_event_starts_over(responses, last):
    assert responses(CREATED, item_done(output_index=0, summary=[{"text": "one"}]),
                     {"type": last, "response": {"output": []}},
                     item_done(output_index=0, summary=[{"text": "two"}]), COMPLETED) == ("onetwo", ["one", "two"])


@pytest.mark.parametrize("with_index", [True, False])
def test_the_final_output_adds_only_the_items_not_shown_yet(responses, with_index):
    index = {"output_index": 0} if with_index else {}
    one, two = item(summary=[{"text": "one"}]), item(summary=[{"text": "two"}])
    assert responses(CREATED, item_done(**index, summary=one["summary"]),
                     {"type": "response.completed", "response": {"output": [one, two]}}) == ("onetwo", ["one", "two"])


@pytest.mark.parametrize("index", [[], {}, [0]])
def test_an_unusable_output_index_without_an_item_is_ignored(responses, index):
    assert responses(CREATED, {"type": "response.output_item.done", "output_index": index}, raw("delta", delta="a"),
                     COMPLETED) == ("a", ["a"])


def test_a_final_response_of_the_wrong_type_fails_as_it_does_without_a_listener(run):
    def parse(providers, agent):
        events = [CREATED, {"type": "response.completed", "response": "nope"}]
        with pytest.raises(ValueError) as plain:
            providers.read_stream(sse(events))
        with pytest.raises(type(plain.value)):
            providers.read_stream(sse(events), agent._on_stream)
        return {"output": []}
    run(parse)


@pytest.mark.parametrize("text", [{"a": 1}, ["a"], 5])
def test_reasoning_text_of_the_wrong_type_is_ignored(responses, text):
    assert responses(CREATED, raw("delta", delta=text), raw("done", text=text), summary("text.delta", delta="ok"),
                     COMPLETED) == ("ok", ["ok"])


@pytest.mark.parametrize("events", [
    [summary("part.added"), raw("delta", delta="one"), raw("done", text="one")],
    [summary("part.added"), summary("part.added"), summary("text.delta", delta="one"), summary("part.done")],
])
def test_a_part_is_started_once(responses, seen, events):
    assert responses(CREATED, *events, item_done(), COMPLETED) == ("one", ["one"])
    assert seen.count("response.reasoning_summary_part.added") == 1
    assert seen.count("response.reasoning_summary_part.done") == 1


def test_encrypted_reasoning_shows_nothing(responses):
    assert responses(CREATED, item_done(summary=[], encrypted_content="enc"), COMPLETED) == ("", [])


def test_chat_stream_reads_reasoning_text(chat):
    shown, journal, reply = chat({"reasoning_text": "look "}, {"reasoning_text": "around"})
    assert (shown, journal, reply["reasoning_content"]) == ("look around", ["look around"], "look around")


def test_chat_stream_shows_reasoning_details(chat):
    details = [{"index": 0, "type": "reasoning.text", "text": "look "},
               {"index": 0, "type": "reasoning.text", "text": "around", "signature": "sig"},
               {"index": 1, "type": "reasoning.summary", "summary": "!"},
               {"index": 2, "type": "reasoning.encrypted", "data": "enc"}]
    shown, journal, reply = chat(*({"reasoning_details": [d]} for d in details))
    assert (shown, journal) == ("look around!", ["look around!"])
    assert "reasoning_content" not in reply and [d["type"] for d in reply["reasoning_details"]] == [
        "reasoning.text", "reasoning.summary", "reasoning.encrypted"]


@pytest.mark.parametrize("deltas", [
    [{"reasoning": "a", "reasoning_details": [{"index": 0, "type": "reasoning.text", "text": "a"}]}],
    [{"reasoning": "a"}, {"reasoning_details": [{"index": 0, "type": "reasoning.text", "text": "a"}]}],
    [{"reasoning_details": [{"index": 0, "type": "reasoning.text", "text": "a"}]}, {"reasoning": "a"}],
])
def test_chat_stream_does_not_double_text_sent_in_both_fields(chat, deltas):
    shown, journal, reply = chat(*deltas)
    assert (shown, journal, reply["reasoning_content"]) == ("a", ["a"], "a")


@pytest.mark.parametrize("field", ["reasoning", "reasoning_content", "reasoning_text"])
def test_chat_stream_shows_plain_reasoning_that_follows_other_details(chat, field):
    details = {"reasoning_details": [{"index": 0, "type": "reasoning.summary", "summary": "short"}]}
    shown, journal, reply = chat(details, {field: "long "}, {field: "raw"})
    assert (shown, journal) == ("shortlong raw", ["short", "long raw"])
    assert reply["reasoning_content"] == "long raw"


def test_chat_stream_does_not_double_plain_text_that_lags_behind_details(chat):
    def details(text):
        return {"reasoning_details": [{"index": 0, "type": "reasoning.text", "text": text}]}
    shown, journal, reply = chat(details("a"), {"reasoning": "a"}, details("b"), {"reasoning": "bc"}, details("c"))
    assert (shown, journal, reply["reasoning_content"]) == ("abc", ["abc"], "abc")


def test_chat_stream_skips_reasoning_that_is_not_text(chat):
    shown, journal, reply = chat({"reasoning_text": {"a": 1}}, {"reasoning_content": 5})
    assert (shown, journal) == ("", []) and "reasoning_content" not in reply


@pytest.mark.parametrize("value,kept", [("thought", "thought"), ({"a": 1}, None)])
def test_chat_json_reply_keeps_reasoning_text(value, kept):
    from freehand.runtime import providers
    reply = {"choices": [{"message": {"content": "ok", "reasoning_text": value}, "finish_reason": "stop"}]}
    assert providers.Chat().from_json(reply)["output"].get("reasoning_content") == kept
