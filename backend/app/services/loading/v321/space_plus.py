"""V3.2.1 Phase 5 — residual-space analysis enhancement.

Reuses V3.2.0 EMS / partition / merge / dedup / six-orientation assets via
``v32.space.analyze_space``.  Adds only the missing *structural* indicators.
All results are geometric detection, never a loadability or safety claim.
"""

from __future__ import annotations

import statistics
from typing import Any, Iterable

from ..manifest import CargoPackage
from ..solver import Placement
from ..v32 import space as base_space


def _dims(box: dict[str, Any]) -> tuple[float, float, float, float, float, float]:
    return (float(box.get("x_mm") or 0), float(box.get("y_mm") or 0),
            float(box.get("z_mm") or 0), float(box.get("length_mm") or 0),
            float(box.get("width_mm") or 0), float(box.get("height_mm") or 0))


def _orientations(p: CargoPackage) -> list[tuple[float, float, float]]:
    l, w, h = (p.length_mm or 0), (p.width_mm or 0), (p.height_mm or 0)
    out = [(l, w, h)]
    if p.can_rotate_90:
        out.append((w, l, h))
        out.extend([(l, h, w), (h, l, w), (w, h, l), (h, w, l)])
    seen: set[tuple[float, float, float]] = set()
    unique: list[tuple[float, float, float]] = []
    for o in out:
        if o not in seen:
            seen.add(o)
            unique.append(o)
    return unique


def analyze_space_plus(
    placements: list[Placement],
    profile: Any,
    *,
    cargo_for_fit: Iterable[CargoPackage] = (),
    require_900_square: bool = True,
    floor_probe_side_mm: float = 900.0,
) -> dict[str, Any]:
    """Return V3.2 base analysis plus enhanced structural indicators."""
    base = base_space.analyze_space(placements, profile,
                                    require_900_square=require_900_square)
    analysis = base["analysis"]
    partitions = analysis.get("partitions") or []
    metrics = analysis.get("metrics") or {}

    floor_parts = [p for p in partitions if abs(_dims(p)[2]) < 1.0 and _dims(p)[5] > 0]
    max_floor = max((_dims(p)[3] * _dims(p)[4] / 1e6 for p in floor_parts), default=0.0)
    largest = analysis.get("largest_partition") or {}
    frag3d = base.get("fragmentation_3d") or {}

    fit: list[dict[str, Any]] = []
    for cargo in cargo_for_fit:
        slots: list[dict[str, Any]] = []
        for part in partitions:
            x, y, z, L, Wd, H = _dims(part)
            for ol, ow, oh in _orientations(cargo):
                if ol <= L and ow <= Wd and oh <= H:
                    slots.append({"partition_id": part.get("partition_id"),
                                  "x_mm": x, "y_mm": y, "z_mm": z,
                                  "dims_mm": [ol, ow, oh]})
                    break
        fit.append({"cargo_id": cargo.cargo_id, "candidate_partitions": len(slots),
                    "first": slots[0] if slots else None,
                    "loadability_claim": False})

    enhanced = {
        "module_version": "V3.2.1-SHADOW",
        "base": base,
        "max_continuous_empty_box_m3": metrics.get("largest_continuous_empty_box_m3"),
        "max_continuous_empty_box_dims_mm": (
            [largest.get("length_mm"), largest.get("width_mm"), largest.get("height_mm")]
            if largest else None),
        "max_usable_floor_area_m2": round(max_floor, 4),
        "fragment_count": {
            "partitions": len(partitions),
            "components_3d": frag3d.get("components"),
            "fragmentation_index": frag3d.get("fragmentation_index"),
        },
        "floor_probe": base_space._probe_square(placements, profile, floor_probe_side_mm),
        "cargo_fit_candidates": fit,
        "merge_potential": _merge_potential(partitions),
        "caveat": (
            "分区/空腔/候选面只是几何检测；可装载性必须由独立 Validator 与"
            "门径检查复验。剩余总体积不代表剩余空间价值。"
        ),
    }
    return enhanced


def _merge_potential(partitions: list[dict[str, Any]]) -> dict[str, Any]:
    """Count axis-aligned adjacent empty partitions shareable as one box."""
    pairs: list[dict[str, Any]] = []
    for i, a in enumerate(partitions):
        ax, ay, az, al, aw, ah = _dims(a)
        for b in partitions[i + 1:]:
            bx, by, bz, bl, bw, bh = _dims(b)
            if abs(ay - by) < 1e-6 and abs(az - bz) < 1e-6 and abs(aw - bw) < 1e-6 \
                    and abs(ah - bh) < 1e-6 and abs(ax + al - bx) < 1e-6:
                axis = "x"
            elif abs(ax - bx) < 1e-6 and abs(az - bz) < 1e-6 and abs(al - bl) < 1e-6 \
                    and abs(ah - bh) < 1e-6 and abs(ay + aw - by) < 1e-6:
                axis = "y"
            elif abs(ax - bx) < 1e-6 and abs(ay - by) < 1e-6 and abs(al - bl) < 1e-6 \
                    and abs(aw - bw) < 1e-6 and abs(az + ah - bz) < 1e-6:
                axis = "z"
            else:
                continue
            pairs.append({"a": a.get("partition_id"), "b": b.get("partition_id"),
                          "axis": axis})
    return {"mergeable_pairs": len(pairs), "pairs": pairs[:20],
            "method": "FACE_ADJACENT_EQUAL_CROSS_SECTION"}


def cross_container_summary(reports: list[dict[str, Any]]) -> dict[str, Any]:
    """Structural differences across containers — never averaged into a score."""
    if not reports:
        return {"container_count": 0, "structure_diff": {}}
    fields = ("max_continuous_empty_box_m3", "max_usable_floor_area_m2")
    out: dict[str, Any] = {"container_count": len(reports), "per_container": []}
    for r in reports:
        out["per_container"].append({
            "label": r.get("label"),
            "max_continuous_empty_box_m3": r.get("max_continuous_empty_box_m3"),
            "max_usable_floor_area_m2": r.get("max_usable_floor_area_m2"),
            "fragments": r.get("fragment_count"),
        })
    for field in fields:
        vals = [r.get(field) for r in reports if r.get(field) is not None]
        out.setdefault("structure_diff", {})[field] = {
            "min": round(min(vals), 4) if vals else None,
            "max": round(max(vals), 4) if vals else None,
            "pstdev": round(statistics.pstdev(vals), 4) if len(vals) > 1 else 0.0,
        }
    return out
