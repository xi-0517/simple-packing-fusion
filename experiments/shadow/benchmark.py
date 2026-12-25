"""V4 Phase C1/C9 — unified benchmark: baseline vs shadow, multi-seed.

All algorithms consume the SAME shipment (raw rows via load path), SAME container,
SAME production Validator.  Different sample versions are never mixed.
Evidence script; runnable as a module for reproducibility.
"""
from __future__ import annotations

import hashlib
import os
import statistics
import time
from typing import Any

from app.services.loading import cargo_adapter
from app.services.loading.container_specs import get_profile
from .placer import shadow_pack
from .verify import verify_shadow

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", ".."))

SAMPLES = {
    "DEMO2026001": "samples/PL-示例贸易-2026029(2).xlsx",
    "DEMO2026024": "samples/PL-示例机械-2026024.xlsx",
    "JINZHOU0703": "samples/20260703 CONTRACT,PACKING LIST,COMMERCIAL INVOICE.xlsx",
}
SEEDS = [1, 2, 3, 4, 5]


def _load(rel: str) -> tuple[list[Any], bytes, str]:
    path = os.path.join(ROOT, rel)
    with open(path, "rb") as f:
        buf = f.read()
    ship = cargo_adapter.parse_document(buf, os.path.basename(path))
    cargo = cargo_adapter.adapt_packages(ship)
    geo = [p for p in cargo if getattr(p, "length_mm", None)
           and getattr(p, "width_mm", None) and getattr(p, "height_mm", None)]
    return geo, buf, hashlib.sha256(buf).hexdigest()


def _baseline(geo: list[Any], code: str) -> dict[str, Any]:
    from app.services.simple_packing.service import build_packages, solve_packing, SolveOptions
    pkgs = build_packages(geo)
    t0 = time.perf_counter()
    res = solve_packing(
        [p.to_dict() for p in pkgs], container_code=code, container_count=1,
        options=SolveOptions(layout_mode="stack", include_views=False))
    elapsed = time.perf_counter() - t0
    s = res["summary"]
    return {
        "placed": s["placed_packages"], "unplaced": s["unplaced_packages"],
        "volume_util": s["volume_utilization"], "floor_util": s["floor_utilization"],
        "elapsed_s": round(elapsed, 3),
        "safety": res["status"]["safety"]["code"],
    }


def _shadow(geo: list[Any], code: str, strategy: str, seeds: list[int]) -> dict[str, Any]:
    profile = get_profile(code)
    rows = []
    for seed in seeds:
        t0 = time.perf_counter()
        result = shadow_pack(geo, profile, strategy=strategy, seed=seed)
        rep = verify_shadow(result, geo, profile)
        elapsed = time.perf_counter() - t0
        rows.append({
            "seed": seed,
            "placed": result.placed_count,
            "unplaced": len(result.unplaced),
            "accepted": rep["accepted"],  # zero hard errors ("geometry safe")
            "delivery_eligible": rep["validator"]["delivery_eligible"],
            "fill_complete": rep["validator"]["fill_complete"],
            "hard_codes": rep["validator"]["hard_error_codes"],
            "customer_codes": rep["validator"]["customer_error_codes"],
            "integrity": rep["package_integrity"]["conserved"],
            "elapsed_s": round(elapsed, 3),
        })
    placed = [r["placed"] for r in rows]
    return {
        "strategy": strategy,
        "seeds": rows,
        "placed_mean": round(statistics.mean(placed), 2),
        "placed_min": min(placed), "placed_max": max(placed),
        "placed_stdev": round(statistics.pstdev(placed), 3),
        "accepted_all": all(r["accepted"] for r in rows),
        "delivery_eligible_all": all(r["delivery_eligible"] for r in rows),
        "integrity_all": all(r["integrity"] for r in rows),
        "union_hard_codes": sorted({c for r in rows for c in r["hard_codes"]}),
    }


def run(code: str = "40GP") -> dict[str, Any]:
    out: dict[str, Any] = {"container": code, "seeds": SEEDS, "samples": {}}
    for name, rel in SAMPLES.items():
        geo, buf, sha = _load(rel)
        entry: dict[str, Any] = {
            "file": rel, "sha256": sha, "cargo_count": len(geo),
        }
        try:
            entry["baseline"] = _baseline(geo, code)
        except Exception as exc:
            entry["baseline_error"] = f"{type(exc).__name__}: {exc}"
        for strat in ("simple_corner_down", "generic_corner_down"):
            try:
                entry[strat] = _shadow(geo, code, strat, SEEDS)
            except Exception as exc:
                entry[strat + "_error"] = f"{type(exc).__name__}: {exc}"
        out["samples"][name] = entry
    return out


if __name__ == "__main__":
    import json
    data = run()
    print(json.dumps(data, ensure_ascii=False, indent=2))
