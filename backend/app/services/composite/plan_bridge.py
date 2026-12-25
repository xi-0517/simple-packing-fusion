"""Composite Loading Unit <-> V3.5.1 plan lifecycle bridge.

* Preview runs the server-authoritative ``plan_authority.validate_snapshot``
  over the expanded snapshot and writes NOTHING.
* Commit appends a new DRAFT version through ``v351_plan_lifecycle.retarget``
  (expected-hash optimistic lock + operation_id idempotency + append-only).
* Any validation failure happens before a single row is flushed, so the caller
  ends with zero writes.
"""
from __future__ import annotations

import copy
import json
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.rule_v2 import CompositeUnit
from app.models.v351_plan import V351PlanVersion
from app.services.simple_packing import v351_plan_lifecycle as lifecycle


def _fail(status: int, code: str, message: str, **extra: Any) -> None:
    detail = {"code": code, "message": message}
    detail.update(extra)
    raise HTTPException(status_code=status, detail=detail)


def _loads(value: str | None, default: Any) -> Any:
    try:
        return json.loads(value) if value else default
    except (TypeError, ValueError):
        return default


def _plan_cargo_master(snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rows = snapshot.get("cargo_packages")
    if not isinstance(rows, list) or not rows:
        _fail(422, "PLAN_CARGO_DATA_MISSING",
              "该 Plan 快照未保存货物清单，服务端无法展开组合成员并进行校验")
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        cid = str(row.get("cargo_id") or row.get("package_id") or "").strip()
        if cid:
            out[cid] = row
    return out


def _member_coords(state: dict[str, Any], master: dict[str, dict[str, Any]],
                   *, slot_index: int) -> list[dict[str, Any]]:
    kind = state.get("composite_kind")
    members = state.get("members") or []
    if not members:
        _fail(422, "UNITIZED_NOT_PLACEABLE_WITHOUT_MEMBERS",
              "该组合单元没有登记成员，无法展开为计划坐标；请在单元内绑定成员后再提交计划")
    missing = [m["cargo_id"] for m in members if m["cargo_id"] not in master]
    if missing:
        _fail(422, "PLAN_CARGO_NOT_IN_MASTER",
              "组合成员不在该 Plan 的货物清单中，无法展开为正式坐标",
              cargo_ids=missing[:20])
    origin = state.get("origin") or {"x": 0.0, "y": 0.0, "z": 0.0}
    coords: list[dict[str, Any]] = []
    for m in members:
        pkg = master[m["cargo_id"]]
        m_len, m_wid, m_hgt = float(pkg.get("length_mm") or 0), float(pkg.get("width_mm") or 0), float(pkg.get("height_mm") or 0)
        if (abs(m_len - float(m["length_mm"])) > 1.0 or abs(m_wid - float(m["width_mm"])) > 1.0
                or abs(m_hgt - float(m["height_mm"])) > 1.0):
            _fail(422, "PLAN_CARGO_DIM_MISMATCH",
                  f"成员 {m['cargo_id']} 尺寸与 Plan 货物主数据不一致",
                  cargo_id=m["cargo_id"])
        local = m.get("local") or {}
        rot = int(m.get("rotation") or 0) % 360
        rotated = rot in (90, 270)
        coords.append({
            "cargo_id": m["cargo_id"],
            "slot": slot_index,
            "x": round(float(origin.get("x", 0)) + float(local.get("x", 0)), 3),
            "y": round(float(origin.get("y", 0)) + float(local.get("y", 0)), 3),
            "z": round(float(origin.get("z", 0)) + float(local.get("z", 0)), 3),
            "length_mm": m_len,
            "width_mm": m_wid,
            "height_mm": m_hgt,
            "rotated": rotated,
            "tier": int(m.get("tier") or 0),
            "mass_basis": "gross",
            "mass_kg": float(pkg.get("gross_weight_kg") or pkg.get("weight_kg") or m.get("weight_kg") or 0),
        })
    return coords


def build_plan_snapshot(
    snapshot: dict[str, Any], state: dict[str, Any], *,
    slot_index: int = 0, content_hash: str, version: int, op_type: str,
) -> dict[str, Any]:
    new = copy.deepcopy(snapshot)
    master = _plan_cargo_master(new)
    coords = _member_coords(state, master, slot_index=slot_index)
    member_ids = [m["cargo_id"] for m in state.get("members") or []]

    per_bin = new.get("per_bin")
    if not isinstance(per_bin, list) or not per_bin:
        _fail(422, "PLAN_HAS_NO_BINS", "该 Plan 没有任何柜位记录，无法写入组合坐标")
    target = next((b for b in per_bin if int(b.get("slot", -1)) == slot_index), None)
    if target is None:
        proto = copy.deepcopy(per_bin[0])
        proto["slot"] = slot_index
        proto["coords"] = []
        proto["unplaced"] = []
        proto["placed"] = 0
        per_bin.append(proto)
        target = proto
    # Remove these members from every bin (placed or unplaced) before placing.
    for b in per_bin:
        b["coords"] = [c for c in (b.get("coords") or []) if str(c.get("cargo_id")) not in set(member_ids)]
        b["unplaced"] = [u for u in (b.get("unplaced") or []) if str(u) not in set(member_ids)]
        b["placed"] = len(b["coords"])
        if "unplaced_count" in b:
            b["unplaced_count"] = len(b["unplaced"])
    target["coords"] = list(target.get("coords") or []) + coords
    target["placed"] = len(target["coords"])

    entries = new.get("composite_units")
    if not isinstance(entries, list):
        entries = []
    entries = [e for e in entries if not (isinstance(e, dict)
                                          and e.get("composite_id") == state.get("composite_id"))]
    entries.append({
        "composite_id": state.get("composite_id"),
        "composite_kind": state.get("composite_kind"),
        "version": version,
        "content_hash": content_hash,
        "op_type": op_type,
        "envelope": state.get("envelope"),
        "origin": state.get("origin"),
        "member_ids": member_ids,
        "slot": slot_index,
    })
    new["composite_units"] = entries
    return new


def _prepare(db: Session, state: dict[str, Any], data: dict[str, Any], *,
             new_version: int, content_hash: str, op_type: str):
    plan_id = str(data.get("plan_id") or "").strip()
    if not plan_id:
        _fail(422, "PLAN_ID_REQUIRED", "关联计划时必须提供 plan_id")
    plan = db.get(V351PlanVersion, plan_id)
    if plan is None:
        _fail(404, "PLAN_NOT_FOUND", f"方案 {plan_id} 不存在", plan_id=plan_id)
    expected = str(data.get("expected_plan_hash") or "").strip()
    if not expected:
        _fail(422, "EXPECTED_PLAN_HASH_REQUIRED",
              "必须提供 expected_plan_hash 以声明所编辑的计划版本")
    if expected != plan.plan_hash:
        _fail(409, "PLAN_HASH_STALE",
              "该方案已被其他操作更新，请刷新后重试",
              current_plan_hash=plan.plan_hash)
    if getattr(plan, "state", "") == "ARCHIVED_PLAN":
        _fail(409, "CANNOT_EDIT_ARCHIVED_PLAN", "已归档方案不可直接编辑")
    snapshot = _loads(plan.snapshot_json, {})
    slot_index = int(data.get("slot", data.get("slot_index", 0)) or 0)
    new_snapshot = build_plan_snapshot(
        snapshot, state, slot_index=slot_index, content_hash=content_hash,
        version=new_version, op_type=op_type,
    )
    from app.services.simple_packing.plan_authority import validate_snapshot
    verdict = validate_snapshot(new_snapshot)
    snapshot_hash = lifecycle.plan_hash(new_snapshot)
    return plan, new_snapshot, verdict, snapshot_hash


def preview_or_commit(
    db: Session, unit: CompositeUnit, old_state: dict[str, Any],
    new_state: dict[str, Any], data: dict[str, Any], *,
    operator: str | None, new_version: int, commit_plan: bool,
    op_type: str, operation_id: str,
) -> dict[str, Any]:
    """Validate against the plan; return preview or a deferred-commit marker."""
    content_hash = data.get("_content_hash") or _state_hash(new_state)
    plan, new_snapshot, verdict, snapshot_hash = _prepare(
        db, new_state, data, new_version=new_version, content_hash=content_hash,
        op_type=op_type,
    )
    base = {
        "plan_id": plan.id,
        "plan_state": plan.state,
        "expected_plan_hash": str(data.get("expected_plan_hash")),
        "snapshot_hash": snapshot_hash,
        "validator_verdict": verdict,
        "member_placements": len(new_state.get("members") or []),
        "is_authoritative": True,
        "authority": "loading.validator.validate via plan_authority.validate_snapshot",
        "delivery_eligible": bool(verdict.get("delivery_eligible")),
    }
    if not commit_plan:
        return {**base, "mode": "PREVIEW", "persisted": False, "preview": True}
    op_plan_id = f"CMP:{operation_id}"
    existing = (db.query(V351PlanVersion)
                .filter(V351PlanVersion.case_key == plan.case_key,
                        V351PlanVersion.operation_id == op_plan_id).first())
    if existing is not None:
        return {
            **base, "mode": "COMMITTED", "persisted": True,
            "idempotent_plan_replay": True,
            "plan_version_id": existing.id, "revision": existing.revision,
            "plan_hash": existing.plan_hash,
        }
    return {**base, "mode": "PREVIEW_DEFERRED", "persisted": False}


def commit_plan(
    db: Session, unit: CompositeUnit, new_state: dict[str, Any], data: dict[str, Any], *,
    operator: str | None, new_version: int, op_type: str, operation_id: str,
    content_hash: str,
) -> dict[str, Any]:
    """Append the DRAFT plan version (retarget commits the shared session)."""
    plan, new_snapshot, verdict, snapshot_hash = _prepare(
        db, new_state, data, new_version=new_version, content_hash=content_hash,
        op_type=op_type,
    )
    op_plan_id = f"CMP:{operation_id}"
    existing = (db.query(V351PlanVersion)
                .filter(V351PlanVersion.case_key == plan.case_key,
                        V351PlanVersion.operation_id == op_plan_id).first())
    if existing is not None:
        return {
            "mode": "COMMITTED", "persisted": True, "idempotent_plan_replay": True,
            "plan_id": plan.id, "plan_state": existing.state,
            "plan_version_id": existing.id, "revision": existing.revision,
            "plan_hash": existing.plan_hash, "snapshot_hash": snapshot_hash,
            "validator_verdict": verdict, "delivery_eligible": bool(existing.delivery_eligible),
            "expected_plan_hash": str(data.get("expected_plan_hash")),
            "is_authoritative": True,
            "authority": "loading.validator.validate via plan_authority.validate_snapshot",
        }
    row = lifecycle.retarget(
        db, plan_id=plan.id, snapshot=new_snapshot, validation=verdict,
        operator=operator,
        note=f"组合单元 {unit.id} v{new_version} {op_type}",
        operation_id=op_plan_id,
        expected_hash=str(data.get("expected_plan_hash")),
    )
    return {
        "mode": "COMMITTED", "persisted": True,
        "plan_id": plan.id, "plan_state": row.state,
        "plan_version_id": row.id, "revision": row.revision,
        "plan_hash": row.plan_hash, "previous_plan_hash": plan.plan_hash,
        "snapshot_hash": snapshot_hash, "validator_verdict": verdict,
        "delivery_eligible": bool(row.delivery_eligible),
        "expected_plan_hash": str(data.get("expected_plan_hash")),
        "is_authoritative": True,
        "authority": "loading.validator.validate via plan_authority.validate_snapshot",
        "idempotent_plan_replay": False,
    }


def _state_hash(state: dict[str, Any]) -> str:
    from app.services.composite.service import _state_hash as service_hash
    return service_hash(state)
