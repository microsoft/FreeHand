"""Versioned installs made by install.sh. Only the launcher moves; running sessions keep their own Python."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from freehand import __version__, cli, session, updates
from freehand.runtime import auth


def layout() -> Path | None:
    """A private uv tool prefix, never a global uv tool, pipx, pip, checkout or bundled CLI."""
    if sys.platform not in ('darwin', 'linux') or getattr(sys, 'frozen', False):
        return None
    prefix = Path(sys.prefix).resolve()
    build = prefix.parent.parent
    if (build.parent.name == '.freehand-versions' and build.name.startswith('build.')
            and prefix == build / 'tools' / cli.DIST and (build / 'uv').is_symlink()):
        return build
    return None


def _active(build: Path) -> bool:
    launcher = build.parent.parent / 'freehand'
    return launcher.is_symlink() and launcher.resolve() == build / 'tools' / cli.DIST / 'bin/freehand'


def enabled() -> bool:
    build = layout()
    return bool(build and _active(build) and allowed())


def allowed() -> bool:
    if os.environ.get('FREEHAND_NO_UPDATE_CHECK'):
        return False
    try:
        settings = session.read_settings()
    except session.SettingsError:
        return False
    return (updates.channel(settings) == 'release' and settings.get('auto_update', True) is True
            and settings.get('update_check', True) is True)


def start(version: str) -> None:
    # A short session may exit before uv finishes. Don't inherit its terminal or project configuration.
    subprocess.run([sys.executable, '-I', '-m', 'freehand.managed', version], cwd=sys.prefix,
                   env={**os.environ, 'FREEHAND_HOME': str(auth.home().absolute())}, start_new_session=True,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _link(target: Path, name: Path) -> None:
    with tempfile.TemporaryDirectory(dir=name.parent) as tmp:
        link = Path(tmp) / 'link'
        link.symlink_to(target)
        link.replace(name)


def upgrade(version: str | None = None, *, rollback: bool = False) -> bool:
    """Manual updates follow the configured channel; automatic ones require a fresh release version."""
    build = layout()
    if not build:
        return False
    import fcntl
    if version is not None:
        found, current = updates._version(version), updates._version(__version__)
        if not found or not current or found <= current or not enabled():
            return False
    try:
        with (build.parent / 'update.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not _active(build):
                return False
            if rollback:
                previous = (build.parent / 'previous').resolve(strict=True)
                old = previous.parents[3] if len(previous.parents) >= 4 else None
                if (not old or old == build or old.parent != build.parent
                        or previous != old / 'tools' / cli.DIST / 'bin/freehand'
                        or not os.access(previous, os.X_OK)):
                    return False
                _link(previous, build.parent.parent / 'freehand')
                return True
            return _stage(build, version)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return False


def _stage(build: Path, version: str | None) -> bool:
    stage = Path(tempfile.mkdtemp(dir=build.parent, prefix='build.'))
    launcher = build.parent.parent / 'freehand'
    published = False
    try:
        uv = (build / 'uv').resolve(strict=True)
        (stage / 'uv').symlink_to(uv)
        if version:
            source = [f'{cli.SOURCE}@v{version}']
        elif updates.channel() == 'main':
            source = [cli.MAIN]
        else:
            source = ['--prerelease', 'disallow', cli.DIST]
        env = {'HOME': str(Path.home()), 'PATH': os.defpath, 'UV_TOOL_DIR': str(stage / 'tools'),
               'UV_TOOL_BIN_DIR': str(stage / 'bin'), 'GIT_TERMINAL_PROMPT': '0'}
        subprocess.run([uv, 'tool', 'install', '--no-config', '--upgrade', '--python', '3.12', *source],
                       env=env, cwd=stage, check=True, timeout=600, stdin=subprocess.DEVNULL)
        candidate = stage / 'tools' / cli.DIST / 'bin/freehand'
        actual = subprocess.check_output([candidate, '--version'], cwd=stage, env=env, timeout=30, text=True).strip()
        if version and (actual != f'freehand {version}' or not enabled()):
            return False
        if not _active(build):
            return False
        _link(launcher.resolve(), build.parent / 'previous')
        _link(candidate, launcher)
        published = True
        return True
    finally:
        # Never remove a published environment: other sessions may still be using it.
        if not published and stage not in launcher.resolve().parents:
            shutil.rmtree(stage, ignore_errors=True)


if __name__ == '__main__':
    sys.exit(0 if len(sys.argv) == 2 and upgrade(sys.argv[1]) else 1)
