"""Language packs are local UI data, not instructions to the model."""
from __future__ import annotations

import json
from pathlib import Path
import re
import runpy
import zlib

import pytest

from freehand import gitflow, server, session
import test_gitflow as gitflow_tests
import test_web_e2e as e2e
import test_workbench as wb
from test_web_workbench import start

locales = runpy.run_path(str(Path(__file__).parents[1] / "scripts/web_locales.py"))
client = wb.client
chrome_page = e2e.chrome_page


def test_switch_languages_without_reloading_or_translating_content(client, chrome_page):
    page = chrome_page
    sid = wb.create(client)
    start(page, client, sid)
    page.eval("void freehandWorkbench.open('appearance')")
    selector = "document.querySelector('#dialog select[aria-label=Language]')"
    page.wait_for(f"Boolean({selector})")
    page.eval(f"window.picker = {selector}; window.choose = code => {{picker.value = code; "
              "picker.dispatchEvent(new Event('change')); return true}")
    options = page.eval("Array.from(picker.options, o => o.value)")
    assert set(options) == {'en', 'zh', 'zh-TW', 'ja', 'ko', 'es', 'fr', 'de', 'pt-BR', 'ru', 'it', 'tr',
                            'vi', 'id', 'pl', 'uk'}
    page.eval("""$('input').value = 'Settings';
        const sample = el('div', 'welcome');
        sample.append(el('code', '', 'Copy'), el('span', 'file-name', 'Settings'), el('span', 'raw', 'Files'));
        log.append(sample, el('div', 'say', 'Settings'), el('div', 'you', 'Search'));
        window.badge = el('span', '', 'Copy'); badge.title = 'Close'; $('side').append(badge)""")
    for code, settings, language in [('ja', '設定', '言語'), ('fr', 'Paramètres', 'Langue'),
                                     ('zh', '设置', '语言'), ('zh-TW', '設定', '語言'), ('en', 'Settings', 'Language')]:
        page.eval(f"choose('{code}')")
        tag = 'zh-CN' if code == 'zh' else code
        page.wait_for(f"document.documentElement.lang === '{tag}' && $('settings').textContent === '{settings}'")
        assert page.eval("picker.getAttribute('aria-label')") == language
        assert page.eval("[$('input').value, sample.textContent, sample.nextSibling.textContent, "
                         "sample.nextSibling.nextSibling.textContent]") == ['Settings', 'CopySettingsFiles',
                                                                            'Settings', 'Search']
        if code == 'ja':
            page.eval("badge.title = 'Copy'")
            page.wait_for("badge.title === 'コピー'")
        if code == 'fr':
            assert page.eval("[badge.title, badge.textContent]") == ['Copier', 'Copier']
    assert page.eval("[badge.title, badge.textContent]") == ['Copy', 'Copy']
    page.eval("choose('de'); choose('en')")
    page.eval("import('./locale-de.js').then(() => true)")
    assert page.eval("document.documentElement.lang") == 'en'
    page.eval("choose('pt-BR')")
    page.wait_for("document.documentElement.lang === 'pt-BR'")
    page.eval('freehandStorage.flush()')
    page.navigate(server.address(client.httpd, client.hub))
    page.wait_for("document.documentElement.lang === 'pt-BR' && $('settings').textContent === 'Configurações'")
    page.eval("freehandLanguage('unknown')")
    page.wait_for("document.documentElement.lang === 'en' && $('settings').textContent === 'Settings'")
    assert client.hub.controller(sid).agent.meta['model_calls'] == 0
    assert not page.exceptions


def test_russian_title_tooltip_path_confirmation_and_undo_scope(client, chrome_page):
    page = chrome_page
    (client.hub.cwd / "reports").mkdir()
    sid = wb.create(client)
    # The title belongs to the user, even when it happens to match a translated label.
    session.set_title(client.hub.controller(sid).dir, "Settings")
    start(page, client, sid)
    page.eval("freehandLanguage('ru')")
    assert page.eval("[$('title').textContent, $('title').title]") == ["Settings", "Переименовать (Enter или F2)"]
    page.eval("""navigator.clipboard.writeText = async text => { window.copiedPath = text; };
        freehandWorkbench.open('files')""")
    page.wait_for("!!document.querySelector('.file-row .folder')")
    page.eval("document.querySelector('.file-row .folder').dispatchEvent(new MouseEvent('contextmenu'))")
    copy_path = "[...document.querySelectorAll('.pop button')].find(b => b.textContent === 'Копировать путь')"
    page.wait_for(f"!!{copy_path}")
    page.eval(f"{copy_path}.click()")
    toast = "document.querySelector('.toast-message')"
    page.wait_for(f"{toast}?.textContent === 'Путь скопирован'")
    assert page.eval("window.copiedPath").endswith("reports")
    # Keep this notification visible and check that switching languages reuses its English source.
    page.eval(f"{toast}.closest('.toast').dispatchEvent(new PointerEvent('pointerenter'))")
    page.eval("freehandLanguage('en')")
    assert page.eval(f"{toast}.textContent") == "Path copied"
    page.eval("freehandLanguage('ru')")
    assert page.eval(f"{toast}.textContent") == "Путь скопирован"

    page.eval("""showChanges(null, null, false, {label: 'Edit', patch: '',
        files: ['one', 'two'].map(path => ({path, status: 'M', added: 1, deleted: 0}))})""")
    page.wait_for("document.querySelectorAll('.d-list button').length === 2")
    page.wait_for("document.querySelector('.undo-these')?.textContent === 'Отменить все изменения'")
    page.eval("freehandLanguage('en')")
    page.wait_for("document.documentElement.lang === 'en'")
    assert page.eval("$('title').title") == "Rename (Enter or F2)"
    assert page.eval("document.querySelector('.undo-these').textContent") == "Undo these"


def test_packs_load_locally_and_keep_placeholders(client, chrome_page):
    page = chrome_page
    start(page, client, wb.create(client))
    web = Path(server.__file__).parent / 'web'
    files = {p.stem.removeprefix('locale-') for p in web.glob('locale-*.js')}
    assert files == set(page.eval('[...freehandI18n.languages.keys()]')) - {'en', 'zh'}
    page.set_viewport(390, 844)
    page.eval("void freehandWorkbench.open('appearance')")
    page.wait_for("Boolean(document.querySelector('[data-section=appearance] .card'))")
    assert list(locales["check"](web)) == []
    required = locales["catalog"](web / "i18n.js").keys()
    for code in sorted(files):
        code_js = json.dumps(code)
        messages = page.eval(f"import('./locale-' + {code_js} + '.js').then(pack => pack.default)")
        assert messages.keys() == required, (code, required ^ messages.keys())
        for key, text in messages.items():
            assert text.strip(), (code, key)
            if key.endswith(' '):
                assert text.endswith(' '), (code, key)
            assert sorted(re.findall(r'\$\d+', key)) == sorted(re.findall(r'\$\d+', text)), (code, key)
        page.eval(f'freehandLanguage({code_js})')
        assert page.eval("document.documentElement.lang") == code
        assert page.eval("[...dialog.querySelectorAll('.what, .card, .seg button')].every("
                         "n => n.scrollWidth <= n.clientWidth + 1)"), code
        assert page.eval("$('input').placeholder") == messages['Ask anything, or describe a task']
        assert page.eval("$('new').querySelector('span').textContent") == messages['New conversation']
        assert page.eval("freehandI18n.translate('New conversation in Copy $1')") == \
            messages['New conversation in $1'].replace('$1', 'Copy $1')
        assert page.eval("freehandI18n.translate('Untranslated label')") == 'Untranslated label'
        for source, key, values in [
            ('3d', '$1 d', ['3']),
            ('1 file changed', '$1 file changed', ['1']),
            ('24 files changed', '$1 files changed', ['24']),
            ('$0.19 estimated · 1 session', 'USD $1 estimated · $2 session', ['0.19', '1']),
            ('The service could not list models (HTTP 503). Try again later.',
             'The service could not list models (HTTP $1). Try again later.', ['503']),
            ('Changes since “Save $2”', 'Changes since “$1”', ['Save $2']),
            ('OpenAI API key', '$1 API key', ['OpenAI']),
            ('12 input tokens · 25 output tokens', '$1 input tokens · $2 output tokens', ['12', '25']),
            ('Demo · The Responses API, at localhost', '$1 · The $2 API, at $3', ['Demo', 'Responses', 'localhost']),
        ]:
            expected = re.sub(r'\$(\d+)', lambda m: values[int(m[1]) - 1], messages[key])
            assert page.eval(f'freehandI18n.translate({json.dumps(source)})') == expected, (code, source)
        label = 'All changes are committed on $1 and pushed to $2.'
        branch = 'update-$2'
        expected = messages[label].replace('$2', 'origin/main').replace('$1', branch)
        assert page.eval(f"freehandI18n.tr('{label}', '{branch}', 'origin/main')") == expected, code
    page.eval("freehandLanguage('zh')")
    assert page.eval("freehandI18n.translate('$1.25 estimated · 2 sessions')") == '预估 $1.25 · 2 个会话'
    assert not page.exceptions


def test_runtime_language_change_keeps_state_and_refreshes_dynamic_labels(client, chrome_page):
    page = chrome_page
    start(page, client, wb.create(client))
    page.eval("""void freehandWorkbench.open('files');
        view.files = [{name:'Settings', text:'x'.repeat(12345)}]; drawThumbs();
        const answer = el('div', 'say'); answer.innerHTML = markdown('[Copy](demo$1.js)');
        log.append(answer); answerFoot(answer, 0, 1600000000000);
        $('input').value = 'Keep draft';""")
    # The session's own changes load in the background and would replace the ones set below.
    page.wait_for("Boolean(document.querySelector('#drawer input')) && Boolean(view.changes)")
    page.eval("""window.filterBox = document.querySelector('#drawer input'); filterBox.value = 'Keep filter';
        document.querySelector('.workspace-menu').click();
        view.changes = {label:'Copy $1', files:[{}]}; window.dispatchEvent(new Event('freehand-changes'));""")
    for language in ('fr', 'de', 'en'):
        page.eval(f"freehandLanguage('{language}')")
        assert page.eval("document.querySelector('.overview-editor .menu-label').textContent === "
                         "freehandI18n.tr('Open in $1', 'VS Code')")
        assert page.eval("document.querySelector('.overview-changes').title === "
                         "freehandI18n.tr('What the files changed since “$1”', 'Copy $1')")
        assert page.eval("filterBox.isConnected && filterBox.value === 'Keep filter' && "
                         "filterBox.placeholder === freehandI18n.translate('Filter this folder')")
        assert page.eval("$('input').value") == 'Keep draft'
        assert page.eval("answer.querySelector('.file-open').textContent") == 'Copy'
        assert page.eval("answer.querySelector('.file-open').title === "
                         "freehandI18n.tr('Preview $1', 'demo$1.js')")
        assert page.eval("document.querySelector('#thumbs .file').title === freehandI18n.tr("
                         "'$1 · $2 characters, sent with the message', 'Settings', "
                         "(12345).toLocaleString(document.documentElement.lang))")
        assert page.eval("answer.querySelector('time').title === "
                         "new Date(1600000000000).toLocaleString(document.documentElement.lang)")
    assert not page.exceptions


def test_first_visit_uses_browser_preference_but_saved_choice_wins(client, chrome_page):
    page = chrome_page
    page.call('Page.addScriptToEvaluateOnNewDocument', {'source':
              "Object.defineProperty(navigator, 'languages', {value: ['zz', 'zh-Hant-HK', 'en']})"})
    start(page, client, wb.create(client))
    page.eval("import('./locale-zh-TW.js').then(() => true)")
    assert page.eval('document.documentElement.lang') == 'zh-TW'
    page.eval("keep('freehand.appearance', {language:'en'})")
    page.navigate(server.address(client.httpd, client.hub))
    page.wait_for('Boolean(window.freehandWorkbench)')
    assert page.eval('document.documentElement.lang') == 'en'


def test_delayed_startup_pack_updates_existing_controls_and_first_settings_render(client, chrome_page, monkeypatch):
    page = chrome_page
    pack = '/locale-fr.js'
    pause = b'await new Promise(resolve => { window.finishPack = resolve; });\n'
    module = zlib.decompress(server.LANGUAGE_PACKS[pack])
    monkeypatch.setitem(server.LANGUAGE_PACKS, pack, zlib.compress(pause + module))
    page.call('Page.addScriptToEvaluateOnNewDocument', {'source':
              "Object.defineProperty(navigator, 'languages', {value: ['fr-CA']})"})
    start(page, client, wb.create(client))
    page.wait_for("typeof window.finishPack === 'function'")
    page.eval("document.querySelector('.workspace-menu').click()")
    page.eval("window.editorButton = document.querySelector('.overview-editor .menu-label')")
    assert page.eval("editorButton.textContent") == 'Open in VS Code'
    page.eval("void freehandWorkbench.open('health')")
    page.eval('finishPack()')
    page.wait_for("document.documentElement.lang === 'fr'")
    assert page.eval("editorButton.textContent === freehandI18n.tr('Open in $1', 'VS Code')")
    page.wait_for("document.querySelector('[data-section=health]')?.textContent.includes("
                  "freehandI18n.translate('Started $1').split('$1')[0])")
    assert not page.exceptions


def test_german_controls_do_not_translate_code_or_filenames(client, chrome_page):
    page = chrome_page
    start(page, client, wb.create(client))
    page.eval("freehandLanguage('de')")
    page.eval(r"""log.replaceChildren(sayNode('```text\nCopy code\n```'));
        void confirmDialog('Delete branch?', 'feature/123', 'Delete', {danger:true});
        notice('Something went wrong.');
        attachmentReads.push({key:draftKey(), name:'Settings', error:'Not a text file'}); drawThumbs()""")
    page.wait_for("log.querySelector('[data-copy]').title === 'Code kopieren'")
    assert page.eval("log.querySelector('code').textContent.trim()") == 'Copy code'
    assert page.eval("log.querySelector('[data-wrap]').title === freehandI18n.tr('Wrap lines')")
    assert page.eval("document.querySelector('dialog[open]').innerText.includes(freehandI18n.tr('Delete branch?'))")
    assert page.eval("$('notice').innerText.includes(freehandI18n.tr('Something went wrong.'))")
    assert page.eval("$('thumbs').innerText.includes('Keine Textdatei')")
    assert page.eval("$('thumbs').innerText.includes('Settings')")
    assert not page.exceptions


def test_english_keeps_browser_region(client, chrome_page):
    page = chrome_page
    page.call('Emulation.setLocaleOverride', {'locale': 'en-GB'})
    start(page, client, wb.create(client))
    page.eval("freehandLanguage('en')")
    page.eval('window.afternoon = new Date().setHours(15, 7, 0, 0)')
    assert page.eval('clockTime(afternoon)') == '15:07'
    assert page.eval('when(1600000000)') == page.eval(
        "new Date(1600000000000).toLocaleDateString(undefined, {month:'short', day:'numeric'})")
    page.eval("freehandLanguage('ja')")
    assert page.eval('when(1600000000)') == page.eval(
        "new Date(1600000000000).toLocaleDateString('ja', {month:'short', day:'numeric'})")


def test_invalid_connection_region_shows_localized_example(client, chrome_page):
    page = chrome_page
    start(page, client, wb.create(client))
    page.eval("freehandLanguage('de')")
    page.wait_for("document.documentElement.lang === 'de'")
    page.eval("$('settings').click()")
    tile = "document.querySelector('#dialog .service-tile[data-service=bedrock]')"
    page.wait_for(f"Boolean({tile})")
    page.eval(f"{tile}.click()")
    region = "document.querySelector('#dialog input[aria-label=Region]')"
    page.wait_for(f"Boolean({region})")
    page.eval(f"""(() => {{
        {region}.value = 'nowhere';
        [...dialog.querySelectorAll('button.ink')].find(b => b.textContent === 'Verbindung hinzufügen').click();
    }})()""")
    page.wait_for("$('notice').textContent.includes('Gib eine Region wie us-east-1 ein.')")
    assert page.eval(f"{region}.value") == 'nowhere'


def test_unresolved_conflict_notice_is_translated(client, chrome_page, tmp_path):
    cwd = client.hub.cwd
    gitflow_tests.repo(cwd, tmp_path / "remote.git")
    gitflow_tests.conflict(cwd, "merge")
    with pytest.raises(gitflow.WorkbenchError) as error:
        gitflow.commit_all(cwd, "mine")
    page = chrome_page
    start(page, client, wb.create(client))
    page.eval("freehandLanguage('zh')")
    page.wait_for("document.documentElement.lang === 'zh-CN'")
    page.eval(f"notice({json.dumps(str(error.value))})")
    page.wait_for("$('notice').textContent.includes('未提交任何内容：a.txt 中还有未解决的冲突。')")
