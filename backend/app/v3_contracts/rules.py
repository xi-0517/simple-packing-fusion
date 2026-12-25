"""Rule / RuleSet / CompiledRuleSet views compatible with customer_rules.py.

A :class:`Rule` serialises to the exact dict shape consumed by
``customer_rules.validate_rule`` / ``resolve_rules`` (rule_id, rule_name,
target_entity, constraint_type, conditions, actions, priority, version,
enabled).  On top of that it carries a typed ``Severity`` derived from the
production ``CONSTRAINT_TYPES`` plus evidence status.

CompiledRuleSet is an immutable *view*: it records what a hypothetical compile
would support, without executing any rule and without touching production.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Mapping

from .canonical_json import sha256_canonical
from .enums import CONSTRAINT_TYPES, KNOWN_ACTIONS, Severity, severity_from


@dataclass(frozen=True)
class Rule:
    """One rule in the customer_rules.py dict shape, plus typed severity."""

    rule_id: str
    rule_name: str
    target_entity: str = "CargoCase"
    constraint_type: str = "SOFT"
    conditions: dict[str, Any] | None = None
    actions: tuple[dict[str, Any], ...] = ()
    priority: int = 0
    version: str | None = None
    enabled: bool = True
    evidence_status: str = "verified"
    severity: Severity = Severity.REVIEW

    def __post_init__(self) -> None:
        # Guard the compat contract without mutating the frozen instance.
        if self.constraint_type not in CONSTRAINT_TYPES:
            raise ValueError(f"constraint_type must be one of {sorted(CONSTRAINT_TYPES)}")

    def to_rule_dict(self) -> dict[str, Any]:
        """Return a plain dict accepted by ``customer_rules.validate_rule``."""
        return {
            "rule_id": self.rule_id,
            "rule_name": self.rule_name,
            "target_entity": self.target_entity,
            "constraint_type": self.constraint_type,
            "conditions": self.conditions,
            "actions": [dict(action) for action in self.actions],
            "priority": self.priority,
            "version": self.version,
            "enabled": self.enabled,
        }

    def content_hash(self) -> str:
        return sha256_canonical({
            **self.to_rule_dict(),
            "severity": self.severity,
            "evidence_status": self.evidence_status,
        })

    @classmethod
    def from_legacy_rule_dict(cls, data: Mapping[str, Any], *, evidence_status: str = "verified") -> "Rule":
        """Adapt a production rule dict; severity derived from type + evidence."""
        constraint_type = str(data.get("constraint_type", "SOFT"))
        actions_raw = data.get("actions") or []
        actions = tuple(dict(a) for a in actions_raw if isinstance(a, Mapping))
        return cls(
            rule_id=str(data.get("rule_id", "")),
            rule_name=str(data.get("rule_name", "")),
            target_entity=str(data.get("target_entity", "CargoCase")),
            constraint_type=constraint_type,
            conditions=dict(data["conditions"]) if isinstance(data.get("conditions"), Mapping) else None,
            actions=actions,
            priority=int(data.get("priority", 0) or 0),
            version=data.get("version"),
            enabled=bool(data.get("enabled", True)),
            evidence_status=evidence_status,
            severity=severity_from(constraint_type, evidence_status),
        )


@dataclass(frozen=True)
class RuleSet:
    """Immutable collection of rules with a deterministic content hash."""

    ruleset_id: str
    version: str
    rules: tuple[Rule, ...] = ()
    provenance: dict[str, Any] = field(default_factory=dict)

    def content_hash(self) -> str:
        return sha256_canonical({
            "ruleset_id": self.ruleset_id,
            "version": self.version,
            # Order-independent: sort by rule content hash.
            "rules": sorted(rule.content_hash() for rule in self.rules),
            "provenance": self.provenance,
        })


COMPILER_VERSION = "v3-stageC-compiler-1"


@dataclass(frozen=True)
class CompiledRuleSet:
    """Immutable compile-view of a RuleSet.  No rule is actually executed."""

    input_ruleset_id: str
    input_version: str
    input_hash: str
    compiler_version: str
    supported: tuple[str, ...]
    unsupported: tuple[str, ...]
    diagnostics: tuple[str, ...]
    output_hash: str
    execution_summary: Mapping[str, Any] = MappingProxyType({})

    @property
    def summary_dict(self) -> dict[str, Any]:
        return dict(self.execution_summary)


def compile_ruleset(ruleset: RuleSet) -> CompiledRuleSet:
    """Deterministically classify rule actions against the production vocabulary.

    This is a static view only: it records supported / unsupported actions and
    emits diagnostics.  It never calls ``resolve_rules`` and never mutates the
    input RuleSet.
    """
    supported: set[str] = set()
    unsupported: set[str] = set()
    diagnostics: list[str] = []
    for rule in sorted(ruleset.rules, key=lambda r: r.rule_id):
        for action in rule.actions:
            name = str(action.get("action", ""))
            if name in KNOWN_ACTIONS:
                supported.add(name)
            else:
                unsupported.add(name)
                diagnostics.append(f"unsupported action {name!r} in rule {rule.rule_id}")
        if not rule.actions:
            diagnostics.append(f"rule {rule.rule_id} has no actions")
        if rule.severity is Severity.REVIEW:
            diagnostics.append(f"rule {rule.rule_id} is REVIEW (unverified evidence)")
        if rule.constraint_type == "DEFAULT":
            diagnostics.append(f"rule {rule.rule_id} uses DEFAULT constraint_type (treated as SOFT)")

    summary: dict[str, Any] = {
        "rule_count": len(ruleset.rules),
        "supported_action_count": len(supported),
        "unsupported_action_count": len(unsupported),
        "diagnostic_count": len(diagnostics),
        "severity_counts": {
            s.value: sum(1 for r in ruleset.rules if r.severity is s) for s in Severity
        },
    }
    input_hash = ruleset.content_hash()
    output_hash = sha256_canonical({
        "input_hash": input_hash,
        "compiler_version": COMPILER_VERSION,
        "supported": sorted(supported),
        "unsupported": sorted(unsupported),
        "diagnostics": diagnostics,
        "execution_summary": summary,
    })
    return CompiledRuleSet(
        input_ruleset_id=ruleset.ruleset_id,
        input_version=ruleset.version,
        input_hash=input_hash,
        compiler_version=COMPILER_VERSION,
        supported=tuple(sorted(supported)),
        unsupported=tuple(sorted(unsupported)),
        diagnostics=tuple(diagnostics),
        output_hash=output_hash,
        execution_summary=MappingProxyType(summary),
    )
