"""Policy guard and safe execution boundary."""
from typing import Callable, TypeVar

from .audit import SQLiteAuditLog
from .models import ActionRequest, Decision
from .policy import PolicyEngine

T = TypeVar("T")


class PolicyDenied(PermissionError):
    pass


class ApprovalRequired(PermissionError):
    pass


class Guard:
    def __init__(self, policy: PolicyEngine, audit_log: SQLiteAuditLog,
                 approval_authority=None, observer=None) -> None:
        self.policy = policy
        self.audit_log = audit_log
        self.approval_authority = approval_authority
        self.observer = observer

    def _record(self, request: ActionRequest, decision: Decision, outcome: str) -> None:
        # Telemetry must never weaken or disable policy enforcement.
        if self.observer is not None:
            try:
                self.observer.record_decision(request, decision, outcome)
            except Exception:
                pass

    def check(self, request: ActionRequest) -> Decision:
        decision = self.policy.evaluate(request)
        self.audit_log.append(request, decision)
        self._record(request, decision, decision.effect)
        return decision

    def execute(self, request: ActionRequest, operation: Callable[[], T], *,
                approval_token: str | None = None) -> T:
        """Execute only an explicit allow or a valid one-time approval grant.

        For integrations that need the exact immutable, policy-checked
        arguments, prefer execute_bound() and consume the supplied request.
        """
        return self._execute(request, lambda _checked: operation(), approval_token)

    def execute_bound(
        self,
        request: ActionRequest,
        operation: Callable[[ActionRequest], T],
        *,
        approval_token: str | None = None,
    ) -> T:
        """Execute using the same immutable request snapshot evaluated by policy.

        The callback must derive the actual tool operation exclusively from
        the supplied request. Do not close over the caller's mutable arguments.
        """
        if not callable(operation):
            raise TypeError("operation must be callable")
        return self._execute(request, operation, approval_token)

    def _execute(
        self,
        request: ActionRequest,
        operation: Callable[[ActionRequest], T],
        approval_token: str | None,
    ) -> T:
        decision = self.policy.evaluate(request)
        if decision.effect == "deny":
            self.audit_log.append(request, decision)
            self._record(request, decision, "denied")
            raise PolicyDenied(decision.reason)
        if decision.effect == "require_approval":
            if not approval_token or self.approval_authority is None:
                self.audit_log.append(request, decision)
                self._record(request, decision, "approval_required")
                raise ApprovalRequired(decision.reason)
            try:
                self.approval_authority.consume(approval_token, request, decision)
            except PermissionError:
                self.audit_log.append(request, decision)
                self._record(request, decision, "approval_rejected")
                raise
            approved = Decision("allow", "approved by a trusted approval authority",
                                decision.matched_rules, decision.policy_version)
            self.audit_log.append(request, approved)
            self._record(request, approved, "approved")
            return operation(request)
        self.audit_log.append(request, decision)
        self._record(request, decision, "allowed")
        return operation(request)
