"""The resume picker should only pay for the rows it displays or searches."""
import json
from pathlib import Path

from freehand import cli, session, tui, ui


def test_resume_only_reads_visible_histories_and_details(tmp_path, monkeypatch):
    sessions = []
    for i in range(2 * tui.PICKER_ROWS):
        d = session.create(tmp_path, interactive=True)
        sessions.append(d)
        (d / "messages.json").write_text(json.dumps([{"time": i + 1}]))
        (d / "transcript.json").write_text(json.dumps([{"role": "user", "content": f"entry {i}"}]))
        (d / ".state").mkdir(exist_ok=True)
        (d / ".state" / "meta.json").write_text('{"turn": 8, "cost_usd": 1.25}')
    reads = []
    read = Path.read_text

    def record(path, *args, **kwargs):
        if path.name in ("transcript.json", "meta.json"):
            reads.append(path)
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", record)
    assert cli.pick_session(tmp_path, None, latest=True) == sessions[-1]
    found = session.resume_candidates(tmp_path)
    rows = ui.session_rows(found)
    assert not reads
    shown = list(range(len(found)))
    for _ in range(2):
        tui.picker_body("Resume", rows, shown, 0, 100)
    assert len(reads) == 2 * tui.PICKER_ROWS
    assert [p.parent for p in reads if p.name == "transcript.json"] == sessions[:-tui.PICKER_ROWS - 1:-1]
    assert "8 calls" in rows[0][1] and "$1.25" in rows[0][1]
    tui.picker_body("Resume", rows, shown, shown[-1], 100, height=5)
    assert rows[-1][0] == "entry 0"
    assert len(reads) == 2 * (tui.PICKER_ROWS + 2)
    tui.picker_body("Resume", rows, shown, shown[-1], 100)
    assert len(reads) == len(set(reads)) == 2 * len(sessions)
    assert session.for_cwd(tmp_path) == found


def test_resume_zero_time_and_call_only_sessions_still_sort_by_update(tmp_path):
    calls = session.create(tmp_path, interactive=True)
    (calls / ".state").mkdir(exist_ok=True)
    (calls / ".state" / "meta.json").write_text('{"turn": 1}')
    zero = session.create(tmp_path, interactive=True)
    (zero / "messages.json").write_text('[{"time": 0}]')
    rows = session.resume_candidates(tmp_path)
    assert {row["path"] for row in rows} == {calls, zero}
    assert [row["asked"] for row in rows] == sorted((row["updated"] for row in rows), reverse=True)


def test_untitled_row_can_be_renamed_before_drawing_without_rereading(tmp_path, monkeypatch):
    saved = session.create(tmp_path, interactive=True)
    session.set_title(saved, "")
    (saved / "messages.json").write_text('[{"time": 1}]')
    calls = []
    monkeypatch.setattr(session, "first_user_text", lambda path: calls.append(path) or "")
    found = session.resume_candidates(tmp_path)
    assert ui._session_title(found[0]) == ""
    assert ui.session_rows(found)[0][0] == "(no title)"
    assert ui._session_title(found[0]) == ""
    assert calls == [saved]
