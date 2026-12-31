"""Collect only objects that no session in a shared snapshot store still needs."""
from __future__ import annotations

import json
import re
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path

from freehand import safepath, snapshots
from freehand.runtime import osutil

DAY = 86400
PIN = "refs/freehand/"


def _live(store: snapshots._Store) -> set[str]:
    """Scan while holding the same folder lock as writers. An unreadable index aborts collection."""
    home = store.git_dir.parent.parent
    live = set()
    for folder in (home / "sessions", home / "trash"):
        if not folder.exists():
            continue
        if osutil.is_link(folder):
            raise ValueError("linked session root")
        for session in folder.iterdir():
            if not session.is_dir() or osutil.is_link(session):
                continue
            index = session / "snapshots.json"
            if not index.is_file():
                continue
            cfg = session / "config.json"
            if osutil.is_link(index) or osutil.is_link(cfg):
                raise ValueError("linked session metadata")
            workdir = json.loads(osutil.read_text(cfg))["workdir"]
            if Path(workdir).resolve() != store.workdir.resolve() or (session / "snapshots.git" / "HEAD").exists():
                continue
            entries = json.loads(osutil.read_text(index))
            # A move to the trash is reversible. Keep its files until the trash itself expires.
            if folder.name != "trash":
                entries = snapshots.retained(entries)
            for entry in entries:
                live.add(entry["commit"])
                if entry.get("end"):
                    live.add(entry["end"])
    if not all(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", oid) for oid in live):
        raise ValueError("invalid checkpoint")
    return live


def _temporaries(repo: Path, cutoff: float) -> list[Path]:
    stale = []
    objects = repo / "objects"
    if not objects.is_dir() or osutil.is_link(objects):
        return stale
    for directory in objects.iterdir():
        if not re.fullmatch("[a-f0-9]{2}", directory.name) or osutil.is_link(directory) or not directory.is_dir():
            continue
        for path in directory.glob("tmp_obj_*"):
            if path.is_file() and not osutil.is_link(path) and path.stat().st_mtime < cutoff:
                stale.append(path)
    for path in repo.glob("stage-*"):
        if path.is_dir() and not osutil.is_link(path) and path.stat().st_mtime < cutoff:
            stale.append(path)
    return stale


def maintain(repo: Path, *, dry: bool = False, remove: Callable[[Path, str], None] | None = None) -> list[str]:
    """Never run GC in a project repository. Leave recent objects alone even after losing their last pin."""
    actions = []
    try:
        managed = (repo.parent, repo, repo / "workdir", repo / "HEAD", repo / "objects", repo / "refs")
        if not osutil.can_lock() or any(osutil.is_link(p) for p in managed):
            return []
        work = Path(osutil.read_text(repo / "workdir").rstrip("\r\n"))
        if snapshots.store_for(work) != repo or not work.is_dir() or not (repo / "HEAD").is_file():
            return []
        store = snapshots._Store(work, repo)
        if dry and not (repo / "freehand.lock").exists():
            return []
        with store._locked(blocking=False, cleanup=not dry):
            cutoff = time.time() - DAY
            stale = _temporaries(repo, cutoff)
            for path in stale:
                if remove:
                    remove(path, f"snapshots/{repo.name}/{path.relative_to(repo)} (stale temporary data)")
                elif not dry:
                    safepath.remove(repo, path)
            live = _live(store)
            needed = set(live)
            pins = store._git("for-each-ref", "--format=%(refname) %(objectname) %(committerdate:unix)", PIN)
            updates = []
            active = bool(live)
            for row in pins.splitlines():
                ref, oid, stamp = row.split()
                if oid in live:
                    live.remove(oid)
                elif ref == PIN + oid and int(stamp) < cutoff:
                    updates.append(f"delete {ref}\0{oid}\0")
            if updates:
                actions.append(f"  {repo.name}: {len(updates)} unused snapshot references")
            # Old versions attached every snapshot to the same branch. Remove that extra root in the
            # same transaction as the pins, never from a detached HEAD or a branch not written by Freehand.
            head = store._git("symbolic-ref", "-q", "HEAD", check=False).strip()
            if head.startswith("refs/heads/"):
                tip = store._git("show", "-s", "--format=%H %ct %ce", "HEAD", check=False).split()
                if len(tip) == 3 and tip[2] == "freehand@localhost" and int(tip[1]) < cutoff:
                    actions.append(f"  {repo.name}: replace legacy snapshot chain with per-checkpoint references")
                    updates.append(f"delete {head}\0{tip[0]}\0")
            if dry:
                return actions
            # Pin still-live legacy commits before any old HEAD or reflog can expire.
            updates.extend(f"update {PIN}{oid}\0{oid}\0\0" for oid in live)
            if updates:
                # Text mode would send CRLF on Windows, leaving a stray CR after each object ID.
                store._git("update-ref", "--stdin", "-z", stdin="".join(updates))
            # Git treats the index as a live root even after the last checkpoint expires.
            if not active:
                for name in ("index", "warm-index"):
                    cache = repo / name
                    if cache.is_file() and cache.stat().st_mtime < cutoff:
                        cache.unlink()
            if shutil.disk_usage(repo).free > snapshots.MIN_FREE_BYTES + snapshots.MAX_TURN_BYTES:
                store.keep_live(needed)
                store._git("-c", "pack.threads=2", "-c", "pack.windowMemory=64m", "gc", "--quiet", "--prune=1.day.ago")
    except (OSError, ValueError, TypeError, AttributeError, KeyError, snapshots.SnapshotError) as exc:
        actions.append(f"  skipped snapshot maintenance for {repo.name}: {exc}")
    return actions


def schedule(repo: Path) -> None:
    """At most one sweep a day. Skip a busy folder instead of queuing behind its next turn."""
    root = repo.parent
    marker = root / ".last-maintenance"
    try:
        if root.name != "snapshots" or osutil.is_link(root) or osutil.is_link(marker):
            return
        if marker.exists() and marker.stat().st_mtime > time.time() - DAY:
            return
        marker.touch()
    except OSError:
        return

    def run() -> None:
        try:
            for directory in root.iterdir():
                if directory.is_dir() and not osutil.is_link(directory):
                    created = directory / "workdir"
                    if created.is_file() and created.stat().st_mtime < time.time() - DAY:
                        maintain(directory)
        except OSError:
            pass

    threading.Thread(target=run, name="freehand-snapshot-gc", daemon=True).start()
