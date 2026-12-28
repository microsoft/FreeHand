"""The pip route changes only the installed release, never its dependencies or another environment."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import freehand
from freehand import cli, session, updates


@pytest.fixture
def pip_install(tmp_path, monkeypatch):
    from freehand import pip_updates as pip
    prefix = tmp_path / 'venv'
    site = prefix / 'lib' / 'site-packages'
    package = site / 'freehand' / '__init__.py'
    package.parent.mkdir(parents=True)
    package.touch()
    monkeypatch.setattr(sys, 'prefix', str(prefix))
    monkeypatch.setattr(freehand, '__file__', str(package))
    monkeypatch.setattr(pip, 'sites', lambda: [site])
    monkeypatch.delenv('FREEHAND_NO_UPDATE_CHECK', raising=False)
    info = {'INSTALLER': 'pip\n', 'REQUESTED': ''}
    dist = SimpleNamespace(read_text=info.get, locate_file=lambda p: site / p, version=freehand.__version__)
    monkeypatch.setattr(pip, 'distribution', lambda name: dist)
    index = tmp_path / 'index.json'
    index.write_text(json.dumps({'info': {'version': '999.0.0'}}))
    monkeypatch.setattr(updates, 'INDEX', index.as_uri())
    return pip, info, site


def test_index_pip_is_automatic_by_default(pip_install, monkeypatch):
    pip, _, site = pip_install
    calls = []
    monkeypatch.setattr(pip, 'start', calls.append)
    updates.check_later().join(10)
    assert calls == ['999.0.0']
    assert pip.location() == site
    assert not updates.check_later()


@pytest.mark.parametrize('other', ['pipx', 'uv', 'direct', 'transitive', 'wrong', 'frozen', 'disabled', 'invalid'])
def test_no_conversion_of_other_installs(pip_install, monkeypatch, other):
    pip, info, _ = pip_install
    if other == 'pipx':
        (Path(sys.prefix) / 'pipx_metadata.json').touch()
    elif other == 'uv':
        (Path(sys.prefix) / 'uv-receipt.toml').touch()
    elif other == 'direct':
        info['direct_url.json'] = '{}'
    elif other == 'transitive':
        del info['REQUESTED']
    elif other == 'wrong':
        info['INSTALLER'] = 'uv'
    elif other == 'frozen':
        monkeypatch.setattr(sys, 'frozen', True, raising=False)
    else:
        session.write_settings({'auto_update': False if other == 'disabled' else 'yes'})
    calls = []
    monkeypatch.setattr(pip, 'start', calls.append)
    updates.check_later().join(10)
    assert calls == []
    assert '999.0.0' in updates.notice()


def test_manual_pip_update_keeps_the_distribution(pip_install, monkeypatch):
    if sys.platform == 'win32':
        pytest.skip('Windows prints the separate PowerShell command, covered in test_packaging')
    calls = []
    monkeypatch.setattr(cli.subprocess, 'call', lambda cmd: calls.append(cmd) or 0)
    assert cli.cmd_update(None) == 0
    assert calls == [[sys.executable, '-m', 'pip', 'install', '--upgrade', cli.DIST]]


@pytest.mark.parametrize('reason', ['ok', 'user', 'deps', 'changed', 'switched', 'blocked', 'disabled'])
def test_pip_only_installs_the_pinned_wheel_after_the_last_session(pip_install, monkeypatch, reason):
    pip, info, site = pip_install
    calls = []
    if reason == 'user':
        monkeypatch.setattr(pip.site, 'getusersitepackages', lambda: str(site))

    def run(cmd, **options):
        calls.append(cmd)
        assert cmd[:4] == [sys.executable, '-E', '-m', 'pip']
        assert '--only-binary=:all:' in cmd and cmd[-1] == 'freehand-ai==999.0.0'
        if 'download' in cmd:
            assert '--no-deps' in cmd and 'https://pypi.org/simple' in cmd
            if reason == 'switched':
                info['direct_url.json'] = '{}'
        elif '--dry-run' in cmd:
            assert '--no-index' in cmd
            if reason == 'disabled':
                session.write_settings({'auto_update': False})
            version = '1.0' if reason == 'changed' else '999.0.0'
            step = {'metadata': {'name': cli.DIST, 'version': version}}
            Path(cmd[cmd.index('--report') + 1]).write_text(json.dumps({
                'install': [step, {'metadata': {'name': 'other'}}] if reason == 'deps' else [step]}))
        else:
            assert '--no-index' in cmd and '--no-deps' in cmd and ('--user' in cmd) == (reason == 'user')
            assert options['timeout'] is None

    monkeypatch.setattr(pip.subprocess, 'run', run)
    if reason == 'blocked':
        monkeypatch.setattr(updates, 'DAY_S', 0)
        with pip.using_installation():
            assert not pip.install('999.0.0')
            assert len(calls) == 1
    else:
        assert pip.install('999.0.0') == (reason in ('ok', 'user'))
        assert len(calls) == (3 if reason in ('ok', 'user') else 1 if reason == 'switched' else 2)


def test_pip_rejects_unconfirmed_versions(pip_install, monkeypatch):
    pip, _, _ = pip_install
    monkeypatch.setattr(pip.subprocess, 'run', lambda *args, **kwargs: pytest.fail('unexpected pip command'))
    for version in ['0.0.1', freehand.__version__, '999.0.0rc1', '999.0.0 --other']:
        assert not pip.install(version)
