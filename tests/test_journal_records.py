"""One non-event in a saved journal must not hide the turns around it."""
from freehand import export, session


def test_non_object_records_do_not_interrupt_replay_or_rewind(tmp_path):
    log = tmp_path / "log"
    log.mkdir()
    (log / "journal.jsonl").write_bytes(
        b'{"kind":"user","text":"first"}\nnull\n{"kind":"user","text":"discarded"}\n'
        b'[]\n{"kind":"rewind","users":1}\n42\n"diagnostic"\n{"kind":"user","text":"last"}\n'
    )
    assert export.asked_count(tmp_path) == 2
    assert [e["text"] for e in export.timeline(tmp_path) if e["kind"] == "user"] == ["first", "last"]


def test_markdown_continues_after_non_object_records(tmp_path):
    saved = tmp_path
    (saved / "log").mkdir(exist_ok=True)
    (saved / "log" / "journal.jsonl").write_bytes(
        b'{"kind":"user","text":"first question"}\nfalse\n{"kind":"assistant","text":"final answer"}\n'
    )
    markdown = session.export_markdown(saved)
    assert "first question" in markdown
    assert "final answer" in markdown
