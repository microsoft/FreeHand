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
    assert pip.installation() == (site, 'pip')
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
    monkeypatch.setattr(cli.subprocess, 'call', lambda cmd, env: calls.append(cmd) or 0)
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
    pip, manager, prefix = tool_install
    calls = []
    monkeypatch.setattr(pip, 'start', calls.append)
    updates.check_later().join(10)
    assert calls == ['999.0.0']
    assert pip.installation() == (prefix / 'lib' / 'site-packages', manager)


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


def test_switching_to_main_blocks_a_pending_pip_update(pip_install, monkeypatch):
    pip, _, _ = pip_install
    session.write_settings({'update_channel': 'main', 'auto_update': True})
    monkeypatch.setattr(pip.subprocess, 'run', lambda *args, **kwargs: pytest.fail('unexpected pip command'))
    assert not pip.install('999.0.0')


def test_script_install_from_pypi_is_not_an_in_place_tool_update(pip_install, monkeypatch):
    from freehand import managed
    pip, _, _ = pip_install
    receipt = Path(sys.prefix) / 'uv-receipt.toml'
    receipt.write_text('[tool]\nrequirements = [{ name = "freehand-ai" }]\n')
    assert pip.installation()
    monkeypatch.setattr(managed, 'layout', lambda: receipt.parents[2])
    assert not pip.installation()


@pytest.mark.parametrize('settings', [{}, {'update_channel': 'release'}])
def test_manual_pip_installs_final_even_with_pre_enabled_and_replaces_same_version_archive(
        tmp_path, monkeypatch, settings):
    import os
    import subprocess
    import venv
    import zipfile

    def wheel(directory, version, contents):
        directory.mkdir(exist_ok=True)
        path = directory / f'freehand_ai-{version}-py3-none-any.whl'
        info = f'freehand_ai-{version}.dist-info'
        with zipfile.ZipFile(path, 'w') as archive:
            archive.writestr('freehand/__init__.py', contents)
            archive.writestr(f'{info}/METADATA', f'Metadata-Version: 2.1\nName: freehand-ai\nVersion: {version}\n')
            archive.writestr(f'{info}/WHEEL', 'Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n')
            archive.writestr(f'{info}/RECORD', '')
        return path

    index = tmp_path / 'index'
    wheel(index, '998.0.0', 'release')
    wheel(index, '999.0.0rc1', 'prerelease')
    direct = wheel(tmp_path, '998.0.0', 'archive')
    prefix = tmp_path / 'venv'
    venv.create(prefix, with_pip=True)
    python = prefix / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    site = Path(subprocess.check_output([python, '-c', 'import sysconfig;print(sysconfig.get_path("purelib"))'],
                                        text=True).strip())
    package = site / 'freehand' / '__init__.py'
    monkeypatch.syspath_prepend(str(site))
    monkeypatch.setattr(freehand, '__file__', str(package))
    # Run the installation even on Windows: this disposable interpreter has no locked launcher.
    monkeypatch.setattr(cli, 'sys', SimpleNamespace(platform='linux', executable=str(python), prefix=str(prefix)))
    session.write_settings(settings)
    config = tmp_path / 'pip.conf'
    config.write_text('[install]\npre = true\n')
    monkeypatch.setenv('PIP_CONFIG_FILE', str(config))
    monkeypatch.setenv('PIP_NO_INDEX', '1')
    monkeypatch.setenv('PIP_FIND_LINKS', str(index))
    monkeypatch.setenv('PIP_PRE', '1')
    assert cli.cmd_update(None) == 0
    assert package.read_text() == 'release'

    # A previously installed higher candidate must not count as satisfying the release request.
    subprocess.run([python, '-m', 'pip', 'install', '--upgrade', cli.DIST], check=True)
    assert package.read_text() == 'prerelease'
    monkeypatch.setattr(cli, '__version__', '999.0.0rc1')
    assert cli.cmd_update(None) == 0
    assert package.read_text() == 'release'

    monkeypatch.setattr(cli, '__version__', '998.0.0')
    subprocess.run([python, '-m', 'pip', 'install', '--force-reinstall', direct], check=True)
    assert package.read_text() == 'archive' and 'archive_info' in cli.install_origin()
    assert cli.cmd_update(None) == 0
    assert package.read_text() == 'release' and not cli.install_origin()
    assert os.environ['PIP_PRE'] == '1'
