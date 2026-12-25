"""Adapter: an external StackUnit candidate -> the existing Placement/plan shape.

V2.1 Gate 1 changes:

* No default file path.  The caller must name the scenario; the scenario
  registry resolves the file.  The adapter never reaches into ``docs/``.
* No hardcoded container type.  The type comes from the candidate's own
  ``container_profile.type`` (falling back to the registry entry).
* No hardcoded container labels.  ``C1``/``C2``/``C3`` are whatever the
  candidate declares; the adapter never derives a label from a string index.
* The result is explicitly labelled ``EXTERNAL_CANDIDATE`` with
  ``engine_reproduced = false``.  An external candidate is never presented as a
  product-engine result.
"""

from __future__ import annotations

import json
from pathlib import Path

from .container_specs import get_profile
from . import weight_semantics as wsem
from .solver import Placement

REGISTRY_NAME = "scenario_registry.json"
RESOURCES_DIR = Path(__file__).resolve().parents[2] / "resources"


def registry_path() -> Path:
    return RESOURCES_DIR / REGISTRY_NAME


def load_registry() -> dict:
    return json.loads(registry_path().read_text(encoding="utf-8"))


def scenario_entry(scenario_id: str) -> dict:
    for entry in load_registry().get("scenarios") or []:
        if str(entry.get("scenario_id")) == str(scenario_id):
            return entry
    raise KeyError(scenario_id)


def load_candidate(path: str | Path) -> dict:
    """Load a candidate file.  The path is mandatory and resolved by the caller."""
    if not path:
        raise ValueError("CANDIDATE_PATH_REQUIRED")
    target = Path(path)
    if not target.is_absolute():
        target = RESOURCES_DIR / target
    return json.loads(target.read_text(encoding="utf-8"))


def load_scenario(scenario_id: str) -> tuple[dict, dict]:
    entry = scenario_entry(scenario_id)
    data = load_candidate(entry["candidate_file"])
    return entry, data


def container_codes(data: dict, entry: dict | None = None) -> list[str]:
    """Declared container labels, in summary order, else first-seen placement order."""
    codes: list[str] = []
    for summary in data.get("container_summary") or []:
        label = summary.get("container")
        if label and label not in codes:
            codes.append(str(label))
    for stack in data.get("placements") or []:
        label = stack.get("container")
        if label and label not in codes:
            codes.append(str(label))
    if not codes and entry:
        codes = [str(x) for x in (entry.get("containers") or [])]
    return codes


def container_type(data: dict, entry: dict | None = None) -> str:
    declared = (data.get("container_profile") or {}).get("type")
    if declared:
        return str(declared).upper()
    if entry and entry.get("container_type"):
        return str(entry["container_type"]).upper()
    raise ValueError("CONTAINER_TYPE_NOT_DECLARED")


def container_placements(data: dict, container_code: str) -> list[Placement]:
    out: list[Placement] = []
    for stack in data.get("placements") or []:
        if stack.get("container") != container_code:
            continue
        z = 0.0
        previous = None
        layers = stack.get("layers_bottom_to_top") or []
        dims = stack.get("layer_dims_mm") or []
        heights = stack.get("layer_heights_mm") or []
        weights = stack.get("layer_weights_kg") or []
        for index, cargo_id in enumerate(layers):
            d = dims[index] if index < len(dims) else [
                stack["floor_width_mm"], stack["floor_depth_mm"], heights[index]]
            length, width, height = (float(d[0]), float(d[1]), float(d[2]))
            # The incoming x/y is the decided floor lower-left coordinate. A
            # rotated floor unit's layer dims already describe the physical
            # footprint; no new rotation is inferred here.
            out.append(Placement(
                cargo_id=str(cargo_id), x=float(stack["x_mm"]), y=float(stack["y_mm"]),
                z=round(z, 3), length_mm=length, width_mm=width, height_mm=height,
                rotated=bool(stack.get("floor_rotation_deg")),
                tier=index, mass_basis=wsem.UNLABELLED,
                # The stack file gives a weight per layer but never says net or
                # gross, so it is a planning mass only.
                gross_weight_kg=None,
                planning_mass_kg=float(weights[index]) if index < len(weights) else None,
                support_below=[previous] if previous else [],
                warnings=["顶部承压待确认"], validated=True,
                source_line_id=str(cargo_id), stack_id=str(stack["stack_id"]),
            ))
            z += height
            previous = str(cargo_id)
    return out


def _evidence(entry: dict | None, data: dict) -> dict:
    entry_evidence = dict((entry or {}).get("evidence") or {})
    return {
        "level": "EXTERNAL_CANDIDATE",
        "engine_reproduced": False,
        "solver": "EXTERNAL_STACK_CANDIDATE",
        "source_validation": data.get("validation") or {},
        "note": entry_evidence.get("note") or (
            "外部堆垛候选，未经产品原生引擎 plan_multi_container 复现，不可作为订舱依据。"),
        "native_engine_reproduced_placed": entry_evidence.get("native_engine_reproduced_placed"),
        "native_engine_package_count": entry_evidence.get("native_engine_package_count"),
    }


def build_plan(data: dict, container_code: str, entry: dict | None = None) -> dict:
    code = container_type(data, entry)
    container = get_profile(code)
    placements = container_placements(data, container_code)
    summary = next((s for s in data.get("container_summary") or []
                    if s.get("container") == container_code), {})
    used = sum((p.length_mm * p.width_mm * p.height_mm) / 1e9 for p in placements)
    occupied_l = max((p.x + p.length_mm for p in placements), default=0)
    occupied_w = max((p.y + p.width_mm for p in placements), default=0)
    max_height = max((p.z + p.height_mm for p in placements), default=0)
    evidence = _evidence(entry, data)
    return {
        "status": "EXTERNAL_CANDIDATE",
        "evidence": evidence,
        "container": {
            "code": container.code, "name": container.name,
            "internal_length_mm": container.internal_length_mm,
            "internal_width_mm": container.internal_width_mm,
            "internal_height_mm": container.internal_height_mm,
            "payload_kg": container.max_payload_kg,
        },
        "container_code": container.code,
        "container_label": str(container_code),
        "primary_color": summary.get("color_group"),
        "strategy": {
            "code": "EXTERNAL_STACK_CANDIDATE",
            "solver_version": "adapter-2",
            "engine_reproduced": False,
        },
        "solve": {"placements": [
            {
                "cargo_id": p.cargo_id, "x": p.x, "y": p.y, "z": p.z,
                "length_mm": p.length_mm, "width_mm": p.width_mm, "height_mm": p.height_mm,
                "rotated": p.rotated, "tier": p.tier, "mass_basis": p.mass_basis,
                "gross_weight_kg": p.gross_weight_kg,
                "planning_mass_kg": p.planning_mass_kg,
                "support_below": p.support_below,
                "warnings": p.warnings, "validated": p.validated,
                "source_line_id": p.source_line_id, "stack_id": p.stack_id,
            } for p in placements
        ], "unplaced": []},
        "summary": {
            "placed_count": len(placements), "unplaced_count": 0,
            "total_mass_kg": round(sum(wsem.mass_of(p) or 0 for p in placements), 3),
            "used_volume_m3": round(used, 6),
            "max_loaded_height_mm": max_height,
            "remaining_length_mm": max(0.0, container.internal_length_mm - occupied_l),
            "remaining_width_mm": max(0.0, container.internal_width_mm - occupied_w),
            "remaining_height_mm": max(0.0, container.internal_height_mm - max_height),
            "primary_color": summary.get("color_group"),
            "stack_count": len({p.stack_id for p in placements}),
            "top_load_unverified_count": len(placements),
            "source_container_summary": summary,
        },
        "validation": {
            "status": "EXTERNAL_CANDIDATE",
            "formal_ready": False,
            "engine_reproduced": False,
            "source": data.get("validation") or {},
        },
    }
