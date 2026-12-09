"""Deterministic policy evaluation with deny-overrides semantics."""

from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from typing import Iterable

from .models import ActionRequest, Decision

_EFFECTS = {"allow", "deny", "require_approval"}


@dataclass(frozen=True, slots=True)
class PolicyRule:
    effect: str
    tool: str = "*"
    operation: str = "*"
    resource: str = "*"
    actor: str = "*"
    rule_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.effect, str) or self.effect not in _EFFECTS:
            raise ValueError(f"effect must be one of {sorted(_EFFECTS)}")
        for name in ("tool", "operation", "resource", "actor"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if self.rule_id is not None and (
            not isinstance(self.rule_id, str) or not self.rule_id.strip()
        ):
            raise ValueError("rule_id must be None or a non-empty string")

    def matches(self, request: ActionRequest) -> bool:
        return all((
            fnmatchcase(request.actor, self.actor),
            fnmatchcase(request.tool, self.tool),
            fnmatchcase(request.operation, self.operation),
            fnmatchcase(request.resource, self.resource),
        ))


class PolicyEngine:
    """Evaluate every rule; deny overrides approval, approval overrides allow."""

    def __init__(self, rules: Iterable[PolicyRule], version: str = "v1") -> None:
        if not isinstance(version, str) or not version.strip():
            raise ValueError("version must be a non-empty string")
        normalized = []
        used_ids = set()
        for index, rule in enumerate(rules, start=1):
            rule_id = rule.rule_id or f"rule-{index}"
            if rule_id in used_ids:
                raise ValueError("explicit rule_id values must be unique")
            used_ids.add(rule_id)
            normalized.append(replace(rule, rule_id=rule_id))
        self.rules = tuple(normalized)
        self.version = version

    def evaluate(self, request: ActionRequest) -> Decision:
        matched = tuple(rule for rule in self.rules if rule.matches(request))
        if not matched:
            return Decision("deny", "default-deny: no policy rule matched", (), self.version)

        effects = {rule.effect for rule in matched}
        if "deny" in effects:
            effect, reason = "deny", "one or more matching rules deny this action"
        elif "require_approval" in effects:
            effect, reason = "require_approval", "matching policy requires human approval"
        else:
            effect, reason = "allow", "one or more matching rules allow this action"

        return Decision(effect, reason, tuple(r.rule_id for r in matched), self.version)
