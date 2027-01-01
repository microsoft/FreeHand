"""Explicit project folder grants for reply files, independent of @ completion."""
from __future__ import annotations

import base64
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import urlopen

import pytest

from freehand import control, server, session
from test_server import Client
import test_web_e2e as e2e

chrome_page = e2e.chrome_page

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    # Pytest's own temp tree must not make every test file allowed by the default temporary-folder root.
    allowed = tmp_path / "default-temp"
    allowed.mkdir()
    monkeypatch.setattr(server.tempfile, "gettempdir", lambda: str(allowed))
    real_path = Path

    def scoped_path(raw):
        return real_path(allowed if raw == "/tmp" else raw)

    monkeypatch.setattr(server, "Path", scoped_path)
    monkeypatch.setattr(control, "Path", scoped_path)
    c = Client(tmp_path / "project")
    session.set_trust(c.hub.cwd, True)
    try:
        yield c
    finally:
        c.close()


def endpoint(sid, route, path):
    return f"/api/sessions/{sid}/{route}?path=" + quote(str(path), safe="")


def conversation(client, project=None):
    body = {} if project is None else {"cwd": str(project)}
    return client.request("/api/sessions", body)[1]["id"]


def add(client, folder, sid=None):
    location = {"session": sid} if sid else {"cwd": str(client.hub.cwd)}
    return client.request("/api/additional-directories", {**location, "path": str(folder)})


def access(client, folder, enabled, sid=None):
    location = {"session": sid} if sid else {"cwd": str(client.hub.cwd)}
    return client.request("/api/additional-directories",
                          {**location, "path": str(folder), "remove": False, "access": enabled})


def fetch(url):
    try:
        response = urlopen(url, timeout=5)
    except HTTPError as exc:
        response = exc
    with response:
        return response.status, response.read()


def test_completion_alone_denies_and_project_grant_spans_conversations_and_restart(client, tmp_path):
    shared = tmp_path / "home-shared"
    shared.mkdir()
    note = shared / "architecture.html"
    note.write_text("<h1>Architecture</h1>")
    image = shared / "pixel.png"
    image.write_bytes(PNG)
    first, second = conversation(client), conversation(client)
    other = tmp_path / "other-project"
    other.mkdir()
    session.set_trust(other, True)
    third = conversation(client, other)

    for sid in (first, second, third):
        assert client.request(endpoint(sid, "file-preview", note))[0] == 404
    assert add(client, shared)[0] == 200
    assert client.request(endpoint(first, "file-preview", note))[0] == 404
    assert client.request("/api/files?q=architecture")[1]["files"] == [shared.joinpath(note.name).as_posix()]

    status, data = access(client, shared, True, first)
    assert status == 200 and data["folders"] == [{"path": str(shared), "file_access": True}]
    for sid in (first, second):
        assert client.request(endpoint(sid, "file-preview", note))[1]["kind"] == "html"
        assert client.request(endpoint(sid, "file-info", note))[0] == 200
        assert client.raw(endpoint(sid, "download", note))[1] == note.read_bytes()
        assert client.raw(endpoint(sid, "file", image))[1] == PNG
        assert client.request(endpoint(sid, "pdf", note))[0] == 415
    assert client.request(endpoint(third, "file-preview", note))[0] == 404

    # Neither live Controllers nor a new server may cache authority after settings change.
    client.hub.controllers.clear()
    client.close()
    restarted = Client(tmp_path / "project")
    try:
        assert restarted.request(endpoint(second, "file-preview", note))[0] == 200
        assert restarted.request(endpoint(third, "file-preview", note))[0] == 404
        assert access(restarted, shared, False, second)[0] == 200
        for sid in (first, second):
            for route in ("file-preview", "file-info", "download", "file", "pdf"):
                assert restarted.request(endpoint(sid, route, note if route != "file" else image))[0] in (404, 415)
            assert restarted.request(f"/api/sessions/{sid}/file-action",
                                      {"path": str(note), "action": "open"})[0] == 404
        assert add(restarted, shared, second)[0] == 200  # already present: no new authority
        assert restarted.request(endpoint(first, "file-preview", note))[0] == 404
    finally:
        restarted.close()


def test_disable_and_remove_revoke_old_html_urls_and_every_file_route(client, tmp_path):
    shared = tmp_path / "site"
    shared.mkdir()
    page = shared / "index.html"
    page.write_text("<h1>Granted</h1>")
    (shared / "asset.css").write_text("h1 { color: green }")
    image = shared / "pixel.png"
    image.write_bytes(PNG)
    sid = conversation(client)
    add(client, shared)
    access(client, shared, True, sid)
    data = client.request(endpoint(sid, "file-preview", page))[1]
    url = data["preview_url"]
    base = url.rsplit("/", 1)[0] + "/"
    assert fetch(url) == (200, page.read_bytes())
    assert fetch(base + "asset.css")[0] == 200
    assert client.raw(endpoint(sid, "file", image))[1] == PNG

    access(client, shared, False, sid)
    for route, path in (("file-preview", page), ("file-info", page), ("download", page),
                        ("file", image), ("pdf", page)):
        assert client.request(endpoint(sid, route, path))[0] == 404
    assert client.request(f"/api/sessions/{sid}/file-action", {"path": str(page), "action": "browser"})[0] == 404
    assert fetch(url)[0] == 404 and fetch(base + "asset.css")[0] == 404

    access(client, shared, True, sid)
    url = client.request(endpoint(sid, "file-preview", page))[1]["preview_url"]
    assert fetch(url)[0] == 200
    assert client.request("/api/additional-directories",
                          {"session": sid, "path": str(shared), "remove": True})[0] == 200
    assert client.request(endpoint(sid, "file-preview", page))[0] == 404
    assert fetch(url)[0] == 404
    assert session.additional_folder_entries(client.hub.cwd) == []


def test_siblings_symlink_escapes_and_replaced_grant_do_not_expand_access(client, tmp_path):
    shared, outside, sibling = (tmp_path / name for name in ("shared", "outside", "shared-private"))
    for folder in (shared, outside, sibling):
        folder.mkdir()
    secret = outside / "secret.txt"
    secret.write_text("not granted")
    (sibling / "secret.txt").write_text("sibling")
    note = shared / "note.txt"
    note.write_text("granted")
    sid = conversation(client)
    add(client, shared)
    access(client, shared, True, sid)
    assert client.request(endpoint(sid, "file-preview", note))[0] == 200
    (shared / "escape.txt").symlink_to(secret)
    for path in (secret, sibling / "secret.txt", shared / "escape.txt"):
        for route in ("file-preview", "file-info", "download", "file", "pdf"):
            assert client.request(endpoint(sid, route, path))[0] == 404

    shared.rename(tmp_path / "original")
    shared.symlink_to(outside, target_is_directory=True)
    assert client.request(endpoint(sid, "file-preview", shared / "secret.txt"))[0] == 404
    assert client.request(endpoint(conversation(client), "file-preview", note))[0] == 404
    # Revocation uses the saved absolute spelling, not the replacement link's new target.
    assert access(client, shared, False, sid)[0] == 200
    assert session.file_access_directories(client.hub.cwd) == []


def test_malformed_grants_fail_closed(client, tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    note = shared / "note.txt"
    note.write_text("still denied")
    sid = conversation(client)
    add(client, shared)
    key = str(client.hub.cwd.resolve())
    for malformed in ("yes", [], {key: "yes"}, {key: []}, {key: {str(shared): 1}}):
        settings = session.read_settings()
        settings["additional_directory_file_access"] = malformed
        session.write_settings(settings)
        assert client.request(endpoint(sid, "file-preview", note))[0] == 404
    settings = session.read_settings()
    settings["additional_directory_file_access"] = {key: {str(shared): True}, "other": []}
    session.write_settings(settings)
    assert client.request(endpoint(sid, "file-preview", note))[0] == 200
    settings = session.read_settings()
    settings["additional_directories"] = "malformed"
    session.write_settings(settings)
    assert client.request(endpoint(sid, "file-preview", note))[0] == 404


@pytest.mark.parametrize("roots", [None, "bad", [None, 4, "relative", ""], {"path": str("/absolute")}])
def test_malformed_no_project_grants_fail_closed(client, tmp_path, roots):
    sid = client.request("/api/sessions", {"project": None})[1]["id"]
    metadata = client.hub.controller(sid).dir / "session.json"
    data = json.loads(metadata.read_text())
    data["file_access_directories"] = roots
    metadata.write_text(json.dumps(data))
    outside = tmp_path / "outside"
    outside.mkdir()
    note = outside / "note.txt"
    note.write_text("denied")
    assert client.request(endpoint(sid, "file-preview", note))[0] == 404


def test_no_project_grant_is_per_session_persistent_and_revocable(client, tmp_path):
    first = client.request("/api/sessions", {"project": None})[1]["id"]
    second = client.request("/api/sessions", {"project": None})[1]["id"]
    shared = tmp_path / "no-project-shared"
    shared.mkdir()
    note = shared / "note.txt"
    note.write_text("No project grant")
    for sid in (first, second):
        assert client.request(endpoint(sid, "file-preview", note))[0] == 404
    assert access(client, shared, True, first)[0] == 200
    assert client.request(endpoint(first, "file-preview", note))[1]["text"] == "No project grant"
    assert client.request(endpoint(second, "file-preview", note))[0] == 404
    client.hub.controllers.clear()
    assert client.request(endpoint(first, "file-preview", note))[0] == 200
    assert access(client, shared, False, first)[0] == 200
    assert client.request(endpoint(first, "file-preview", note))[0] == 404
    assert "file_access_directories" not in json.loads(
        (session.sessions_dir() / first / "session.json").read_text())


def test_grant_api_is_human_only_and_rejects_invalid_changes(client, tmp_path):
    sid = conversation(client)
    shared = tmp_path / "shared"
    shared.mkdir()
    add(client, shared)
    body = {"session": sid, "path": str(shared), "remove": False, "access": True}
    endpoint_url = "/api/additional-directories"
    assert client.request(endpoint_url, body, token=False)[0] == 403
    assert client.request(endpoint_url, body, headers={"Origin": "https://other.example"})[0] == 403
    for change in ({"path": None}, {"path": 4}, {"path": str(shared), "access": "true"},
                   {"path": str(shared), "access": True, "remove": "no"},
                   {"path": str(shared), "access": True, "remove": True},
                   {"path": str(tmp_path / "not-added"), "access": True}):
        assert client.request(endpoint_url, {"session": sid, **change})[0] == 400
    assert client.request(endpoint(sid, "file-preview", shared / "note.txt"))[0] == 404
    # A model-written link is only data; it cannot call this authenticated, origin-checked human endpoint.
    c = client.hub.controller(sid)
    c.agent.journal("assistant", text=f"[Model chosen]({shared / 'note.txt'})")
    assert session.file_access_directories(client.hub.cwd) == []



def test_legacy_project_session_uses_project_grants_not_no_project_fallback(client, tmp_path):
    sid = conversation(client)
    metadata = client.hub.controller(sid).dir / "session.json"
    data = json.loads(metadata.read_text())
    data.pop("project")
    data["file_access_directories"] = [str(tmp_path)]
    metadata.write_text(json.dumps(data))
    shared = tmp_path / "shared"
    shared.mkdir()
    note = shared / "note.txt"
    note.write_text("legacy project")
    assert client.request(endpoint(sid, "file-preview", note))[0] == 404
    add(client, shared)
    access(client, shared, True, sid)
    assert client.request(endpoint(sid, "file-preview", note))[0] == 200
    assert access(client, shared, False, sid)[0] == 200
    assert client.request(endpoint(sid, "file-preview", note))[0] == 404


def test_one_malformed_entry_invalidates_the_whole_saved_grant_list(client, tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    sid = conversation(client)
    add(client, first)
    add(client, second)
    access(client, first, True, sid)
    access(client, second, True, sid)
    key = str(client.hub.cwd.resolve())
    settings = session.read_settings()
    settings["additional_directory_file_access"][key][str(second)] = "yes"
    session.write_settings(settings)
    for folder in (first, second):
        note = folder / "note.txt"
        note.write_text("denied")
        assert client.request(endpoint(sid, "file-preview", note))[0] == 404


def test_terminal_allow_and_revoke_dir_are_explicit_human_commands(client, tmp_path):
    from fakes import FakeResponses
    from repl_driver import Driver, wait_until

    workspace, shared = tmp_path / "workspace", tmp_path / "shared"
    workspace.mkdir()
    shared.mkdir()
    (shared / "note.txt").write_text("CLI grant")
    srv = FakeResponses([])
    try:
        session.save_setting("api_base", srv.url)
        drv = Driver(session.create(workspace, interactive=True), workspace)
        try:
            drv.send(f"/add-dir {shared}\r")
            wait_until(lambda: session.additional_directories(workspace) == [shared.resolve()], what="added folder")
            drv.wait_idle()
            assert session.file_access_directories(workspace) == []
            drv.send(f"/allow-dir {shared}\r")
            wait_until(lambda: session.file_access_directories(workspace) == [shared.resolve()], what="allowed folder")
            drv.wait_idle()
            drv.send(f"/allow-dir {shared}\r")  # an explicit path is idempotent, not an accidental toggle
            drv.wait_idle()
            assert session.file_access_directories(workspace) == [shared.resolve()]
            drv.send(f"/revoke-dir {shared}\r")
            wait_until(lambda: not session.file_access_directories(workspace), what="revoked folder")
            drv.wait_idle()
            assert session.additional_directories(workspace) == [shared.resolve()]
        finally:
            drv.quit()
        assert not srv.requests
    finally:
        srv.close()


def test_project_file_access_dialog_in_real_browser(client, tmp_path, chrome_page):
    """The person, not a model link, allows a folder and immediately revokes it in Web/Desktop's shared page."""
    assert isinstance(chrome_page, e2e.CDPPage)
    shared = tmp_path / "browser-shared"
    shared.mkdir()
    note = shared / "note.md"
    note.write_text("Granted in the browser")
    sid = conversation(client)
    add(client, shared)
    c = client.hub.controller(sid)
    c.agent.journal("assistant", text=f"[Shared note]({note})")
    c.mine()
    page = chrome_page
    page.navigate(server.address(client.httpd, client.hub))
    page.eval(f"openSession({json.dumps(sid)})")
    page.wait_for("Boolean(view.state) && Boolean(log.querySelector('.file-open'))")
    page.eval("document.querySelector('.file-open').click()")
    page.wait_for("Boolean(document.querySelector('.preview-error'))")
    page.eval("document.getElementById('more').click()")
    page.wait_for("[...document.querySelectorAll('.pop button')].some(b => b.textContent === 'More actions…')")
    page.eval("[...document.querySelectorAll('.pop button')].find(b => b.textContent === 'More actions…').click()")
    page.wait_for("[...document.querySelectorAll('.pop button')].some(b => b.textContent === 'File access…')")
    page.eval("[...document.querySelectorAll('.pop button')].find(b => b.textContent === 'File access…').click()")
    page.wait_for("Boolean(document.querySelector('dialog[open]'))")
    assert page.eval("document.querySelector('dialog[open]').textContent.includes('@ completion only')")
    page.eval("[...document.querySelectorAll('dialog[open] button')]"
              ".find(b => b.textContent.includes('" + str(shared) + "')).click()")
    page.wait_for("[...document.querySelectorAll('dialog[open] button')]"
                  ".some(b => b.textContent === 'Allow access')")
    page.eval("[...document.querySelectorAll('dialog[open] button')].find(b => b.textContent === 'Allow access').click()")
    page.wait_for("document.getElementById('toasts').textContent.includes('allowed across this project')")
    page.eval("document.querySelector('.file-open').click()")
    page.wait_for("activeFile?.data?.text === 'Granted in the browser'")
    page.eval("closeDrawer()")
    page.eval("document.getElementById('more').click()")
    page.wait_for("[...document.querySelectorAll('.pop button')].some(b => b.textContent === 'More actions…')")
    page.eval("[...document.querySelectorAll('.pop button')].find(b => b.textContent === 'More actions…').click()")
    page.wait_for("[...document.querySelectorAll('.pop button')].some(b => b.textContent === 'File access…')")
    page.eval("[...document.querySelectorAll('.pop button')].find(b => b.textContent === 'File access…').click()")
    page.wait_for("document.querySelector('dialog[open]')?.textContent.includes('File access allowed')")
    page.eval("[...document.querySelectorAll('dialog[open] button')]"
              ".find(b => b.textContent.includes('" + str(shared) + "')).click()")
    page.wait_for("[...document.querySelectorAll('dialog[open] button')]"
                  ".some(b => b.textContent === 'Revoke access')")
    page.eval("[...document.querySelectorAll('dialog[open] button')].find(b => b.textContent === 'Revoke access').click()")
    page.wait_for("document.getElementById('toasts').textContent.includes('File access revoked')")
    assert client.request(endpoint(sid, "file-preview", note))[0] == 404
    assert not page.exceptions


def test_preview_offers_only_an_existing_search_folder_and_opens_after_consent(client, tmp_path, chrome_page):
    shared = tmp_path / 'reference'
    narrow = shared / 'notes'
    narrow.mkdir(parents=True)
    note = narrow / 'sample.md'
    note.write_text('Project notes')
    sid = conversation(client)
    route = endpoint(sid, 'file-preview', note)
    assert 'search_folder' not in client.request(route)[1]
    add(client, shared)
    add(client, narrow)
    status, error = client.request(route)
    assert status == 404 and error['search_folder'] == str(narrow)
    assert 'search_folder' not in client.request(endpoint(sid, 'download', note))[1]
    outside = tmp_path / 'private.md'
    outside.write_text('Other notes')
    link = narrow / 'link.md'
    link.symlink_to(outside)
    assert 'search_folder' not in client.request(endpoint(sid, 'file-preview', link))[1]
    page = chrome_page
    page.navigate(server.address(client.httpd, client.hub))
    page.eval(f'openSession({json.dumps(sid)})')
    page.wait_for('Boolean(view.session)')
    page.eval(f'previewFile(view.session, {json.dumps(str(note))})')
    page.wait_for("Boolean(document.querySelector('.allow-preview-folder'))")
    assert page.eval("document.querySelector('.preview-unavailable .raw').textContent") == str(narrow)
    assert client.request(route)[0] == 404
    page.eval("document.querySelector('.allow-preview-folder').click()")
    page.wait_for("activeFile?.data?.text === 'Project notes'")
    assert session.file_access_directories(client.hub.cwd) == [narrow]
    assert client.request(endpoint(sid, 'file-preview', link))[0] == 404
    assert not page.exceptions


def test_named_folder_commands_confirm_only_requested_action(client, chrome_page, tmp_path):
    from browser_ui import click, key

    shared = tmp_path / 'Shared folder'
    shared.mkdir()
    note = shared / 'sales.md'
    note.write_text('Sales')
    sid = conversation(client)
    add(client, shared)
    access(client, shared, True)
    page = chrome_page
    page.navigate(server.address(client.httpd, client.hub))
    page.eval(f'openSession({json.dumps(sid)})')
    page.wait_for('Boolean(view.state)')

    def command(verb, confirm):
        click(page, '#input')
        page.call('Input.insertText', {'text': f'/{verb}-dir {shared}'})
        key(page, 'Enter')
        page.wait_for("!!document.querySelector('dialog[open]')")
        assert str(shared) in page.eval("document.querySelector('dialog[open]').innerText")
        label = verb.capitalize() + ' access'
        buttons = "[...document.querySelectorAll('dialog[open] button')]"
        assert page.eval(f"{buttons}.map(b => b.textContent)").count(label) == 1
        if confirm:
            page.eval(f"{buttons}.find(b => b.textContent === '{label}').click()")
        else:
            key(page, 'Escape')
        page.wait_for("!document.querySelector('dialog[open]')")

    url = endpoint(sid, 'file-preview', note)
    command('revoke', False)
    assert client.request(url)[0] == 200
    command('revoke', True)
    page.wait_for("$('toasts').textContent.includes('File access revoked')")
    assert client.request(url)[0] == 404
    command('allow', True)
    page.wait_for("$('toasts').textContent.includes('allowed across this project')")
    assert client.request(url)[0] == 200
    assert not page.exceptions
