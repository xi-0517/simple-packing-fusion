"""V4.7 H2 · 2D -> 3D seed adapter.

Converts an existing 2D ``solve_full_load`` result into a fully movable 3D
spatial state.  Every cargo's identity, source line, bin/XYZ, dimensions,
horizontal yaw, mass semantics, original evidence, support chain and unplaced
reason are preserved.  Coordinates are **not locked**: downstream Destroy &
Repair operators may remove, relocate, rotate and re-stack seeded items.

The original 2D result is kept as an immutable baseline candidate so that the
Candidate Pool can protect it and the benchmark can compare against it.
This module is additive and never edits ``n_layer.py`` or ``validator.py``.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

from experiments.solver3d.constraints import box_from_package
from experiments.solver3d.models import Box3D, CandidateSolution, Placement3D

HYBRID_VERSION = "v4.7-hybrid-1"

# Fields that must survive 2D <-> 3D conversion byte-for-byte where present.
_EVIDENCE_KEYS = (
    "cargo_id", "package_id", "physical_package_id", "source_line_id",
    "source_file", "source_sheet", "source_row", "source_rows",
    "description", "cargo_name", "package_type", "quantity", "package_count",
    "length_mm", "width_mm", "height_mm",
    "gross_weight_kg", "net_weight_kg", "gross_weight_basis",
    "planning_mass_kg", "planning_mass_basis",
    "declared_top_load_kg", "max_top_load_kg",
    "stackable", "stackable_known", "fragile", "can_rotate_90", "can_rotate",
    "max_stack_layers", "min_stack_layers", "exact_stack_layers",
    "color_group", "remarks", "packing_note", "priority", "case_id",
    "package_count_basis",
)


def normalize_rows(packages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One canonical row representation shared by 2D and 3D strategies.

    Both strategies read from this single list, so no solver can silently see
    different dimensions, top-load evidence, mass basis or stack declarations.
    """
    out: list[dict[str, Any]] = []
    for idx, raw in enumerate(packages or []):
        if not isinstance(raw, dict):
            continue
        row: dict[str, Any] = {}
        for key in _EVIDENCE_KEYS:
            if key in raw and raw[key] is not None:
                row[key] = copy.deepcopy(raw[key])
        cid = str(row.get("cargo_id") or row.get("package_id")
                  or row.get("physical_package_id") or f"PKG-{idx + 1}")
        row["cargo_id"] = cid
        row.setdefault("package_id", cid)
        if "source_line_id" not in row:
            ref = row.get("source_row")
            row["source_line_id"] = (
                f"{row.get('source_file', 'SYNTHETIC')}:{row.get('source_sheet', '—')}:{ref}"
                if ref is not None else cid
            )
        # Top-load evidence: a single value used by both the 2D _cargo_objects
        # (declared_top_load_kg) and the 3D Box3D (max_top_load_kg).
        top_load = row.get("declared_top_load_kg")
        if top_load is None:
            top_load = row.get("max_top_load_kg")
        if top_load is not None:
            row["declared_top_load_kg"] = top_load
            row["max_top_load_kg"] = top_load
        # Mass basis: identical for 2D and 3D.
        basis = row.get("gross_weight_basis") or row.get("planning_mass_basis")
        if basis:
            row["gross_weight_basis"] = basis
            row["planning_mass_basis"] = basis
        if row.get("planning_mass_kg") is None and row.get("gross_weight_kg") is not None:
            row["planning_mass_kg"] = row["gross_weight_kg"]
        out.append(row)
    return out


def to_production_packages(rows: list[dict[str, Any]],
                           *, constraints: dict[str, Any] | None = None) -> list[Any]:
    """Build the production ``CargoPackage`` objects from canonical rows.

    Compiled rule constraints that affect cargo-level caps (max_stack_layers)
    are applied here equally for 2D and 3D; no customer rule profile file is
    written and no protected core is modified.
    """
    from app.services.loading.manifest import CargoPackage
    from .stack_semantics import classify_stack_state

    cons = constraints or {}
    rule_layers = None
    if isinstance(cons.get("stack_compatibility"), dict):
        rule_layers = cons["stack_compatibility"].get("max_layers")
    if isinstance(cons.get("solver_options"), dict):
        rule_layers = cons["solver_options"].get("max_stack_layers") or rule_layers
    out: list[Any] = []
    for row in rows:
        if not all(float(row.get(k) or 0) > 0 for k in ("length_mm", "width_mm", "height_mm")):
            # Preserve invalid rows too: both solvers must see the same missing-
            # dimension evidence rather than one silently dropping it.
            dims = [float(row.get(k) or 0) for k in ("length_mm", "width_mm", "height_mm")]
        else:
            dims = [float(row[k]) for k in ("length_mm", "width_mm", "height_mm")]
        mass = row.get("gross_weight_kg")
        if mass is None:
            mass = row.get("planning_mass_kg")
        basis = str(row.get("gross_weight_basis") or row.get("planning_mass_basis") or "")
        if basis == "":
            basis = "per_package" if mass is not None else "missing"
        layers = row.get("max_stack_layers")
        if rule_layers is not None:
            layers = min(layers, int(rule_layers)) if layers is not None else int(rule_layers)
        # V5.1.1 TD9: preserve the tri-state stackability contract.  UNKNOWN is
        # encoded as (stackable=False, stackable_known=False), NOT as an explicit
        # allowance (True/True) and NOT as a customer refusal (False/True).
        stack_state = classify_stack_state(row)
        out.append(CargoPackage(
            cargo_id=row["cargo_id"],
            description=str(row.get("description") or row.get("cargo_name") or row["cargo_id"]),
            package_type=str(row.get("package_type") or "Box"),
            quantity=int(row.get("quantity") or 1),
            package_count=int(row.get("package_count") or 1),
            length_mm=dims[0], width_mm=dims[1], height_mm=dims[2],
            gross_weight_kg=mass,
            net_weight_kg=row.get("net_weight_kg"),
            planning_mass_kg=row.get("planning_mass_kg") if row.get("planning_mass_kg") is not None else mass,
            planning_mass_basis=basis,
            can_rotate_90=bool(row.get("can_rotate_90", row.get("can_rotate", True))),
            stackable=(stack_state == "ALLOWED"),
            stackable_known=(stack_state != "UNKNOWN"),
            fragile=bool(row.get("fragile", False)),
            max_top_load_kg=row.get("max_top_load_kg"),
            max_stack_layers=layers,
            min_stack_layers=row.get("min_stack_layers"),
            exact_stack_layers=row.get("exact_stack_layers"),
            remarks=row.get("remarks") or row.get("packing_note"),
            color_group=row.get("color_group"),
            case_id=str(row.get("case_id") or row["cargo_id"]),
            package_count_basis=str(row.get("package_count_basis") or "declared"),
            source_line_id=str(row.get("source_line_id") or row["cargo_id"]),
            source_refs=[{
                "file": row.get("source_file"), "sheet": row.get("source_sheet"),
                "row": row.get("source_row"), "raw_remarks": row.get("remarks"),
            }],
        ))
    return out


@dataclass
class SeedState:
    """3D movable state derived from a 2D seed, plus the protected 2D baseline."""

    rows: list[dict[str, Any]]
    packages: list[Any]
    boxes: dict[str, Box3D]
    placements: list[Placement3D]
    unplaced: list[dict[str, Any]]
    baseline: dict[str, Any]
    baseline_candidate: CandidateSolution
    profile: Any
    slot: int
    container_code: str
    seed_elapsed_s: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def placed_ids(self) -> set[str]:
        return {p.cargo_id for p in self.placements}

    @property
    def unplaced_ids(self) -> set[str]:
        return {str(u.get("cargo_id")) for u in self.unplaced if u.get("cargo_id")}


def _coord_to_placement(coord: dict[str, Any], box: Box3D) -> Placement3D:
    rotated = bool(coord.get("rotated", False))
    o = box.orientation(rotated)
    length = float(coord.get("length_mm") or o.length_mm)
    width = float(coord.get("width_mm") or o.width_mm)
    height = float(coord.get("height_mm") or o.height_mm)
    mass_basis = box.mass_basis
    return Placement3D(
        cargo_id=box.cargo_id,
        x=float(coord.get("x") or 0.0),
        y=float(coord.get("y") or 0.0),
        z=float(coord.get("z") or 0.0),
        length_mm=length, width_mm=width, height_mm=height,
        rotated=rotated,
        tier=int(coord.get("tier") or 0),
        support_below=list(coord.get("support_below") or []),
        mass_basis=mass_basis,
        gross_weight_kg=box.gross_weight_kg,
        planning_mass_kg=box.planning_mass_kg,
        source_line_id=box.source_line_id,
    )


def seed_from_2d(rows: list[dict[str, Any]],
                 baseline: dict[str, Any],
                 profile: Any,
                 *,
                 slot: int = 0,
                 container_code: str = "",
                 constraints: dict[str, Any] | None = None,
                 seed_elapsed_s: float = 0.0) -> SeedState:
    """Convert a 2D ``solve_full_load`` output into a movable 3D SeedState."""
    packages = to_production_packages(rows, constraints=constraints)
    boxes = {pkg.cargo_id: box_from_package(pkg) for pkg in packages}
    result = baseline.get("result") or {}
    per_bin = result.get("per_bin") or []
    target = per_bin[slot] if slot < len(per_bin) else (per_bin[0] if per_bin else {})
    coords = target.get("coords") or []
    placements: list[Placement3D] = []
    seen: set[str] = set()
    for coord in coords:
        cid = str(coord.get("cargo_id") or "")
        box = boxes.get(cid)
        if box is None or box.invalid_dims or cid in seen:
            continue
        seen.add(cid)
        placements.append(_coord_to_placement(coord, box))
    # Unplaced reasons: prefer 2D unplaced_detail, keep any cargo not in coords
    # with an honest UNACCOUNTED code (never silently dropped).
    unplaced: list[dict[str, Any]] = []
    detail = list(target.get("unplaced_detail") or result.get("unplaced_detail") or [])
    for u in detail:
        cid = str(u.get("cargo_id") or "")
        if cid and cid not in seen:
            unplaced.append({
                "cargo_id": cid,
                "code": str(u.get("code") or "UNPLACED"),
                "reason": str(u.get("reason") or "2D 种子未装"),
            })
    accounted = seen | {str(u["cargo_id"]) for u in unplaced}
    for cid in boxes:
        if cid not in accounted:
            unplaced.append({"cargo_id": cid, "code": "UNACCOUNTED",
                             "reason": "2D 输出未计入该货物（未伪造原因）"})

    seed_result_id = baseline.get("result_id") or result.get("result_id")
    baseline_candidate = CandidateSolution(
        strategy="2d_seed",
        seed=0,
        order_variant="2d_solve_full_load",
        placements=list(placements),
        unplaced=list(unplaced),
        elapsed_s=float(seed_elapsed_s),
        nodes=0,
        anchors_generated=0,
        search_meta={
            "2d_result_id": seed_result_id,
            "2d_hard_error_codes": list(result.get("hard_error_codes") or target.get("hard_errors") or []),
            "2d_customer_error_codes": list(result.get("customer_error_codes") or target.get("customer_errors") or []),
            "2d_delivery_eligible": bool(result.get("delivery_eligible", baseline.get("delivery_eligible", False))),
        },
    )
    return SeedState(
        rows=rows,
        packages=packages,
        boxes=boxes,
        placements=placements,
        unplaced=unplaced,
        baseline=copy.deepcopy(baseline),
        baseline_candidate=baseline_candidate,
        profile=profile,
        slot=slot,
        container_code=container_code or str(getattr(profile, "code", "") or ""),
        seed_elapsed_s=float(seed_elapsed_s),
        metadata={
            "2d_result_id": seed_result_id,
            "2d_placed": len(placements),
            "2d_total": len(rows),
            "2d_unplaced_detail": len(unplaced),
            "seed_adapter_version": HYBRID_VERSION,
        },
    )


def strict_filter_seed(seed: SeedState, policy: Any) -> SeedState:
    """V5.1.1 TD9 — strict policy removes unverified stacking from a 2D seed.

    UNKNOWN stays UNKNOWN everywhere (no customer refusal is fabricated); the
    strict search policy simply declines to use an unverified lower box as a
    support and records the honest reason.  The raw 2D ``baseline`` dict is
    never modified, so the original 2D result remains traceable.
    """
    if str(getattr(policy, "mode", "diagnostic")) != "strict":
        return seed
    from .stack_semantics import support_is_valid

    keep: list[Placement3D] = []
    dropped: list[dict[str, Any]] = []
    for p in seed.placements:
        if float(getattr(p, "z", 0.0) or 0.0) <= 0.5:
            keep.append(p)
            continue
        reasons: list[str] = []
        for sid in (getattr(p, "support_below", None) or []):
            sb = seed.boxes.get(str(sid))
            ok, code = support_is_valid(sb, policy) if sb is not None else (False, "SUPPORT_MISSING")
            if not ok:
                reasons.append(code)
        if reasons:
            dropped.append({
                "cargo_id": p.cargo_id,
                "code": "STRICT_MODE_UNVERIFIED_STACK_DATA",
                "reason": "严格模式下缺少已核实堆码/顶载/层数证据，拒绝作为下层支撑：" + ",".join(sorted(set(reasons))),
            })
        else:
            keep.append(p)
    if not dropped:
        return seed
    seed.placements = keep
    seed.unplaced = list(seed.unplaced) + dropped
    bc = seed.baseline_candidate
    bc.placements = list(keep)
    bc.unplaced = list(bc.unplaced) + dropped
    seed.metadata["strict_filtered_cargo_ids"] = [d["cargo_id"] for d in dropped]
    return seed
