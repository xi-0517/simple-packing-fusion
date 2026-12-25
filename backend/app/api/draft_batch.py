"""Shared atomic draft-batch preview/commit API (PC + mini program).

Contract (V1 task book §4.2):
  * preview and commit run the exact same ``simulate_batch`` sequential logic;
  * preview is a pure dry-run (no DB write) and returns the candidate head hash;
  * commit appends ONE new V351 version in a single database transaction;
  * ``expected_plan_hash`` guards stale heads; ``operation_id`` is a stable
    idempotency key (same key + same body replays the same result; same key +
    different body returns 409 OPERATION_ID_CONFLICT);
  * the authoritative Validator recomputes every step; no client-supplied
    verdict or ``delivery_eligible`` flag is ever accepted.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.common import envelope
from app.db.session import Base, get_db
from app.models.draft_batch import DraftBatchReceipt
from app.services.auth import service as quote_auth
from app.services.auth.ownership import require_plan_owner
from app.services.simple_packing.draft_batch import MAX_OPS, simulate_batch
from app.services.simple_packing.v351_plan_lifecycle import (
    ARCHIVED,
    DRAFT,
    _append,
    _get,
    state_allows,
    to_dict,
)

draft_batch_router = APIRouter(prefix="/loading/simple-packing")


class BatchOperationIn(BaseModel):
    op_id: str = Field(min_length=1, max_length=64)
    type: str = Field(min_length=1, max_length=16)  # PLACE|MOVE|ROTATE|UNPLACE|SETTLE
    cargo_id: str = Field(min_length=1, max_length=128)
    slot: int = 0
    from_slot: int | None = None
    x: float = 0
    y: float = 0
    z: float = 0
    rotated: bool = False


class DraftBatchIn(BaseModel):
    operation_id: str = Field(min_length=8, max_length=64)
    expected_plan_hash: str = Field(min_length=16, max_length=64)
    operations: list[BatchOperationIn] = Field(min_length=1, max_length=MAX_OPS)
    operator: str | None = None
    note: str | None = None
    allow_conditional: bool = False


def _request_digest(plan_id: str, payload: DraftBatchIn) -> str:
    body = {
        "plan_id": plan_id,
        "operation_id": payload.operation_id,
        "expected_plan_hash": payload.expected_plan_hash,
        "operations": [op.model_dump() for op in payload.operations],
        "operator": payload.operator,
        "note": payload.note,
        "allow_conditional": payload.allow_conditional,
    }
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _operator(user: Any, supplied: str | None) -> str | None:
    if user is not None:
        name = getattr(user, "username", None) or getattr(user, "display_name", None)
        if name and str(name).strip():
            return str(name).strip()
    return (supplied or "").strip() or None


def _load_current(db, plan_id: str):
    current = _get(db, plan_id)
    if current.state == ARCHIVED:
        raise HTTPException(409, {"code": "PLAN_ARCHIVED", "message": "已归档版本不可编辑"})
    return current


@draft_batch_router.post(
    "/v351/plans/{plan_id}/draft-batch/preview",
    dependencies=[Depends(quote_auth.module_guard("simple-packing")), Depends(require_plan_owner)],
)
def preview_draft_batch(plan_id: str, payload: DraftBatchIn, request: Request,
                        user: Any = Depends(quote_auth.get_optional_user)):
    """Dry-run: identical sequential simulation to commit, zero DB writes."""
    db = next(get_db())
    try:
        current = _load_current(db, plan_id)
        if payload.expected_plan_hash != current.plan_hash:
            raise HTTPException(409, {
                "code": "PLAN_HASH_STALE",
                "message": "该方案已被其他操作更新，请刷新后重试",
                "current_plan_hash": current.plan_hash,
            })
        base = json.loads(current.snapshot_json)
        sim = simulate_batch(base, [op.model_dump() for op in payload.operations],
                             allow_conditional=payload.allow_conditional)
        from app.services.simple_packing.v351_plan_lifecycle import plan_hash
        return envelope(request, {
            "dry_run": True,
            "plan_id": current.id,
            "parent_plan_hash": current.plan_hash,
            "candidate_plan_hash": plan_hash(sim["final_snapshot"]),
            "operation_id": payload.operation_id,
            "verdict": sim["final_verdict"],
            "step_results": sim["step_results"],
            "unsupported": sim["unsupported"],
            "operations_count": sim["operations_count"],
        })
    finally:
        db.close()


@draft_batch_router.post(
    "/v351/plans/{plan_id}/draft-batch/commit",
    dependencies=[Depends(quote_auth.module_guard("simple-packing")), Depends(require_plan_owner)],
)
def commit_draft_batch(plan_id: str, payload: DraftBatchIn, request: Request,
                       user: Any = Depends(quote_auth.get_optional_user)):
    """Commit the entire operation list as ONE new V351 version in ONE transaction."""
    db = next(get_db())
    try:
        Base.metadata.create_all(bind=db.get_bind(), tables=[DraftBatchReceipt.__table__], checkfirst=True)
        current = _load_current(db, plan_id)
        digest = _request_digest(plan_id, payload)
        replay = (db.query(DraftBatchReceipt)
                  .filter(DraftBatchReceipt.case_key == current.case_key,
                          DraftBatchReceipt.operation_id == payload.operation_id)
                  .first())
        if replay is not None:
            if replay.request_digest != digest:
                raise HTTPException(409, {
                    "code": "OPERATION_ID_CONFLICT",
                    "message": "该 operation_id 已用于不同请求体，拒绝重放",
                })
            replayed = _get(db, replay.plan_id)
            data = to_dict(replayed)
            data.update({
                "dry_run": False, "replayed": True,
                "operation_id": payload.operation_id,
                "verdict": json.loads(replayed.validation_json or "{}"),
                "unsupported": [],
                "step_results": [],
            })
            return envelope(request, data)

        if payload.expected_plan_hash != current.plan_hash:
            raise HTTPException(409, {
                "code": "PLAN_HASH_STALE",
                "message": "该方案已被其他操作更新，请刷新后重试",
                "current_plan_hash": current.plan_hash,
            })
        if state_allows(current.state, DRAFT) is False:
            raise HTTPException(409, {
                "code": "ILLEGAL_TRANSITION",
                "message": f"不允许从 {current.state} 转为草稿",
            })
        base = json.loads(current.snapshot_json)
        sim = simulate_batch(base, [op.model_dump() for op in payload.operations],
                             allow_conditional=payload.allow_conditional)
        note = payload.note or f"批量草稿提交：{sim['operations_count']} 项操作"
        row = _append(
            db,
            case_key=current.case_key,
            state=DRAFT,
            snapshot=sim["final_snapshot"],
            previous_hash=current.plan_hash,
            parent_id=current.id,
            algorithm=current.algorithm,
            solver_version=current.solver_version,
            rule_version=current.rule_version,
            container_version=current.container_version,
            validation=sim["final_verdict"],
            operator=_operator(user, payload.operator),
            note=note,
            delivery_eligible=False,
            op="BATCH_DRAFT",
            operation_id=payload.operation_id,
        )
        from app.models.entities import uid
        db.add(DraftBatchReceipt(
            id=uid(),
            case_key=current.case_key,
            operation_id=payload.operation_id,
            request_digest=digest,
            plan_id=row.id,
            plan_hash=row.plan_hash,
        ))
        db.commit()
        data = to_dict(row)
        data.update({
            "dry_run": False,
            "replayed": False,
            "operation_id": payload.operation_id,
            "verdict": sim["final_verdict"],
            "step_results": sim["step_results"],
            "unsupported": sim["unsupported"],
            "operations_count": sim["operations_count"],
        })
        return envelope(request, data)
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
