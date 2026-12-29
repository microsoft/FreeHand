"""The browser's "add a project" picker: the machine's folders browsed through /api/browse, and the one added."""
from __future__ import annotations

import json
import threading

import pytest

import test_web_e2e as e2e
from browser_ui import click, key
from freehand import server


@pytest.fixture()
def page(tmp_path, isolated_home, chrome_binary):
    # The projects sit in their own folder: tmp_path itself holds the isolated FREEHAND_HOME, which the listing
    # would otherwise show beside them.
    work = tmp_path / "projects"
    (work / "proj-a").mkdir(parents=True)
    (work / "proj-b").mkdir()
    (work / "notes.txt").write_text("not a folder")
    page = e2e.CDPPage(chrome_binary)
    httpd, hub = server.make_server(tmp_path, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        page.navigate(server.address(httpd, hub))
        page.wait_for("Boolean(view.overview) && document.querySelector('#log .welcome') !== null")
        yield page
        assert not page.exceptions
    finally:
        page.close()
        httpd.shutdown()
        httpd.server_close()


def open_picker(page, start):
    page.eval("window.pickedDone = false; window.picked = null; void browseFolder(" + json.dumps(start)
              + ").then(value => { window.picked = value; window.pickedDone = true; })")
    page.wait_for("dialog.open && dialog.querySelector('.choices') && dialog.querySelector('input').value !== ''")


def test_picker_lists_folders_navigates_and_adds_the_one_shown(page, tmp_path):
    root = str((tmp_path / "projects").resolve())
    open_picker(page, root)
    # The folders to add a project to; notes.txt is not one, so the list leaves it out.
    assert page.eval("[...dialog.querySelectorAll('.choices button.folder')].map(b => b.textContent)") \
        == ["proj-a", "proj-b"]
    click(page, "dialog .choices button.folder")
    inside = str((tmp_path / "projects" / "proj-a").resolve())
    page.wait_for("dialog.querySelector('input').value === " + json.dumps(inside))
    page.wait_for("dialog.querySelectorAll('.choices button.folder').length === 0"
                  " && dialog.querySelector('.browse-empty') !== null")
    click(page, "dialog .row .btn.ink")
    page.wait_for("window.pickedDone")
    assert page.eval("window.picked") == inside


def test_picker_cancel_picks_nothing(page, tmp_path):
    open_picker(page, str((tmp_path / "projects").resolve()))
    click(page, "dialog .row .btn")
    page.wait_for("window.pickedDone")
    assert page.eval("window.picked") is None


def test_picker_goes_up_from_an_empty_folder(page, tmp_path):
    root = (tmp_path / "projects").resolve()
    open_picker(page, str(root / "proj-a"))
    click(page, "dialog .choices button.up")
    page.wait_for("dialog.querySelector('input').value === " + json.dumps(str(root))
                  + " && dialog.querySelectorAll('.choices button.folder').length === 2")


def test_picker_typed_path_goes_and_a_bad_one_says_so(page, tmp_path):
    root = (tmp_path / "projects").resolve()
    open_picker(page, str(root))
    page.eval("dialog.querySelector('input').value = " + json.dumps(str(root / "nope"))
              + "; dialog.querySelector('input').focus()")
    key(page, "Enter")
    page.wait_for("dialog.querySelector('.browse-error') !== null")
    assert "does not exist" in page.eval("dialog.querySelector('.browse-error').textContent")
    assert page.eval("dialog.open")                        # the dialog stays: the path can still be fixed
    page.eval("dialog.querySelector('input').value = " + json.dumps(str(root / "proj-b")))
    key(page, "Enter")
    page.wait_for("dialog.querySelector('input').value === " + json.dumps(str(root / "proj-b"))
                  + " && !dialog.querySelector('.browse-error')")


def test_add_project_opens_the_folder_chosen(page, tmp_path):
    work = (tmp_path / "projects").resolve()
    page.eval("view.cwd = " + json.dumps(str(work)) + "; void addProject()")
    page.wait_for("dialog.open && dialog.querySelector('input').value !== ''")
    click(page, "dialog .choices button.folder")          # proj-a: the listing is alphabetical
    page.wait_for("dialog.querySelector('input').value === " + json.dumps(str(work / "proj-a")))
    click(page, "dialog .row .btn.ink")                   # once the folder shown is proj-a, Add takes it
    page.wait_for("view.cwd === " + json.dumps(str(work / "proj-a")))
