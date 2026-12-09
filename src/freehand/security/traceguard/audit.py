"""Local SQLite hash-linked audit log. Tamper-evident, not tamper-proof."""

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from uuid import uuid4

_GENESIS = "0" * 64
_EVENT_COLUMNS = (
    "event_id", "timestamp", "action_id", "actor", "tool", "operation",
    "resource", "effect", "reason", "policy_version", "arguments_sha256",
    "previous_hash", "event_hash",
)


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


class SQLiteAuditLog:
    def __init__(self, path: str | Path = "traceguard.db") -> None:
        self.path = str(path)
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS audit_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT NOT NULL UNIQUE,
                    timestamp TEXT NOT NULL,
                    action_id TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    tool TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    resource TEXT NOT NULL,
                    effect TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    policy_version TEXT NOT NULL,
                    arguments_sha256 TEXT NOT NULL,
                    previous_hash TEXT NOT NULL,
                    event_hash TEXT NOT NULL
                )
            """)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30)
        db.execute("PRAGMA busy_timeout = 30000")
        return db

    @staticmethod
    def _arguments_digest(arguments: Mapping[str, Any]) -> str:
        return hashlib.sha256(_canonical(arguments).encode("utf-8")).hexdigest()

    def append(self, request: Any, decision: Any) -> str:
        timestamp = datetime.now(timezone.utc).isoformat()
        event_id = str(uuid4())
        digest = self._arguments_digest(request.arguments)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing_rows = db.execute(
                "SELECT " + ", ".join(_EVENT_COLUMNS)
                + " FROM audit_events ORDER BY seq ASC"
            ).fetchall()
            if not self._verify_rows(existing_rows):
                raise ValueError("refusing to append to an invalid audit chain")
            previous_hash = existing_rows[-1][-1] if existing_rows else _GENESIS
            payload = {
                "event_id": event_id, "timestamp": timestamp,
                "action_id": request.action_id, "actor": request.actor,
                "tool": request.tool, "operation": request.operation,
                "resource": request.resource, "effect": decision.effect,
                "reason": decision.reason, "policy_version": decision.policy_version,
                "arguments_sha256": digest, "previous_hash": previous_hash,
            }
            event_hash = hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()
            db.execute("""
                INSERT INTO audit_events (
                    event_id, timestamp, action_id, actor, tool, operation, resource,
                    effect, reason, policy_version, arguments_sha256, previous_hash, event_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                event_id, timestamp, request.action_id, request.actor, request.tool,
                request.operation, request.resource, decision.effect, decision.reason,
                decision.policy_version, digest, previous_hash, event_hash,
            ))
        return event_id

    def _read_rows(self):
        with self._connect() as db:
            return db.execute(
                "SELECT " + ", ".join(_EVENT_COLUMNS)
                + " FROM audit_events ORDER BY seq ASC"
            ).fetchall()

    @staticmethod
    def _verify_rows(rows) -> bool:
        previous_hash = _GENESIS
        for row in rows:
            values = dict(zip(_EVENT_COLUMNS, row))
            stored_previous = values["previous_hash"]
            stored_hash = values["event_hash"]
            if stored_previous != previous_hash:
                return False
            payload = {key: values[key] for key in _EVENT_COLUMNS[:-1]}
            calculated = hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()
            if calculated != stored_hash:
                return False
            previous_hash = stored_hash
        return True

    def verify(self) -> bool:
        return self._verify_rows(self._read_rows())

    def export_jsonl(self, destination: str | Path) -> int:
        """Export verified audit metadata as JSON Lines; raw arguments are never stored."""
        target = Path(destination)
        if target.resolve() == Path(self.path).resolve():
            raise ValueError("export destination must not be the SQLite database")
        rows = self._read_rows()
        if not self._verify_rows(rows):
            raise ValueError("refusing to export an invalid audit chain")
        lines = [
            json.dumps(dict(zip(_EVENT_COLUMNS, row)), sort_keys=True, ensure_ascii=False)
            for row in rows
        ]
        target.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
        return len(rows)
