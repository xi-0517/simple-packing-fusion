"""Orchestration for the simple packing module.

One call takes the parsed cargo, the container choice and the requested number
of boxes, and returns a complete, auditable answer: positions, stack relations,
fill and balance numbers, and a status block that separates what was *checked*
from what is merely *hoped*.  Nothing in this module writes to the professional
loading tables, the customer profiles or any weight mapping.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

from ..loading import weight_semantics as wsem
from ..loading.container_specs import ContainerProfile, apply_overrides, get_profile
from ..loading.diagrams import render_view
from ..loading.solver import Placement
from ..loading.weight import compute_balance
from .layer_packing import solve_layers
from .shared_packing import SharedLoad, solve_shared, _contiguous, _union_covers
from .stacking import Rect
from .models import SimplePackage, Stack, from_cargo_package, from_payload
from .packing import PlacedStack, solve_stacks
from .unplaced_reasons import annotate as annotate_unplaced_reason
from .layer_rules import audit_rules as audit_layer_rules
from .rules import (
    BALANCE_IMBALANCED,
    BALANCE_OK,
    BALANCE_THRESHOLD_UNSET,
    BALANCE_UNKNOWN_WEIGHT,
    FILL_COMPLETE,
    FILL_PARTIAL,
    MODULE_ID,
    RULE_VERSION,
    STACK_LIMIT_BLOCKED,
    STACK_LIMIT_OK,
    STATUS_CONDITIONAL,
    STATUS_GEOMETRY_FEASIBLE,
    STATUS_INFEASIBLE,
    SAFETY_GEOMETRY_FAILED,
    SAFETY_HARD_RULE_FAILED,
    SAFETY_CONDITIONAL,
    SAFETY_STATIC_PASS,
    SUPPORT_EVIDENCE_DECLARED,
    UPPER_LOAD_TOLERANCE_KG,
    EPS,
)
from .stacking import build_stacks

#: How many packages a single ``solve`` call will accept.  A guard against a
#: mistyped sheet, not a business limit.
MAX_PACKAGES = 5000


@dataclass
class SolveOptions:
    allow_stacking: bool = True
    #: ``stack`` keeps the default one-support-many behaviour (towers first).
    #: ``flat`` puts every package on the floor as one single-layer place -- no
    #: package ever carries another; floor space is the hard limit there.
    #: ``layer`` fills the floor first to maximise floor coverage, then stacks
    #: only the overflow onto already-placed top faces (multi-layer).
    #: ``shared`` adds shared-load bridges: a wide package may be carried by two
    #: or more level top faces, its weight split by contact area (still under
    #: the absolute 25 kg rule, verified per supporter).
    layout_mode: str = "stack"
    container_overrides: dict | None = None
    view_container_index: int = 0
    include_views: bool = True
    #: Gate 2B-3 (EXPERIMENTAL, default off).  When true, an additive
    #: ``residual3d_fill`` block proposes extra placements after the baseline
    #: solve.  The baseline placements/summary/status are NEVER changed.
    enable_residual3d: bool = False
    #: Gate V4.1-B (default off -> historical behaviour).  When true, the
    #: independent layer-rule adaptation layer constrains stack candidates:
    #: stacks violating exact/min/max/P（双层）layer rules are dismantled and
    #: packages that cannot satisfy them are returned as BLOCKED unplaced.
    #: Layer rules therefore take effect in candidate generation, not just in
    #: the capability matrix.  Final legality is still decided by the Validator.
    enforce_layer_rules: bool = False


#: The upstream parser uses ``ROW<excel row>`` as a last-resort id when a sheet
#: has no product code and no usable name.  Those are *row* numbers, not piece
#: numbers: in the booking sheet the first box lives on row 5 but is piece 1.
#: The simple module relabels only these placeholders, in input order, so people
#: see "第1件 / 第8件" while the original row stays in ``source_refs``.
_ROW_PLACEHOLDER = re.compile(r"^ROW(\d+)$", re.IGNORECASE)


def _relabel_row_placeholders(packages: list[SimplePackage]) -> None:
    """Replace row-derived placeholder ids with per-piece labels (in-place).

    Only ids that are *pure* ``ROW<digits>`` placeholders are relabelled.  A
    real product code is never touched.  The original id and its Excel row are
    appended to ``source_refs`` so every "第8件" can still be traced back to the
    exact source row it came from -- relabelling is presentation, not evidence.
    """
    changed = False
    for package in packages:
        match = _ROW_PLACEHOLDER.match((package.package_id or "").strip())
        if not match:
            continue
        original_id = package.package_id
        # Prefer the row already recorded by the parser; fall back to the number
        # embedded in the placeholder (which is 1-based like the sheet row).
        excel_row = None
        for ref in package.source_refs:
            if isinstance(ref, dict) and ref.get("row") is not None:
                excel_row = ref["row"]
                break
        if excel_row is None:
            excel_row = int(match.group(1))
        package.source_refs = list(package.source_refs) + [{
            "relabelled_from": original_id,
            "row": excel_row,
            "reason": "行号占位符按件序号重命名（仅简易装箱展示用）",
        }]
        changed = True
    if not changed:
        return
    piece = 0
    for package in packages:
        # Piece numbers follow the package order, and only the relabelled ones
        # consume a number, so a mix of real codes and placeholders stays sane.
        is_placeholder = any(
            isinstance(ref, dict) and "relabelled_from" in ref
            for ref in package.source_refs)
        if not is_placeholder:
            continue
        piece += 1
        label = f"第{piece}件"
        package.package_id = label
        if (package.cargo_name or "").strip().upper() == str(
                package.source_refs[-1].get("relabelled_from") or "").upper():
            package.cargo_name = label


def build_packages(source) -> list[SimplePackage]:
    """Normalise a list of ``CargoPackage`` objects or plain dicts."""
    result: list[SimplePackage] = []
    for index, item in enumerate(source or []):
        if isinstance(item, SimplePackage):
            result.append(item)
        elif isinstance(item, dict):
            result.append(from_payload(item, index))
        else:
            result.append(from_cargo_package(item))
    _relabel_row_placeholders(result)
    return result


# ---------------------------------------------------------------------------
# geometry helpers
# ---------------------------------------------------------------------------
def _node_rect(node) -> tuple[float, float, float, float]:
    """Rectangle of a node inside its stack, with ``l`` along the stack's length."""
    return node.x, node.y, node.length_mm, node.width_mm


def _stack_rects(stack: Stack, rotated: bool | None = None) -> list[dict]:
    """Every package of a stack as an absolute rectangle (mirrors the placement).

    ``rotated`` is passed in from the placement record rather than read off the
    stack: the stack object is shared between candidate attempts, and reading it
    here once produced footprints from a rejected attempt.
    """
    turned = bool(stack.rotated if rotated is None else rotated)
    rects: list[dict] = []
    for node in stack.root.walk():
        x, y, length, width = _node_rect(node)
        if turned:
            x, y = y, stack.footprint_l_mm - (x + length)
            length, width = width, length
        rects.append({
            "package_id": node.package.package_id,
            "parent": None,
            "x": round(stack.x + x, 3),
            "y": round(stack.y + y, 3),
            "z": round(node.z, 3),
            "length_mm": round(length, 3),
            "width_mm": round(width, 3),
            "height_mm": round(node.height_mm, 3),
            "rotated": bool(node.rotated) ^ turned,
            "layer": node.layer,
            "node": node,
        })
    parents = {}
    for node in stack.root.walk():
        for child in node.children:
            parents[child.package.package_id] = node.package.package_id
    for rect in rects:
        rect["parent"] = parents.get(rect["package_id"])
    return rects


def _to_placements(stacks: list[PlacedStack]) -> list[Placement]:
    placements: list[Placement] = []
    for item in stacks:
        for rect in _stack_rects(item.stack, item.rotated):
            node = rect["node"]
            package: SimplePackage = node.package
            placements.append(Placement(
                cargo_id=package.package_id,
                x=rect["x"],
                y=rect["y"],
                z=rect["z"],
                length_mm=rect["length_mm"],
                width_mm=rect["width_mm"],
                height_mm=rect["height_mm"],
                rotated=rect["rotated"],
                tier=rect["layer"],
                mass_basis=package.weight_semantics,
                gross_weight_kg=(
                    package.weight_kg
                    if package.weight_kg is not None
                    and wsem.is_verified_gross(package.weight_semantics)
                    else None
                ),
                planning_mass_kg=package.weight_kg,
                support_below=[rect["parent"]] if rect["parent"] else [],
                stack_id=item.stack.stack_id,
            ))
    return placements


# ---------------------------------------------------------------------------
# independent verification
# ---------------------------------------------------------------------------
def _verify_geometry(placements: list[Placement], container: ContainerProfile,
                     height_limit: float,
                     skip_support_ids: set[str] | None = None) -> list[dict]:
    """Re-check bounds, overlaps and support from the final coordinates.

    This runs on the *output*, not on the solver's own bookkeeping, so a bug in
    the builder shows up here instead of travelling into a document.
    """
    violations: list[dict] = []
    by_id = {p.cargo_id: p for p in placements}
    for p in placements:
        if (p.x < -EPS or p.y < -EPS or p.z < -EPS
                or p.x + p.length_mm > container.internal_length_mm + EPS
                or p.y + p.width_mm > container.internal_width_mm + EPS
                or p.z + p.height_mm > container.internal_height_mm + EPS):
            violations.append({
                "code": "OUT_OF_BOUNDS", "package_id": p.cargo_id,
                "message": "货物超出集装箱内尺寸",
            })
        if p.z + p.height_mm > height_limit + EPS:
            violations.append({
                "code": "ABOVE_HEIGHT_LIMIT", "package_id": p.cargo_id,
                "message": "货物顶部超过可用高度上限（内高与门高取小）",
            })
    ordered = sorted(placements, key=lambda q: (q.z, q.cargo_id))
    for index, first in enumerate(ordered):
        for second in ordered[index + 1:]:
            # Vertical overlap, not "same tier": a two-high stack can collide
            # with a tall single piece that starts at the floor.
            if not (first.z < second.z + second.height_mm - EPS
                    and second.z < first.z + first.height_mm - EPS):
                continue
            if (first.x < second.x + second.length_mm - EPS
                    and first.x + first.length_mm > second.x + EPS
                    and first.y < second.y + second.width_mm - EPS
                    and first.y + first.width_mm > second.y + EPS):
                violations.append({
                    "code": "OVERLAP",
                    "package_id": first.cargo_id,
                    "other_package_id": second.cargo_id,
                    "message": "两件货物在三维空间中重叠",
                })
    for p in placements:
        if p.z <= EPS:
            continue
        # A shared bridge has several supporters and is verified separately by
        # _verify_shared_loads; only its *support* check is skipped here.  Its
        # bounds and its 3-D overlap against every other package are still
        # checked, which is what catches a later carton placed on the bridge.
        if skip_support_ids and p.cargo_id in skip_support_ids:
            continue
        if not p.support_below:
            violations.append({
                "code": "NO_SUPPORT", "package_id": p.cargo_id,
                "message": "上层货物没有记录下方承托件",
            })
            continue
        parent = by_id.get(p.support_below[0])
        if parent is None:
            violations.append({
                "code": "SUPPORT_MISSING", "package_id": p.cargo_id,
                "message": "记录的承托件不在本柜放置清单内",
            })
            continue
        if abs(parent.z + parent.height_mm - p.z) > 0.5:
            violations.append({
                "code": "SUPPORT_HEIGHT_MISMATCH", "package_id": p.cargo_id,
                "message": "上层货物底面与承托件顶面不在同一高度",
            })
        if not (p.x >= parent.x - 0.5
                and p.y >= parent.y - 0.5
                and p.x + p.length_mm <= parent.x + parent.length_mm + 0.5
                and p.y + p.width_mm <= parent.y + parent.width_mm + 0.5):
            violations.append({
                "code": "SUPPORT_INCOMPLETE", "package_id": p.cargo_id,
                "message": "上层货物底面未完整落在承托件顶面内（存在悬空）",
            })
    return violations


def _load_limit(own_weight_kg: float | None,
                declared_top_load_kg: float | None) -> tuple[float, bool]:
    """The strictest upper load this package may carry.

    This is the single shared definition used by BOTH the solver bookkeeping
    and the independent verifier, so the two cannot drift apart.  It is the
    25 kg absolute-difference rule, tightened to a declared top-load rating
    when the shipper supplied one and it is stricter (Gate 1A/1B).
    Returns ``(limit_kg, declared_is_binding)``.
    """
    base = own_weight_kg or 0.0
    limit = base + UPPER_LOAD_TOLERANCE_KG
    if declared_top_load_kg is not None:
        try:
            declared = float(declared_top_load_kg)
        except (TypeError, ValueError):
            declared = None
        if declared is not None and 0 <= declared < limit:
            return declared, True
    return limit, False


def _verify_weight_rule(stacks: list[PlacedStack]) -> list[dict]:
    """Recompute the 25 kg rule per package from the built trees."""
    violations: list[dict] = []
    seen: set[str] = set()
    for item in stacks:
        for node in item.stack.root.walk():
            package = node.package
            if node.subtree_weight_kg <= EPS:
                continue
            if not package.weight_known:
                violations.append({
                    "code": "UNKNOWN_WEIGHT_SUPPORTS_LOAD",
                    "package_id": package.package_id,
                    "message": "重量未知的货物上方还有货物，25 kg 规则无法校验",
                })
                continue
            limit, declared_binding = _load_limit(
                package.weight_kg, package.declared_top_load_kg)
            if node.subtree_weight_kg > limit + EPS:
                violations.append({
                    "code": "UPPER_LOAD_EXCEEDED",
                    "package_id": package.package_id,
                    "upper_total_weight_kg": round(node.subtree_weight_kg, 3),
                    "limit_kg": round(limit, 3),
                    "declared_top_load_kg": package.declared_top_load_kg,
                    "declared_is_binding": declared_binding,
                    "message": (
                        "上方累计重量超过限制（声明顶载取严）"
                        if declared_binding else
                        "上方累计重量超过下方货物自身重量 + 25 kg"),
                })
            # A package may only appear once; catch double counting directly.
            if package.package_id in seen:
                violations.append({
                    "code": "DUPLICATE_PACKAGE",
                    "package_id": package.package_id,
                    "message": "同一件货物被重复统计/重复放置",
                })
            seen.add(package.package_id)
    return violations


def _detect_multi_support(unplaced: list[SimplePackage],
                          placements: list[Placement]) -> list[dict]:
    """Packages that would need *two* lowers at the same height.

    The module refuses to split weight by contact area, so these stay unplaced
    and are reported for a human instead of being quietly stacked.
    """
    if not placements:
        return []
    result: list[dict] = []
    ground = [p for p in placements if p.z <= EPS]
    for package in unplaced:
        if not package.has_geometry:
            continue
        length = float(package.length_mm)
        width = float(package.width_mm)

        def fits_alone(item) -> bool:
            if length <= item.length_mm + EPS and width <= item.width_mm + EPS:
                return True
            return bool(package.can_rotate_90
                        and width <= item.length_mm + EPS
                        and length <= item.width_mm + EPS)

        for index, first in enumerate(ground):
            for second in ground[index + 1:]:
                if fits_alone(first) or fits_alone(second):
                    continue
                lx = min(first.x, second.x)
                ly = min(first.y, second.y)
                rx = max(first.x + first.length_mm, second.x + second.length_mm)
                ry = max(first.y + first.width_mm, second.y + second.width_mm)
                if rx - lx + EPS < length or ry - ly + EPS < width:
                    continue
                result.append({
                    "package_id": package.package_id,
                    "cargo_name": package.cargo_name,
                    "candidate_supports": [first.cargo_id, second.cargo_id],
                    "code": "MULTI_SUPPORT_NEEDS_CONFIRMATION",
                    "message": "该货物需要两件以上下层共同承托，简易算法不按接触面积分摊重量，"
                               "已保留为未装并待人工确认",
                })
                break
            if result and result[-1]["package_id"] == package.package_id:
                break
    return result


def _shared_to_placements(
    bridges: list[SharedLoad],
    packages_by_id: dict[str, SimplePackage],
    tier_by_id: dict[str, int],
) -> list[Placement]:
    """Turn accepted shared bridges into ordinary placements for views/exports.

    The bridge is a flat package resting on several supports.  Its
    ``support_below`` carries every supporter id, which is the single source of
    truth for the shared-load verification below.
    """
    result: list[Placement] = []
    for index, bridge in enumerate(bridges):
        package = packages_by_id.get(bridge.package_id)
        tier = max(
            [tier_by_id.get(s.package_id, 0) for s in bridge.supports] or [0]) + 1
        result.append(Placement(
            cargo_id=bridge.package_id,
            x=bridge.x, y=bridge.y, z=bridge.z_mm,
            length_mm=bridge.length_mm, width_mm=bridge.width_mm,
            height_mm=bridge.height_mm, rotated=bridge.rotated,
            tier=tier,
            mass_basis=package.weight_semantics if package else "unlabelled",
            gross_weight_kg=(
                package.weight_kg if package and package.weight_known else None),
            planning_mass_kg=bridge.weight_kg,
            support_below=[s.package_id for s in bridge.supports],
            warnings=list(bridge.warnings),
            stack_id=f"SH-{index + 1:03d}",
        ))
    return result


def recompute_shared_bearing(
    bridges: list[SharedLoad],
    placements_by_id: dict[str, Placement],
    packages_by_id: dict[str, SimplePackage],
    container: ContainerProfile,
    height_limit: float,
) -> tuple[list[dict], list[dict]]:
    """Independently recompute EVERY shared bridge from final placements.

    Gate 1A: nothing is trusted from the solver's ``SharedLoad`` bookkeeping --
    not its contact areas, not its per-supporter shares, not its verdict.  The
    only thing borrowed from ``bridges`` is the *identity* of which cargo ids
    are bridges (their coordinates come from the final placements).  From the
    final rectangles we recompute:

      * level tops, contiguity, and full union coverage (no gap bridging);
      * each supporter's real contact area and the area-split share;
      * the load ALREADY resting on each supporter from other placements,
        added to the new share (the old verifier checked the share alone);
      * the strictest ceiling per supporter (25 kg rule tightened by a declared
        top-load rating), and the whole ancestor chain of every supporter;
      * height / bounds.

    Returns ``(violations, support_audit)``.  ``support_audit`` is the Gate 1B
    per-supporter evidence: real contact area, coverage, allocated share,
    carried load, limit and whether human confirmation is required.
    """
    violations: list[dict] = []
    support_audit: list[dict] = []
    bridge_ids = [b.package_id for b in bridges]
    by_id = placements_by_id

    # Direct children per cargo id, rebuilt from final support_below links.
    children: dict[str, list[str]] = {pid: [] for pid in by_id}
    for pid, place in by_id.items():
        for parent_id in place.support_below:
            children.setdefault(parent_id, []).append(pid)
    bridge_set = set(bridge_ids)

    def carried(pid: str, seen: set[str],
                exclude_bridge: str | None = None) -> float:
        """Load resting on ``pid`` in the FINAL layout.

        A shared-bridge child contributes its *area-split share*; an ordinary
        child contributes its full planning mass.  Recurses up every child so
        a stack sitting on a supporter is counted in full.  ``seen`` prevents
        a malformed cyclic graph from looping forever.

        ``exclude_bridge`` is used when measuring the load that was already on
        a supporter *before* the bridge under test arrived: in the final
        placements the bridge is already a child of its supporters, so without
        excluding it the new share would be counted twice.
        """
        if pid in seen:
            return 0.0
        seen = seen | {pid}
        total = 0.0
        for child_id in children.get(pid, []):
            if exclude_bridge is not None and child_id == exclude_bridge:
                continue
            child = by_id[child_id]
            if child_id in bridge_set:
                total += recomputed_share.get(child_id, {}).get(pid, 0.0)
            else:
                mass = child.planning_mass_kg or child.gross_weight_kg or 0.0
                total += mass + carried(
                    child_id, seen, exclude_bridge=exclude_bridge)
        return total

    # Pass 1: recompute real contact areas and the area-split shares from the
    # final coordinates.  ``recomputed_share[bridge_id][supporter_id] = kg``.
    recomputed_share: dict[str, dict[str, float]] = {}
    recomputed_contact: dict[str, dict[str, float]] = {}
    for bridge in bridges:
        pid = bridge.package_id
        place = by_id.get(pid)
        if place is None:
            violations.append({
                "code": "SHARED_BRIDGE_MISSING", "package_id": pid,
                "message": "共同承压件本身不在最终放置清单内"})
            continue
        mass = place.planning_mass_kg or place.gross_weight_kg or 0.0
        supporters = list(place.support_below)
        rects: list[Rect] = []
        valid = True
        for sid in supporters:
            sp = by_id.get(sid)
            if sp is None:
                violations.append({
                    "code": "SHARED_SUPPORT_MISSING", "package_id": pid,
                    "support_id": sid,
                    "message": "共同承压的承托件不在最终放置清单内"})
                valid = False
                continue
            if abs(sp.z + sp.height_mm - place.z) > 0.5:
                violations.append({
                    "code": "SHARED_SUPPORT_HEIGHT_MISMATCH", "package_id": pid,
                    "support_id": sid,
                    "message": "共同承压承托件顶面与上层底面不在同一高度"})
            rects.append(Rect(sp.x, sp.y, sp.length_mm, sp.width_mm))
        if not valid or len(rects) < 2:
            if len(rects) < 2:
                violations.append({
                    "code": "SHARED_SUPPORT_COUNT", "package_id": pid,
                    "message": "共同承压至少需要两件承托件"})
            continue
        if not _contiguous(rects):
            violations.append({
                "code": "SHARED_SUPPORT_NOT_CONTIGUOUS", "package_id": pid,
                "message": "承托顶面沿边不连续（存在缝隙或点接触）"})
        covered, contacts = _union_covers(
            rects, place.x, place.y, place.length_mm, place.width_mm)
        if not covered:
            violations.append({
                "code": "SHARED_SUPPORT_INCOMPLETE", "package_id": pid,
                "message": "承托顶面并集未完整覆盖上层底面（存在跨空）"})
        if place.z + place.height_mm > height_limit + EPS:
            violations.append({
                "code": "SHARED_ABOVE_HEIGHT_LIMIT", "package_id": pid,
                "message": "共同承压件顶部超过可用高度上限"})
        if (place.x < -EPS or place.y < -EPS
                or place.x + place.length_mm > container.internal_length_mm + EPS
                or place.y + place.width_mm > container.internal_width_mm + EPS):
            violations.append({
                "code": "SHARED_OUT_OF_BOUNDS", "package_id": pid,
                "message": "共同承压件超出集装箱内尺寸"})
        total_contact = sum(contacts)
        recomputed_contact[pid] = dict(zip(supporters, contacts))
        if total_contact <= 0:
            continue
        recomputed_share[pid] = {
            sid: mass * contact / total_contact
            for sid, contact in zip(supporters, contacts)
        }
        footprint = place.length_mm * place.width_mm
        coverage = total_contact / footprint if footprint > 0 else 0.0
        for sid in supporters:
            sp = by_id[sid]
            package = packages_by_id.get(sid)
            declared = (package.declared_top_load_kg
                        if package is not None else None)
            own = sp.planning_mass_kg or sp.gross_weight_kg or 0.0
            limit, declared_binding = _load_limit(own, declared)
            share = recomputed_share[pid].get(sid, 0.0)
            contact = recomputed_contact[pid].get(sid, 0.0)
            # Exclude this bridge from "already carried": in the final layout it
            # is already a child of its supporters, so counting it here AND
            # adding `share` would double count.
            already = carried(sid, set(), exclude_bridge=pid)
            total_on = already + share
            evidence = {
                "bridge_id": pid,
                "support_id": sid,
                "contact_area_mm2": round(contact, 3),
                "contact_area_m2": round(contact / 1e6, 6),
                "footprint_m2": round(footprint / 1e6, 6),
                "support_coverage_ratio": round(
                    contact / footprint, 4) if footprint > 0 else None,
                "union_coverage_ratio": round(coverage, 4),
                "allocated_share_kg": round(share, 3),
                "already_carried_kg": round(already, 3),
                "total_on_support_kg": round(total_on, 3),
                "support_own_weight_kg": round(own, 3),
                "declared_top_load_kg": declared,
                "declared_is_binding": declared_binding,
                "limit_kg": round(limit, 3),
                "contiguous": bool(_contiguous(rects)),
            }
            support_audit.append(evidence)
            if total_on > limit + EPS:
                violations.append({
                    "code": "SHARED_UPPER_LOAD_EXCEEDED",
                    "package_id": sid,
                    "upper_id": pid,
                    "share_kg": round(share, 3),
                    "already_carried_kg": round(already, 3),
                    "upper_total_weight_kg": round(total_on, 3),
                    "declared_top_load_kg": declared,
                    "declared_is_binding": declared_binding,
                    "limit_kg": round(limit, 3),
                    "message": (
                        "承托件已有载荷与新增分摊累计后超过声明顶载"
                        if declared_binding else
                        "承托件已有载荷与新增分摊累计后超过自重 + 25 kg"),
                })

    # Pass 2: verify the whole ancestor chain of every supporter.  When a
    # supporter itself rests on other cargo, the newly added load propagates
    # upward and must satisfy each ancestor's ceiling too.
    for pid, shares_by_support in recomputed_share.items():
        for sid, share in shares_by_support.items():
            seen_anc: set[str] = set()
            stack = list(by_id[sid].support_below) if sid in by_id else []
            while stack:
                anc = stack.pop()
                if anc in seen_anc:
                    continue
                seen_anc.add(anc)
                anc_place = by_id.get(anc)
                if anc_place is None:
                    continue
                stack.extend(anc_place.support_below)
                anc_package = packages_by_id.get(anc)
                declared = (anc_package.declared_top_load_kg
                            if anc_package is not None else None)
                own = anc_place.planning_mass_kg or anc_place.gross_weight_kg or 0.0
                limit, declared_binding = _load_limit(own, declared)
                total_on = carried(anc, set())
                if total_on > limit + EPS:
                    violations.append({
                        "code": "SHARED_ANCESTOR_LOAD_EXCEEDED",
                        "package_id": anc,
                        "upper_id": pid,
                        "upper_total_weight_kg": round(total_on, 3),
                        "declared_top_load_kg": declared,
                        "declared_is_binding": declared_binding,
                        "limit_kg": round(limit, 3),
                        "message": "共同承压新增载荷沿支撑链向上传导后超过祖先件承压上限",
                    })
    return violations, support_audit


def _verify_shared_loads(
    bridges: list[SharedLoad],
    placements_by_id: dict[str, Placement],
    container: ContainerProfile,
    height_limit: float,
    packages_by_id: dict[str, SimplePackage] | None = None,
) -> list[dict]:
    """Backward-compatible wrapper: return only the violations list.

    The heavy lifting now lives in :func:`recompute_shared_bearing`, which also
    returns the Gate 1B support audit.  Keeping this wrapper means any caller
    that only wanted violations keeps working unchanged.
    """
    packages = packages_by_id or {}
    violations, _ = recompute_shared_bearing(
        bridges, placements_by_id, packages, container, height_limit)
    return violations


# ---------------------------------------------------------------------------
# main entry point
# ---------------------------------------------------------------------------
def solve_packing(
    packages,
    container_code: str = "40GP",
    container_count: int = 1,
    options: SolveOptions | None = None,
) -> dict:
    options = options or SolveOptions()
    normalised = build_packages(packages)
    if len(normalised) > MAX_PACKAGES:
        raise ValueError(f"货物件数 {len(normalised)} 超过本模块单次处理上限 {MAX_PACKAGES}")

    try:
        base_profile = get_profile(container_code)
    except KeyError as exc:
        raise ValueError(f"未知箱型：{container_code}") from exc
    container = apply_overrides(base_profile, options.container_overrides)
    container_count = max(1, int(container_count or 1))
    height_limit = float(min(container.internal_height_mm, container.door_height_mm))

    # ---- stacking / layout strategy -------------------------------------
    layout_mode = str(options.layout_mode or "stack").lower()
    flat_mode = layout_mode == "flat"
    layer_mode = layout_mode == "layer"
    shared_mode = layout_mode == "shared"
    stacked_layout = layer_mode or shared_mode
    stacking_rejections: list[dict] = []
    attempt = variants = None  # assigned below by exactly one strategy
    shared_loads: list[SharedLoad] = []
    # Gate V4.1-B: initialised for every layout branch (see result payload).
    layer_enforcement: dict | None = None
    layer_blocked: list[dict] = []
    if stacked_layout:
        # Layer-first: spread across the floor, then build upwards.  The module
        # owns its own stacking decisions here (build_stacks would make towers
        # first and defeat the floor-coverage goal), so it takes raw packages.
        # ``shared`` is layer-first plus shared-load bridges (see shared_packing).
        allow_stacking = True
        no_geometry = [p for p in normalised if not p.has_geometry]
        if shared_mode:
            attempt, variants, shared_loads = solve_shared(
                normalised, container, container_count,
                height_limit=height_limit, rejections=stacking_rejections)
        else:
            attempt, variants = solve_layers(
                normalised, container, container_count,
                height_limit=height_limit, rejections=stacking_rejections)
    else:
        allow_stacking = bool(options.allow_stacking) and not flat_mode
        if allow_stacking:
            weighted_stacks, single_stacks, no_geometry = build_stacks(
                normalised, height_limit, rejections=stacking_rejections)
            stacks = weighted_stacks + single_stacks
        else:
            stacks = []
            no_geometry = []
            for package in normalised:
                if not package.has_geometry:
                    no_geometry.append(package)
                    continue
                from .models import Node, stack_bounds, stack_weight
                root = Node(package=package, x=0.0, y=0.0, z=0.0, layer=0)
                length, width, height = stack_bounds(root)
                stacks.append(Stack(
                    stack_id=f"S{len(stacks) + 1:03d}",
                    root=root,
                    footprint_l_mm=length,
                    footprint_w_mm=width,
                    height_mm=height,
                    total_weight_kg=stack_weight(root),
                    support_evidence=SUPPORT_EVIDENCE_DECLARED,
                    warnings=(["平铺排列：本件单独占一个地面位，不叠放"] if flat_mode
                              else ["本次请求关闭叠放，按单件存放"]),
                ))
        # Gate V4.1-B: layer rules constrain the STACK CANDIDATES before floor
        # packing.  Default off keeps historical behaviour; explicit on enforces
        # exact/min/max/P（双层）by dismantling violating towers and blocking
        # packages that cannot satisfy their declared layer rule.
        if options.enforce_layer_rules:
            from .layer_rule_enforcer import enforce_on_stacks
            _enforced = enforce_on_stacks(stacks, normalised)
            stacks = _enforced.stacks
            layer_blocked = _enforced.blocked
            layer_enforcement = _enforced.rule_report

        # ---- floor packing ----------------------------------------------
        attempt, variants = solve_stacks(stacks, container, container_count)

    unplaced_entries: list[dict] = []
    unplaced_packages: list[SimplePackage] = []
    # Gate V4.1-B: packages whose declared layer rule cannot be satisfied are
    # BLOCKED (not silently accepted).  They never reach floor packing.
    normalised_by_id = {p.package_id: p for p in normalised}
    for item in layer_blocked:
        pkg = normalised_by_id.get(item["package_id"])
        unplaced_packages.append(pkg) if pkg is not None else None
        unplaced_entries.append(annotate_unplaced_reason({
            "package_id": item["package_id"],
            "cargo_name": getattr(pkg, "cargo_name", None),
            "reason": item["code"],
            "message": item["reason"],
            "container_index": None,
            "layer_rule": {
                "sources": item["sources"],
                "required_layers": item["required_layers"],
                "rule_version": item["rule_version"],
            },
        }, support_or_load_blocked=True))
    for package in no_geometry:
        unplaced_packages.append(package)
        unplaced_entries.append(annotate_unplaced_reason({
            "package_id": package.package_id,
            "cargo_name": package.cargo_name,
            "reason": "MISSING_DIMENSION",
            "message": "缺少长/宽/高，无法参与精确三维排布",
            "container_index": None,
        }, data_incomplete=True))
    for stack, reason in attempt.unplaced:
        for node in stack.root.walk():
            unplaced_packages.append(node.package)
            # V4 B5: NO_SPACE used to carry every meaning.  Annotate with the
            # defensible A..I category while preserving the original code/text.
            # Geometry/support facts we can prove here are passed as context;
            # everything else falls back to an honest "no position found"
            # rather than a false "geometrically impossible".
            geo_impossible = (node.package.height_mm or 0) > float(
                min(container.internal_height_mm, container.door_height_mm)) + 1e-6
            unplaced_entries.append(annotate_unplaced_reason({
                "package_id": node.package.package_id,
                "cargo_name": node.package.cargo_name,
                "reason": reason,
                "message": _reason_text(reason),
                "container_index": None,
                "stack_id": stack.stack_id,
            }, geometry_impossible=geo_impossible,
               support_or_load_blocked=reason in ("OVER_PAYLOAD", "SINGLE_SUPPORT_ONLY")))

    # ---- placements ------------------------------------------------------
    placements_by_container: dict[int, list[Placement]] = {}
    for load in attempt.loads:
        if not load.placements:
            continue
        placements_by_container[load.index] = _to_placements(load.placements)

    packages_by_id = {p.package_id: p for p in normalised}

    # Shared bridges become placements of their own container, in addition to
    # the single-parent stacks.  They are kept out of the geometry check that
    # assumes a single support and verified by their own dedicated pass below.
    if shared_loads:
        tier_by_id: dict[str, int] = {}
        for items in placements_by_container.values():
            for place in items:
                tier_by_id[place.cargo_id] = max(tier_by_id.get(place.cargo_id, 0),
                                                 place.tier)
        bridge_placements = _shared_to_placements(
            shared_loads, packages_by_id, tier_by_id)
        shared_ids = {p.cargo_id for p in bridge_placements}
        for bridge in shared_loads:
            placements_by_container.setdefault(bridge.container_index, [])
        # ``Placement`` has no container_index field (it is added only when the
        # result is serialised), so pair each placement back to its bridge.
        for bridge, place in zip(shared_loads, bridge_placements):
            placements_by_container[bridge.container_index].append(place)
    else:
        shared_ids = set()

    all_placements = [p for items in placements_by_container.values() for p in items]

    geometry_violations: list[dict] = []
    for index, items in placements_by_container.items():
        # Shared bridges keep their bounds and overlap checks; only the
        # single-parent support assertion is replaced by the shared verifier.
        geometry_violations.extend(_verify_geometry(
            items, container, height_limit, skip_support_ids=shared_ids))
    weight_violations = _verify_weight_rule(
        [item for load in attempt.loads for item in load.placements])
    # Gate 1A: the shared-load verifier now recomputes everything from the final
    # placements with the same strict ceiling as the solver (already-carried load
    # + area-split share vs. the stricter of 25 kg / declared top load).  Gate 1B:
    # it also returns per-supporter support evidence for the report.
    shared_violations, support_audit = recompute_shared_bearing(
        shared_loads, {p.cargo_id: p for p in all_placements},
        packages_by_id, container, height_limit)
    # Gate 1B: split violations into geometry defects vs hard-rule breaches so
    # the four-state safety verdict can tell them apart.  Shared codes that are
    # geometric (missing support, gaps, level mismatch, bounds) go with geometry;
    # load-exceeded codes go with the hard 25 kg / declared-top-load rules.
    shared_geometry_codes = {
        "SHARED_BRIDGE_MISSING", "SHARED_SUPPORT_MISSING",
        "SHARED_SUPPORT_HEIGHT_MISMATCH", "SHARED_SUPPORT_COUNT",
        "SHARED_SUPPORT_NOT_CONTIGUOUS", "SHARED_SUPPORT_INCOMPLETE",
        "SHARED_ABOVE_HEIGHT_LIMIT", "SHARED_OUT_OF_BOUNDS",
    }
    geometry_violations.extend(
        v for v in shared_violations if v["code"] in shared_geometry_codes)
    hard_rule_violations = list(weight_violations) + [
        v for v in shared_violations if v["code"] not in shared_geometry_codes]
    violations = geometry_violations + hard_rule_violations  # legacy combined view
    multi_support = [
        item for item in _detect_multi_support(unplaced_packages, all_placements)
        if item.get("package_id") not in shared_ids
    ]

    # ---- metrics ---------------------------------------------------------
    containers_payload = []
    for load in attempt.loads:
        if not load.placements:
            continue
        items = placements_by_container.get(load.index, [])
        bridge_mass = sum(
            b.weight_kg or 0.0 for b in shared_loads
            if b.container_index == load.index)
        balance = compute_balance(items, container)
        volume_m3 = sum(
            (p.length_mm * p.width_mm * p.height_mm) / 1e9 for p in items)
        containers_payload.append({
            "index": load.index,
            "placed_packages": len(items),
            "stacks": len(load.placements),
            "mass_kg": round(load.mass_kg + bridge_mass, 3),
            "unknown_mass_stacks": load.unknown_mass_count,
            "volume_m3": round(volume_m3, 4),
            "volume_utilization": round(
                volume_m3 / _container_volume_m3(container), 4),
            "floor_area_mm2": load.floor_area_mm2,
            "floor_utilization": round(
                load.floor_area_mm2 / (container.internal_length_mm * container.internal_width_mm), 4),
            "payload_limit_kg": container.max_payload_kg,
            "payload_exceeded": bool(
                container.max_payload_kg and load.mass_kg > container.max_payload_kg + EPS),
            "balance": balance.to_dict(),
            "balance_status": _balance_status(balance, container, load.unknown_mass_count),
        })

    total_packages = len(normalised)
    placed_packages = len(all_placements)
    total_pieces = sum((p.pieces or p.quantity or 1) for p in normalised)
    placed_pieces = sum(
        ((p.pieces or p.quantity or 1)
         for p in normalised if p.package_id in {q.cargo_id for q in all_placements}),
    )
    placed_volume = sum((p.length_mm * p.width_mm * p.height_mm) / 1e9 for p in all_placements)
    used_containers = len(containers_payload) or 1
    total_mass = round(
        sum(load.mass_kg for load in attempt.loads)
        + sum(b.weight_kg or 0.0 for b in shared_loads), 3)
    placed_stack_ids = {item.stack.stack_id for load in attempt.loads for item in load.placements}
    multi_stacks = [
        item.stack for load in attempt.loads for item in load.placements
        if item.stack.package_count > 1
    ]

    unknown_weight = [p for p in normalised if not p.weight_known]
    unverified_semantics = [
        p for p in normalised
        if p.weight_known and not wsem.is_verified_gross(p.weight_semantics)
    ]
    top_load_unverified = [
        item.stack for load in attempt.loads for item in load.placements
        if item.stack.package_count > 1
        and item.stack.root.package.declared_top_load_kg is None
    ]

    # ---- status ----------------------------------------------------------
    fill_status = FILL_COMPLETE if not unplaced_entries else FILL_PARTIAL
    if not attempt.loads or placed_packages == 0:
        primary = STATUS_INFEASIBLE
    elif violations or weight_violations or unplaced_entries:
        primary = STATUS_CONDITIONAL
    elif shared_mode and shared_loads:
        # A shared bridge passes the 25 kg arithmetic, but it relies on several
        # packages genuinely bearing together.  Without a declared top-load
        # rating or an on-site confirmation this is only a conditional plan.
        primary = STATUS_CONDITIONAL
    else:
        primary = STATUS_GEOMETRY_FEASIBLE

    balance_statuses = [item["balance_status"] for item in containers_payload]
    if not containers_payload:
        balance_status = BALANCE_UNKNOWN_WEIGHT if unknown_weight else BALANCE_THRESHOLD_UNSET
    elif BALANCE_IMBALANCED in balance_statuses:
        balance_status = BALANCE_IMBALANCED
    elif all(status == BALANCE_OK for status in balance_statuses):
        balance_status = BALANCE_OK
    elif BALANCE_UNKNOWN_WEIGHT in balance_statuses:
        balance_status = BALANCE_UNKNOWN_WEIGHT
    else:
        balance_status = BALANCE_THRESHOLD_UNSET

    stacking_status = STACK_LIMIT_BLOCKED if weight_violations else STACK_LIMIT_OK

    # ---- Gate 1B: four-state safety assessment ---------------------------
    # Mutually exclusive, in strict precedence order.  This is additive: the
    # legacy ``primary`` / flags above keep their exact meaning for old clients.
    payload_exceeded = any(item["payload_exceeded"] for item in containers_payload)
    hard_rule_codes = [
        v["code"] for v in hard_rule_violations
    ] + (["PAYLOAD_EXCEEDED"] if payload_exceeded else [])
    confirmation_codes: list[str] = []
    if shared_loads:
        confirmation_codes.append("SHARED_LOAD_NEEDS_CONFIRMATION")
    # Gate 1B: a shared supporter with no declared top-load rating is exactly
    # the "missing bearing data" case that must keep the plan conditional.
    shared_top_load_unverified = any(
        row.get("declared_top_load_kg") is None for row in support_audit)
    if top_load_unverified or shared_top_load_unverified:
        confirmation_codes.append("TOP_LOAD_UNVERIFIED")
    if multi_support:
        confirmation_codes.append("MULTI_SUPPORT_NEEDS_CONFIRMATION")
    if unknown_weight or unverified_semantics:
        confirmation_codes.append("WEIGHT_SEMANTICS_UNVERIFIED")
    if unplaced_entries:
        confirmation_codes.append("UNPLACED")
    if geometry_violations:
        safety_code = SAFETY_GEOMETRY_FAILED
        safety_reason = "几何校验不合格（超界/重叠/悬空/支撑缺失等）"
    elif hard_rule_codes:
        safety_code = SAFETY_HARD_RULE_FAILED
        safety_reason = "硬性承重或载重规则不合格（25 kg / 声明顶载 / 柜载重）"
    elif confirmation_codes:
        safety_code = SAFETY_CONDITIONAL
        safety_reason = "静态规则通过，但存在需人工确认的承重条件"
    else:
        safety_code = SAFETY_STATIC_PASS
        safety_reason = "全部静态规则通过（不代表海运绑扎/包装结构合格）"
    safety = {
        "code": safety_code,
        "label": {
            SAFETY_GEOMETRY_FAILED: "几何不合格",
            SAFETY_HARD_RULE_FAILED: "硬性规则不合格",
            SAFETY_CONDITIONAL: "条件性方案",
            SAFETY_STATIC_PASS: "静态规则通过",
        }[safety_code],
        "reason": safety_reason,
        "geometry_violation_codes": [v["code"] for v in geometry_violations],
        "hard_rule_violation_codes": hard_rule_codes,
        "needs_confirmation_codes": confirmation_codes,
        "supports_declared_top_load": all(
            s.get("declared_top_load_kg") is not None for s in support_audit
        ) if support_audit else None,
    }

    status = {
        "primary": primary,
        "safety": safety,
        "fill": fill_status,
        "balance": balance_status,
        "stacking_weight": stacking_status,
        "flags": {
            "GEOMETRY_FEASIBLE": not violations and placed_packages > 0,
            "FILL_COMPLETE": fill_status == FILL_COMPLETE,
            "WEIGHT_BALANCED": balance_status == BALANCE_OK,
            "STACKING_WEIGHT_LIMIT_OK": stacking_status == STACK_LIMIT_OK,
            "UNPLACED": bool(unplaced_entries),
            "UNKNOWN_WEIGHT": bool(unknown_weight or unverified_semantics),
            "UNKNOWN_SUPPORT": bool(multi_support)
            or any(stack.support_evidence != SUPPORT_EVIDENCE_DECLARED
                   for stack in multi_stacks),
            "TOP_LOAD_UNVERIFIED": bool(top_load_unverified),
            "SHARED_LOAD": bool(shared_loads),
            "CONDITIONAL": primary == STATUS_CONDITIONAL,
            "INFEASIBLE": primary == STATUS_INFEASIBLE,
        },
        "messages": _status_messages(
            primary=primary,
            unplaced=unplaced_entries,
            unknown_weight=unknown_weight,
            unverified_semantics=unverified_semantics,
            top_load_unverified=top_load_unverified,
            balance_status=balance_status,
            multi_support=multi_support,
            stacking_rejections=stacking_rejections,
        ),
    }
    if shared_loads:
        status["messages"].insert(0, {
            "level": "warning",
            "code": "SHARED_LOAD_NEEDS_CONFIRMATION",
            "message": (
                f"共同承压分层满铺：{len(shared_loads)} 件大底面货物跨放在多件顶层货物上，"
                "已按接触面积分摊重量并逐件校验 25 kg 规则；"
                "但多件共同受力、包装承压与现场绑扎需人工确认，结论为条件可行。"
            ),
        })

    # A flat layout has one hard physical ceiling: the sum of the packages'
    # real footprints against the container floor.  Reporting it keeps an
    # "18 of 29 placed" result from looking like a solver failure when the
    # cargo simply cannot fit on one layer.
    geometry_packages = [p for p in normalised if p.has_geometry]
    floor_needed_m2 = sum(
        float(p.length_mm) * float(p.width_mm) for p in geometry_packages) / 1e6
    floor_available_m2 = (
        float(container.internal_length_mm) * float(container.internal_width_mm)
        * container_count / 1e6
    )
    floor_area_upper_bound = (
        int(floor_available_m2 / floor_needed_m2 * len(geometry_packages))
        if floor_needed_m2 > 0 else len(geometry_packages)
    )
    floor_area_exceeded = floor_needed_m2 > floor_available_m2 + EPS
    if stacked_layout:
        mean_floor_pct = (
            100.0 * sum(item["floor_utilization"] for item in containers_payload)
            / len(containers_payload) if containers_payload else 0.0
        )
        floor_message = (
            f"分层满铺：先把尽量多的货物铺满柜底（各柜平均底板率 {mean_floor_pct:.1f}%），"
            f"单件底面积合计 {floor_needed_m2:.2f} 平方米，"
            f"{container_count} 个 {container.code} 柜底合计 {floor_available_m2:.2f} 平方米；"
            + ("底面积超过柜底是正常情况，多出的货物按 25 kg 规则逐层叠放到已有顶面，"
               "不要求单层全装。"
               if floor_area_exceeded
               else "底面积未超过柜底，仍会尝试向上叠放以平衡各柜配载。")
        )
        if shared_mode:
            floor_message += (
                f" 共同承压模式已尝试把 {len(shared_loads)} 件大底面货物跨放到多件同高顶面，"
                "按接触面积分摊重量；这部分为条件可行，需现场确认共同受力与绑扎。"
            )
    else:
        floor_message = (
            f"平铺所需底面积 {floor_needed_m2:.2f} 平方米，"
            f"{container_count} 个 {container.code} 柜底合计 {floor_available_m2:.2f} 平方米；"
            + ("底面积已超过柜底，平铺无法装入全部货物（面积上限约 "
               f"{floor_area_upper_bound} 件，形状碎片还会更低）。"
               if floor_area_exceeded
               else "底面积允许单层铺开，实际件数仍受长宽组合与门洞限制。")
        )
    floor_diagnosis = {
        "mode": layout_mode,
        "required_floor_m2": round(floor_needed_m2, 3),
        "available_floor_m2": round(floor_available_m2, 3),
        "floor_area_exceeded": floor_area_exceeded,
        "area_only_upper_bound_packages": floor_area_upper_bound,
        "message": floor_message,
    }

    summary = {
        "total_packages": total_packages,
        "placed_packages": placed_packages,
        "unplaced_packages": len(unplaced_entries),
        "package_fill_rate": round(placed_packages / total_packages, 4) if total_packages else 0.0,
        "total_pieces": round(total_pieces, 3),
        "placed_pieces": round(placed_pieces, 3),
        "piece_fill_rate": round(placed_pieces / total_pieces, 4) if total_pieces else 0.0,
        "total_weight_kg": round(sum(p.weight_kg for p in normalised if p.weight_known), 3),
        "placed_weight_kg": total_mass,
        "payload_limit_total_kg": round(
            float(container.max_payload_kg or 0.0) * used_containers, 3),
        "volume_utilization": round(
            placed_volume / (_container_volume_m3(container) * used_containers), 4),
        "floor_utilization": round(
            sum(item["floor_area_mm2"] for item in containers_payload)
            / (container.internal_length_mm * container.internal_width_mm * used_containers), 4),
        "stack_count": len(placed_stack_ids),
        "multi_package_stack_count": len(multi_stacks),
        "max_layer_count": (max((p.tier for p in all_placements)) + 1) if all_placements else 0,
        "containers_used": len(containers_payload),
        "containers_requested": container_count,
        "unknown_weight_packages": len(unknown_weight),
        "unverified_weight_semantics_packages": len(unverified_semantics),
    }

    result = {
        "module": MODULE_ID,
        "rule_version": RULE_VERSION,
        "result_id": f"SIMPLE-{uuid.uuid4().hex[:10]}",
        "container": {
            **container.to_dict(),
            "height_limit_mm": height_limit,
            "height_limit_source": "min(internal_height_mm, door_height_mm)",
        },
        "request": {
            "container_code": container.code,
            "container_count": container_count,
            "allow_stacking": allow_stacking,
            "layout_mode": layout_mode,
            "upper_load_tolerance_kg": UPPER_LOAD_TOLERANCE_KG,
        },
        "layout_mode": layout_mode,
        "floor_diagnosis": floor_diagnosis,
        "status": status,
        # V4 Phase B1/B2 — rule capability honesty layer.  Declared layer rules
        # that the solver cannot honour are surfaced explicitly instead of being
        # silently ignored; a geometry trial is never presented as rule-compliant.
        "rule_capability": audit_layer_rules(normalised),
        # Gate V4.1-B: when layer-rule enforcement is explicitly on, report the
        # real effect on stack candidates (what was dismantled / blocked).
        "layer_enforcement": layer_enforcement if layer_enforcement is not None else {
            "version": "V4.1-B1", "enabled": False,
            "note": "层数规则强制关闭（历史行为）；开启SolveOptions.enforce_layer_rules后生效",
        },
        "summary": summary,
        "packages": [p.to_dict() for p in normalised],
        "containers": containers_payload,
        "stacks": [
            item.stack.to_dict()
            for load in attempt.loads for item in load.placements
        ],
        "placements": [
            {**p.to_dict(), "container_index": index}
            for index, items in placements_by_container.items() for p in items
        ],
        "unplaced": unplaced_entries,
        "stacking_rejections": stacking_rejections,
        "multi_support_pending": multi_support,
        "shared_loads": [b.to_dict() for b in shared_loads],
        "candidate_variants": variants,
        "verification": {
            # Legacy combined field kept unchanged for existing consumers.
            "geometry_violations": violations,
            "weight_rule_violations": weight_violations,
            # Gate 1B: finer-grained views; all recomputed from final placements.
            "geometry_defects": geometry_violations,
            "hard_rule_violations": hard_rule_violations,
            "shared_load_violations": shared_violations,
            "support_audit": support_audit,
            "support_definitions": {
                "contact_area": "承托件与上层件底面的真实重叠面积（从最终坐标重算）",
                "support_coverage_ratio": "该承托件接触面积 / 上层件底面积",
                "union_coverage_ratio": "所有承托件接触面积并集 / 上层件底面积（1.0=完整覆盖）",
                "allocated_share_kg": "按接触面积分摊给本承托件的上层重量",
                "already_carried_kg": "本承托件在本次分摊之前已承载的上方重量",
                "total_on_support_kg": "已承载 + 本次分摊，用于 25 kg / 声明顶载判定",
                "declared_top_load_kg": "包装声明顶载；为 null 表示箱单未提供，取更严值失败时留条件性",
                "declared_is_binding": "声明顶载是否比 25 kg 规则更严并实际采用",
            },
            "checked_packages": placed_packages,
        },
        "notes": [
            "25 kg 是本模块的规划重量规则，不是制造商包装承压能力；通过该规则不等于包装结构合格。",
            "本结果只做静态几何与重量试排，未验证海运过程中的动态抗倾覆、抗滑移与绑扎安全。",
            "重心按每件货物均匀密度长方体的几何中心估算；单件真实重心未知。",
            "平衡比较仅用于同等装入件数候选之间的排序，未配置业务重心容差时不下「已平衡」结论。",
        ],
    }

    if flat_mode or stacked_layout:
        # Added after the status block: the floor arithmetic needs the real
        # package list, which is normalised before the summary but after the
        # first status assembly.  In stacked layouts an exceeded single-layer
        # floor area is expected (that is why stacking exists), so it is only info.
        result["status"]["messages"].insert(0, {
            "level": ("warning" if (flat_mode and floor_diagnosis.get("floor_area_exceeded"))
                      else "info"),
            "code": ("FLAT_FLOOR_AREA_LIMIT" if flat_mode else
                     "SHARED_LAYOUT" if shared_mode else "LAYER_FLOOR_FIRST"),
            "message": floor_diagnosis.get("message") or "",
        })
        result["status"]["flags"][
            "FLAT_LAYOUT" if flat_mode else
            "SHARED_LAYOUT" if shared_mode else "LAYER_LAYOUT"] = True

    if options.include_views:
        result["views"] = _render_views(
            placements_by_container, container, attempt, options.view_container_index)
        result["views_container_index"] = _pick_view_container(
            placements_by_container, options.view_container_index)

    # Gate 2B-3 (EXPERIMENTAL, default OFF).  Additive only: the baseline
    # result above is never mutated.  The proposal block is clearly flagged so
    # no caller mistakes it for an executable/verified loading plan.
    if getattr(options, "enable_residual3d", False):
        from ..residual3d.residual_fill import apply_residual_fill  # lazy: no cycle
        try:
            result["residual3d_fill"] = apply_residual_fill(
                result, [p.to_dict() for p in normalised], container, height_limit)
        except Exception as exc:  # never let the experimental block break a solve
            result["residual3d_fill"] = {
                "module_version": "2B-3.0", "status": "DEGRADED",
                "enabled": True, "entry_path_state": "ENTRY_PATH_UNVERIFIED",
                "error": f"{type(exc).__name__}: {exc}",
                "accepted_placements": [],
            }
    return result


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def _container_volume_m3(container: ContainerProfile) -> float:
    return (container.internal_length_mm * container.internal_width_mm
            * container.internal_height_mm) / 1e9


def _balance_status(balance, container: ContainerProfile,
                    unknown_mass_count: int = 0) -> str:
    if unknown_mass_count > 0:
        # A load with an unweighed piece has no complete distribution to judge.
        return BALANCE_UNKNOWN_WEIGHT
    limit_x = container.max_cg_offset_x_mm
    limit_y = container.max_cg_offset_y_mm
    if balance.total_mass_kg <= 0:
        return BALANCE_UNKNOWN_WEIGHT
    if limit_x is None and limit_y is None:
        # No approved threshold: report the numbers, never bless the load.
        return BALANCE_THRESHOLD_UNSET
    if limit_x is not None and abs(balance.offset_x_from_mid_mm or 0.0) > limit_x:
        return BALANCE_IMBALANCED
    if limit_y is not None and abs(balance.offset_y_from_centre_mm or 0.0) > limit_y:
        return BALANCE_IMBALANCED
    return BALANCE_OK


def _reason_text(reason: str) -> str:
    from .rules import PACKAGE_REASONS
    return PACKAGE_REASONS.get(reason, reason)


def _status_messages(*, primary, unplaced, unknown_weight, unverified_semantics,
                     top_load_unverified, balance_status, multi_support,
                     stacking_rejections=None, floor_diagnosis=None) -> list[dict]:
    messages: list[dict] = []
    if unplaced:
        counts: dict[str, int] = {}
        for item in unplaced:
            counts[item["reason"]] = counts.get(item["reason"], 0) + 1
        detail = "、".join(f"{_reason_text(code)}×{count}" for code, count in counts.items())
        messages.append({
            "level": "error",
            "code": "UNPLACED",
            "message": f"有 {len(unplaced)} 件货物未装入：{detail}",
        })
    if unknown_weight:
        messages.append({
            "level": "warning",
            "code": "UNKNOWN_WEIGHT",
            "message": f"{len(unknown_weight)} 件货物没有可用重量，未参与配重与承压判断，"
                       "系统不会用估算值替代",
        })
    if unverified_semantics:
        messages.append({
            "level": "warning",
            "code": "UNKNOWN_WEIGHT_SEMANTICS",
            "message": f"{len(unverified_semantics)} 件货物的重量口径不是已确认毛重，"
                       "载重与重心结论只能视为暂定",
        })
    if top_load_unverified:
        messages.append({
            "level": "warning",
            "code": "TOP_LOAD_UNVERIFIED",
            "message": f"{len(top_load_unverified)} 个叠放垛的箱单未声明允许顶载，"
                       "承压能力未知；25 kg 规则不能替代包装强度验证",
        })
    if multi_support:
        messages.append({
            "level": "warning",
            "code": "UNKNOWN_SUPPORT",
            "message": f"{len(multi_support)} 件货物需要多件共同承托，简易算法不按面积分摊，待人工确认",
        })
    if floor_diagnosis is not None:
        messages.append({
            "level": "warning" if floor_diagnosis.get("floor_area_exceeded") else "info",
            "code": "FLAT_FLOOR_AREA_LIMIT",
            "message": floor_diagnosis.get("message") or "",
        })
    if stacking_rejections:
        messages.append({
            "level": "info",
            "code": "STACKING_REJECTED_BY_WEIGHT",
            "message": (
                f"{len(stacking_rejections)} 组叠放因上方累计重量超过「下层自重 + 25 kg」"
                "被拒绝，明细见 stacking_rejections；这些货物已改为单独成垛或另寻承托件"
            ),
        })
    if balance_status == BALANCE_THRESHOLD_UNSET:
        messages.append({
            "level": "info",
            "code": "BALANCE_THRESHOLD_UNSET",
            "message": "集装箱档案未配置重心偏移容差，本次只报数值，不判定「已平衡」",
        })
    if primary == STATUS_INFEASIBLE:
        messages.append({
            "level": "error",
            "code": "INFEASIBLE",
            "message": "没有任何货物被装入，本次方案不可用",
        })
    return messages


def _pick_view_container(placements_by_container: dict[int, list[Placement]],
                         index: int) -> int | None:
    if index in placements_by_container:
        return index
    if placements_by_container:
        return sorted(placements_by_container)[0]
    return None


def _render_views(placements_by_container: dict[int, list[Placement]],
                  container: ContainerProfile, attempt, index: int) -> dict:
    chosen = _pick_view_container(placements_by_container, index)
    if chosen is None:
        return {}
    items = placements_by_container[chosen]
    # The banner names every piece left outside *this* box, not just the stack
    # roots; the full unplaced list with reasons is carried separately.
    unplaced = []
    for stack, _reason in attempt.unplaced:
        for node in stack.root.walk():
            unplaced.append({"cargo_id": node.package.package_id})
    views = {}
    for view in ("top", "side", "end"):
        views[view] = render_view(
            view, items, container,
            status=None, unplaced=unplaced, show_cg=True, draft=True,
        )
    return views
