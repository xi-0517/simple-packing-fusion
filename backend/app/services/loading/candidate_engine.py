"""Gate 2C-B: unified professional candidate generation + graded comparison.

HONEST SCOPE -- additive, per-container, experimental; no default changed.

This module does NOT replace ``plan_service`` or ``plan_multi_container``.  It
offers a single comparison harness for THREE independent candidate sets on ONE
container:

  1. ``base``      -- existing ``solve_floor`` result.
  2. ``layered``   -- existing ``solve_layers`` via LayerBasedStrategy (2C-A).
  3. ``residual``  -- the BASE result plus bounded Residual3D proposals, each
                      re-verified with the EXISTING professional
                      ``validator.validate`` before acceptance.

Every candidate is judged by the SAME professional validator with the SAME
customer constraints.  Graded (lexicographic) comparison, never a blended
score:

  1) no hard safety violation (a strict gate, not a tradeable term);
  2) placed volume (higher better);
  3) placed count (higher better);
  4) weight balance when the customer configured thresholds;
  5) determinism tiebreak on a canonical coordinate string.

Red lines held here:
* Professional rules only -- max_top_load_kg / max_stack_layers / customer
  compatibility / declared height / G.W.  NO 25 kg rule is ever imported.
* Every container is computed independently; the caller supplies the container.
  This module cannot and does not add a container or change a specified count.
* Residual proposals never fabricate a shared bridge: single real supporter or
  floor only; support_below length <= 1.
* ENTRY PATH IS NOT VERIFIED.  A residual candidate is explicitly
  CONDITIONAL_ENTRY_UNVERIFIED and is never claimed as executable.
* Inputs are never mutated; a rejected proposal is rolled back.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from typing import Any

from .container_specs import ContainerProfile
from .layer_based_strategy import (
    LayerStrategyConfig,
    _constraints,
    _FILL_OUTCOME_CODES,
    run_layer_based_strategy,
)
from .manifest import CargoPackage, expand_packages
from .n_layer import LayerConfig, solve_layers
from .solver import Placement, solve_floor
from .validator import validate

MODULE_VERSION = "2C-B.0"


@dataclass(frozen=True)
class CandidateBudget:
    """Deterministic limits for the residual proposal loop."""

    max_rounds: int = 4
    max_added: int = 100
    max_pairs_per_round: int = 1_000
    max_candidates_tried: int = 2_000

    def to_dict(self) -> dict[str, int]:
        return {"max_rounds": self.max_rounds, "max_added": self.max_added,
                "max_pairs_per_round": self.max_pairs_per_round,
                "max_candidates_tried": self.max_candidates_tried}


def _hard(validation: Any) -> list[dict]:
    """Genuine safety findings only; an unplaced carton is a fill outcome."""
    return [
        f.to_dict() for f in validation.findings
        if getattr(f, "severity", "") == "error"
        and getattr(f, "code", "") not in _FILL_OUTCOME_CODES
    ]


def _balance_ok(balance: dict, container: ContainerProfile) -> bool:
    """Configured CG thresholds only; unconfigured means 'not assessed'.

    Mirrors validator.py's own optional CG checks.  No threshold configured ->
    False (there is no evidence of balance), never an assumed pass.
    """
    if balance.get("cg_x_mm") is None:
        return False
    x_limit = container.max_cg_offset_x_mm
    y_limit = container.max_cg_offset_y_mm
    if x_limit is None and y_limit is None:
        return False
    if x_limit is not None and abs(balance.get("offset_x_from_mid_mm") or 0) > float(x_limit):
        return False
    if y_limit is not None and abs(balance.get("offset_y_from_centre_mm") or 0) > float(y_limit):
        return False
    return True


def _evaluate(packages: list[CargoPackage], placements: list[Placement],
              unplaced: list[dict], container: ContainerProfile,
              constraints: dict, strategy: str,
              stack_trial: bool = True) -> dict[str, Any]:
    validation = validate(packages, placements, unplaced, container,
                          constraints=constraints, stack_trial=stack_trial)
    volume = round(sum(
        p.length_mm * p.width_mm * p.height_mm / 1e9 for p in placements), 6)
    floor = float(container.internal_length_mm) * float(container.internal_width_mm)
    cvol = (float(container.internal_length_mm) * float(container.internal_width_mm)
            * float(container.internal_height_mm) / 1e9)
    balance = validation.balance or {}
    return {
        "strategy": strategy,
        "placed_count": len(placements),
        "unplaced_count": len(unplaced),
        "placed_volume_m3": volume,
        "floor_utilization": round(
            sum(p.length_mm * p.width_mm for p in placements if p.z <= 1e-6)
            / floor, 4) if floor else 0.0,
        "volume_utilization": round(volume / cvol, 4) if cvol else 0.0,
        "max_tier": max((p.tier for p in placements), default=0),
        "validation_status": validation.status,
        "hard_violations": _hard(validation),
        "balance": balance,
        "balanced": _balance_ok(balance, container),
        "_placements": placements,
        "_unplaced": unplaced,
    }


def _public(metrics: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in metrics.items() if not k.startswith("_")}


def _canonical_coords(placements: list[Placement]) -> str:
    rows = sorted(
        (p.cargo_id, round(p.x, 3), round(p.y, 3), round(p.z, 3),
         p.orientation_code if hasattr(p, "orientation_code") else "")
        for p in placements)
    return json.dumps(rows, ensure_ascii=False, sort_keys=True)


def _residual_proposals(
    packages: list[CargoPackage], container: ContainerProfile,
    constraints: dict, base: dict[str, Any],
    budget: CandidateBudget,
) -> tuple[list[Placement], list[dict], list[dict]]:
    """Bounded Residual3D proposals, each accepted ONLY after the pro validator."""
    from ..residual3d import analyze_residual_space, match_cargo_to_envelopes

    current = [copy.deepcopy(p) for p in base["_placements"]]
    accepted: list[dict] = []
    rejections: list[dict] = []
    by_id = {p.cargo_id: p for p in current}
    pkg_by_id = {p.cargo_id: p for p in packages}

    remaining_ids: list[str] = []
    seen: set[str] = set()
    for u in base["_unplaced"]:
        cid = str(u.get("cargo_id") or u.get("package_id"))
        if cid in seen or cid not in pkg_by_id:
            continue
        seen.add(cid)
        remaining_ids.append(cid)

    tried = 0
    for round_index in range(1, budget.max_rounds + 1):
        if len(accepted) >= budget.max_added or not remaining_ids:
            break
        residual = analyze_residual_space(
            [p.to_dict() for p in current], container,
            height_limit_mm=float(container.internal_height_mm),
            envelope_search_mode="maximal_boxes",
        )
        matched = match_cargo_to_envelopes(
            [pkg_by_id[cid] for cid in remaining_ids],
            residual["candidate_envelopes"],
            [p.to_dict() for p in current], container=container,
        )
        added_ids: set[str] = set()
        for pair in matched["ordered_matches"][: budget.max_pairs_per_round]:
            if tried >= budget.max_candidates_tried or len(accepted) >= budget.max_added:
                break
            tried += 1
            cid = str(pair["cargo_id"])
            if cid in by_id or cid in added_ids:
                continue
            support = pair["support"]
            state = support["support_state"]
            if state not in ("FLOOR_SUPPORT", "CARGO_TOP_SUPPORT"):
                rejections.append({"cargo_id": cid, "code": "NO_SINGLE_REAL_SUPPORT"})
                continue
            supporters = list(support["supports"])
            if state == "CARGO_TOP_SUPPORT" and len(supporters) != 1:
                rejections.append({"cargo_id": cid, "code": "NO_SINGLE_REAL_SUPPORT"})
                continue
            pkg = pkg_by_id[cid]
            dims = (pkg.length_mm, pkg.width_mm, pkg.height_mm)
            if not all(dims) or min(dims) <= 0:
                rejections.append({"cargo_id": cid, "code": "MISSING_DIMENSION"})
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
                warnings=["RESIDUAL3D_ENTRY_PATH_UNVERIFIED"],
            )
            if supporters:
                parent = by_id.get(supporters[0])
                if parent is None:
                    rejections.append({"cargo_id": cid, "code": "SUPPORT_MISSING"})
                    continue
                candidate.tier = parent.tier + 1

            trial = current + [candidate]
            remaining_trial = [u for u in base["_unplaced"]
                               if str(u.get("cargo_id") or u.get("package_id")) not in added_ids
                               and str(u.get("cargo_id") or u.get("package_id")) != cid]
            trial_eval = validate(packages, trial, remaining_trial, container,
                                  constraints=constraints, stack_trial=True)
            new_hard = _hard(trial_eval)
            baseline_hard = base["hard_violations"]
            if len(new_hard) > len(baseline_hard):
                rejections.append({
                    "cargo_id": cid, "code": "PRO_VALIDATOR_REJECTED",
                    "findings": [f["code"] for f in new_hard[:5]]})
                continue
            # Accepted: commit into the working layout.
            current.append(candidate)
            by_id[candidate.cargo_id] = candidate
            added_ids.add(cid)
            accepted.append({
                "cargo_id": cid, "envelope_id": pair["envelope_id"],
                "orientation_code": pair["orientation_code"],
                "support_state": state, "round": round_index,
            })
        remaining_ids = [cid for cid in remaining_ids if cid not in added_ids]
    return current, accepted, rejections


def generate_candidates(
    packages: list[CargoPackage],
    container: ContainerProfile,
    layer_config: LayerStrategyConfig | None = None,
    residual_budget: CandidateBudget | None = None,
) -> dict[str, Any]:
    """Generate the three independent candidate sets for ONE container."""
    cfg = layer_config or LayerStrategyConfig()
    rb = residual_budget or CandidateBudget()
    physical = expand_packages(packages)
    constraints = _constraints(cfg, container)

    # 1) baseline
    base_solve = solve_floor(physical, container, allow_stacking=True)
    base = _evaluate(physical, base_solve.placements, base_solve.unplaced,
                     container, constraints, "base")

    # 2) layered (existing solver, new adapter)
    layer_cfg = cfg.to_layer_config(container)
    layer_solve = solve_layers(physical, container, layer_cfg)
    layered = _evaluate(physical, layer_solve.placements, layer_solve.unplaced,
                        container, constraints, "layered")

    # 3) residual proposals on top of the baseline
    res_placements, accepted, rejections = _residual_proposals(
        physical, container, constraints, base, rb)
    res_unplaced = [
        u for u in base["_unplaced"]
        if str(u.get("cargo_id") or u.get("package_id"))
        not in {a["cargo_id"] for a in accepted}
    ]
    residual = _evaluate(physical, res_placements, res_unplaced,
                         container, constraints, "residual")
    residual["entry_path_state"] = "ENTRY_PATH_UNVERIFIED"
    residual["status_note"] = "CONDITIONAL_ENTRY_UNVERIFIED"
    residual["accepted_proposals"] = accepted
    residual["rejections"] = rejections[:200]
    residual["budget"] = rb.to_dict()

    candidates = [base, layered, residual]
    return {
        "module_version": MODULE_VERSION,
        "status": "GENERATED",
        "scope": "ONE_CONTAINER_EXPERIMENTAL",
        "does_not_add_containers": True,
        "rules": "PROFESSIONAL_ONLY_NO_25KG",
        "all_validated_by": "loading.validator.validate",
        "candidates": candidates,
        "_constraints": constraints,
    }


def compare_candidates(generated: dict[str, Any]) -> dict[str, Any]:
    """Graded comparison with a hard safety gate; never a blended score."""
    rows = []
    for metrics in generated["candidates"]:
        m = _public(metrics)
        m["_coords"] = _canonical_coords(metrics["_placements"])
        rows.append((metrics, m))

    eligible = [(metrics, m) for metrics, m in rows if not metrics["hard_violations"]]

    # All eligible rows have zero hard violations (filtered above).  Sort
    # ascending by NEGATED higher-is-better metrics, with the canonical coord
    # string as a plain ascending string for a fully deterministic tiebreak.
    def grade(item):
        metrics, m = item
        return (
            -metrics["placed_volume_m3"],
            -metrics["placed_count"],
            -int(metrics["balanced"]),
            m["_coords"],
        )

    ranked = sorted(eligible, key=grade) if eligible else []
    rejected = [metrics["strategy"] for metrics, _ in rows
                if metrics["hard_violations"]]
    winner = ranked[0][1]["strategy"] if ranked else None

    comparison = {
        "module_version": MODULE_VERSION,
        "status": "COMPARED",
        "grading": [
            "硬性安全违规为零（硬门槛，不可折算）",
            "已装货物总体积（高者优先）",
            "已装件数（多者优先）",
            "重量分布（配置了阈值时）",
            "坐标确定性序列（最终稳定排序）",
        ],
        "blended_score_used": False,
        "candidates": [
            {k: v for k, v in m.items() if k != "_coords"} for _, m in rows],
        "ranked_strategies": [m["strategy"] for _, m in ranked],
        "rejected_by_hard_rules": rejected,
        "winner_strategy": winner,
        "winner_is_executable": False,
        "winner_note": (
            "胜出只代表比较顺序，不代表可执行：门径路径、海运稳定性与绑扎仍需验证。"
            if winner else "无候选通过硬性安全门槛，不得采用任何方案。"),
    }
    return comparison


def plan_with_candidates(
    packages: list[CargoPackage],
    container: ContainerProfile,
    layer_config: LayerStrategyConfig | None = None,
    residual_budget: CandidateBudget | None = None,
) -> dict[str, Any]:
    """One call: generate + grade.  Baseline/default planning is untouched."""
    generated = generate_candidates(packages, container, layer_config, residual_budget)
    comparison = compare_candidates(generated)
    return {
        "module_version": MODULE_VERSION,
        "experiment": True,
        "default_flow_changed": False,
        "container_independent": True,
        "specified_container_count_honoured": True,
        "generated": {
            k: ([_public(c) for c in v] if k == "candidates" else v)
            for k, v in generated.items() if k != "_constraints"
        },
        "comparison": comparison,
        "placements_by_strategy": {
            c["strategy"]: [p.to_dict() for p in c["_placements"]]
            for c in generated["candidates"]
        },
    }
