"""Render the desktop's deferred-update notice in the real page, without a model or a running task."""
import json
from pathlib import Path

import pytest

from browser_ui import review_screenshots
from test_no_project import record
import test_web_e2e as e2e
from test_web_workbench import start
import test_workbench as wb

chrome_page = e2e.chrome_page
client = wb.client


@pytest.mark.parametrize("language", ["en", "zh"])
def test_pending_desktop_update_notice_in_the_real_page(client, chrome_page, language):
    sid = wb.create(client, True)
    controller = client.hub.controller(sid)
    record(controller.dir, "后台服务更新演示" if language == "zh" else "Background service update demo")
    controller.busy = True
    try:
        start(chrome_page, client, sid)
        chrome_page.set_viewport(1280, 860)
        chrome_page.eval(f"freehandLanguage({json.dumps(language)})")
        chrome_page.eval("show({type:'user',text:'请检查桌面应用更新后的后台服务。',n:0}); "
                         "show({type:'assistant',text:'正在检查后台服务。更新会等待当前任务完成，不会中断执行。'}); "
                         "setInput('任务完成后，请继续检查更新结果。'); keepDraft()")
        source = (Path(__file__).resolve().parents[1] / "desktop" / "main.js").read_text(encoding="utf-8")
        notice = source.split("function showServiceUpdate() {", 1)[1].split("\n}", 1)[0]
        # Evaluate the launcher's exact renderer script: a mock translation helper could hide a missing page API.
        chrome_page.eval("(() => { const serviceStale = true; const win = {webContents: {"
                         "executeJavaScript: script => Promise.resolve((0, eval)(script))}}; " + notice + " })()")
        expected = ("应用已更新，本地服务将在当前任务结束后自动切换到新版。" if language == "zh" else
                    "The app was updated. The local service will switch to the new version when running tasks finish.")
        assert chrome_page.eval("document.getElementById('notice').firstChild.textContent") == expected
        assert chrome_page.eval("!document.getElementById('notice').hidden && !document.body.inert && view.state.busy")
        assert chrome_page.eval("input.value") == "任务完成后，请继续检查更新结果。"
        review_screenshots(chrome_page, "desktop-pending-update-" + language)
        assert controller.agent.meta["model_calls"] == 0
        assert not chrome_page.exceptions
    finally:
        controller.busy = False


@pytest.fixture()
def page(chrome_binary):
    p = e2e.CDPPage(chrome_binary)
    try:
        yield p
    finally:
        p.close()


def test_desktop_data_folder_in_about(tmp_path, isolated_home, page):
    from test_web_e2e_more import serve, stop
    stub = (
        r"window.__calls = []; window.freehandDesktop = { platform: 'win32',"
        r" dataFolder: () => Promise.resolve({ path: 'E:\\freehand-data',"
        r" default: 'C:\\Users\\me\\.freehand', custom: true }),"
        r" chooseDataFolder: () => { window.__calls.push('choose'); return Promise.resolve({ changed: false }); },"
        r" resetDataFolder: () => { window.__calls.push('reset'); return Promise.resolve({ changed: false }); },"
        r" openDataFolder: () => { window.__calls.push('open'); return Promise.resolve(); } };"
    )
    httpd, _hub = serve(tmp_path, "http://127.0.0.1:9/", page, before=stub)
    try:
        page.eval("void openSettings('about')")
        page.wait_for("dialog.open && [...dialog.querySelectorAll('.card')].some(c => "
                      "c.textContent.includes('Data folder') && c.textContent.includes('E:\\\\freehand-data'))")
        row = "[...dialog.querySelectorAll('.card')].find(c => c.textContent.includes('Data folder'))"
        assert page.eval(f"{row}.querySelectorAll('button').length") == 3
        page.eval(f"{row}.querySelectorAll('button')[0].click()")
        page.eval(f"{row}.querySelectorAll('button')[1].click()")
        page.eval(f"{row}.querySelectorAll('button')[2].click()")
        page.wait_for("window.__calls.length === 3")
        assert page.eval("window.__calls.join(',')") == "choose,open,reset"
        assert not page.exceptions, page.exceptions
    finally:
        stop(httpd)


def test_dark_theme_paints_select_lists_and_tells_the_desktop(tmp_path, isolated_home, page):
    from test_web_e2e_more import serve, stop
    stub = ("window.__themes = []; window.freehandDesktop = { platform: 'win32',"
            " setTheme: (theme) => { window.__themes.push(theme); } };")
    httpd, _hub = serve(tmp_path, "http://127.0.0.1:9/", page, before=stub)
    try:
        page.eval("applyTheme('dark')")
        page.wait_for("document.documentElement.dataset.theme === 'dark'")
        assert page.eval("window.__themes.at(-1)") == "dark"
        page.eval("(() => { const s = document.createElement('select'); s.id = 'theme-test';"
                  " s.innerHTML = '<option>one</option>'; document.body.append(s); })()")
        assert page.eval("getComputedStyle(document.getElementById('theme-test')).colorScheme") == "dark"
        assert page.eval("getComputedStyle(document.getElementById('theme-test').options[0])"
                         ".backgroundColor") == "rgb(24, 24, 28)"
        page.eval("applyTheme('system')")
        assert page.eval("window.__themes.at(-1)") == "system"
        assert not page.exceptions, page.exceptions
    finally:
        stop(httpd)


def test_named_worker_badge_is_visible_in_the_session_list(tmp_path, isolated_home, page):
    from test_web_e2e_more import serve, stop
    httpd, _hub = serve(tmp_path, "http://127.0.0.1:9/", page,
                        before="window.freehandDesktop = { platform: 'win32' };")
    try:
        page.eval("document.getElementById('conversation-list').append(sessionRow("
                  "{id:'w1',title:'Review',agent:'reviewer',parent_session:'p1',updated:0,busy:false,pinned:false}, "
                  "'now'))")
        assert page.eval("document.querySelector('.row .name .agent')?.textContent") == "reviewer"
        assert page.eval("document.querySelector('.row .name .agent')?.title") == "worker reviewer · parent p1"
        assert not page.exceptions, page.exceptions
    finally:
        stop(httpd)


def test_side_chat_opens_an_independent_window(tmp_path, isolated_home, page):
    from test_web_e2e_more import serve, stop
    stub = ("window.__side = []; window.freehandDesktop = { platform: 'win32',"
            " openSessionWindow: (id) => { window.__side.push(id); return Promise.resolve(true); } };")
    httpd, _hub = serve(tmp_path, "http://127.0.0.1:9/", page, before=stub)
    try:
        page.eval("openSideChatWindow('abc')")
        page.wait_for("window.__side.length === 1")
        assert page.eval("window.__side[0]") == "abc"
        assert not page.exceptions, page.exceptions
    finally:
        stop(httpd)


def test_side_chat_web_url_preserves_origin(tmp_path, isolated_home, page):
    from test_web_e2e_more import serve, stop
    httpd, _hub = serve(tmp_path, "http://127.0.0.1:9/", page,
                        before="window.freehandDesktop = { platform: 'win32' };")
    try:
        url = page.eval("sideChatURL('abc')")
        assert url.endswith("#abc")
        assert url.startswith(page.eval("location.origin"))
        assert not page.exceptions, page.exceptions
    finally:
        stop(httpd)


def test_side_chat_branches_from_the_current_reply(tmp_path, isolated_home, page):
    from test_web_e2e_more import serve, stop
    stub = ("window.__side = []; window.__branch = []; window.freehandDesktop = { platform: 'win32',"
            " openSessionWindow: (id) => { window.__side.push(id); return Promise.resolve(true); } };"
            "window.loadOverview = () => {}; window.toast = () => {};")
    httpd, _hub = serve(tmp_path, "http://127.0.0.1:9/", page, before=stub)
    try:
        page.eval("view.session = 'p1'; window.api = async (path, body) => {"
                  " window.__branch.push([path, body]); return { id: 'new-1' }; };")
        page.eval("sideChat(0)")
        page.wait_for("window.__side.length === 1")
        assert page.eval("window.__branch[0][0]") == "/api/sessions/p1/branch"
        assert page.eval("window.__branch[0][1].n") == 0
        assert page.eval("window.__side[0]") == "new-1"
        assert not page.exceptions, page.exceptions
    finally:
        stop(httpd)
