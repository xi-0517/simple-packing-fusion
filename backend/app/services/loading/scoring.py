"""Multi-container scoring driven by the customer profile's objectives.

The allocator used to compare candidate splits by volume alone.  Volume is a
poor proxy: a 20GP can be volume-full and payload-light, or floor-full and
volume-empty.  This module turns the profile's ``objectives`` list into numbers
so the allocator can choose between candidates and so the report can say *why* a
plan scored the way it did.

Nothing here mutates a plan; it only reads it.
"""

from __future__ import annotations

from .constraints import placement_field, stack_groups_from_placements

#: Objective name -> human readable label, for reports.
OBJECTIVE_LABELS = {
    "same_color_preference": "同色优先",
    "same_color_same_container": "同色同柜",
    "same_color_hard": "同色不可拆",
    "heavy_bottom": "重货在下",
    "maximize_loaded_packages": "装载件数最大",
    "minimize_color_splits": "颜色拆分最少",
    "minimize_cg_offset": "重心偏移最小",
    "balance_container_mass": "各柜重量均衡",
}

#: Objectives that make colour contiguity a decision, not just a report line.
COLOUR_OBJECTIVES = frozenset({
    "same_color_preference", "same_color_same_container",
    "same_color_hard", "minimize_color_splits",
})

#: Objectives that make per-container mass a decision.
MASS_OBJECTIVES = frozenset({
    "maximize_loaded_packages", "minimize_cg_offset", "balance_container_mass",
})

#: One loaded package outweighs every soft objective combined.
PACKAGE_WEIGHT = 10_000.0

#: Points an objective contributes when it is satisfied.  Hard-ish objectives
#: (no colour split, heavy below, nothing left behind) score higher than
#: preferences, so the number reads the way the customer's list is written.
OBJECTIVE_WEIGHTS = {
    "maximize_loaded_packages": 800.0,
    "same_color_hard": 150.0,
    "same_color_same_container": 120.0,
    "heavy_bottom": 120.0,
    "minimize_color_splits": 100.0,
    "same_color_preference": 60.0,
    "minimize_cg_offset": 40.0,
    "balance_container_mass": 40.0,
}


def _floor_area_m2(container: dict) -> float:
    return (float(container.get("internal_length_mm") or 0)
            * float(container.get("internal_width_mm") or 0)) / 1e6


def container_score(plan: dict) -> dict:
    """Physical and objective metrics for one container plan."""
    summary = plan.get("summary") or {}
    container = plan.get("container") or {}
    placements = list((plan.get("solve") or {}).get("placements") or [])
    floor = _floor_area_m2(container)
    bases = [p for p in placements if (placement_field(p, "tier", 0) or 0) == 0]
    used_floor = sum((placement_field(p, "length_mm", 0.0) or 0.0)
                     * (placement_field(p, "width_mm", 0.0) or 0.0)
                     for p in bases) / 1e6
    payload = float(container.get("payload_kg") or container.get("max_payload_kg") or 0)
    mass = float(summary.get("total_mass_kg") or 0)
    # Colour lives on the manifest, not on the placement, so read it there —
    # reading it off the placement silently reports "no colour split" for every
    # plan, which is a false pass rather than a measurement.
    colours = sorted({str(item.get("color_group")) for item in (plan.get("manifest") or [])
                      if item.get("color_group")})
    groups = stack_groups_from_placements(placements) if placements else []
    heavy_ok = True
    for group in groups:
        stacks = sorted(
            (p for p in placements
             if placement_field(p, "cargo_id") in group["members"]),
            key=lambda p: placement_field(p, "tier", 0) or 0)
        masses = [float(placement_field(m, "gross_weight_kg", 0.0) or 0.0)
                  for m in stacks]
        if any(masses[i] + 1e-6 < masses[i + 1] for i in range(len(masses) - 1)):
            heavy_ok = False
            break
    tiers = [placement_field(p, "tier", 0) or 0 for p in placements]
    inner_volume = ((float(container.get("internal_length_mm") or 0)
                     * float(container.get("internal_width_mm") or 0)
                     * float(container.get("internal_height_mm") or 0)) / 1e9)
    used_volume = float(summary.get("used_volume_m3") or 0.0)
    return {
        "container_label": plan.get("container_label"),
        "container_code": plan.get("container_code"),
        "status": plan.get("status"),
        "placed_count": int(summary.get("placed_count") or 0),
        "floor_area_m2": round(floor, 3),
        "floor_used_m2": round(used_floor, 3),
        "floor_utilization": round(used_floor / floor * 100, 2) if floor else 0.0,
        "cargo_volume_m3": used_volume,
        "volume_utilization": round(used_volume / inner_volume * 100, 2) if inner_volume else 0.0,
        "mass_kg": round(mass, 1),
        "payload_kg": payload,
        "payload_usage": round(mass / payload * 100, 2) if payload else 0.0,
        "max_height_mm": float(summary.get("max_loaded_height_mm") or 0),
        "stack_count": int(summary.get("stack_count") or 0),
        "layers": (max(tiers) + 1) if tiers else 0,
        "cg_offset_x_mm": (plan.get("weight_distribution") or {}).get("offset_x_from_mid_mm"),
        "cg_offset_y_mm": (plan.get("weight_distribution") or {}).get("offset_y_from_centre_mm"),
        "color_groups": colours,
        "heavy_bottom": heavy_ok,
        "unplaced_count": int(summary.get("unplaced_count") or 0),
    }


def bin_rank(objectives: list[str], *, preferred: bool, empty: bool,
             holds_colour: bool, fill_after: float, mass_after: float,
             index: int) -> tuple:
    """Ranking key for one candidate container; smaller is better.

    The allocator used to be pure first-fit (always try C1, C2, C3 in order),
    which made the profile's objectives decorative.  The key is ordered by what
    the customer actually asked for:

    1. the customer's own colour -> container map, when the profile has one;
    2. colour contiguity — a box already holding this colour beats an empty one
       (this is what keeps a colour inside one container instead of splitting
       it), and empty beats a box with a different colour;
    3. the fullest box that still fits, so containers are closed instead of
       every box being left half-empty;
    4. the lightest box, so mass does not pile up in one 20GP while another runs
       empty — only when the profile asks for load/cg objectives;
    5. the container index, so the result is deterministic.

    Tiers 2 and 4 are inactive unless the profile declares the matching
    objective, so a customer with no colour preference still gets plain
    volume-driven packing.
    """
    active = {str(o).lower() for o in objectives}
    colour_tier = 0
    if active & COLOUR_OBJECTIVES:
        colour_tier = 0 if (holds_colour and not empty) else (1 if empty else 2)
    mass_tier = float(mass_after) if (active & MASS_OBJECTIVES) else 0.0
    return (
        0 if preferred else 1,
        colour_tier,
        -round(float(fill_after), 6),
        mass_tier,
        int(index),
    )


def score_multi_container(result: dict, profile: dict | None = None) -> dict:
    """Aggregate score + per-objective satisfaction for a multi-container plan."""
    profile = profile or {}
    objectives = [str(o).lower() for o in (profile.get("objectives") or [])]
    containers = result.get("containers") or []
    per_container = [container_score(plan) for plan in containers]
    packages = int(result.get("package_count") or 0)
    placed = int(result.get("placed_count") or 0)

    colours: dict[str, list[str]] = {}
    for metrics in per_container:
        for colour in metrics["color_groups"]:
            colours.setdefault(colour, []).append(str(metrics["container_label"]))
    split_colours = {c: labels for c, labels in colours.items() if len(labels) > 1}

    masses = [c["mass_kg"] for c in per_container]
    mean_mass = sum(masses) / len(masses) if masses else 0.0
    spread = (max(masses) - min(masses)) if masses else 0.0

    checks: dict[str, dict] = {}

    def record(name: str, satisfied: bool, detail: str):
        checks[name] = {"satisfied": bool(satisfied), "detail": detail,
                        "label": OBJECTIVE_LABELS.get(name, name),
                        "weight": OBJECTIVE_WEIGHTS.get(name, 50.0)}

    if "maximize_loaded_packages" in objectives:
        record("maximize_loaded_packages", packages > 0 and placed == packages,
               f"{placed}/{packages} 件")
    if "same_color_same_container" in objectives or "same_color_hard" in objectives:
        name = ("same_color_hard" if "same_color_hard" in objectives
                else "same_color_same_container")
        record(name, not split_colours,
               "无跨柜颜色" if not split_colours else
               "；".join(f"{c} 分布在 {','.join(v)}" for c, v in split_colours.items()))
    if "same_color_preference" in objectives:
        record("same_color_preference", not split_colours,
               f"{len(colours)} 个颜色分组，拆分 {len(split_colours)} 个")
    if "minimize_color_splits" in objectives:
        record("minimize_color_splits", not split_colours,
               f"拆分颜色数 {len(split_colours)}")
    if "heavy_bottom" in objectives:
        ok = all(c["heavy_bottom"] for c in per_container)
        record("heavy_bottom", ok, "全部货垛逐层减重" if ok else "存在上重下轻的货垛")
    if "minimize_cg_offset" in objectives:
        offsets = [abs(c["cg_offset_x_mm"] or 0.0) for c in per_container]
        worst = max(offsets) if offsets else 0.0
        record("minimize_cg_offset", worst <= 600,
               f"最大纵向重心偏移 {worst:.0f}mm")
    if "balance_container_mass" in objectives:
        balance = 1.0 - (spread / mean_mass if mean_mass else 0.0)
        record("balance_container_mass", spread <= (mean_mass * 0.25 if mean_mass else 0.0),
               f"各柜重量极差 {spread:.0f}kg，均值 {mean_mass:.0f}kg")

    # One scalar for comparing candidate allocations.  A loaded package is worth
    # PACKAGE_WEIGHT, which is larger than the sum of every objective weight, so
    # no soft objective can ever pay for dropping cargo.
    mass_balance = 1.0 - (spread / mean_mass if mean_mass else 0.0)
    floor_avg = (sum(c["floor_utilization"] for c in per_container) / len(per_container)
                 if per_container else 0.0)
    objective_points = sum(c["weight"] for c in checks.values() if c["satisfied"])
    score = (
        placed * PACKAGE_WEIGHT
        + objective_points
        + floor_avg
        + mass_balance * 10.0
    )
    return {
        "score": round(score, 3),
        "score_parts": {
            "placed_packages": placed * PACKAGE_WEIGHT,
            "objectives": round(objective_points, 3),
            "floor_utilization": round(floor_avg, 3),
            "mass_balance": round(mass_balance * 10.0, 3),
        },
        "placed_count": placed,
        "package_count": packages,
        "container_count": len(containers),
        "objectives": checks,
        "colour_splits": split_colours,
        "mass_spread_kg": round(spread, 1),
        "mass_mean_kg": round(mean_mass, 1),
        "floor_utilization_avg": round(floor_avg, 2),
        "containers": per_container,
    }
