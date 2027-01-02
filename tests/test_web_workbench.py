"""Real browser workbench and cross-port draft recovery; no model APIs."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from freehand import server, session
from freehand.runtime import osutil
from test_server import Client
import test_web_e2e as e2e
import test_workbench as wb
from test_workbench import create, git
from repl_driver import wait_until

chrome_page = e2e.chrome_page
client = wb.client


def start(page, client, sid):
    page.navigate(server.address(client.httpd, client.hub) + "#" + sid)
    page.wait_for(f"view.session === {json.dumps(sid)} && Boolean(view.state) && Boolean(window.freehandWorkbench)")


def test_settings_keeps_its_column_layout_while_closing(client, chrome_page):
    page = chrome_page
    page.set_viewport(420, 480)
    start(page, client, create(client))
    page.eval("void openSettings('appearance')")
    page.wait_for("dialog.open && Boolean(dialog.querySelector('.page-head h2'))")
    assert page.eval("""(() => {
      const direction = () => getComputedStyle(dialog).flexDirection;
      const open = direction();
      dialog.querySelector('.settings-close').click();
      return [open, dialog.open, direction()];
    })()""") == ["column", False, "column"]


def test_sidebar_updates_skip_translated_history(client, chrome_page):
    page = chrome_page
    start(page, client, create(client))
    page.eval("""freehandLanguage('zh');
        const turn = el('details', 'turn'), summary = el('summary', '', 'Worked');
        turn.append(summary);
        log.replaceChildren(turn, el('div', 'foot', 'Copy'));
        const badge = el('span', '', 'Search');
        $('side').append(badge);
        new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done(true))))""")
    page.wait_for("summary.textContent === '已完成' && log.lastChild.textContent === '复制' && badge.textContent === '搜索'")

    # Count walks instead of timing a long chat. The translated badge confirms the observer actually ran.
    page.eval("""window.historyWalks = 0;
        const walk = document.createTreeWalker.bind(document);
        document.createTreeWalker = (root, ...args) => {
            if (log.contains(root)) window.historyWalks++;
            return walk(root, ...args);
        };
        badge.firstChild.data = 'Settings';""")
    page.wait_for("badge.textContent === '设置'")
    assert page.eval("window.historyWalks") == 0

    page.eval("badge.title = 'Copy'")
    page.wait_for("badge.title === '复制'")
    page.eval("badge.title = 'Close'")
    page.wait_for("badge.title === '关闭'")
    assert page.eval("window.historyWalks") == 0
    page.eval("freehandLanguage('en')")
    assert page.eval("[summary.textContent, log.lastChild.textContent, badge.title]") == ["Worked", "Copy", "Close"]


def test_closed_csv_preview_skips_localization_until_reopened(client, chrome_page):
    page = chrome_page
    sid = create(client)
    (client.hub.cwd / 'data.csv').write_text('name,value\nsample,42\n')
    start(page, client, sid)
    page.eval("previewFile(view.session, 'data.csv')")
    page.wait_for("Boolean(document.querySelector('#drawer .data-table'))")
    page.eval("$('drawer-close').click()")
    assert page.eval("$('drawer').hidden && Boolean(document.querySelector('#drawer .data-table'))")

    # Count walks rather than timing them: even a tiny table exposes the extra work on every UI update.
    page.eval("""window.drawerWalks = 0;
        const walk = document.createTreeWalker.bind(document);
        document.createTreeWalker = (root, ...args) => {
            if (root === $('drawer')) window.drawerWalks++;
            return walk(root, ...args);
        };
        freehandLanguage('zh')""")
    assert page.eval('window.drawerWalks') == 0
    page.eval("previewFile(view.session, 'data.csv')")
    page.wait_for("$('drawer-title').textContent === '文件预览'")
    assert page.eval("document.querySelector('#drawer .data-table td').textContent") == 'sample'


def test_git_filename_prefers_the_worktree_unless_only_the_index_changed(client, chrome_page):
    page, cwd = chrome_page, client.hub.cwd
    git(cwd, "init", "-b", "main")
    for name in ("a.txt", "b.txt", "d.txt"):
        (cwd / name).write_text("original\n")
    git(cwd, "add", "a.txt", "b.txt", "d.txt")
    git(cwd, "commit", "-m", "initial")
    for name in ("a.txt", "b.txt"):
        (cwd / name).write_text("staged\n")
    git(cwd, "add", "a.txt", "b.txt")
    (cwd / "b.txt").write_text("unstaged\n")
    (cwd / "c.txt").write_text("created\n")
    git(cwd, "add", "c.txt")
    git(cwd, "rm", "d.txt")
    start(page, client, create(client))
    page.eval("freehandWorkbench.open('git')")
    added = "document.querySelector('.git-patch .d-add .d-text')?.textContent.trim()"
    page.wait_for("!!document.querySelector('.git-patch')")
    assert page.eval(added) == "staged"

    def select(name, selector=".file-name"):
        page.eval(f"document.querySelector('.git-files [data-path=\"{name}\"] {selector}').click()")

    select("b.txt")
    page.wait_for(f"{added} === 'unstaged'")
    select("b.txt", "button:last-child")  # The explicit Staged action still wins for a mixed file.
    page.wait_for(f"{added} === 'staged'")
    select("c.txt")
    page.wait_for(f"{added} === 'created'")
    select("d.txt")
    page.wait_for("document.querySelector('.git-patch .d-del .d-text')?.textContent.trim() === 'original'")
    select("a.txt")
    page.wait_for(f"{added} === 'staged'")


def test_workbench_panels_file_csv_git_and_safe_review(client, chrome_page):
    sid = create(client)
    cwd = client.hub.cwd
    git(cwd, "init", "-b", "main")
    (cwd / "data.csv").write_text('name,value\n"A,B","<img src=x onerror=alert(1)>"\n')
    git(cwd, "add", ".")
    git(cwd, "commit", "-m", "initial")
    (cwd / "data.csv").write_text('name,value\n"A,B","new"\n')
    start(chrome_page, client, sid)
    chrome_page.eval("freehandWorkbench.open('files')")
    chrome_page.wait_for("Boolean(document.querySelector('.file-row'))")
    assert "data.csv" in chrome_page.eval("document.querySelector('.file-tree').textContent")
    chrome_page.eval("document.querySelector('.file-name').click()")
    chrome_page.wait_for("Boolean(document.querySelector('.data-table'))")
    assert "A,B" in chrome_page.eval("document.querySelector('.data-table').textContent")
    for key in ("git", "tasks", "workspaces", "usage", "trash", "skills", "appearance", "health",
      "preview"):
        chrome_page.eval(f"freehandWorkbench.open({json.dumps(key)})")
        chrome_page.wait_for("[...document.querySelectorAll('.workbench')].some((w) => w.isConnected "
                             f"&& w.dataset.section === {json.dumps(key)})")
        assert not chrome_page.eval("Boolean(document.querySelector('.wb-error'))"), key
    chrome_page.eval("document.querySelector('#dialog').close()")                    # the settings window
    chrome_page.eval("freehandWorkbench.open('git')")
    chrome_page.eval("[...document.querySelectorAll('.git-files button')][0].click()")
    chrome_page.wait_for("document.querySelector('.git-patch')?.textContent.includes('+')")
    chrome_page.eval("void freehandWorkbench.feedback('data.csv', '2')")
    chrome_page.wait_for("document.querySelector('#dialog').open")
    chrome_page.eval("document.querySelector('#dialog input').value = 'Please keep the original header'; "
                     "document.querySelector('#dialog form').requestSubmit()")
    chrome_page.wait_for("input.value.includes('Please keep the original header')")
    assert "data.csv:2" in chrome_page.eval("input.value")
    assert client.hub.controller(sid).agent.meta["model_calls"] == 0
    assert not chrome_page.exceptions


@pytest.mark.parametrize("staged", [False, True])
def test_git_line_feedback_quotes_the_selected_line_in_the_draft(client, chrome_page, staged):
    page, cwd = chrome_page, client.hub.cwd
    git(cwd, "init", "-b", "main")
    (cwd / "a.txt").write_text("old\n")
    git(cwd, "add", "a.txt")
    git(cwd, "commit", "-m", "initial")
    (cwd / "a.txt").write_text("new\n")
    if staged:
        git(cwd, "add", "a.txt")
    sid = create(client)
    start(page, client, sid)
    page.eval("freehandWorkbench.open('git')")
    if staged:
        page.wait_for("Boolean(document.querySelector('.wb-review .git-patch'))")
        page.eval("document.querySelector('.git-files .wb-row button:last-child').click()")
    page.wait_for("Boolean(document.querySelector('.git-patch .d-add .d-num'))")
    number = "document.querySelector('.git-patch .d-add .d-num')"
    if staged:
        page.eval(number + ".dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}))")
    else:
        page.eval(number + ".click()")
    assert page.eval("$('dialog').open")
    page.eval("$('dialog').querySelector('input').value = 'Check this'; "
              "$('dialog').querySelector('form').requestSubmit()")
    page.wait_for("input.value.includes('Check this')")
    assert "Review: a.txt:1\n```\nnew\n```\nCheck this" in page.eval("input.value")
    assert client.hub.controller(sid).agent.meta["model_calls"] == 0


def test_port_change_restores_text_attachments_preferences_and_session(client, chrome_page, tmp_path):
    sid = create(client, True)
    start(chrome_page, client, sid)
    chrome_page.eval("setInput('draft across a new port'); keepDraft(); "
                     "attach([new File(['attachment contents'], 'notes.txt', {type:'text/plain'})]); "
                     "keep('freehand.sideWidth', 333)")
    chrome_page.wait_for("view.files.length === 1")
    chrome_page.eval("saveDrafts(); freehandStorage.flush()")
    assert not chrome_page.eval("freehandStorage.error")
    second = Client(tmp_path / "second-server")
    try:
        chrome_page.navigate(server.address(second.httpd, second.hub))
        chrome_page.wait_for(f"view.session === {json.dumps(sid)} && input.value === 'draft across a new port'")
        assert chrome_page.eval("view.files[0].text") == "attachment contents"
        assert chrome_page.eval("recall('freehand.sideWidth', 0)") == 333
        assert not chrome_page.exceptions
    finally:
        second.close()


def test_more_terminals_than_fit_keep_the_one_in_use_in_sight_and_show_no_scrollbar(client, chrome_page):
    sid = create(client)
    start(chrome_page, client, sid)
    chrome_page.set_viewport(390, 844)
    chrome_page.eval("freehandWorkbench.open('terminal')")
    chrome_page.wait_for("Boolean(document.querySelector('.term-tab')) && !document.querySelector('.termdock').hidden")
    for count in range(2, 7):
        chrome_page.eval("document.querySelector('.termdock [title=\"New terminal\"]').click()")
        chrome_page.wait_for(f"document.querySelectorAll('.term-tab').length === {count}")
    chrome_page.wait_for("document.querySelector('.term-tab:last-child').classList.contains('on')")
    tabs = chrome_page.eval("""(() => { const tabs = document.querySelector('.term-tabs');
      const bar = tabs.getBoundingClientRect(), on = tabs.querySelector('.on').getBoundingClientRect();
      return {scrolls: tabs.scrollWidth > tabs.clientWidth, scrollbar: tabs.offsetHeight - tabs.clientHeight,
              seen: on.left >= bar.left - 1 && on.right <= bar.right + 1,
              whole: [...tabs.children].every(tab => tab.getBoundingClientRect().width >= 60)}; })()""")
    assert tabs == {"scrolls": True, "scrollbar": 0, "seen": True, "whole": True}
    # choosing the first brings it back into sight
    chrome_page.eval("document.querySelector('.term-tab > button').click()")
    chrome_page.wait_for("document.querySelector('.term-tab').classList.contains('on') && "
                         "document.querySelector('.term-tabs').scrollLeft === 0")
    # a folder too long for the line under the screen is whole in its hint, and a short one has none
    hint = ("(() => { const s = document.querySelector('.term-status'); s.textContent = TEXT; "
            "s.dispatchEvent(new MouseEvent('mouseenter')); return s.title; })()")
    assert chrome_page.eval(hint.replace("TEXT", "'/a/very/long/folder'.repeat(12)")) == "/a/very/long/folder" * 12
    assert chrome_page.eval(hint.replace("TEXT", "'~/shop'")) == ""
    assert not chrome_page.exceptions


def test_terminal_cursor_follows_focus_without_new_output(client, chrome_page):
    page = chrome_page
    start(page, client, create(client))
    # Use the dock's own input and renderer, without a shell racing the focus changes.
    colors = page.eval(r"""(() => {
        const dock = $('termdock'), keys = dock.querySelector('.term-input');
        dock.hidden = false;
        const screen = new FreehandTerminal.Screen(2, 20);
        screen.write('\x1b[38;2;210;180;90;48;2;65;43;21mAB\r');
        FreehandTerminal.render(screen, dock.querySelector('.terminal-screen'));
        const cell = dock.querySelector('.cursor');
        const read = node => {
            const style = getComputedStyle(node);
            return [style.color, style.backgroundColor, style.outlineStyle];
        };
        keys.focus();
        const block = read(cell);
        input.focus();
        const outline = read(cell), neighbor = read(cell.nextSibling);
        keys.focus();
        return [block, outline, neighbor, read(cell)];
    })()""")
    fg, bg = "rgb(210, 180, 90)", "rgb(65, 43, 21)"
    block, outline, neighbor, refocused = colors
    assert block == refocused == [bg, fg, "none"]
    assert outline == [fg, "rgba(0, 0, 0, 0)", "solid"]
    assert neighbor == [fg, bg, "none"]


def test_terminal_fits_once_when_scrollbars_take_up_room(client, chrome_page):
    page = chrome_page
    start(page, client, create(client))
    page.set_viewport(1400, 900)
    # Windows scrollbars take room from the text; styling them gives every system in CI the same 17 px ones.
    # The page's CSP refuses an inline <style>, so the rule goes in as a constructed sheet.
    page.eval("""(() => {
        const bars = new CSSStyleSheet();
        bars.replaceSync('.terminal-screen::-webkit-scrollbar { width: 17px; height: 17px; }');
        document.adoptedStyleSheets.push(bars);
        window.testErrors = []; window.testFits = [];
        addEventListener('error', event => testErrors.push(event.message));
        const send = window.fetch;
        window.fetch = (url, options) => {
            const body = typeof options?.body === 'string' ? JSON.parse(options.body) : {};
            if (body.action === 'resize') testFits.push([body.cols, body.rows]);
            return send(url, options);
        };
        window.testSettle = async () => { for (let i = 0; i < 6; i++) await new Promise(requestAnimationFrame); };
    })()""")
    page.eval("freehandWorkbench.open('terminal')")
    page.wait_for("Boolean(document.querySelector('.term-tab')) && !$('termdock').hidden")
    wait_until(lambda: client.hub.workbench.terminals, what="a terminal")
    term = next(iter(client.hub.workbench.terminals.values()))

    # A width that whole columns fill exactly leaves no slack for the first vertical scrollbar.
    page.eval("""(async () => {
        const screen = document.querySelector('.terminal-screen'), probe = el('div', '', 'W'.repeat(10));
        probe.style.cssText = 'position:absolute;visibility:hidden;width:max-content';
        screen.append(probe);
        const cell = probe.getBoundingClientRect().width / 10;
        probe.remove();
        $('termdock').style.width = `${Math.ceil(20 + 60 * cell)}px`;
        await testSettle();
        testErrors.length = testFits.length = 0;
    })()""")
    assert page.eval("(s => s.scrollHeight <= s.clientHeight)(document.querySelector('.terminal-screen'))")
    term.write("printf 'row-%s\\n' " + " ".join(map(str, range(60))) + "\n")
    page.wait_for("[...document.querySelectorAll('.terminal-screen > div')]"
                  ".some(row => row.textContent.trim() === 'row-59')")
    page.eval("testSettle()")
    assert page.eval("""(s => ({scrolls: s.scrollHeight > s.clientHeight, bar: s.offsetWidth - s.clientWidth,
        wide: s.scrollWidth > s.clientWidth}))(document.querySelector('.terminal-screen'))""") == {
            "scrolls": True, "bar": 17, "wide": False}
    assert page.eval("[testErrors, testFits]") == [[], []]

    # A window made narrower is fitted once, not first to the room left by a passing horizontal scrollbar.
    page.eval("$('termdock').style.width = ''; testSettle()")
    refitted = []
    for width in range(1380, 1180, -20):
        page.eval("testFits.length = 0")
        page.set_viewport(width, 900)
        page.eval("testSettle()")
        fits = page.eval("testFits")
        if len(fits) != 1:
            refitted.append((width, fits))
    assert refitted == []
    assert page.eval("testErrors") == []
    assert not page.exceptions


def test_terminal_does_not_send_model_messages_and_appearance_survives_reload(client, chrome_page):
    sid = create(client)
    start(chrome_page, client, sid)
    # the terminal drawer under the conversation opens with a shell running in it
    chrome_page.eval("freehandWorkbench.open('terminal')")
    chrome_page.wait_for("Boolean(document.querySelector('.term-tab')) && !document.querySelector('.termdock').hidden")
    chrome_page.eval("document.querySelector('.term-input').dispatchEvent(new ClipboardEvent('paste', "
                     "{clipboardData: new DataTransfer(), bubbles:true}))")
    # Exercise the actual terminal input API and the browser's output renderer.
    wait_until(lambda: client.hub.workbench.terminals, what="a terminal")
    term = next(iter(client.hub.workbench.terminals.values()))
    term.write("printf 'browser-%s\\n' terminal\n")
    chrome_page.wait_for("document.querySelector('.terminal-screen').textContent.includes('browser-terminal')")
    # appearance is a page of the one settings window
    chrome_page.eval("freehandWorkbench.open('appearance')")
    chrome_page.wait_for("Boolean(document.querySelector('dialog.settings select[aria-label=Language]'))")
    chrome_page.eval("(() => { const s = document.querySelector('dialog.settings select[aria-label=Language]'); "
                     "s.value='zh'; "
                     "s.dispatchEvent(new Event('change')); })()")
    assert chrome_page.eval("document.documentElement.lang") == "zh-CN"
    chrome_page.wait_for("$('settings').textContent === '设置'")
    chrome_page.eval("freehandStorage.flush()")
    chrome_page.navigate(server.address(client.httpd, client.hub))
    chrome_page.wait_for("document.documentElement.lang === 'zh-CN'")
    assert client.hub.controller(sid).agent.meta["model_calls"] == 0
    assert not chrome_page.exceptions


def test_preview_uses_different_cookie_host_and_blocks_service_origin(client, chrome_page):
    sid = create(client)
    start(chrome_page, client, sid)
    chrome_page.eval("freehandWorkbench.open('preview')")
    # nothing opened yet: the panel says how to get a page, instead of an empty frame
    chrome_page.wait_for("Boolean(document.querySelector('.preview-stage .panel-empty'))")
    chrome_page.eval("document.querySelector('.preview-address').value='http://127.0.0.1:49199'; "
                     "document.querySelector('.preview-bar').requestSubmit()")
    assert chrome_page.eval("new URL(document.querySelector('.dev-preview').src).hostname") == "localhost"
    chrome_page.eval("document.querySelector('.preview-address').value=location.origin; "
                     "document.querySelector('.preview-bar [aria-label=\"Load again\"]').click()")
    chrome_page.wait_for("document.querySelector('.preview-problem').textContent.includes('different local')")
    assert "49199" in chrome_page.eval("document.querySelector('.dev-preview').src")
    sandbox = chrome_page.eval("document.querySelector('.dev-preview').getAttribute('sandbox')")
    assert "allow-top-navigation" not in sandbox


def test_native_and_page_search_use_the_same_switcher():
    source = (Path(server.__file__).parent / "web" / "app.js").read_text(encoding="utf-8")
    native = source[source.index('desktop.onCommand((name, value)'):]
    assert 'else if (name === "find") commandPalette();' in native


def test_closing_settings_cancels_shortcut_recording(client, chrome_page):
    page = chrome_page
    start(page, client, create(client))
    page.eval("void openSettings('shortcuts')")
    page.wait_for("Boolean(dialog.querySelector('.keys-button'))")
    page.eval("dialog.querySelector('.keys-button').click(); dialog.querySelector('.settings-close').click()")
    page.wait_for("!dialog.open")
    assert page.eval("""input.focus(); input.dispatchEvent(new KeyboardEvent('keydown',
        {key: 'a', code: 'KeyA', bubbles: true, cancelable: true}))""")
    page.eval("document.dispatchEvent(new KeyboardEvent('keydown', {key:'k', code:'KeyK', ctrlKey:true}))")
    page.wait_for("Boolean(dialog.querySelector('.palette-search'))")


def test_remapped_shortcut_replaces_default_and_handles_document_events(client, chrome_page):
    sid = create(client)
    start(chrome_page, client, sid)
    chrome_page.eval("keep('freehand.keybindings',{switcher:'Alt+9'}); "
                     "document.dispatchEvent(new KeyboardEvent('keydown',"
                     "{key:'k',code:'KeyK',metaKey:true,bubbles:true}))")
    assert not chrome_page.eval("dialog.open")
    chrome_page.eval("document.dispatchEvent(new KeyboardEvent('keydown',"
                     "{key:'9',code:'Digit9',altKey:true,bubbles:true}))")
    chrome_page.wait_for("dialog.open && Boolean(dialog.querySelector('.palette-search'))")
    assert not chrome_page.exceptions


def test_resetting_open_folder_frees_the_restored_defaults(client, chrome_page):
    page = chrome_page
    page.call("Page.addScriptToEvaluateOnNewDocument", {"source": """
        localStorage.setItem('freehand.keybindings', JSON.stringify({
          settings: 'Mod+K', switcher: 'Mod+N', new: 'Mod+O', sidebar: 'Alt+9'
        }));
        window.freehandDesktop = {platform: 'win32', setShortcuts: async keys => { window.menuKeys = keys; }};
    """})
    start(page, client, create(client))
    assert page.eval("recall('freehand.keybindings', {})") == {'sidebar': 'Alt+9'}
    assert page.eval("[menuKeys.new, menuKeys.switcher, menuKeys.settings]") == ['Mod+N', 'Mod+K', 'Mod+,']
    assert page.eval("new Set(Object.values(menuKeys)).size === Object.keys(menuKeys).length")


def test_open_folder_keeps_its_native_shortcut(client, chrome_page):
    page = chrome_page
    page.call("Page.addScriptToEvaluateOnNewDocument", {"source": """
        window.freehandDesktop = {platform: 'linux', setShortcuts: async keys => { window.menuKeys = keys; }};
    """})
    start(page, client, create(client))
    page.eval("void openSettings('shortcuts')")
    page.wait_for("Boolean(dialog.querySelector('.keys-button'))")
    page.eval("""dialog.querySelectorAll('.keys-button')[0].click();
        document.dispatchEvent(new KeyboardEvent('keydown', {key: 'o', code: 'KeyO', ctrlKey: true}))""")
    assert page.eval("recall('freehand.keybindings', {})") == {}
    page.eval("""dialog.querySelector('.keys-button').click();
        document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Y', ctrlKey: true, shiftKey: true}))""")
    assert page.eval("[menuKeys.new, menuKeys.switcher]") == ["Mod+Shift+Y", "Mod+K"]


def test_sidebar_refresh_keeps_keyboard_focus(client, chrome_page):
    from test_no_project import record
    sid = create(client)
    record(client.hub.controller(sid).dir, "Keyboard navigation", 1)
    start(chrome_page, client, sid)
    chrome_page.eval("document.querySelector('#sessions .row').focus(); drawSessions()")
    assert chrome_page.eval("document.activeElement.matches('#sessions .row')")


def test_delayed_stream_greeting_does_not_steal_workbench_focus(client, chrome_page):
    first, second = create(client), create(client)
    start(chrome_page, client, first)
    chrome_page.eval("window.originalEvents = EventSource; window.delayedStreams = []; "
                     "window.EventSource = class {constructor() {delayedStreams.push(this)} close() {}}; "
                     f"window.opening = openSession({json.dumps(second)}); void 0")
    chrome_page.wait_for("delayedStreams.length === 1")
    chrome_page.eval("document.querySelector('#inbox').focus(); "
                     "delayedStreams[0].onmessage({data:JSON.stringify({type:'hello',state:view.state})})")
    chrome_page.eval("opening")
    assert chrome_page.eval("document.activeElement.matches('#inbox')")
    chrome_page.eval("window.EventSource = originalEvents")


@pytest.mark.parametrize("destination", ["files", "history", "closed", "conversation"])
def test_late_stage_response_leaves_the_current_view_alone(client, chrome_page, destination):
    page, cwd = chrome_page, client.hub.cwd
    git(cwd, "init", "-b", "main")
    (cwd / "a.txt").write_text("new\n")
    start(page, client, create(client))
    page.eval("freehandWorkbench.open('git')")
    page.eval("window.realApi = api; api = async (path, body) => { "
              "const data = await realApi(path, body); "
              "if (body?.action === 'stage') await new Promise(go => window.releaseStage = go); "
              "return data; }")
    page.eval("document.querySelector('.git-files input').click(); "
              "document.querySelector('.git-selection button').click()")
    page.wait_for("Boolean(window.releaseStage)")
    assert git(cwd, "diff", "--cached", "--name-only").strip() == "a.txt"
    if destination == "files":
        page.eval("freehandWorkbench.open('files')")
    elif destination == "history":
        page.eval("document.querySelector('.git-tabs [data-name=History]').click()")
    elif destination == "closed":
        page.eval("closeDrawer()")
    else:
        page.eval(f"openSession({json.dumps(create(client))})")
    page.eval("releaseStage()")
    if destination == "files":
        assert page.eval("Boolean(document.querySelector('.file-tree'))")
    elif destination == "history":
        assert page.eval("document.querySelector('.git-tabs .on')?.dataset.name") == "History"
    else:
        assert page.eval("$('drawer').hidden")


def test_history_opened_during_a_commit_shows_the_new_commit(client, chrome_page):
    page, cwd = chrome_page, client.hub.cwd
    git(cwd, "init", "-b", "main")
    git(cwd, "config", "user.name", "Test")             # the page commits without the helper's identity
    git(cwd, "config", "user.email", "test@example.com")
    (cwd / "a.txt").write_text("one\n")
    git(cwd, "add", "a.txt")
    git(cwd, "commit", "-m", "first")
    (cwd / "a.txt").write_text("two\n")
    git(cwd, "add", "a.txt")
    start(page, client, create(client))
    page.eval("freehandWorkbench.open('git')")
    page.wait_for("Boolean(document.querySelector('.git-message input'))")
    page.eval("window.realApi = api; api = async (path, body) => { "
              "const data = await realApi(path, body); "
              "if (body?.action === 'commit') await new Promise(go => window.releaseCommit = go); "
              "return data; }")
    page.eval("window.message = document.querySelector('.git-message input'); message.value = 'second'; "
              "message.dispatchEvent(new Event('input')); document.querySelector('.git-commit button').click()")
    page.wait_for("dialog.open")
    page.eval("dialog.querySelector('.ink').click()")
    page.wait_for("Boolean(window.releaseCommit)")
    page.eval("document.querySelector('.git-tabs [data-name=History]').click()")
    assert page.eval("document.querySelectorAll('.commit-row').length") == 1
    page.eval("releaseCommit()")
    page.wait_for("document.querySelectorAll('.commit-row').length === 2")
    assert page.eval("document.querySelector('.git-tabs .on').dataset.name") == "History"
    assert page.eval("document.querySelector('.commit-row').textContent").endswith("second")
    page.eval("document.querySelector('.git-tabs [data-name=Changes]').click()")
    assert page.eval("document.querySelector('.git-files').textContent.includes('Nothing to commit')")


def test_sent_message_font_tracks_the_composer_size(client, chrome_page):
    page = chrome_page
    sid = create(client)
    chat = client.hub.controller(sid)
    chat.agent.journal("user", text="Hello")
    chat.agent.journal("assistant", text="Hi")
    chat.mine()
    start(page, client, sid)

    def sizes():
        page.wait_for("!!document.querySelector('#log .say')")
        return page.eval("['#input', '#log .you > .text', '#log .say']"
                         ".map(s => getComputedStyle(document.querySelector(s)).fontSize)")

    def choose(px):
        page.eval("void openSettings('appearance')")
        control = ("[...dialog.querySelectorAll('select')]"
                   ".find(s => s.ariaLabel === freehandI18n.translate('Font size'))")
        page.wait_for(f"Boolean({control})")
        page.eval(f"""(() => {{
            const size = {control};
            size.value = '{px}';
            size.dispatchEvent(new Event('change', {{bubbles: true}}));
            dialog.close();
        }})()""")

    assert sizes() == ["14px"] * 3
    choose(22)
    assert sizes() == ["22px"] * 3
    before = page.eval("performance.timeOrigin")
    page.call("Page.reload")
    page.wait_for(f"performance.timeOrigin !== {before}")
    assert sizes() == ["22px"] * 3
    choose(14)
    assert sizes() == ["14px"] * 3


def test_overview_commits_shows_the_branch_and_settings_is_one_window(client, chrome_page):
    sid = create(client)
    cwd = client.hub.cwd
    git(cwd, "init", "-b", "main")
    for key, value in (("user.name", "Test"), ("user.email", "test@example.invalid"), ("commit.gpgsign", "false")):
        git(cwd, "config", key, value)
    (cwd / "a.txt").write_text("1\n")
    git(cwd, "add", ".")
    git(cwd, "commit", "-m", "initial")
    (cwd / "a.txt").write_text("2\n")
    start(chrome_page, client, sid)
    # No remote: overview offers a commit with a message started from the files it touches.
    chrome_page.eval("freehandPanels.refresh({pr:false});")
    chrome_page.eval("document.querySelector('.workspace-menu').click()")
    chrome_page.wait_for("document.querySelector('.git-action')?.textContent.trim() === 'Commit'")
    assert "main" in chrome_page.eval("document.querySelector('#composer .chip.branch').textContent")
    chrome_page.eval("void document.querySelector('.git-action').click()")
    chrome_page.wait_for("document.querySelector('#dialog').open "
                         "&& document.querySelector('#dialog input')?.value === 'Update a.txt'")
    chrome_page.eval("document.querySelector('#dialog form').requestSubmit()")
    # Polling the assertion must not refresh/lock the index while the app is committing.
    wait_until(lambda: git(cwd, "--no-optional-locks", "status", "--porcelain") == "", what="the commit")
    assert git(cwd, "log", "-1", "--format=%s").strip() == "Update a.txt"
    # the side panel's tabs
    chrome_page.eval("freehandPanels.openPanel('git')")
    chrome_page.wait_for("[...document.querySelectorAll('.drawer-tabs button')].map((b) => b.textContent).join() "
                         "=== 'Changes,Files,Git,Preview'")
    # the workbench's pages are in the settings window, and a question it asks opens over it
    chrome_page.eval("void openSettings('trash')")
    chrome_page.wait_for("Boolean(document.querySelector('dialog.settings .workbench[data-section=trash]'))")
    tabs = chrome_page.eval("[...document.querySelectorAll('dialog.settings nav button')].map((b) => b.textContent)")
    assert {"Appearance", "Shortcuts", "Usage", "Workspaces", "Trash", "About"} <= set(tabs)
    assert "Advanced" not in tabs                     # each connection has its own Advanced settings instead
    chrome_page.eval("void confirmDialog('Sure?', 'Nothing happens.', 'Yes')")
    chrome_page.wait_for("Boolean(document.querySelector('dialog.stacked[open]')) && $('dialog').open")
    assert client.hub.controller(sid).agent.meta["model_calls"] == 0
    assert not chrome_page.exceptions


def test_skill_settings_keep_shared_skills_read_only_and_separate_from_project(default_profile, client, chrome_page):
    for root, name in [(default_profile, "managed-notes"), (default_profile.parent / ".agents", "shared-notes"),
                       (client.hub.cwd / ".agents", "project-notes")]:
        skill = root / "skills" / name / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(f"---\nname: {name}\ndescription: Example skill\n---\n", encoding="utf-8")
    start(chrome_page, client, create(client))
    chrome_page.eval("void openSettings('skills')")
    chrome_page.wait_for("document.body.innerText.includes('shared-notes')")
    groups = chrome_page.eval("""Array.from(document.querySelectorAll('.pane > h3'), h => {
        const card = h.nextElementSibling;
        return [h.innerText, card.innerText.split('\\n')[0], card.querySelectorAll('button').length];
    })""")
    assert ["Shared personal skills (read-only)", "shared-notes", 0] in groups
    assert ["From this project", "project-notes", 0] in groups
    # The workbench fetches managed skills separately after Settings renders the other groups.
    chrome_page.wait_for("document.querySelector('.pane .settings-more')?.innerText.includes('managed-notes')")
    assert chrome_page.eval("document.body.innerText.split('managed-notes').length === 2")


def test_linked_skill_settings_survive_removing_the_only_ordinary_skill(
        default_profile, client, chrome_page):
    root = default_profile / "skills"
    ordinary = root / "release-notes"
    ordinary.mkdir(parents=True)
    (ordinary / "SKILL.md").write_text(
        "---\nname: release-notes\ndescription: Write release notes\n---\n", encoding="utf-8")
    shared = default_profile.parent / "skill-library" / "library-source"
    shared.mkdir(parents=True)
    linked_text = "---\nname: example-skill\ndescription: A linked skill from a shared library.\n---\n"
    (shared / "SKILL.md").write_text(linked_text, encoding="utf-8")
    linked = root / "local-alias"
    linked.symlink_to(shared, target_is_directory=True)

    sid = create(client)
    start(chrome_page, client, sid)
    chrome_page.eval("freehandLanguage('en')")
    chrome_page.eval("void openSettings('skills')")
    rows = """[...document.querySelectorAll('.workbench[data-section=skills] > .card')].map(row => ({
        name: row.querySelector('b')?.textContent || '',
        detail: row.querySelector('.what span')?.textContent || '',
        badge: row.querySelector('.pill')?.textContent || '',
        buttons: [...row.querySelectorAll('button')].map(button => button.textContent),
    }))"""
    chrome_page.wait_for("Boolean(document.querySelector('.workbench[data-section=skills]'))")
    chrome_page.wait_for(f"{rows}.some(row => row.name === 'example-skill')")
    by_name = {row["name"]: row for row in chrome_page.eval(rows)}
    assert by_name["example-skill"] == {
        "name": "example-skill", "detail": "A linked skill from a shared library.",
        "badge": "Linked", "buttons": [],
    }
    assert by_name["release-notes"]["badge"] == ""
    assert by_name["release-notes"]["buttons"] == ["Edit", "Remove…"]

    chrome_page.eval(
        """[...document.querySelectorAll('.workbench[data-section=skills] > .card')]
          .find(row => row.querySelector('b')?.textContent === 'release-notes')
          .querySelectorAll('button')[1].click()""")
    chrome_page.wait_for("document.querySelector('dialog.stacked[open] h2')?.textContent === 'Remove skill?'")
    chrome_page.eval(
        """[...document.querySelectorAll('dialog.stacked[open] button')]
          .find(button => button.textContent === 'Remove').click()""")
    chrome_page.wait_for(f"{rows}.length === 1 && {rows}[0].name === 'example-skill'")
    assert not (root / "release-notes" / "SKILL.md").exists()
    assert osutil.is_link(linked) and (shared / "SKILL.md").read_text(encoding="utf-8") == linked_text
    assert chrome_page.eval("""Boolean(document.querySelector(
        '.workbench[data-section=skills] > .card.empty'))""") is False

    chrome_page.eval("document.querySelector('.settings-close').click()")
    chrome_page.wait_for("!$('dialog').open")
    chrome_page.eval("void openSettings('skills')")
    chrome_page.wait_for(f"{rows}.length === 1 && {rows}[0].badge === 'Linked'")
    assert chrome_page.eval(rows) == [{
        "name": "example-skill", "detail": "A linked skill from a shared library.",
        "badge": "Linked", "buttons": [],
    }]
    assert chrome_page.eval("""Boolean(document.querySelector(
        '.workbench[data-section=skills] > .card.empty'))""") is False
    assert client.hub.controller(sid).agent.meta["model_calls"] == 0
    assert not chrome_page.exceptions


def test_context_settings_are_opt_in_and_save_current_or_new_defaults(client, chrome_page):
    sid = create(client)
    start(chrome_page, client, sid)
    chrome_page.eval("void openSettings('context')")
    chrome_page.wait_for("Boolean(document.querySelector('.workbench[data-section=compaction] input'))")
    # a switch, off until the person turns it on; the thresholds show with it
    enabled = "document.querySelector('.workbench[data-section=compaction] .switch')"
    assert chrome_page.eval(enabled + ".getAttribute('aria-checked')") == "false"
    assert not chrome_page.eval("document.querySelector('[aria-label=\"Start at (tokens)\"]').checkVisibility()")
    chrome_page.eval(enabled + ".click(); "
                     "document.querySelector('[aria-label=\"Start at (tokens)\"]').value = '100000'; "
                     "[...document.querySelectorAll('.workbench button')].find(b => "
                     "b.textContent === 'Save').click()")
    chrome_page.wait_for("view.state.compaction?.enabled === true")
    assert client.hub.controller(sid).agent.cfg["compaction"]["threshold_tokens"] == 100000
    chrome_page.eval("const target = document.querySelector('.workbench[data-section=compaction] select'); "
                     "target.value = 'defaults'; target.dispatchEvent(new Event('change'))")
    # the new conversations' defaults are still off: saved as they are
    chrome_page.wait_for(enabled + ".getAttribute('aria-checked') === 'false'")
    chrome_page.eval("[...document.querySelectorAll('.workbench button')].find(b => "
                     "b.textContent === 'Save').click()")
    wait_until(lambda: session.read_settings().get("compaction", {}).get("enabled") is False,
               what="compaction defaults saved")
    assert client.hub.controller(sid).agent.cfg["compaction"]["enabled"]
    assert client.hub.controller(sid).agent.meta["model_calls"] == 0
    assert not chrome_page.exceptions


@pytest.mark.parametrize("history", [False, True])
def test_late_git_patches_do_not_replace_the_last_file_or_commit(client, chrome_page, history):
    page, cwd = chrome_page, client.hub.cwd
    git(cwd, "init", "-b", "main")
    for name in ("a.txt", "b.txt"):
        (cwd / name).write_text("original\n")
        git(cwd, "add", name)
        git(cwd, "commit", "-m", f"Add {name}")
        (cwd / name).write_text(f"edited {name}\n")
    start(page, client, create(client))
    page.eval("freehandWorkbench.open('git')")
    page.wait_for("document.querySelector('.git-patch')?.textContent.includes('edited a.txt')")
    if history:
        page.eval("document.querySelector('.git-tabs [data-name=History]').click()")
        first, second = ".commit-row:nth-child(2)", ".commit-row:first-child"
    else:
        first, second = '[data-path="a.txt"] .file-name', '[data-path="b.txt"] .file-name'
    page.eval("window.realApi = api; api = async (path, body) => { "
              "const data = await realApi(path, body); "
              "if (data?.patch && !window.release) await new Promise(go => window.release = go); "
              "return data; }")
    page.eval(f"document.querySelector('{first}').click()")
    page.wait_for("Boolean(window.release)")
    page.eval(f"document.querySelector('{second}').click()")
    expected = "Add b.txt" if history else "edited b.txt"
    patch = f"document.querySelector('.git-patch').textContent.includes('{expected}')"
    page.wait_for(patch)
    page.eval("release()")
    assert page.eval(patch)
    if not history:
        assert page.eval("document.querySelector('.git-files .on').dataset.path") == "b.txt"


def test_staged_rename_diff_shows_only_the_edited_line(client, chrome_page):
    sid = create(client)
    cwd = client.hub.cwd
    git(cwd, "init", "-b", "main")
    original = "first line\nsecond line\npending\nlast line\n"
    (cwd / "old.txt").write_text(original)
    git(cwd, "add", "old.txt")
    git(cwd, "commit", "-m", "initial")
    git(cwd, "mv", "old.txt", "new.txt")
    (cwd / "new.txt").write_text(original.replace("pending", "approved"))
    git(cwd, "add", "new.txt")

    start(chrome_page, client, sid)
    chrome_page.eval("freehandWorkbench.open('git')")
    rename = '.git-files [data-path="new.txt"]'
    chrome_page.wait_for(f"Boolean(document.querySelector('{rename} .st-R'))")
    chrome_page.wait_for("Boolean(document.querySelector('.git-patch'))")
    chrome_page.eval(f"document.querySelector('{rename} .file-name + button').click()")
    chrome_page.wait_for("Boolean(document.querySelector('.git-patch .d-add'))")
    assert chrome_page.eval("[...document.querySelectorAll('.git-patch .d-note')].map(e => e.textContent)") == [
        "rename from old.txt", "rename to new.txt"]
    changes = chrome_page.eval("""[...document.querySelectorAll('.git-patch .d-add, .git-patch .d-del')]
        .map(row => [row.className, row.querySelector('.d-text').textContent])""")
    assert changes == [["d-del", "pending"], ["d-add", "approved"]]


def test_unstage_a_rename_restores_both_paths_and_keeps_other_files_staged(client, chrome_page):
    sid = create(client)
    cwd = client.hub.cwd
    git(cwd, "init", "-b", "main")
    (cwd / "old.txt").write_text("original content\n")
    git(cwd, "add", "old.txt")
    git(cwd, "commit", "-m", "initial")
    git(cwd, "mv", "old.txt", "new.txt")
    (cwd / "other.txt").write_text("unrelated\n")
    git(cwd, "add", "other.txt")

    start(chrome_page, client, sid)
    chrome_page.eval("freehandWorkbench.open('git')")
    rename = '.git-files [data-path="new.txt"]'
    chrome_page.wait_for(f"Boolean(document.querySelector('{rename} .st-R'))")
    chrome_page.eval(f"document.querySelector('{rename} input').click()")
    chrome_page.eval("[...document.querySelectorAll('.git-selection button')].find(b => b.textContent === 'Unstage')"
                     ".click()")
    chrome_page.wait_for(f"Boolean(document.querySelector('{rename} .st-U'))")
    assert git(cwd, "diff", "--cached", "--name-status").splitlines() == ["A\tother.txt"]
    assert (cwd / "new.txt").read_text() == "original content\n"
    assert not (cwd / "old.txt").exists()


def test_failed_commit_keeps_edits_made_while_waiting(client, chrome_page):
    page, cwd = chrome_page, client.hub.cwd
    git(cwd, "init", "-b", "main")
    (cwd / "notes.md").write_text("one\n")
    git(cwd, "add", "notes.md")
    git(cwd, "commit", "-m", "initial")
    (cwd / "notes.md").write_text("two\n")  # Nothing staged: the real commit will fail.
    start(page, client, create(client))
    page.eval("freehandWorkbench.open('git')")
    page.eval("window.realApi = api; api = async (path, body) => { "
              "if (body?.action === 'commit') await new Promise(go => window.resumeCommit = go); "
              "return realApi(path, body); }")
    page.eval("window.message = document.querySelector('.git-message input'); "
              "message.value = 'first'; message.dispatchEvent(new Event('input')); "
              "document.querySelector('.git-commit button').click()")
    page.wait_for("dialog.open")
    page.eval("dialog.querySelector('.ink').click()")
    page.wait_for("Boolean(window.resumeCommit)")
    page.eval("message.value = 'replacement'; message.dispatchEvent(new Event('input')); resumeCommit()")
    page.wait_for("!$('notice').hidden && !document.querySelector('.git-commit button').disabled")
    page.eval("closeDrawer(); freehandWorkbench.open('git')")
    assert page.eval("document.querySelector('.git-message input').value") == "replacement"
    assert git(cwd, "log", "-1", "--format=%s").strip() == "initial"


def test_a_commit_message_being_written_survives_staging_and_goes_once_committed(client, chrome_page):
    sid = create(client)
    cwd = client.hub.cwd
    git(cwd, "init", "-b", "main")
    git(cwd, "config", "user.email", "a@b.c")
    git(cwd, "config", "user.name", "A")
    (cwd / "notes.md").write_text("one\n")
    git(cwd, "add", ".")
    git(cwd, "commit", "-m", "initial")
    (cwd / "notes.md").write_text("two\n")
    start(chrome_page, client, sid)
    chrome_page.eval("freehandWorkbench.open('git')")
    chrome_page.wait_for("Boolean(document.querySelector('.git-files input[type=checkbox]'))")
    field = "[...document.querySelectorAll('.wb-field')].find(f => f.textContent.includes('Commit message'))"
    chrome_page.eval(f"(() => {{ const i = {field}.querySelector('input, textarea'); i.value = 'Say two'; "
                     "i.dispatchEvent(new Event('input')); })()")
    chrome_page.eval("document.querySelector('.git-files input[type=checkbox]').click()")
    chrome_page.eval("[...document.querySelectorAll('.workbench button')].find(b => b.textContent === 'Stage selected')"
                     ".click()")
    wait_until(lambda: git(cwd, "diff", "--cached", "--name-only").strip() == "notes.md", what="staged")
    # the panel is drawn again around the staged file, and what was written is still there
    chrome_page.wait_for("[...document.querySelectorAll('.git-files button')].some(b => b.textContent === 'Staged')")
    assert chrome_page.eval(f"{field}.querySelector('input, textarea').value") == "Say two"
    chrome_page.eval("[...document.querySelectorAll('.workbench button')].find(b => b.textContent === 'Commit staged')"
                     ".click()")
    chrome_page.wait_for("dialog.open")
    chrome_page.eval("[...document.querySelectorAll('#dialog button')].find(b => b.textContent === 'Commit').click()")
    wait_until(lambda: git(cwd, "log", "-1", "--format=%s").strip() == "Say two", what="the commit")
    chrome_page.eval("freehandWorkbench.open('git')")
    chrome_page.wait_for("document.querySelector('.git-content')?.textContent.includes('Working tree clean')")
    (cwd / "notes.md").write_text("three\n")
    chrome_page.eval("freehandWorkbench.open('git')")
    chrome_page.wait_for(f"Boolean({field})")
    assert chrome_page.eval(f"{field}.querySelector('input, textarea').value") == ""      # committed: let go
    assert not chrome_page.exceptions


def test_files_on_the_project_start_page_preserves_the_draft_without_a_model_call(client, chrome_page):
    cwd = client.hub.cwd
    (cwd / "src").mkdir()
    (cwd / "src" / "app.js").write_text("export const one = 1;\n")
    (cwd / "README.md").write_text("# Already here\n")
    chrome_page.navigate(server.address(client.httpd, client.hub))
    chrome_page.wait_for("Boolean(view.overview) && view.session === null && "
                         f"view.cwd === {json.dumps(str(cwd))}")
    chrome_page.eval("setInput('Keep this start-page draft'); "
                     "attach([new File(['attachment contents'], 'notes.txt', {type:'text/plain'})])")
    chrome_page.wait_for("view.files.length === 1")
    chrome_page.eval("freehandPanels.openPanel('files')")
    chrome_page.wait_for("Boolean(view.session) && Boolean(document.querySelector('#drawer .file-row'))")
    sid = chrome_page.eval("view.session")
    assert chrome_page.eval("input.value") == "Keep this start-page draft"
    assert chrome_page.eval("view.files[0].text") == "attachment contents"
    assert chrome_page.eval("draftKey()") == sid
    assert not chrome_page.eval("Object.keys(drafts).some(k => k.startsWith('new:'))")
    assert client.request(f"/api/sessions/{sid}")[1]["history"] == []
    assert client.hub.controller(sid).agent.meta["model_calls"] == 0
    names = chrome_page.eval("[...document.querySelectorAll('#drawer .file-row .file-name')]"
                             ".map(b => b.textContent.trim())")
    assert names == ["src", "README.md"]
    chrome_page.eval("[...document.querySelectorAll('#drawer .file-row .file-name')]"
                     ".find(b => b.textContent.trim() === 'README.md').click()")
    chrome_page.wait_for("document.querySelector('.preview-markdown')?.textContent.includes('Already here')")
    assert client.hub.controller(sid).agent.meta["model_calls"] == 0
    assert not chrome_page.exceptions


def test_repeated_files_clicks_share_one_empty_session(client, chrome_page):
    (client.hub.cwd / "README.md").write_text("# Already here\n")
    chrome_page.navigate(server.address(client.httpd, client.hub))
    chrome_page.wait_for("Boolean(view.overview) && view.session === null && Boolean(view.cwd)")
    # Hold the create response so several real tab clicks arrive before the first session exists.
    chrome_page.eval("""(() => {
      window.originalFetch = window.fetch;
      window.sessionCreates = 0;
      window.releaseSessionCreate = null;
      window.fetch = (path, options) => {
        if (path === '/api/sessions' && options?.method === 'POST') {
          sessionCreates++;
          return new Promise((resolve, reject) => {
            window.releaseSessionCreate = () => originalFetch(path, options).then(resolve, reject);
          });
        }
        return originalFetch(path, options);
      };
    })()""")
    chrome_page.eval("""(() => {
      freehandPanels.openPanel('files');
      document.querySelector('.drawer-tabs [data-panel=files]').click();
      document.querySelector('.workspace-menu').click();
      [...document.querySelectorAll('.workspace-overview button')].find(b => b.textContent.trim() === 'Files').click();
    })()""")
    chrome_page.wait_for("sessionCreates === 1 && Boolean(window.releaseSessionCreate)")
    chrome_page.eval("releaseSessionCreate()")
    chrome_page.wait_for("Boolean(view.session) && Boolean(document.querySelector('#drawer .file-row'))")
    chrome_page.eval("freehandPanels.openPanel('files'); freehandPanels.openPanel('files')")
    chrome_page.wait_for("Boolean(document.querySelector('#drawer .file-row'))")
    sid = chrome_page.eval("view.session")
    assert chrome_page.eval("sessionCreates") == 1
    assert len(client.hub.controllers) == 1
    assert client.hub.controller(sid).agent.meta["model_calls"] == 0
    assert not chrome_page.exceptions


def test_files_after_switch_does_not_wait_for_previous_project(client, chrome_page, tmp_path):
    from browser_ui import click

    other = tmp_path / 'second'
    other.mkdir()
    (other / 'second.md').write_text('B')
    session.set_trust(other, True)
    page = chrome_page
    page.navigate(server.address(client.httpd, client.hub))
    page.wait_for('Boolean(view.overview) && !view.session && Boolean(view.cwd)')
    page.eval('''(() => {
      const send = window.fetch;
      window.projects = [];
      window.fetch = async (path, options) => {
        if (path === '/api/sessions' && options?.method === 'POST') {
          projects.push(JSON.parse(options.body).cwd);
          if (projects.length === 1) {
            await new Promise(r => window.releaseFirst = r);
            const response = await send(path, options);
            window.firstDone = true;
            return response;
          }
        }
        return send(path, options);
      };
    })()''')
    click(page, '.panel-toggle')
    page.wait_for('!!window.releaseFirst')
    page.eval(f'openFolder({json.dumps(str(other))})')
    page.wait_for(f'view.cwd === {json.dumps(str(other))} && !view.opening')
    page.eval("setInput('second draft')")
    click(page, '.panel-toggle')
    page.wait_for("Boolean(view.session) && $('drawer').textContent.includes('second.md')")
    sid = page.eval('view.session')
    page.eval('releaseFirst()')
    page.wait_for('!!window.firstDone')
    assert page.eval('projects') == [str(client.hub.cwd), str(other)]
    state = page.eval("[view.session, view.cwd, input.value, $('drawer').hidden]")
    assert state == [sid, str(other), 'second draft', False]
    assert client.hub.controller(sid).agent.meta['model_calls'] == 0


def test_only_the_latest_pending_files_click_draws_the_drawer(client, chrome_page):
    (client.hub.cwd / "README.md").write_text("# Already here\n")
    chrome_page.navigate(server.address(client.httpd, client.hub))
    chrome_page.wait_for("Boolean(view.overview) && view.session === null && Boolean(view.cwd)")
    chrome_page.eval("""(() => {
      window.originalFetch = window.fetch;
      window.releaseSessionCreate = null;
      window.fetch = (path, options) => {
        if (path === '/api/sessions' && options?.method === 'POST') {
          return new Promise((resolve, reject) => {
            window.releaseSessionCreate = () => originalFetch(path, options).then(resolve, reject);
          });
        }
        return originalFetch(path, options);
      };
    })()""")
    chrome_page.eval("void freehandPanels.openPanel('files')")
    chrome_page.wait_for("Boolean(window.releaseSessionCreate)")
    # A newer explicit start flows through the same pending creation but must be the one left open.
    chrome_page.eval("view.nextWorktree = {branch:'freehand/from-files', base:'main'}; "
                     "void freehandPanels.openPanel('files')")
    chrome_page.wait_for("Boolean(document.querySelector('#drawer .panel-empty'))")
    chrome_page.eval("view.nextWorktree = null; releaseSessionCreate()")
    chrome_page.wait_for("Boolean(view.session)")
    chrome_page.eval("new Promise(resolve => setTimeout(resolve, 100))")
    assert chrome_page.eval("Boolean(document.querySelector('#drawer .panel-empty'))")
    assert chrome_page.eval("document.querySelector('#drawer .workbench').dataset.section") == "files"
    assert len(client.hub.controllers) == 1
    assert not chrome_page.exceptions


def test_files_keeps_explicit_start_for_no_project_and_a_preselected_worktree(client, chrome_page):
    chrome_page.navigate(server.address(client.httpd, client.hub))
    chrome_page.wait_for("Boolean(view.overview) && view.session === null && Boolean(view.cwd)")
    chrome_page.eval("view.nextWorktree = {branch:'freehand/from-files', base:'main'}")
    chrome_page.eval("freehandPanels.openPanel('files')")
    chrome_page.wait_for("Boolean(document.querySelector('#drawer .panel-empty'))")
    assert chrome_page.eval("view.session") is None
    assert chrome_page.eval("view.nextWorktree.branch") == "freehand/from-files"
    assert not client.hub.controllers
    assert chrome_page.eval("document.querySelector('#drawer .panel-empty button').textContent") == \
        "Start a conversation"
    chrome_page.eval("void openFolder(null)")
    chrome_page.wait_for("view.cwd === null && view.session === null")
    chrome_page.eval("freehandPanels.openPanel('files')")
    chrome_page.wait_for("Boolean(document.querySelector('#drawer .panel-empty'))")
    assert chrome_page.eval("view.session") is None
    assert not client.hub.controllers
    assert not chrome_page.exceptions


def test_files_shows_its_folder_as_steps_and_keeps_it_when_a_file_is_opened_and_closed(client, chrome_page):
    sid = create(client)
    cwd = client.hub.cwd
    (cwd / "src").mkdir()
    (cwd / "src" / "app.js").write_text("export const one = 1;\n")
    start(chrome_page, client, sid)
    chrome_page.eval("freehandPanels.openPanel('files')")
    chrome_page.wait_for("Boolean(document.querySelector('#drawer .file-row'))")
    folder = "[...document.querySelectorAll('#drawer .file-row .file-name')].find(b => b.textContent.trim() === %s)"
    chrome_page.eval(f"{folder % json.dumps('src')}.click()")
    # a file has the mark of its type here too, as where a reply names it
    chrome_page.wait_for(f"Boolean({folder % json.dumps('app.js')}?.querySelector('.file-type.fi-javascript'))")
    crumbs = "[...document.querySelectorAll('#drawer .crumb')].map(c => c.textContent).join('/')"
    chrome_page.wait_for(f"{crumbs}.endsWith('/src')")
    # the list's options are in its menu, not three pop-up menus above it
    assert chrome_page.eval("document.querySelectorAll('#drawer .workbench select').length") == 0
    chrome_page.eval(f"{folder % json.dumps('app.js')}.click()")
    chrome_page.wait_for("view.drawer === 'files' && !document.querySelector('.drawer-back').hidden")
    assert chrome_page.eval("document.querySelector('.drawer-tabs').hidden")
    chrome_page.eval("document.querySelector('.drawer-back').click()")
    # back in the folder the file was opened from
    chrome_page.wait_for(f"view.drawer === 'workbench' && {crumbs}.endsWith('/src')")
    chrome_page.eval("document.querySelector('#drawer .crumb').click()")
    chrome_page.wait_for("document.querySelectorAll('#drawer .crumb').length === 1")
    assert client.hub.controller(sid).agent.meta["model_calls"] == 0
    assert not chrome_page.exceptions


def test_files_keeps_the_last_folder_when_an_earlier_listing_arrives_late(client, chrome_page):
    page = chrome_page
    for name in ("first", "second"):
        folder = client.hub.cwd / name
        folder.mkdir()
        (folder / f"{name}.txt").write_text(name)
    start(page, client, create(client))
    page.eval("freehandWorkbench.open('files')")
    page.eval("window.realApi = api; api = async (path, body) => { "
              "const data = await realApi(path, body); "
              "if (data?.folder?.endsWith('first')) await new Promise(go => window.release = go); "
              "return data; }")
    click = "[...document.querySelectorAll('.file-row .folder')].find(b => b.textContent.trim() === '%s').click()"
    page.eval(click % "first")
    page.wait_for("Boolean(window.release)")
    page.eval(click % "second")
    listing = "document.querySelector('.file-tree').textContent.includes('second.txt')"
    page.wait_for(listing)
    page.eval("release()")
    assert page.eval(listing)
    page.eval("api = realApi; closeDrawer(); freehandWorkbench.open('files')")
    assert page.eval(listing)
    assert page.eval("document.querySelector('.crumb:last-child').textContent") == "second"


def test_activity_finds_questions_even_in_folded_and_pinned_conversations(client, chrome_page):
    from test_no_project import record

    page = chrome_page
    run, idle, other = (create(client, True) for _ in range(3))
    for sid, title in ((run, "Export"), (idle, "Edit"), (other, "Build")):
        record(client.hub.controller(sid).dir, title)
    client.hub.flag(run, "pinned", True)
    busy, draft = (client.hub.controller(sid) for sid in (run, idle))
    busy.busy = True
    try:
        questions = [{"title": "Format?"}, {"title": "File name?"}]
        busy.questions({"questions": questions}, lambda: None)
        draft.questions({"questions": questions[:1]}, lambda: None)
        start(page, client, other)
        page.wait_for("document.querySelectorAll('#sessions .asks').length === 3")
        page.eval("$('pinned-heading').click(); $('conversations-heading').click()")
        assert page.eval("$('pinned').classList.contains('folded') && $('conversations').classList.contains('folded')")
        badge = "document.querySelector('#inbox .badge.asks')"
        assert page.eval(f"{badge}?.getAttribute('aria-label')") == "To answer: 2"
        assert page.eval("document.querySelector('#inbox .running').textContent") == "1"
        page.eval("$('inbox').click()")
        page.wait_for("document.querySelector('.act-tabs .on')?.dataset.filter === 'answers'")
        assert page.eval("document.querySelector('.act-tabs .on .count').textContent") == "2"
        assert page.eval("[...document.querySelectorAll('.act-card .act-side')].map(b => b.innerText).sort()") == [
            "1 question", "2 questions"]
        assert page.eval(f"{badge}.querySelector('path').getAttribute('d') === ICONS.questionCircle")
        assert page.eval("[...document.querySelectorAll('.act-card')].every(c => "
                         "c.querySelector('.act-dot path')?.getAttribute('d') === ICONS.questionCircle)")
        page.eval("document.querySelector('.act-tabs [data-filter=running]').click()")
        page.wait_for("!!document.querySelector('.act-stop')")
        page.eval("document.querySelector('.act-tabs [data-filter=answers]').click()")
        page.wait_for("document.querySelectorAll('.act-card').length === 2")
        page.call("Emulation.setDeviceMetricsOverride", {"width": 375, "height": 820, "deviceScaleFactor": 1,
                                                         "mobile": False})
        assert page.eval("""(() => {
            const tabs = document.querySelector('.act-tabs');
            return tabs.scrollWidth === tabs.clientWidth;
        })()""")
        page.eval(f"document.querySelector('.act-card[data-id=\"{run}\"]').click()")
        page.wait_for(f"view.session === {run!r} && !$('questions').hidden")
        busy.questions.clear()
        draft.questions.clear()
        page.wait_for(f"{badge}.hidden")
        assert not page.exceptions
    finally:
        busy.busy = False


def test_activity_waits_for_first_load_and_switches_tabs_without_another_request(client, chrome_page):
    from test_no_project import record

    sid = create(client)
    record(client.hub.controller(sid).dir, "Check the documentation")
    record(session.create(client.hub.cwd, interactive=False), "Automated report")
    page = chrome_page
    start(page, client, sid)
    page.eval("""const originalFetch = window.fetch;
        window.taskRequests = 0;
        window.fetch = (url, ...args) => {
            if (!String(url).includes('/workbench/tasks')) return originalFetch(url, ...args);
            taskRequests++;
            return new Promise(resolve => {
                window.releaseTasks = () => resolve(originalFetch(url, ...args));
                window.failTasks = () => resolve(new Response('{"error":"Unavailable"}', {status: 503}));
            });
        };
        void freehandWorkbench.open('tasks')""")
    page.wait_for("Boolean(window.releaseTasks)")
    assert page.eval("document.querySelector('.workbench').innerText.trim()") == "Loading…"
    # Drive the one-second Activity clock without depending on browser scheduling.
    page.eval("""const interval = window.setInterval;
        window.setInterval = (fn, ms, ...args) => {
            if (ms !== 1000) return interval(fn, ms, ...args);
            window.tickActivity = () => { fn(); fn(); fn(); };
            window.setInterval = interval;
            return 0;
        };
        void releaseTasks()""")
    page.wait_for("Boolean(document.querySelector('.act-tabs .on'))")
    assert page.eval("""document.querySelector('.act-tabs [data-filter=all]').click();
        [...document.querySelectorAll('.act-card')].map(c => c.dataset.id)""") == [sid]
    assert page.eval("taskRequests") == 1
    assert page.eval("tickActivity(); tickActivity(); taskRequests") == 2
    page.eval("void failTasks()")
    page.wait_for("document.querySelector('.workbench .wb-error')?.innerText === 'Unavailable'")
    assert page.eval("document.querySelector('.act-card').dataset.id") == sid
    page.eval("tickActivity(); void releaseTasks()")
    page.wait_for("taskRequests === 3 && !document.querySelector('.workbench .wb-error')")


def test_activity_shows_known_work_before_history_and_expands_long_lists(client, chrome_page):
    from test_no_project import record

    page = chrome_page
    sid = create(client)
    record(client.hub.controller(sid).dir, "Focus")
    run = client.hub.controller(create(client))
    record(run.dir, "Running now", 2)
    run.busy = True
    try:
        start(page, client, sid)
        page.wait_for("document.querySelector('#inbox .running').textContent === '1'")
        page.eval("""const fetchOriginal = window.fetch;
            const historyRows = Array.from({length: 5000}, (_, i) => ({id: `job-${i}`, updated: 1,
                busy: false, title: `Job ${i}`, seen: 2, status: 'done'}));
            window.fetch = (url, ...args) => {
                if (!String(url).includes('/workbench/tasks')) return fetchOriginal(url, ...args);
                return new Promise(resolve => window.finishHistory = () => resolve(new Response(
                    JSON.stringify({items: historyRows}))))
            };
            void freehandWorkbench.open('tasks')""")
        page.wait_for("Boolean(window.finishHistory)")
        assert page.eval("document.querySelector('.act-card .act-title')?.textContent") == "Running now"
        page.eval("void finishHistory()")
        page.wait_for("Boolean(document.querySelector('.act-empty'))")
        page.eval("document.querySelector('.act-tabs [data-filter=all]').click()")
        count = "document.querySelectorAll('.act-card').length"
        first = page.eval(count)
        assert 0 < first <= 100
        page.eval("document.querySelector('.act-more').click()")
        assert first < page.eval(count) <= 2 * first
        page.eval("document.querySelector('.act-tabs [data-filter=running]').click()")
        assert page.eval(count) == 0
        assert page.eval("document.querySelector('.act-more').hidden")
    finally:
        run.busy = False


def test_activity_shows_what_runs_and_reviewing_folds_cards_away_with_undo(client, chrome_page):
    import time
    from test_no_project import record

    run, bad, done = (create(client, True) for _ in range(3))
    for sid, title in ((run, "Builds the site"), (bad, "Hit a limit"), (done, "Wrote the notes")):
        record(client.hub.controller(sid).dir, title, 1)
    client.hub.controller(bad).emit({"type": "turn_end", "status": "error", "summary": "Rate limit reached"})
    client.hub.controller(done).emit({"type": "turn_end", "status": "replied", "summary": ""})
    c = client.hub.controller(run)
    c.busy, c.asked_at = True, time.time() - 75
    c.emit({"type": "tool_start", "name": "bash", "args": {"command": "\nnpm test -- --watch=false\necho done"}})
    page = chrome_page
    start(page, client, run)                           # the open one counts as seen: not one of those
    page.eval(f"unmarkSeen({bad!r}, 0); unmarkSeen({done!r}, 0); drawSessions()")
    badges = "[...document.querySelectorAll('#inbox .badge:not([hidden])')].map(b => [b.textContent, b.title])"
    try:
        assert page.eval(badges) == [["1", "Running: 1"], ["2", "Needs review: 2"]]
        assert page.eval("new Set([...document.querySelectorAll('#inbox .badge:not([hidden])')]"
                         ".map(b => b.offsetTop)).size") == 1
        page.eval("freehandWorkbench.open('tasks')")
        page.wait_for("Boolean(document.querySelector('.act-card'))")
        # running: what it is doing now, and for how long
        assert page.eval("[...document.querySelectorAll('.act-card')].map(c => c.dataset.id)") == [run]
        assert page.eval("document.querySelector('.act-now').textContent") == "Working"
        assert not page.eval("document.querySelector('.act-now').title")
        assert page.eval("/^1:1\\d$/.test(document.querySelector('.act-clock').textContent)")
        assert page.eval("document.querySelector('.act-dot').classList.contains('working')")
        # stopping is a small square button named for a screen reader, there while the row is pointed at
        assert page.eval("document.querySelector('.act-stop').getAttribute('aria-label')") == "Stop"
        page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 1, "y": 1})
        page.wait_for("getComputedStyle(document.querySelector('.act-stop')).opacity === '0'")
        # a described step says what the conversation says, until the command finishes
        c.emit({"type": "tool_start", "name": "bash", "args": {"command": "ls", "description": "List the brand icons"}})
        page.wait_for("document.querySelector('.act-now').textContent === 'List the brand icons'")
        c.emit({"type": "tool_end", "name": "bash", "ok": True})
        c.emit({"type": "model_call"})
        page.wait_for("document.querySelector('.act-now').textContent === 'Thinking'")
        c.emit({"type": "text", "delta": "Done"})
        page.wait_for("document.querySelector('.act-now').textContent === 'Writing'")
        assert not page.eval("document.querySelector('.act-now').classList.contains('cmd')")
        counts = "Object.fromEntries([...document.querySelectorAll('.act-tabs button')].map(b => " \
                 "[b.dataset.filter, b.querySelector('.count').textContent]))"
        assert page.eval(counts) == {"answers": "", "running": "1", "failed": "1", "unread": "2", "all": ""}
        # failed: reviewed, the card folds away; Undo brings it back
        page.eval("document.querySelector('.act-tabs [data-filter=failed]').click()")
        page.wait_for(f"document.querySelector('.act-card')?.dataset.id === {bad!r}")
        assert page.eval("document.querySelector('.act-now.bad').textContent") == "Failed: Rate limit reached"
        page.eval("document.querySelector('.act-review').click()")
        assert page.eval("document.querySelector('.act-card').classList.contains('leaving')")
        page.wait_for("!document.querySelector('.act-card') && Boolean(document.querySelector('.act-empty'))")
        assert page.eval(counts)["failed"] == ""
        assert "Marked as reviewed" in page.eval("$('toasts').textContent")
        page.eval("[...document.querySelectorAll('#toasts button')].find(b => b.textContent === 'Undo').click()")
        page.wait_for(f"document.querySelector('.act-card:not(.leaving)')?.dataset.id === {bad!r}")
        # needs review: all at once
        page.eval("document.querySelector('.act-tabs [data-filter=unread]').click()")
        page.wait_for("document.querySelectorAll('.act-card').length === 2 && !document.querySelector('.act-all').hidden")
        page.eval("document.querySelector('.act-all').click()")
        page.wait_for("!document.querySelector('.act-card') && "
                      "document.querySelector('.act-empty h3')?.textContent === 'All caught up'")
        assert page.eval(badges) == [["1", "Running: 1"]]
        assert not page.exceptions
    finally:
        c.busy = False


def test_a_turn_says_what_it_is_doing():
    from freehand.control import doing

    now = doing({"type": "model_call"}, None)
    assert now == {"kind": "thinking"}
    now = doing({"type": "tool_start", "name": "bash", "args": {"command": "\n  make all\nmake test"}}, now)
    assert now == {"kind": "command", "text": "make all"}
    assert doing({"type": "tool_output"}, now) is now
    now = doing({"type": "text", "delta": "Done"}, doing({"type": "tool_end"}, now))
    assert doing({"type": "text", "delta": "."}, now) is now and now["kind"] == "writing"
    assert doing({"type": "tool_start", "name": "read_image", "args": {}}, now) == {"kind": "tool", "text": "read_image"}
    assert doing({"type": "turn_end", "status": "replied"}, now) is None
    # A described step belongs only to the running command.
    step = {"type": "tool_start", "name": "bash", "args": {"command": "make", "description": "Build the site"}}
    now = doing(step, None)
    assert now == {"kind": "command", "text": "Build the site", "label": "Build the site"}
    now = doing({"type": "model_call"}, doing({"type": "tool_end"}, now))
    assert now == {"kind": "thinking"}
    assert doing({"type": "turn_end"}, now) is None


def test_drive_paths_are_navigable_and_match_git_in_changed_files(client, chrome_page, monkeypatch):
    sid = create(client)
    start(chrome_page, client, sid)
    root = r'C:\Work\Sample Project'
    folder = root + r'\src\组件'
    real_get = client.hub.workbench.get
    visited = []

    def files(action, data):
        if action != 'files':
            return real_get(action, data)
        visited.append(data.get('path'))
        return {'folder': folder, 'root': root, 'items': [
            {'path': folder + '\\' + name, 'name': name, 'bytes': 1024, 'modified': 0, 'directory': False}
            for name in ('app.py', 'unchanged.py')]}

    monkeypatch.setattr(client.hub.workbench, 'get', files)
    changes = {'files': [{'path': 'src/组件/app.py'}]}
    monkeypatch.setattr(client.hub.controller(sid), 'changes', lambda commit, to: changes)
    page = chrome_page
    page.eval("freehandWorkbench.open('files')")
    page.wait_for("document.querySelectorAll('.file-row').length === 2")
    assert page.eval("[...document.querySelectorAll('.files-bar .crumb')].map(e=>e.textContent)") == [
        'Sample Project', 'src', '组件']
    assert page.eval('baseName(' + json.dumps(folder + r'\app.py') + ')') == 'app.py'
    assert page.eval('baseName(' + json.dumps(r'/src/a\b.py') + ')') == r'a\b.py'
    page.eval('document.querySelector(\'[aria-label="Folder actions"]\').click()')
    page.eval("[...document.querySelectorAll('.pop button')].find(e=>e.textContent.includes('Changed files')).click()")
    page.wait_for("document.querySelectorAll('.file-row').length === 1")
    assert page.eval("document.querySelector('.file-row .file-name').textContent") == 'app.py'
    page.eval("document.querySelectorAll('.files-bar .crumb')[1].click()")
    wait_until(lambda: visited[-1] == root + r'\src', what='native parent path')
    assert not page.exceptions and not client.hub.controller(sid).agent.meta['model_calls']


def test_git_diff_header_uses_the_filename_even_when_git_quotes_non_ascii_paths(client, chrome_page):
    page, cwd = chrome_page, client.hub.cwd
    name = "файл проверки.txt"
    git(cwd, "init", "-b", "main")
    git(cwd, "config", "core.quotePath", "true")
    (cwd / name).write_text("old\n")
    git(cwd, "add", name)
    git(cwd, "commit", "-m", "initial")
    (cwd / name).write_text("new\n")
    start(page, client, create(client))
    page.eval("freehandWorkbench.open('git')")
    page.wait_for("Boolean(document.querySelector('.git-patch .d-file'))")
    assert page.eval("document.querySelector('.git-patch summary span').textContent") == name
    assert page.eval("document.querySelector('.git-patch .d-file').dataset.path") == name
    page.eval("document.querySelector('.git-tabs [data-name=History]').click(); "
              "document.querySelector('.commit-row').click()")
    page.wait_for("document.querySelector('.git-patch').textContent.includes('diff --git')")
    assert f"diff --git a/{name} b/{name}" in page.eval("document.querySelector('.git-patch').textContent")
    assert git(cwd, "config", "core.quotePath").strip() == "true"


def test_the_git_panel_of_a_folder_outside_a_repository_explains_and_offers_nothing_to_retry(client, chrome_page):
    sid = create(client)
    start(chrome_page, client, sid)
    chrome_page.eval("freehandWorkbench.open('git')")
    chrome_page.wait_for("Boolean(document.querySelector('#drawer-body .panel-empty'))")
    said = chrome_page.eval("document.querySelector('#drawer-body .workbench').textContent")
    assert said.startswith("Not a Git repository") and "fatal" not in said
    assert not chrome_page.eval("Boolean(document.querySelector('#drawer-body .workbench :is(button, .wb-error)'))")
    assert not chrome_page.exceptions


def test_git_names_an_untracked_file_as_a_person_would_and_offers_the_commit_once_something_is_staged(
        client, chrome_page):
    sid = create(client)
    cwd = client.hub.cwd
    git(cwd, "init", "-b", "main")
    (cwd / "new.md").write_text("one\n")
    start(chrome_page, client, sid)
    chrome_page.eval("freehandWorkbench.open('git')")
    chrome_page.wait_for("Boolean(document.querySelector('.git-files .git-st'))")
    assert chrome_page.eval("(s => [s.textContent, s.title])(document.querySelector('.git-files .git-st'))") == [
        "U", "Untracked"]
    commit = "[...document.querySelectorAll('.git-commit .btn')].find(b => b.textContent === 'Commit staged')"
    assert not chrome_page.eval(f"{commit}.classList.contains('ink')")
    assert chrome_page.eval("document.querySelector('.git-message input').placeholder") == "Commit message"
    git(cwd, "add", ".")
    chrome_page.eval("freehandWorkbench.open('git')")
    chrome_page.wait_for(f"{commit}?.classList.contains('ink')")
    assert chrome_page.eval("document.querySelector('.git-files .git-st').textContent") == "A"
    assert not chrome_page.exceptions


def test_resetting_unsupported_key_frees_the_restored_defaults(client, chrome_page):
    page = chrome_page
    page.call("Page.addScriptToEvaluateOnNewDocument", {"source": """
        localStorage.setItem('freehand.keybindings', JSON.stringify({
          settings: 'Mod+K', switcher: 'Mod+N', new: 'Mod+]', sidebar: 'Alt+9'
        }));
        window.freehandDesktop = {platform: 'win32', setShortcuts: async keys => { window.menuKeys = keys; }};
    """})
    start(page, client, create(client))
    assert page.eval("recall('freehand.keybindings', {})") == {'sidebar': 'Alt+9'}
    assert page.eval("[menuKeys.new, menuKeys.switcher, menuKeys.settings]") == ['Mod+N', 'Mod+K', 'Mod+,']
    assert page.eval("new Set(Object.values(menuKeys)).size === Object.keys(menuKeys).length")


def test_saved_menu_bindings_preserve_swaps_but_not_duplicates_or_reserved_keys(client, chrome_page):
    page = chrome_page
    page.call("Page.addScriptToEvaluateOnNewDocument", {"source": """
        localStorage.setItem('freehand.keybindings', JSON.stringify({
          new: 'Mod+K', settings: 'Mod+Q', sidebar: 'Alt+9', tasks: 'Alt+9', files: 'Alt+2', git: 'Alt+1'
        }));
        window.freehandDesktop = {platform: 'win32', setShortcuts: async keys => { window.menuKeys = keys; }};
    """})
    start(page, client, create(client))
    assert page.eval("recall('freehand.keybindings', {})") == {'sidebar': 'Alt+9', 'files': 'Alt+2', 'git': 'Alt+1'}
    assert page.eval("[menuKeys.new, menuKeys.settings, menuKeys.tasks]") == ['Mod+N', 'Mod+,', 'Alt+4']
    assert page.eval("new Set(Object.values(menuKeys)).size === Object.keys(menuKeys).length")


def test_unsupported_shortcut_does_not_block_the_next_menu_update(client, chrome_page):
    page = chrome_page
    page.call("Page.addScriptToEvaluateOnNewDocument", {"source": """
        window.freehandDesktop = {platform: 'linux', setShortcuts: async keys => { window.menuKeys = keys; }};
    """})
    start(page, client, create(client))
    page.eval("void openSettings('shortcuts')")
    page.wait_for("Boolean(dialog.querySelector('.keys-button'))")
    page.eval("""dialog.querySelectorAll('.keys-button')[1].click();
        document.dispatchEvent(new KeyboardEvent('keydown', {key: ']', code: 'BracketRight', ctrlKey: true}))""")
    assert page.eval("recall('freehand.keybindings', {})") == {}
    page.eval("""dialog.querySelector('.keys-button').click();
        document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Y', ctrlKey: true, shiftKey: true}))""")
    assert page.eval("[menuKeys.new, menuKeys.switcher]") == ["Mod+Shift+Y", "Mod+K"]
