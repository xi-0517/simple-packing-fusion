"""Stage D real Rule Compiler.

Additive only.  This module never edits a protected production file, never
creates a second Solver and never creates a second Validator.  It translates a
rule-set dict into the two things the existing authorities can actually honour:

* ``solver_options`` -- keys accepted by
  ``simple_packing/full_load/engine.py::solve_full_load(options=...)``;
* ``validator_constraints`` -- keys read by
  ``loading/validator.py::validate(constraints=...)``.

Everything else is marked PARTIAL, VALIDATOR_ONLY, UNSUPPORTED or REVIEW with a
structured diagnostic.  The compiler never declares a plan PASS.
"""

from __future__ import annotations

import copy
import importlib
import importlib.util
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, is_dataclass
from types import MappingProxyType
from typing import Any

from .capabilities import (
    ACTION_EFFECT,
    KNOWN_CONDITION_FIELDS,
    PARTIAL,
    SUPPORTED,
    UNKNOWN,
    UNSUPPORTED,
    VALIDATOR_ONLY,
    VALIDATOR_CONSTRAINT_KEYS,
    capability_of,
    effect_for_action,
)
from .diagnostics import (
    ERROR,
    INFO,
    WARNING,
    Diagnostic,
    sorted_diagnostics,
)

COMPILER_VERSION = "v3-stageD-rule-compiler-1"

#: V5.2 Rule Center preference-only actions.  These are outside the legacy
#: production ``customer_rules.ACTIONS`` vocabulary on purpose (the formal 2D
#: solver never consumes them); they are validated by the closed
#: ``CAPABILITY_MATRIX`` and emitted only as Hybrid candidate-scoring inputs.
PREF_ACTION_WHITELIST = frozenset(
    name for name, effect in ACTION_EFFECT.items() if effect.startswith("pref_"))

# ---------------------------------------------------------------------------
# Optional Stage C contract.  Discovered with importlib; local fallback keeps
# this module importable if the contract package is absent or incomplete.
# ---------------------------------------------------------------------------

_STAGE_C_SPEC = None
try:
    _STAGE_C_SPEC = importlib.util.find_spec("app.v3_contracts")
except (ImportError, ValueError):  # pragma: no cover - defensive
    _STAGE_C_SPEC = None

try:
    if _STAGE_C_SPEC is None:
        raise ImportError("app.v3_contracts not present")
    _rules_contract = importlib.import_module("app.v3_contracts.rules")
    _json_contract = importlib.import_module("app.v3_contracts.canonical_json")
    StageCompiledRuleSet = _rules_contract.CompiledRuleSet
    _contract_hash = _json_contract.sha256_canonical
    _contract_json = _json_contract.canonical_json_str
    CONTRACT_MODE = "stage_c_contract"
except Exception:  # pragma: no cover - exercised only without Stage C
    StageCompiledRuleSet = None
    _contract_hash = None
    _contract_json = None
    CONTRACT_MODE = "local_fallback"


@dataclass(frozen=True)
class LocalCompiledRuleSet:
    """Immutable fallback with the Stage C field names plus explicit outputs."""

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


CompiledRuleSet = StageCompiledRuleSet or LocalCompiledRuleSet


# ---------------------------------------------------------------------------
# Production vocabulary, read-only reuse
# ---------------------------------------------------------------------------

try:
    _customer_rules = importlib.import_module("app.services.loading.customer_rules")
    validate_rule = _customer_rules.validate_rule
    PROD_ACTIONS = frozenset(_customer_rules.ACTIONS)
    PROD_CONSTRAINT_TYPES = frozenset(_customer_rules.CONSTRAINT_TYPES)
    PROD_ACTION_FIELDS = dict(_customer_rules.ACTION_FIELDS)
    PROD_MERGE_STRATEGY = dict(_customer_rules.MERGE_STRATEGY)
    RULE_VOCABULARY_MODE = "customer_rules"
except Exception:  # pragma: no cover - isolated-import fallback
    validate_rule = None
    PROD_ACTIONS = frozenset()
    PROD_CONSTRAINT_TYPES = frozenset({"HARD", "SOFT", "DEFAULT"})
    PROD_ACTION_FIELDS = {}
    PROD_MERGE_STRATEGY = {}
    RULE_VOCABULARY_MODE = "local_fallback"


@dataclass(frozen=True)
class ClassifiedRule:
    rule: Mapping[str, Any]
    severity: str  # HARD | SOFT | REVIEW
    effects: tuple[str, ...]
    reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": str(self.rule.get("rule_id") or ""),
            "severity": self.severity,
            "effects": list(self.effects),
            "reasons": list(self.reasons),
        }


# ---------------------------------------------------------------------------
# Deterministic helpers
# ---------------------------------------------------------------------------

def _json_safe(obj: Any) -> Any:
    if isinstance(obj, Mapping):
        return {str(k): _json_safe(obj[k]) for k in sorted(obj, key=lambda x: str(x))}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, str) or obj is None or isinstance(obj, bool) or isinstance(obj, int):
        return obj
    if isinstance(obj, float):
        return {"__float__": repr(obj)}
    if is_dataclass(obj) and not isinstance(obj, type):
        return _json_safe(asdict(obj))
    return str(obj)


def canonical_hash(obj: Any) -> str:
    """Stage C hashing when present; deterministic local hashing otherwise."""
    if _contract_hash is not None:
        return str(_contract_hash(obj))
    payload = json.dumps(_json_safe(obj), sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False)
    import hashlib
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def canonical_text(obj: Any) -> str:
    if _contract_json is not None:
        return str(_contract_json(obj))
    return json.dumps(_json_safe(obj), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


def normalize_ruleset(ruleset: Any,
                      *, default_evidence_status: str = "verified") -> dict[str, Any]:
    """Accept a plain dict, a Stage C RuleSet, or a bare list of rule dicts."""
    if is_dataclass(ruleset) and not isinstance(ruleset, type) and hasattr(ruleset, "rules"):
        raw_rules = list(getattr(ruleset, "rules") or [])
        rules = [_normalise_rule(r) for r in raw_rules]
        return {
            "ruleset_id": str(getattr(ruleset, "ruleset_id", "UNSPECIFIED") or "UNSPECIFIED"),
            "version": str(getattr(ruleset, "version", "0") or "0"),
            "rules": rules,
            "default_evidence_status": str(default_evidence_status),
        }
    if isinstance(ruleset, list):
        data: dict[str, Any] = {"rules": ruleset}
    elif isinstance(ruleset, Mapping):
        data = dict(ruleset)
    else:
        raise TypeError("ruleset must be a dict, a RuleSet, or a list of rules")
    raw_rules = list(data.get("rules") or [])
    return {
        "ruleset_id": str(data.get("ruleset_id") or data.get("id") or "UNSPECIFIED"),
        "version": str(data.get("version") or "0"),
        "rules": [_normalise_rule(r) for r in raw_rules],
        "default_evidence_status": str(
            data.get("default_evidence_status") or default_evidence_status),
    }


def _normalise_rule(rule: Any) -> dict[str, Any]:
    if is_dataclass(rule) and not isinstance(rule, type):
        if hasattr(rule, "to_rule_dict"):
            data = dict(rule.to_rule_dict())
        else:
            data = dict(asdict(rule))
    elif isinstance(rule, Mapping):
        data = dict(rule)
    else:
        data = {"__invalid_rule__": str(rule)}
    actions = []
    for action in list(data.get("actions") or []):
        if isinstance(action, Mapping):
            actions.append(dict(action))
        elif is_dataclass(action) and not isinstance(action, type):
            actions.append(dict(asdict(action)))
        else:
            actions.append({"__invalid_action__": str(action)})
    data["actions"] = actions
    conditions = data.get("conditions")
    data["conditions"] = dict(conditions) if isinstance(conditions, Mapping) else conditions
    return data


def dedupe_diagnostics(items: Any) -> tuple[Diagnostic, ...]:
    """Remove byte-identical findings created by overlapping scope passes."""
    seen: set[tuple[Any, ...]] = set()
    out: list[Diagnostic] = []
    for diagnostic in sorted_diagnostics(items):
        key = (diagnostic.code, diagnostic.severity, diagnostic.rule_id,
               diagnostic.message, diagnostic.details)
        if key in seen:
            continue
        seen.add(key)
        out.append(diagnostic)
    return tuple(out)


def _rule_key(rule: Mapping[str, Any]) -> str:
    return canonical_hash(_json_safe(dict(rule)))


def _canonical_value(value: Any) -> str:
    return canonical_text(_json_safe(value))


def _numeric(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _priority(rule_or_entry: Any) -> float:
    if isinstance(rule_or_entry, Mapping):
        raw = rule_or_entry.get("priority")
    else:
        raw = getattr(rule_or_entry, "priority", None)
    number = _numeric(raw)
    return number if number is not None else 0.0


def _int_value(value: Any) -> int | None:
    number = _numeric(value)
    return int(round(number)) if number is not None else None


# ---------------------------------------------------------------------------
# 1. Validation (reuses customer_rules.validate_rule where compatible)
# ---------------------------------------------------------------------------

_ERROR_CODE_MAP = (
    ("rule_name is required", "MISSING_RULE_NAME"),
    ("invalid target_entity", "INVALID_TARGET_ENTITY"),
    ("invalid constraint_type", "INVALID_CONSTRAINT_TYPE"),
    ("at least one action is required", "NO_ACTIONS"),
    ("unknown action:", "UNKNOWN_ACTION"),
    ("requires a numeric value", "INVALID_NUMERIC_VALUE"),
    ("invalid condition operator", "UNKNOWN_CONDITION_OPERATOR"),
    ("condition field is required", "UNKNOWN_CONDITION_FIELD"),
)


def _walk_condition_fields(condition: Any) -> list[str]:
    if not isinstance(condition, Mapping):
        return []
    if any(key in condition for key in ("all", "any")):
        out: list[str] = []
        for key in ("all", "any"):
            for item in condition.get(key) or []:
                out.extend(_walk_condition_fields(item))
        return out
    if "not" in condition:
        return _walk_condition_fields(condition["not"])
    return [str(condition.get("field") or "")]


def validate_ruleset(ruleset: Any) -> tuple[tuple[Diagnostic, ...], dict[str, Any]]:
    """Reuse production validation; add structured, rule-attributed diagnostics."""
    normalised = normalize_ruleset(ruleset)
    diagnostics: list[Diagnostic] = []
    seen_ids: dict[str, int] = {}
    for rule in normalised["rules"]:
        rule_id = str(rule.get("rule_id") or "")
        if "__invalid_rule__" in rule:
            diagnostics.append(Diagnostic.make(
                "INVALID_RULE_SHAPE", ERROR, "规则不是映射对象，无法编译", rule_id,
                detail=str(rule.get("__invalid_rule__"))))
            continue
        if rule_id:
            seen_ids[rule_id] = seen_ids.get(rule_id, 0) + 1
        bad_actions = [a for a in rule["actions"] if "__invalid_action__" in a]
        for action in bad_actions:
            diagnostics.append(Diagnostic.make(
                "INVALID_RULE_SHAPE", ERROR, "动作的取值不是对象", rule_id,
                detail=str(action.get("__invalid_action__"))))
        checkable = {k: copy.deepcopy(v) for k, v in rule.items()
                     if k not in {"evidence_status", "severity"}}
        checkable["actions"] = [a for a in checkable["actions"]
                               if "__invalid_action__" not in a]
        errors: list[str] = []
        if validate_rule is not None:
            try:
                errors = list(validate_rule(checkable))
            except Exception as exc:  # never let a malformed rule abort compilation
                errors = [f"validate_rule raised {type(exc).__name__}: {exc}"]
        else:  # pragma: no cover - isolated fallback
            if not checkable.get("rule_name"):
                errors.append("rule_name is required")
            if str(checkable.get("constraint_type", "SOFT")) not in PROD_CONSTRAINT_TYPES:
                errors.append("invalid constraint_type")
        for error in errors:
            if any(error == f"unknown action: {a}" for a in PREF_ACTION_WHITELIST):
                continue
            code = next((mapped for needle, mapped in _ERROR_CODE_MAP if needle in error),
                        "VALIDATION_ERROR")
            diagnostics.append(Diagnostic.make(code, ERROR, error, rule_id))
        for field_name in sorted(set(_walk_condition_fields(rule.get("conditions")))):
            root = field_name.split(".")[0]
            if root and root not in KNOWN_CONDITION_FIELDS:
                diagnostics.append(Diagnostic.make(
                    "UNKNOWN_CONDITION_FIELD", WARNING,
                    f"条件字段 {field_name!r} 不在已知数据字典中，规则只能 REVIEW",
                    rule_id, field=field_name))
        evidence = str(rule.get("evidence_status")
                       or normalised["default_evidence_status"] or "verified").lower()
        if evidence not in {"verified"}:
            diagnostics.append(Diagnostic.make(
                "REVIEW_EVIDENCE", WARNING,
                "证据状态不是 verified，规则只能作为 REVIEW，不得当作已满足",
                rule_id, evidence_status=evidence))
        if str(rule.get("severity") or "").upper() == "REVIEW":
            diagnostics.append(Diagnostic.make(
                "REVIEW_SEVERITY", WARNING, "规则被显式标注为 REVIEW", rule_id))
        if str(rule.get("constraint_type") or "SOFT").upper() == "DEFAULT":
            diagnostics.append(Diagnostic.make(
                "DEFAULT_AS_SOFT", INFO, "DEFAULT 按软偏好编译，不作为硬约束", rule_id))
    for rule_id, count in sorted(seen_ids.items()):
        if count > 1:
            diagnostics.append(Diagnostic.make(
                "VALIDATION_ERROR", ERROR, f"rule_id 重复 {count} 次", rule_id,
                count=str(count)))
    return sorted_diagnostics(diagnostics), normalised


# ---------------------------------------------------------------------------
# 2. Conflict detection (deterministic, no silent last-wins)
# ---------------------------------------------------------------------------

_LAYER_FIELDS = {"min_layers", "max_layers", "exact_layers", "preferred_layers"}
_NUMERIC_FIELDS = _LAYER_FIELDS | {"hard_height_limit_mm", "preferred_height_mm",
                                  "max_stack_height_mm", "min_support_ratio", "priority"}


def _contribution(action: Mapping[str, Any]) -> tuple[str, Any] | None:
    name = str(action.get("action") or "")
    field = PROD_ACTION_FIELDS.get(name)
    if not field or field == "warnings":
        return None
    value = action.get("value")
    if name in _NUMERIC_FIELDS or field in _NUMERIC_FIELDS:
        number = _numeric(value)
        if number is None:
            return None
        return field, _int_value(number) if field in _LAYER_FIELDS else number
    if name in {"force_stack", "allow_stack", "prohibit_stack",
                "require_manual_confirmation", "prohibit_cross_container_split"}:
        return field, True
    if name == "set_allow_rotation":
        return field, bool(value)
    if name in {"set_allowed_with", "set_prohibited_with"}:
        raw = value if isinstance(value, (list, tuple, set, frozenset)) else [value]
        return field, tuple(sorted(str(v) for v in raw if v is not None))
    return field, value


def _merge_strategy(field: str) -> str:
    return PROD_MERGE_STRATEGY.get(field, "highest_priority")


def _resolve(values: list[dict[str, Any]], strategy: str) -> Any:
    raw = [item["value"] for item in values]
    if strategy == "strictest_upper_bound":
        return min(raw)
    if strategy == "strictest_lower_bound":
        return max(raw)
    if strategy == "true_wins":
        return any(bool(v) for v in raw)
    if strategy == "false_wins":
        return all(bool(v) for v in raw)
    if strategy == "intersection":
        sets = [set(v) for v in raw]
        out = sets[0] if sets else set()
        for item in sets[1:]:
            out &= item
        return tuple(sorted(out))
    if strategy == "union":
        out: set[Any] = set()
        for item in raw:
            out |= set(item)
        return tuple(sorted(out))
    # highest_priority / must_agree: values are already in deterministic
    # (priority desc, rule key asc) order.
    return raw[0]


def detect_conflicts(rules: tuple[dict[str, Any], ...]
                     ) -> tuple[tuple[Diagnostic, ...],
                                dict[str, dict[str, Any]]]:
    """Find contradictory HARD declarations and resolve them conservatively.

    Resolution follows the production ``MERGE_STRATEGY`` (strictest bound for
    limits), never input order.  The contested field is still reported as an
    ERROR with every participating ``rule_id`` so the resolution can never be
    mistaken for compliance approval.
    """
    candidates = [r for r in rules
                  if str(r.get("constraint_type") or "SOFT").upper() == "HARD"
                  and r.get("enabled", True) is not False]
    ordered = sorted(candidates, key=lambda r: (-_priority(r), _rule_key(r)))
    contributions: dict[str, list[dict[str, Any]]] = {}
    for rule in ordered:
        for action in rule["actions"]:
            item = _contribution(action)
            if item is None:
                continue
            field, value = item
            contributions.setdefault(field, []).append({
                "rule_id": str(rule.get("rule_id") or ""),
                "priority": _numeric(rule.get("priority")) or 0.0,
                "value": value,
            })
    diagnostics: list[Diagnostic] = []
    resolved: dict[str, dict[str, Any]] = {}
    for field in sorted(contributions):
        entries = contributions[field]
        strategy = _merge_strategy(field)
        pairs_seen: set[tuple[str, str]] = set()
        for i, first in enumerate(entries):
            for second in entries[i + 1:]:
                key = tuple(sorted((first["rule_id"], second["rule_id"])))
                if key in pairs_seen or _canonical_value(first["value"]) == _canonical_value(second["value"]):
                    continue
                pairs_seen.add(key)
                # detect_scoped_conflicts already groups by identical scope.
                high, low = (first, second) if first["priority"] >= second["priority"] else (second, first)
                inversion = False
                if strategy == "strictest_upper_bound" and _numeric(low["value"]) is not None:
                    inversion = float(low["value"]) > float(high["value"])
                elif strategy == "strictest_lower_bound" and _numeric(low["value"]) is not None:
                    inversion = float(low["value"]) < float(high["value"])
                diagnostics.append(Diagnostic.make(
                    "PRIORITY_INVERSION" if inversion else "HARD_RULE_CONFLICT",
                    ERROR,
                    f"两条 HARD 规则对 {field} 声明了不同取值："
                    f"{_canonical_value(high['value'])} vs {_canonical_value(low['value'])}",
                    high["rule_id"],
                    conflicting_rule_ids=",".join(sorted(set(key))),
                    field=field,
                    strategy=strategy,
                    resolved=str(_resolve(entries, strategy)),
                    priorities=f"{high['priority']:g}|{low['priority']:g}",
                ))
        if pairs_seen:
            value = _resolve(entries, strategy)
            resolved[field] = {
                "value": value,
                "strategy": strategy,
                "rule_ids": tuple(sorted({e["rule_id"] for e in entries})),
            }
            diagnostics.append(Diagnostic.make(
                "CONFLICT_RESOLVED_STRICTEST", WARNING,
                f"字段 {field} 采用确定性最严格合并结果：{_canonical_value(value)}",
                ",".join(sorted({e["rule_id"] for e in entries})),
                field=field, strategy=strategy, value=_canonical_value(value)))
    return sorted_diagnostics(diagnostics), resolved


def _scope_of(rule: Mapping[str, Any]) -> tuple[str, str]:
    return (str(rule.get("target_entity") or "CargoCase"),
            canonical_hash(rule.get("conditions") or {}))


def detect_scoped_conflicts(rules: tuple[dict[str, Any], ...]
                            ) -> tuple[tuple[Diagnostic, ...], dict[str, dict[str, Any]]]:
    """Scope-aware wrapper: same scope, or a global rule overlapping a scoped one."""
    candidates = [r for r in rules
                  if str(r.get("constraint_type") or "SOFT").upper() == "HARD"
                  and r.get("enabled", True) is not False]
    diagnostics: list[Diagnostic] = []
    resolved: dict[str, dict[str, Any]] = {}
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for rule in candidates:
        grouped.setdefault(_scope_of(rule), []).append(rule)
    scopes = sorted(grouped)
    for scope in scopes:
        scoped_diags, scoped_resolved = detect_conflicts(tuple(grouped[scope]))
        diagnostics.extend(scoped_diags)
        for field, payload in scoped_resolved.items():
            if field not in resolved:
                resolved[field] = payload
    # A condition-free HARD rule overlaps every scoped rule on the same target.
    globals_ = [s for s in scopes if s[1] == canonical_hash({})]
    if not globals_:
        return sorted_diagnostics(diagnostics), resolved
    for scope in scopes:
        if scope in globals_ or scope[1] == canonical_hash({}):
            continue
        combined = list(grouped[scope])
        for global_scope in globals_:
            if global_scope[0] != scope[0]:
                continue
            combined.extend(grouped[global_scope])
        cross_diags, _ = detect_conflicts(tuple(combined))
        diagnostics.extend(cross_diags)
    return dedupe_diagnostics(diagnostics), resolved


# ---------------------------------------------------------------------------
# 3. Classification
# ---------------------------------------------------------------------------

def classify_rules(rules: tuple[dict[str, Any], ...],
                   diagnostics: tuple[Diagnostic, ...],
                   conflicts: tuple[Diagnostic, ...],
                   *, default_evidence_status: str = "verified") -> tuple[ClassifiedRule, ...]:
    conflicted_ids = {d.rule_id for d in conflicts
                      if d.code in {"HARD_RULE_CONFLICT", "PRIORITY_INVERSION"}}
    for diag in conflicts:
        for rid in str(dict(diag.details).get("conflicting_rule_ids", "")).split(","):
            if rid:
                conflicted_ids.add(rid)
    error_ids = {d.rule_id for d in diagnostics if d.severity == ERROR and d.rule_id}
    review_ids = {d.rule_id for d in diagnostics
                  if d.code in {"REVIEW_EVIDENCE", "REVIEW_SEVERITY"} and d.rule_id}
    out: list[ClassifiedRule] = []
    for rule in rules:
        rid = str(rule.get("rule_id") or "")
        raw_type = str(rule.get("constraint_type") or "SOFT").upper()
        evidence = str(rule.get("evidence_status") or default_evidence_status).lower()
        effects: list[str] = []
        reasons: list[str] = []
        for action in rule["actions"]:
            name = str(action.get("action") or "")
            if name in PROD_ACTIONS or name in ACTION_EFFECT:
                effects.append(effect_for_action(name))
        if any(d.code == "UNKNOWN_CONDITION_FIELD" and d.rule_id == rid
               for d in diagnostics):
            effects.append("unknown_attribute_constraints")
        if rid in error_ids or rid in review_ids or evidence != "verified" \
                or str(rule.get("severity") or "").upper() == "REVIEW":
            severity = "REVIEW"
            reasons.append("validation_or_evidence")
        elif rid in conflicted_ids:
            severity = "REVIEW"
            reasons.append("hard_rule_conflict")
        elif raw_type == "DEFAULT":
            severity = "SOFT"
            reasons.append("default_as_soft")
        elif raw_type == "HARD":
            severity = "HARD"
        else:
            severity = "SOFT"
        for effect in effects:
            cap = capability_of(effect)
            if cap["solver_support"] in {UNSUPPORTED, UNKNOWN} and \
                    cap["validator_support"] in {UNSUPPORTED, UNKNOWN}:
                severity = "REVIEW"
                reasons.append(f"unsupported_effect:{effect}")
            elif effect in {"require_manual_confirmation", "unknown_action",
                            "unknown_attribute_constraints", "no_upside_down",
                            "heavy_at_bottom"}:
                severity = "REVIEW"
                reasons.append(f"review_effect:{effect}")
        out.append(ClassifiedRule(rule=rule, severity=severity,
                                  effects=tuple(effects), reasons=tuple(sorted(set(reasons)))))
    return tuple(sorted(out, key=lambda c: (_rule_key(c.rule),)))


# ---------------------------------------------------------------------------
# 4. Compile
# ---------------------------------------------------------------------------

def _condition_prefix(rule: Mapping[str, Any]) -> str | None:
    """Only a simple case_id/cargo_id condition is mappable to a group policy."""
    cond = rule.get("conditions")
    if not isinstance(cond, Mapping):
        return None
    field = str(cond.get("field") or "")
    op = str(cond.get("op") or cond.get("operator") or "equals")
    if field not in {"case_id", "cargo_id"} or op not in {"equals", "starts_with"}:
        return None
    value = str(cond.get("value") or "").strip().upper()
    return value or None


def _all_actions(classified: tuple[ClassifiedRule, ...]) -> list[tuple[ClassifiedRule, dict[str, Any]]]:
    pairs = [(item, action) for item in classified for action in item.rule["actions"]]
    return sorted(pairs, key=lambda pair: (_rule_key(pair[0].rule),
                                           canonical_text(pair[1])))


def compile_ruleset(ruleset: Any) -> CompiledRuleSet:
    """Compile a rule-set into immutable, hash-stable authority inputs."""
    validation_diags, normalised = validate_ruleset(ruleset)
    conflict_diags, resolved = detect_scoped_conflicts(tuple(normalised["rules"]))
    classified = classify_rules(
        tuple(normalised["rules"]), validation_diags, conflict_diags,
        default_evidence_status=normalised["default_evidence_status"])
    diagnostics: list[Diagnostic] = [*validation_diags, *conflict_diags]

    supported: set[str] = set()
    unsupported: set[str] = set()
    withheld: list[str] = []
    partial_effects: list[str] = []
    validator_only_effects: list[str] = []
    solver_options: dict[str, Any] = {}
    validator_constraints: dict[str, Any] = {}
    groups: dict[str, dict[str, Any]] = {}
    height_hard: list[dict[str, Any]] = []
    height_pref: list[dict[str, Any]] = []
    preference_rules: list[dict[str, Any]] = []
    has_hard_exact = False

    for item, action in _all_actions(classified):
        rid = str(item.rule.get("rule_id") or "")
        name = str(action.get("action") or "")
        effect = effect_for_action(name)
        cap = capability_of(effect)
        label = f"{rid}:{name}" if rid else name
        contested_field = PROD_ACTION_FIELDS.get(name)
        is_conflicted = contested_field in resolved and rid in resolved[contested_field]["rule_ids"]
        if item.severity == "REVIEW":
            unsupported.add(label)
            withheld.append(label)
            diagnostics.append(Diagnostic.make(
                "EFFECT_WITHHELD", WARNING,
                f"REVIEW 规则的 {effect} 不下发给 Solver/Validator：{label}", rid,
                action=name, effect=effect))
            continue
        if cap["solver_support"] in {UNSUPPORTED, UNKNOWN} and \
                cap["validator_support"] in {UNSUPPORTED, UNKNOWN}:
            unsupported.add(label)
            withheld.append(label)
            continue
        if cap["solver_support"] == PARTIAL or cap["validator_support"] == PARTIAL:
            partial_effects.append(f"{label}|{effect}")
            diagnostics.append(Diagnostic.make(
                "PARTIAL_CAPABILITY", WARNING,
                f"{label} 只能部分表达：{cap['solver_support']}/{cap['validator_support']}",
                rid, action=name, effect=effect,
                solver=cap["solver_support"], validator=cap["validator_support"]))
        if cap["validator_support"] == VALIDATOR_ONLY:
            validator_only_effects.append(f"{label}|{effect}")
            diagnostics.append(Diagnostic.make(
                "VALIDATOR_ONLY_EFFECT", INFO,
                f"{label} 由 Validator 独立复核，编译器不向 Solver 下发", rid,
                effect=effect))
        supported.add(label)

        if is_conflicted and name in {"set_preferred_container_group",
                                      "set_container_preference", "set_color_group",
                                      "set_exact_layers", "set_min_layers"}:
            # Preferences derived from a contested declaration are withheld;
            # hard limit fields below use the deterministic strictest value.
            supported.discard(label)
            withheld.append(label)
            continue
        if name in {"set_preferred_container_group", "set_container_preference",
                    "set_color_group"}:
            solver_options["prefer_same_container_same_name"] = True
        if name in {"set_min_layers", "set_exact_layers", "force_stack"}:
            value = _int_value(action.get("value"))
            if value is not None and value >= 3:
                solver_options["odd_group_mode"] = "triple_first"
        if effect.startswith("pref_"):
            preference_rules.append({
                "rule_id": rid,
                "action": name,
                "effect": effect,
                "priority": _numeric(item.rule.get("priority")) or 50.0,
                "value": action.get("value"),
                "scope": "SELECTION_PREFERENCE_ONLY",
            })
        if name == "set_hard_height_limit_mm":
            value = _numeric(action.get("value"))
            if value is not None:
                height_hard.append({"rule_id": rid, "priority": _numeric(item.rule.get("priority")) or 0.0,
                                    "value": value, "field": "hard_height_limit_mm"})
        if name == "set_preferred_height_mm":
            value = _numeric(action.get("value"))
            if value is not None:
                height_pref.append({"rule_id": rid, "priority": _numeric(item.rule.get("priority")) or 0.0,
                                    "value": value})
        if name == "set_exact_layers" and item.severity == "HARD":
            has_hard_exact = True
        if name in {"set_min_layers", "set_max_layers", "set_exact_layers",
                    "set_allowed_with", "prohibit_stack", "force_stack"}:
            prefix = _condition_prefix(item.rule)
            if prefix is None:
                supported.discard(label)
                unsupported.add(label)
                withheld.append(label)
                diagnostics.append(Diagnostic.make(
                    "EFFECT_WITHHELD", WARNING,
                    f"{label} 的条件不是可映射到 group 的 case_id/cargo_id 前缀，"
                    "Validator constraints 无法表达", rid, action=name, effect=effect))
                continue
            group = groups.setdefault(prefix, {})
            if name == "set_min_layers":
                group["min_layers"] = _int_value(action.get("value"))
            elif name == "set_max_layers":
                group["max_layers"] = _int_value(action.get("value"))
            elif name == "set_exact_layers":
                group["exact_layers"] = _int_value(action.get("value"))
            elif name == "set_allowed_with":
                raw = action.get("value")
                values = raw if isinstance(raw, (list, tuple, set, frozenset)) else [raw]
                group["allowed_with"] = sorted(str(v).upper() for v in values if v is not None)
            elif name == "prohibit_stack":
                group["max_layers"] = 1
            elif name == "force_stack":
                group["min_layers"] = max(2, int(group.get("min_layers") or 0))
            group = {k: v for k, v in group.items() if v is not None}

    # Hard limits use the deterministic strictest value; a conflict never widens
    # a bound and never silently picks the last rule.
    if height_hard:
        fields = [{"rule_id": e["rule_id"], "priority": e["priority"], "value": e["value"]}
                  for e in height_hard]
        validator_constraints["hard_height_limit_mm"] = _resolve(fields, "strictest_upper_bound")
    if height_pref:
        ordered_pref = sorted(height_pref, key=lambda e: (-e["priority"], e["rule_id"]))
        validator_constraints["preferred_height_mm"] = ordered_pref[0]["value"]
    if "hard_height_limit_mm" in resolved:
        validator_constraints["hard_height_limit_mm"] = resolved["hard_height_limit_mm"]["value"]
    if groups:
        validator_constraints["stack_compatibility"] = {
            key: groups[key] for key in sorted(groups)}
        validator_constraints["group_prefixes"] = sorted(groups)
    if has_hard_exact and "exact_layers" not in resolved:
        validator_constraints["enforce_exact_layers"] = True

    if preference_rules:
        solver_options["preference_rules"] = sorted(
            preference_rules, key=lambda e: (-float(e["priority"]), str(e["rule_id"])))
    solver_options = {k: solver_options[k] for k in sorted(solver_options)}
    validator_constraints = {k: validator_constraints[k]
                             for k in sorted(validator_constraints)
                             if k in VALIDATOR_CONSTRAINT_KEYS}
    final_diagnostics: tuple[Diagnostic, ...] = dedupe_diagnostics(diagnostics)
    summary: dict[str, Any] = {
        "rule_count": len(normalised["rules"]),
        "severity_counts": {
            level: sum(1 for item in classified if item.severity == level)
            for level in ("HARD", "SOFT", "REVIEW")
        },
        "classified_rules": [item.to_dict() for item in classified],
        "supported_count": len(supported),
        "unsupported_count": len(unsupported),
        "supported": sorted(supported),
        "unsupported": sorted(unsupported),
        "withheld_effects": sorted(set(withheld)),
        "partial_effects": sorted(set(partial_effects)),
        "validator_only_effects": sorted(set(validator_only_effects)),
        "conflict_count": sum(1 for d in conflict_diags
                              if d.code in {"HARD_RULE_CONFLICT", "PRIORITY_INVERSION"}),
        "resolved_conflict_fields": sorted(resolved),
        "diagnostic_records": [d.to_dict() for d in final_diagnostics],
        "diagnostic_count": len(final_diagnostics),
        # Stage C CompiledRuleSet has no dedicated option fields; embed them in
        # the immutable execution_summary rather than inventing a new contract.
        "solver_options": solver_options,
        "validator_constraints": validator_constraints,
        "contract_mode": CONTRACT_MODE,
        "rule_vocabulary_mode": RULE_VOCABULARY_MODE,
        "contract_field_note": (
            "Stage C CompiledRuleSet has no solver_options/validator_constraints "
            "fields; both are carried inside execution_summary."
            if CONTRACT_MODE == "stage_c_contract" else
            "Local fallback dataclass used: app.v3_contracts unavailable."
        ),
        "authority_note": (
            "Compiler never claims PASS. Solver options are search inputs only; "
            "the independent Validator remains the final authority."
        ),
    }
    input_hash = canonical_hash({
        **normalised,
        # Order-independent: identical logical rule-sets hash identically even
        # when the caller lists the rules in a different order.
        "rules": sorted(normalised["rules"], key=_rule_key),
    })
    output_hash = canonical_hash({
        "input_hash": input_hash,
        "compiler_version": COMPILER_VERSION,
        "contract_mode": CONTRACT_MODE,
        "supported": sorted(supported),
        "unsupported": sorted(unsupported),
        "diagnostics": [d.to_dict() for d in final_diagnostics],
        "solver_options": solver_options,
        "validator_constraints": validator_constraints,
    })
    return CompiledRuleSet(
        input_ruleset_id=normalised["ruleset_id"],
        input_version=normalised["version"],
        input_hash=input_hash,
        compiler_version=COMPILER_VERSION,
        supported=tuple(sorted(supported)),
        unsupported=tuple(sorted(unsupported)),
        diagnostics=tuple(canonical_text(d.to_dict())
                          for d in final_diagnostics),
        output_hash=output_hash,
        execution_summary=MappingProxyType(summary),
    )


def summary_of(compiled: Any) -> dict[str, Any]:
    raw = getattr(compiled, "execution_summary", None)
    if isinstance(raw, Mapping):
        return dict(raw)
    if hasattr(compiled, "summary_dict"):
        return dict(compiled.summary_dict)
    return {}


def compiled_solver_options(compiled: Any) -> dict[str, Any]:
    return dict(summary_of(compiled).get("solver_options") or {})


def compiled_validator_constraints(compiled: Any) -> dict[str, Any]:
    return dict(summary_of(compiled).get("validator_constraints") or {})


def compiled_diagnostics(compiled: Any) -> tuple[dict[str, Any], ...]:
    records = summary_of(compiled).get("diagnostic_records") or []
    return tuple(dict(item) for item in records)
