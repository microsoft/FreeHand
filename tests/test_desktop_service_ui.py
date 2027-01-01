"""Render the desktop's deferred-update notice in the real page, without a model or a running task."""
import json
from pathlib import Path

import pytest

from browser_ui import click, key, review_screenshots
from freehand import workbench_state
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
        source = (Path(__file__).resolve().parents[1] / "desktop" / "main.js").read_text()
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


def test_slow_shell_notice_is_translated(client, chrome_page):
    start(chrome_page, client, wb.create(client, True))
    chrome_page.eval("freehandLanguage('zh')")
    source = (Path(__file__).resolve().parents[1] / "desktop" / "main.js").read_text(encoding="utf-8")
    notice = source.split("function showShellTimeout() {", 1)[1].split("\n}", 1)[0]
    chrome_page.eval("(() => { let shellTimedOut = true; const win = {webContents: {"
                     "executeJavaScript: script => Promise.resolve((0, eval)(script))}}; " + notice + " })()")
    assert chrome_page.eval("$('notice').firstChild.textContent").startswith("你的 shell 启动太慢")
    review_screenshots(chrome_page, "desktop-slow-shell")


@pytest.mark.parametrize('platform', ['win32', 'darwin', 'linux'])
def test_desktop_automatic_update_setting(client, chrome_page, platform):
    page = chrome_page
    page.call('Page.addScriptToEvaluateOnNewDocument', {'source': '''
        window.autoInstall = true;
        window.freehandDesktop = { platform: %s, checkUpdates: async () => ({message: 'ok'}),
          automaticUpdates: async value => {
            if (window.refuse) throw new Error('preference unavailable');
            if (value !== undefined) window.autoInstall = value;
            return window.autoInstall;
          } };
    ''' % json.dumps(platform)})
    start(page, client, wb.create(client))
    page.eval("freehandLanguage('en'); void openSettings('health')")
    switch = '''document.querySelector('dialog[open] [role=switch][aria-label="Automatic updates"]')'''
    page.wait_for(f"Boolean({switch})")
    assert page.eval(f"{switch}.getAttribute('aria-checked')") == 'true'
    expected = 'Install manually from Finder' if platform == 'darwin' else 'install on quit when idle'
    assert page.eval(f"document.querySelector('dialog[open]').innerText.includes('{expected}')")
    page.eval(f'{switch}.click()')
    page.wait_for(f'!window.autoInstall && !{switch}.disabled')
    page.eval(f'window.refuse = true; {switch}.click()')
    page.wait_for(f'''{switch}.getAttribute('aria-checked') === 'false' && !{switch}.disabled''')
    assert not page.exceptions


@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
def test_full_quit_in_about(client, chrome_page, platform):
    page = chrome_page
    page.call("Page.addScriptToEvaluateOnNewDocument", {"source": '''
        window.freehandDesktop = {platform: %s, checkUpdates: async () => ({}),
          quitFreehand: () => { window.quitRequested = true; }};
    ''' % json.dumps(platform)})
    start(page, client, wb.create(client))
    page.eval("freehandLanguage('zh'); void openSettings('about')")
    page.wait_for("!!document.querySelector('.settings-more .card button')")
    assert not page.eval("!!document.querySelector('.about-hero button')")
    assert not page.eval("!!document.querySelector('.settings-more + .settings-actions')")
    button = "document.querySelector('.settings-more .card:last-child button[title=\"Ctrl+Q\"]')"
    if platform == "win32":
        page.wait_for(f"{button}?.textContent === '完全退出 Freehand'")
        assert page.eval(f"{button}.closest('.card').querySelector('.what span').textContent.includes('托盘')")
        page.set_viewport(420, 600)
        page.wait_for(f"{button}.getBoundingClientRect().right <= innerWidth")
        page.eval(f"{button}.click()")
        assert page.eval("window.quitRequested")
    else:
        assert not page.eval(f"!!{button}")
    assert not page.exceptions


@pytest.mark.parametrize('platform,language', [('win32', 'zh'), ('linux', 'en'), ('darwin', 'zh')])
def test_desktop_update_controls(client, chrome_page, platform, language):
    page = chrome_page
    page.call('Page.addScriptToEvaluateOnNewDocument', {'source': '''
        const platform = %s;
        window.preference = platform === 'darwin' ? 'auto' : 'quit';
        window.freehandDesktop = { platform, onCommand: fn => window.command = fn,
          updateSettings: async mode => {
            if (window.refuse) throw new Error('preference unavailable');
            if (mode) window.preference = mode;
            return {mode: window.preference, restart: platform !== 'darwin',
                    version: window.download, held: window.held};
          },
          installUpdate: async () => { window.installed = true; return false; },
          checkUpdates: async () => { window.revealed = true; return {message: 'ok'}; } };
    ''' % json.dumps(platform)})
    start(page, client, wb.create(client))
    page.set_viewport(1100, 810)
    page.eval(f"freehandLanguage({json.dumps(language)})")
    # The desktop's own event stream must not veto every restart.
    page.wait_for("fetch('/api/ping?update=1', {headers: window.freehandAuthHeaders()})"
                  ".then(r => r.json()).then(s => !!s.update_ticket)")
    if platform == 'darwin':
        page.call('Emulation.setFocusEmulationEnabled', {'enabled': True})
        page.eval("window.download = '0.2.3'; window.command('update-ready', window.download)")
        page.wait_for("document.querySelector('.toast')?.innerText.includes('0.2.3')")
        assert not page.eval('dialog.open || window.revealed')
        page.eval("document.querySelector('.toast button').click()")
    else:
        page.eval("void openSettings('about')")
    picker = "document.querySelector('dialog[open] .update-controls select')"
    page.wait_for(f'!!{picker}')
    modes = page.eval(f'Array.from({picker}.options).filter(o => !o.disabled).map(o => o.value)')
    assert modes == ['auto', 'notify', 'off']
    if platform != 'darwin':
        change = f"{picker}.value = 'auto'; {picker}.dispatchEvent(new Event('change'))"
        page.eval(f'window.refuse = true; {change}')
        page.wait_for(f"!{picker}.disabled && {picker}.value === 'quit'")
        page.eval(f'window.refuse = false; {change}')
        page.wait_for(f"!{picker}.disabled && {picker}.value === 'auto'")
        assert page.eval("document.querySelector('#update-policy-detail').textContent.includes('30')")
        page.eval("window.held = 'terminal'")
    page.eval("window.download = '0.2.3'; window.command('update-ready', window.download)")
    page.wait_for("document.querySelector('.update-controls').innerText.includes('0.2.3')")
    page.eval("document.querySelectorAll('.toast').forEach(node => node.remove())")
    if platform != 'darwin':
        hint = '终端' if language == 'zh' else 'terminal'
        page.wait_for(f"document.querySelector('.update-controls').innerText.includes('{hint}')")
    review_screenshots(page, 'update-' + platform)
    button = "document.querySelector('.update-controls button')"
    page.set_viewport(420, 690)
    for control in (picker, button):
        page.wait_for(f'{control}.getBoundingClientRect().right <= innerWidth')
    page.eval(f'{button}.click()')
    page.wait_for('window.revealed' if platform == 'darwin' else 'window.installed')
    assert not page.exceptions


def test_update_persists_composer_and_refuses_transient_edits(client, chrome_page):
    page = chrome_page
    start(page, client, wb.create(client))
    page.eval('input.value = "Still writing"; input.dispatchEvent(new Event("input"))')
    assert page.eval('prepareDesktopUpdate()') is True
    assert page.eval('JSON.parse(localStorage["freehand.drafts"])[draftKey()]') == 'Still writing'
    page.eval('void openSettings("about")')
    page.wait_for('dialog.open')
    assert page.eval('prepareDesktopUpdate()') is True  # reading settings is safe
    page.eval("const field = document.createElement('input'); dialog.append(field);"
              "field.dispatchEvent(new Event('input', {bubbles: true}))")
    assert page.eval('prepareDesktopUpdate()') is False
    page.eval('field.remove(); attachmentReads.push({})')
    assert page.eval('prepareDesktopUpdate()') is False
    assert not page.exceptions


def test_foreground_update_countdown(client, chrome_page):
    page = chrome_page
    start(page, client, wb.create(client))
    page.set_viewport(1024, 720)
    page.eval("freehandLanguage('zh'); void openSettings('about')")
    page.wait_for('dialog.open && canSaveForUpdate()')
    prompt = "window.answer = null; void confirmDesktopUpdate('0.2.3').then(answer => window.answer = answer)"
    page.eval(prompt)
    page.wait_for("document.querySelector('.update-countdown')?.innerText.includes('0.2.3')")
    review_screenshots(page, 'countdown')
    page.eval("document.querySelector('.update-countdown button').click()")
    page.wait_for("window.answer === 'later' && !document.querySelector('.update-countdown')")
    page.eval(prompt)
    page.eval("document.querySelector('.update-countdown button:last-child').click()")
    page.wait_for("window.answer === 'now'")
    page.eval("window.finished = 0; window.freehandDesktop = {workFinished: () => ++window.finished};"
              "const report = busy => noticeFinished({projects: [{sessions: [{id: view.session, busy}]}]});"
              "report(true); report(false); report(false)")
    assert page.eval("window.finished") == 1
    page.eval("window.clock = Date.now(); Date.now = () => window.clock;"
              "const original = window.setInterval; window.setInterval = fn => { window.advance = fn; return 0; }")
    page.eval(prompt)
    page.eval("window.clock += 31000; advance()")
    page.wait_for("window.answer === 'cancel'")  # no timer tick while asleep
    page.eval(prompt)
    page.eval("for (let i = 0; i < 30; ++i) { window.clock += 1000; advance(); } window.setInterval = original")
    page.wait_for("window.answer === 'timeout'")
    assert not page.exceptions


def test_commit_draft_survives_update_reload(client, chrome_page):
    page = chrome_page
    sid = wb.create(client)
    wb.git(client.hub.cwd, 'init', '-b', 'main')
    (client.hub.cwd / 'change.txt').write_text('demo')
    start(page, client, sid)
    for first in (True, False):
        page.eval("freehandWorkbench.open('git')")
        field = "document.querySelector('.git-message input')"
        page.wait_for(f'!!{field}')
        if first:
            page.eval(f"{field}.value = 'Draft commit'; {field}.dispatchEvent(new Event('input'))")
            assert page.eval('prepareDesktopUpdate()') is True
            stored = json.loads(workbench_state.read()['freehand.commitDrafts'])
            assert 'Draft commit' in stored.values()
            page.eval('window.previousPage = true; location.reload()')
            page.wait_for('!window.previousPage && !!window.freehandWorkbench && !!view.state')
        else:
            assert page.eval(f'{field}.value') == 'Draft commit'
    assert not page.exceptions


def hover_update(page):
    x, y = page.eval("((r) => [r.x + r.width/2, r.y + r.height/2])($('head-update').getBoundingClientRect())")
    page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
    page.wait_for("$('head-update').matches(':hover')")
    assert page.eval("$('head-update-tip')?.checkVisibility() && !$('head-update').hasAttribute('aria-haspopup')")
    assert page.eval("!$('head-update-tip').querySelector('button, a, [role=menuitem]')")
    assert page.eval("((r) => r.x >= 0 && r.right <= innerWidth)($('head-update-tip').getBoundingClientRect())")


@pytest.mark.parametrize('platform,action', [('win32', 'install'), ('linux', 'install'), ('darwin', 'finder')])
def test_update_shortcut_follows_desktop_state(client, chrome_page, platform, action):
    page = chrome_page
    page.call('Page.addScriptToEvaluateOnNewDocument', {'source': '''
      window.update = {mode: 'notify', restart: %s, available: '', version: ''};
      window.freehandDesktop = { platform: %s, onCommand: fn => window.command = fn,
        updateSettings: async () => ({...window.update}),
        installUpdate: async () => { window.action = 'install'; return true; },
        checkUpdates: async () => { window.action = window.update.version ? 'finder' : 'check';
                                    return {message: 'ok'}; } };
    ''' % (json.dumps(platform != 'darwin'), json.dumps(platform))})
    start(page, client, wb.create(client))
    page.set_viewport(420, 700)
    shown = "!!document.querySelector('#head-update:not([hidden])')"
    assert not page.eval(shown)
    page.eval("window.update.available = '0.2.3'; command('update-available', '0.2.3')")
    page.wait_for(shown)
    hover_update(page)
    assert page.eval("$('head-update-tip').innerText.includes('Download')")
    assert not page.eval('window.action')
    click(page, '#head-update')
    page.wait_for("window.action === 'check'")
    page.eval("window.update.version = '0.2.3'; window.update.held = 'later'; command('update-status')")
    page.eval("freehandLanguage('zh')")
    page.wait_for("$('head-update-tip').textContent.includes('已下载')")
    assert page.eval("$('head-update').getBoundingClientRect().right <= $('more').getBoundingClientRect().left")
    hover_update(page)
    hint = page.eval("$('head-update-tip').innerText")
    assert '0.2.3' in hint and '6' in hint and ('Finder' if platform == 'darwin' else '安装并重启') in hint
    # A fast download can change the action between the two clicks of a double-click.
    page.eval("$('head-update').dispatchEvent(new MouseEvent('click', {detail: 2}))")
    assert page.eval("window.action === 'check'")
    page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 5, "y": 5})
    page.wait_for("!$('head-update-tip').checkVisibility()")
    click(page, '#head-update')
    page.wait_for(f"window.action === '{action}'")
    page.eval("window.update = {}; command('update-status')")
    page.wait_for(f"!({shown}) && !$('head-update-tip')")
    assert not page.exceptions


def test_update_shortcut_restores_download_without_notification(client, chrome_page):
    page = chrome_page
    page.call('Page.addScriptToEvaluateOnNewDocument', {'source': '''
      window.freehandDesktop = {platform: 'darwin',
        updateSettings: async () => ({mode: 'auto', restart: false, version: '0.2.3'}),
        checkUpdates: async () => { window.revealed = true; return {message: 'ok'}; }};
    '''})
    start(page, client, wb.create(client))
    page.wait_for("$('head-update-tip')?.textContent.includes('0.2.3')")
    page.eval("$('more').focus()")
    key(page, 'Tab', modifiers=8)
    page.wait_for("document.activeElement === $('head-update') && $('head-update-tip').checkVisibility()")
    assert page.eval("$('head-update-tip').innerText.includes('Finder')")
    assert not page.eval('window.revealed')
    key(page, 'Enter')
    page.wait_for('window.revealed')
    assert not page.exceptions


@pytest.mark.parametrize('lang', ['zh-CN', 'en-US'])
def test_first_desktop_update_notice(client, chrome_page, lang):
    page = chrome_page
    page.call('Page.addScriptToEvaluateOnNewDocument', {'source': '''
        Object.defineProperty(navigator, 'languages', {value: [%s]});
        window.freehandDesktop = {platform: 'win32', updateSettings: async () => {
          const intro = !window.seen;
          window.seen = true;
          return {intro, mode: 'auto', restart: true};
        }};
    ''' % json.dumps(lang)})
    start(page, client, wb.create(client))
    page.set_viewport(1024, 720)
    intro = "document.querySelector('.update-intro')"
    phrase = '后台' if lang == 'zh-CN' else 'background'
    page.wait_for(f"{intro}?.textContent.includes('{phrase}')")
    assert page.eval(f"{intro}.getBoundingClientRect().top >= $('log').getBoundingClientRect().bottom")
    review_screenshots(page, 'intro-' + lang)
    assert not page.eval("!!$('head-update')")
    page.set_viewport(390, 740)
    assert page.eval(f"{intro}.getBoundingClientRect().right <= innerWidth")
    if lang == 'zh-CN':
        page.eval(f"{intro}.querySelector('button').click()")
        page.wait_for("document.querySelector('.update-controls select')?.value === 'auto'")
    else:
        page.eval(f"{intro}.querySelector('button:last-child').click()")
        assert not page.eval('dialog.open')
    page.eval('freehandWorkbench.refreshUpdate().then(() => true)')
    assert not page.eval(f"!!{intro}")
    assert not page.exceptions
