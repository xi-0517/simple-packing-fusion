"""Shadow adapter: typed multi-cargo -> existing full_load solver (P5).

The production Base and its AABB solver are NOT modified.  This adapter takes
typed cargo instances, applies each type's conservative outer envelope to the
solver-facing dimensions (opt-in), calls the EXISTING full_load solver, and
returns the result with an explicit capability report.  Non-box shapes are
stamped CONSERVATIVE_APPROX so no one can report them as exact cylinder/irregular
loading.  Nothing here writes a formal Plan.

This is research/shadow only: it never changes the customer rules, container
specs, or the production Base defaults.
"""

from __future__ import annotations

from copy import deepcopy

from .adapter import annotate_package, apply_envelope, capability_summary
from .schema import EXACT


def prepare_typed_packages(typed: list[dict], *, apply: bool = True) -> list[dict]:
    """Annotate typed packages and optionally apply conservative envelopes.

    Each item is ``{"package": {...}, "type_id": str, "values": {...},
    "template_snapshot": {...} | None}``.  Old packages without a type stay box
    (exact), preserving legacy behaviour.
    """
    out = []
    for row in typed or []:
        pkg = deepcopy(row.get("package") or {})
        tid = row.get("type_id")
        values = row.get("values") or {}
        snapshot = row.get("template_snapshot")
        annotated = annotate_package(pkg, template_snapshot=snapshot,
                                     type_id=tid, values=values)
        if apply and tid:
            annotated = apply_envelope(annotated)
        out.append(annotated)
    return out


def solve_typed_shadow(typed: list[dict], *, container_codes: list[str],
                       profile_id: str = "generic", **solve_kwargs) -> dict:
    """Run the EXISTING full_load solver on conservatively-enveloped typed cargo.

    Returns ``{result, capability_report, shadow: True}``.  Import of the solver
    is lazy so importing this module never pulls the heavy solve chain.
    """
    from app.services.simple_packing.full_load import solve_full_load

    packages = prepare_typed_packages(typed, apply=True)
    # strip adapter-only keys that the solver payload need not see, but KEEP the
    # geometry metadata for downstream reporting (it is additive/ignored).
    shadow = solve_full_load(packages, profile_id=profile_id,
                             container_codes=container_codes, **solve_kwargs)
    return {
        "shadow": True,
        "base_unchanged": True,
        "result": shadow,
        "packages": packages,
        "capability_report": capability_summary(packages),
        "note": (
            "非长方体类型以保守外接包络进入现有长方体求解器；这是 Shadow 研究，"
            "不写正式 Plan、不改生产 Base，近似几何不得报告为精确装载。"
        ),
    }


def unplaced_reasons(shadow_result: dict) -> list[dict]:
    """Classify unplaced typed cargo with a specific reason (task book §12.4).

    Distinguishes PROVEN_INFEASIBLE / SOLVER_NOT_FOUND / DATA_INSUFFICIENT /
    UNSUPPORTED_GEOMETRY instead of collapsing everything to 'no space'.
    """
    out = []
    result = shadow_result.get("result") or {}
    packages = shadow_result.get("packages") or []
    meta = {p.get("package_id") or p.get("cargo_id"): p for p in packages}
    unplaced_ids = set()
    for b in (result.get("per_bin") or []):
        for cid in (b.get("unplaced") or []):
            unplaced_ids.add(cid)
    for cid in unplaced_ids:
        p = meta.get(cid) or {}
        cap = p.get("geometry_capability", EXACT)
        issues = p.get("issues") or []
        if cap == "UNSUPPORTED":
            reason, code = "当前几何模型暂不支持", "UNSUPPORTED_GEOMETRY"
        elif any((i.get("code") in ("MISSING_DIMENSION", "MISSING_WEIGHT")) for i in issues):
            reason, code = "缺少必要物理数据，无法判断", "DATA_INSUFFICIENT"
        elif result.get("space") and any(
            f.get("cargo_id") == cid for b in result["space"].get("per_bin", [])
            for f in (b.get("unplaced_geometric_fit") or [])
        ):
            reason, code = "求解器未找到可行位置（存在几何试放位）", "SOLVER_NOT_FOUND"
        else:
            reason, code = "当前求解未找到可行位置（未证明绝对不可行）", "SOLVER_NOT_FOUND"
        out.append({"cargo_id": cid, "code": code, "reason": reason})
    return out
