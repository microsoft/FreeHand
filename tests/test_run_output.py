import json
import os

import pytest

from fakes import FakeResponses, call, say
from freehand import cli, session
from freehand.run_output import RunOutput


def test_native_recording_and_resumed_surface_are_independent(tmp_path, monkeypatch, capsys):
    server = FakeResponses([[say("first")], [call("bash", 1, command="echo internal")], [say("done ✓")]])
    session.save_setting("api_base", server.url)
    monkeypatch.chdir(tmp_path)
    try:
        assert cli.main(["--run-dir", "one", "-p", "begin", "--json"]) == 0
        raw = capsys.readouterr().out
        assert raw == (tmp_path / "one/events.jsonl").read_text()
        assert cli.main(["-c", "-p", "continue", "--a2ui", "--run-dir", "two"]) == 0
        surface = capsys.readouterr().out
    finally:
        server.close()
    assert (tmp_path / "one/answer.txt").read_text() == "first"
    events = [json.loads(line) for line in (tmp_path / "two/events.jsonl").read_text().splitlines()]
    assert events[0]["resumed"] and events[0]["id"] == json.loads(raw.splitlines()[0])["id"]
    assert any(e["type"] == "tool_start" for e in events)
    assert events[-1] == json.loads((tmp_path / "two/result.json").read_text())
    assert events[-1]["usage"]["model_calls"] == 3
    assert (tmp_path / "two/answer.txt").read_text() == "done ✓"
    assert "internal" not in surface and str(tmp_path) not in surface
    frames = [json.loads(line) for line in surface.splitlines()]
    root = frames[0]["createSurface"]
    assert root["components"][0]["id"] == "root"
    assert all(frame["version"] == "1.0" for frame in frames)
    assert all(frame["updateDataModel"]["surfaceId"] == root["surfaceId"] for frame in frames[1:])
    assert frames[-1]["updateDataModel"]["value"] == {"status": "replied", "answer": "done ✓"}
    if os.name == "posix":
        assert (tmp_path / "two").stat().st_mode & 0o077 == 0


def test_recording_flushes_before_completion_and_bounds_ui_preview(tmp_path, capsys):
    output = RunOutput(tmp_path / "node", True, False)
    try:
        output.emit({"type": "session"})
        output.emit({"type": "reasoning", "delta": "private"})
        output.emit({"type": "text", "delta": "a" * 2000})
        assert len((tmp_path / "node/events.jsonl").read_text().splitlines()) == 3
        start, update = capsys.readouterr().out.splitlines()
        assert "private" not in start + update
        assert json.loads(update)["updateDataModel"]["value"] == "a" * 512
        output.emit({"type": "retry"})
        assert json.loads(capsys.readouterr().out)["updateDataModel"]["value"]["answer"] == ""
    finally:
        output.close()


def test_recording_alone_prints_only_the_answer(tmp_path, monkeypatch, capsys):
    server = FakeResponses([[say("ready")]])
    session.save_setting("api_base", server.url)
    monkeypatch.chdir(tmp_path)
    try:
        assert cli.main(["-p", "test", "--run-dir", "saved"]) == 0
    finally:
        server.close()
    assert capsys.readouterr().out == "ready\n"
    assert (tmp_path / "saved/answer.txt").read_text() == "ready"


def test_existing_directory_is_not_overwritten(tmp_path, capsys):
    file = tmp_path / "answer.txt"
    file.write_text("existing")
    assert cli.main(["-p", "test", "--run-dir", str(tmp_path)]) == 2
    assert file.read_text() == "existing" and not capsys.readouterr().out


def test_missing_credentials_with_run_dir_prints_once(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["-p", "test", "--run-dir", "saved"]) == 2
    assert capsys.readouterr().err.count("Not signed in") == 1


def test_early_error_still_ends_surface(tmp_path, capsys):
    directory = tmp_path / "node"
    assert cli.main(["-p", "test", "--resume", "missing", "--a2ui", "--run-dir", str(directory)]) == 2
    start, end = capsys.readouterr().out.splitlines()
    assert "createSurface" in json.loads(start)
    assert json.loads(end)["updateDataModel"]["value"]["status"] == "error"
    assert json.loads((directory / "result.json").read_text())["status"] == "error"


@pytest.mark.parametrize("args", [["--a2ui"], ["--run-dir", "dir"], ["--a2ui", "--json", "-p", "test"]])
def test_incompatible_modes_fail_before_running(args):
    with pytest.raises(SystemExit) as error:
        cli.main(args)
    assert error.value.code == 2
