"""TraceGuard core vendored for Freehand's optional bash policy gate.

Derived from TraceGuard (https://github.com/skainet045-code/traceguard),
distributed under Apache-2.0; see THIRD_PARTY_NOTICES.md.
"""
from .audit import SQLiteAuditLog
from .approvals import ApprovalAuthority, ApprovalError
from .config import load_policy
from .guard import ApprovalRequired, Guard, PolicyDenied
from .models import ActionRequest, Decision
from .policy import PolicyEngine, PolicyRule

__all__ = [
    "ActionRequest", "Decision", "ApprovalAuthority", "ApprovalError", "load_policy", "PolicyEngine", "PolicyRule",
    "Guard", "PolicyDenied", "ApprovalRequired", "SQLiteAuditLog",
]
