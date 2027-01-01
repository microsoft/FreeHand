"""Going back to before a message that a context edit took out of the transcript."""
import copy
import io
import json
import sys

import pytest
from rich.console import Console

from fake_providers import FakeAnthropic, FakeChat, text, tool_use
from fakes import FakeResponses, call, say
from freehand import rewinds, session, ui
from freehand.control import Controller
from freehand.runtime import calltrace, compaction

COMMAND = f'"{sys.executable}" edit.py'.replace("\\", "/")
FORMATS = {
    "openai-responses": (FakeResponses, lambda t: [say(t)], lambda: [call("bash", 1, command=COMMAND)]),
    "anthropic": (FakeAnthropic, lambda t: [text(t)], lambda: [tool_use("bash", 1, command=COMMAND)]),
    "openai-chat": (FakeChat, lambda t: {"content": t}, lambda: {"tool_calls": [("bash", {"command": COMMAND})]}),
}
SENT = ["build it on port 8443, then run the tests", "continue", "add a header", "continue", "continue",
        "run the tests"]
IS_TEXT = ("lambda i, t: i.get('role') == 'user' and "
           "t == (c if isinstance(c := i['content'], str) else c[-1].get('text'))")
EDITS = {
    "nothing": "",
    "the message": "items = [i for i in items if not is_text(i, 'add a header')]",
    "one of several identical": "items.remove(next(i for i in items if is_text(i, 'continue')))",
    "everything": "items = [{'role': 'user', 'content': [{'type': KIND, 'text': SUMMARY}]}] + items[-TAIL:]",
}
SUMMARY = compaction.PREFIX + "; ".join(SENT) + compaction.SUFFIX


@pytest.fixture
def servers(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    started = []
    yield started
    for srv in started:
        srv.close()


def talk(tmp_path, servers, edit, provider="openai-responses", more=()):
    """A conversation whose last turn edits the transcript, and the transcript as it was before each message."""
    server, reply, run = FORMATS[provider]
    srv = server([*(reply(f"reply {n}") for n in range(len(SENT) - 1)), run(), reply("All pass."),
                  *(reply(t) for t in more)])
    servers.append(srv)
    for key, value in (("api_base", srv.url), ("provider", provider), ("session_titles", "off"),
                       ("api_key_env", "ANTHROPIC_API_KEY" if provider == "anthropic" else "OPENAI_API_KEY"),
                       ("model", {"anthropic": "claude-opus-4-8"}.get(provider, "gpt-5.5"))):
        session.save_setting(key, value)
    c = Controller(session.create(tmp_path, interactive=True), tmp_path)
    kind = "input_text" if provider == "openai-responses" else "text"
    (tmp_path / "edit.py").write_text(
        f"import json\npath = {str(c.dir / 'transcript.json')!r}\nKIND, SUMMARY = {kind!r}, {SUMMARY!r}\n"
        f"TAIL = {2 if provider == 'openai-responses' else 1}\nis_text = {IS_TEXT}\n"
        "items = json.load(open(path, encoding='utf-8'))['items']\n"
        f"{edit}\njson.dump({{'items': items}}, open(path, 'w', encoding='utf-8'))\n", encoding="utf-8")
    before = []
    for message in SENT:
        before.append(copy.deepcopy(c.agent.items))
        say_to(c, message)
    return c, srv, before


def say_to(c, message):
    c.send(message)
    c.worker.join(30)
    assert c.agent.meta["status"] == "idle", c.agent.meta


def forget_saved(c):
    """As a session from before contexts were saved has it: only the requests."""
    path = calltrace.trace_dir(c.dir) / "requests.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    path.write_text("".join(line for line in lines if rewinds.KIND not in line), encoding="utf-8")


def users(items):
    return [ui.export.user_text(t) for t in map(ui.user_item_text, items) if t and not t.startswith("[harness]")]


@pytest.mark.parametrize("old", [False, True], ids=["saved", "from a request"])
@pytest.mark.parametrize("provider, edit, n", [
    ("openai-responses", "the message", 2), ("openai-responses", "one of several identical", 3),
    ("openai-responses", "everything", 0), ("openai-responses", "everything", 5),
    ("anthropic", "everything", 5), ("openai-chat", "everything", 5)])
def test_a_rewind_restores_the_context_from_before_a_removed_message(tmp_path, servers, provider, old, edit, n):
    c, srv, before = talk(tmp_path, servers, EDITS[edit], provider, more=["Port 8443."])
    assert c.agent.meta["transcript_edits"] == 1
    if old:
        forget_saved(c)
    done = c.rewind(n, "conversation")
    assert done["text"] == SENT[n] and not done["warning"]
    assert c.agent.items == before[n] == json.loads((c.dir / "transcript.json").read_text(encoding="utf-8"))["items"]
    assert [e["text"] for e in c.asked()] == SENT[:n]
    say_to(c, "which port?")                          # what was restored can be sent, and is what the model gets
    assert users(c.agent.items) == [*SENT[:n], "which port?"]
    c.rewind(n, "conversation")
    assert c.agent.items == before[n]


def a_millisecond_apart(c):
    """The same events in the same order, as close together as their times can tell them apart."""
    paths = [c.dir / "log" / "journal.jsonl", calltrace.trace_dir(c.dir) / "requests.jsonl"]
    files = [[json.loads(line) for line in p.read_text(encoding="utf-8").splitlines()] for p in paths]
    times = sorted({e["ts"] for events in files for e in events})
    for path, events in zip(paths, files):
        lines = [json.dumps({**e, "ts": round(times[0] + times.index(e["ts"]) / 1000, 3)}) + "\n" for e in events]
        path.write_text("".join(lines), encoding="utf-8")


@pytest.mark.parametrize("branch", [False, True])
def test_the_request_of_the_message_before_is_not_taken_for_its_own(tmp_path, servers, branch):
    c, _, before = talk(tmp_path, servers, EDITS["one of several identical"])
    forget_saved(c)
    a_millisecond_apart(c)
    if branch:
        c = Controller(session.fork(c.dir), tmp_path)
    c.rewind(3, "conversation")                       # "continue", which an earlier message said too
    assert c.agent.items == before[3]


@pytest.mark.parametrize("edit", ["nothing", "the message"])
def test_edits_stay_while_the_message_is_in_the_transcript(tmp_path, servers, edit):
    c, _, before = talk(tmp_path, servers, EDITS[edit])
    c.rewind(5, "conversation")
    assert users(c.agent.items) == [t for t in SENT[:5] if edit == "nothing" or t != "add a header"]


def test_an_earlier_edit_is_part_of_the_context_gone_back_to(tmp_path, servers):
    c, srv, _ = talk(tmp_path, servers, EDITS["the message"], more=["one", "two"])
    say_to(c, "commit")
    trimmed = copy.deepcopy(c.agent.items)
    say_to(c, "push")
    c.agent.trace.edit(99, "mid-turn", c.agent.items, c.agent.items[:3])
    c.agent.items = c.agent.items[:3]                 # a second edit, which took "push" out
    c.agent.save_transcript()
    c.rewind(7, "conversation")
    assert c.agent.items == trimmed and "add a header" not in users(trimmed)


@pytest.mark.parametrize("old", [False, True])
@pytest.mark.parametrize("replacement", [None, "[removed]"])
def test_what_the_person_took_out_by_hand_does_not_come_back(tmp_path, servers, old, replacement):
    c, _, before = talk(tmp_path, servers, EDITS["the message"])
    if old:
        forget_saved(c)
    items = json.loads((c.dir / "transcript.json").read_text(encoding="utf-8"))["items"]
    at = next(i for i, item in enumerate(items) if "reply 0" in json.dumps(item))
    edited = copy.deepcopy(items[at])
    edited["content"][0]["text"] = replacement
    items[at:at + 1] = [edited] if replacement else []
    (c.dir / "transcript.json").write_text(json.dumps({"items": items}), encoding="utf-8")
    c.agent.load_transcript_if_edited(when="between turns")
    c.agent.save_transcript()
    c.rewind(2, "conversation")
    expected = [edited if "reply 0" in json.dumps(i) else i for i in before[2]
                if replacement or "reply 0" not in json.dumps(i)]
    assert c.agent.items == expected


def test_an_edit_made_by_hand_before_sending_is_part_of_the_context(tmp_path, servers):
    c, _, _ = talk(tmp_path, servers, "", more=["ok"])
    kept = c.agent.items[:4]
    (c.dir / "transcript.json").write_text(json.dumps({"items": kept}), encoding="utf-8")
    say_to(c, "commit")
    c.agent.items = c.agent.items[:2]
    c.agent.save_transcript()
    c.rewind(6, "conversation")
    assert c.agent.items == kept


def test_the_restored_context_follows_a_switch_to_another_api(tmp_path, servers):
    c, _, before = talk(tmp_path, servers, EDITS["the message"])
    c.agent.switch_api("claude-opus-4-8", "anthropic")
    c.rewind(2, "conversation")
    assert users(c.agent.items) == SENT[:2]
    assert c.agent.items and not any(i.get("type") == "message" for i in c.agent.items)


@pytest.mark.parametrize("old", [False, True], ids=["saved", "from a request"])
@pytest.mark.parametrize("branch", ["a reply", "the end"])
def test_a_branch_has_the_context_and_can_go_back_itself(tmp_path, servers, branch, old):
    c, _, before = talk(tmp_path, servers, EDITS["everything"])
    if old:
        forget_saved(c)
    original = copy.deepcopy(c.agent.items)
    d = c.branch(2) if branch == "a reply" else session.fork(c.dir)
    b = Controller(d, tmp_path)
    assert b.agent.items == (before[3] if branch == "a reply" else original)
    b.agent.items = []                                # an edit in the branch
    b.agent.save_transcript()
    d = session.fork(d)                               # a branch of the branch
    b = Controller(d, tmp_path)
    assert not b.rewind(1, "conversation")["warning"]
    assert b.agent.items == before[1] and c.agent.items == original


def test_what_was_taken_out_by_hand_does_not_come_back_in_a_branch_of_an_old_session(tmp_path, servers):
    c, _, before = talk(tmp_path, servers, EDITS["the message"])
    forget_saved(c)
    items = [i for i in c.agent.items if "reply 0" not in json.dumps(i)]
    (c.dir / "transcript.json").write_text(json.dumps({"items": items}), encoding="utf-8")
    c.agent.load_transcript_if_edited(when="between turns")
    c.agent.save_transcript()
    b = Controller(session.fork(c.dir), tmp_path)
    assert not b.rewind(2, "conversation")["warning"]
    assert b.agent.items == [i for i in before[2] if "reply 0" not in json.dumps(i)]


def test_a_rewind_goes_back_past_an_automatic_summary(tmp_path, servers):
    c, _, before = talk(tmp_path, servers, "", more=["a summary"])
    c.agent.cfg["compaction"] = {"enabled": True, "threshold_tokens": 1, "keep_recent_tokens": 1}
    assert c.agent.compact_context(force=True)
    assert any(t.startswith(compaction.PREFIX) for t in users(c.agent.items))
    c.rewind(2, "conversation")
    assert c.agent.items == before[2]


def test_the_terminal_and_a_headless_run_save_the_context_too(tmp_path, servers, monkeypatch):
    srv = FakeResponses([[say("one")], [say("two")], [say("three")]])
    servers.append(srv)
    session.save_setting("api_base", srv.url)
    h = session.create(tmp_path, interactive=False)
    (h / "task.md").write_text("first", encoding="utf-8")
    quiet = Console(file=io.StringIO())
    assert ui.run_headless(h, console=quiet)[0] == 0
    before = [[], json.loads((h / "transcript.json").read_text(encoding="utf-8"))["items"]]
    assert ui.run_headless(h, console=quiet, message="second")[0] == 0
    app = ui.Interactive(h, tmp_path, console=quiet)
    before.append(copy.deepcopy(app.agent.items))
    assert app.send("third")
    events = rewinds.Saved(h)
    assert [e["kind"] for e in events.events].count(rewinds.KIND) == 3
    for n in (2, 1, 0):
        app.agent.items = []
        picks = iter([n, 0])
        monkeypatch.setattr(app, "select", lambda *args, **kwargs: next(picks))
        app.rewind()
        assert app.agent.items == before[n] and app.prefill == ["first", "second", "third"][n]


def test_a_damaged_or_missing_trace_still_rewinds(tmp_path, servers):
    c, _, _ = talk(tmp_path, servers, EDITS["the message"])
    (calltrace.trace_dir(c.dir) / "blobs.jsonl").write_text("{\n", encoding="utf-8")
    assert c.rewind(2, "conversation")["warning"] == ui.NOT_EXACT
    assert users(c.agent.items) == SENT[:2]
