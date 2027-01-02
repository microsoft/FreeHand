"""Commit history stays readable in narrow panels without losing keyboard, clipboard or diff behavior."""
from __future__ import annotations

import pytest

from browser_ui import click, key, review_screenshots
from test_web_daily import hold_requests
from test_web_workbench import start
from test_workbench import create, git
import test_web_e2e as e2e
import test_workbench as wb

client = wb.client
chrome_page = e2e.chrome_page


@pytest.fixture
def history(client, chrome_page):
    cwd = client.hub.cwd
    git(cwd, 'init', '-b', 'feature/readable-git-history')
    messages = ['Start history', '<img src=x onerror=window.historyXss=1> review filename handling',
                'Make history readable without clipping ' + 'LongCommitTitle' * 18]
    for i, message in enumerate(messages):
        (cwd / 'example.txt').write_text(f'change {i} ' + 'long diff content ' * 60 + '\n')
        git(cwd, 'add', 'example.txt')
        git(cwd, 'commit', '-m', message)
    start(chrome_page, client, create(client))
    chrome_page.eval("freehandPanels.openPanel('git')")
    chrome_page.wait_for("Boolean(document.querySelector('.git-tabs [data-name=History]'))")
    click(chrome_page, '.git-tabs [data-name=History]')
    chrome_page.wait_for("document.querySelectorAll('.commit-row').length === 3")
    return chrome_page


def test_history_rows_wrap_titles_and_keep_metadata_inside_the_panel(history):
    page = history
    for width, drawer in [(1440, 740), (1180, 500), (820, 340), (390, 340), (320, 340)]:
        page.set_viewport(width, 820)
        page.eval(f"$('app').style.setProperty('--drawer-width', '{drawer}px')")
        assert page.eval("""(() => {
            const list = document.querySelector('.git-history-list'), content = document.querySelector('.git-content');
            return list.scrollWidth <= list.clientWidth && content.scrollWidth <= content.clientWidth
              && document.querySelector('.git-tabs').scrollWidth <= document.querySelector('.git-tabs').clientWidth
              && [...list.querySelectorAll('.commit-row')].every(row => {
                const r = row.getBoundingClientRect(), bounds = list.getBoundingClientRect();
                return r.left >= bounds.left && r.right <= bounds.right && row.scrollWidth <= row.clientWidth
                  && row.querySelector('.commit-author').clientWidth > 0 && row.title
                  && getComputedStyle(row).textAlign === 'left' && getComputedStyle(row).boxShadow === 'none';
              });
        })()""")
    assert page.eval("document.querySelector('.commit-head').textContent") == 'HEAD'
    assert page.eval("document.querySelector('.commit-subject').textContent").startswith('Make history readable')
    assert page.eval("document.querySelector('.commit-subject').textContent") == page.eval(
        "document.querySelector('.commit-row').title")
    assert page.eval("document.querySelector('.commit-row img')") is None
    review_screenshots(page, 'git-history-mobile')
    page.set_viewport(1440, 900)
    page.eval("$('app').style.setProperty('--drawer-width', '620px')")
    review_screenshots(page, 'git-history-desktop')


def test_history_filters_copies_and_opens_a_commit_with_the_keyboard(history):
    page = history
    sha = page.eval("document.querySelector('.commit-row').dataset.commit")
    page.eval("window.copiedCommit = ''; Object.defineProperty(navigator, 'clipboard', "
              "{configurable:true,value:{writeText:async text=>{window.copiedCommit=text}}})")
    click(page, '.commit-copy')
    assert page.eval('copiedCommit') == sha
    assert page.eval("document.querySelector('.git-history-detail').hidden")
    page.eval("document.querySelector('.commit-row').focus()")
    key(page, 'ArrowDown')
    key(page, 'Enter')
    page.wait_for("document.querySelector('.git-patch').textContent.includes('review filename handling')")
    assert page.eval("document.activeElement.matches('.commit-row[aria-pressed=true]')")
    assert page.eval("document.querySelectorAll('.commit-row[aria-pressed=true]').length") == 1
    assert page.eval("document.querySelector('.git-commit-subject').textContent").startswith('<img src=x')
    assert page.eval("typeof window.historyXss") == 'undefined'
    assert page.eval("document.querySelector('.git-content').scrollWidth <= "
                     "document.querySelector('.git-content').clientWidth")
    click(page, '[aria-label="Close commit preview"]')
    assert page.eval("document.querySelector('.git-history-detail').hidden")
    assert page.eval("document.activeElement.matches('.commit-row')")
    click(page, '.git-history-search')
    page.call('Input.insertText', {'text': 'filename'})
    assert page.eval("document.querySelectorAll('.git-history-item:not([hidden])').length") == 1
    assert page.eval("document.querySelector('.git-history-count').textContent") == '1 of 3 commits'
    page.eval("document.querySelector('.git-history-search').select()")
    page.call('Input.insertText', {'text': 'no matching message'})
    assert page.eval("document.querySelector('.git-history-empty').checkVisibility()")
    assert page.eval("document.querySelector('.git-history-count').textContent") == '0 of 3 commits'


def test_filtering_invalidates_a_pending_commit_preview(history):
    page = history
    hold_requests(page, "path.startsWith('/api/workbench/git-commit?')")
    click(page, '.commit-row')
    page.wait_for('held.length === 1')
    assert page.eval("document.querySelector('.git-history-detail').getAttribute('aria-busy')") == 'true'
    click(page, '.git-history-search')
    page.call('Input.insertText', {'text': 'no matching message'})
    assert page.eval("document.querySelector('.git-history-detail').hidden")
    page.eval('held[0].resume()')
    assert page.eval("document.querySelector('.git-history-detail').hidden")
    assert page.eval("document.querySelectorAll('.commit-row[aria-pressed=true]').length") == 0
    assert page.eval("!document.querySelector('.git-history-detail').hasAttribute('aria-busy')")


def test_history_shows_an_empty_state_before_the_first_commit(client, chrome_page):
    git(client.hub.cwd, 'init', '-b', 'main')
    start(chrome_page, client, create(client))
    chrome_page.eval("freehandPanels.openPanel('git')")
    chrome_page.wait_for("Boolean(document.querySelector('.git-tabs'))")
    click(chrome_page, '.git-tabs [data-name=History]')
    assert chrome_page.eval("document.querySelector('.git-history-empty').textContent") == 'No commits yet.'
    assert chrome_page.eval("document.querySelector('.git-history-search').disabled")
    assert chrome_page.eval("document.querySelector('.git-history-detail').hidden")


def test_history_keeps_the_filter_when_git_refreshes(history):
    page = history
    click(page, '.git-history-search')
    page.call('Input.insertText', {'text': 'filename'})
    page.eval("window.previousHistory = document.querySelector('.git-history-list')")
    click(page, '#drawer-tools .refresh')
    page.wait_for("!previousHistory.isConnected && Boolean(document.querySelector('.git-history-search'))")
    assert page.eval("document.querySelector('.git-tabs .on').dataset.name") == 'History'
    assert page.eval("document.querySelector('.git-history-search').value") == 'filename'
    assert page.eval("document.querySelector('.git-history-count').textContent") == '1 of 3 commits'


def test_history_can_retry_a_failed_preview_without_losing_selection(history):
    page = history
    page.eval("window.historyApi = api; window.failCommit = true; api = async (path, body) => { "
              "if (path.startsWith('/api/workbench/git-commit?') && failCommit) { "
              "failCommit = false; throw new Error('Commit could not be loaded. Try again.'); } "
              "return historyApi(path, body); }")
    click(page, '.commit-row')
    page.wait_for("document.querySelector('.git-history-status').classList.contains('wb-error')")
    assert page.eval("!document.querySelector('.git-history-detail').hasAttribute('aria-busy')")
    click(page, '.commit-row')
    page.wait_for("document.querySelector('.git-patch').textContent.includes('Make history readable')")
    assert page.eval("!document.querySelector('.git-history-status').classList.contains('wb-error')")
    assert page.eval("document.querySelectorAll('.commit-row[aria-pressed=true]').length") == 1


def test_selected_commit_has_visible_edges_in_high_contrast(history):
    page = history
    page.call('Emulation.setEmulatedMedia', {'features': [{'name': 'forced-colors', 'value': 'active'}]})
    click(page, '.commit-row')
    page.wait_for("document.querySelector('.git-patch').textContent.includes('Make history readable')")
    selected = "document.querySelector('.commit-row[aria-pressed=true]')"
    assert page.eval(f"getComputedStyle({selected}).outlineStyle") == 'solid'
    assert page.eval("document.querySelector('.git-content').scrollWidth <= "
                     "document.querySelector('.git-content').clientWidth")


def test_long_history_scrolls_inside_the_list(client, chrome_page):
    cwd = client.hub.cwd
    git(cwd, 'init', '-b', 'ui-redesign-v2')
    messages = [
        'Restore the custom neumorphic UI on the current upstream baseline',
        'Keep answers from services that send empty events or odd usage',
        'Keep terminal scrollbars from changing the fitted width',
        'Keep commit search when refreshing the Git panel',
        'Separate commit subjects from metadata',
        'Add keyboard navigation and copy controls to Git history',
        'Keep selected commit previews up to date',
        'Polish the Git history layout for desktop and mobile',
    ]
    for n, message in enumerate(messages):
        (cwd / 'example.txt').write_text(f'change {n} ' + 'long diff content ' * 60 + '\n')
        git(cwd, 'add', 'example.txt')
        git(cwd, 'commit', '-m', message)
    page = chrome_page
    start(page, client, create(client))
    page.eval("freehandPanels.openPanel('git')")
    page.wait_for("Boolean(document.querySelector('.git-tabs [data-name=History]'))")
    click(page, '.git-tabs [data-name=History]')
    for width, height in ((1440, 900), (390, 820)):
        page.set_viewport(width, height)
        page.eval("$('app').style.setProperty('--drawer-width', '620px')")
        assert page.eval("document.querySelector('.git-history-list').scrollHeight > "
                         "document.querySelector('.git-history-list').clientHeight")
        assert page.eval("$('drawer-body').scrollWidth <= $('drawer-body').clientWidth")
        review_screenshots(page, f'git-history-polished-{width}')
    click(page, '.commit-row')
    page.wait_for("document.querySelector('.git-patch').textContent.includes('Polish the Git history')")
    assert page.eval("document.querySelector('.git-patch').scrollWidth > "
                     "document.querySelector('.git-patch').clientWidth")
    assert page.eval("document.querySelector('.git-content').scrollWidth <= "
                     "document.querySelector('.git-content').clientWidth")
