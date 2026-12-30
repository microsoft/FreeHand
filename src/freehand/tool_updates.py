"""Keep a user-installed tool in its own manager. Never turn a source checkout or a pin into a PyPI install."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import freehand

DIST = 'freehand-ai'


def manager() -> str | None:
    prefix = Path(sys.prefix)
    if prefix.name != DIST or prefix == Path(sys.base_prefix):
        return None
    try:
        uv, pipx = prefix / 'uv-receipt.toml', prefix / 'pipx_metadata.json'
        if uv.is_file() and not pipx.exists():
            text = uv.read_text(encoding='utf-8')
            # Recognize only uv's plain, unpinned tool receipt on Python 3.10 (no stdlib TOML reader).
            if sys.version_info < (3, 11):
                if text.startswith('[tool]\nrequirements = [{ name = "freehand-ai" }]\n'):
                    return 'uv'
            else:
                import tomllib
                tool = tomllib.loads(text)['tool']
                if tool['requirements'] == [{'name': DIST}] and not tool.get('constraints'):
                    return 'uv'
        elif pipx.is_file() and not uv.exists():
            main = json.loads(pipx.read_text(encoding='utf-8'))['main_package']
            if (main['package'] == main['package_or_url'] == DIST and main['package_version'] == freehand.__version__
                    and not any(main.get(k) for k in ('pinned', 'pin', 'suffix', 'pip_args', 'lock_file'))):
                return 'pipx'
    except (KeyError, TypeError, ValueError, OSError):
        pass
    return None


def upgrade(name: str, version: str, folder: Path) -> bool:
    from freehand import managed
    # Don't resolve an executable or a configuration file relative to the project that started Freehand.
    search = os.pathsep.join(p for p in os.get_exec_path() if os.path.isabs(p))
    binary = shutil.which(name, path=search) if search else None
    if not binary or not os.path.isabs(binary):
        return False
    env = dict(os.environ, PATH=search, UV_NO_CONFIG='1', UV_NO_PROGRESS='1', PIP_NO_INPUT='1')
    probe = ['tool', 'dir'] if name == 'uv' else ['environment', '--value', 'PIPX_LOCAL_VENVS']
    output = subprocess.check_output([binary, *probe], cwd=folder, env=env, text=True, timeout=15).strip()
    # Multiple uv or pipx homes can contain a freehand-ai tool. Never upgrade the wrong one.
    if not Path(output).is_absolute() or (Path(output) / DIST).resolve() != Path(sys.prefix).resolve():
        return False
    if name == 'uv':
        command = [binary, 'tool', 'upgrade', f'{DIST}=={version}']
    else:
        # pipx persists --pip-args in its metadata. Scope the constraint to this invocation for both backends.
        constraint = folder / 'release.txt'
        constraint.write_text(f'{DIST}=={version}\n', encoding='ascii')
        env.update(PIP_CONSTRAINT=str(constraint), UV_CONSTRAINT=str(constraint))
        command = [binary, 'upgrade', '--skip-maintenance', DIST]
    if not managed.allowed() or manager() != name:
        return False
    subprocess.run(command, cwd=folder, env=env, check=True, stdin=subprocess.DEVNULL)
    return True
