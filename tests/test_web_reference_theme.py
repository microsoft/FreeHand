"""The reference-style panels keep workspace controls inside the viewport and preserve existing navigation."""
from __future__ import annotations

import json

from browser_ui import click, key, review_screenshots
from test_web_message_identity import conversation
import test_web_timeline as timeline

page = timeline.page


def test_reference_surface_hierarchy(page):
    page.eval("applyTheme('light')")
    assert page.eval("getComputedStyle(document.body).backgroundColor") == "rgb(224, 229, 236)"
    assert page.eval("getComputedStyle($('side')).borderRadius") == "30px"
    assert page.eval("getComputedStyle($('side')).boxShadow") != "none"
    assert "inset" in page.eval("getComputedStyle(document.querySelector('.side-foot')).boxShadow")
    assert "inset" in page.eval("getComputedStyle($('new')).boxShadow")
    assert page.eval("getComputedStyle($('new')).color") == "rgb(8, 120, 76)"
    assert page.eval("getComputedStyle($('composer')).borderRadius") == "28px"
    assert page.eval("(() => { const r = $('side').getBoundingClientRect(); "
                     "return r.left === 18 && r.top === 18 && Math.abs(r.bottom - (innerHeight - 18)) < 1; })()")


def test_panel_gutters_survive_resize_and_sidebar_collapse(page):
    page.eval("document.querySelector('.resize-side').focus()")
    key(page, "Home")
    assert page.eval("Math.round($('side').getBoundingClientRect().width)") == 210
    assert page.eval("$('composer').getBoundingClientRect().right <= innerWidth - 18")
    key(page, "End")
    assert page.eval("Math.round($('side').getBoundingClientRect().width)") == 420
    click(page, "#hide-side")
    assert page.eval("$('app').classList.contains('noside')")
    assert page.eval("document.querySelector('main').getBoundingClientRect().left >= 18")
    click(page, "#menu")
    assert page.eval("!$('app').classList.contains('noside')")


def test_mobile_floating_sidebar_remains_tappable_and_inside_viewport(page):
    for width in [390, 320]:
        page.set_viewport(width, 740)
        click(page, "#menu")
        assert page.eval("$('app').classList.contains('nav')")
        assert page.eval("(() => { const r = $('side').getBoundingClientRect(); "
                         "return r.left === 12 && r.right <= innerWidth - 12 && r.top >= 12 && "
                         "r.bottom <= innerHeight - 12; })()")
        click(page, "#hide-side")
        assert page.eval("!$('app').classList.contains('nav')")
        assert page.eval("document.documentElement.scrollWidth <= innerWidth")
        assert page.eval("$('composer').getBoundingClientRect().bottom <= innerHeight")


def test_reference_preview_with_projects_and_chat(page, tmp_path):
    projects = [tmp_path / name for name in ["FreeHand", "exam proctor", "FINAL DSBA"]]
    for project in projects:
        project.mkdir()
        page.eval("api('/api/projects', {path:" + json.dumps(str(project)) + "})")
    page.eval("openFolder(" + json.dumps(str(projects[0])) + ")")
    page.eval("view.overview.ready = true; view.folded = new Set(view.overview.projects.map(p => p.path)); "
              "drawSessions(); clearSession()")
    page.set_viewport(1440, 900)
    review_screenshots(page, "reference-workspace-welcome")
    conversation(page)
    assert page.eval("log.querySelector('.say').getBoundingClientRect().right <= innerWidth")
    review_screenshots(page, "reference-workspace-chat")


def test_landscape_sidebar_keeps_projects_reachable(page):
    page.set_viewport(740, 360)
    click(page, "#menu")
    click(page, "#add-project")
    page.wait_for("dialog.open && !dialog.querySelector('.folder-new').disabled")
    click(page, ".folder-close")
    click(page, ".project-toggle")
    assert page.eval("document.querySelector('.project-conversations').hidden")
    click(page, "#settings")
    page.wait_for("dialog.open")


def test_wide_drawer_preserves_the_chat_width_including_panel_gaps(page):
    page.set_viewport(1440, 900)
    page.eval("document.querySelector('.resize-side').focus()")
    key(page, "End")
    page.eval("openDrawer('test', 'Details', [], []); document.querySelector('.resize-drawer').focus()")
    key(page, "End")
    for width in [1440, 1200, 820, 761]:
        page.set_viewport(width, 720)
        assert page.eval("document.querySelector('main').offsetWidth") >= 350
        assert page.eval("$('drawer').offsetWidth >= 340 && $('drawer').getBoundingClientRect().right <= innerWidth")
    page.set_viewport(1440, 900)
    click(page, "#hide-side")
    assert page.eval("document.querySelector('main').offsetWidth") >= 350


def test_resize_handle_reports_available_space_after_resizing_the_window(page):
    page.set_viewport(1440, 900)
    page.eval("openDrawer('test', 'Details', [], []); document.querySelector('.resize-drawer').focus()")
    key(page, "End")
    for width in (1440, 820):
        page.set_viewport(width, 720)
        assert page.eval("document.querySelector('main').offsetWidth") == 350
        handle = "document.querySelector('.resize-drawer')"
        page.wait_for(f"Number({handle}.getAttribute('aria-valuenow')) === $('drawer').offsetWidth", timeout=2)
        assert page.eval(f"Number({handle}.getAttribute('aria-valuemax')) === $('drawer').offsetWidth")


def test_conversation_header_is_a_floating_card_in_both_themes(page, tmp_path):
    from freehand import session
    from test_no_project import record

    project = tmp_path / "FreeHand"
    project.mkdir()
    chat = session.create(project.resolve(), interactive=True)
    record(chat, "A Friendly Greeting")
    page.eval("void openSession(" + json.dumps(chat.name) + ")")
    page.wait_for("view.session === " + json.dumps(chat.name) + " && $('title').textContent === 'A Friendly Greeting'")
    page.set_viewport(1440, 900)
    for theme in ('light', 'dark'):
        page.eval(f"applyTheme('{theme}')")
        assert page.eval("""(() => {
            const head = $('head'), r = head.getBoundingClientRect(), main = document.querySelector('main');
            const css = getComputedStyle(head);
            return r.left > main.getBoundingClientRect().left && r.right < main.getBoundingClientRect().right
              && css.backgroundColor === getComputedStyle(document.body).backgroundColor
              && css.boxShadow !== 'none' && parseFloat(css.borderRadius) >= 20;
        })()""")
    review_screenshots(page, 'conversation-floating-header')


def test_floating_header_keeps_long_titles_and_tools_inside_the_card(page):
    for width, height in ((1440, 900), (1000, 740), (390, 740), (320, 620)):
        page.set_viewport(width, height)
        page.eval("$('title').textContent = 'A very long conversation title '.repeat(12)")
        assert page.eval("""(() => {
            const head = $('head'), r = head.getBoundingClientRect(), title = $('title').getBoundingClientRect();
            const tools = document.querySelector('.head-tools').getBoundingClientRect();
            return head.scrollWidth <= head.clientWidth && r.left >= 0 && r.right <= innerWidth
              && title.right <= tools.left && tools.right < r.right
              && document.documentElement.scrollWidth <= innerWidth;
        })()""")
    page.set_viewport(1440, 900)
    page.eval("openDrawer('test', 'Details', [], []); $('app').style.setProperty('--drawer-width', '850px')")
    assert page.eval("$('head').getBoundingClientRect().right <= "
                     "document.querySelector('main').getBoundingClientRect().right")
    assert page.eval("$('head').scrollWidth <= $('head').clientWidth")


def test_floating_header_retains_edges_in_high_contrast(page):
    page.call('Emulation.setEmulatedMedia', {'features': [{'name': 'forced-colors', 'value': 'active'}]})
    assert page.eval("getComputedStyle($('head')).boxShadow") == 'none'
    assert page.eval("getComputedStyle($('head')).borderTopStyle") == 'solid'
