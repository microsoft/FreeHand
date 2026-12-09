"""One-time, action-bound approval grants.

The HMAC key must be held by a trusted approval component, not by the agent.
The SQLite nonce store prevents replay within this store; it is not a distributed
consensus system and the database is not tamper-proof.
"""
import base64
import binascii
import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any, Mapping

from .models import ActionRequest, Decision


class ApprovalError(PermissionError):
    """An approval grant is invalid, expired, mismatched, or already consumed."""


def _canonical(value: Any) -> bytes:
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ApprovalError("request arguments must be JSON-serializable") from exc


def _reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _request_digest(request: ActionRequest) -> str:
    payload = {
        "action_id": request.action_id,
        "actor": request.actor,
        "tool": request.tool,
        "operation": request.operation,
        "resource": request.resource,
        "arguments": request.arguments,
    }
    return hashlib.sha256(_canonical(payload)).hexdigest()


class ApprovalAuthority:
    """Issue and atomically consume signed, single-use approvals.

    Construct this only in a trusted approval component. Do not expose issue()
    to the agent or model. Use the same protected key and nonce database for
    every process that must share replay protection.
    """

    def __init__(self, key: bytes, database: str | Path) -> None:
        if not isinstance(key, bytes) or len(key) < 32:
            raise ValueError("approval key must contain at least 32 bytes")
        self._key = key
        self.database = str(database)
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS consumed_approvals (
                    nonce TEXT PRIMARY KEY,
                    expires_at INTEGER NOT NULL,
                    consumed_at INTEGER NOT NULL
                )
            """)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database, timeout=30)
        db.execute("PRAGMA busy_timeout = 30000")
        return db

    def issue(
        self, request: ActionRequest, decision: Decision, *,
        expires_in_seconds: int = 300,
    ) -> str:
        """Create a grant after a trusted human/admin approval decision."""
        if decision.effect != "require_approval":
            raise ApprovalError("grants can only be issued for require_approval decisions")
        if type(expires_in_seconds) is not int or not 1 <= expires_in_seconds <= 3600:
            raise ValueError("expires_in_seconds must be between 1 and 3600")
        now = int(time.time())
        payload = {
            "v": 1,
            "request_sha256": _request_digest(request),
            "matched_rules": list(decision.matched_rules),
            "policy_version": decision.policy_version,
            "issued_at": now,
            "expires_at": now + expires_in_seconds,
            "nonce": secrets.token_urlsafe(24),
        }
        body = _canonical(payload)
        signature = hmac.new(self._key, body, hashlib.sha256).digest()
        return (
            base64.urlsafe_b64encode(body).rstrip(b"=").decode("ascii")
            + "." +
            base64.urlsafe_b64encode(signature).rstrip(b"=").decode("ascii")
        )

    def consume(
        self, token: str, request: ActionRequest, decision: Decision,
    ) -> None:
        """Validate and atomically consume a grant; raises ApprovalError on failure."""
        if decision.effect != "require_approval":
            raise ApprovalError("current policy does not require approval")
        try:
            if not isinstance(token, str) or token.count(".") != 1:
                raise ValueError("invalid token shape")
            encoded_body, encoded_sig = token.split(".", 1)
            body = base64.b64decode(
                encoded_body + "=" * (-len(encoded_body) % 4),
                altchars=b"-_", validate=True,
            )
            signature = base64.b64decode(
                encoded_sig + "=" * (-len(encoded_sig) % 4),
                altchars=b"-_", validate=True,
            )
            expected = hmac.new(self._key, body, hashlib.sha256).digest()
            if not hmac.compare_digest(signature, expected):
                raise ApprovalError("invalid approval signature")
            payload = json.loads(body, object_pairs_hook=_reject_duplicate_keys)
        except ApprovalError:
            raise
        except (ValueError, TypeError, binascii.Error, json.JSONDecodeError) as exc:
            raise ApprovalError("malformed approval token") from exc

        required = {
            "v", "request_sha256", "matched_rules", "policy_version",
            "issued_at", "expires_at", "nonce",
        }
        if not isinstance(payload, dict) or set(payload) != required:
            raise ApprovalError("unsupported approval token")
        if type(payload["v"]) is not int or payload["v"] != 1:
            raise ApprovalError("unsupported approval token")
        if (
            not isinstance(payload["request_sha256"], str)
            or not isinstance(payload["matched_rules"], list)
            or any(not isinstance(rule, str) for rule in payload["matched_rules"])
            or not isinstance(payload["policy_version"], str)
            or not isinstance(payload["nonce"], str)
            or not payload["nonce"]
            or type(payload["issued_at"]) is not int
            or type(payload["expires_at"]) is not int
        ):
            raise ApprovalError("invalid approval token fields")

        now = int(time.time())
        issued_at = payload["issued_at"]
        expires_at = payload["expires_at"]
        if now >= expires_at:
            raise ApprovalError("approval grant has expired")
        if issued_at > now or expires_at <= issued_at or expires_at - issued_at > 3600:
            raise ApprovalError("invalid approval grant lifetime")
        if payload["request_sha256"] != _request_digest(request):
            raise ApprovalError("approval grant does not match this action")
        if payload["matched_rules"] != list(decision.matched_rules):
            raise ApprovalError("approval grant does not match current policy rules")
        if payload["policy_version"] != decision.policy_version:
            raise ApprovalError("approval grant does not match current policy version")

        try:
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    "INSERT INTO consumed_approvals(nonce, expires_at, consumed_at) VALUES (?, ?, ?)",
                    (payload["nonce"], expires_at, now),
                )
        except sqlite3.IntegrityError as exc:
            raise ApprovalError("approval grant has already been consumed") from exc
