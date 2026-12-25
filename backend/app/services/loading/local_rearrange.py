"""Gate 2E: bounded, rollback-safe local rearrangement of a FIXED plan.

HONEST SCOPE -- additive, experimental, no default changed.

Every move operates on an ATOMIC SUPPORT SUBTREE: a placement with descendants
is moved together with its whole support subtree, preserving relative
coordinates.  A bottom placement carrying children is NEVER moved alone.  Each
candidate layout is re-validated with the EXISTING professional validator and
re-checked with the Gate 2D entry-path module; any hard violation or newly
blocked entry is rejected and the move is rolled back.

Deterministic acceptance is governed ONLY by fixed budgets and a graded,
explainable objective -- never wall-clock time:

  1) hard safety violations must stay zero (gate);
  2) more placed volume is better;
  3) more placed pieces is better;
  4) fewer entry-blocked pieces is better;
  5) canonical coordinate string as stable tiebreak.

No improvement is reported honestly as NO_IMPROVEMENT.  Nothing here claims
sea-transport stability or lashing safety; the model is unchanged from Gate 2D.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from typing import Any

from .container_specs import ContainerProfile
from .entry_path import ENTRY_PATH_BLOCKED, check_entry_path
from .manifest import CargoPackage
from .solver import Placement
from .validator import validate

MODULE_VERSION = "2E.0"

_FILL_OUTCOME_CODES = frozenset({"UNPLACED", "MISSING_PLACEMENT"})


@dataclass(frozen=True)
class RearrangeBudget:
    """All limits are node/candidate counts -- never seconds."""

    max_nodes: int = 60
    max_moves: int = 40
    max_candidates: int = 240
    beam_width: int = 4

    def to_dict(self) -> dict[str, int]:
        return {"max_nodes": self.max_nodes, "max_moves": self.max_moves,
                "max_candidates": self.max_candidates,
                "beam_width": self.beam_width}


def _children_map(placements: list[Placement]) -> dict[str, list[str]]:
    children: dict[str, list[str]] = {p.cargo_id: [] for p in placements}
    for p in placements:
        for sid in p.support_below:
            children.setdefault(sid, []).append(p.cargo_id)
    return children


def _subtree_closure(root_id: str, children: dict[str, list[str]]) -> set[str]:
    """Full descendant closure; the atomic set that must move together."""
    seen: set[str] = set()
    stack = [root_id]
    while stack:
        cid = stack.pop()
        if cid in seen:
            continue
        seen.add(cid)
        stack.extend(children.get(cid, []))
    return seen


def _hard(validation: Any) -> list[dict]:
    return [
        f.to_dict() for f in validation.findings
        if getattr(f, "severity", "") == "error"
        and getattr(f, "code", "") not in _FILL_OUTCOME_CODES
    ]


def _evaluate(placements: list[Placement], packages: list[CargoPackage],
              unplaced: list[dict], container: ContainerProfile,
              constraints: dict) -> dict[str, Any]:
    validation = validate(packages, placements, unplaced, container,
                          constraints=constraints, stack_trial=True)
    entry = check_entry_path(placements, container)
    volume = round(sum(
        p.length_mm * p.width_mm * p.height_mm / 1e9 for p in placements), 6)
    return {
        "placed_count": len(placements),
        "placed_volume_m3": volume,
        "hard_violations": _hard(validation),
        "entry_blocked": entry["counts"]["ENTRY_PATH_BLOCKED"],
        "canonical": json.dumps(
            sorted((p.cargo_id, round(p.x, 3), round(p.y, 3), round(p.z, 3))
                   for p in placements), ensure_ascii=False),
        "placements": placements,
    }


def _metric_grade(e: dict[str, Any]) -> tuple:
    """Real improvement only; canonical coordinates are NOT a gain."""
    return (-len(e["hard_violations"]), e["placed_volume_m3"],
            e["placed_count"], -e["entry_blocked"])


def _grade(e: dict[str, Any]) -> tuple:
    """Beam ordering with a deterministic tiebreak; not an improvement test."""
    return _metric_grade(e) + (e["canonical"],)


def _apply_translation(placements: list[Placement], ids: set[str],
                       dx: float, dy: float) -> list[Placement]:
    """Return a NEW list; only ids in the subtree move, relative coords kept."""
    moved = []
    for p in placements:
        q = copy.copy(p)
        if q.cargo_id in ids:
            q.x = round(q.x + dx, 3)
            q.y = round(q.y + dy, 3)
        moved.append(q)
    return moved


def _reinsert_moves(
    placements: list[Placement], unplaced: list[dict],
    packages: list[CargoPackage], container: ContainerProfile,
    max_candidates: int,
) -> list[tuple]:
    """Try unplaced cargo in allowed orientations into residual envelopes.

    This is the ONLY move type that can raise placed volume/count.  Each item
    is generated as a candidate placement; the caller re-validates it fully
    (professional validator + entry path) before acceptance or rollback.
    """
    from ..residual3d import analyze_residual_space, match_cargo_to_envelopes

    residual = analyze_residual_space(
        [p.to_dict() for p in placements], container,
        height_limit_mm=float(container.internal_height_mm),
        envelope_search_mode="maximal_boxes")
    if not unplaced or not residual["candidate_envelopes"]:
        return []
    pkg_by_id = {str(p.cargo_id): p for p in packages}
    # Unplaced entries carry only cargo_id; the matcher needs real dimensions,
    # so join them to the full CargoPackage objects before matching.
    matchable = []
    seen_ids: set[str] = set()
    for entry in unplaced:
        cid = str(entry.get("cargo_id") or entry.get("package_id") or "")
        if cid in seen_ids or cid not in pkg_by_id:
            continue
        seen_ids.add(cid)
        matchable.append(pkg_by_id[cid])
    matched = match_cargo_to_envelopes(
        matchable, residual["candidate_envelopes"],
        [p.to_dict() for p in placements], container=container)
    moves: list[tuple] = []
    existing = {p.cargo_id for p in placements}
    for pair in matched["ordered_matches"][:max_candidates]:
        cid = pair["cargo_id"]
        if cid in existing:
            continue
        support = pair["support"]
        state = support["support_state"]
        if state not in ("FLOOR_SUPPORT", "CARGO_TOP_SUPPORT"):
            continue
        supporters = list(support["supports"])
        if state == "CARGO_TOP_SUPPORT" and len(supporters) != 1:
            continue
        pkg = pkg_by_id.get(cid)
        if pkg is None or not (pkg.length_mm and pkg.width_mm and pkg.height_mm):
            continue
        candidate = Placement(
            cargo_id=cid,
            x=float(pair["x_mm"]), y=float(pair["y_mm"]), z=float(pair["z_mm"]),
            length_mm=float(pair["length_mm"]), width_mm=float(pair["width_mm"]),
            height_mm=float(pair["height_mm"]),
            rotated=pair["orientation_code"] in ("WLH", "HLW", "HWL"),
            tier=0,
            mass_basis=(getattr(pkg, "gross_weight_basis", None) or "unlabelled"),
            gross_weight_kg=pkg.gross_weight_kg,
            planning_mass_kg=pkg.planning_mass_kg or pkg.gross_weight_kg,
            support_below=(supporters[0],) if supporters else (),
            warnings=["LOCAL_REARRANGE_REINSERT"],
        )
        moves.append((cid, pair["orientation_code"], state, candidate))
    return moves


def _candidate_moves(placements: list[Placement], container: ContainerProfile,
                     max_candidates: int, shuffle_variants: bool) -> list[tuple]:
    """Enumerate bounded, deterministic floor translations of whole subtrees."""
    children = _children_map(placements)
    steps = (200.0, -200.0, 400.0, -400.0)
    candidates: list[tuple] = []
    for p in sorted(placements, key=lambda q: (q.z, q.x, q.y, q.cargo_id)):
        if p.z > 1e-6:
            continue  # floor roots only; the whole subtree goes with it
        subtree = _subtree_closure(p.cargo_id, children)
        for dx in steps:
            for dy in steps:
                if len(candidates) >= max_candidates:
                    return candidates
                new = _apply_translation(placements, subtree, dx, dy)
                # Cheap in-bounds filter before the expensive validator.
                if any(q.x < -1e-6 or q.y < -1e-6
                       or q.x + q.length_mm > container.internal_length_mm + 1e-6
                       or q.y + q.width_mm > container.internal_width_mm + 1e-6
                       for q in new):
                    continue
                candidates.append((p.cargo_id, dx, dy, subtree, new))
    if shuffle_variants:
        # Deterministic reordering variant: reverse enumeration, no randomness.
        candidates.reverse()
    return candidates


def rearrange_locally(
    placements: list[Placement],
    packages: list[CargoPackage],
    unplaced: list[dict],
    container: ContainerProfile,
    constraints: dict,
    budget: RearrangeBudget | None = None,
    *,
    shuffle_variants: bool = False,
) -> dict[str, Any]:
    """Bounded beam search over whole-subtree translations; fully rollback-safe."""
    rb = budget or RearrangeBudget()
    baseline = _evaluate(placements, packages, unplaced, container, constraints)
    if baseline["hard_violations"]:
        return {
            "module_version": MODULE_VERSION,
            "status": "REJECTED_BASELINE",
            "reason": "基线本身存在硬性违规，拒绝在其上重排",
            "baseline": {k: v for k, v in baseline.items() if k != "placements"},
            "budget": rb.to_dict(),
        }

    baseline["_unplaced"] = list(unplaced)
    beam = [baseline]
    nodes = 0
    moves = 0
    tried = 0
    history: list[dict[str, Any]] = []
    best = baseline

    def commit(evaluated, new_unplaced, label):
        nonlocal moves, best
        moves += 1
        evaluated["_unplaced"] = new_unplaced
        history.append({"move": label, "result": "ACCEPTED",
                        "volume": evaluated["placed_volume_m3"]})
        beam.append(evaluated)
        if _metric_grade(evaluated) > _metric_grade(best):
            best = evaluated
        beam.sort(key=_grade, reverse=True)
        del beam[rb.beam_width:]

    while nodes < rb.max_nodes and moves < rb.max_moves:
        current = beam[0]
        generated = False

        # Move type A: reinsert an unplaced cargo (can raise volume/count).
        reinserts = _reinsert_moves(
            current["placements"], current["_unplaced"], packages, container,
            rb.max_candidates)
        for cid, orientation, support_state, candidate in reinserts:
            if (tried >= rb.max_candidates or moves >= rb.max_moves
                    or nodes >= rb.max_nodes):
                break
            tried += 1
            nodes += 1
            trial = current["placements"] + [candidate]
            new_unplaced = [u for u in current["_unplaced"]
                            if str(u.get("cargo_id") or u.get("package_id")) != str(cid)]
            evaluated = _evaluate(trial, packages, new_unplaced, container, constraints)
            if evaluated["hard_violations"]:
                history.append({"move": f"reinsert:{cid}", "result": "REJECTED_HARD",
                                "codes": sorted({v["code"] for v in evaluated["hard_violations"]})})
                continue
            if evaluated["entry_blocked"] > current["entry_blocked"]:
                history.append({"move": f"reinsert:{cid}", "result": "REJECTED_ENTRY"})
                continue
            if _metric_grade(evaluated) <= _metric_grade(current):
                continue
            commit(evaluated, new_unplaced,
                   f"reinsert:{cid}:{orientation}:{support_state}")
            generated = True
            break

        if generated:
            continue

        # Move type B: whole-subtree floor translation (cannot add cargo, but
        # can improve entry path / leave room for a later reinsert).
        for root_id, dx, dy, subtree, new_placements in _candidate_moves(
                current["placements"], container, rb.max_candidates, shuffle_variants):
            if (tried >= rb.max_candidates or moves >= rb.max_moves
                    or nodes >= rb.max_nodes):
                break
            tried += 1
            nodes += 1
            evaluated = _evaluate(new_placements, packages, current["_unplaced"],
                                  container, constraints)
            if evaluated["hard_violations"]:
                history.append({"move": f"translate:{root_id}:{dx}:{dy}",
                                "result": "REJECTED_HARD",
                                "codes": sorted({v["code"] for v in evaluated["hard_violations"]})})
                continue
            if evaluated["entry_blocked"] > current["entry_blocked"]:
                history.append({"move": f"translate:{root_id}:{dx}:{dy}",
                                "result": "REJECTED_ENTRY"})
                continue
            if _metric_grade(evaluated) <= _metric_grade(current):
                continue
            commit(evaluated, current["_unplaced"],
                   f"translate:{root_id}:{dx}:{dy}:subtree={len(subtree)}")
            generated = True
            break
        if not generated:
            break

    improved = _metric_grade(best) > _metric_grade(baseline)
    return {
        "module_version": MODULE_VERSION,
        "status": "IMPROVED" if improved else "NO_IMPROVEMENT",
        "experiment": True,
        "default_flow_changed": False,
        "entry_path_state": "SEE_GATE_2D_MODEL_LIMITS",
        "sea_stability_verified": False,
        "baseline": {k: v for k, v in baseline.items() if k != "placements"},
        "best": {k: v for k, v in best.items() if k != "placements"},
        "delta": {
            "placed_volume_m3": round(
                best["placed_volume_m3"] - baseline["placed_volume_m3"], 6),
            "placed_count": best["placed_count"] - baseline["placed_count"],
            "entry_blocked_change": best["entry_blocked"] - baseline["entry_blocked"],
        },
        "subtree_atomicity": "FULL_DESCENDANT_CLOSURE_MOVED_TOGETHER",
        "no_bottom_alone_move": True,
        "budget": rb.to_dict(),
        "observed": {"nodes": nodes, "moves": moves, "candidates_tried": tried},
        "history": history[:200],
        "unplaced_remaining": [
            {"cargo_id": u.get("cargo_id") or u.get("package_id"),
             "reason": u.get("reason")}
            for u in best["_unplaced"]],
        "best_placements": [p.to_dict() for p in best["placements"]],
        "notes": [
            "每个接受/拒绝都是新建 placement 列表；拒绝即丢弃，基线从未被就地修改。",
            "有后代的底层件只能带完整支撑子树整体移动，绝不单独移动。",
            "硬性违规与新增门径阻挡的候选一律回滚。",
            "无提升如实报 NO_IMPROVEMENT；不伪造优化成果。",
            "门径模型限制见 Gate 2D；海运稳定性与绑扎始终需人工确认。",
        ],
    }
