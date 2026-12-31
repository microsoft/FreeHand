"""Direct pip updates leave dependencies alone. Tool updates stay with the original manager and environment."""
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
    prefix = tmp_path / cli.DIST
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


@pytest.fixture(params=['uv', 'pipx'])
def tool_install(pip_install, request):
    pip, _, site = pip_install
    manager = request.param
    prefix = Path(sys.prefix)
    if manager == 'uv':
        (prefix / 'uv-receipt.toml').write_text('[tool]\nrequirements = [{ name = "freehand-ai" }]\n')
    else:
        info = {'main_package': {'package': cli.DIST, 'package_or_url': cli.DIST,
                                 'package_version': freehand.__version__}}
        (prefix / 'pipx_metadata.json').write_text(json.dumps(info))
    return pip, manager, prefix


def test_tool_update_by_default(tool_install, monkeypatch):
    pip, _, _ = tool_install
    calls = []
    monkeypatch.setattr(pip, 'start', calls.append)
    updates.check_later().join(10)
    assert calls == ['999.0.0']
    assert pip.location() is None  # Don't replace the manager with a direct pip install.


@pytest.mark.parametrize('case', ['ok', 'wrong_home', 'disabled', 'busy', 'pinned', 'missing', 'changed'])
def test_tool_updates_preserve_manager_and_target(tool_install, monkeypatch, case):
    pip, manager, prefix = tool_install
    tools = pip.tool_updates
    calls = []
    exe = str(prefix.parent / manager)
    monkeypatch.setattr(tools.shutil, 'which',
                        lambda name, path: exe if name == manager and case != 'missing' else None)

    def probe(cmd, **kwargs):
        expected = ['tool', 'dir'] if manager == 'uv' else ['environment', '--value', 'PIPX_LOCAL_VENVS']
        assert cmd == [exe, *expected]
        if case == 'changed':
            session.write_settings({'auto_update': False})
        return str(prefix.parent / 'other' if case == 'wrong_home' else prefix.parent)

    def run(cmd, **kwargs):
        calls.append(cmd)
        assert kwargs['check'] and kwargs['env']['UV_NO_CONFIG'] == '1'
        if manager == 'uv':
            assert cmd == [exe, 'tool', 'upgrade', 'freehand-ai==999.0.0']
        else:
            assert cmd == [exe, 'upgrade', '--skip-maintenance', 'freehand-ai']
            for key in ('PIP_CONSTRAINT', 'UV_CONSTRAINT'):
                assert Path(kwargs['env'][key]).read_text().strip() == 'freehand-ai==999.0.0'

    monkeypatch.setattr(tools.subprocess, 'check_output', probe)
    monkeypatch.setattr(tools.subprocess, 'run', run)
    if case == 'disabled':
        session.write_settings({'auto_update': False})
    elif case == 'pinned':
        if manager == 'uv':
            (prefix / 'uv-receipt.toml').write_text('[tool]\nrequirements = [{name="freehand-ai", specifier="==1"}]')
        else:
            receipt = prefix / 'pipx_metadata.json'
            data = json.loads(receipt.read_text())
            data['main_package']['pinned'] = True
            receipt.write_text(json.dumps(data))
        assert not pip.installation()
    elif case == 'busy':
        monkeypatch.setattr(updates, 'DAY_S', 0)
        with pip.using_installation():
            assert not pip.install('999.0.0')
            assert not calls
            return
    assert pip.install('999.0.0') == (case == 'ok')
    assert len(calls) == (1 if case == 'ok' else 0)
