"""Literal <context> tags in a follow-up must stay visible; the generated preamble must not."""
import json

from freehand import control, export, server, session


PREAMBLE = "<context>\n<environment>test</environment>\n</context>\n\n"
FOLLOW_UP = "<context>IMPORTANT_XML_EXAMPLE</context>\nExplain this"


def write_journal(folder, *events):
    d = session.create(folder, interactive=True)
    session.set_title(d, "XML sample")
    (d / "messages.json").write_text(json.dumps([{"time": 1}]))
    log = d / "log" / "journal.jsonl"
    log.parent.mkdir(exist_ok=True)
    log.write_text("".join(json.dumps(event) + "\n" for event in events))
    return d, log


def test_followup_literal_context_stays_in_history_exports_and_search(tmp_path):
    d, log = write_journal(
        tmp_path,
        {"kind": "user", "text": PREAMBLE + "First question"},
        {"kind": "assistant", "text": "Sure"},
        {"kind": "user", "text": FOLLOW_UP},
    )
    asked = [event["text"] for event in control.history(d) if event["type"] == "user"]
    assert asked == ["First question", FOLLOW_UP]
    index = control.HistoryIndex()
    index.TURNS = 1
    recent = index.page(d)
    assert recent["history"][0]["text"] == FOLLOW_UP
    assert recent["previews"][0]["text"] == "First question"
    assert FOLLOW_UP in session.export_markdown(d)
    page = export.export_html(d)
    assert "&lt;context&gt;IMPORTANT_XML_EXAMPLE&lt;/context&gt;" in page
    assert "<environment>test</environment>" not in session.export_markdown(d)
    hub = server.Hub(tmp_path)
    hits = hub.search("IMPORTANT_XML_EXAMPLE")
    assert hits and "IMPORTANT_XML_EXAMPLE" in hits[0]["line"]
    assert not hub.search("<environment>test")
    with log.open("a", encoding="utf-8") as out:
        out.write(json.dumps({"kind": "assistant", "text": "Noted"}) + "\n")
    assert hub.search("IMPORTANT_XML_EXAMPLE")
    with log.open("a", encoding="utf-8") as out:
        out.write(json.dumps({"kind": "rewind", "users": 1}) + "\n")
        out.write(json.dumps({"kind": "user", "text": FOLLOW_UP}) + "\n")
    assert [event["text"] for event in control.history(d) if event["type"] == "user"] == ["First question", FOLLOW_UP]
    assert FOLLOW_UP.splitlines()[0] in log.read_text(encoding="utf-8")
