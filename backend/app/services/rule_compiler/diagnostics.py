"""Structured diagnostics for the Stage D rule compiler.

A diagnostic is deliberately tiny and immutable so it can be hashed, sorted and
serialised without any hidden state.  ``rule_id`` is always carried (possibly as
an empty string) so no finding can lose its owner.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

ERROR = "error"
WARNING = "warning"
INFO = "info"
SEVERITIES = (ERROR, WARNING, INFO)


@dataclass(frozen=True)
class Diagnostic:
    code: str
    severity: str
    message: str
    rule_id: str = ""
    #: Sorted key/value pairs.  A tuple (not a dict) keeps the dataclass hashable
    #: and makes two logically identical findings hash identically.
    details: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if self.severity not in SEVERITIES:
            raise ValueError(f"invalid diagnostic severity: {self.severity!r}")

    @classmethod
    def make(cls, code: str, severity: str, message: str, rule_id: Any = "",
             **details: Any) -> "Diagnostic":
        return cls(
            code=code,
            severity=severity,
            message=message,
            rule_id=str(rule_id or ""),
            details=tuple(sorted((str(k), _stable_str(v)) for k, v in details.items())),
        )

    @property
    def sort_key(self) -> tuple[str, str, str, str]:
        return (self.severity, self.code, self.rule_id, self.message)

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "rule_id": self.rule_id,
            "details": {k: v for k, v in self.details},
        }


def _stable_str(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple, set, frozenset)):
        return ",".join(sorted(_stable_str(v) for v in value))
    return str(value)


def sorted_diagnostics(items: Iterable[Diagnostic]) -> tuple[Diagnostic, ...]:
    """Deterministic order independent of rule input order."""
    return tuple(sorted(items, key=lambda d: (d.sort_key, d.details)))


#: All codes emitted by this package.  Keeping the list explicit prevents a
#: caller from mistaking an ad-hoc string for an authoritative verdict.
DIAGNOSTIC_CODES = (
    "VALIDATION_ERROR",
    "UNKNOWN_ACTION",
    "UNKNOWN_CONDITION_FIELD",
    "UNKNOWN_CONDITION_OPERATOR",
    "UNSUPPORTED_EFFECT",
    "PARTIAL_CAPABILITY",
    "VALIDATOR_ONLY_EFFECT",
    "REVIEW_EVIDENCE",
    "REVIEW_SEVERITY",
    "HARD_RULE_CONFLICT",
    "PRIORITY_INVERSION",
    "CONFLICT_RESOLVED_STRICTEST",
    "DEFAULT_AS_SOFT",
    "EFFECT_WITHHELD",
    "ADAPTER_UNVERIFIED",
)
