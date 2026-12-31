"""Check UI catalogs or exchange a missing-translation JSON file. See docs/workbench.md."""

import argparse
import json
import re
import sys
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / 'src/freehand/web'
STRING = r'"(?:[^"\\]|\\.)*"'
EXPR = rf'{STRING}(?:\s*\+\s*{STRING})*'
PAIR = re.compile(rf'\s*(\[{EXPR}\]|{STRING})\s*:\s*({EXPR})\s*,')


def decode(expression):
    return ''.join(json.loads(part) for part in re.findall(STRING, expression))


def catalog(path):
    # Never execute a contributor's JavaScript. Allow only JSON strings and wrapped string literals.
    text = path.read_text(encoding='utf-8')
    source = path.name == 'i18n.js'
    head, _, rest = text.partition('  const zh = {' if source else 'export default {')
    body, end, tail = rest.partition('\n  };' if source else '\n};')
    if not body or not end or (not source and (head or tail.strip())):
        raise ValueError(f'{path.name}: expected a catalog object')
    result = {}
    pos = 0
    while pos < len(body):
        match = PAIR.match(body, pos)
        if not match:
            raise ValueError(f'{path.name}: invalid catalog entry near {body[pos:pos + 64]!r}')
        key, value = map(decode, match.groups())
        if key in result:
            raise ValueError(f'{path.name}: duplicate key {key!r}')
        result[key] = value
        pos = match.end()
    return result


def quote(text):
    return json.dumps(text, ensure_ascii=False)


def wrap(text, indent):
    if len(quote(text)) <= 108:
        return quote(text)
    parts = []
    while len(quote(text)) > 108:
        size = 100
        while len(quote(text[:size])) > 108:
            size -= 1
        size = text.rfind(' ', size // 2, size) + 1 or size
        parts.append(quote(text[:size]))
        text = text[size:]
    return ('\n' + indent + '  + ').join([*parts, quote(text)])


def entry(key, value, indent='  '):
    name = wrap(key, indent)
    if '\n' in name:
        name = '[' + name + ']'
    first = f'{indent}{name}:'
    last = wrap(value, indent + '  ') + ','
    if '\n' in last or len(first.splitlines()[-1]) + 1 + len(last) > 120:
        return first + '\n' + indent + '  ' + last
    return first + ' ' + last


def issues(name, source, translations):
    for key in sorted(source.keys() ^ translations.keys()):
        yield f'{name}: {"missing" if key in source else "unknown"} {key!r}'
    for key, value in translations.items():
        if not isinstance(value, str) or not value.strip():
            yield f'{name}: empty translation for {key!r}'
        elif sorted(re.findall(r'\$\d+', key)) != sorted(re.findall(r'\$\d+', value)):
            yield f'{name}: placeholders changed for {key!r}'
        elif key.count('\n') != value.count('\n') or key.endswith(' ') != value.endswith(' '):
            yield f'{name}: line breaks or trailing space changed for {key!r}'


def check(web=WEB):
    source = catalog(web / 'i18n.js')
    yield from issues('zh', source, source)
    for path in sorted(web.glob('locale-*.js')):
        yield from issues(path.name, source, catalog(path))
    for path in sorted(web.glob('*.js')):
        if path.name.startswith('locale-'):
            continue
        code = path.read_text(encoding='utf-8')
        if path.name == 'i18n.js':
            code = code.split('\n  };', 1)[1]
            code = re.sub(r'const languages = new Map\(\[.*?\]\);', '', code, flags=re.S)
        # These helpers take a UI label first. Other button helpers take a CSS class instead.
        helpers = 'tr|translate|fileLabel|danger|confirmDialog|askText|notice|toast|message'
        if path.name == 'workbench.js':
            helpers += '|button'
        for match in re.finditer(rf'\b(?:{helpers})\(\s*({EXPR})\s*[,)]', code):
            key = decode(match[1])
            if key and key not in source:
                yield f'{path.name}: unregistered UI key {key!r}'
        for line in code.splitlines():
            if re.search('[一-鿿]', line) and not line.lstrip().startswith('//'):
                yield f'{path.name}: put translations in the source catalog: {line.strip()}'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('check', 'export', 'apply'))
    parser.add_argument('language', nargs='?', choices=sorted(p.stem[7:] for p in WEB.glob('locale-*.js')))
    args = parser.parse_args()
    if args.action == 'check':
        if args.language:
            parser.error('check always checks all languages')
        errors = list(check())
        for error in errors:
            print(error, file=sys.stderr)
        return int(bool(errors))
    if not args.language:
        parser.error('choose a target language')
    path = WEB / f'locale-{args.language}.js'
    source, current = catalog(WEB / 'i18n.js'), catalog(path)
    if args.action == 'export':
        print(json.dumps({key: '' for key in source if key not in current}, indent=2, ensure_ascii=False))
        return 0
    updates = json.load(sys.stdin)
    if not isinstance(updates, dict):
        parser.error('expected a JSON object on stdin')
    merged = {key: value for key, value in current.items() if key in source} | updates
    errors = list(issues(path.name, source, merged))
    if errors:
        parser.error('\n'.join(errors))
    # Keep unchanged entries byte-for-byte to avoid rewriting the whole pack for one new label.
    existing = {}
    for match in PAIR.finditer(path.read_text(encoding='utf-8')):
        existing[decode(match[1])] = match[0].lstrip('\n')
    rows = '\n'.join(existing[key] if current.get(key) == value else entry(key, value)
                     for key, value in merged.items())
    path.write_text('export default {\n' + rows + '\n};\n', encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
