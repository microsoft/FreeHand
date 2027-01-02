"""Terminal history shows the same clock that orders the sessions."""
import json
import time

from freehand import cli, session, tui, ui


def test_terminal_session_lists_show_when_the_user_last_wrote(tmp_path, capsys):
    now = time.time()
    recent, older = now - 600, now - 7200
    ids = []
    for asked in (recent, older):
        d = session.create(tmp_path, interactive=True)
        (d / "messages.json").write_text(json.dumps([{"time": asked, "text": "hello"}]))
        ids.append(d.name)
    assert cli.main(["sessions", "list", "--all"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split("  ")[:2] for line in lines] == [
        [sid, time.strftime("%Y-%m-%d %H:%M", time.localtime(at))] for sid, at in zip(ids, (recent, older))]
    for folders in (False, True):
        rows = ui.session_rows(session.for_cwd(tmp_path), folders=folders)
        assert len(rows) == 2
        assert tui.ago(recent) in rows[0][1] and tui.ago(older) in rows[1][1]


def test_session_creation_retries_a_directory_collision(tmp_path, monkeypatch):
    first = session.create(tmp_path, interactive=True)
    marker = first / "existing.txt"
    marker.write_text("untouched")
    stamp, prefix = first.name.rsplit("-", 1)
    uuid4 = session.uuid.uuid4
    collision = session.uuid.UUID(prefix + "0" * 26)
    replacement = session.uuid.UUID(f"{int(prefix, 16) ^ 1:06x}" + "0" * 26)
    ids = iter([collision, replacement])
    monkeypatch.setattr(session.uuid, "uuid4", lambda: next(ids, uuid4()))
    monkeypatch.setattr(session.time, "strftime", lambda *args: stamp)

    second = session.create(tmp_path, interactive=True)
    assert second.name == stamp + "-" + replacement.hex[:6]
    assert marker.read_text() == "untouched"
