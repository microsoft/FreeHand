"""Bound new command previews only. Never substitute a cached shell execution."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from pathlib import Path

ISSUE = re.compile(
    r"(?:\b(?:fatal|errors?|failed|failure|exception|traceback|panic|denied|unresolved|assertion|timeout)\b|"
    r"\b(?:LNK|MSB|TS|CS|C)\d{3,5}\b|\b[1-9]\d* failed\b|\bexit(?: code)?[ :=]+[1-9])",
    re.I,
)
LOG = re.compile(
    r"(?:^|\s)(?:msbuild|ninja|ctest|pytest|make|cargo (?:build|test)|dotnet (?:build|test)|"
    r"cmake --build)(?:\s|$)|[.]log(?:\s|$)",
    re.I,
)
FETCH = re.compile(r"^\s*(?:\S*/)?freehand\s+output\s+\d+:\d+\s+\d+:\d+\s*$")


def limit(a, cap, command, value, failed):
    if cap <= 0:
        return cap
    if not failed and FETCH.fullmatch(command):
        return cap
    window = a.cfg.get("context_window") or 272000
    used = (a.meta.get("last_context_tokens") or 0) / window
    heavy = used >= 0.78
    logs = LOG.search(command) or (len(value) > 6000 and value.count("\n") > 100 and ISSUE.search(value))
    if failed:
        budget = 12000 if not heavy else 9000
    elif logs:
        budget = 3600 if heavy else 5200
    else:
        budget = 8000 if heavy else 12000 if used >= 0.5 else 16000
    spent = getattr(a, "_preview_spent", (None, 0))
    if spent[0] == a.meta["turn"] and not failed:
        budget = min(budget, max(3000, (12000 if heavy else 20000) - spent[1]))
    return min(cap, budget)


def excerpt(value, cap, path, ref, partial=False):
    if cap <= 0 or len(value) <= cap:
        return value
    # A middle failure must survive long streams of successful build lines.
    head, tail = cap // 4, cap // 3
    stop = len(value) - tail
    picked = []
    left = cap - head - tail
    if not partial and left > 400:
        lines = value.split("\n")
        pos = 0
        previous = -2
        for i, line in enumerate(lines):
            start = pos
            pos += len(line) + 1
            if pos <= head or start >= stop:
                continue
            hit = ISSUE.search(line)
            if not hit:
                continue
            for k in range(max(previous + 1, i - 1), min(len(lines), i + 2)):
                x = lines[k]
                if len(x) > 480:
                    at = max(0, hit.start() - 140) if k == i else 0
                    x = ("…" if at else "") + x[at : at + 480] + ("…" if len(x) > at + 480 else "")
                part = f"{k + 1}: {x}"
                if len(part) + 1 > left:
                    break
                left -= len(part) + 1
                picked.append(part)
                previous = k
            if left < 120 or len(picked) >= 24:
                break
    extra = ("\n[Selected diagnostics]\n" + "\n".join(picked)) if picked else ""
    if not extra:
        head, tail = cap // 2, cap - cap // 2
    return (
        value[:head]
        + f"\n[Preview truncated; full output: {path}; lines: freehand output {ref} START:END]"
        + extra
        + "\n"
        + value[-tail:]
    )


def trim_echoes(command, text, ref):
    # Only abbreviate successful batch labels that repeat text already in this exact request.
    if "=== [" not in text or "ms · " not in text or " jobs" not in text or ISSUE.search(text):
        return text

    def short(m):
        cmd = m[2]
        if cmd not in command:
            return m[0]
        return f"{m[1]}{cmd[:24]}… ==="

    new = re.sub(r"^(=== \[\d+\] )([^\r\n]{64,}) ===$", short, text, flags=re.M)
    note = f"\n[Batch command echoes shortened; original: freehand output {ref} START:END]"
    return new + note if len(new) + len(note) < len(text) else text


def render(a, command, text, path, k, rc, killed, partial, cap, policy):
    failed = killed or rc != 0
    bound = limit(a, cap, command, text, failed)
    ref = f"{a.meta['turn']}:{k}"
    value = text
    if not failed and not partial and not FETCH.fullmatch(command):
        # Only reference a prior successful preview still present in this context. The actual command ran.
        if len(text) > 800 and bound > 0 and len(text) > bound:
            digest = hashlib.sha256(text.encode()).digest()
            seen = getattr(a, "_preview_seen", {})
            old = seen.get(digest)
            if old and any(
                it.get("type") == "function_call_output" and old[0] in (it.get("output") or "")
                for it in a.items[-96:]
                if isinstance(it.get("output"), str)
            ):
                value = f"[Output identical to {old[1]}; full output: {path}; lines: freehand output {ref} START:END]"
            else:
                if len(seen) >= 64:
                    seen.pop(next(iter(seen)))
                seen[digest] = (str(path), ref)
                a._preview_seen = seen
        if value is text and len(text) <= 40000:
            compact = policy.concise(a, text, path)
            if compact != text:
                marker = f"Full output: {path}]"
                compact = compact.replace(marker, f"Full output: {path}; lines: freehand output {ref} START:END]")
                # Only number diagnostics in original coordinates, never in folded lines.
                if bound <= 0 or len(compact) <= bound:
                    value = compact
            if value is text:
                trimmed = trim_echoes(command, text, ref)
                if bound <= 0 or len(trimmed) <= bound:
                    value = trimmed
    shown = excerpt(value, bound, path, ref, partial)
    prev, spent = getattr(a, "_preview_spent", (None, 0))
    a._preview_spent = (a.meta["turn"], (spent if prev == a.meta["turn"] else 0) + len(shown))
    return shown


def offset(file, path):
    data = str(file.tell()).encode("ascii")
    try:
        os.setxattr(file.fileno(), "user.freehand.start", data)
    except (OSError, AttributeError):
        try:
            sidecar = path.with_name(path.name + ".offset")
            if sidecar.is_symlink():
                return
            with os.fdopen(
                os.open(sidecar, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_CREAT | os.O_TRUNC, 0o600), "wb"
            ) as f:
                f.write(data)
        except OSError:
            # Optional line addressing must never block the command or its full external log.
            pass


def output(root, ref, lines):
    """One-based output lines, not the command header. Never resolve a user-supplied file path."""

    def span(s):
        if not re.fullmatch(r"[1-9][0-9]{0,8}:[1-9][0-9]{0,8}", s):
            raise ValueError("Expected two positive integers separated by a colon")
        return tuple(map(int, s.split(":")))

    turn, call = span(ref)
    start, end = span(lines)
    if not start <= end < start + 500:
        raise ValueError("Select 1 to 500 lines")
    folder = Path(root) / "log" / "outputs"
    path = folder / f"t{turn:03d}_c{call}.txt"
    if folder.is_symlink() or folder.parent.is_symlink() or not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Not a regular result")
    # Offsets are independent of command contents, including multiline heredocs.
    with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), "rb") as f:
        try:
            off = int(os.getxattr(f.fileno(), "user.freehand.start"))
        except (OSError, AttributeError):
            sidecar = path.with_name(path.name + ".offset")
            if not stat.S_ISREG(sidecar.lstat().st_mode):
                raise ValueError("Not a regular result offset")
            with os.fdopen(os.open(sidecar, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), "rb") as meta:
                off = int(meta.read(32))
        if not 0 < off <= os.fstat(f.fileno()).st_size:
            raise ValueError("Invalid result offset")
        f.seek(off)
        for n, line in enumerate(f, 1):
            if n >= start:
                yield line
            if n >= end:
                break
