"""Literal <context> tags in a follow-up must stay visible; the generated preamble must not."""
import json

from freehand import control, export, server, session


PREAMBLE = "<context>\n<environment>test</environment>\n</context>\n\n"
FOLLOW_UP = "<context>IMPORTANT_XML_EXAMPLE</context>\nExplain this"
FOLLOW_UP_ENV = "<context>\n<environment>XML</environment>\n</context>\nExplain this"
MCP_REFRESH = (
    "<context>\nMCP connections have been refreshed for this session. "
    "The current server list replaces the earlier list.\nNo MCP servers.\n</context>"
)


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


def test_followup_literal_environment_context_is_not_stripped(tmp_path):
    d, _ = write_journal(
        tmp_path,
        {"kind": "user", "text": PREAMBLE + "First question"},
        {"kind": "assistant", "text": "Sure"},
        {"kind": "user", "text": FOLLOW_UP_ENV},
    )
    asked = [event["text"] for event in control.history(d) if event["type"] == "user"]
    assert asked == ["First question", FOLLOW_UP_ENV]
    assert FOLLOW_UP_ENV in session.export_markdown(d)


def test_mcp_refresh_preamble_is_hidden_after_reload(tmp_path):
    reload = MCP_REFRESH + "\n\nContinue where we left off"
    d, _ = write_journal(
        tmp_path,
        {"kind": "user", "text": PREAMBLE + "First question"},
        {"kind": "assistant", "text": "Sure"},
        {"kind": "user", "text": reload},
    )
    asked = [event["text"] for event in control.history(d) if event["type"] == "user"]
    assert asked == ["First question", "Continue where we left off"]
    assert "MCP connections have been refreshed" not in session.export_markdown(d)
    assert "MCP connections have been refreshed" not in export.export_html(d)


def test_environment_preamble_stripped_again_after_rewind_to_start(tmp_path):
    d, _ = write_journal(
        tmp_path,
        {"kind": "user", "text": PREAMBLE + "First question"},
        {"kind": "assistant", "text": "Sure"},
        {"kind": "user", "text": FOLLOW_UP_ENV},
        {"kind": "rewind", "users": 0},
        {"kind": "user", "text": PREAMBLE + "Replacement"},
    )
    asked = [event["text"] for event in control.history(d) if event["type"] == "user"]
    assert asked == ["Replacement"]
