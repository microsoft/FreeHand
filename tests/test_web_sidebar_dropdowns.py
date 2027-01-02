"""Visible dropdown buttons control sidebar groups without opening chats or swallowing their actions."""
from __future__ import annotations

import json

from browser_ui import click, key, review_screenshots
from freehand import session
from test_no_project import record
import test_web_timeline as timeline

page = timeline.page


def populate(page, tmp_path):
    made = session.create(tmp_path, interactive=True)
    record(made, "Fix the layout")
    loose = session.create(None, interactive=True)
    record(loose, "Discuss ideas")
    page.eval("loadOverview()")
    page.wait_for("Boolean(document.querySelector('#project-list .project-conversations .row'))")
    return made.name


def test_projects_dropdown_controls_section_without_opening_a_chat(page, tmp_path):
    populate(page, tmp_path)
    toggle = "#projects .section-toggle"
    assert page.eval("document.querySelector('#projects .section-toggle')"
                     ".getAttribute('aria-controls')") == "project-list"
    click(page, toggle)
    assert page.eval("$('projects').classList.contains('folded') && !$('project-list').checkVisibility()")
    assert page.eval("document.querySelector('#projects .section-toggle').getAttribute('aria-expanded')") == "false"
    assert page.eval("document.querySelector('#projects .section-toggle')"
                     ".textContent") == "Projects"
    assert page.eval("view.session") is None
    click(page, toggle)
    assert page.eval("$('project-list').checkVisibility()")
    assert page.eval("document.querySelector('#projects .section-toggle').getAttribute('aria-expanded')") == "true"
    assert page.eval("view.session") is None
    click(page, "#conversations .section-toggle")
    assert page.eval("!$('conversation-list').checkVisibility()")
    assert page.eval("$('project-list').checkVisibility()")


def test_project_dropdown_controls_conversations_and_preserves_keyboard_focus(page, tmp_path):
    populate(page, tmp_path)
    toggle = "#project-list .project-toggle"
    controls = page.eval("document.querySelector('#project-list .project-toggle').getAttribute('aria-controls')")
    assert page.eval("document.getElementById(" + json.dumps(controls) + ").checkVisibility()")
    click(page, toggle)
    assert page.eval("!document.getElementById(" + json.dumps(controls) + ").checkVisibility()")
    assert page.eval("document.activeElement.matches('.project-toggle[aria-expanded=false]')")
    assert page.eval("view.session") is None
    key(page, "ArrowRight")
    assert page.eval("document.activeElement.matches('.project-toggle[aria-expanded=true]')")
    key(page, "ArrowLeft")
    assert page.eval("document.activeElement.matches('.project-toggle[aria-expanded=false]')")
    key(page, "Enter")
    assert page.eval("document.activeElement.matches('.project-toggle[aria-expanded=true]')")
    key(page, " ")
    assert page.eval("document.activeElement.matches('.project-toggle[aria-expanded=false]')")
    assert page.eval("view.session") is None
    page.eval("drawSessions()")
    assert page.eval("document.activeElement.matches('.project-toggle[aria-expanded=false]')")


def test_section_dropdown_keyboard_and_reload_restore_both_levels(page, tmp_path):
    populate(page, tmp_path)
    click(page, "#project-list .project-toggle")
    click(page, "#projects .section-toggle")
    page.eval("window.beforeReload = true")
    page.call("Page.reload")
    page.wait_for("!window.beforeReload && typeof view !== 'undefined' && Boolean(view.overview)")
    assert page.eval("document.querySelector('#projects .section-toggle').getAttribute('aria-expanded')") == "false"
    click(page, "#projects .section-toggle")
    assert page.eval("document.querySelector('.project-toggle').getAttribute('aria-expanded')") == "false"
    page.eval("document.querySelector('#projects .section-toggle').focus()")
    key(page, "ArrowLeft")
    assert page.eval("!$('project-list').checkVisibility()")
    key(page, "ArrowRight")
    assert page.eval("$('project-list').checkVisibility()")
    key(page, "Enter")
    assert page.eval("!$('project-list').checkVisibility()")
    key(page, " ")
    assert page.eval("$('project-list').checkVisibility()")


def test_dropdown_does_not_intercept_project_menu_or_open_folder(page, tmp_path):
    populate(page, tmp_path)
    click(page, "#project-list .project-toggle")
    click(page, "#project-list .proj-head [aria-label='Project menu']")
    page.wait_for("Boolean(document.querySelector('.pop'))")
    assert page.eval("document.querySelector('.project-toggle').getAttribute('aria-expanded')") == "false"
    assert page.eval("view.folded.has(view.cwd)")
    page.eval("closeMenus()")
    click(page, "#add-project")
    page.wait_for("dialog.open && dialog.classList.contains('folder-picker')")
    assert page.eval("!$('projects').classList.contains('folded')")
    assert page.eval("view.folded.has(view.cwd)")
    click(page, ".folder-close")


def test_dropdowns_stay_visible_and_leave_space_for_project_actions(page, tmp_path):
    populate(page, tmp_path)
    page.eval("view.overview.projects[0].name = 'A long project name '.repeat(12); drawSessions()")
    for width, height in [(1440, 900), (390, 740)]:
        page.set_viewport(width, height)
        if width < 600:
            page.eval("$('app').classList.add('nav'); drawSideButtons()")
        page.eval("document.querySelector('.project-toggle').focus()")
        assert page.eval("(() => { const h = document.querySelector('.proj-head'); "
                         "const n = h.querySelector('.name').getBoundingClientRect(), "
                         "d = h.querySelector('.project-toggle').getBoundingClientRect(), "
                         "f = h.querySelector('.fold-mark').getBoundingClientRect(), "
                         "t = h.querySelector('.tools').getBoundingClientRect(); "
                         "return d.right <= f.left && f.right <= n.left && n.right <= t.left && "
                         "t.right <= h.getBoundingClientRect().right; })()")
        assert page.eval("[...document.querySelectorAll('#sessions > section:not([hidden]) .sidebar-dropdown')]"
                         ".every(b => "
                         "b.checkVisibility() && getComputedStyle(b).opacity === '1')")
        review_screenshots(page, f"sidebar-dropdowns-{width}")


def test_arrow_keys_and_refresh_skip_folded_conversation_rows(page, tmp_path):
    populate(page, tmp_path)
    page.eval("view.overview.pinned = [view.overview.projects[0].sessions[0]]; drawSessions()")
    click(page, "#conversations .section-toggle")
    page.eval("document.querySelector('#pinned .row').focus()")
    key(page, "ArrowDown")
    assert page.eval("document.activeElement.matches('#projects .row')")
    page.eval("drawSessions()")
    assert page.eval("document.activeElement.matches('#projects .row')")
    key(page, "ArrowUp")
    assert page.eval("document.activeElement.matches('#pinned .row')")
    click(page, "#pinned .section-toggle")
    page.eval("document.querySelector('#projects .row').focus(); drawSessions()")
    assert page.eval("document.activeElement.matches('#projects .row')")
