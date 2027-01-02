"""The resume picker should only pay for the rows it displays or searches."""
import json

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
    read = session.osutil.read_text

    def record(path):
        if path.name in ("transcript.json", "meta.json"):
            reads.append(path)
        return read(path)

    monkeypatch.setattr(session.osutil, "read_text", record)
    assert cli.pick_session(tmp_path, None, latest=True) == sessions[-1]
    found = session.for_cwd(tmp_path, defer_details=True)
    rows = ui.session_rows(found)
    assert not reads
    shown = list(range(len(found)))
    for _ in range(2):
        tui.picker_body("Resume", rows, shown, 0, 100)
    assert len(reads) == 2 * tui.PICKER_ROWS
    assert [p.parent for p in reads if p.name == "transcript.json"] == sessions[:-tui.PICKER_ROWS - 1:-1]
    assert [p.parent.parent for p in reads if p.name == "meta.json"] == sessions[:-tui.PICKER_ROWS - 1:-1]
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
    rows = session.for_cwd(tmp_path, defer_details=True)
    assert {row["path"] for row in rows} == {calls, zero}
    assert [row["asked"] for row in rows] == sorted((row["updated"] for row in rows), reverse=True)


def test_untitled_row_can_be_renamed_before_drawing_without_rereading(tmp_path, monkeypatch):
    saved = session.create(tmp_path, interactive=True)
    session.set_title(saved, "")
    (saved / "messages.json").write_text('[{"time": 1}]')
    calls = []
    monkeypatch.setattr(session, "first_user_text", lambda path: calls.append(path) or "")
    found = session.for_cwd(tmp_path, defer_details=True)
    assert ui._session_title(found[0]) == ""
    assert ui.session_rows(found)[0][0] == "(no title)"
    assert ui._session_title(found[0]) == ""
    assert calls == [saved]


def test_resume_details_stay_in_one_column_across_pages():
    rows = tui.LazyRows(2 * tui.PICKER_ROWS, lambda i: ("A" if i < tui.PICKER_ROWS else "Longer title", "1 call"))
    shown = list(range(len(rows)))

    def column(at):
        body = tui.picker_body("Resume", rows, shown, at, 80)
        lines = "".join(text for _, text in body).splitlines()
        return next(line.index("1 call") for line in lines if "1 call" in line)

    assert column(0) == column(shown[-1])


def test_startup_picker_ignores_a_session_trashed_before_drawing(tmp_path, monkeypatch):
    saved = session.create(tmp_path, interactive=True)
    (saved / "messages.json").write_text('[{"time": 1}]')

    def pick(title, rows, **kwargs):
        session.trash(saved)
        assert rows[0][0] == "(no title)"
        return 0

    monkeypatch.setattr(cli, "startup_select", pick)
    assert cli.pick_session(tmp_path, None, latest=False) is None
    assert not saved.exists()


def test_continue_skips_a_choice_trashed_during_lookup(tmp_path, monkeypatch):
    saved = session.create(tmp_path, interactive=True)
    (saved / "messages.json").write_text('[{"time": 1}]')
    lookup = session.for_cwd

    def list_then_trash(*args, **kwargs):
        found = lookup(*args, **kwargs)
        session.trash(saved)
        return found

    monkeypatch.setattr(session, "for_cwd", list_then_trash)
    assert cli.pick_session(tmp_path, None, latest=True) is None
    assert not saved.exists()


def test_sidebar_still_skips_a_session_trashed_while_reading_metadata(tmp_path, monkeypatch):
    saved = session.create(tmp_path, interactive=True)
    (saved / "messages.json").write_text('[{"time": 1}]')
    meta = saved / ".state" / "meta.json"
    meta.parent.mkdir(exist_ok=True)
    meta.write_text('{"turn": 1}')
    read = session.osutil.read_text

    def read_then_trash(path):
        result = read(path)
        if path == meta:
            session.trash(saved)
        return result

    monkeypatch.setattr(session.osutil, "read_text", read_then_trash)
    assert session.SidebarIndex().read(lambda header: True) == []
    assert not saved.exists()


def test_long_resume_lists_use_wide_terminals_and_leave_room_for_the_folder_suffix():
    title = "Compare the two most recent measurements of the picker"
    found = [dict(title=title, meta={}, turns=1, asked=1, cwd="/project/" + "a" * 36 + f"/dir-{i:02d}")
             for i in range(tui.PICKER_ROWS + 1)]

    def draw(width, folders):
        rows = ui.session_rows(found, folders=folders)
        body = tui.picker_body("Resume", rows, list(range(len(found))), 0, width)
        return "".join(text for _, text in body)

    assert title in draw(120, False)
    across = draw(80, True)
    assert "dir-00" in across and "dir-01" in across
    for s in found:
        s.update(title="Compare the measurements again", cwd="/repo")
    assert "Compare the measurements again" in draw(80, True)
