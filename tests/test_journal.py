"""Journal appends must keep each event on its own line, even after an interrupted write."""
import json

import pytest

from fakes import say
from freehand import export, server, session
from freehand.runtime.agent import Agent


@pytest.mark.parametrize("tail", [b'{"turn":', b'{"kind":"assistant","text":"\xe2\x82'])
def test_first_message_after_restart_survives_an_interrupted_write(tmp_path, monkeypatch, tail):
    monkeypatch.setattr(Agent, "call_model", lambda self: {"status": "completed", "output": [say("OK")]})
    d = session.create(tmp_path, interactive=True)
    first = Agent(d)
    first.start()
    assert first.submit("before restart") == ("replied", "OK")
    journal = first.log_dir / "journal.jsonl"
    with journal.open("ab") as f:
        f.write(tail)
    before = journal.read_bytes()

    resumed = Agent(d)
    assert resumed.start()
    assert resumed.submit("first after restart") == ("replied", "OK")
    users = [e["text"] for e in export.timeline(d) if e["kind"] == "user"]
    hits = server.Hub(tmp_path).search("first after restart")
    assert users == ["before restart", "first after restart"]
    assert [hit["line"] for hit in hits] == ["first after restart"]
    assert journal.read_bytes().startswith(before + b"\n")


OLD = b'{"kind":"user","text":"old"}'


@pytest.mark.parametrize("prefix", [None, b"", OLD, OLD + b"\n", OLD + b"\r\n"])
def test_journal_appends_one_line_per_event(tmp_path, prefix):
    agent = Agent(tmp_path)
    journal = agent.log_dir / "journal.jsonl"
    if prefix is not None:
        journal.write_bytes(prefix)
    agent.journal("user", text="new")
    agent.journal("assistant", text="reply")
    data = journal.read_bytes()
    assert data.startswith(prefix or b"") and data.endswith(b"\n")
    texts = [json.loads(line)["text"] for line in data.splitlines()]
    assert texts == (["old"] if prefix else []) + ["new", "reply"]
