"""V4.7 · Deterministic desensitised synthetic pallets for fair 5-strategy benchmarks.

No customer workbook is read; top-load / mass declarations are synthetic
metadata shared identically by every strategy, not real customer evidence.
"""
from __future__ import annotations

from typing import Any

DATASET_SPECS: dict[str, dict[str, Any]] = {
    "mixed_light": {
        "container_code": "20GP", "count": 12,
        "dims": [
            (1200, 800, 600), (900, 700, 500), (1500, 1000, 700), (800, 600, 400),
            (1000, 800, 900), (1100, 750, 650), (950, 850, 550), (1300, 900, 720),
            (700, 500, 450), (600, 400, 350), (1400, 950, 620), (860, 640, 520),
        ],
        "top_load_kg": 800.0, "max_layers": 2,
    },
    "mixed_stackable": {
        "container_code": "40GP", "count": 24,
        "dims": [
            (1200, 1000, 800), (1200, 1000, 600), (1000, 800, 700),
            (800, 600, 500), (1500, 1100, 750), (900, 700, 450),
        ],
        "top_load_kg": 800.0, "max_layers": 2,
    },
    "floor_tight": {
        "container_code": "40GP", "count": 30,
        "dims": [
            (1800, 1100, 600), (1600, 1000, 550), (2000, 900, 700),
            (1400, 1200, 650), (1700, 800, 500), (1300, 750, 480),
        ],
        "top_load_kg": 600.0, "max_layers": 2,
    },
    "hetero_mixed": {
        "container_code": "40GP", "count": 28,
        "dims": [
            (2100, 1200, 900), (1500, 1100, 700), (1200, 900, 1000),
            (900, 700, 600), (700, 500, 400), (2300, 1000, 650),
            (1100, 1000, 1200), (600, 500, 350),
        ],
        "top_load_kg": 900.0, "max_layers": 2,
        "hetero": True,
    },
    "heavy_tall": {
        "container_code": "20GP", "count": 16,
        "dims": [
            (1400, 1100, 1100), (1200, 1000, 900), (1000, 900, 800),
            (1600, 1200, 750), (800, 700, 600),
        ],
        "top_load_kg": 1500.0, "max_layers": 2,
        "heavy": True,
    },
    # Added for final closeout: desensitised heterogeneous tall/fragile pallet
    # whose stacked heights sit near 2200–2300 mm, so ACTIVE height rules can
    # be observed changing both the 2D seed and 3D repair.
    "hetero_fragile_mix": {
        "container_code": "20GP", "count": 14,
        "dims": [
            (1200, 1000, 1100), (1200, 1000, 1200), (1000, 800, 1050),
            (900, 700, 1150), (1100, 900, 1000), (1350, 950, 980),
        ],
        "top_load_kg": 700.0, "max_layers": 2,
        "hetero": True, "fragile": True,
    },
}


def build_dataset(name: str) -> dict[str, Any]:
    spec = DATASET_SPECS.get(name)
    if spec is None:
        raise KeyError(name)
    dims = spec["dims"]
    rows = []
    for i in range(int(spec["count"])):
        l, w, h = dims[i % len(dims)]
        mass = round(80 + (i % 7) * 15.5, 1)
        if spec.get("heavy"):
            mass = round(mass * 3.0, 1)
        hetero = bool(spec.get("hetero"))
        stackable = not (hetero and i % 7 == 5)
        max_layers = 1 if (hetero and i % 6 == 3) else int(spec["max_layers"])
        rows.append({
            "cargo_id": f"DS-{name}-{i + 1:03d}",
            "package_id": f"DS-{name}-{i + 1:03d}",
            "source_line_id": f"SYNTHETIC:{name}:{i + 1}",
            "source_file": f"SYNTHETIC-{name}.xlsx",
            "source_sheet": "PACKING LIST",
            "source_row": i + 5,
            "cargo_name": f"syn-{i % len(dims)}",
            "length_mm": l, "width_mm": w, "height_mm": h,
            "gross_weight_kg": mass, "net_weight_kg": None,
            "gross_weight_basis": "per_package",
            "planning_mass_kg": mass,
            "declared_top_load_kg": float(spec["top_load_kg"]),
            "max_top_load_kg": float(spec["top_load_kg"]),
            "stackable": stackable, "stackable_known": True,
            "fragile": bool(spec.get("fragile") and i % 4 == 3),
            "max_stack_layers": max_layers,
            "can_rotate_90": True,
            "priority": 1 if (hetero and i % 5 == 0) else 0,
        })
    return {"container_code": spec["container_code"], "packages": rows,
            "desensitised": True, "synthetic_evidence": True}


def builtin_datasets(names: tuple[str, ...] | None = None) -> dict[str, dict[str, Any]]:
    selected = names or tuple(DATASET_SPECS)
    return {name: build_dataset(name) for name in selected}
