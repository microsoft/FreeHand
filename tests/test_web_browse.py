"""/api/browse: one folder of the machine the server runs on, for the page's "add a project" folder picker."""
from __future__ import annotations

from urllib.parse import quote

from freehand import server
from test_server import Client


def _browse(client, path):
    return client.request("/api/browse?path=" + quote(str(path)))


def test_browse_lists_folders_first_with_hidden_flagged(tmp_path, isolated_home):
    root = tmp_path / "root"
    (root / "zeta").mkdir(parents=True)
    (root / "alpha").mkdir()
    (root / ".git").mkdir()
    (root / "notes.txt").write_text("hi")
    client = Client(tmp_path)
    try:
        status, data = _browse(client, root)
        assert status == 200
        assert data["path"] == str(root.resolve())
        assert [(e["name"], e["dir"], e["hidden"]) for e in data["entries"]] == [
            (".git", True, True), ("alpha", True, False), ("zeta", True, False), ("notes.txt", False, False)]
        assert data["more"] is False
    finally:
        client.close()


def test_browse_names_the_parent_and_none_at_the_top(tmp_path, isolated_home):
    root = tmp_path / "root"
    root.mkdir()
    client = Client(tmp_path)
    try:
        assert _browse(client, root)[1]["parent"] == str(tmp_path.resolve())
        assert _browse(client, "/")[1]["parent"] is None
    finally:
        client.close()


def test_browse_says_what_is_wrong_with_a_path(tmp_path, isolated_home):
    note = tmp_path / "note.txt"
    note.write_text("hi")
    client = Client(tmp_path)
    try:
        status, data = _browse(client, tmp_path / "nope")
        assert status == 404 and "does not exist" in data["error"]
        status, data = _browse(client, note)
        assert status == 400 and "is not a folder" in data["error"]
    finally:
        client.close()


def test_browse_starts_at_the_persons_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "projects").mkdir(parents=True)
    # Windows reads USERPROFILE, not HOME, for Path.home() and expanduser("~"), so both are set here.
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    client = Client(tmp_path)
    try:
        status, data = client.request("/api/browse")
        assert status == 200 and data["path"] == str(home.resolve())
        assert [e["name"] for e in data["entries"]] == ["projects"]
    finally:
        client.close()


def test_browse_expands_a_tilde(tmp_path, isolated_home, monkeypatch):
    isolated_home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(isolated_home))
    monkeypatch.setenv("USERPROFILE", str(isolated_home))   # the same home is found on Windows too
    client = Client(tmp_path)
    try:
        status, data = client.request("/api/browse?path=~")
        assert status == 200 and data["path"] == str(isolated_home.resolve())
    finally:
        client.close()


def test_browse_says_when_a_folder_holds_more_than_it_lists(tmp_path, isolated_home, monkeypatch):
    root = tmp_path / "root"
    for name in ("a", "b", "c"):
        (root / name).mkdir(parents=True)
    monkeypatch.setattr(server, "BROWSE_MAX", 2)
    client = Client(tmp_path)
    try:
        status, data = _browse(client, root)
        assert status == 200
        assert [e["name"] for e in data["entries"]] == ["a", "b"] and data["more"] is True
    finally:
        client.close()
