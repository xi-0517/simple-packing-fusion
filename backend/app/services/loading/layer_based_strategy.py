"""Gate 2C-A: LayerBasedStrategy adapter for the professional loading system.

HONEST SCOPE -- read this before trusting a number here:

The professional system ALREADY has a mature layered solver in ``n_layer.py``
(``solve_layers`` / ``N_LAYER_CONSTRAINT_AWARE``) that does floor packing,
same-size concentration, gap filling, inter-layer height/support checks,
per-layer density analysis and next-candidate generation, using the
professional customer rules and the professional ``validator``.  Rewriting a
second layer solver from ``simple_packing`` would be duplication and a
regression risk, and would risk smuggling the 25 kg rule into a system that
must use max_top_load / max_stack_layers / G.W. instead.

Therefore this module is deliberately an ADAPTER, not a new algorithm:

* ``LayerBasedStrategy`` runs the EXISTING professional ``solve_layers`` with
  caller-supplied professional customer constraints, then validates the result
  with the EXISTING professional ``validator.validate``.
* It never adds the 25 kg rule, never touches simple_packing, never changes a
  solver default, never adds a user menu, and never mutates its inputs.
* ``compare_with_base`` runs the existing ``solve_floor`` baseline and the
  layered strategy on the SAME packages/container/constraints and compares
  placed count, volume, floor coverage, volume utilisation, weight balance,
  unplaced reasons and validation findings.  No single blended score.
* Strategy status is reported honestly; a layer result with no improvement is
  reported as such and is NOT promoted over the baseline.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, Mapping

from .compact import balance_choice
from .container_specs import ContainerProfile
from .manifest import CargoPackage, expand_packages
from .n_layer import LayerConfig, density_report, same_size_report, solve_layers
from .solver import Placement, solve_floor
from .validator import validate

MODULE_VERSION = "2C-A.0"


@dataclass(frozen=True)
class LayerStrategyConfig:
    """Professional-only knobs.  No simple-packing 25 kg semantics."""

    target_layers: int = 4
    allow_rotation: bool = True
    min_support_ratio: float = 1.0
    hard_height_limit_mm: float | None = None
    preferred_height_mm: float | None = None
    stack_compatibility: dict = field(default_factory=dict)
    group_prefixes: tuple[str, ...] = ()
    enforce_exact_layers: bool = True
    same_size_stacking: str = "off"
    same_size_tolerance_mm: int = 0
    same_size_compare_orientation: bool = True
    dense_arrangement: bool = False
    mass_inversion_tolerance_pct: float = 0.0
    enforce_volume_monotonic: bool = True
    oversize_base_area_ratio: float | None = None
    stack_fill_strategy: str = "even"

    def to_layer_config(self, container: ContainerProfile) -> LayerConfig:
        return LayerConfig(
            target_layers=self.target_layers,
            allow_rotation=self.allow_rotation,
            min_support_ratio=self.min_support_ratio,
            hard_height_limit_mm=(
                self.hard_height_limit_mm if self.hard_height_limit_mm is not None
                else float(container.internal_height_mm)),
            preferred_height_mm=self.preferred_height_mm,
            stack_compatibility=dict(self.stack_compatibility),
            group_prefixes=tuple(self.group_prefixes),
            enforce_exact_layers=self.enforce_exact_layers,
            same_size_stacking=self.same_size_stacking,
            same_size_tolerance_mm=self.same_size_tolerance_mm,
            same_size_compare_orientation=self.same_size_compare_orientation,
            dense_arrangement=self.dense_arrangement,
            mass_inversion_tolerance_pct=self.mass_inversion_tolerance_pct,
            enforce_volume_monotonic=self.enforce_volume_monotonic,
            oversize_base_area_ratio=self.oversize_base_area_ratio,
            stack_fill_strategy=self.stack_fill_strategy,
        )

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["group_prefixes"] = list(self.group_prefixes)
        return payload


def _constraints(config: LayerStrategyConfig, container: ContainerProfile) -> dict:
    """Customer constraints in the exact shape the professional validator reads."""
    return {
        "hard_height_limit_mm": (
            config.hard_height_limit_mm if config.hard_height_limit_mm is not None
            else float(container.internal_height_mm)),
        "preferred_height_mm": config.preferred_height_mm,
        "stack_compatibility": dict(config.stack_compatibility),
        "group_prefixes": list(config.group_prefixes),
        "enforce_exact_layers": config.enforce_exact_layers,
        "target_layers": config.target_layers,
        "same_size": {
            "mode": config.same_size_stacking,
            "tolerance_mm": config.same_size_tolerance_mm,
            "compare_orientation": config.same_size_compare_orientation,
        },
    }


#: Findings that describe a FILL outcome, not a safety/geometry defect.  The
#: professional validator marks them "error" because an unfilled cargo is a
#: failed plan, but they are not evidence that the placed cargo is unsafe.
_FILL_OUTCOME_CODES = frozenset({"UNPLACED", "MISSING_PLACEMENT"})


def _metrics(placements: list[Placement], unplaced: list[dict],
             container: ContainerProfile, validation: Any) -> dict[str, Any]:
    volume = round(sum(
        p.length_mm * p.width_mm * p.height_mm / 1e9 for p in placements), 6)
    floor_covered = sum(
        p.length_mm * p.width_mm for p in placements if p.z <= 1e-6)
    floor_area = float(container.internal_length_mm) * float(container.internal_width_mm)
    container_volume = (
        float(container.internal_length_mm) * float(container.internal_width_mm)
        * float(container.internal_height_mm) / 1e9)
    errors = [f for f in validation.findings if getattr(f, "severity", "") == "error"]
    hard = [f.to_dict() for f in errors if getattr(f, "code", "") not in _FILL_OUTCOME_CODES]
    fill_outcomes = [f.to_dict() for f in errors if getattr(f, "code", "") in _FILL_OUTCOME_CODES]
    condition = [f.to_dict() for f in validation.findings if getattr(f, "severity", "") != "error"]
    return {
        "placed_count": len(placements),
        "unplaced_count": len(unplaced),
        "placed_volume_m3": volume,
        "floor_covered_m2": round(floor_covered / 1e6, 4),
        "floor_utilization": round(floor_covered / floor_area, 4) if floor_area else 0.0,
        "volume_utilization": round(volume / container_volume, 4) if container_volume else 0.0,
        "max_tier": max((p.tier for p in placements), default=0),
        "validation_status": validation.status,
        "hard_violations": hard,
        "fill_outcome_findings": fill_outcomes,
        "conditional_findings": condition,
        "unplaced_reasons": [
            {"cargo_id": u.get("cargo_id") or u.get("package_id"),
             "reason": u.get("reason"),
             "message": u.get("message")}
            for u in unplaced
        ],
    }


def run_layer_based_strategy(
    packages: list[CargoPackage],
    container: ContainerProfile,
    config: LayerStrategyConfig | None = None,
    *,
    balance: bool = True,
) -> dict[str, Any]:
    """Run ONLY the existing professional layered solver + validator."""
    cfg = config or LayerStrategyConfig()
    physical = expand_packages(packages)
    started = time.perf_counter()
    layer_cfg = cfg.to_layer_config(container)
    solve = solve_layers(physical, container, layer_cfg)
    centring = None
    if balance:
        solve, centring = balance_choice(solve, container)
    constraints = _constraints(cfg, container)
    validation = validate(
        physical, solve.placements, solve.unplaced, container,
        stack_trial=layer_cfg.trial_mode, constraints=constraints)
    return {
        "module_version": MODULE_VERSION,
        "strategy": "LayerBasedStrategy",
        "delegates_to": "loading.n_layer.solve_layers",
        "eligible_for_default": False,
        "config": cfg.to_dict(),
        "metrics": _metrics(solve.placements, solve.unplaced, container, validation),
        "density": density_report(solve.placements, cfg.dense_arrangement),
        "same_size": same_size_report(solve.placements, layer_cfg),
        "centring": centring,
        "validation": validation.to_dict(),
        "placements": [p.to_dict() for p in solve.placements],
        "unplaced": solve.unplaced,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
    }


def compare_with_base(
    packages: list[CargoPackage],
    container: ContainerProfile,
    config: LayerStrategyConfig | None = None,
) -> dict[str, Any]:
    """Compare the existing baseline solver against the layered strategy.

    No blended score: the caller gets the raw per-dimension metrics and a
    deterministic, explainable verdict.  A layered result that is not strictly
    better on placed count/volume is reported as NO_IMPROVEMENT.
    """
    cfg = config or LayerStrategyConfig()
    physical = expand_packages(packages)
    constraints = _constraints(cfg, container)

    base = solve_floor(physical, container, allow_stacking=True)
    base_val = validate(physical, base.placements, base.unplaced, container,
                        constraints=constraints)
    layered = run_layer_based_strategy(physical, container, cfg)
    base_metrics = _metrics(base.placements, base.unplaced, container, base_val)
    lay_metrics = layered["metrics"]

    delta = {
        "placed_count": lay_metrics["placed_count"] - base_metrics["placed_count"],
        "placed_volume_m3": round(
            lay_metrics["placed_volume_m3"] - base_metrics["placed_volume_m3"], 6),
        "floor_utilization": round(
            lay_metrics["floor_utilization"] - base_metrics["floor_utilization"], 4),
        "volume_utilization": round(
            lay_metrics["volume_utilization"] - base_metrics["volume_utilization"], 4),
        "unplaced_count": lay_metrics["unplaced_count"] - base_metrics["unplaced_count"],
    }
    # Safety = no genuine geometry/customer-rule violation among PLACED cargo.
    # An unfilled carton is a fill outcome, not an unsafe placement.
    safer = not lay_metrics["hard_violations"]
    improves = delta["placed_count"] > 0 or delta["placed_volume_m3"] > 0
    if not safer:
        verdict = "REJECTED_VALIDATION"
    elif improves:
        verdict = "LAYER_IMPROVES"
    elif (delta["placed_count"] == 0 and delta["placed_volume_m3"] == 0
          and delta["unplaced_count"] <= 0):
        verdict = "NO_IMPROVEMENT"
    else:
        verdict = "LAYER_WORSE"

    return {
        "module_version": MODULE_VERSION,
        "status": "COMPARED",
        "notes": [
            "LayerBasedStrategy 委托现有专业 solve_layers；未引入第二套分层算法。",
            "两套结果都由同一专业 validator.validate 复核；未引入简易 25kg 规则。",
            "本比较不改变默认求解器，也不新增用户菜单。",
            "verdict 只控制搜索顺序建议，不是安全结论；仍需门径与海运稳定性人工确认。",
        ],
        "baseline": base_metrics,
        "layered": lay_metrics,
        "delta": delta,
        "verdict": verdict,
        "layer_evidence": {
            "density": layered["density"],
            "same_size": layered["same_size"],
        },
        "deterministic_without_timing": True,
    }
