"""Soft surfaces preserve theme selection, visible keyboard focus and narrow-screen controls."""
from __future__ import annotations

import json

import pytest

from browser_ui import click, key, review_screenshots
import test_web_timeline as timeline
import test_web_workbench as workbench

page = timeline.page
client = workbench.client
chrome_page = workbench.chrome_page


@pytest.mark.parametrize("theme,background", [("light", "rgb(224, 229, 236)"), ("dark", "rgb(36, 41, 51)")])
def test_neumorphic_surfaces_and_keyboard_focus(page, theme, background):
    page.eval(f"applyTheme({json.dumps(theme)})")
    assert page.eval("getComputedStyle(document.body).backgroundColor") == background
    assert page.eval("getComputedStyle(document.getElementById('composer')).boxShadow") != "none"
    assert shadow(page, "#attach") != "none"
    click(page, "#add-project")
    page.wait_for("!dialog.querySelector('.folder-new').disabled")
    assert page.eval("getComputedStyle(dialog).backgroundColor") == background
    assert "inset" in page.eval("getComputedStyle(dialog.querySelector('.folder-list')).boxShadow")
    assert "inset" in page.eval("getComputedStyle(dialog.querySelector('.folder-path input')).boxShadow")
    assert "inset" not in page.eval("getComputedStyle(dialog.querySelector('.folder-new')).boxShadow")
    assert page.eval("getComputedStyle(dialog.querySelector('.folder-actions .ink')).backgroundColor === "
                     "getComputedStyle(dialog.querySelector('.folder-mark')).color")
    click(page, ".folder-path input")
    key(page, "Tab")
    assert page.eval("document.activeElement.textContent") == "Go"
    assert page.eval("document.activeElement.matches(':focus-visible')")
    assert page.eval("getComputedStyle(document.activeElement).outlineStyle") == "solid"
    assert page.eval("getComputedStyle(document.activeElement).outlineWidth") == "2px"
    click(page, ".folder-close")
    page.wait_for("!dialog.open")


def test_system_theme_respects_explicit_light_override(page):
    page.call("Emulation.setEmulatedMedia", {
        "features": [{"name": "prefers-color-scheme", "value": "dark"}],
    })
    page.eval("applyTheme('system')")
    assert page.eval("getComputedStyle(document.body).backgroundColor") == "rgb(36, 41, 51)"
    page.eval("applyTheme('light')")
    assert page.eval("getComputedStyle(document.body).backgroundColor") == "rgb(224, 229, 236)"
    assert page.eval("getComputedStyle(document.getElementById('composer')).boxShadow") != "none"


def test_high_contrast_uses_borders_without_shadows(page):
    page.call("Emulation.setEmulatedMedia", {
        "features": [{"name": "forced-colors", "value": "active"}],
    })
    assert page.eval("matchMedia('(forced-colors: active)').matches")
    assert page.eval("getComputedStyle(document.getElementById('composer')).boxShadow") == "none"
    assert page.eval("getComputedStyle(document.getElementById('composer')).borderTopStyle") == "solid"
    click(page, "#add-project")
    page.wait_for("!dialog.querySelector('.folder-new').disabled")
    assert page.eval("getComputedStyle(dialog.querySelector('.folder-new')).borderTopWidth") == "1px"
    click(page, ".folder-close")
    page.wait_for("!dialog.open")


def test_neumorphic_welcome_and_conversation_layouts(page):
    page.eval("view.overview.ready = true; clearSession()")
    for width, height in [(1440, 900), (390, 740), (320, 620)]:
        page.set_viewport(width, height)
        assert page.eval("document.documentElement.scrollWidth <= innerWidth")
        assert page.eval("$('composer').getBoundingClientRect().right <= innerWidth")
        assert page.eval("$('composer').getBoundingClientRect().bottom <= innerHeight")
        review_screenshots(page, f"neumorphic-welcome-{width}")
    timeline.draw(page, timeline.history(2))
    assert page.eval("getComputedStyle(document.querySelector('.you')).boxShadow") != "none"
    review_screenshots(page, "neumorphic-conversation-mobile")


EDITOR = 'select[aria-label="Open files in"]'


def open_editor_settings(page):
    page.eval("view.overview.ready = true")
    click(page, "#settings")
    page.wait_for(f"Boolean(dialog.querySelector('{EDITOR}'))")
    page.eval(f"window.testEditor = dialog.querySelector('{EDITOR}')")


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_settings_dropdown_themes_the_open_picker_and_keeps_native_selection(page, theme):
    open_editor_settings(page)
    page.eval(f"applyTheme('{theme}')")
    assert page.eval("getComputedStyle(testEditor).backgroundColor === getComputedStyle(dialog).backgroundColor")
    assert page.eval("getComputedStyle(testEditor).boxShadow") != "none"
    if not page.eval("CSS.supports('appearance: base-select') && CSS.supports('selector(select::picker(select))')"):
        pytest.skip("This browser renders option lists outside the page")
    click(page, EDITOR)
    page.wait_for("testEditor.matches(':open')")
    assert page.eval("""(() => {
        const menu = getComputedStyle(testEditor, '::picker(select)');
        const selected = getComputedStyle(testEditor.selectedOptions[0]);
        return menu.appearance === 'base-select' && menu.backgroundColor === getComputedStyle(dialog).backgroundColor
          && menu.boxShadow !== 'none' && parseFloat(menu.borderRadius) > 0
          && getComputedStyle(testEditor).boxShadow.includes('inset') && selected.boxShadow.includes('inset')
          && selected.color !== getComputedStyle(testEditor.options[1]).color;
    })()""")
    key(page, "ArrowDown")
    key(page, "Escape")
    assert page.eval("dialog.open && !testEditor.matches(':open') && testEditor.value === 'code'")
    click(page, EDITOR)
    key(page, "ArrowDown")
    key(page, "Enter")
    page.wait_for("recall('freehand.editor') === 'cursor' && !testEditor.matches(':open')")
    click(page, EDITOR)
    click(page, EDITOR + ' option[value="zed"]')
    page.wait_for("recall('freehand.editor') === 'zed' && !testEditor.matches(':open')")


def test_settings_dropdown_fits_long_options_on_a_phone(page):
    open_editor_settings(page)
    page.set_viewport(320, 620)
    page.eval("testEditor.options[0].textContent = 'A-very-long-editor-name'.repeat(5)")
    assert page.eval("""(() => {
        const row = testEditor.closest('.card'), nav = dialog.querySelector('.settings-select');
        return row.scrollWidth <= row.clientWidth && nav.scrollHeight <= nav.clientHeight
          && testEditor.getBoundingClientRect().top >= row.querySelector('.what').getBoundingClientRect().bottom;
    })()""")
    if page.eval("getComputedStyle(testEditor).appearance === 'base-select'"):
        assert page.eval("testEditor.scrollWidth <= testEditor.clientWidth")
        click(page, EDITOR)
        page.wait_for("testEditor.matches(':open')")
        assert page.eval("""[...testEditor.options].every(option => {
            const r = option.getBoundingClientRect();
            return r.width > 0 && r.left >= 0 && r.right <= innerWidth && option.scrollWidth <= option.clientWidth;
        })""")


def test_forced_colors_keep_the_system_dropdown(page):
    page.call("Emulation.setEmulatedMedia", {"features": [{"name": "forced-colors", "value": "active"}]})
    open_editor_settings(page)
    assert page.eval("getComputedStyle(testEditor).appearance") == "auto"
    assert page.eval("getComputedStyle(testEditor).borderTopStyle") == "solid"


def shadow(page, selector, pseudo=None):
    node = f"document.querySelector({json.dumps(selector)})"
    return page.eval(f"getComputedStyle({node}, {json.dumps(pseudo)}).boxShadow")


def test_connection_picker_is_raised_and_keeps_provider_actions_accessible(page):
    page.set_viewport(1440, 900)
    page.eval("void openSettings('account', 'pick')")
    tile = '.service-tile[data-service="openai"]'
    page.wait_for(f"Boolean(dialog.querySelector('{tile}'))")
    assert page.eval("[...dialog.querySelectorAll('nav button')].every(button => "
                     "button.textContent && button.querySelector('svg[aria-hidden=true]'))")
    for theme in ('dark', 'light'):
        page.eval(f"applyTheme({json.dumps(theme)})")
        assert 'inset' in shadow(page, '.settings nav [aria-current="page"]')
        for selector in ('.settings nav', '.models-hero', '.models-hero .svc-mark', tile, '.settings-close'):
            surface = shadow(page, selector)
            assert surface != 'none' and 'inset' not in surface, selector
        assert 'inset' in shadow(page, tile + ' .svc-mark')
        assert page.eval("[...dialog.querySelectorAll('.service-tile')].every(tile => "
                         "getComputedStyle(tile).boxShadow !== 'none')")
    review_screenshots(page, 'settings-connections')
    for width in (1440, 830, 390, 320):
        page.set_viewport(width, 820)
        assert page.eval("""(() => {
            const pane = dialog.querySelector('.settings-page'), grid = pane.querySelector('.service-grid');
            return pane.scrollWidth <= pane.clientWidth && [...grid.children].every(tile => {
                const title = tile.querySelector('b');
                return tile.scrollWidth <= tile.clientWidth && title.scrollWidth <= title.clientWidth;
            });
        })()""")
    review_screenshots(page, 'settings-connections-mobile')
    page.eval(f"dialog.querySelector('{tile}').focus()")
    key(page, 'Tab')
    key(page, 'Tab', modifiers=8)
    assert page.eval(f"document.activeElement.matches('{tile}:focus-visible')")
    assert page.eval("getComputedStyle(document.activeElement).outlineStyle") == 'solid'
    key(page, 'Enter')
    page.wait_for("Boolean(dialog.querySelector('input[type=password]'))")
    assert 'inset' in shadow(page, '.settings input[type=password]')
    click(page, '.settings .back-link')
    page.wait_for(f"Boolean(dialog.querySelector('{tile}'))")
    click(page, '.settings-close')
    assert page.eval('!dialog.open')


def test_settings_controls_keep_depth_across_tab_changes(page):
    page.set_viewport(1440, 900)
    open_editor_settings(page)
    assert 'inset' in shadow(page, '.settings .switch')
    assert shadow(page, '.settings .switch', '::after') != 'none'
    assert shadow(page, '.settings .progress-setting', '::before') != 'none'
    review_screenshots(page, 'settings-general')
    click(page, 'nav [data-tab=appearance]')
    page.wait_for("Boolean(dialog.querySelector('.seg button.on'))")
    assert 'inset' in shadow(page, '.settings .seg')
    assert shadow(page, '.settings .seg button.on') != 'none'
    assert 'inset' in shadow(page, 'nav [data-tab=appearance]')
    assert shadow(page, 'nav [data-tab=defaults]') == 'none'
    review_screenshots(page, 'settings-appearance')
    click(page, 'nav [data-tab=usage]')
    page.wait_for("Boolean(dialog.querySelector('.usage-overview'))")
    assert shadow(page, '.settings .usage-overview') != 'none'
    click(page, '.settings-close')
    click(page, '#quick')
    page.wait_for("Boolean(dialog.querySelector('.palette-option.on'))")
    assert 'inset' in shadow(page, '.palette-option.on')
    assert 'inset' in shadow(page, '.palette-search')


def test_provider_tiles_and_navigation_have_edges_in_forced_colors(page):
    page.call('Emulation.setEmulatedMedia', {'features': [{'name': 'forced-colors', 'value': 'active'}]})
    page.eval("void openSettings('account', 'pick')")
    page.wait_for("Boolean(dialog.querySelector('.service-tile'))")
    assert page.eval("getComputedStyle(dialog.querySelector('.service-tile')).outlineStyle") == 'solid'
    assert page.eval("getComputedStyle(dialog.querySelector('nav button.on')).backgroundColor !== "
                     "getComputedStyle(dialog.querySelector('nav button:not(.on)')).backgroundColor")


def test_small_settings_pages_leave_space_for_labels_and_actions(page):
    page.set_viewport(320, 640)
    page.eval("void openSettings('appearance')")
    page.wait_for("Boolean(dialog.querySelector('.seg'))")
    for section in ('appearance', 'health'):
        if section == 'health':
            page.eval("const tabs = dialog.querySelector('.settings-select'); "
                      "tabs.value = 'about'; tabs.dispatchEvent(new Event('change'))")
        cards = f'.settings [data-section={section}] .card'
        page.wait_for(f"Boolean(document.querySelector('{cards}'))")
        assert page.eval(f"[...document.querySelectorAll('{cards}')].every(row => "
                         "row.scrollWidth <= row.clientWidth && row.querySelector('.what').clientWidth > 0)")
        assert page.eval("document.querySelector('.settings-page').scrollWidth <= "
                         "document.querySelector('.settings-page').clientWidth")


def test_project_panel_shows_active_tab_without_raising_every_file(client, chrome_page):
    (client.hub.cwd / "example.txt").touch()
    workbench.start(chrome_page, client, workbench.create(client))
    chrome_page.eval("freehandPanels.openPanel('files')")
    chrome_page.wait_for("Boolean(document.querySelector('#drawer .file-row .file-name'))")
    assert "inset" in shadow(chrome_page, ".drawer-tabs")
    assert shadow(chrome_page, ".drawer-tabs button.on") != "none"
    assert shadow(chrome_page, "#drawer .file-row .file-name") == "none"


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_restored_theme_keeps_secondary_text_readable(page, theme):
    page.eval(f"applyTheme({json.dumps(theme)})")
    colors = page.eval("Object.fromEntries(['bg','side','raised','muted','faint'].map(name => "
                       "[name,getComputedStyle(document.documentElement).getPropertyValue('--'+name).trim()]))")

    def light(hex_color):
        rgb = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return sum(a * b for a, b in zip(linear, (0.2126, 0.7152, 0.0722)))

    for text in ('muted', 'faint'):
        for surface in ('bg', 'side', 'raised'):
            low, high = sorted((light(colors[text]), light(colors[surface])))
            assert (high + 0.05) / (low + 0.05) >= 4.5
