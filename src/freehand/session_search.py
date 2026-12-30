"""A disposable, local projection of journal messages for the web and desktop search boxes."""
from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any, Callable

from freehand import export
from freehand.runtime import auth


Session = dict[str, Any]
Snapshot = tuple[list[Session], dict[str, str]]

# Raised when message text projected into search.sqlite3 changes; forces one full rebuild per session.
_PROJECTION_VERSION = 2


def _stamp(path: str) -> tuple[int, ...]:
    try:
        st = os.stat(path)
    except OSError:
        return ()
    return st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _messages(d: Path, offset: int, size: int) -> tuple[list[str], int, bool]:
    """Journal writes append, even a rewind. Never continue from a boundary a writer may still be finishing."""
    events = []
    complete = True
    with (d / "log" / "journal.jsonl").open("rb") as stream:
        stream.seek(offset)
        while (pos := stream.tell()) < size:
            raw = stream.readline(size - pos)
            if not raw:
                raise OSError("Journal changed during search")
            complete = raw.endswith(b"\n")
            if export.journal_kind(raw) not in (None, b"user", b"assistant", b"rewind"):
                continue
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(event, dict) or event.get("kind") not in ("user", "assistant", "rewind"):
                continue
            if offset and event["kind"] == "rewind":
                # This may retract earlier turns. Replay this journal alone, using the normal rewind boundaries.
                return _messages(d, 0, size)
            events.append(event)
    texts = [e["text"] for e in export.timeline(d, events) if e["kind"] in ("user", "assistant")]
    return texts, offset, complete


def _refresh(db: sqlite3.Connection, found: list[Session]) -> None:
    db.execute("PRAGMA secure_delete=ON")
    db.execute("BEGIN IMMEDIATE")
    db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS journals (sid TEXT PRIMARY KEY, stamp TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS messages (sid TEXT, body TEXT, folded BLOB)")
    db.execute("CREATE INDEX IF NOT EXISTS by_session ON messages(sid)")
    ver = str(_PROJECTION_VERSION)
    row = db.execute("SELECT value FROM meta WHERE key='projection'").fetchone()
    if not row or row[0] != ver:
        db.execute("DELETE FROM messages")
        db.execute("DELETE FROM journals")
        db.execute("INSERT OR REPLACE INTO meta VALUES ('projection', ?)", (ver,))
    known = dict(db.execute("SELECT sid, stamp FROM journals"))
    for s in found:
        sid, d = s["id"], s["path"]
        stamp = _stamp(str(d / "log" / "journal.jsonl"))
        if not stamp:
            continue
        old = known.get(sid)
        encoded = json.dumps(stamp)
        if old == encoded:
            del known[sid]
            continue
        offset = 0
        if old:
            inode, size, *_ = json.loads(old)
            if inode == stamp[0] and size < stamp[1]:
                offset = size
        try:
            messages, offset, complete = _messages(d, offset, stamp[1])
        except OSError:
            continue
        known.pop(sid, None)
        if not offset:
            db.execute("DELETE FROM messages WHERE sid=?", (sid,))
        db.executemany("INSERT INTO messages VALUES (?, ?, ?)",
                       ((sid, text, text.lower().encode()) for text in messages))
        db.execute("INSERT OR REPLACE INTO journals VALUES (?, ?)", (sid, encoded if complete else None))
    for sid in known:
        db.execute("DELETE FROM messages WHERE sid=?", (sid,))
        db.execute("DELETE FROM journals WHERE sid=?", (sid,))


def _lines(db: sqlite3.Connection, found: list[Session], needle: str, limit: int) -> dict[str, str]:
    # Literal Unicode substrings, including single characters, punctuation and partial words. No tokenizer needed.
    matches = {}
    query = "SELECT body FROM messages WHERE sid=? AND instr(folded, ?) ORDER BY rowid LIMIT 1"
    encoded = needle.encode()
    # The UI needs the entire match in the preview to highlight it.
    width = max(80, len(needle))
    for s in found:
        row = db.execute(query, (s["id"], encoded)).fetchone()
        if not row:
            continue
        for line in row[0].splitlines():
            line = line.strip()
            at = line.lower().find(needle)
            if at >= 0:
                matches[s["id"]] = ("…" if at > 40 else "") + line[max(0, at - 40):at + width]
                break
        if len(matches) >= limit:
            break
    return matches


class Index:
    def __init__(self, summaries: Callable[[], list[Session]]) -> None:
        self.lock = threading.Lock()
        self.summaries = summaries
        self.path = auth.home() / "search.sqlite3"
        self.worker: threading.Thread | None = None

    def _query(self, path: Path | str, found: list[Session], needle: str, limit: int) -> dict[str, str]:
        with contextlib.closing(sqlite3.connect(path)) as db:
            if isinstance(path, Path):
                path.chmod(0o600)
            with db:
                _refresh(db, found)
            return _lines(db, found, needle, limit) if needle else {}

    def lookup(self, needle: str, limit: int = 40, *, cancelled: Callable[[], bool] = lambda: False) -> Snapshot:
        # One refresh shared by all windows, including requests already in flight during the first build.
        with self.lock:
            if cancelled():
                return [], {}
            found = [s for s in self.summaries() if s.get("cwd")]
            try:
                lines = self._query(self.path, found, needle, limit)
            except (OSError, sqlite3.DatabaseError) as exc:
                # Python 3.10 has no sqlite_errorname. Never discard a busy database or touch the source journals.
                if (getattr(exc, "sqlite_errorname", "") in ("SQLITE_CORRUPT", "SQLITE_NOTADB")
                        or str(exc) in ("file is not a database", "database disk image is malformed")):
                    with contextlib.suppress(OSError, sqlite3.DatabaseError):
                        self.path.unlink()
                        return found, self._query(self.path, found, needle, limit)
                # A read-only home or unavailable cache must not make conversations unsearchable.
                lines = self._query(":memory:", found, needle, limit)
            return found, lines

    def warm(self) -> None:
        if (self.path.parent / "sessions").is_dir():
            self.worker = threading.Thread(target=self.lookup, args=("",), daemon=True)
            self.worker.start()
