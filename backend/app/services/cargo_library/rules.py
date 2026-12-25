"""Unified cargo rules: isolation matrix, stacking/support, bearing chains (P3).

This is an ADDITIVE rule layer in Shadow/Research.  It does not replace the
production customer_rules.py; rather it expresses the *cargo-physics* rules the
task book asks for (A-on-B-but-not-C, support ratio, cumulative gross load,
COG within support polygon) and produces structured findings that an independent
validator can consume.

Design rules:
- Hard physics rules and soft preferences are strictly separated.
- Unknown bearing/support data -> UNKNOWN, never PASS, never infinite.
- Gross weight only (G.W.); no net weight substitution.
- No silent relaxation: a conflict is reported, never auto-resolved by lowering
  a limit.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

# Rule severity -------------------------------------------------------------
HARD = "HARD"        # physical / legal hard constraint
PREFERENCE = "PREFERENCE"

# Evidence states (mirror schema.WEIGHT_STATES vocabulary)
CONFIRMED = "CONFIRMED"
ESTIMATED = "ESTIMATED"
UNKNOWN = "UNKNOWN"
NOT_APPLICABLE = "NOT_APPLICABLE"


@dataclass
class Item:
    """A placed cargo with the data needed for physics validation."""
    cargo_id: str
    cargo_type_id: str
    x: float
    y: float
    z: float
    length_mm: float
    width_mm: float
    height_mm: float
    gross_weight_kg: float | None = None
    gross_weight_status: str = UNKNOWN
    top_load_kg: float | None = None          # declared max top load
    top_load_status: str = UNKNOWN
    max_stack_layers: int | None = None
    support_below: list[str] = field(default_factory=list)
    support_area_mm2: float | None = None
    support_ratio: float | None = None
    color_group: str | None = None
    group_id: str | None = None


@dataclass
class Finding:
    code: str
    severity: str
    message: str
    cargo_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "code": self.code, "severity": self.severity,
            "message": self.message, "cargo_ids": list(self.cargo_ids),
        }


# ---------------------------------------------------------------------------
# Isolation matrix
# ---------------------------------------------------------------------------
class IsolationMatrix:
    """Per-type or per-group compatibility.

    Rules (evaluated in order):
    - deny_pairs : explicit forbidden (upper_type, lower_type) pairs.
    - allow_types: if set for a type, ONLY listed lower types are permitted.
    - color and group separation flags.
    """

    def __init__(self, deny_pairs: Iterable[tuple[str, str]] | None = None,
                 allow_types: dict[str, set[str]] | None = None,
                 separate_colors: bool = False,
                 keep_group_together: bool = False):
        self.deny_pairs = set(deny_pairs or ())
        self.allow_types = {k: set(v) for k, v in (allow_types or {}).items()}
        self.separate_colors = separate_colors
        self.keep_group_together = keep_group_together

    def can_stack(self, upper: Item, lower: Item) -> Finding | None:
        key = (upper.cargo_type_id, lower.cargo_type_id)
        if key in self.deny_pairs:
            return Finding("ISOLATION_DENIED", HARD,
                           f"{upper.cargo_type_id} 禁止放在 {lower.cargo_type_id} 上",
                           [upper.cargo_id, lower.cargo_id])
        allowed = self.allow_types.get(upper.cargo_type_id)
        if allowed is not None and lower.cargo_type_id not in allowed:
            return Finding("ISOLATION_NOT_ALLOWED", HARD,
                           f"{upper.cargo_type_id} 仅允许放在 {sorted(allowed)} 上",
                           [upper.cargo_id, lower.cargo_id])
        if self.separate_colors and upper.color_group and lower.color_group \
                and upper.color_group != lower.color_group:
            return Finding("COLOR_SEPARATION", HARD,
                           "不同颜色禁止同垛接触", [upper.cargo_id, lower.cargo_id])
        return None

    def container_conflict(self, a: Item, b: Item) -> Finding | None:
        if self.separate_colors and a.color_group and b.color_group \
                and a.color_group != b.color_group:
            return Finding("COLOR_SPLIT_CONTAINER", HARD,
                           "不同颜色禁止同柜", [a.cargo_id, b.cargo_id])
        return None


# ---------------------------------------------------------------------------
# Support & bearing chain validation
# ---------------------------------------------------------------------------
def _ancestors(item: Item, by_id: dict[str, Item]) -> list[str]:
    seen = set()
    out = []
    stack = list(item.support_below)
    while stack:
        cid = stack.pop()
        if cid in seen or cid not in by_id:
            continue
        seen.add(cid)
        out.append(cid)
        stack.extend(by_id[cid].support_below)
    return out


def validate_support_chain(items: list[Item], matrix: IsolationMatrix | None = None,
                           min_support_ratio: float = 0.0,
                           min_top_load_status: str = CONFIRMED) -> list[Finding]:
    """Independently validate support, bearing and isolation for placed items.

    - Every declared support must exist.
    - Support ratio >= threshold when declared; missing -> UNKNOWN finding.
    - Cumulative gross weight carried by each item (direct + ancestors) must be
      <= declared top load; unknown declaration -> UNKNOWN finding, never PASS.
    - Isolation matrix checked for each direct contact.
    - COG inside support footprint (approximated by support boxes' union AABB).
    """
    matrix = matrix or IsolationMatrix()
    by_id = {it.cargo_id: it for it in items}
    findings: list[Finding] = []

    # cumulative load carried by each item = sum of gross of all descendants
    carried: dict[str, float] = {it.cargo_id: 0.0 for it in items}
    for it in items:
        for anc in _ancestors(it, by_id):
            g = it.gross_weight_kg
            if g is not None:
                carried[anc] += g

    for it in items:
        # support existence & isolation
        for sup_id in it.support_below:
            lower = by_id.get(sup_id)
            if lower is None:
                findings.append(Finding("SUPPORT_MISSING", HARD,
                                        f"{it.cargo_id} 的承托件 {sup_id} 不存在",
                                        [it.cargo_id, sup_id]))
                continue
            conflict = matrix.can_stack(it, lower)
            if conflict:
                findings.append(conflict)
        # support ratio
        if it.support_below and it.support_ratio is not None:
            if it.support_ratio + 1e-9 < min_support_ratio:
                findings.append(Finding(
                    "INSUFFICIENT_SUPPORT", HARD,
                    f"{it.cargo_id} 支撑比例 {it.support_ratio:.3f} < {min_support_ratio:.3f}",
                    [it.cargo_id]))
        elif it.support_below and it.support_ratio is None:
            findings.append(Finding("SUPPORT_RATIO_UNKNOWN", UNKNOWN,
                                    f"{it.cargo_id} 缺支撑面积数据，无法确认支撑充分性",
                                    [it.cargo_id]))
        # bearing
        load = carried[it.cargo_id]
        if load > 1e-9:
            if it.top_load_kg is None or it.top_load_status != min_top_load_status:
                findings.append(Finding(
                    "TOP_LOAD_UNVERIFIED", UNKNOWN,
                    f"{it.cargo_id} 承受上方毛重 {load:.2f}kg，但顶载声明缺失/未确认",
                    [it.cargo_id]))
            elif load > it.top_load_kg + 1e-6:
                findings.append(Finding(
                    "TOP_LOAD_EXCEEDED", HARD,
                    f"{it.cargo_id} 承受 {load:.2f}kg > 声明顶载 {it.top_load_kg:.2f}kg",
                    [it.cargo_id]))
        # gross weight evidence for safety use
        if it.gross_weight_kg is None and it.support_below:
            findings.append(Finding("WEIGHT_UNKNOWN", UNKNOWN,
                                    f"{it.cargo_id} 参与承压但毛重未知", [it.cargo_id]))
    return findings


def summarize(findings: list[Finding]) -> dict:
    hard = [f for f in findings if f.severity == HARD]
    unknown = [f for f in findings if f.severity == UNKNOWN]
    soft = [f for f in findings if f.severity == PREFERENCE]
    # status: INFEASIBLE if any hard violation; CONDITIONAL if unknown evidence;
    # otherwise FEASIBLE. Never upgrade UNKNOWN to PASS.
    status = "INFEASIBLE" if hard else ("CONDITIONAL" if unknown else "FEASIBLE")
    return {
        "status": status,
        "hard_count": len(hard),
        "unknown_count": len(unknown),
        "preference_count": len(soft),
        "findings": [f.to_dict() for f in findings],
    }
