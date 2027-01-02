"""Project folder selection stays on the server filesystem, without uploading files or calling a model."""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlencode

import pytest

from browser_ui import click, key, review_screenshots
from freehand import server, session
import test_server
import test_web_timeline as timeline
from test_web_daily import hold_requests

client = test_server.client
page = timeline.page


def test_folder_listing_requires_auth_and_lists_only_directories(client, tmp_path):
    tmp_path = tmp_path / "folders"
    tmp_path.mkdir()
    route = "/api/folders?" + urlencode({"path": str(tmp_path)})
    for name in ["zebra", "Alpha", ".hidden", "项目 space"]:
        (tmp_path / name).mkdir()
    (tmp_path / "secret.txt").write_text("not returned", encoding="utf-8")
    assert client.request("/api/folders", token=False)[0] == 403
    status, data = client.request(route)
    assert status == 200
    assert data["path"] == str(tmp_path.resolve())
    assert data["parent"] == str(tmp_path.parent.resolve())
    assert [row["name"] for row in data["folders"]] == [".hidden", "Alpha", "zebra", "项目 space"]
    assert all(set(row) == {"name", "path"} for row in data["folders"])
    assert data["home"] == str(Path.home()) and str(tmp_path.anchor) in data["roots"]
    assert data["truncated"] is False
    assert client.request(route + "&q=ALP")[1]["folders"] == [
        {"name": "Alpha", "path": str(tmp_path / "Alpha")}]
    assert not session.all_sessions()


@pytest.mark.parametrize("raw", ["missing", "file.txt", "bad\x00path"])
def test_invalid_folder_is_a_readable_client_error(client, tmp_path, raw):
    (tmp_path / "file.txt").write_text("file", encoding="utf-8")
    status, data = client.request("/api/folders?" + urlencode({"path": raw}))
    assert status == 400 and data["error"]


def test_folder_listing_navigation_home_root_and_limit(client, tmp_path, monkeypatch):
    (tmp_path / "child").mkdir()
    status, data = client.request("/api/folders?path=child")
    assert status == 200 and data["path"] == str(tmp_path / "child") and not data["folders"]
    assert client.request("/api/folders?" + urlencode({"path": "~"}))[1]["path"] == str(Path.home().resolve())
    root = client.request("/api/folders?" + urlencode({"path": tmp_path.anchor}))[1]
    assert root["parent"] is None
    monkeypatch.setattr(server, "FOLDERS_MAX", 2)
    for name in ["a", "b", "zzz"]:
        (tmp_path / name).mkdir()
    data = client.request("/api/folders")[1]
    assert data["truncated"] and [row["name"] for row in data["folders"]] == ["a", "b"]
    data = client.request("/api/folders?q=zzz")[1]
    assert not data["truncated"] and data["folders"][0]["name"] == "zzz"


def test_folder_permission_error(tmp_path, monkeypatch):
    def denied(path):
        raise PermissionError("private OS details")
    monkeypatch.setattr(server.os, "scandir", denied)
    with pytest.raises(server.ApiError) as error:
        server.browse_folders(tmp_path)
    assert error.value.status == 400 and "permission" in str(error.value)
    assert "private OS details" not in str(error.value)


def test_browser_selects_project_by_clicking_folders(page, tmp_path):
    project = tmp_path / "Project with spaces 项目"
    project.mkdir()
    (tmp_path / "another-folder").mkdir()
    click(page, "#add-project")
    page.wait_for("Boolean(dialog.querySelector('.folder-entry'))")
    assert page.eval("dialog.getAttribute('aria-label')") == "Open folder"
    assert page.eval("dialog.querySelector('.folder-path input').value") == str(tmp_path)
    # Native typing filters on the server, including names beyond the first listing page.
    click(page, '[aria-label="Filter folders"]')
    page.call("Input.insertText", {"text": "项目"})
    page.wait_for("dialog.querySelectorAll('.folder-entry').length === 1")
    click(page, ".folder-entry")
    page.wait_for("dialog.querySelector('.folder-path input').value === " + json.dumps(str(project)))
    assert "No subfolders" in page.eval("dialog.querySelector('.folder-status').textContent")
    click(page, ".folder-shortcuts button:first-child")
    page.wait_for("[...dialog.querySelectorAll('.folder-entry')].some(b => b.textContent.includes('项目'))")
    page.eval("[...dialog.querySelectorAll('.folder-entry')].find(b => b.textContent.includes('项目')).click()")
    page.wait_for("!dialog.querySelector('.row .ink').disabled")
    click(page, ".folder-picker .row .ink")
    page.wait_for("!dialog.open && view.cwd === " + json.dumps(str(project)))
    assert page.eval("view.session") is None
    assert page.eval("view.overview.projects.some(p => p.path === " + json.dumps(str(project)) + ")")
    assert not session.all_sessions()


def test_browser_folder_picker_manual_path_error_recovery_and_mobile(page, tmp_path):
    click(page, "#add-project")
    page.wait_for("!dialog.querySelector('.row .ink').disabled")
    for width in [1440, 390, 320]:
        page.set_viewport(width, 700)
        assert page.eval("dialog.scrollWidth === dialog.clientWidth && dialog.getBoundingClientRect().left >= 0")
    page.eval("dialog.querySelector('.folder-path input').value = " + json.dumps(str(tmp_path / "missing")) +
              "; dialog.querySelector('.folder-path').requestSubmit()")
    page.wait_for("dialog.querySelector('.folder-status').textContent.includes('cannot be opened')")
    assert page.eval("dialog.querySelector('.row .ink').disabled")
    click(page, ".folder-shortcuts button:first-child")
    page.wait_for("!dialog.querySelector('.row .ink').disabled")
    assert page.eval("dialog.querySelector('.folder-path input').value") == str(tmp_path.parent)
    click(page, ".folder-actions > button:not(.ink)")
    page.wait_for("!dialog.open")
    assert page.eval("view.cwd") == str(tmp_path)


def test_browser_late_folder_results_do_not_replace_new_dialog(page, tmp_path):
    hold_requests(page, "path.startsWith('/api/folders?')")
    click(page, "#add-project")
    page.wait_for("held.length === 1")
    assert page.eval("dialog.querySelector('.row .ink').disabled")
    key(page, "Escape")
    page.wait_for("!dialog.open")
    page.eval("void confirmDialog('Another dialog', 'Keep this question', 'OK'); held[0].resume()")
    page.wait_for("dialog.open && dialog.textContent.includes('Another dialog')")
    assert page.eval("dialog.querySelector('.folder-entry')") is None
    assert page.eval("view.cwd") == str(tmp_path)


def test_browser_folder_navigation_ignores_out_of_order_results(page, tmp_path):
    hold_requests(page, "path.startsWith('/api/folders?')")
    click(page, "#add-project")
    page.wait_for("held.length === 1")
    page.eval("dialog.querySelector('.folder-path input').value = 'newer'; "
              "dialog.querySelector('.folder-path').requestSubmit()")
    page.wait_for("held.length === 2")
    data = {"path": str(tmp_path / "newer"), "parent": str(tmp_path), "home": str(tmp_path),
            "roots": [tmp_path.anchor], "folders": [], "truncated": False}
    page.eval("held[1].resolve(" + json.dumps(data) + ")")
    page.wait_for("!dialog.querySelector('.row .ink').disabled")
    page.eval("held[0].resume()")
    page.wait_for("dialog.querySelector('.folder-path input').value === " + json.dumps(data["path"]))
    assert page.eval("dialog.querySelector('.row .ink').disabled") is False
    click(page, ".folder-actions > button:not(.ink)")
    page.wait_for("!dialog.open")
    assert page.eval("view.cwd") == str(tmp_path)


def test_folder_breadcrumbs_include_root_and_current(client, tmp_path):
    data = client.request("/api/folders")[1]
    assert data["breadcrumbs"][0] == {"name": tmp_path.anchor, "path": tmp_path.anchor}
    assert data["breadcrumbs"][-1] == {"name": tmp_path.name, "path": str(tmp_path)}
    assert data["breadcrumbs"][-2]["path"] == str(tmp_path.parent)


def test_create_folder_requires_auth_and_never_overwrites_files(client, tmp_path):
    body = {"path": str(tmp_path), "name": "New project 项目"}
    assert client.request("/api/folders", body, token=False)[0] == 403
    assert client.request("/api/folders", body, headers={"Origin": "https://example.invalid"})[0] == 403
    assert not (tmp_path / body["name"]).exists()
    assert client.request("/api/folders", body) == (200, {"path": str(tmp_path / body["name"])})
    assert (tmp_path / body["name"]).is_dir()
    assert client.request("/api/folders", body)[0] == 409
    (tmp_path / "keep.txt").write_text("keep this", encoding="utf-8")
    assert client.request("/api/folders", {"name": "keep.txt"})[0] == 409
    assert (tmp_path / "keep.txt").read_text(encoding="utf-8") == "keep this"
    assert not session.all_sessions()


@pytest.mark.parametrize("name", [None, 1, "", "  ", ".", "..", "../escape", "a/b", "a\\b", "C:drive", "bad\x00"])
def test_create_folder_rejects_paths_and_invalid_names(client, tmp_path, name):
    before = sorted(p.name for p in tmp_path.iterdir())
    assert client.request("/api/folders", {"name": name})[0] == 400
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_create_folder_permission_error(tmp_path, monkeypatch):
    def denied(*args, **kwargs):
        raise PermissionError("OS details stay private")
    monkeypatch.setattr(Path, "mkdir", denied)
    with pytest.raises(server.ApiError) as error:
        server.create_project_folder(tmp_path, "Project")
    assert error.value.status == 400 and "permissions" in str(error.value)
    assert "OS details" not in str(error.value)


def test_browser_breadcrumbs_keyboard_and_quick_access(page, tmp_path):
    child = tmp_path / "Alpha"
    child.mkdir()
    (tmp_path / "Beta").mkdir()
    click(page, "#add-project")
    page.wait_for("Boolean(dialog.querySelector('.folder-entry'))")
    assert page.eval("dialog.querySelector('.folder-breadcrumbs [aria-current]').title") == str(tmp_path)
    assert page.eval("dialog.querySelectorAll('.folder-place').length") >= 1
    page.eval("dialog.querySelector('.folder-list').focus()")
    key(page, "ArrowDown")
    assert page.eval("document.activeElement.textContent") == "Alpha"
    key(page, "ArrowDown")
    assert page.eval("document.activeElement.textContent") == "Beta"
    key(page, "Home")
    key(page, "Enter")
    page.wait_for("dialog.querySelector('.folder-path input').value === " + json.dumps(str(child)))
    assert page.eval("document.activeElement.className") == "folder-list"
    page.eval("[...dialog.querySelectorAll('.folder-breadcrumbs button')]"
              ".find(b => b.title === " + json.dumps(str(tmp_path)) + ").click()")
    page.wait_for("dialog.querySelectorAll('.folder-entry').length >= 2")
    click(page, ".folder-place")
    page.wait_for("dialog.querySelector('.folder-path input').value === " + json.dumps(str(tmp_path)))
    click(page, ".folder-close")
    page.wait_for("!dialog.open")
    assert page.eval("view.cwd") == str(tmp_path)


def test_browser_creates_folder_inline_and_recovers_from_duplicate_name(page, tmp_path):
    (tmp_path / "Existing").mkdir()
    click(page, "#add-project")
    page.wait_for("!dialog.querySelector('.folder-new').disabled")
    click(page, ".folder-new")
    assert page.eval("document.activeElement.getAttribute('aria-label')") == "New folder name"
    page.call("Input.insertText", {"text": "Existing"})
    key(page, "Enter")
    page.wait_for("dialog.querySelector('.folder-create-error').textContent.includes('already exists')")
    assert page.eval("dialog.querySelector('.folder-create').hidden") is False
    page.eval("dialog.querySelector('[aria-label=\"New folder name\"]').value = 'My new project'; "
              "dialog.querySelector('.folder-create').requestSubmit()")
    made = tmp_path / "My new project"
    page.wait_for("dialog.querySelector('.folder-path input').value === " + json.dumps(str(made)))
    assert made.is_dir()
    assert page.eval("dialog.querySelector('.folder-create').hidden")
    assert page.eval("dialog.querySelector('.folder-selected').title") == str(made)
    click(page, ".folder-actions .ink")
    page.wait_for("!dialog.open && view.cwd === " + json.dumps(str(made)))
    assert not session.all_sessions()


def test_browser_folder_polish_is_responsive_in_both_themes(page, tmp_path):
    (tmp_path / ("A long folder name " * 8)).mkdir()
    click(page, "#add-project")
    page.wait_for("!dialog.querySelector('.folder-new').disabled")
    click(page, ".folder-new")
    for width, height in [(1440, 900), (390, 740), (320, 620), (700, 420)]:
        page.set_viewport(width, height)
        assert page.eval("dialog.scrollWidth === dialog.clientWidth && "
                         "dialog.getBoundingClientRect().left >= 0 && "
                         "dialog.getBoundingClientRect().bottom <= innerHeight")
        assert page.eval("dialog.querySelector('.folder-actions').getBoundingClientRect().bottom <= innerHeight")
        review_screenshots(page, f"folder-picker-{width}")
    click(page, "[aria-label='Cancel new folder']")
    assert page.eval("dialog.querySelector('.folder-create').hidden")
    click(page, ".folder-close")
    page.wait_for("!dialog.open")


def test_welcome_open_folder_action(page):
    page.eval("view.overview.ready = true; clearSession()")
    page.wait_for("Boolean(document.querySelector('.welcome-open'))")
    click(page, ".welcome-open")
    page.wait_for("dialog.classList.contains('folder-picker') && dialog.open")
    click(page, ".folder-close")
    page.wait_for("!dialog.open")


def test_edited_path_cannot_select_or_create_in_the_previous_folder(page, tmp_path):
    target = tmp_path / "Other project"
    target.mkdir()
    click(page, "#add-project")
    page.wait_for("!dialog.querySelector('.folder-new').disabled")
    click(page, ".folder-new")
    page.eval("dialog.querySelector('.folder-path input').select()")
    page.call("Input.insertText", {"text": str(target)})
    assert page.eval("dialog.querySelector('.folder-actions .ink').disabled")
    assert page.eval("dialog.querySelector('.folder-new').disabled && dialog.querySelector('.folder-create').hidden")
    assert page.eval("dialog.querySelector('.folder-selected').title") != str(tmp_path)
    key(page, "Enter")
    page.wait_for("!dialog.querySelector('.folder-actions .ink').disabled")
    assert page.eval("dialog.querySelector('.folder-selected').title") == str(target)
    click(page, ".folder-actions .ink")
    page.wait_for("!dialog.open && view.cwd === " + json.dumps(str(target)))


def test_delayed_listing_does_not_overwrite_a_path_being_typed(page):
    hold_requests(page, "path.startsWith('/api/folders?')")
    click(page, "#add-project")
    page.wait_for("held.length === 1")
    page.eval("dialog.querySelector('.folder-path input').select()")
    page.call("Input.insertText", {"text": "unfinished path"})
    page.eval("held[0].resume()")
    assert page.eval("dialog.querySelector('.folder-path input').value") == "unfinished path"
    assert page.eval("dialog.querySelector('.folder-actions .ink').disabled")
    assert page.eval("!dialog.querySelector('.folder-list').hasAttribute('aria-busy')")
    click(page, ".folder-path button")
    page.wait_for("held.length === 2")
    page.eval("held[1].resume()")
    page.wait_for("dialog.querySelector('.folder-status').classList.contains('error')")
    assert page.eval("dialog.querySelector('.folder-actions .ink').disabled")


def test_select_folder_waits_for_creation_before_choosing_the_new_directory(page, tmp_path):
    hold_requests(page, "path === '/api/folders' && body")
    click(page, "#add-project")
    page.wait_for("!dialog.querySelector('.folder-new').disabled")
    click(page, ".folder-new")
    page.call("Input.insertText", {"text": "New project"})
    key(page, "Enter")
    page.wait_for("held.length === 1")
    assert page.eval("dialog.querySelector('.folder-actions .ink').disabled")
    page.eval("held[0].resume()")
    page.wait_for("!dialog.querySelector('.folder-actions .ink').disabled")
    assert page.eval("dialog.querySelector('.folder-selected').title") == str(tmp_path / "New project")
