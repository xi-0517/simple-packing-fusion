"""V4.3 offline benchmark: existing 2D solver baseline vs independent 3D solver.

The datasets are generated deterministically in code (no customer workbook is
read, so no real data leaves the repository).  Every algorithm receives the
same package dimensions/weights and the same container profile, and every 3D
candidate is judged by the production Validator.
"""
from __future__ import annotations

import json
import statistics
import time
from typing import Any

from app.services.loading.container_specs import get_profile
from app.services.loading.manifest import CargoPackage
from .models import SearchConfig
from .solver import SOLVER3D_VERSION, solve_3d

BENCHMARK_VERSION = "v4.3-benchmark-1"


def _synthetic(name: str, container: str) -> list[dict[str, Any]]:
    """Deterministic desensitised package sets."""
    if name == "mixed_light":
        dims = [
            (1200, 800, 600), (900, 700, 500), (1500, 1000, 700), (800, 600, 400),
            (1000, 800, 900), (1100, 750, 650), (950, 850, 550), (1300, 900, 720),
            (700, 500, 450), (600, 400, 350), (1400, 950, 620), (860, 640, 520),
        ]
        count = 12
    elif name == "mixed_stackable":
        dims = [
            (1200, 1000, 800), (1200, 1000, 600), (1000, 800, 700),
            (800, 600, 500), (1500, 1100, 750), (900, 700, 450),
        ]
        count = 24
    elif name == "floor_tight":
        dims = [
            (1800, 1100, 600), (1600, 1000, 550), (2000, 900, 700),
            (1400, 1200, 650), (1700, 800, 500), (1300, 750, 480),
        ]
        count = 30
    else:
        raise ValueError(name)
    out = []
    for i in range(count):
        l, w, h = dims[i % len(dims)]
        mass = round(80 + (i % 7) * 15.5, 1)
        out.append({
            "cargo_id": f"DS-{name}-{i + 1:03d}",
            "package_id": f"DS-{name}-{i + 1:03d}",
            "cargo_name": f"syn-{i % len(dims)}",
            "length_mm": l, "width_mm": w, "height_mm": h,
            "gross_weight_kg": mass, "net_weight_kg": None,
            "quantity": 1, "package_count": 1,
            "gross_weight_basis": "per_package",
            "planning_mass_kg": mass,
            "stackable": True, "stackable_known": True,
            "max_top_load_kg": 800.0, "max_stack_layers": 2,
            "can_rotate_90": True,
        })
    return out


def _to_package_objects(rows: list[dict[str, Any]]) -> list[CargoPackage]:
    return [CargoPackage(
        cargo_id=r["cargo_id"], description=r["cargo_name"], package_type="CTN",
        quantity=1, package_count=1, length_mm=r["length_mm"],
        width_mm=r["width_mm"], height_mm=r["height_mm"],
        gross_weight_kg=r["gross_weight_kg"], net_weight_kg=None,
        planning_mass_kg=r["planning_mass_kg"], gross_weight_basis="per_package",
        can_rotate_90=True, stackable=True, stackable_known=True,
        max_top_load_kg=800.0, max_stack_layers=2,
    ) for r in rows]


def _baseline(rows: list[dict[str, Any]], container: str) -> dict[str, Any]:
    from app.services.simple_packing.full_load import solve_full_load
    t0 = time.perf_counter()
    try:
        out = solve_full_load(rows, profile_id="generic", container_codes=[container], options={})
        elapsed = time.perf_counter() - t0
        if out.get("stopped"):
            return {"status": "STOPPED", "reason": out.get("reason"), "elapsed_s": round(elapsed, 4)}
        res = out.get("result") or {}
        per_bin = res.get("per_bin") or []
        return {
            "status": "OK",
            "placed": res.get("placed"),
            "total": res.get("total"),
            "unplaced": int(res.get("total", 0)) - int(res.get("placed", 0)),
            "unplaced_codes": sorted({str(u.get("code")) for b in per_bin
                                      for u in (b.get("unplaced_detail") or []) if u.get("code")}),
            "volume_utilization": (per_bin[0].get("volume_m3", 0.0) / 67.0
                                   if container == "40GP" and per_bin else None),
            "hard_error_codes": res.get("hard_error_codes") or [],
            "customer_error_codes": res.get("customer_error_codes") or [],
            "delivery_eligible": bool(out.get("delivery_eligible")),
            "validator_passed": not res.get("hard_error_codes") and not res.get("customer_error_codes"),
            "elapsed_s": round(elapsed, 4),
        }
    except Exception as exc:
        return {"status": "ERROR", "error": f"{type(exc).__name__}: {exc}",
                "elapsed_s": round(time.perf_counter() - t0, 4)}


def run_benchmark(*, seeds: tuple[int, ...] = (1, 2),
                  time_limit_s: float = 2.0) -> dict[str, Any]:
    datasets = {"mixed_light": "20GP", "mixed_stackable": "40GP", "floor_tight": "40GP"}
    out: dict[str, Any] = {
        "benchmark_version": BENCHMARK_VERSION,
        "solver3d_version": SOLVER3D_VERSION,
        "desensitised": True,
        "seeds": list(seeds),
        "time_limit_s": time_limit_s,
        "datasets": {},
    }
    for name, container in datasets.items():
        rows = _synthetic(name, container)
        profile = get_profile(container)
        entry: dict[str, Any] = {
            "container": container, "package_count": len(rows),
            "baseline_2d": _baseline(rows, container),
            "solver3d": {},
        }
        for strategy in ("ems", "extreme_points"):
            per_seed = []
            for seed in seeds:
                t0 = time.perf_counter()
                res = solve_3d(
                    _to_package_objects(rows), profile,
                    config=SearchConfig(strategy=strategy, seed=seed,
                                        time_limit_s=time_limit_s, max_attempts=4,
                                        top_k=3),
                )
                elapsed = time.perf_counter() - t0
                best = res.get("best")
                per_seed.append({
                    "seed": seed,
                    "legal": res["legal_candidate_count"],
                    "delivery_eligible": res["delivery_eligible_candidate_count"],
                    "attempts": res["attempts"],
                    "elapsed_s": round(elapsed, 4),
                    "placed": best["placed_count"] if best else 0,
                    "unplaced": len(best["unplaced"]) if best else len(rows),
                    "unplaced_codes": sorted({u.get("code") for u in (best["unplaced"] if best else [])}),
                    "metrics": best["metrics"] if best else {},
                    "validator": best["validator"] if best else None,
                    "display_status": best["display_status"] if best else None,
                    "search_nodes": best["nodes"] if best else 0,
                })
            placed = [x["placed"] for x in per_seed]
            entry["solver3d"][strategy] = {
                "rows": per_seed,
                "placed_mean": round(statistics.mean(placed), 2),
                "placed_min": min(placed), "placed_max": max(placed),
                "legal_all": all(x["legal"] > 0 for x in per_seed),
                "elf_all": all(x["delivery_eligible"] > 0 for x in per_seed),
                "elapsed_mean_s": round(statistics.mean(x["elapsed_s"] for x in per_seed), 4),
            }
        out["datasets"][name] = entry
    return out


if __name__ == "__main__":
    print(json.dumps(run_benchmark(), ensure_ascii=False, indent=2))
