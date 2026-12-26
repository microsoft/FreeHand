"""Regression tests for /api/state overview caching and starting session titles (#1083)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from freehand import server, session
from freehand.control import Controller
from freehand.runtime import osutil


def _backdate(directory: Path, seconds: float = 120.0) -> None:
    """Move a session's metadata files past the settle window so session.info() can cache them."""
    old = time.time() - seconds
    for rel in ("session.json", ".state/meta.json", "messages.json", "transcript.json"):
        path = directory / rel
        if path.exists():
            os.utime(path, (old, old))


def test_overview_reuses_git_root_cache_and_notices_git_init_and_removal(tmp_path, monkeypatch):
    work = tmp_path / "proj"
    work.mkdir()
    real_run = subprocess.run
    rev_parse_calls = 0

    def counting_run(cmd, *args, **kwargs):
        nonlocal rev_parse_calls
        if isinstance(cmd, (list, tuple)) and "rev-parse" in cmd:
            rev_parse_calls += 1
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", counting_run)
    hub = server.Hub(work)

    # Three consecutive overview calls should run git rev-parse only once instead of 3x per call.
    first = hub.overview(work)
    second = hub.overview(work)
    third = hub.overview(work)
    assert first["git"] is False and second["git"] is False and third["git"] is False
    assert first["project"] == str(work.resolve())
    assert rev_parse_calls == 1

    # Initializing a repository must invalidate the cached negative result immediately.
    real_run(["git", "init", "-q"], cwd=work, check=True)
    after_init = hub.overview(work)
    after_init_again = hub.overview(work)
    assert after_init["git"] is True and after_init_again["git"] is True
    assert after_init["project"] == str(work.resolve())
    assert rev_parse_calls == 2

    # Removing .git must invalidate the cached positive result immediately.
    shutil.rmtree(work / ".git")
    after_remove = hub.overview(work)
    assert after_remove["git"] is False
    assert rev_parse_calls == 3


def test_git_root_bypasses_cache_when_git_env_override_is_set(tmp_path, monkeypatch):
    work = tmp_path / "plain"
    repo = tmp_path / "repo"
    work.mkdir()
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)

    assert session.git_root(work) is None

    monkeypatch.setenv("GIT_DIR", str(repo / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(repo))
    assert session.git_root(work) == repo.resolve()


def test_session_info_caches_settled_metadata_and_invalidates_on_change(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    proj.mkdir()

    titled = session.create(proj, interactive=True)
    session.set_title(titled, "Titled session")
    (titled / "messages.json").write_text(json.dumps([{"time": 100.0, "text": "one"}]), encoding="utf-8")

    untitled = session.create(proj, interactive=True)
    (untitled / "messages.json").write_text(json.dumps([{"time": 200.0, "text": "two"}]), encoding="utf-8")
    (untitled / "transcript.json").write_text(
        json.dumps({"items": [{"role": "user", "content": "First line\nSecond line"}]}),
        encoding="utf-8",
    )

    _backdate(titled)
    _backdate(untitled)

    initial = session.all_sessions()
    assert [row["id"] for row in initial] == [untitled.name, titled.name]
    assert [row["title"] for row in initial] == ["First line", "Titled session"]

    # Warm hit: neither session's JSON files should be re-read from disk.
    real_read_text = osutil.read_text
    reads: list[Path] = []

    def counting_read_text(path: Path, *args, **kwargs) -> str:
        reads.append(Path(path))
        return real_read_text(path, *args, **kwargs)

    monkeypatch.setattr(osutil, "read_text", counting_read_text)
    cached = session.all_sessions()
    assert reads == []
    assert [row["title"] for row in cached] == ["First line", "Titled session"]

    # Mutating a returned dict must not corrupt the cached copy.
    cached[0]["title"] = "Mutated"
    cached[0]["meta"]["turn"] = 999
    fresh_copy = session.info(untitled)
    assert fresh_copy["title"] == "First line"
    assert fresh_copy["meta"] == {}

    # Updating session.json or transcript.json invalidates immediately.
    monkeypatch.setattr(osutil, "read_text", real_read_text)
    session.set_title(titled, "Renamed session")
    assert session.info(titled)["title"] == "Renamed session"

    (untitled / "transcript.json").write_text(
        json.dumps({"items": [{"role": "user", "content": "Updated first line"}]}),
        encoding="utf-8",
    )
    assert session.info(untitled)["title"] == "Updated first line"

    # Deleting a session removes it from the list and prunes its cache entry.
    shutil.rmtree(titled)
    remaining = session.all_sessions()
    assert [row["id"] for row in remaining] == [untitled.name]
    assert titled not in session._info_cache


def test_listed_sessions_carries_starting_title_before_transcript_is_written(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    proj.mkdir()
    session.save_setting("api_base", "http://127.0.0.1:1")
    session.set_trust(proj, True)

    d = session.create(proj, interactive=True)
    hub = server.Hub(proj)
    controller = Controller(d, proj, user_input=True)
    hub.controllers[d.name] = controller
    try:
        # Hold the worker so transcript.json and messages.json are not on disk yet.
        monkeypatch.setattr(controller, "work", lambda *args, **kwargs: None)
        monkeypatch.setattr(session, "credentials_problem", lambda cfg: None)
        assert controller.send("Investigate sidebar delay\nsecond line") == "started"
        assert not (d / "transcript.json").exists()
        assert not (d / "messages.json").exists()

        listed = hub.listed_sessions()
        assert [row["id"] for row in listed] == [d.name]
        assert listed[0]["title"] == "Investigate sidebar delay"
        assert listed[0]["asked"] == controller.asked_at
    finally:
        controller.busy = False
        controller.closed = True
