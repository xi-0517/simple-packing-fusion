"""V4 Phase B1/B2 — rule capability matrix + layer-rule honesty layer.

Facts established by code inspection (V4 Phase B): the layer constraints
``min_stack_layers`` / ``max_stack_layers`` / ``exact_stack_layers`` /
``min_exact_stack_layers`` and the customer P（双层）``p_sales_exact_two_layers``
flag are parsed and stored on ``SimplePackage`` but are NOT read by any of the
simple-packing solver strategies (service.py / packing.py / layer_packing.py /
shared_packing.py / stacking.py).  Only ``can_rotate_90`` reaches the solvers.

That is a "field exists, rule does not take effect" gap.  The honest response
is NOT to silently ignore it and NOT to fabricate compliance: every solve whose
input carries such a rule is marked with an explicit capability verdict so the
result can never be presented as "all rules satisfied".  No solver code and no
production Validator is modified here.
"""
from __future__ import annotations

from typing import Any

FULLY_SUPPORTED = "FULLY_SUPPORTED"
PARTIALLY_SUPPORTED = "PARTIALLY_SUPPORTED"
UNSUPPORTED = "UNSUPPORTED"
UNVERIFIED = "UNVERIFIED"

#: Rule -> (stage where it actually takes effect today, capability).
#: Derived from code inspection, not from documentation.
CAPABILITY_MATRIX: dict[str, dict[str, str]] = {
    "container_internal_dimensions": {"stage": "solver+validator", "capability": FULLY_SUPPORTED},
    "door_height": {"stage": "solver+validator", "capability": FULLY_SUPPORTED},
    "full_aabb_bounds": {"stage": "validator", "capability": FULLY_SUPPORTED},
    "collision": {"stage": "validator", "capability": FULLY_SUPPORTED},
    "orientation_90": {"stage": "solver", "capability": FULLY_SUPPORTED},
    "max_payload": {"stage": "solver+validator", "capability": FULLY_SUPPORTED},
    "min_stack_layers": {"stage": "stored_only", "capability": UNSUPPORTED},
    "max_stack_layers": {"stage": "stored_only", "capability": UNSUPPORTED},
    "exact_stack_layers": {"stage": "stored_only", "capability": UNSUPPORTED},
    "p_sales_exact_two_layers": {"stage": "stored_only", "capability": UNSUPPORTED},
    "declared_top_load": {"stage": "validator+supplemental", "capability": PARTIALLY_SUPPORTED},
    "support_below": {"stage": "solver+validator", "capability": PARTIALLY_SUPPORTED},
    "customer_hard": {"stage": "validator", "capability": UNVERIFIED},
    "weight_balanced": {"stage": "validator", "capability": PARTIALLY_SUPPORTED},
}

_LAYER_FIELDS = (
    "min_stack_layers", "max_stack_layers", "exact_stack_layers",
    "min_exact_stack_layers", "p_sales_exact_two_layers",
)


def audit_rules(packages: list[Any]) -> dict[str, Any]:
    """Report which declared rules this solver cannot honour.

    Returns a structured capability verdict.  ``compliant=False`` means at
    least one declared layer rule cannot be enforced; the solve may still
    produce a *geometry trial* but must be labelled CONDITIONAL and must never
    claim rule compliance.
    """
    found: dict[str, int] = {}
    for package in packages:
        for field in _LAYER_FIELDS:
            value = getattr(package, field, None)
            if value is None or value is False or value == 0:
                continue
            key = f"{field}={value}" if not isinstance(value, bool) else field
            found[key] = found.get(key, 0) + 1
    unsupported = sorted(found)
    return {
        "compliant": not unsupported,
        "status": "UNSUPPORTED_LAYER_RULE" if unsupported else "NO_DECLARED_LAYER_RULE",
        "declared_layer_rules": found,
        "unsupported_rules": unsupported,
        "message": (
            "本求解器尚未实现箱单声明的层数规则，结果只能作为几何试排，"
            "不得视为满足客户层数要求；请在三维工作台人工核对。"
            if unsupported else
            "未检测到箱单声明的层数规则（不等于客户无层数要求）。"
        ),
        "matrix_version": "V4-B1",
    }
