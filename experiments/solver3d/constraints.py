"""Hard-constraint checks for the 3D solver prototype.

The solver enforces a conservative superset of the production Validator's
geometry/support checks so that most generated candidates are validator-clean.
The checks reuse the production ``support_geometry.analyze_support`` helper
instead of maintaining a second support definition.  Nothing here declares a
candidate legal: :mod:`adapter` still calls the real Validator.
"""
from __future__ import annotations

from typing import Any

from .models import Box3D, Orientation, Placement3D, SearchConfig

EPS = 0.5
HEIGHT_EPS = 1.0


def _f(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _get(raw: Any, *names: str, default: Any = None) -> Any:
    for name in names:
        if isinstance(raw, dict):
            if name in raw and raw[name] is not None:
                return raw[name]
        else:
            value = getattr(raw, name, None)
            if value is not None:
                return value
    return default


def box_from_package(raw: Any) -> Box3D:
    """Normalise CargoPackage or dict -> Box3D without inventing geometry."""
    length = _f(_get(raw, "length_mm"))
    width = _f(_get(raw, "width_mm"))
    height = _f(_get(raw, "height_mm"))
    cid = str(_get(raw, "cargo_id", "package_id", "id", default="") or "")
    if not cid:
        cid = str(_get(raw, "physical_package_id", "case_id", default="UNKNOWN"))
    invalid = not (length and width and height and min(length, width, height) > 0)
    gross = _f(_get(raw, "gross_weight_kg", "gross_weight"))
    net = _f(_get(raw, "net_weight_kg", "net_weight"))
    planning = _f(_get(raw, "planning_mass_kg"))
    basis = str(_get(raw, "mass_basis", "gross_weight_basis", default="") or "")
    if basis in ("", "unknown") and not isinstance(raw, dict):
        try:
            from app.services.loading import weight_semantics as wsem
            basis = wsem.classify(raw)
        except Exception:
            basis = "missing"
    if not basis:
        basis = "per_package" if gross is not None else ("net" if net is not None else "missing")
    stackable = bool(_get(raw, "stackable", default=False))
    stackable_known = bool(_get(raw, "stackable_known", default=False))
    max_layers = _f(_get(raw, "max_stack_layers"))
    min_layers = _f(_get(raw, "min_stack_layers"))
    exact_layers = _f(_get(raw, "exact_stack_layers"))
    top_load = _f(_get(raw, "max_top_load_kg", "max_top_load"))
    return Box3D(
        cargo_id=cid,
        length_mm=float(length or 0.0),
        width_mm=float(width or 0.0),
        height_mm=float(height or 0.0),
        can_rotate_90=bool(_get(raw, "can_rotate_90", "can_rotate", default=True)),
        gross_weight_kg=gross,
        net_weight_kg=net,
        planning_mass_kg=planning,
        mass_basis=basis,
        stackable=stackable,
        stackable_known=stackable_known,
        fragile=bool(_get(raw, "fragile", default=False)),
        max_top_load_kg=top_load,
        max_stack_layers=int(max_layers) if max_layers is not None else None,
        min_stack_layers=int(min_layers) if min_layers is not None else None,
        exact_stack_layers=int(exact_layers) if exact_layers is not None else None,
        source_line_id=(str(_get(raw, "source_line_id")) if _get(raw, "source_line_id") is not None else None),
        raw=raw if isinstance(raw, dict) else {},
        invalid_dims=bool(invalid),
    )


def height_cap(profile: Any, config: SearchConfig) -> float:
    cap = float(profile.internal_height_mm)
    if config.hard_height_limit_mm is not None and config.hard_height_limit_mm > 0:
        cap = min(cap, float(config.hard_height_limit_mm))
    return cap


def _overlaps(a: Placement3D, x: float, y: float, z: float,
              l: float, w: float, h: float) -> bool:
    return (
        a.x < x + l - EPS and a.x + a.length_mm > x + EPS
        and a.y < y + w - EPS and a.y + a.width_mm > y + EPS
        and a.z < z + h - EPS and a.z + a.height_mm > z + EPS
    )


def _supporters_at(placements: list[Placement3D], x: float, y: float, z: float,
                   l: float, w: float) -> list[Placement3D]:
    return [
        p for p in placements
        if abs(p.top_z - z) <= HEIGHT_EPS
        and p.x < x + l - EPS and p.x + p.length_mm > x + EPS
        and p.y < y + w - EPS and p.y + p.width_mm > y + EPS
    ]


def _subtree_layers(pid: str, children: dict[str, list[str]], seen: set[str] | None = None) -> int:
    seen = seen or set()
    if pid in seen:
        return 0
    seen.add(pid)
    return 1 + max((_subtree_layers(c, children, seen) for c in children.get(pid, [])), default=0)


def _subtree_mass(pid: str, by_id: dict[str, Placement3D],
                  children: dict[str, list[str]], seen: set[str] | None = None) -> float:
    seen = seen or set()
    if pid in seen:
        return 0.0
    seen.add(pid)
    own = by_id.get(pid)
    mass = float(own.planning_mass_kg or own.gross_weight_kg or 0.0) if own else 0.0
    return mass + sum(_subtree_mass(c, by_id, children, seen) for c in children.get(pid, []))


def _group_prefix_ok(bottom: Box3D, top: Box3D, config: SearchConfig) -> bool:
    if not config.stack_compatibility:
        return True
    from app.services.loading.constraints import compatible, group_of, policies_from_profile

    policies = policies_from_profile({
        "defaults": {"stack_compatibility": dict(config.stack_compatibility)}
    })
    prefixes = list(config.group_prefixes or [])
    bg = group_of(bottom.raw.get("case_id") or bottom.cargo_id, prefixes) if bottom.raw else group_of(bottom.cargo_id, prefixes)
    tg = group_of(top.raw.get("case_id") or top.cargo_id, prefixes) if top.raw else group_of(top.cargo_id, prefixes)
    ok, _ = compatible(bg, tg, policies)
    return ok


def _same_size_ok(bottom: Placement3D, top_dims: tuple[float, float, float], config: SearchConfig) -> bool:
    same = dict(config.same_size or {})
    mode = str(same.get("mode") or "off")
    if mode in ("", "off", "none"):
        return True
    tol = float(same.get("tolerance_mm") or 0.0)
    compare_orientation = bool(same.get("compare_orientation", True))
    bdims = (bottom.length_mm, bottom.width_mm, bottom.height_mm)
    tdims = top_dims
    if compare_orientation:
        return all(abs(a - b) <= tol + 1e-9 for a, b in zip(bdims, tdims))
    return (abs(bdims[0] * bdims[1] - tdims[0] * tdims[1]) <= tol * max(1.0, tol)
            and abs(bdims[2] - tdims[2]) <= tol + 1e-9)


def check_placement(
    *,
    placements: list[Placement3D],
    box: Box3D,
    box_by_id: dict[str, Box3D],
    orientation: Orientation,
    x: float,
    y: float,
    z: float,
    profile: Any,
    config: SearchConfig,
) -> tuple[bool, str, list[str], dict[str, Any]]:
    """Check all solver-enforced hard constraints for one candidate pose.

    Returns ``(ok, reject_code, support_ids, diag)``.
    """
    l, w, h = orientation.length_mm, orientation.width_mm, orientation.height_mm
    L = float(profile.internal_length_mm)
    W = float(profile.internal_width_mm)
    H = height_cap(profile, config)
    if x < -EPS or y < -EPS or z < -EPS:
        return False, "NEGATIVE_COORD", [], {}
    if x + l > L + 1.0:
        return False, "LENGTH_OVERFLOW", [], {}
    if y + w > W + 1.0:
        return False, "WIDTH_OVERFLOW", [], {}
    if z + h > H + 1.0:
        return False, "HEIGHT_OVERFLOW", [], {}
    # Door opening: horizontal min edge must pass the door width.  Door height
    # overflow is only a CONDITIONAL warning in Validator; we allow it but record.
    horizontal = min(l, w) if box.can_rotate_90 else w
    if horizontal > float(profile.door_width_mm) + EPS:
        return False, "DOOR_WIDTH_EXCEEDED", [], {}
    if any(_overlaps(p, x, y, z, l, w, h) for p in placements):
        return False, "OVERLAP", [], {}

    supporters: list[str] = []
    diag: dict[str, Any] = {"door_height_warning": h > float(profile.door_height_mm) + EPS}
    if z > EPS:
        sup = _supporters_at(placements, x, y, z, l, w)
        if not sup:
            return False, "FLOATING_PACKAGE", [], {}
        upper = {"cargo_id": "__candidate__", "x": x, "y": y, "z": z,
                 "length_mm": l, "width_mm": w, "height_mm": h}
        lowers = [{
            "cargo_id": p.cargo_id, "x": p.x, "y": p.y, "z": p.z,
            "length_mm": p.length_mm, "width_mm": p.width_mm,
            "height_mm": p.height_mm,
        } for p in sup]
        from app.services.loading.support_geometry import analyze_support

        geom = analyze_support(upper, lowers)
        need = max(0.0, min(1.0, float(config.support_ratio_threshold)))
        if geom.ratio + 1e-4 < need:
            return False, "INSUFFICIENT_SUPPORT", [], {"ratio": geom.ratio}
        if not geom.center_supported:
            return False, "CENTER_OF_MASS_UNSUPPORTED", [], {"ratio": geom.ratio}
        supporters = list(geom.support_ids)
        diag["support_ratio"] = geom.ratio
        diag["support_gap_mm"] = geom.max_gap_mm
        for s in sup:
            sb = box_by_id.get(s.cargo_id)
            if sb is None:
                return False, "SUPPORT_MISSING", [], {}
            # V5.1.1 TD9: shared tri-state stack semantics for 2D and 3D.
            # FORBIDDEN (explicit refusal or fragile) is rejected in BOTH modes;
            # UNKNOWN is rejected only in strict mode, and in diagnostic mode it
            # may be explored geometrically while business evidence stays UNKNOWN.
            from ..hybrid.stack_semantics import support_is_valid
            stack_ok, stack_code = support_is_valid(sb, config)
            if not stack_ok:
                return False, stack_code, [], {}
            if not _group_prefix_ok(sb, box, config):
                return False, "STACK_INCOMPATIBLE", [], {}
            if not _same_size_ok(s, (l, w, h), config):
                return False, "SAME_SIZE_ONLY_VIOLATED", [], {}

    # Build the tentative support graph to check cumulative top load and layers.
    provisional = Placement3D(
        cargo_id=box.cargo_id, x=x, y=y, z=z, length_mm=l, width_mm=w,
        height_mm=h, rotated=orientation.rotated, support_below=supporters,
        mass_basis=box.mass_basis, gross_weight_kg=box.gross_weight_kg,
        planning_mass_kg=box.planning_mass_kg,
        source_line_id=box.source_line_id,
    )
    all_pls = [*placements, provisional]
    by_id = {p.cargo_id: p for p in all_pls}
    children: dict[str, list[str]] = {p.cargo_id: [] for p in all_pls}
    for p in all_pls:
        for sid in p.support_below:
            if sid in children:
                children[sid].append(p.cargo_id)
    for p in all_pls:
        bp = box_by_id.get(p.cargo_id)
        if bp is None:
            continue
        layers = _subtree_layers(p.cargo_id, children)
        if bp.max_stack_layers is not None and layers > bp.max_stack_layers:
            return False, "STACK_LAYERS_EXCEEDED", [], {}
        if bp.max_top_load_kg is not None:
            above = _subtree_mass(p.cargo_id, by_id, children) - float(
                p.planning_mass_kg or p.gross_weight_kg or 0.0)
            if above > bp.max_top_load_kg + EPS:
                return False, "TOP_LOAD_EXCEEDED", [], {}
    return True, "", supporters, diag


def check_support_ratio(placements: list[Placement3D],
                        box_by_id: dict[str, Box3D],
                        config: SearchConfig) -> tuple[bool, str]:
    """Extra validation of layer/stack constraints on a finished candidate."""
    children: dict[str, list[str]] = {p.cargo_id: [] for p in placements}
    by_id = {p.cargo_id: p for p in placements}
    for p in placements:
        for sid in p.support_below:
            if sid in children:
                children[sid].append(p.cargo_id)
    for p in placements:
        bp = box_by_id.get(p.cargo_id)
        if bp is None:
            continue
        layers = _subtree_layers(p.cargo_id, children)
        if bp.max_stack_layers is not None and layers > bp.max_stack_layers:
            return False, "STACK_LAYERS_EXCEEDED"
        if bp.max_top_load_kg is not None:
            above = _subtree_mass(p.cargo_id, by_id, children) - float(
                p.planning_mass_kg or p.gross_weight_kg or 0.0)
            if above > bp.max_top_load_kg + EPS:
                return False, "TOP_LOAD_EXCEEDED"
    return True, ""
