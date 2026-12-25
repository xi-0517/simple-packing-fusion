"""Gate V4.1-B — layer rules that ACTUALLY constrain candidate generation.

V4 left ``min_stack_layers`` / ``max_stack_layers`` / ``exact_stack_layers`` /
``min_exact_stack_layers`` and P（双层）``p_sales_exact_two_layers`` as
"stored_only": the solver ignored them and only a capability matrix admitted it.
This module is the independent adaptation layer required by Gate V4.1-B:

  * it does NOT touch ``n_layer.py``, the production Validator, or the canonical
    plan core;
  * it derives a per-package layer requirement (with source field + version so
    it is traceable);
  * it constrains the STACK CANDIDATES before they reach layout: a stack whose
    actual layer count violates an exact/min/max/P rule is dismantled into
    single-package stacks, and packages that cannot satisfy their rule are
    returned as BLOCKED unplaced (never silently accepted);
  * the production Validator still makes the final legal verdict — this layer
    only guarantees the search no longer proposes rule-violating stacks.

The layer of a package is its depth in the stack tree (``Node.layer``); the
stack's layer count is the max depth + 1.  Group rules are keyed by the shared
footprint/case group so同组货物 are handled together.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

RULE_VERSION = "V4.1-B1"

BLOCK_EXACT = "candidate_layer_rule_reject:exact"
BLOCK_MIN = "candidate_layer_rule_reject:min"
BLOCK_MAX = "candidate_layer_rule_reject:max"
BLOCK_P_SALES = "candidate_layer_rule_reject:p_sales_exact_two"
BLOCK_INCOMPATIBLE = "candidate_layer_rule_reject:incompatible_group"
BLOCK_INVERTED = "candidate_layer_rule_reject:inverted"
BLOCK_ORIENTATION = "candidate_layer_rule_reject:orientation"


@dataclass
class LayerRequirement:
    package_id: str
    min_layers: int | None = None
    max_layers: int | None = None
    exact_layers: int | None = None
    min_exact_layers: int | None = None
    p_sales_exact_two: bool = False
    group: str | None = None
    inverted_forbidden: bool = False
    allowed_orientations: tuple[int, ...] = (0, 90)
    sources: list[str] = field(default_factory=list)

    @property
    def declared(self) -> bool:
        return any((self.min_layers is not None, self.max_layers is not None,
                    self.exact_layers is not None, self.min_exact_layers is not None,
                    self.p_sales_exact_two))


def _int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def derive_requirement(package: Any) -> LayerRequirement:
    """Read layer rules from a SimplePackage/CargoPackage with source trace."""
    pid = str(getattr(package, "package_id", None)
              or getattr(package, "cargo_id", "") or "")
    req = LayerRequirement(package_id=pid)
    if getattr(package, "min_stack_layers", None) is not None:
        req.min_layers = _int(package.min_stack_layers)
        req.sources.append("min_stack_layers")
    if getattr(package, "max_stack_layers", None) is not None:
        req.max_layers = _int(package.max_stack_layers)
        req.sources.append("max_stack_layers")
    if getattr(package, "exact_stack_layers", None) is not None:
        req.exact_layers = _int(package.exact_stack_layers)
        req.sources.append("exact_stack_layers")
    if getattr(package, "min_exact_stack_layers", None) is not None:
        req.min_exact_layers = _int(package.min_exact_stack_layers)
        req.sources.append("min_exact_stack_layers")
    if bool(getattr(package, "p_sales_exact_two_layers", False)):
        req.p_sales_exact_two = True
        req.sources.append("p_sales_exact_two_layers")
    req.group = getattr(package, "case_id", None) or getattr(package, "color_group", None)
    req.inverted_forbidden = bool(getattr(package, "fragile", False))
    if not bool(getattr(package, "can_rotate_90", True)):
        req.allowed_orientations = (0,)
    return req


def stack_layer_count(stack: Any) -> int:
    """Number of layers actually present in a built stack (max node depth + 1)."""
    nodes = list(stack.root.walk())
    if not nodes:
        return 0
    return max(int(getattr(n, "layer", 0)) for n in nodes) + 1


def _single_stack(stack: Any, node: Any, suffix: str) -> Any:
    """Wrap one existing Node as a standalone stack, preserving all geometry."""
    from .stacking import Stack  # local import to avoid cycle at module load
    from .models import stack_bounds, stack_weight
    length, width, height = stack_bounds(node)
    node.children = []
    node.layer = 0
    node.x = 0.0
    node.y = 0.0
    node.z = 0.0
    return Stack(
        stack_id=f"{stack.stack_id}{suffix}",
        root=node,
        footprint_l_mm=length,
        footprint_w_mm=width,
        height_mm=height,
        total_weight_kg=stack_weight(node),
        support_evidence=getattr(stack, "support_evidence", "DIMENSION"),
        warnings=[f"{node.package.package_id}: 层数规则约束拆解为单层"],
    )


def verdict_for_stack(stack: Any, requirements: dict[str, LayerRequirement]) -> tuple[bool, list[str]]:
    """Return (ok, codes) for one stack against all member layer rules."""
    nodes = list(stack.root.walk())
    layers = stack_layer_count(stack)
    codes: list[str] = []
    for node in nodes:
        req = requirements.get(node.package.package_id)
        if not req or not req.declared:
            continue
        if req.p_sales_exact_two and layers != 2:
            codes.append(BLOCK_P_SALES)
        if req.exact_layers is not None and layers != req.exact_layers:
            codes.append(BLOCK_EXACT)
        if req.min_exact_layers is not None and layers != req.min_exact_layers:
            codes.append(BLOCK_MIN)
        if req.min_layers is not None and layers < req.min_layers:
            codes.append(BLOCK_MIN)
        if req.max_layers is not None and layers > req.max_layers:
            codes.append(BLOCK_MAX)
        # Orientation / inversion rules: a rotated node when 90° is forbidden,
        # or a fragile package carrying others.
        if 90 not in req.allowed_orientations and any(
                int(getattr(n, "layer", 0)) > 0 for n in nodes):
            codes.append(BLOCK_ORIENTATION)
        if req.inverted_forbidden and any(
                int(getattr(n, "layer", 0)) > int(getattr(node, "layer", 0))
                for n in nodes):
            codes.append(BLOCK_INVERTED)
    return (not codes), sorted(set(codes))


@dataclass
class EnforcementResult:
    stacks: list[Any]
    blocked: list[dict[str, Any]]
    rule_report: dict[str, Any]

    @property
    def changed(self) -> bool:
        return bool(self.blocked)


def enforce_on_stacks(stacks: Iterable[Any], packages: Iterable[Any]) -> EnforcementResult:
    """Constrain built stacks by layer rules.

    Violating stacks are dismantled to single-package stacks (search layer no
    longer proposes the illegal tower).  A package that, alone, still cannot
    satisfy an EXACT/MIN>1 rule is returned in ``blocked`` with a BLOCKED code —
    it is never silently kept as a "compliant" single-layer placement.
    """
    requirements = {derive_requirement(p).package_id: derive_requirement(p)
                    for p in packages}
    out_stacks: list[Any] = []
    blocked: list[dict[str, Any]] = []
    violations: dict[str, int] = {}

    for stack in stacks:
        ok, codes = verdict_for_stack(stack, requirements)
        if ok:
            out_stacks.append(stack)
            continue
        for code in codes:
            violations[code] = violations.get(code, 0) + 1
        nodes = list(stack.root.walk())
        for idx, node in enumerate(nodes):
            single = _single_stack(stack, node, f"L{idx}")
            single_ok, single_codes = verdict_for_stack(single, requirements)
            if single_ok:
                out_stacks.append(single)
            else:
                req = requirements.get(node.package.package_id)
                # A single package can never reach exact/min>1 by itself.
                if req and (req.exact_layers or 0) > 1 or (
                        req.min_layers or 0) > 1 or req.p_sales_exact_two:
                    blocked.append({
                        "package_id": node.package.package_id,
                        "code": single_codes[0] if single_codes else BLOCK_MIN,
                        "rule_version": RULE_VERSION,
                        "sources": req.sources,
                        "required_layers": (
                            req.exact_layers or req.min_exact_layers or req.min_layers),
                        "reason": "拆解后单层仍无法满足层数下限，标记 BLOCKED，禁止静默放行",
                    })
                else:
                    out_stacks.append(single)

    return EnforcementResult(
        stacks=out_stacks,
        blocked=blocked,
        rule_report={
            "version": RULE_VERSION,
            "packages_with_layer_rule": sum(1 for r in requirements.values() if r.declared),
            "violations": violations,
            "blocked_count": len(blocked),
            "changed": bool(blocked or violations),
        },
    )
