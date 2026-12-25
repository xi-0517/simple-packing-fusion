"""Expert Knowledge Library and historical case feedback (CR-01 A3/A4).

Hard rules of this module:

* An expert entry starts as DRAFT, needs explicit confirmation before it can be
  proposed, and can only ever be promoted to SOFT or ADVISORY.  Promoting to
  HARD is refused with ``EXPERT_CANNOT_BE_HARD`` — a formally validated rule
  with evidence must be created through the rule lifecycle instead.
* A historical packing case can only produce *pending review suggestions*.
  Nothing here writes to ``rc2_rules``.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.rule_v2 import (
    Rc2CaseRecord,
    Rc2ExpertEntry,
    Rc2ExpertSuggestion,
)
from app.services.rule_v2 import engine

EXPERT_STATUSES = ("DRAFT", "PROPOSED", "VALIDATED", "APPROVED", "REJECTED")
PROMOTABLE_SEVERITIES = ("SOFT", "ADVISORY")


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _loads(value: str | None, default: Any) -> Any:
    try:
        return json.loads(value) if value else default
    except (TypeError, ValueError):
        return default


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def expert_view(row: Rc2ExpertEntry) -> dict[str, Any]:
    return {
        "id": row.id,
        "title": row.title,
        "cargo_types": _loads(row.cargo_types_json, []),
        "scenario": row.scenario,
        "description": row.description,
        "recommended_action": row.recommended_action,
        "success_cases": _loads(row.success_cases_json, []),
        "failure_cases": _loads(row.failure_cases_json, []),
        "evidence_refs": _loads(row.evidence_refs_json, []),
        "status": row.status,
        "severity_hint": row.severity_hint,
        "confirmed_by": row.confirmed_by,
        "confirmed_at": row.confirmed_at.isoformat() if row.confirmed_at else None,
        "version": row.version,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def create_expert_entry(db: Session, data: dict[str, Any], operator: str | None) -> Rc2ExpertEntry:
    title = str(data.get("title") or "").strip()
    if not title:
        raise HTTPException(422, detail={"code": "EXPERT_TITLE_REQUIRED", "message": "经验标题不能为空"})
    if not str(data.get("description") or "").strip():
        raise HTTPException(422, detail={"code": "EXPERT_DESCRIPTION_REQUIRED",
                                         "message": "经验描述不能为空"})
    severity = str(data.get("severity_hint") or "ADVISORY").upper()
    if severity not in ("SOFT", "ADVISORY"):
        raise HTTPException(422, detail={
            "code": "EXPERT_CANNOT_BE_HARD",
            "message": "未经验证的师傅经验只能作为 SOFT 或 ADVISORY，不得声明为 HARD/CONDITIONAL",
            "severity_hint": severity,
        })
    row = Rc2ExpertEntry(
        title=title,
        cargo_types_json=_dumps(data.get("cargo_types") or []),
        scenario=str(data.get("scenario") or ""),
        description=str(data.get("description") or ""),
        recommended_action=str(data.get("recommended_action") or ""),
        success_cases_json=_dumps(data.get("success_cases") or []),
        failure_cases_json=_dumps(data.get("failure_cases") or []),
        evidence_refs_json=_dumps(data.get("evidence_refs") or []),
        status="DRAFT",
        severity_hint=severity,
        created_by=operator,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def confirm_expert_entry(db: Session, entry_id: str, *, confirmed_by: str,
                         status: str = "VALIDATED",
                         evidence_refs: list[str] | None = None,
                         success_cases: list[dict] | None = None) -> Rc2ExpertEntry:
    row = db.get(Rc2ExpertEntry, entry_id)
    if row is None:
        raise HTTPException(404, detail={"code": "EXPERT_NOT_FOUND", "message": "找不到经验条目"})
    if not confirmed_by.strip():
        raise HTTPException(422, detail={"code": "EXPERT_CONFIRMER_REQUIRED",
                                         "message": "必须记录确认人"})
    target = status.upper()
    if target not in EXPERT_STATUSES:
        raise HTTPException(422, detail={"code": "EXPERT_STATUS_INVALID", "message": "无效经验状态"})
    if evidence_refs:
        merged = list(_loads(row.evidence_refs_json, [])) + [str(r) for r in evidence_refs]
        row.evidence_refs_json = _dumps(merged)
    if success_cases:
        merged_cases = list(_loads(row.success_cases_json, [])) + list(success_cases)
        row.success_cases_json = _dumps(merged_cases)
    if target == "APPROVED" and not (_loads(row.evidence_refs_json, [])
                                     or _loads(row.success_cases_json, [])):
        raise HTTPException(422, detail={
            "code": "EXPERT_EVIDENCE_REQUIRED",
            "message": "升级为 APPROVED 前必须关联成功案例或证据编号",
        })
    row.status = target
    row.confirmed_by = confirmed_by.strip()
    row.confirmed_at = _now()
    row.version += 1
    db.commit()
    db.refresh(row)
    return row


def promote_expert_entry(db: Session, entry_id: str, *, severity: str,
                         operator: str | None) -> Rc2ExpertEntry:
    """Mark an APPROVED expert entry as a proposal ready for rule authoring."""
    row = db.get(Rc2ExpertEntry, entry_id)
    if row is None:
        raise HTTPException(404, detail={"code": "EXPERT_NOT_FOUND", "message": "找不到经验条目"})
    target = str(severity or "").upper()
    if target not in PROMOTABLE_SEVERITIES:
        raise HTTPException(422, detail={
            "code": "EXPERT_CANNOT_BE_HARD",
            "message": "经验规则只能提升为 SOFT 或 ADVISORY；升级为 HARD 必须走正式规则验证流程",
        })
    if row.status != "APPROVED":
        raise HTTPException(409, detail={
            "code": "EXPERT_NOT_APPROVED",
            "message": "经验条目需先经确认人审核为 APPROVED",
            "status": row.status,
        })
    row.severity_hint = target
    row.version += 1
    db.commit()
    db.refresh(row)
    return row


def list_expert_entries(db: Session, status: str | None = None) -> list[Rc2ExpertEntry]:
    q = db.query(Rc2ExpertEntry)
    if status:
        q = q.filter(Rc2ExpertEntry.status == status.upper())
    return q.order_by(Rc2ExpertEntry.created_at.desc()).all()


# ---------------------------------------------------------------------------
# historical case feedback
# ---------------------------------------------------------------------------

def case_view(row: Rc2CaseRecord) -> dict[str, Any]:
    return {
        "id": row.id,
        "case_key": row.case_key,
        "source": row.source,
        "original_plan": _loads(row.original_plan_json, {}),
        "final_plan": _loads(row.final_plan_json, {}),
        "manual_changes": _loads(row.manual_changes_json, []),
        "unplaced_reasons": _loads(row.unplaced_reasons_json, []),
        "triggered_rules": _loads(row.triggered_rules_json, []),
        "validator_result": _loads(row.validator_result_json, {}),
        "user_feedback": row.user_feedback,
        "verification_status": row.verification_status,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def create_case_record(db: Session, data: dict[str, Any]) -> Rc2CaseRecord:
    case_key = str(data.get("case_key") or "").strip()
    if not case_key:
        raise HTTPException(422, detail={"code": "CASE_KEY_REQUIRED", "message": "case_key 不能为空"})
    row = Rc2CaseRecord(
        case_key=case_key,
        source=str(data.get("source") or "MANUAL"),
        original_plan_json=_dumps(data.get("original_plan") or {}),
        final_plan_json=_dumps(data.get("final_plan") or {}),
        manual_changes_json=_dumps(data.get("manual_changes") or []),
        unplaced_reasons_json=_dumps(data.get("unplaced_reasons") or []),
        triggered_rules_json=_dumps(data.get("triggered_rules") or []),
        validator_result_json=_dumps(data.get("validator_result") or {}),
        user_feedback=data.get("user_feedback"),
        verification_status=str(data.get("verification_status") or "UNVERIFIED").upper(),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def suggestion_view(row: Rc2ExpertSuggestion) -> dict[str, Any]:
    return {
        "id": row.id,
        "case_id": row.case_id,
        "title": row.title,
        "description": row.description,
        "evidence": _loads(row.evidence_json, []),
        "status": row.status,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def derive_suggestions(db: Session, case_id: str) -> list[Rc2ExpertSuggestion]:
    """Create PENDING_REVIEW suggestions from manual edits / unplaced reasons."""
    case = db.get(Rc2CaseRecord, case_id)
    if case is None:
        raise HTTPException(404, detail={"code": "CASE_NOT_FOUND", "message": "找不到案例记录"})
    changes = _loads(case.manual_changes_json, [])
    unplaced = _loads(case.unplaced_reasons_json, [])
    out: list[Rc2ExpertSuggestion] = []
    if changes:
        out.append(Rc2ExpertSuggestion(
            case_id=case.id,
            title=f"案例 {case.case_key}：人工调整可能形成经验候选",
            description=f"共记录 {len(changes)} 处人工调整，建议整理为经验条目并经人工审核。",
            evidence_json=_dumps([{"kind": "manual_changes", "count": len(changes)}]),
            status="PENDING_REVIEW",
        ))
    if unplaced:
        out.append(Rc2ExpertSuggestion(
            case_id=case.id,
            title=f"案例 {case.case_key}：反复出现的未装原因值得评估",
            description=f"记录 {len(unplaced)} 条未装原因，可评估是否形成软约束或提示。",
            evidence_json=_dumps([{"kind": "unplaced_reasons", "count": len(unplaced)}]),
            status="PENDING_REVIEW",
        ))
    for row in out:
        db.add(row)
    if out:
        db.commit()
        for row in out:
            db.refresh(row)
    return out
