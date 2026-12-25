"""V3.1 双方案装箱 API（默认 shadow，独立于正式装载端点）。"""

from __future__ import annotations

import copy
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.common import envelope
from app.db.session import get_db
from app.models.entities import CustomerRuleProfile, LoadingPlan
from app.services.loading import dual_plan_service as dual
from app.services.loading.plan_hash import compute_plan_hash, verify_plan_hash
from app.services import auth as quote_auth

RESOURCE = Path(__file__).resolve().parents[1] / "resources" / "sample_customer_profile.json"

dual_router = APIRouter(
    prefix="/loading/dual-plans",
    dependencies=[Depends(quote_auth.module_guard("loading"))],
)


class DualPlanRequest(BaseModel):
    rows: list[dict] = Field(default_factory=list)
    packages: list[dict] = Field(min_length=1)
    customer_id: str | None = None
    profile_id: str | None = None
    container_codes: list[str] | None = None
    slots: list[dict | str] | None = None
    strategy_options: dict | None = None
    weight_audit: dict | None = None
    approved_exceptions: list[dict] = Field(default_factory=list)
    attempts: int = Field(default=3, ge=1, le=8)
    mode: str = "shadow"


class DualPlanSaveRequest(DualPlanRequest):
    name: str = Field(min_length=1, max_length=255)
    source_file_id: str | None = None


def _profile_and_version(db: Session, payload: DualPlanRequest) -> tuple[dict[str, Any], int | None, str | None]:
    if payload.profile_id:
        row = db.get(CustomerRuleProfile, payload.profile_id)
        if row is None:
            raise HTTPException(status_code=404, detail={"code": "PROFILE_NOT_FOUND"})
        profile = {
            "name": row.name, "aliases": json.loads(row.aliases_json or "[]"),
            "defaults": json.loads(row.defaults_json or "{}"),
            "rules": json.loads(row.rules_json or "[]"),
            "objectives": json.loads(row.objectives_json or "[]"),
        }
        return profile, row.version, row.id
    data = json.loads(RESOURCE.read_text(encoding="utf-8"))
    return data, None, None


def _run(payload: DualPlanRequest, db: Session) -> dict[str, Any]:
    profile, version, profile_id = _profile_and_version(db, payload)
    try:
        return dual.build_dual_plan(
            rows=payload.rows, packages=payload.packages, profile=profile,
            container_codes=payload.container_codes, slots=payload.slots,
            strategy_options=payload.strategy_options, weight_audit=payload.weight_audit,
            approved_exceptions=payload.approved_exceptions,
            attempts=payload.attempts, mode=payload.mode,
        )
    except dual.DualPlanError as exc:
        raise HTTPException(status_code=422, detail={
            "code": exc.code, "message": exc.message, **exc.details}) from exc


@dual_router.post("/solve")
def solve_dual(request: Request, payload: DualPlanRequest,
               db: Session = Depends(get_db),
               _user=Depends(quote_auth.optional_write)):
    result = _run(payload, db)
    return envelope(request, {
        "pair_id": result["pair_id"],
        "mode": result["mode"],
        "strict": result["strict"],
        "evaluation": result["evaluation"],
        "base_summaries": result["base_summaries"],
        "comparison": result["comparison"],
        "verification": result["verification"],
        "applied_exceptions": result["applied_exceptions"],
        "rule_snapshots_equal": result["rule_snapshots_equal"],
        "original_rule_snapshot_hash": result["original_rule_snapshot_hash"],
        "adjusted_rule_snapshot_hash": result["adjusted_rule_snapshot_hash"],
    })


@dual_router.post("", status_code=201)
def save_dual(request: Request, payload: DualPlanSaveRequest,
              db: Session = Depends(get_db),
              _user=Depends(quote_auth.optional_write)):
    result = _run(payload, db)
    profile, version, profile_id = _profile_and_version(db, payload)
    now = datetime.now(timezone.utc)
    records = []
    for kind, plan, profile_snapshot in (
        (dual.PLAN_KIND_STRICT, result["strict"], profile),
        (dual.PLAN_KIND_EVALUATION, result["evaluation"],
         json.loads(json.dumps(result["evaluation"].get("rule_snapshot") or profile))),
    ):
        plan = copy.deepcopy(plan)
        # 保存时服务端重算，和详情/导出时同一口径；plan_kind 由 plan 自推导进 context。
        plan["plan_hash"] = compute_plan_hash(plan)
        check = verify_plan_hash(plan)
        if check["status"] != "MATCH":
            raise HTTPException(status_code=409, detail={
                "code": "PLAN_HASH_MISMATCH", "check": check})
        record = LoadingPlan(
            id=str(uuid.uuid4()),
            name=f"{payload.name} · {'严格规则方案' if kind == dual.PLAN_KIND_STRICT else '装满优先调整方案'}",
            customer_id=payload.customer_id,
            source_file_id=payload.source_file_id,
            container_code=(plan.get("container") or {}).get("code") or "20GP",
            status=plan.get("status") or "NOT_ENOUGH_DATA",
            input_json=json.dumps({
                "dual_pair_id": result["pair_id"],
                "plan_kind": kind,
                "approval_status": plan.get("approval_status"),
                "report_html": result["report_html"],
                "base_summaries": result["base_summaries"],
                "comparison": result["comparison"],
                "verification": result["verification"],
                "applied_exceptions": result["applied_exceptions"],
                "rule_snapshots_equal": result["rule_snapshots_equal"],
                "source_request": {
                    "customer_id": payload.customer_id,
                    "profile_id": profile_id,
                    "container_codes": payload.container_codes,
                    "mode": payload.mode,
                    "attempts": payload.attempts,
                },
            }, ensure_ascii=False, default=str),
            plan_json=json.dumps(plan, ensure_ascii=False, default=str),
            plan_hash=plan["plan_hash"],
            customer_profile_id=profile_id,
            customer_profile_version=version,
            customer_profile_snapshot_json=json.dumps(profile_snapshot, ensure_ascii=False, default=str),
            conditions_json=json.dumps(plan.get("conditions") or [], ensure_ascii=False, default=str),
            slots_json=json.dumps((plan.get("container") or {}), ensure_ascii=False, default=str),
            revision=1,
            created_at=now,
            updated_at=now,
        )
        db.add(record)
        records.append(record)
    db.commit()
    for record in records:
        db.refresh(record)
    return envelope(request, {
        "pair_id": result["pair_id"],
        "plans": [{
            "plan_id": r.id, "plan_kind": json.loads(r.input_json)["plan_kind"],
            "plan_hash": r.plan_hash, "status": r.status,
            "approval_status": json.loads(r.input_json)["approval_status"],
        } for r in records],
        "hashes_differ": records[0].plan_hash != records[1].plan_hash,
        "rule_snapshots_equal": result["rule_snapshots_equal"],
        "comparison": result["comparison"],
    })


def _load_pair(db: Session, plan_id: str) -> tuple[LoadingPlan, list[LoadingPlan]]:
    source = db.get(LoadingPlan, plan_id)
    if source is None:
        raise HTTPException(status_code=404, detail={"code": "PLAN_NOT_FOUND"})
    try:
        pair_id = json.loads(source.input_json or "{}").get("dual_pair_id")
    except json.JSONDecodeError:
        pair_id = None
    if not pair_id:
        raise HTTPException(status_code=404, detail={
            "code": "NOT_DUAL_PLAN", "message": "该方案不是双方案评估记录"})
    rows = db.execute(select(LoadingPlan).order_by(LoadingPlan.created_at.desc()).limit(500)).scalars().all()
    pair = [r for r in rows
            if json.loads(r.input_json or "{}").get("dual_pair_id") == pair_id]
    return source, pair


@dual_router.get("/{plan_id}")
def get_dual(request: Request, plan_id: str, db: Session = Depends(get_db)):
    source, pair = _load_pair(db, plan_id)
    payloads = []
    for record in pair:
        plan = json.loads(record.plan_json or "{}")
        check = verify_plan_hash(plan)
        info = json.loads(record.input_json or "{}")
        payloads.append({
            "plan_id": record.id,
            "plan_kind": info.get("plan_kind"),
            "status": record.status,
            "plan": plan,
            "plan_hash_check": check,
            "approval_status": info.get("approval_status"),
            "created_at": record.created_at.isoformat() if record.created_at else None,
        })
    info = json.loads(source.input_json or "{}")
    return envelope(request, {
        "pair_id": info.get("dual_pair_id"),
        "plans": payloads,
        "base_summaries": info.get("base_summaries"),
        "comparison": info.get("comparison"),
        "verification": info.get("verification"),
        "applied_exceptions": info.get("applied_exceptions"),
    })


@dual_router.get("/{plan_id}/report")
def dual_report(plan_id: str, db: Session = Depends(get_db)):
    from fastapi.responses import HTMLResponse
    source, _pair = _load_pair(db, plan_id)
    info = json.loads(source.input_json or "{}")
    html_text = info.get("report_html") or "<html><body>报告缺失</body></html>"
    return HTMLResponse(content=html_text, media_type="text/html; charset=utf-8")
