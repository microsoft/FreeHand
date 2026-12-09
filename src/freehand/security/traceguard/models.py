"""Core immutable request and decision models."""

import math
from dataclasses import dataclass, field
from typing import Any, Mapping
from uuid import uuid4


class FrozenDict(dict):
    """JSON-serializable dictionary that rejects ordinary mutation."""

    def _immutable(self, *args, **kwargs):
        raise TypeError("action arguments are immutable")

    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = _immutable
    __ior__ = _immutable


def _freeze(value: Any, *, path: str = "arguments") -> Any:
    """Validate JSON data while taking a detached, recursively frozen snapshot."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise TypeError(f"{path} must not contain NaN or infinity")
        return value
    if isinstance(value, Mapping):
        frozen = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f"{path} object keys must be strings")
            frozen[key] = _freeze(item, path=f"{path}.{key}")
        return FrozenDict(frozen)
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item, path=f"{path}[{index}]") for index, item in enumerate(value))
    raise TypeError(
        f"{path} must contain only JSON-compatible values "
        "(null, string, boolean, finite number, array, or object)"
    )


@dataclass(frozen=True, slots=True)
class ActionRequest:
    actor: str
    tool: str
    operation: str
    resource: str
    arguments: Mapping[str, Any] = field(default_factory=dict)
    action_id: str = field(default_factory=lambda: str(uuid4()))

    def __post_init__(self) -> None:
        for name in ("actor", "tool", "operation", "resource", "action_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if not isinstance(self.arguments, Mapping):
            raise TypeError("arguments must be a mapping")
        object.__setattr__(self, "arguments", _freeze(self.arguments))


@dataclass(frozen=True, slots=True)
class Decision:
    effect: str
    reason: str
    matched_rules: tuple[str, ...] = ()
    policy_version: str = "v1"
