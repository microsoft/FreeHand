"""Fallback titles must not let one message hide otherwise readable saved sessions."""
from __future__ import annotations

import json

import pytest

from freehand import cli, session


def saved_session(cwd, content):
    saved = session.create(cwd, interactive=True)
    (saved / "messages.json").write_text('[{"time": 1, "text": "hello"}]', encoding="utf-8")
    (saved / "transcript.json").write_text(
        json.dumps({"items": [{"role": "user", "content": content}]}), encoding="utf-8")
    return saved


@pytest.mark.parametrize("bad_text", [None, 42, False, [], {}], ids=["null", "number", "bool", "list", "object"])
@pytest.mark.parametrize("with_valid_text", [False, True], ids=["no-valid-text", "mixed-text"])
def test_non_string_text_parts_are_ignored(tmp_path, bad_text, with_valid_text):
    content = [{"type": "text", "text": bad_text}]
    if with_valid_text:
        content = [{"type": "text", "text": "Hello "}, *content, {"type": "text", "text": "world\nNext line"}]
    saved = saved_session(tmp_path, content)
    before = (saved / "transcript.json").read_bytes()

    assert session.first_user_text(saved) == ("Hello world" if with_valid_text else "")
    assert (saved / "transcript.json").read_bytes() == before


@pytest.mark.parametrize("content", [
    "<context>demo</context>",
    "<context>demo</context> \n\t",
    [{"type": "input_text", "text": "<context>demo</context>"}],
    [{"type": "text", "text": "<context>demo</context>\n"},
     {"type": "image_url", "image_url": {"url": "https://example.invalid/demo.png"}}],
], ids=["string", "trailing-whitespace", "parts", "parts-with-image"])
def test_context_only_first_message_has_no_title(tmp_path, content):
    saved = saved_session(tmp_path, content)
    assert session.first_user_text(saved) == ""


@pytest.mark.parametrize(("content", "expected"), [
    ("First line\nSecond line", "First line"),
    ("<context>demo</context>\n  你好\nSecond line", "你好"),
    ([{"text": "<context>demo</context>\nHello "}, None, 7, {}, {"text": "world"}], "Hello world"),
    (" \n\t", ""),
    ([], ""),
])
def test_readable_first_message_titles_are_unchanged(tmp_path, content, expected):
    saved = saved_session(tmp_path, content)
    assert session.first_user_text(saved) == expected


@pytest.mark.parametrize(("content", "expected"), [
    ([{"text": None}], ""),
    ([{"text": 42}, {"text": "Readable title"}], "Readable title"),
    ("<context>demo</context>", ""),
    ([{"text": "<context>demo</context>\n"}], ""),
], ids=["null-text", "mixed-text", "context-string", "context-parts"])
def test_edge_case_title_keeps_other_projects_listed_and_forks_without_changing_history(tmp_path, content, expected):
    healthy_project, other_project = tmp_path / "healthy", tmp_path / "other"
    healthy_project.mkdir()
    other_project.mkdir()
    healthy = saved_session(healthy_project, "Healthy")
    saved = saved_session(other_project, content)
    before = (saved / "transcript.json").read_bytes()

    rows = {row["id"]: row for row in session.all_sessions()}
    assert set(rows) == {healthy.name, saved.name}
    assert rows[healthy.name]["title"] == "Healthy"
    assert rows[saved.name]["title"] == expected
    assert [row["id"] for row in session.for_cwd(healthy_project)] == [healthy.name]

    branch = session.fork(saved)
    assert branch != saved
    assert session.info(branch)["title"] == f"{expected or 'Untitled'} (branch)"
    assert json.loads((branch / "transcript.json").read_text(encoding="utf-8")) == json.loads(before)
    assert (saved / "transcript.json").read_bytes() == before


def test_folder_picker_skips_history_for_sessions_it_cannot_show(tmp_path, monkeypatch):
    here = saved_session(tmp_path, "local title")
    current = saved_session(tmp_path, "current")
    other = saved_session(tmp_path / "other", "other project")
    batch = session.create(tmp_path, interactive=False)
    (batch / "messages.json").write_text('[{"time": 2}]', encoding="utf-8")
    details = session._details

    def check(d, data):
        assert d == here
        return details(d, data)

    with monkeypatch.context() as patch:
        patch.setattr(session, "_details", check)
        rows = session.for_cwd(tmp_path, exclude=current)
        assert [(row["path"], row["title"]) for row in rows] == [(here, "local title")]
    assert [r["path"] for r in session.for_cwd(tmp_path, False, exclude=current)] == [batch, here]
    assert {r["path"] for r in session.all_sessions(exclude=current)} == {here, other, batch}


def test_startup_picker_and_continue_skip_other_folders(tmp_path, monkeypatch):
    first = saved_session(tmp_path, "older")
    latest = saved_session(tmp_path, "newer")
    (latest / "messages.json").write_text('[{"time": 2}]')
    other = saved_session(tmp_path / "other", "not here")
    read = session.osutil.read_text

    def check(path):
        if other in path.parents:
            assert path == other / "session.json"
        return read(path)

    def pick(title, rows, **kwargs):
        assert [row[0] for row in rows] == ["newer", "older"]
        return 1

    monkeypatch.setattr(session.osutil, "read_text", check)
    monkeypatch.setattr(cli, "startup_select", pick)
    assert cli.pick_session(tmp_path, None, latest=True) == latest
    assert cli.pick_session(tmp_path, None, latest=False) == first


def test_empty_folder_checks_for_other_sessions_without_reading_titles(tmp_path, monkeypatch):
    current = saved_session(tmp_path, "current")
    other = session.create(tmp_path / "other", interactive=True)
    monkeypatch.setattr(session, "first_user_text", lambda _: pytest.fail("not displaying titles"))
    for contents in ("invalid", "[]"):
        (other / "messages.json").write_text(contents, encoding="utf-8")
        assert not session.has_other_sessions(current)
    (other / "messages.json").write_text('[{"time": 1}]', encoding="utf-8")
    assert session.has_other_sessions(current)
