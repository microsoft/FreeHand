"""Local unsent terminal text. Not part of the transcript, a fork or the model's input."""
from __future__ import annotations

import os
import re
import uuid
from pathlib import Path
from tempfile import NamedTemporaryFile


# Exclude likely credentials from both live drafts and the submitted-input recall file.
_PRIVATE = re.compile(
    r"(?i)-----BEGIN |\b(?:bearer|basic)\s+\S|\b(?:sk-|github_pat_|gh[pousr]_|AKIA)[\w-]{3,}|"
    r"(?:\b\w{1,16}://[^/\s]*@|\b(?:password|passwd|senha|secret|credential|private[ _-]?key|api[ _-]?key|"
    r"(?:access|refresh|auth)[ _-]?token|authorization|cookie|token)\b[\"']?\s*[:=]|"
    r"--(?:api-key|password|token|secret)\s|\b(?:[A-Z0-9]+_)+(?:TOKEN|KEY|SECRET|PASSWORD)\s*=)"
)


def private(t: str) -> bool:
    return t.lstrip().startswith(("/login ", "/secret ")) or bool(_PRIVATE.search(t))


def saved(d: Path) -> list[tuple[float, Path]]:
    a = []
    for p in (d / '.state' / 'drafts').glob('*.txt'):
        try:
            if re.fullmatch(r'[a-f0-9]{32}\.txt', p.name) and not p.is_symlink():
                a.append((p.stat().st_mtime, p))
        except OSError:
            continue
    return sorted(a, reverse=True)


class Draft:
    def __init__(self, d: Path) -> None:
        self.root = d / '.state' / 'drafts'
        self.path: Path | None = None
        self.text = ''

    def load(self, p: Path) -> str:
        if p.parent != self.root or p.is_symlink():
            raise ValueError('Invalid draft')
        t = p.read_bytes().decode('utf-8')
        if not t or private(t):
            raise ValueError('Empty or private draft')
        self.text, self.path = t, p
        return t

    def save(self, t: str) -> None:
        if private(t):
            t = ""
        if t == self.text:
            return
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        # A second terminal may have resumed this draft. Never erase its newer edit.
        import fcntl  # Only the interactive terminal needs a POSIX lock.
        with (self.root / 'lock').open('a') as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            p = self.path
            if p:
                try:
                    if p.is_symlink() or p.read_bytes() != self.text.encode('utf-8'):
                        p = None
                except FileNotFoundError:
                    p = None
            if t:
                p = p or self.root / (uuid.uuid4().hex + '.txt')
                with NamedTemporaryFile(dir=self.root, delete=False) as f:
                    tmp = Path(f.name)
                    try:
                        f.write(t.encode('utf-8'))
                        f.close()
                        os.replace(tmp, p)
                    finally:
                        tmp.unlink(missing_ok=True)
            elif p:
                p.unlink(missing_ok=True)
                p = None
            self.path, self.text = p, t
