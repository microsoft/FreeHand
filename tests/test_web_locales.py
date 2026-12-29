"""The source dictionary, not the union of the translations, defines UI coverage."""
import json
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).parents[1] / 'scripts/web_locales.py'
locales = runpy.run_path(str(SCRIPT))


def test_web_catalogs_match_source():
    assert list(locales['check']()) == []


def demo(root, keys):
    web = root / 'src/freehand/web'
    web.mkdir(parents=True)
    (web / 'i18n.js').write_text('  const zh = {\n    "Hello $1": "你好 $1",\n  };\n', encoding='utf-8')
    for code in ('de', 'fr'):
        (web / f'locale-{code}.js').write_text('export default {\n' + keys + '\n};\n', encoding='utf-8')
    return web


@pytest.mark.parametrize(('file', 'change', 'reason'), [
    ('i18n.js', '    "Only in Chinese": "仅中文",\n', 'missing'),
    ('workbench.js', 'tr("Hello $1", "内联翻译", name)', 'put translations in the source catalog'),
    ('workbench.js', 'tr("New caption")', 'unregistered UI key'),
    ('workbench.js', 'danger("New confirmation?", description)', 'unregistered UI key'),
    ('locale', '', 'missing'),
])
def test_detect_unregistered_or_untranslated_label(tmp_path, file, change, reason):
    web = demo(tmp_path, '  "Hello $1": "Hi $1",')
    assert not list(locales['check'](web))
    if file == 'locale':
        for pack in web.glob('locale-*.js'):
            pack.write_text('export default {\n  "Unrelated": "OK",\n};\n', encoding='utf-8')
    elif file == 'i18n.js':
        source = web / file
        source.write_text(source.read_text(encoding='utf-8').replace('  };', change + '  };'), encoding='utf-8')
    else:
        (web / file).write_text(change, encoding='utf-8')
    errors = list(locales['check'](web))
    assert any(reason in error for error in errors), errors


def test_translate_missing_keys_without_overwriting_on_bad_input(tmp_path):
    web = demo(tmp_path, '  "Obsolete": "Old",')
    script = tmp_path / 'scripts/web_locales.py'
    script.parent.mkdir()
    script.write_bytes(SCRIPT.read_bytes())
    command = [sys.executable, str(script)]
    pack = web / 'locale-de.js'
    original = pack.read_bytes()
    assert json.loads(subprocess.check_output(command + ['export', 'de'])) == {'Hello $1': ''}
    result = subprocess.run(command + ['apply', 'de'], input=b'{"Hello $1":"Hallo"}', capture_output=True)
    assert result.returncode and b'placeholders' in result.stderr
    assert pack.read_bytes() == original
    text = 'Hallo $1, ' + 'sehr ' * 35 + 'gut!'
    subprocess.run(command + ['apply', 'de'], input=json.dumps({'Hello $1': text}).encode(), check=True)
    assert locales['catalog'](pack) == {'Hello $1': text}


def test_connection_examples_match_the_address_fields():
    from freehand import session

    web = locales['WEB']
    for path in [web / 'i18n.js', *web.glob('locale-*.js')]:
        catalog = locales['catalog'](path)
        for pattern, description in session.PLACES.values():
            example = description.split()[-1]
            assert pattern.fullmatch(example)
            assert example in catalog[f'Enter {description}.'], (path.name, description)
