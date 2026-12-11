"""What a context edit did, read back from the call trace: which items stayed, went, came or were rewritten, the
text of each change, and what the model said before it."""
from __future__ import annotations

import json
import shlex

from fakes import FakeResponses, call, say
from freehand import contextlog, session
from freehand.runtime import calltrace
from freehand.runtime.agent import Agent

SAID = "The listing is no longer needed; I will trim it from my context."


def trim(path, marker, note):
    """A command the model runs to cut one command output in its transcript down to *note*."""
    code = "\n".join([
        "import json, sys",
        "p = sys.argv[1]; t = json.load(open(p))",
        "for i in t['items']:",
        f"    if i.get('type') == 'function_call_output' and {marker!r} in str(i.get('output')):",
        f"        i['output'] = {note!r}",
        "json.dump(t, open(p, 'w'))",
    ])
    return f"python3 - {shlex.quote(str(path))} <<'PY'\n{code}\nPY"


def edited_session(tmp_path, edits=1):
    """A session in which the model listed 200 lines, then trimmed them from its context (twice with edits=2)."""
    at = {}
    cut = lambda k, marker, note: call("bash", k, command=trim(at["d"] / "transcript.json", marker, note))  # noqa: E731
    script = [[call("bash", 1, command="for i in $(seq 1 200); do echo line $i; done")],
              lambda body: [say(SAID), cut(2, "line 150", "[listing trimmed]")]]
    if edits > 1:
        script += [[call("bash", 3, command="for i in $(seq 1 90); do echo row $i; done")],
                   lambda body: [cut(4, "row 50", "[rows trimmed]")]]
    srv = FakeResponses(script + [[say("done")]])
    try:
        session.save_setting("api_base", srv.url)
        at["d"] = d = session.create(tmp_path, interactive=True)
        a = Agent(d)
        a.start()
        a.submit("list things")
    finally:
        srv.close()
    return d


def test_an_edit_is_read_back_as_the_item_it_rewrote_and_what_the_model_said(tmp_path):
    d = edited_session(tmp_path)
    (e,) = contextlog.history(d)
    assert (e["n"], e["who"], e["when"]) == (1, "model", "mid-turn")
    assert (e["changed"], e["removed"], e["added"]) == (1, 0, 0) and e["kept"] >= 3
    assert e["tokens_before"] and e["tokens_after"] < e["tokens_before"]            # as the conversation said it
    found = contextlog.detail(d, 1)
    assert found["said"] == SAID and found["edits"] == 1
    (command,) = found["commands"]
    assert command.startswith("$ python3 - ") and "transcript.json" in command
    (item,) = [i for i in found["items"] if i["op"] != "kept"]
    assert item["op"] == "changed" and item["kind"] == "result" and item["tokens"] < item["tokens_before"]
    assert item["folded"] and ["+", "[listing trimmed]"] in item["lines"] and ["-", "line 1"] in item["lines"]
    (cut,) = [text for sign, text in item["lines"] if sign == "…"]
    assert cut.endswith("more removed lines") and ["-", "line 150"] not in item["lines"]
    whole = [i for i in contextlog.detail(d, 1, full=True)["items"] if i["op"] != "kept"][0]
    assert not whole["folded"] and sum(1 for sign, _ in whole["lines"] if sign == "-") >= 200
    assert contextlog.detail(d, 2) is None and contextlog.detail(d, 0) is None
    assert not list(d.rglob("blobs.jsonl"))                                          # read from outside the session


def test_a_trace_without_the_list_before_an_edit_still_places_what_was_removed(tmp_path):
    d = edited_session(tmp_path)
    now = [i["op"] for i in contextlog.detail(d, 1)["items"]]
    requests = calltrace.trace_dir(d) / "requests.jsonl"
    old = []
    for line in requests.read_text(encoding="utf-8").splitlines():                   # as Freehand wrote it before
        rec = json.loads(line)
        rec.pop("before", None) if rec.get("kind") == "edit" else None
        old.append(json.dumps(rec))
    requests.write_text("\n".join(old) + "\n", encoding="utf-8")
    assert [i["op"] for i in contextlog.detail(d, 1)["items"]] == now and now.count("changed") == 1


def claude_session(tmp_path):
    d = tmp_path / "sessions" / "s1"
    (d / "log").mkdir(parents=True)
    return d, calltrace.Trace(calltrace.trace_dir(d))


def test_claude_items_are_paired_by_tool_call_and_images_are_never_sent(tmp_path):
    d, trace = claude_session(tmp_path)
    picture = "QUJD" * 5000
    use = lambda k, command: {"role": "assistant", "content": [                                      # noqa: E731
        {"type": "tool_use", "id": k, "name": "bash", "input": {"command": command}}]}
    result = lambda k, content: {"role": "user", "content": [                                        # noqa: E731
        {"type": "tool_result", "tool_use_id": k, "content": content}]}
    image = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": picture}}
    old = [{"role": "user", "content": "hi"}, use("t1", "ls"), result("t1", "a\nb\nc"), use("t2", "screenshot"),
           result("t2", [image]), {"role": "assistant", "content": [{"type": "text", "text": "A dialog is open."}]}]
    new = old[:2] + [result("t1", "a\n[cut]"), {"role": "user", "content": "[note] the screenshot showed a dialog"}]
    n = trace.request({"model": "m", "messages": old}, "messages", 3)
    trace.response(n, True, output=[                       # Claude's reply is recorded as its blocks
        {"type": "thinking", "thinking": "The screenshot is stale.", "signature": "sig"},
        {"type": "text", "text": "Dropping the old screenshot."},
        {"type": "tool_use", "id": "t8", "name": "bash", "input": {"command": "git status"}},
        {"type": "tool_use", "id": "t9", "name": "bash", "input": {"command": "python3 cut.py transcript.json"}}])
    trace.edit(3, "mid-turn", old, new)
    trace.edit(4, "between turns", new, new[:1])
    trace.edit(5, "compaction", new[:1], [{"role": "user", "content": "summary"}])
    assert [e["who"] for e in contextlog.history(d)] == ["model", "you", "compaction"]
    found = contextlog.detail(d, 1)
    assert [(i["op"], i["kind"]) for i in found["items"]] == [
        ("kept", "user"), ("kept", "call"), ("changed", "result"), ("removed", "call"), ("removed", "result"),
        ("removed", "assistant"), ("added", "user")]
    assert found["items"][2]["lines"] == [[" ", "a"], ["-", "b"], ["-", "c"], ["+", "[cut]"]]
    assert found["items"][3]["lines"] == [["-", "$ screenshot"]]
    assert found["items"][4]["lines"] == [["-", "[image · 14 KB]"]] and found["items"][4]["images"] == 1
    assert picture not in json.dumps(found) and "sig" not in json.dumps(found)
    assert (found["said"], found["thought"]) == ("Dropping the old screenshot.", "The screenshot is stale.")
    assert found["commands"] == ["$ python3 cut.py transcript.json"]              # the one that names the transcript
    yours = contextlog.detail(d, 2)
    assert "said" not in yours and [i["op"] for i in yours["items"]] == ["kept"] + ["removed"] * 3
    assert yours["tokens_before"] is None and yours["items"][1]["tokens"] > 0       # no journal: sized by characters


def test_the_same_words_with_another_field_changed_show_the_field(tmp_path):
    old = {"type": "function_call_output", "call_id": "c1", "output": "ok", "status": "completed"}
    assert contextlog.text_diff(old, {**old, "status": "incomplete"}) == [
        [" ", ' "call_id": "c1",'], [" ", ' "output": "ok",'], ["-", ' "status": "completed"'],
        ["+", ' "status": "incomplete"'], [" ", "}"]]
    long = contextlog.text_diff({"role": "user", "content": "x" * 5000}, {"role": "user", "content": "y"})
    assert long[0][1].endswith("… +4,400 characters") and long[1] == ["+", "y"]


def test_chat_completions_items_are_paired_by_tool_call_too(tmp_path):
    d, trace = claude_session(tmp_path)
    ask = {"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": '{"command": "ls"}'}}]}
    old = [{"role": "user", "content": "hi"}, ask, {"role": "tool", "tool_call_id": "c1", "content": "a\nb\nc"}]
    new = old[:2] + [{"role": "tool", "tool_call_id": "c1", "content": "[cut]"}]
    n = trace.request({"model": "m", "messages": old}, "messages", 1)
    cut = {"name": "bash", "arguments": '{"command": "edit transcript.json"}'}
    trace.response(n, True, output=[{"role": "assistant", "content": "Cutting the listing.", "tool_calls": [
        {"id": "c2", "type": "function", "function": cut}]}])
    trace.edit(1, "mid-turn", old, new)
    found = contextlog.detail(d, 1)
    assert [(i["op"], i["kind"]) for i in found["items"]] == [("kept", "user"), ("kept", "call"), ("changed", "result")]
    assert found["items"][2]["lines"] == [["-", "a"], ["-", "b"], ["-", "c"], ["+", "[cut]"]]
    assert (found["said"], found["commands"]) == ("Cutting the listing.", ["$ edit transcript.json"])
