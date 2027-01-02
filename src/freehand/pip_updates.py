"""Coordinate in-place pip, uv tool and pipx updates with the other sessions using this installation."""
from __future__ import annotations

import contextlib
import json
import os
import site
import subprocess
import sys
import tempfile
import time
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from typing import Iterator

import freehand
from freehand import tool_updates
from freehand.runtime import osutil

DIST = 'freehand-ai'


def sites() -> list[Path]:
    # Never write to a shared Python installation or an externally managed system site.
    paths = [Path(site.getusersitepackages())]
    if sys.prefix != sys.base_prefix:
        paths.extend(Path(p) for p in site.getsitepackages() if Path(p).is_relative_to(sys.prefix))
    return paths


def installation() -> tuple[Path, str] | None:
    if getattr(sys, 'frozen', False):
        return None
    try:
        root = Path(freehand.__file__).resolve().parents[1]
        if root not in (p.resolve() for p in sites()) or not os.access(root, os.W_OK):
            return None
        dist = distribution(DIST)
        if (Path(dist.locate_file('')).resolve() != root or dist.version != freehand.__version__
                or dist.read_text('direct_url.json') is not None):
            return None
        prefix = Path(sys.prefix)
        if (prefix / 'uv-receipt.toml').exists() or (prefix / 'pipx_metadata.json').exists():
            from freehand import managed
            # A script install from PyPI also has a plain uv receipt, but only its launcher should move.
            if managed.layout():
                return None
            name = tool_updates.manager()
            if name and root.is_relative_to(prefix.resolve()):
                return root, name
        elif (dist.read_text('INSTALLER') or '').strip() == 'pip' and dist.read_text('REQUESTED') is not None:
            return root, 'pip'
    except (OSError, PackageNotFoundError, ValueError):
        pass
    return None


@contextlib.contextmanager
def using_installation() -> Iterator[None]:
    current = installation()
    lock = None
    try:
        if current:
            lock = (current[0] / '.freehand-update.lock').open('a+b')
            osutil.lock(lock, exclusive=False)
    except OSError:
        pass
    try:
        yield
    finally:
        if lock:
            lock.close()


def start(version: str) -> None:
    from freehand.runtime import auth
    # Pass the selected installation explicitly; -I normally hides --user packages. No project import path.
    current = installation()
    if not current:
        return
    root, _ = current
    command = [sys.executable, '-I', '-c', 'import sys,runpy;sys.path.insert(0,sys.argv.pop(1));'
               'runpy.run_module("freehand.pip_updates",run_name="__main__")', str(root), version]
    env = {k: v for k, v in os.environ.items() if not k.startswith(('PYTHON', 'PIP_'))}
    env.update(FREEHAND_HOME=str(auth.home().absolute()), PIP_CONFIG_FILE=os.devnull)
    options = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {'start_new_session': True}
    subprocess.run(command, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, **options)


def install(version: str) -> bool:
    from freehand import managed, updates
    found, current = updates._version(version), updates._version(freehand.__version__)
    target = installation()
    if not target or not current or not found or found <= current or not managed.allowed():
        return False
    with tempfile.TemporaryDirectory() as tmp:
        root, name = target
        if name == 'pip':
            return _stage(root, version, Path(tmp))
        with _idle(root, name) as ready:
            return ready and tool_updates.upgrade(name, version, Path(tmp))


@contextlib.contextmanager
def _idle(root: Path, name: str) -> Iterator[bool]:
    from freehand import managed, updates
    with (root / '.freehand-update.lock').open('a+b') as lock:
        expires = time.monotonic() + updates.DAY_S
        while True:
            try:
                osutil.lock(lock, blocking=False)
                break
            except BlockingIOError:
                if time.monotonic() >= expires or not managed.allowed():
                    yield False
                    return
                time.sleep(1)
        yield time.monotonic() < expires and installation() == (root, name) and managed.allowed()


def _stage(root: Path, version: str, folder: Path) -> bool:
    from freehand import managed
    user = root == Path(site.getusersitepackages()).resolve()
    pip = [sys.executable, '-E', '-m', 'pip', '--isolated', '--disable-pip-version-check', '--no-input']
    spec = f'{DIST}=={version}'

    def run(*args: str, timeout: int | None = 600) -> None:
        subprocess.run([*pip, *args], cwd=folder, check=True, timeout=timeout, stdin=subprocess.DEVNULL)

    run('download', '--index-url', 'https://pypi.org/simple', '--no-deps', '--only-binary=:all:', spec)
    cmd = ['install', '--no-index', '--find-links', str(folder), '--only-binary=:all:']
    if user:
        cmd.append('--user')
    with _idle(root, 'pip') as ready:
        if not ready:
            return False
        # Resolve against the installed dependencies right before committing, with just this wheel available.
        # Installing by name keeps pip's index provenance on the next run.
        report = folder / 'plan.json'
        run(*cmd, '--dry-run', '--report', str(report), spec)
        plan = json.loads(report.read_text(encoding='utf-8'))['install']
        if len(plan) != 1 or plan[0]['metadata']['name'] != DIST or plan[0]['metadata']['version'] != version:
            return False
        if not managed.allowed():
            return False
        # Interrupting pip between uninstall and install can leave no executable at all.
        run(*cmd, '--no-deps', spec, timeout=None)
        return True


if __name__ == '__main__':
    sys.exit(0 if len(sys.argv) == 2 and install(sys.argv[1]) else 1)
