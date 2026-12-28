"""Language packs are local UI data, not instructions to the model."""
from __future__ import annotations

import json
from pathlib import Path
import re

from freehand import server
import test_web_e2e as e2e
import test_workbench as wb
from test_web_workbench import start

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


def test_packs_load_locally_and_keep_placeholders(client, chrome_page):
    page = chrome_page
    start(page, client, wb.create(client))
    web = Path(server.__file__).parent / 'web'
    files = {p.stem.removeprefix('locale-') for p in web.glob('locale-*.js')}
    assert files == set(page.eval('[...freehandI18n.languages.keys()]')) - {'en', 'zh'}
    page.set_viewport(390, 844)
    page.eval("void freehandWorkbench.open('appearance')")
    page.wait_for("Boolean(document.querySelector('[data-section=appearance] .card'))")
    catalogs = {}
    for code in sorted(files):
        code_js = json.dumps(code)
        messages = page.eval(f"import('./locale-' + {code_js} + '.js').then(pack => pack.default)")
        catalogs[code] = set(messages)
        for key, text in messages.items():
            assert text.strip(), (code, key)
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
        assert page.eval(f"freehandI18n.tr('{label}', '', '{branch}', 'origin/main')") == expected, code
    page.eval("freehandLanguage('zh')")
    assert page.eval("freehandI18n.translate('$1.25 estimated · 2 sessions')") == '预估 $1.25 · 2 个会话'
    required = set.union(*catalogs.values())
    for code, keys in catalogs.items():
        assert keys == required, (code, required - keys)
    assert not page.exceptions
