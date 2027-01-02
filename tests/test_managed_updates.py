"""Exercise install.sh, a versioned CLI and the real launcher switch, without fetching a package."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from freehand import cli, session, updates

pytestmark = pytest.mark.skipif(os.name == 'nt', reason='install.sh targets macOS and Linux')
SCRIPT = Path(__file__).resolve().parents[1] / 'install.sh'
LATEST = '999.0.0'


@pytest.fixture
def installed(tmp_path, monkeypatch):
    directory = tmp_path / 'test bin'
    directory.mkdir()
    uv = directory / 'uv'
    uv.write_text('''#!/bin/sh
set -eu
base=$(dirname "$0")
if [ "$1 $2" = "tool dir" ]; then echo "$base"; exit; fi
echo "$*" >> "$base/calls"
mkdir -p "$UV_TOOL_DIR/freehand-ai/bin" "$UV_TOOL_BIN_DIR"
app="$UV_TOOL_DIR/freehand-ai/bin/freehand"
version=0.2.0
for arg do case "$arg" in *@v*) version=${arg##*@v};; esac; done
if [ -f "$base/fail" ]; then exit 3; fi
if [ -f "$base/wrong" ]; then version=1.2.3; fi
printf '#!/bin/sh\\necho freehand %s\\n' "$version" > "$app"
chmod +x "$app"
ln -s "$app" "$UV_TOOL_BIN_DIR/freehand"
''')
    uv.chmod(0o755)
    for key in ('FREEHAND_INSTALL_SPEC', 'FREEHAND_NO_UPDATE_CHECK', 'UV_TOOL_DIR', 'UV_TOOL_BIN_DIR'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('PATH', f'{directory}:/usr/bin:/bin')
    subprocess.run(['sh', str(SCRIPT)], check=True, capture_output=True)
    launcher = directory / 'freehand'
    monkeypatch.setattr(sys, 'prefix', str(launcher.resolve().parents[1]))
    index = tmp_path / 'index.json'
    index.write_text(json.dumps({'info': {'version': LATEST}}))
    monkeypatch.setattr(updates, 'INDEX', index.as_uri())
    monkeypatch.setattr(cli, 'update_command', lambda *args: ['uv'])
    return launcher


@pytest.mark.parametrize('settings', [{}, {'update_channel': 'release'}])
def test_installer_defaults_to_managed_updates(installed, monkeypatch, settings):
    from freehand import managed
    session.write_settings(settings)
    before = installed.resolve()
    started = []
    monkeypatch.setattr(managed, 'start', started.append)
    worker = updates.check_later()
    worker.join(10)
    assert started == [LATEST]
    assert not updates.check_later()
    assert managed.upgrade(LATEST)
    assert installed.resolve() != before and before.exists()
    assert subprocess.check_output([installed, '--version'], text=True).strip() == f'freehand {LATEST}'
    assert (installed.parent / '.freehand-versions' / 'previous').resolve() == before
    assert (installed.parent / 'calls').read_text().splitlines()[-1].endswith(f'{cli.SOURCE}@v{LATEST}')
    assert not managed.upgrade(LATEST)  # a session still on the old build cannot replace a newer one


@pytest.mark.parametrize('reason', ['fail', 'wrong', 'disabled', 'bad-setting', 'busy', 'custom'])
def test_never_replace_a_working_or_unowned_launcher(installed, reason):
    import fcntl
    from freehand import managed
    folder = installed.parent
    with (folder / '.freehand-versions' / 'update.lock').open('a') as lock:
        if reason == 'busy':
            fcntl.flock(lock, fcntl.LOCK_EX)
        elif reason == 'custom':
            installed.unlink()
            installed.write_text('my own script')
        elif reason in ('disabled', 'bad-setting'):
            session.write_settings({'auto_update': False if reason == 'disabled' else 'true'})
        else:
            (folder / reason).touch()
        before = installed.resolve(), installed.read_bytes()
        assert not managed.upgrade(LATEST)
        assert (installed.resolve(), installed.read_bytes()) == before
        if reason not in ('fail', 'wrong'):
            assert len((folder / 'calls').read_text().splitlines()) == 1


def test_disabled_installation_still_notifies(installed, monkeypatch):
    from freehand import managed
    started = []
    monkeypatch.setattr(managed, 'start', started.append)
    session.write_settings({'auto_update': False})
    updates.check_later().join(10)
    assert not started and LATEST in updates.notice()


def test_rollback_does_not_call_the_installer(installed, monkeypatch):
    from freehand import managed
    before = installed.resolve()
    assert managed.upgrade(LATEST)
    monkeypatch.setattr(sys, 'prefix', str(installed.resolve().parents[1]))
    calls = installed.parent / 'calls'
    calls.unlink()
    assert cli.main(['update', '--rollback']) == 0
    assert installed.resolve() == before and not calls.exists()


@pytest.mark.parametrize('settings,source', [
    ({}, '--prerelease disallow freehand-ai'),
    ({'update_channel': 'release'}, '--prerelease disallow freehand-ai'),
    ({'update_channel': 'main'}, 'git+https://github.com/microsoft/FreeHand@main'),
])
def test_explicit_update_still_works_when_automatic_updates_are_off(installed, settings, source):
    session.write_settings({'auto_update': False, **settings})
    old = installed.resolve()
    assert cli.main(['update']) == 0
    assert installed.resolve() != old and old.exists()
    assert (installed.parent / 'calls').read_text().splitlines()[-1].endswith(source)


def test_switching_to_main_blocks_a_pending_release_install(installed):
    from freehand import managed
    session.write_settings({'update_channel': 'main', 'auto_update': True})
    before = installed.resolve()
    assert not managed.upgrade(LATEST)
    assert installed.resolve() == before


@pytest.mark.parametrize('reason', ['ordinary', 'env', 'setting', 'invalid', 'stale'])
def test_background_install_requires_a_fresh_result_and_a_managed_install(installed, reason, monkeypatch):
    from freehand import managed
    if reason == 'ordinary':
        monkeypatch.setattr(sys, 'prefix', str(installed.parent / 'other-uv-tool'))
        session.write_settings({'auto_update': True})
    elif reason == 'env':
        monkeypatch.setenv('FREEHAND_NO_UPDATE_CHECK', '1')
    elif reason == 'setting':
        session.write_settings({'update_check': False})
    elif reason == 'invalid':
        session.write_settings({})
        session.settings_path().write_text('[')
    else:
        session.write_settings({})
        session.settings_path().with_name('update.json').write_text(json.dumps({'latest': LATEST}))
        monkeypatch.setattr(updates, 'INDEX', (installed.parent / 'offline').as_uri())
    started = []
    monkeypatch.setattr(managed, 'start', started.append)
    worker = updates.check_later()
    if worker:
        worker.join(10)
    assert not started
