"""Gate 2B-3: bounded geometric re-fill of the simple-packing result.

EXPERIMENTAL, DEFAULT OFF, ADDITIVE.  This module never changes the baseline
``solve_packing`` output.  When enabled it proposes *additional* placements in
a separate result block, each accepted only after independent re-verification
from the final coordinates.

Honest scope (read before trusting a number here):

* It reuses the exact geometry verifier ``_verify_geometry`` and the exact load
  ceiling definition ``_load_limit`` (25 kg + declared top load) from
  ``simple_packing.service`` -- no rule is redefined or relaxed.
* ``_verify_weight_rule`` operates on solver-internal ``PlacedStack`` trees.
  A re-fill has no such tree, and fabricating one would be dishonest, so the
  cumulative 25 kg check is RECOMPUTED from the final placement support graph
  using the same ``_load_limit``.  This is reported as
  ``bearing_basis: RECOMPUTED_FROM_PLACEMENT_GRAPH``.
* It never creates a shared/multi-supporter bridge.  A candidate whose support
  is not a single real top face (or the floor) is rejected.  Existing shared
  bridges from the baseline are left untouched.
* ENTRY PATH IS NOT VERIFIED.  Every accepted placement is flagged
  ENTRY_PATH_UNVERIFIED.  This is not an executable loading plan.
* Fixed budgets + max rounds + deterministic sort -> repeatable output.
"""

from __future__ import annotations

import copy
import time
from dataclasses import asdict, dataclass, field
from typing import Any

from ..loading.container_specs import ContainerProfile
from ..loading.solver import Placement
from .matching import MatchBudget, match_cargo_to_envelopes
from .orientation import _edge
from .analyzer import analyze_residual_space

MODULE_VERSION = "2B-3.0"


@dataclass(frozen=True)
class FillOptions:
    """Deterministic limits.  Never wall-clock driven."""

    max_rounds: int = 8
    max_placements_added: int = 200
    max_match_pairs_per_round: int = 2_000
    max_candidates_tried: int = 4_000
    allow_top_of_cargo: bool = True     # floor always allowed; no shared bridges

    def to_dict(self) -> dict[str, int | bool]:
        return asdict(self)


@dataclass
class _Accepted:
    placement: Placement
    envelope_id: str
    orientation_code: str
    support_state: str
    round_index: int


def _placement_from_match(match: dict, package: dict) -> Placement | None:
    """Build a Placement only from a real match + real package numbers."""
    try:
        return Placement(
            cargo_id=str(package["package_id"]),
            x=float(match["x_mm"]), y=float(match["y_mm"]), z=float(match["z_mm"]),
            length_mm=float(match["length_mm"]),
            width_mm=float(match["width_mm"]),
            height_mm=float(match["height_mm"]),
            rotated=match["orientation_code"] in ("WLH", "HLW", "HWL"),
            tier=0,
            mass_basis=str(package.get("weight_semantics") or "unlabelled"),
            gross_weight_kg=package.get("weight_kg"),
            planning_mass_kg=package.get("weight_kg"),
            support_below=(),
            warnings=["RESIDUAL_FILL_ENTRY_PATH_UNVERIFIED"],
        )
    except (KeyError, TypeError, ValueError):
        return None


def _set_support(placement: Placement, match: dict, by_id: dict[str, Placement]) -> bool:
    """Attach at most one REAL supporter.  Multi-support is refused here."""
    support = match["support"]
    state = support["support_state"]
    if state == "FLOOR_SUPPORT":
        return True
    if state != "CARGO_TOP_SUPPORT":
        return False
    supporters = list(support["supports"])
    if len(supporters) != 1:
        return False  # no fabricated shared bridge
    sid = supporters[0]
    parent = by_id.get(sid)
    if parent is None:
        return False
    placement.support_below = (sid,)
    placement.tier = parent.tier + 1
    return True


def _bearing_violations(
    placements: list[Placement], packages_by_id: dict[str, dict],
    bridge_ids: frozenset[str] = frozenset(),
    bridge_shares: dict[tuple[str, str], float] | None = None,
) -> list[dict]:
    """Recompute cumulative load on every supporter from the FINAL graph.

    Uses the same ``_load_limit`` as the solver and verifier (imported lazily to
    avoid a circular import).  Baseline shared bridges contribute their
    AREA-SPLIT share to each supporter (from the baseline's already-verified
    ``support_audit``), exactly as ``recompute_shared_bearing.carried`` does --
    never the full bridge mass.  NOT the PlacedStack-tree check; see module doc.
    """
    from ..simple_packing.service import _load_limit  # local import: no cycle

    shares = bridge_shares or {}
    by_id = {p.cargo_id: p for p in placements}
    children: dict[str, list[str]] = {pid: [] for pid in by_id}
    for p in placements:
        for parent_id in p.support_below:
            children.setdefault(parent_id, []).append(p.cargo_id)

    def carried(pid: str, seen: frozenset[str]) -> float:
        if pid in seen:
            return 0.0
        seen = seen | {pid}
        total = 0.0
        for child_id in children.get(pid, []):
            child = by_id[child_id]
            if child_id in bridge_ids:
                total += shares.get((child_id, pid), 0.0)
            else:
                total += (child.planning_mass_kg or child.gross_weight_kg or 0.0)
                total += carried(child_id, seen)
        return total

    violations: list[dict] = []
    for p in placements:
        load = carried(p.cargo_id, frozenset())
        if load <= 0:
            continue
        pkg = packages_by_id.get(p.cargo_id, {})
        limit, _binding = _load_limit(
            p.planning_mass_kg or p.gross_weight_kg,
            pkg.get("declared_top_load_kg") or getattr(p, "declared_top_load_kg", None))
        if load > limit + 1e-6:
            violations.append({
                "code": "CUMULATIVE_LOAD_EXCEEDED",
                "package_id": p.cargo_id,
                "carried_kg": round(load, 3),
                "limit_kg": round(limit, 3),
                "message": "二次填充后该承托件累计上方载荷超过 25 kg / 声明顶载上限",
            })
    return violations


def _verify_candidate(
    candidate: Placement,
    current: list[Placement],
    packages_by_id: dict[str, dict],
    container: ContainerProfile,
    height_limit: float,
    skip_support_ids: frozenset[str] = frozenset(),
    bridge_ids: frozenset[str] = frozenset(),
    bridge_shares: dict[tuple[str, str], float] | None = None,
) -> list[dict]:
    """Independent verification of the augmented final layout; reject on any hit.

    ``skip_support_ids`` carries the BASELINE's already-verified shared bridges:
    a multi-supporter bridge must not be re-judged by the single-parent support
    assertion (the baseline verifier skips exactly these too).  Its bounds and
    3-D overlap are still fully checked.
    """
    from ..simple_packing.service import _verify_geometry  # local import: no cycle

    augmented = list(current) + [candidate]
    violations = _verify_geometry(
        augmented, container, height_limit, skip_support_ids=set(skip_support_ids))
    violations.extend(_bearing_violations(augmented, packages_by_id, bridge_ids, bridge_shares))

    payload = sum(p.planning_mass_kg or p.gross_weight_kg or 0.0 for p in augmented)
    cap = getattr(container, "max_payload_kg", None)
    if cap and payload > float(cap) + 1e-6:
        violations.append({
            "code": "PAYLOAD_EXCEEDED", "payload_kg": round(payload, 3),
            "limit_kg": float(cap), "message": "二次填充后柜载重超过上限",
        })
    return violations


def apply_residual_fill(
    baseline_result: dict[str, Any],
    packages: list[dict[str, Any]],
    container: ContainerProfile,
    height_limit: float,
    options: FillOptions | None = None,
) -> dict[str, Any]:
    """Propose additive placements; never mutates the baseline result.

    ``packages`` are the full package dicts (with dimensions) from
    ``solve_packing``; unplaced ids are joined to them by package_id.
    """
    opts = options or FillOptions()
    started = time.perf_counter()

    # Accept either the live ContainerProfile (service path) or its serialized
    # dict (direct/public callers).  Never guess dimensions.
    if isinstance(container, dict):
        from ..loading.container_specs import ContainerProfile  # local: no cycle
        allowed = {f for f in ContainerProfile.__dataclass_fields__}
        container = ContainerProfile(**{
            k: v for k, v in container.items() if k in allowed})

    current = [Placement(**{k: v for k, v in p.items() if k != "container_index"})
               for p in baseline_result["placements"]]
    by_id = {p.cargo_id: p for p in current}
    packages_by_id = {str(p.get("package_id")): p for p in packages}

    unplaced_ids: list[str] = []
    seen: set[str] = set()
    for entry in baseline_result.get("unplaced", []):
        pid = str(entry.get("package_id"))
        if pid in seen or pid not in packages_by_id:
            continue
        seen.add(pid)
        unplaced_ids.append(pid)
    unplaced = [packages_by_id[pid] for pid in unplaced_ids]

    # Baseline shared bridges were already verified by recompute_shared_bearing.
    # Their single-parent support assertion must be skipped during fill, exactly
    # as the baseline verifier does; bounds/overlap are still checked.
    bridge_ids = frozenset(
        str(b.get("package_id")) for b in baseline_result.get("shared_loads", [])
        if isinstance(b, dict) and b.get("package_id"))
    # Reuse the baseline verifier's already-computed area-split shares so the
    # recompute matches recompute_shared_bearing exactly (no rule invention).
    bridge_shares: dict[tuple[str, str], float] = {}
    for row in baseline_result.get("verification", {}).get("support_audit", []):
        if isinstance(row, dict) and "bridge_id" in row and "support_id" in row:
            bridge_shares[(str(row["bridge_id"]), str(row["support_id"]))] = float(
                row.get("allocated_share_kg") or 0.0)

    base_placed = len(current)
    base_volume = sum(
        p.length_mm * p.width_mm * p.height_mm / 1e9 for p in current)
    base_unplaced = len(unplaced)

    accepted: list[_Accepted] = []
    rounds: list[dict[str, Any]] = []
    rejections: list[dict[str, Any]] = []
    tried = 0

    for round_index in range(1, opts.max_rounds + 1):
        if len(accepted) >= opts.max_placements_added or not unplaced:
            break
        round_started = time.perf_counter()

        residual = analyze_residual_space(
            [p.to_dict() for p in current], container,
            height_limit_mm=height_limit, envelope_search_mode="maximal_boxes")
        matched = match_cargo_to_envelopes(
            unplaced, residual["candidate_envelopes"],
            [p.to_dict() for p in current], container=container,
            budget=MatchBudget(max_matches=opts.max_match_pairs_per_round))

        pairs = matched["ordered_matches"][: opts.max_match_pairs_per_round]
        added_this_round = 0
        accepted_ids: set[str] = set()

        for pair in pairs:
            if len(accepted) >= opts.max_placements_added:
                break
            if tried >= opts.max_candidates_tried:
                break
            tried += 1
            pid = pair["cargo_id"]
            if pid in accepted_ids or pid in by_id:
                continue
            if not opts.allow_top_of_cargo and pair["support"]["support_state"] != "FLOOR_SUPPORT":
                continue

            candidate = _placement_from_match(pair, packages_by_id[pid])
            if candidate is None:
                rejections.append({"package_id": pid, "code": "INVALID_CANDIDATE",
                                   "message": "候选货物尺寸/重量不可用"})
                continue
            if not _set_support(candidate, pair, by_id):
                rejections.append({"package_id": pid, "code": "NO_SINGLE_REAL_SUPPORT",
                                   "message": "候选无单一真实承托面；二次填充不生成共同承压桥接"})
                continue

            violations = _verify_candidate(
                candidate, current, packages_by_id, container, height_limit,
                skip_support_ids=bridge_ids, bridge_ids=bridge_ids,
                bridge_shares=bridge_shares)
            if violations:
                rejections.append({
                    "package_id": pid, "envelope_id": pair["envelope_id"],
                    "codes": sorted({v["code"] for v in violations}),
                    "violations": violations[:5],
                    "message": "独立验证未通过，回滚该候选",
                })
                continue

            current.append(candidate)
            by_id[candidate.cargo_id] = candidate
            accepted.append(_Accepted(
                placement=candidate, envelope_id=pair["envelope_id"],
                orientation_code=pair["orientation_code"],
                support_state=pair["support"]["support_state"],
                round_index=round_index))
            accepted_ids.add(pid)
            added_this_round += 1

        unplaced = [p for p in unplaced if str(p.get("package_id")) not in accepted_ids]
        rounds.append({
            "round": round_index,
            "envelopes": len(residual["candidate_envelopes"]),
            "match_pairs": matched["summary"]["match_pairs"],
            "candidates_tried": len(pairs),
            "accepted": added_this_round,
            "elapsed_ms": round((time.perf_counter() - round_started) * 1000, 2),
        })
        if added_this_round == 0:
            break

    final_volume = sum(
        p.length_mm * p.width_mm * p.height_mm / 1e9 for p in current)
    unplaced_reasons = [
        {"package_id": str(p.get("package_id")),
         "reason": "NO_VERIFIED_CANDIDATE",
         "message": "在固定预算内没有找到通过独立验证的候选空间"}
        for p in unplaced
    ]
    codes = sorted({c for r in rejections for c in r.get("codes", [])} | {
        r.get("code") for r in rejections if r.get("code")})

    return {
        "module_version": MODULE_VERSION,
        "status": "EXPERIMENTAL",
        "enabled": True,
        "entry_path_state": "ENTRY_PATH_UNVERIFIED",
        "safety_state": "CONDITIONAL_UNVERIFIED_ENTRY",
        "bearing_basis": "RECOMPUTED_FROM_PLACEMENT_GRAPH",
        "shared_bridges_generated": False,
        "exhaustive": False,
        "baseline": {
            "placed_packages": base_placed,
            "unplaced_packages": base_unplaced,
            "placed_volume_m3": round(base_volume, 6),
        },
        "final": {
            "placed_packages": len(current),
            "unplaced_packages": len(unplaced),
            "placed_volume_m3": round(final_volume, 6),
            "added_packages": len(accepted),
            "added_volume_m3": round(final_volume - base_volume, 6),
        },
        "budget": opts.to_dict(),
        "observed": {"candidates_tried": tried, "rounds_run": len(rounds)},
        "rounds": rounds,
        "accepted_placements": [
            {**a.placement.to_dict(), "envelope_id": a.envelope_id,
             "orientation_code": a.orientation_code,
             "support_state": a.support_state, "round": a.round_index}
            for a in accepted
        ],
        "unplaced_remaining": unplaced_reasons,
        "rejection_codes": codes,
        "rejections": rejections[:200],
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
        "notes": [
            "候选空间来自 Gate 2B-1 maximal_boxes；匹配来自 Gate 2B-2 六朝向。",
            "每个新增件都经 _verify_geometry + 由最终 placement 支撑图复算的累计载荷校验（同一 _load_limit）。",
            "未伪造 PlacedStack 树；未生成共同承压桥接；未验证柜门路径；未验证海运绑扎。",
            "baseline 字段完全未改；本块为实验提案，不得作为正式可执行装柜方案。",
        ],
    }
