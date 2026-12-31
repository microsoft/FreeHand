"""Reply files in registered Git worktrees, without granting access to neighbouring directories."""
from __future__ import annotations

import os
import base64
import json
import subprocess
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import quote

import pytest

from freehand import control, server, session, workbench
from browser_ui import click, review_screenshots
from repl_driver import wait_until
from test_gitflow import repo
from test_server import Client
import test_web_e2e as e2e
import test_web_files as files
from test_workbench import git

chrome_page = e2e.chrome_page
launches = files.launches
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=")


@pytest.fixture()
def project(tmp_path, monkeypatch):
    # Test files live in pytest's temp tree; do not let the existing temp allowance mask a worktree denial.
    allowed_temp = tmp_path / "allowed-temp"
    allowed_temp.mkdir()
    monkeypatch.setattr(server.tempfile, "gettempdir", lambda: str(allowed_temp))

    def scoped_path(raw):
        return Path(allowed_temp if raw == "/tmp" else raw)

    monkeypatch.setattr(server, "Path", scoped_path)
    monkeypatch.setattr(control, "Path", scoped_path)
    session.save_setting("model", "demo-model")
    client = Client(tmp_path / "project")
    repo(client.hub.cwd)
    session.set_trust(client.hub.cwd, True)
    sid = client.request("/api/sessions", {})[1]["id"]
    try:
        yield client, sid
    finally:
        client.hub.html_previews.close()
        client.close()


def add_worktree(client, target, branch="release-demo"):
    git(client.hub.cwd, "worktree", "add", "-b", branch, str(target))
    notes = target / "docs" / "release notes 中文.md"
    notes.parent.mkdir()
    notes.write_bytes("# Release notes\n\nPrepared in an isolated worktree.\n".encode("utf-8"))  # no \r\n on Windows
    return notes


def endpoint(sid, route, path):
    return f"/api/sessions/{sid}/{route}?path=" + quote(str(path), safe="")


def test_session_relative_links_survive_reload_and_use_the_same_file_for_actions(project, launches):
    client, sid = project
    report = client.hub.controller(sid).dir / "report.md"
    report.write_bytes(b"# Session report")
    raw = f"../{sid}/report.md"
    client.hub.controllers.pop(sid)
    for link in (raw, "report.md", "./report.md"):
        status, data = client.request(endpoint(sid, "file-preview", link))
        assert status == 200, data
        assert data["text"] == "# Session report" and data["path"] == str(report.resolve())
    assert client.request(endpoint(sid, "file-info", raw))[1]["path"] == str(report.resolve())
    assert client.raw(endpoint(sid, "download", raw))[1] == report.read_bytes()
    for action in ("open", "editor", "reveal"):
        assert client.request(f"/api/sessions/{sid}/file-action", {"path": raw, "action": action})[0] == 200
        assert launches[-1][0][-1] == str(report.resolve())


def test_saved_session_relative_markdown_opens_in_preview(project, chrome_page):
    client, sid = project
    c = client.hub.controller(sid)
    (c.dir / "report.md").write_bytes(b"# Session report")
    c.agent.journal("user", text="Show me the report.")
    c.agent.journal("assistant", text=f"[Read report](../{sid}/report.md)")
    c.mine()
    client.hub.controllers.pop(sid)
    page = chrome_page
    page.navigate(server.address(client.httpd, client.hub))
    page.eval(f"openSession({json.dumps(sid)})")
    page.wait_for("Boolean(log.querySelector('.file-open'))")
    click(page, ".file-open")
    page.wait_for("document.querySelector('.preview-markdown h1')?.textContent === 'Session report'")


def test_session_relative_media_and_project_precedence(project):
    client, sid = project
    folder = client.hub.controller(sid).dir / "reports"
    folder.mkdir()
    (folder / "chart.png").write_bytes(PNG)
    assert client.raw(endpoint(sid, "file", "reports/chart.png"))[1] == PNG
    pdf = folder / "chart.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF")
    assert client.raw(endpoint(sid, "pdf", "reports/chart.pdf"))[1] == pdf.read_bytes()
    (folder / "chart.html").write_bytes(b"<h1>Chart</h1>")
    assert client.request(endpoint(sid, "file-preview", "reports/chart.html"))[1]["preview_url"]
    local = client.hub.cwd / "reports"
    local.mkdir()
    (local / "chart.png").write_bytes(b"not an image")
    assert client.raw(endpoint(sid, "download", "reports/chart.png"))[1] == b"not an image"
    assert client.request(endpoint(sid, "file", "reports/chart.png"))[0] == 404


def test_session_fallback_only_accepts_plain_descendants_or_the_current_session_prefix(project):
    client, sid = project
    folder = client.hub.controller(sid).dir
    reports = folder / "reports"
    reports.mkdir()
    (reports / "report.md").write_bytes(b"Session report")
    for prefix in ("", f"../{sid}/"):
        link = prefix + "reports/report.md"
        assert client.raw(endpoint(sid, "download", link))[1] == b"Session report"
        for parent in ("..", "%2E%2E"):
            link = prefix + f"reports/{parent}/reports/report.md"
            assert client.request(endpoint(sid, "file-preview", link))[0] == 404


def test_session_fallback_never_leaves_this_session_or_guesses_by_name(project, launches):
    client, sid = project
    folder = client.hub.controller(sid).dir
    other = client.request("/api/sessions", {})[1]["id"]
    outside = client.hub.controller(other).dir / "report.md"
    outside.write_bytes(b"Other session")
    (folder / "report.md").write_bytes(b"Same name")
    (folder / "alias.md").symlink_to(outside)
    # Even an otherwise permitted project file cannot be reached through a session fallback.
    (folder / "project.md").symlink_to(client.hub.cwd / "a.txt")
    for link in (f"../{other}/report.md", "alias.md", "project.md", "missing/report.md", client.hub.cwd / "report.md"):
        for route in ("file-preview", "file-info", "download"):
            assert client.request(endpoint(sid, route, link))[0] == 404
        assert client.request(f"/api/sessions/{sid}/file-action", {"path": str(link), "action": "reveal"})[0] == 404
    assert not launches


def test_worktree_file_links_preview_download_and_reload(project, tmp_path, launches):
    client, sid = project
    notes = add_worktree(client, tmp_path / "release worktree 中文")
    for raw in (str(notes), notes.as_uri(), "../release worktree 中文/docs/" + notes.name):
        status, data = client.request(endpoint(sid, "file-preview", raw))
        assert status == 200, data
        assert data["text"] == notes.read_text(encoding="utf-8")
        assert data["path"] == str(notes.resolve())
    assert client.request(endpoint(sid, "file-info", notes))[0] == 200
    assert client.raw(endpoint(sid, "download", notes))[1] == notes.read_bytes()
    assert not launches
    assert client.request(f"/api/sessions/{sid}/file-action",
                          {"path": str(notes), "action": "open"})[0] == 200
    assert launches[-1][0] == ["/usr/bin/open", str(notes)]
    client.hub.controllers.pop(sid)
    assert client.request(endpoint(sid, "file-preview", notes))[0] == 200


def test_worktree_images_use_the_same_boundary(project, tmp_path):
    client, sid = project
    notes = add_worktree(client, tmp_path / "release")
    image = notes.with_suffix(".png")
    image.write_bytes(PNG)
    headers, body = client.raw(endpoint(sid, "file", image))
    assert body == PNG and headers["Content-Type"] == "image/png"
    assert client.request(endpoint(sid, "file", notes))[0] == 404


def test_unrelated_repositories_parent_paths_and_symlink_escapes_stay_blocked(project, tmp_path, launches):
    client, sid = project
    notes = add_worktree(client, tmp_path / "release")
    other = tmp_path / "unrelated"
    other.mkdir()
    repo(other)
    secret = other / "private.md"
    secret.write_text("Private demo file", encoding="utf-8")
    (tmp_path / "private.md").write_text("Outside the worktree", encoding="utf-8")
    alias = notes.parent / "escape.md"
    alias.symlink_to(secret)
    prefix = tmp_path / "release-other"
    prefix.mkdir()
    (prefix / "private.md").write_text("Not the release worktree", encoding="utf-8")
    for path in (secret, alias, notes.parent / "../../private.md", prefix / "private.md"):
        for route in ("file-preview", "file-info", "download", "file", "pdf"):
            status, data = client.request(endpoint(sid, route, path))
            assert status == 404, data
        assert client.request(f"/api/sessions/{sid}/file-action", {"path": str(path), "action": "open"})[0] == 404
    assert not launches


def test_external_file_can_only_be_revealed_by_its_explicit_path(project, tmp_path, launches, monkeypatch):
    client, sid = project
    monkeypatch.setenv("USERPROFILE" if os.name == "nt" else "HOME", str(tmp_path.resolve()))
    file = tmp_path.resolve() / "Downloads" / "评审稿 (final).md"
    file.parent.mkdir()
    file.write_text("External document", encoding="utf-8")
    at = f"/api/sessions/{sid}/file-action"
    for route in ("file-info", "file-preview", "download", "file", "pdf"):
        status, error = client.request(endpoint(sid, route, file))
        assert status == 404
        assert ("location" in error) == (route == "file-info")
    for name in (file.name, "missing.md"):
        status, data = client.request(endpoint(sid, "file-info", "~/Downloads/" + name))
        assert status == 404
        assert data["location"] == {"name": name, "path": str(file.parent / name), "reveal_label": "Show in Finder"}
    for action in ("open", "preview", "browser", "editor"):
        status, error = client.request(at, {"path": str(file), "action": action})
        assert status == 404 and "location" not in error
    alias = client.hub.cwd / "alias.md"
    alias.symlink_to(file)
    indirect = (alias, "../Downloads/" + file.name, client.hub.cwd / ".." / "Downloads" / file.name)
    for path in indirect:
        status, error = client.request(endpoint(sid, "file-info", path))
        assert status == 404 and "location" not in error
    for path in (*indirect, file.parent / "missing.zip", file.parent, "file://remote/a.zip"):
        assert client.request(at, {"path": str(path), "action": "reveal"})[0] in (400, 404)
    body = {"path": file.as_uri(), "action": "reveal"}
    assert client.request(at, body, token=False)[0] == 403
    assert not launches
    assert client.request(at, body) == (200, {"ok": True})
    assert [args for args, _ in launches] == [["/usr/bin/open", "-R", str(file)]]


@pytest.mark.parametrize("platform", ["darwin", "win32", "linux"])
def test_external_reveal_only_uses_the_file_manager(project, tmp_path, launches, monkeypatch, platform):
    client, sid = project
    archive = tmp_path.resolve() / "External file.zip"
    archive.touch()
    commands = {"darwin": ["/usr/bin/open", "-R", str(archive)],
                "win32": f'explorer.exe /select,"{archive}"', "linux": ["xdg-open", str(archive.parent)]}
    check = Mock(wraps=server.safepath.check_within)
    monkeypatch.setattr(server.safepath, "check_within", check)
    info = Mock(wraps=server.linked_file_info)
    opener = Mock(wraps=server.linked_file_action)
    run = Mock(wraps=server.run_file_command)
    original_run = subprocess.run

    def record(args, **kwargs):
        if isinstance(args, str):
            launches.append((args, kwargs))
            return subprocess.CompletedProcess(args, 0)
        return original_run(args, **kwargs)

    monkeypatch.setattr(server.subprocess, "run", record)
    monkeypatch.setattr(server.sys, "platform", platform)
    monkeypatch.setattr(server, "linked_file_info", info)
    monkeypatch.setattr(server, "linked_file_action", opener)
    monkeypatch.setattr(server, "run_file_command", run)
    at = f"/api/sessions/{sid}/file-action"
    assert client.request(at, {"path": str(archive), "action": "reveal"})[0] == 200
    # An explicit external filename never makes its parent a trusted directory.
    assert all(call.args[0] != archive.parent for call in check.call_args_list)
    info.assert_not_called()
    opener.assert_not_called()
    run.assert_called_once_with(archive, "reveal")
    assert [args for args, _ in launches] == [commands[platform]]
    assert not launches[0][1].get("shell")


def test_external_zip_menu_offers_only_reveal_and_copy(project, tmp_path, launches, chrome_page):
    client, sid = project
    archive = tmp_path.resolve() / "Downloads" / "FreeHand Mac.zip"
    archive.parent.mkdir()
    archive.touch()
    c = client.hub.controller(sid)
    c.agent.journal("user", text="Package the project for another Mac.")
    c.agent.journal("assistant", text=f"Ready in Downloads: [{archive.name}]({archive.as_uri()})")
    c.mine()
    page = chrome_page
    page.navigate(server.address(client.httpd, client.hub))
    page.eval(f"openSession({json.dumps(sid)})")
    page.wait_for("Boolean(log.querySelector('.file-open'))")
    page.eval("navigator.clipboard.writeText = async text => { window.copiedPath = text; }")
    page.eval("log.querySelector('.file-more').click()")
    page.wait_for("Boolean(document.querySelector('.pop, .toast-message'))")
    items = page.eval("[...document.querySelectorAll('.pop button')].map(b => b.textContent)")
    assert items == ["Show in Finder", "Copy path"]
    click(page, ".pop button:last-of-type")
    assert page.eval("window.copiedPath") == str(archive)
    assert not launches
    page.eval("log.querySelector('.file-open').dispatchEvent(new MouseEvent('contextmenu', "
              "{bubbles: true, cancelable: true}))")
    page.wait_for("Boolean(document.querySelector('.pop button'))")
    click(page, ".pop button:first-of-type")
    wait_until(lambda: len(launches) == 1, what="explicit reveal request")
    assert launches[0][0] == ["/usr/bin/open", "-R", str(archive)]
    assert not page.exceptions


def test_removed_worktree_is_not_kept_in_an_allowlist(project, tmp_path):
    client, sid = project
    notes = add_worktree(client, tmp_path / "release")
    assert client.request(endpoint(sid, "file-preview", notes))[0] == 200
    git(client.hub.cwd, "worktree", "remove", "--force", str(notes.parents[1]))
    notes.parent.mkdir(parents=True)
    notes.write_text("A different folder at the old location", encoding="utf-8")
    assert client.request(endpoint(sid, "file-preview", notes))[0] == 404


def test_stale_registration_does_not_authorize_replaced_directory(project, tmp_path):
    client, sid = project
    notes = add_worktree(client, tmp_path / "release")
    (notes.parents[1] / ".git").unlink()
    repo(notes.parents[1])
    assert client.request(endpoint(sid, "file-preview", notes))[0] == 404


def test_replaced_worktree_symlink_does_not_authorize_another_repository(project, tmp_path):
    client, sid = project
    notes = add_worktree(client, tmp_path / "release")
    target = tmp_path / "unrelated"
    notes.parents[1].rename(target)
    (target / ".git").unlink()
    repo(target)
    (tmp_path / "release").symlink_to(target, target_is_directory=True)
    assert client.request(endpoint(sid, "file-preview", notes))[0] == 404


def test_a_git_pointer_without_registration_is_not_a_worktree(project, tmp_path):
    client, sid = project
    notes = add_worktree(client, tmp_path / "release")
    fake = tmp_path / "fake-worktree"
    fake.mkdir()
    (fake / ".git").write_bytes((notes.parents[1] / ".git").read_bytes())
    secret = fake / "private.md"
    secret.write_text("Not registered in the project", encoding="utf-8")
    assert client.request(endpoint(sid, "file-preview", secret))[0] == 404


def test_pdf_and_html_previews_use_the_worktree_boundary(project, tmp_path):
    client, sid = project
    notes = add_worktree(client, tmp_path / "release")
    pdf = notes.with_suffix(".pdf")
    pdf.write_bytes(b"%PDF-1.4\n%%EOF")
    assert client.request(endpoint(sid, "file-preview", pdf))[1]["kind"] == "pdf"
    assert client.raw(endpoint(sid, "pdf", pdf))[1] == pdf.read_bytes()
    html = notes.with_suffix(".html")
    html.write_text("<h1>Worktree demo</h1>", encoding="utf-8")
    status, data = client.request(endpoint(sid, "file-preview", html))
    assert status == 200 and data["kind"] == "html" and data["preview_url"]


def test_new_worktrees_are_discovered_without_restarting_the_session(project, tmp_path):
    client, sid = project
    target = tmp_path / "new-worktree"
    assert client.request(endpoint(sid, "file-preview", target / "a.txt"))[0] == 404
    notes = add_worktree(client, target)
    assert client.request(endpoint(sid, "file-preview", notes))[0] == 200


def test_current_workdir_not_server_launch_directory_owns_worktrees(project, tmp_path):
    client, sid = project
    notes = add_worktree(client, tmp_path / "release")
    other = tmp_path / "other-project"
    other.mkdir()
    repo(other)
    target = tmp_path / "other-worktree"
    git(other, "worktree", "add", "-b", "other", str(target))
    file = target / "a.txt"
    client.hub.controller(sid).agent.cfg["workdir"] = str(other)
    assert client.request(endpoint(sid, "file-preview", notes))[0] == 404
    assert client.request(endpoint(sid, "file-preview", file))[0] == 200


def test_worktree_session_can_preview_another_worktree(project, tmp_path):
    client, sid = project
    notes = add_worktree(client, tmp_path / "release")
    second = add_worktree(client, tmp_path / "review", "review-demo")
    client.hub.controller(sid).agent.cfg["workdir"] = str(second.parent)
    assert client.request(endpoint(sid, "file-preview", notes))[0] == 200
    # Starting in a subdirectory does not grant the rest of that same working tree.
    assert client.request(endpoint(sid, "file-preview", second.parents[1] / "a.txt"))[0] == 404


def test_git_failure_keeps_local_previews_and_refuses_external_files(project, tmp_path, monkeypatch):
    client, sid = project
    notes = add_worktree(client, tmp_path / "release")

    def unavailable(*args, **kwargs):
        raise workbench.WorkbenchError("Git is unavailable")

    monkeypatch.setattr(workbench, "git", unavailable)
    assert client.request(endpoint(sid, "file-preview", "a.txt"))[0] == 200
    assert client.request(endpoint(sid, "file-preview", notes))[0] == 404


@pytest.mark.parametrize("desktop", [False, True])
def test_worktree_markdown_preview_and_context_actions(project, tmp_path, chrome_page, launches, desktop):
    client, sid = project
    notes = add_worktree(client, tmp_path / "release")
    notes.write_text(
        "# Release notes\n\n"
        "Prepared in an isolated Git worktree.\n\n"
        "## Review summary\n\n"
        "| Document | Status |\n| --- | --- |\n"
        "| Markdown report | Ready for review |\n| Supporting data | Ready to download |\n\n"
        "## Next steps\n\n"
        "- Review this document beside the conversation.\n"
        "- Right-click the link to open it in an app or show it in its folder.\n\n"
        "> Demo content only — no personal sessions or project data.\n", encoding="utf-8")
    c = client.hub.controller(sid)
    session.set_title(c.dir, "Review worktree documents")
    c.agent.journal("user", text="Show me the report prepared in the release worktree.")
    c.agent.journal("assistant", text=f"The report is ready for review.\n\n[Release notes](<{notes}>)")
    c.mine()
    page = chrome_page
    if desktop:
        page.call("Page.addScriptToEvaluateOnNewDocument", {"source": """
            window.freehandDesktop = {platform: 'darwin', lastFolder: async () => null,
                rememberFolder: () => {}, onCommand: () => {}, attention: () => {}};
        """})
    page.call("Emulation.setDeviceMetricsOverride", {
        "width": 1440, "height": 960, "deviceScaleFactor": 2, "mobile": False,
    })
    page.navigate(server.address(client.httpd, client.hub))
    page.eval(f"openSession({json.dumps(sid)})")
    page.wait_for("Boolean(log.querySelector('.file-open'))")
    click(page, ".file-open")
    page.wait_for("document.querySelector('.preview-markdown h1')?.textContent === 'Release notes'")
    assert not page.eval("Boolean(document.querySelector('.preview-unavailable'))")
    assert not launches
    variant = "desktop" if desktop else "web"
    review_screenshots(page, f"worktree-preview-{variant}")

    x, y = page.eval("""(() => {
        const box = document.querySelector('.file-open').getBoundingClientRect();
        return [box.x + box.width / 2, box.y + box.height / 2];
    })()""")
    for kind in ("mousePressed", "mouseReleased"):
        page.call("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": "right", "clickCount": 1})
    page.wait_for("Boolean(document.querySelector('.pop'))")
    menu = page.eval("[...document.querySelectorAll('.pop button')].map(b => b.textContent)")
    assert all(label in menu for label in ["Preview in sidebar", "Open with default app", "Show in Finder",
                                           "Download", "Copy path"])
    assert not launches
    review_screenshots(page, f"worktree-context-menu-{variant}")
    click(page, f".pop button:nth-of-type({menu.index('Show in Finder') + 1})")
    wait_until(lambda: len(launches) == 1, what="explicit reveal request")
    assert launches[-1][0] == ["/usr/bin/open", "-R", str(notes)]

    page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
    click(page, ".file-more")
    page.wait_for("Boolean(document.querySelector('.pop'))")
    click(page, f".pop button:nth-of-type({menu.index('Open with default app') + 1})")
    wait_until(lambda: len(launches) == 2, what="explicit default app request")
    assert launches[-1][0] == ["/usr/bin/open", str(notes)]
    assert not page.exceptions


@pytest.mark.parametrize("mode", ["truncated", "prunable", "bare"])
def test_incomplete_or_inactive_worktree_listings_do_not_grant_access(project, tmp_path, monkeypatch, mode):
    client, sid = project
    quote_mark = "'" if os.name == "nt" else '"'               # Windows has no file names with a double quote
    notes = add_worktree(client, tmp_path / f'release {quote_mark}quoted{quote_mark} 中文')
    assert client.request(endpoint(sid, "file-preview", notes))[0] == 200
    real_git = workbench.git

    def listing(cwd, *args, **kwargs):
        output = real_git(cwd, *args, **kwargs)
        if args == ("worktree", "list", "--porcelain", "-z"):
            if mode == "truncated":
                return output[:-1]
            return output.replace("\0\0", f"\0{mode}\0\0")
        return output

    monkeypatch.setattr(workbench, "git", listing)
    assert client.request(endpoint(sid, "file-preview", notes))[0] == 404


def test_worktree_session_can_preview_the_main_worktree(project, tmp_path):
    client, sid = project
    notes = add_worktree(client, tmp_path / "release")
    client.hub.controller(sid).agent.cfg["workdir"] = str(notes.parents[1])
    assert client.request(endpoint(sid, "file-preview", client.hub.cwd / "a.txt"))[0] == 200
