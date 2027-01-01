"""Rewinding and branching after a context edit moved the messages in the transcript."""
import io
import json
import sys

import pytest
from rich.console import Console

from fakes import FakeResponses, call, say
from freehand import session, ui
from freehand.control import Controller
from freehand.runtime import compaction


def user(text):
    return {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}


def texts(items):
    return [ui.user_item_text(i) for i in items if i.get("role") == "user"]


def edited(tmp_path, sent, kept):
    """A session in which *sent* was sent (a text in a tuple: delivered mid-turn) and an edit left the items *kept*."""
    d = session.create(tmp_path, interactive=True)
    c = Controller(d, tmp_path)
    for text in sent:
        queued = isinstance(text, tuple)
        c.agent.journal("user", text=text[0] if queued else text, **({"queued": True} if queued else {}))
    # The edit took out tool calls too: the saved places are beyond the end of the transcript
    c.save_messages([{"items": 100 + i, "commit": None, "text": t, "time": 0}
                     for i, t in enumerate(t for t in sent if isinstance(t, str))])
    c.agent.items = [user(text) for text in kept]
    c.agent.save_transcript()
    c.agent.save_meta()
    return c


def rewind_browser(c, n, monkeypatch):
    c.rewind(n, "conversation")
    return texts(c.agent.items)


def rewind_terminal(c, n, monkeypatch):
    app = ui.Interactive(c.dir, c.cwd, console=Console(file=io.StringIO()))
    picks = iter([n, 0])                               # the message, then "Restore conversation"
    monkeypatch.setattr(app, "select", lambda *args, **kwargs: next(picks))
    app.rewind()
    return texts(app.agent.items)


SUMMARY = compaction.PREFIX + "The person asked to build, then to run the tests." + compaction.SUFFIX
CONTEXT = "<context>\nAlways run the tests.\n</context>\n\nbuild it"


@pytest.mark.parametrize("rewind", [rewind_browser, rewind_terminal])
@pytest.mark.parametrize("sent, kept, n, left", [
    (["build it, then run the tests", "add a header", "run the tests"],
     ["build it, then run the tests", "add a header", "run the tests"], 2,
     ["build it, then run the tests", "add a header"]),
    ([CONTEXT, "add a header", "run the tests"], [CONTEXT, "add a header", "run the tests"], 2,
     [CONTEXT, "add a header"]),
    (["build it", "add a header", "run the tests"], [SUMMARY, "add a header", "run the tests"], 2,
     [SUMMARY, "add a header"]),
    # The first "continue" was trimmed, so the two left are the second and the third
    (["build it", "continue", "add a header", "continue", "continue"],
     ["build it", "add a header", "continue", "continue"], 3, ["build it", "add a header"]),
    # The same words delivered while the model worked are not the message that started a turn
    (["build it", ("continue",), "add a header", "continue"], ["build it", "continue", "add a header", "continue"], 2,
     ["build it", "continue", "add a header"]),
], ids=["quoted in a message", "quoted in AGENTS.md", "quoted in a summary", "repeated", "repeated mid-turn"])
def test_rewind_removes_only_what_came_after_the_message(tmp_path, monkeypatch, rewind, sent, kept, n, left):
    assert rewind(edited(tmp_path, sent, kept), n, monkeypatch) == left


@pytest.mark.parametrize("rewind", [rewind_browser, rewind_terminal])
@pytest.mark.parametrize("sent, kept, n, left", [
    (["build it, then run the tests", "run the tests", "commit"], ["build it, then run the tests", "commit"], 1,
     ["build it, then run the tests"]),
    (["continue", "add a header", "continue"], ["continue", "add a header"], 2, ["continue", "add a header"]),
])
def test_without_a_saved_context_a_removed_message_goes_back_to_the_nearest_place(
        tmp_path, monkeypatch, rewind, sent, kept, n, left):
    assert rewind(edited(tmp_path, sent, kept), n, monkeypatch) == left


def test_the_person_is_told_when_the_context_is_not_exactly_the_one_before_the_message(tmp_path, monkeypatch):
    sent, kept = ["build it", "add a header", "commit"], ["build it", "commit"]
    assert edited(tmp_path, sent, kept).rewind(1, "conversation")["warning"] == ui.NOT_EXACT
    assert edited(tmp_path, sent, sent).rewind(1, "conversation")["warning"] == ""
    c = edited(tmp_path, sent, kept)
    app = ui.Interactive(c.dir, c.cwd, console=Console(file=io.StringIO(), width=200))
    picks = iter([1, 0])
    monkeypatch.setattr(app, "select", lambda *args, **kwargs: next(picks))
    app.rewind()
    assert ui.NOT_EXACT in app.c.file.getvalue()


def test_a_branch_keeps_the_conversation_up_to_the_reply(tmp_path):
    sent = ["build it, then run the tests", "add a header", "run the tests"]
    branch = edited(tmp_path, sent, sent).branch(1)
    assert texts(json.loads((branch / "transcript.json").read_text(encoding="utf-8"))["items"]) == sent[:2]


def test_the_model_trims_its_transcript_and_the_last_message_is_rewound(tmp_path):
    trim = tmp_path / "trim.py"
    python = sys.executable.replace("\\", "/")
    srv = FakeResponses([[call("bash", 1, command="echo a")], [call("bash", 2, command="echo b")], [say("Built.")],
                         [call("bash", 3, command=f'"{python}" trim.py')], [say("All pass.")], [say("8443")]])
    try:
        session.save_setting("api_base", srv.url)
        d = session.create(tmp_path, interactive=True)
        trim.write_text("import json\n"
                        f"path = {str(d / 'transcript.json')!r}\n"
                        "data = json.load(open(path, encoding='utf-8'))\n"
                        "old = ('call_bash_1', 'call_bash_2')\n"
                        "data['items'] = [i for i in data['items'] if i.get('call_id') not in old]\n"
                        "json.dump(data, open(path, 'w', encoding='utf-8'))\n", encoding="utf-8")
        c = Controller(d, tmp_path)
        for text in ("build it on port 8443, then run the tests", "run the tests"):
            c.send(text)
            c.worker.join(30)
        assert c.agent.meta["transcript_edits"] == 1
        c.rewind(1, "conversation")
        c.send("which port?")
        c.worker.join(30)
    finally:
        srv.close()
    asked = [ui.export.user_text(text) for text in texts(srv.requests[-1]["input"])]
    assert asked == ["build it on port 8443, then run the tests", "which port?"]
