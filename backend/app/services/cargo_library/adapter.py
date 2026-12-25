"""Geometry adapter: typed instances -> conservative AABB for the existing solver.

This is the ONLY bridge from the cargo library to the packing engine.  It is a
*conservative* adapter: it never claims exact non-box geometry, and it never
silently changes a weight.  The production solver stays AABB-only; a typed
drum/pallet/casting is represented by its outer bounding box and stamped with
``geometry_capability=CONSERVATIVE_APPROX`` so downstream reports cannot call it
an exact cylinder load.

Formal Plan integration is via an OPTIONAL ``geometry_snapshot`` on each
package.  Old packages without it keep behaving exactly as before (box).
"""

from __future__ import annotations

from copy import deepcopy

from .schema import (
    CONSERVATIVE_APPROX, EXACT, UNSUPPORTED, capability_of,
    get_type, validate_instance,
)


def to_envelope(values: dict, type_id: str) -> dict | None:
    """Return the conservative AABB envelope or None when geometry is unknown."""
    check = validate_instance(type_id, values)
    return check["envelope"] if check["valid"] else None


def annotate_package(package: dict, *, template_snapshot: dict | None = None,
                     type_id: str | None = None, values: dict | None = None) -> dict:
    """Add geometry metadata to a package dict WITHOUT changing its dimensions.

    If ``type_id`` is given, the envelope is validated but package length/width/
    height are left untouched: for the box type they already match; for other
    types the caller must explicitly apply ``envelope`` via
    :func:`apply_envelope` if it wants the solver to see the outer box.  This
    separation keeps the data auditable.
    """
    out = deepcopy(package)
    tid = str(type_id or (template_snapshot or {}).get("type_id") or "box").lower()
    t = get_type(tid)
    cap = capability_of(tid)
    v = dict(values or (template_snapshot or {}).get("values") or {})
    check = validate_instance(tid, v) if t and v else None
    out["cargo_type_id"] = tid if t else "box"
    out["geometry_capability"] = cap
    out["geometry_exact"] = (cap == EXACT)
    out["geometry_snapshot"] = deepcopy(template_snapshot) if template_snapshot else None
    if check is not None:
        out["geometry_validation"] = {
            "valid": check["valid"],
            "warnings": check["warnings"],
            "envelope": check["envelope"],
        }
    if cap not in (EXACT,):
        out.setdefault("geometry_warnings", []).append({
            "code": "CONSERVATIVE_APPROX",
            "message": (
                f"类型「{t['name'] if t else tid}」以保守外接包络参与长方体求解；"
                "非精确几何，不得据此宣称精确圆柱/异形装载。"
            ),
        })
    return out


def apply_envelope(annotated: dict) -> dict:
    """Apply the validated conservative envelope to solver-facing dimensions.

    Only called by Shadow/Research flows that opt in; the production path never
    calls this implicitly.
    """
    out = deepcopy(annotated)
    env = ((out.get("geometry_validation") or {}).get("envelope") or {})
    if env and not out.get("geometry_exact", False):
        out["length_mm"] = env["length_mm"]
        out["width_mm"] = env["width_mm"]
        out["height_mm"] = env["height_mm"]
        out["envelope_applied"] = True
    return out


def capability_summary(packages: list[dict]) -> dict:
    """Count capability states across a planned set, for report/UI display."""
    out = {EXACT: 0, CONSERVATIVE_APPROX: 0, UNSUPPORTED: 0, "unknown": 0}
    for p in packages or []:
        key = p.get("geometry_capability") or "unknown"
        out[key] = out.get(key, 0) + 1
    return out
