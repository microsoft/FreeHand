"""Quiet sidebar surfaces keep the project tree legible without changing its dropdown interactions."""
from __future__ import annotations

import json

import pytest

from browser_ui import key, review_screenshots
import test_web_timeline as timeline

page = timeline.page


def sample_projects(page):
    page.eval("(() => { const base = view.cwd; view.overview.projects = "
              "['FreeHand', 'exam proctor', 'FINAL DSBA'].map((name, i) => ({name, "
              "path: i ? base + '/' + name : base, sessions: [], count: 0})); "
              "view.folded = new Set(view.overview.projects.map(p => p.path)); drawSessions(); })()")


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_sidebar_uses_quiet_controls_and_consistent_project_tree(page, theme):
    sample_projects(page)
    page.eval(f"applyTheme({json.dumps(theme)})")
    for width in [1440, 390]:
        page.set_viewport(width, 800)
        if width < 600:
            page.eval("$('app').classList.add('nav'); drawSideButtons()")
        assert page.eval("[...document.querySelectorAll('#projects .sidebar-dropdown')].every(b => "
                         "getComputedStyle(b).boxShadow === 'none' && "
                         "getComputedStyle(b).borderTopWidth === '0px')")
        assert page.eval("getComputedStyle($('add-project')).boxShadow") == "none"
        assert page.eval("(() => {const heads = [...document.querySelectorAll('.proj-head')]; "
                         "const xs = heads.map(h => h.querySelector('.name').getBoundingClientRect().left); "
                         "return xs.every(x => Math.abs(x - xs[0]) < 1) && heads.every(h => { "
                         "const d = h.querySelector('.project-toggle').getBoundingClientRect(), "
                         "f = h.querySelector('.fold-mark').getBoundingClientRect(), "
                         "n = h.querySelector('.name').getBoundingClientRect(); "
                         "return d.right <= f.left && f.right <= n.left; }); })()")
        assert page.eval("getComputedStyle(document.querySelector('.proj:not(.here) .proj-head')).boxShadow") == "none"
        shadow = page.eval("getComputedStyle(document.querySelector('.proj.here .proj-head')).boxShadow")
        assert "inset" in shadow and "20px" not in shadow
        assert page.eval("document.documentElement.scrollWidth <= innerWidth")
        review_screenshots(page, f"sidebar-refined-{width}")


def test_project_actions_do_not_move_the_dropdown_on_hover(page):
    sample_projects(page)
    page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 600, "y": 100})
    rect = page.eval("(() => {const r = document.querySelector('.project-toggle').getBoundingClientRect(); "
                     "return [r.left, r.top, r.width, r.height]})()")
    page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": rect[0] + 10, "y": rect[1] + 10})
    assert page.eval("(() => {const r = document.querySelector('.project-toggle').getBoundingClientRect(); "
                     "return [r.left, r.top, r.width, r.height]})()") == rect
    page.eval("document.querySelector('.project-toggle').focus()")
    key(page, "Tab")
    assert page.eval("document.activeElement.getAttribute('aria-label')") == "Project menu"
    assert page.eval("getComputedStyle(document.activeElement).outlineStyle") == "solid"


def test_touch_targets_keep_the_same_visual_order(page):
    sample_projects(page)
    page.set_viewport(390, 800)
    page.call("Emulation.setTouchEmulationEnabled", {"enabled": True})
    page.wait_for("matchMedia('(pointer: coarse)').matches")
    page.eval("$('app').classList.add('nav'); drawSideButtons()")
    assert page.eval("[...document.querySelectorAll('.project-toggle')].every(b => "
                     "b.getBoundingClientRect().width >= 28 && b.getBoundingClientRect().height >= 28)")
