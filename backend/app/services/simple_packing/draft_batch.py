"""Shared sequential draft-batch simulator (dry-run and commit use this only).

One ordered operation list is applied to a single candidate snapshot; each step
is validated against the accumulated result of the previous step (not against
the original hash). The authoritative ``plan_authority`` functions and
``loading.validator`` are the only arithmetic/judgement used here.
"""
from __future__ import annotations

import copy
from typing import Any

from fastapi import HTTPException

from .plan_authority import (
    apply_placement,
    cargo_master,
    derive_supports,
    locate_cargo,
    move_cargo,
    recompute_supports,
    validate_snapshot,
)

ALLOWED_OPS = frozenset({"PLACE", "MOVE", "ROTATE", "UNPLACE", "SETTLE"})
MAX_OPS = 100


def _fail(status: int, code: str, message: str, **extra: Any) -> None:
    detail = {"code": code, "message": message}
    detail.update(extra)
    raise HTTPException(status_code=status, detail=detail)


def _settle_z(snapshot: dict[str, Any], cargo_id: str, slot: int) -> float:
    """Compute the highest legal support plane below the current pose."""
    master = cargo_master(snapshot)
    pkg = next((row for row in master
                if str(row.get("cargo_id") or row.get("package_id")) == cargo_id), None)
    if pkg is None:
        _fail(422, "CARGO_NOT_IN_PLAN", f"{cargo_id} 不属于该 Plan 的货物清单")
    found = locate_cargo(snapshot, cargo_id)
    if found is None:
        _fail(409, "CARGO_NOT_PLACED", f"{cargo_id} 不在柜内，无法执行重力落位")
    coord = found["coord"]
    h = float(pkg["height_mm"])
    l = float(coord["length_mm"])
    w = float(coord["width_mm"])
    x, y, z = float(coord["x"]), float(coord["y"]), float(coord["z"])
    bins = snapshot.get("per_bin") or []
    bin_row = next((b for b in bins if int(b.get("slot", -1)) == int(slot)), None)
    if bin_row is None:
        _fail(422, "SLOT_NOT_IN_PLAN", f"柜位 {slot} 不在该 Plan 中")
    levels = [0.0]
    for other in bin_row.get("coords") or []:
        if str(other.get("cargo_id")) == cargo_id:
            continue
        ox = min(x + l, float(other["x"]) + float(other["length_mm"])) - max(x, float(other["x"]))
        oy = min(y + w, float(other["y"]) + float(other["width_mm"])) - max(y, float(other["y"]))
        top = float(other["z"]) + float(other["height_mm"])
        if ox > 1.0 and oy > 1.0 and top <= z + 1e-6:
            levels.append(top)
    return max(levels)


def _unplace(snapshot: dict[str, Any], cargo_id: str) -> dict[str, Any]:
    found = locate_cargo(snapshot, cargo_id)
    if found is None:
        _fail(409, "CARGO_NOT_PLACED", f"{cargo_id} 当前不在柜内，无需撤回")
    edited = copy.deepcopy(snapshot)
    bin_row = next(b for b in edited["per_bin"] if int(b.get("slot", -1)) == int(found["slot"]))
    bin_row["coords"] = [c for c in (bin_row.get("coords") or [])
                         if str(c.get("cargo_id")) != cargo_id]
    recompute_supports(bin_row["coords"])
    for b in edited["per_bin"]:
        pool = [str(i) for i in (b.get("unplaced") or [])]
        if cargo_id not in pool:
            pool.append(cargo_id)
        b["unplaced"] = pool
        b["placed"] = len(b.get("coords") or [])
    edited["unplaced"] = [str(i) for i in (edited.get("unplaced") or [])]
    if cargo_id not in edited["unplaced"]:
        edited["unplaced"].append(cargo_id)
    edited["placed"] = sum(len(b.get("coords") or []) for b in edited["per_bin"])
    return edited


def _apply_one(snapshot: dict[str, Any], op: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    kind = str(op.get("type") or "").upper()
    cargo_id = str(op.get("cargo_id") or "").strip()
    slot = int(op.get("slot") or 0)
    if not cargo_id:
        _fail(422, "BATCH_CARGO_REQUIRED", "批量操作缺少 cargo_id")
    rotated = bool(op.get("rotated", False))
    x = float(op.get("x") or 0)
    y = float(op.get("y") or 0)
    z = float(op.get("z") or 0)
    if kind == "UNPLACE":
        return _unplace(snapshot, cargo_id), {"type": kind, "cargo_id": cargo_id}
    if kind == "SETTLE":
        z = _settle_z(snapshot, cargo_id, slot)
        kind = "MOVE"
    if kind in ("MOVE", "ROTATE"):
        result = move_cargo(snapshot, cargo_id=cargo_id, to_slot=slot,
                            x=x, y=y, z=z, rotated=rotated,
                            from_slot=op.get("from_slot"))
        return result["snapshot"], {"type": op.get("type"), "cargo_id": cargo_id, "coord": result["coord"]}
    if kind == "PLACE":
        result = apply_placement(snapshot, cargo_id=cargo_id, slot=slot,
                                 x=x, y=y, z=z, rotated=rotated)
        return result["snapshot"], {"type": kind, "cargo_id": cargo_id, "coord": result["coord"]}
    _fail(422, "BATCH_OP_UNSUPPORTED", f"不支持的草稿操作类型：{kind}")


def simulate_batch(base_snapshot: dict[str, Any], operations: list[dict[str, Any]],
                   *, allow_conditional: bool = False) -> dict[str, Any]:
    """Apply all operations in order, validating the cumulative candidate at each step."""
    if not isinstance(operations, list) or not operations:
        _fail(422, "BATCH_OPERATIONS_REQUIRED", "草稿批次至少需要一项操作")
    if len(operations) > MAX_OPS:
        _fail(422, "BATCH_TOO_LARGE", f"单批次最多 {MAX_OPS} 项操作")
    seen_ids: set[str] = set()
    seen_cargo: set[str] = set()
    for index, op in enumerate(operations):
        op_id = str(op.get("op_id") or "").strip()
        if not op_id or op_id in seen_ids:
            _fail(422, "BATCH_OP_ID_INVALID", f"第 {index + 1} 项操作缺少唯一 op_id")
        seen_ids.add(op_id)
        kind = str(op.get("type") or "").upper()
        if kind not in ALLOWED_OPS:
            _fail(422, "BATCH_OP_UNSUPPORTED", f"第 {index + 1} 项操作类型不受支持：{kind}")
        cargo_id = str(op.get("cargo_id") or "").strip()
        if not cargo_id:
            _fail(422, "BATCH_CARGO_REQUIRED", f"第 {index + 1} 项操作缺少 cargo_id")
        seen_cargo.add(cargo_id)

    candidate = copy.deepcopy(base_snapshot)
    step_results: list[dict[str, Any]] = []
    final_verdict: dict[str, Any] = {}
    for index, op in enumerate(operations):
        try:
            candidate, applied = _apply_one(candidate, op)
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {"code": "BATCH_APPLY_FAILED"}
            _fail(422, "DRAFT_BATCH_REJECTED",
                  f"第 {index + 1} 项操作（{op.get('op_id')}）应用失败，整批未写入任何版本",
                  step=index, op_id=op.get("op_id"), reason=detail)
        verdict = validate_snapshot(candidate)
        hard = list(verdict.get("hard_error_codes") or [])
        customer = list(verdict.get("customer_error_codes") or [])
        if hard or (customer and not allow_conditional):
            _fail(422, "DRAFT_BATCH_REJECTED",
                  f"第 {index + 1} 项操作后服务端独立校验未通过，整批未写入任何版本",
                  step=index, op_id=op.get("op_id"),
                  hard_error_codes=hard, customer_error_codes=customer,
                  verdict=verdict)
        applied.update({
            "op_id": op.get("op_id"),
            "step": index,
            "legal": True,
            "hard_error_codes": hard,
            "customer_error_codes": customer,
        })
        step_results.append(applied)
        final_verdict = verdict

    unsupported: list[str] = []
    for bin_row in candidate.get("per_bin") or []:
        coords = list(bin_row.get("coords") or [])
        for coord in coords:
            if float(coord.get("z") or 0) > 1.0 and not derive_supports(coord, coords):
                unsupported.append(str(coord["cargo_id"]))
    unsupported = sorted(set(unsupported))
    return {
        "final_snapshot": candidate,
        "final_verdict": final_verdict,
        "step_results": step_results,
        "unsupported": unsupported,
        "operations_count": len(operations),
    }
