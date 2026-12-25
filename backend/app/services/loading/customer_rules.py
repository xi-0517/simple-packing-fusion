"""Safe, data-driven customer packing rules.

No rule is executed as Python.  Conditions are JSON leaves using a fixed set of
operators; actions are a fixed typed vocabulary.  The engine returns the
constraints a packing solver consumes and a per-entity explanation of which
rules matched and why.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

TARGET_ENTITIES = {"CargoLine", "CargoCase", "StackUnit", "ContainerInstance", "PackingPlan"}
CONSTRAINT_TYPES = {"HARD", "SOFT", "DEFAULT"}
OPERATORS = {
    "equals", "not_equals", "contains", "starts_with", "ends_with", "in", "not_in",
    "greater_than", "greater_equal", "less_than", "less_equal", "is_empty",
    "is_not_empty", "fill_color_equals", "is_merged_cell", "field_exists",
}
ACTIONS = {
    "force_stack", "allow_stack", "prohibit_stack", "set_max_layers", "set_min_layers",
    "set_exact_layers", "set_preferred_layers", "set_preferred_height_mm",
    "set_hard_height_limit_mm", "set_allow_rotation", "set_preferred_container_group",
    "set_color_group", "set_container_preference", "set_priority",
    "require_manual_confirmation", "set_warning", "prohibit_cross_container_split",
    "set_pair_with", "set_allowed_with", "set_prohibited_with",
    "set_max_stack_height_mm", "set_min_support_ratio",
}
NUMERIC_ACTIONS = {
    "set_max_layers", "set_min_layers", "set_exact_layers", "set_preferred_layers",
    "set_preferred_height_mm", "set_hard_height_limit_mm", "set_priority",
    "set_max_stack_height_mm", "set_min_support_ratio",
}

#: How each constraint field combines when several rules touch it.
#:
#: ``priority`` means "the highest priority rule decides" and is only used for
#: genuine *preferences* (a colour name, a preferred height).  Everything that
#: is a limit uses the strictest value, so a low priority rule can never widen a
#: high priority rule's bound.  The old code assigned in loop order, which made
#: the *lowest* priority rule win -- that is how P-XY kept a 3-layer ceiling.
MERGE_STRATEGY: dict[str, str] = {
    "min_layers": "strictest_lower_bound",       # max of the candidates
    "min_support_ratio": "strictest_lower_bound",
    "max_layers": "strictest_upper_bound",       # min of the candidates
    "max_stack_height_mm": "strictest_upper_bound",
    "hard_height_limit_mm": "strictest_upper_bound",
    "allowed_with": "intersection",
    "prohibited_with": "union",
    "allow_rotation": "false_wins",              # a permission: one "no" means no
    "forced_stack": "true_wins",
    "prohibit_stack": "true_wins",
    "allow_stack": "true_wins",
    "require_manual_confirmation": "true_wins",
    "prohibit_cross_container_split": "true_wins",
    "pair_required": "true_wins",
    "exact_layers": "must_agree",
    "preferred_layers": "highest_priority",
    "preferred_height_mm": "highest_priority",
    "color_group": "highest_priority",
    "preferred_container_group": "highest_priority",
    "container_preference": "highest_priority",
    "pair_with": "highest_priority",
    "priority": "highest_priority",
}

#: action name -> constraint field it contributes to.
ACTION_FIELDS: dict[str, str] = {
    "force_stack": "forced_stack",
    "allow_stack": "allow_stack",
    "prohibit_stack": "prohibit_stack",
    "set_max_layers": "max_layers",
    "set_min_layers": "min_layers",
    "set_exact_layers": "exact_layers",
    "set_preferred_layers": "preferred_layers",
    "set_preferred_height_mm": "preferred_height_mm",
    "set_hard_height_limit_mm": "hard_height_limit_mm",
    "set_allow_rotation": "allow_rotation",
    "set_color_group": "color_group",
    "set_preferred_container_group": "preferred_container_group",
    "set_container_preference": "container_preference",
    "set_priority": "priority",
    "require_manual_confirmation": "require_manual_confirmation",
    "prohibit_cross_container_split": "prohibit_cross_container_split",
    "set_pair_with": "pair_with",
    "set_allowed_with": "allowed_with",
    "set_prohibited_with": "prohibited_with",
    "set_max_stack_height_mm": "max_stack_height_mm",
    "set_min_support_ratio": "min_support_ratio",
}


def _norm(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip()).lower()


#: The composable condition P（双层）produces on a physical package.  It is a
#: *stack-shape* condition, not a category: a P-ZY is still ZY for compatibility
#: purposes, it just may not sit in a stack of any height other than two.
P_SALES_CONDITION = "p_sales_exact_two_layers"

#: REMARKS spellings that carry the P condition.
#:
#: Confirmed by the business owner on 2026-12-01: ``P``, ``P（示例）`` and
#: ``P（双层）`` are the same marking, and all three take the sample flow.
#: The previous version matched only ``P（双层）`` on purpose — the task book
#: forbade inventing synonyms before someone confirmed them.  This widening is
#: that confirmation, not a guess.
_P_SALES_RE = re.compile(r"^p(?:[（(][^）)]*[）)])?$", re.IGNORECASE)


def is_p_sales(remarks: Any) -> bool:
    """True when REMARKS is the P marking, in any confirmed spelling.

    Bracket width and spacing are normalised, so a half-width ``P(双层)`` from
    a CSV export reads the same as the full-width form.  The whole cell must be
    the marking: ``PC-01`` or ``Packing`` are not P.
    """
    text = re.sub(r"\s+", "", str(remarks or ""))
    if not text:
        return False
    normalised = text.replace("（", "(").replace("）", ")")
    return bool(_P_SALES_RE.match(normalised))


def _get(entity: dict, path: str) -> Any:
    cur: Any = entity
    for part in path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        else:
            cur = getattr(cur, part, None)
        if cur is None:
            return None
    return cur


def _leaf_match(entity: dict, leaf: dict) -> bool:
    field_name = str(leaf.get("field") or "")
    op = str(leaf.get("op") or leaf.get("operator") or "equals")
    expected = leaf.get("value")
    actual = _get(entity, field_name)
    if op == "field_exists":
        return actual is not None
    if op == "is_empty":
        return actual is None or str(actual).strip() == ""
    if op == "is_not_empty":
        return actual is not None and str(actual).strip() != ""
    if op == "is_merged_cell":
        return bool(_get(entity, field_name))
    if op == "fill_color_equals":
        return _norm(_get(entity, "fill_color") or _get(entity, "color")) == _norm(expected)
    if actual is None:
        return op == "not_equals"
    if op == "equals":
        if isinstance(actual, bool):
            return actual is bool(expected) or _norm(actual) == _norm(expected)
        return _norm(actual) == _norm(expected) if not isinstance(expected, (int, float)) else actual == expected
    if op == "not_equals":
        return not _leaf_match(entity, {**leaf, "op": "equals"})
    if op == "contains":
        return _norm(expected) in _norm(actual)
    if op == "starts_with":
        return _norm(actual).startswith(_norm(expected))
    if op == "ends_with":
        return _norm(actual).endswith(_norm(expected))
    if op == "in":
        return any(_norm(actual) == _norm(x) for x in (expected or []))
    if op == "not_in":
        return not _leaf_match(entity, {**leaf, "op": "in"})
    try:
        left = float(actual)
        right = float(expected)
    except (TypeError, ValueError):
        return False
    if op == "greater_than":
        return left > right
    if op == "greater_equal":
        return left >= right
    if op == "less_than":
        return left < right
    if op == "less_equal":
        return left <= right
    return False


def matches_conditions(entity: dict, conditions: dict | None) -> bool:
    if not conditions:
        return True
    if "all" in conditions:
        return all(matches_conditions(entity, item) for item in conditions["all"])
    if "any" in conditions:
        return any(matches_conditions(entity, item) for item in conditions["any"])
    if "not" in conditions:
        return not matches_conditions(entity, conditions["not"])
    return _leaf_match(entity, conditions)


def validate_rule(rule: dict) -> list[str]:
    errors = []
    if not rule.get("rule_name"):
        errors.append("rule_name is required")
    if rule.get("target_entity", "CargoCase") not in TARGET_ENTITIES:
        errors.append("invalid target_entity")
    if rule.get("constraint_type", "SOFT") not in CONSTRAINT_TYPES:
        errors.append("invalid constraint_type")
    if not rule.get("actions"):
        errors.append("at least one action is required")
    for action in rule.get("actions", []):
        name = action.get("action")
        if name not in ACTIONS:
            errors.append(f"unknown action: {name}")
        if name in NUMERIC_ACTIONS:
            try:
                float(action.get("value"))
            except (TypeError, ValueError):
                errors.append(f"{name} requires a numeric value")
    def walk(condition):
        if not condition:
            return
        if "all" in condition:
            for item in condition["all"]: walk(item)
        elif "any" in condition:
            for item in condition["any"]: walk(item)
        elif "not" in condition:
            walk(condition["not"])
        else:
            if condition.get("op", condition.get("operator", "equals")) not in OPERATORS:
                errors.append("invalid condition operator")
            if not condition.get("field"):
                errors.append("condition field is required")
    walk(rule.get("conditions"))
    return errors


@dataclass
class RuleResolution:
    entity_id: str
    matched_rules: list[dict] = field(default_factory=list)
    actions: list[dict] = field(default_factory=list)
    constraints: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    conflicts: list[dict] = field(default_factory=list)
    #: Per field: the value finally used, the merge rule that produced it, and
    #: every rule that contributed one.  A report that prints ``rule_name`` but
    #: executes a different ``actions`` list is exactly the failure this records.
    provenance: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def _contribution(action: dict) -> tuple[str, Any, dict] | None:
    """Turn one action into ``(field, value, extra)`` without assigning it yet."""
    name = action["action"]
    value = action.get("value")
    if name == "set_warning":
        return ("warnings", str(value), {})
    field_name = ACTION_FIELDS.get(name)
    if field_name is None:
        return None
    if name in NUMERIC_ACTIONS:
        number = float(value)
        if field_name in ("max_layers", "min_layers", "exact_layers", "preferred_layers"):
            return (field_name, int(round(number)), {})
        return (field_name, number, {})
    if name in ("force_stack", "allow_stack", "prohibit_stack",
                "require_manual_confirmation", "prohibit_cross_container_split"):
        return (field_name, True, {})
    if name == "set_allow_rotation":
        return (field_name, bool(value), {})
    if name == "set_pair_with":
        return (field_name, str(value or ""), {"pair_required": True})
    if name in ("set_allowed_with", "set_prohibited_with"):
        if isinstance(value, (list, tuple, set)):
            return (field_name, tuple(str(v) for v in value), {})
        return (field_name, (str(value),) if value else (), {})
    return (field_name, value, {})


def _merge_values(strategy: str, values: list) -> Any:
    if strategy == "strictest_lower_bound":
        return max(values)
    if strategy == "strictest_upper_bound":
        return min(values)
    if strategy == "true_wins":
        return any(bool(value) for value in values)
    if strategy == "false_wins":
        return all(bool(value) for value in values)
    if strategy == "intersection":
        allowed = set(values[0])
        for value in values[1:]:
            allowed &= set(value)
        return tuple(sorted(allowed))
    if strategy == "union":
        merged: set = set()
        for value in values:
            merged |= set(value)
        return tuple(sorted(merged))
    # ``highest_priority`` and ``must_agree`` both keep the first contribution;
    # the list is already in descending priority order.
    return values[0]


def resolve_rules(entity: dict, rules: list[dict], defaults: dict | None = None) -> RuleResolution:
    # Key on the physical package when the caller has one.  ``cargo_id`` is a
    # display name and two source rows may share it; keying on it would let the
    # second row's result overwrite the first row's.
    entity_id = str(entity.get("physical_package_id") or entity.get("cargo_id")
                    or entity.get("case_id") or entity.get("id") or "?")
    matched = []
    for rule in sorted(rules, key=lambda r: float(r.get("priority", 0)), reverse=True):
        if rule.get("enabled", True) is False:
            continue
        target = rule.get("target_entity", "CargoCase")
        if target not in ("CargoCase", "CargoLine") and target != entity.get("_target_entity"):
            continue
        if matches_conditions(entity, rule.get("conditions")):
            matched.append(rule)
    # Collect every contribution first, then merge per field.  Assigning inside
    # the loop made the *last* rule win, which is the lowest priority one -- the
    # opposite of what a priority number means.
    contributions: dict[str, list[dict]] = {}
    warnings: list[str] = []
    for rule in matched:
        priority = float(rule.get("priority", 0) or 0)
        for action in rule.get("actions", []):
            contribution = _contribution(action)
            if contribution is None:
                continue
            field_name, value, extra = contribution
            if field_name == "warnings":
                warnings.append(value)
                continue
            entry = {
                "rule_id": rule.get("rule_id"), "rule_name": rule.get("rule_name"),
                "priority": priority, "version": rule.get("version"), "value": value,
            }
            contributions.setdefault(field_name, []).append(entry)
            for key, flag in extra.items():
                contributions.setdefault(key, []).append(
                    {**entry, "value": flag, "derived_from": rule.get("rule_id")})

    constraints = dict(defaults or {})
    provenance: dict[str, dict] = {}
    conflicts: list[dict] = []
    for field_name, entries in contributions.items():
        strategy = MERGE_STRATEGY.get(field_name, "highest_priority")
        if strategy == "must_agree":
            distinct = list(dict.fromkeys(str(entry["value"]) for entry in entries))
            if len(distinct) > 1:
                conflicts.append({
                    "code": "EXACT_LAYERS_CONFLICT", "field": field_name,
                    "message": "多条规则要求不同的精确层数：" + " / ".join(distinct),
                    "rules": [entry["rule_id"] for entry in entries],
                })
        value = _merge_values(strategy, [entry["value"] for entry in entries])
        constraints[field_name] = value
        provenance[field_name] = {
            "value": value,
            "merge": strategy,
            "sources": [{key: entry[key] for key in
                         ("rule_id", "rule_name", "priority", "version", "value")}
                        for entry in entries],
        }

    if constraints.get("forced_stack"):
        lower = constraints.get("min_layers")
        implied = max(2, int(lower or 0))
        if int(lower or 0) < implied:
            constraints["min_layers"] = implied
            provenance["min_layers"] = {
                "value": implied, "merge": "forced_stack_implies_at_least_two",
                "sources": provenance.get("min_layers", {}).get("sources", []),
            }
    if constraints.get("prohibit_stack"):
        constraints["allow_stack"] = False

    exact = constraints.get("exact_layers")
    if exact is not None:
        exact = int(exact)
        lower = constraints.get("min_layers")
        upper = constraints.get("max_layers")
        out_of_range = ((lower is not None and int(lower) > exact)
                        or (upper is not None and int(upper) < exact))
        if out_of_range:
            conflicts.append({
                "code": "EXACT_LAYERS_CONFLICT", "field": "exact_layers",
                "message": (f"精确层数 {exact} 与合并后的层数区间 "
                            f"[{lower}, {upper}] 矛盾"),
                "rules": [entry["rule_id"] for entry in contributions.get("exact_layers", [])],
            })
        else:
            if lower is None:
                constraints["min_layers"] = exact
            if upper is None:
                constraints["max_layers"] = exact

    if constraints.get("prohibit_stack") and (
            constraints.get("forced_stack") or int(constraints.get("min_layers", 0) or 0) >= 2):
        conflicts.append({
            "code": "RULE_CONFLICT",
            "field": "stacking",
            "message": "同一货物同时命中禁止堆叠与强制双层规则，不能自动决策",
            "rules": [r.get("rule_id") for r in matched],
        })
    if constraints.get("max_layers") is not None and constraints.get("min_layers") is not None:
        if int(constraints["max_layers"]) < int(constraints["min_layers"]):
            conflicts.append({
                "code": "RULE_CONFLICT", "field": "max_layers",
                "message": "最大层数小于最小层数", "rules": [r.get("rule_id") for r in matched],
            })
    if constraints.get("hard_height_limit_mm") is not None and constraints.get("preferred_height_mm") is not None:
        if float(constraints["preferred_height_mm"]) > float(constraints["hard_height_limit_mm"]):
            conflicts.append({
                "code": "RULE_CONFLICT", "field": "height",
                "message": "优选高度超过硬性高度限制", "rules": [r.get("rule_id") for r in matched],
            })
    if constraints.get("warnings"):
        warnings.extend(str(item) for item in constraints.pop("warnings"))
    return RuleResolution(
        entity_id=entity_id, matched_rules=matched, actions=[
            action for rule in matched for action in rule.get("actions", [])
        ], constraints=constraints, warnings=warnings,
        conflicts=conflicts, provenance=provenance,
    )


def apply_rules_to_packages(packages: list, rules: list[dict], defaults: dict | None = None) -> dict:
    """Return per-package constraints, conflicts and explanations."""
    results = []
    conflicts = []
    constrained = []
    for p in packages:
        entity = p.to_dict() if hasattr(p, "to_dict") else dict(p)
        entity["_target_entity"] = "CargoCase"
        entity["case_id"] = entity.get("case_id") or entity.get("cargo_id")
        entity["case_code"] = entity.get("case_id")
        entity["package_quantity"] = entity.get("package_count", 1)
        entity["fill_color"] = entity.get("fill_color") or entity.get("color_group")
        raw_color = entity.get("color_group")
        color_map = (defaults or {}).get("color_group_map") or {}
        entity["color_group"] = color_map.get(raw_color) or color_map.get("__none__" if not raw_color else "", raw_color)
        entity["source_color_group"] = raw_color or "NONE"
        entity["cargo_name"] = entity.get("description")
        # The flag travels on the package, but a caller may hand us a package
        # built elsewhere (a saved scenario, a test fixture).  Re-deriving it
        # from REMARKS keeps one source of truth without trusting the field.
        entity[P_SALES_CONDITION] = bool(entity.get(P_SALES_CONDITION)) or is_p_sales(
            entity.get("remarks"))
        resolution = resolve_rules(entity, rules, defaults)
        resolution.constraints.setdefault("color_group", entity.get("color_group"))
        resolution.constraints.setdefault("source_color_group", entity.get("source_color_group"))
        results.append(resolution.to_dict())
        conflicts.extend(resolution.conflicts)
        constrained.append((p, resolution.constraints, resolution))
    return {"results": results, "conflicts": conflicts, "constrained": constrained}
