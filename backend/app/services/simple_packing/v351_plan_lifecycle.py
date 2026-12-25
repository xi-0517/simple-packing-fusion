"""V3.5.1 Gate 5 — professional plan lifecycle service.

Append-only version state machine.  No existing plan row is ever updated in
place; the original AUTO plan stays untouched.  VALIDATED_PLAN is deliberately
NOT equal to DELIVERY_ELIGIBLE.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.v351_plan import V351PlanVersion

AUTO = "AUTO_PLAN"
DRAFT = "DRAFT_PLAN"
VALIDATED = "VALIDATED_PLAN"
CONFIRMED = "CONFIRMED_PLAN"
ARCHIVED = "ARCHIVED_PLAN"

ALLOWED = {
    AUTO: {VALIDATED, DRAFT, ARCHIVED},
    DRAFT: {VALIDATED, DRAFT, ARCHIVED},
    VALIDATED: {CONFIRMED, DRAFT, ARCHIVED},
    CONFIRMED: {DRAFT, ARCHIVED},
    ARCHIVED: set(),
}


def plan_hash(snapshot: dict[str, Any]) -> str:
    canonical = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _fail(status: int, code: str, message: str, **extra: Any) -> None:
    """Raise a structured business error.

    Gate 1R / N-4: before this every lifecycle error was raised as
    ``HTTPException(status, "SOME_CODE: context")``.  The app-level handler only
    preserves ``detail`` when it is a dict carrying ``code``, so all of them were
    collapsed into ``HTTP_ERROR`` and the front end had to do fragile prefix
    matching on a free-form message.  Every branch below now raises the same
    shape as ``plan_authority._fail``: ``{"code", "message", ...context}``.
    """
    detail = {"code": code, "message": message}
    detail.update(extra)
    raise HTTPException(status_code=status, detail=detail)


def _get(db: Session, plan_id: str) -> V351PlanVersion:
    row = db.query(V351PlanVersion).filter(V351PlanVersion.id == plan_id).first()
    if row is None:
        _fail(404, "PLAN_NOT_FOUND", f"方案 {plan_id} 不存在", plan_id=plan_id)
    return row


def _next_revision(db: Session, case_key: str) -> int:
    last = (db.query(V351PlanVersion)
            .filter(V351PlanVersion.case_key == case_key)
            .order_by(V351PlanVersion.revision.desc()).first())
    return (last.revision + 1) if last else 1


def _snapshot(row: V351PlanVersion) -> dict[str, Any]:
    return json.loads(row.snapshot_json)


def _append(db: Session, *, case_key: str, state: str, snapshot: dict[str, Any],
            previous_hash: str | None = None, parent_id: str | None = None,
            algorithm: str | None = None, solver_version: str | None = None,
            rule_version: str | None = None, container_version: str | None = None,
            validation: dict[str, Any] | None = None, operator: str | None = None,
            note: str | None = None, delivery_eligible: bool = False,
            op: str | None = None,
            operation_id: str | None = None) -> V351PlanVersion:
    row = V351PlanVersion(
        case_key=case_key, revision=_next_revision(db, case_key), parent_id=parent_id,
        state=state, plan_hash=plan_hash(snapshot), previous_hash=previous_hash,
        algorithm=algorithm, solver_version=solver_version,
        rule_version=rule_version, container_version=container_version,
        snapshot_json=json.dumps(snapshot, sort_keys=True, ensure_ascii=False, default=str),
        validation_json=json.dumps(validation, ensure_ascii=False, default=str)
        if validation is not None else None,
        operator=operator, note=note,
        # Gate 1: the operation kind and the idempotency key are stored on the
        # row so undo/redo can be decided without parsing notes.  Both columns
        # are nullable, so every pre-Gate-1 row keeps loading unchanged.
        op=op, operation_id=operation_id,
        # Hard rule: no evidence flag can be inherited from status.
        delivery_eligible=bool(delivery_eligible and validation and validation.get("delivery_eligible") is True),
    )
    db.add(row)
    db.flush()
    return row


def create_auto(db: Session, *, case_key: str, snapshot: dict[str, Any],
                algorithm: str, solver_version: str, rule_version: str,
                container_version: str, operator: str | None = None,
                note: str | None = None) -> V351PlanVersion:
    """Persist an original automatic solution as immutable AUTO_PLAN.

    Gate 1 legacy bridge: AUTO_PLAN rows written before Gate 1 carry no cargo
    master (``cargo_packages``), so the server cannot re-derive a placement from
    them — every edit on such a row ends in ``PLAN_CARGO_DATA_MISSING``.  The
    old row is never rewritten (append-only); instead, when the stored AUTO row
    has no cargo master and the incoming snapshot does, a *new* AUTO revision is
    appended on top of it.  Re-submitting the same workbook afterwards hits the
    newest row, which already has the cargo master, and gets the usual 409.
    """
    existing = (db.query(V351PlanVersion)
                .filter(V351PlanVersion.case_key == case_key, V351PlanVersion.state == AUTO)
                .order_by(V351PlanVersion.revision.desc()).first())
    if existing is not None:
        try:
            stored = json.loads(existing.snapshot_json or "{}")
        except ValueError:
            stored = {}
        legacy_without_cargo = not stored.get("cargo_packages")
        if not (legacy_without_cargo and snapshot.get("cargo_packages")):
            _fail(409, "AUTO_PLAN_EXISTS",
                  "该单据已存在自动方案；如需重新求解请先归档原方案",
                  existing_plan_id=existing.id, existing_revision=existing.revision)
        row = _append(db, case_key=case_key, state=AUTO, snapshot=snapshot,
                      previous_hash=existing.plan_hash, parent_id=existing.id,
                      algorithm=algorithm, solver_version=solver_version,
                      rule_version=rule_version, container_version=container_version,
                      operator=operator,
                      note="Gate1 补写货物主数据（旧自动方案保持只读，未被改写）",
                      op="AUTO")
        db.commit()
        return row
    row = _append(db, case_key=case_key, state=AUTO, snapshot=snapshot,
                  algorithm=algorithm, solver_version=solver_version,
                  rule_version=rule_version, container_version=container_version,
                  operator=operator, note=note or "自动求解原始方案（只读保留）",
                  op="AUTO")
    db.commit()
    return row


def create_manual(db: Session, *, case_key: str, snapshot: dict[str, Any],
                  rule_version: str, container_version: str,
                  operator: str | None = None, note: str | None = None,
                  algorithm: str = "MANUAL_LOADING") -> V351PlanVersion:
    """Persist an EMPTY manual plan — the starting point of manual loading.

    Differences from ``create_auto`` that matter:

    * state is ``DRAFT_PLAN``, because that is what it is: an editable draft
      with nothing placed yet.  Calling it AUTO_PLAN would be a lie the rest of
      the lifecycle acts on (an AUTO row may be "promoted" to VALIDATED).
    * there is no "already exists" guard.  A manual plan is not a singleton:
      the user may start over, and a second empty plan is a new attempt, not a
      conflict.  Overwriting history is impossible anyway — every row is
      append-only and each gets its own new revision.
    * ``op="MANUAL_INIT"`` makes the history list able to say what happened,
      instead of showing an anonymous DRAFT.
    """
    row = _append(db, case_key=case_key, state=DRAFT, snapshot=snapshot,
                  algorithm=algorithm, solver_version="V3.7",
                  rule_version=rule_version, container_version=container_version,
                  operator=operator,
                  note=note or "人工装柜：空柜初始方案（全部货物未装）",
                  op="MANUAL_INIT")
    db.commit()
    return row


def create_draft(db: Session, *, parent_id: str, snapshot: dict[str, Any],
                 operator: str | None, note: str | None = None,
                 algorithm: str | None = None,
                 operation_id: str | None = None,
                 op: str | None = None) -> V351PlanVersion:
    """Manual adjustment: branch from any live version into a NEW draft row.

    ``op`` lets the caller label the *kind* of edit (PLACE / MOVE / ROTATE) so
    the history list can tell them apart instead of showing "DRAFT" for all.
    Unlabelled branches keep the legacy ``DRAFT`` value.
    """
    parent = _get(db, parent_id)
    if parent.state == ARCHIVED:
        _fail(409, "CANNOT_EDIT_ARCHIVED_PLAN",
              "已归档方案不可直接编辑；如需继续请使用恢复功能生成新草稿",
              plan_id=parent.id, state=parent.state)
    if state_allows(parent.state, DRAFT) is False:
        _fail(409, "ILLEGAL_TRANSITION",
              f"不允许从 {parent.state} 转为 {DRAFT}",
              from_state=parent.state, to_state=DRAFT)
    row = _append(db, case_key=parent.case_key, state=DRAFT, snapshot=snapshot,
                  previous_hash=parent.plan_hash, parent_id=parent.id,
                  algorithm=algorithm or parent.algorithm,
                  solver_version=parent.solver_version, rule_version=parent.rule_version,
                  container_version=parent.container_version, operator=operator,
                  note=note or "人工补装草稿（未写正式方案）", op=op or "DRAFT",
                  operation_id=operation_id)
    db.commit()
    return row


def validate(db: Session, *, plan_id: str, validation: dict[str, Any],
             operator: str | None) -> V351PlanVersion:
    """Run the caller-supplied independent validator result into a new version."""
    parent = _get(db, plan_id)
    if state_allows(parent.state, VALIDATED) is False:
        _fail(409, "ILLEGAL_TRANSITION",
              f"不允许从 {parent.state} 转为 {VALIDATED}",
              from_state=parent.state, to_state=VALIDATED)
    hard = list(validation.get("hard_error_codes") or [])
    customer = list(validation.get("customer_error_codes") or [])
    if hard:
        _fail(422, "VALIDATION_FAILED_HARD",
              "服务端独立校验发现硬性安全问题，方案不得进入已验证状态",
              hard_error_codes=hard)
    approved = set(validation.get("approved_exception_rule_ids") or [])
    unapproved = [c for c in customer if c not in approved]
    if unapproved:
        _fail(422, "VALIDATION_FAILED_CUSTOMER_UNAPPROVED",
              "存在未经审批的客户规则例外，方案不得进入已验证状态",
              customer_error_codes=unapproved, approved_rule_ids=sorted(approved))
    # The system currently has no top-load evidence; never promote to eligible here.
    evidence_ok = bool(validation.get("top_load_evidence_verified")) and bool(
        validation.get("support_evidence_verified"))
    result = dict(validation)
    result["delivery_eligible"] = bool(evidence_ok and not customer)
    row = _append(db, case_key=parent.case_key, state=VALIDATED,
                  snapshot=_snapshot(parent), previous_hash=parent.plan_hash,
                  parent_id=parent.id, algorithm=parent.algorithm,
                  solver_version=parent.solver_version, rule_version=parent.rule_version,
                  container_version=parent.container_version, validation=result,
                  operator=operator, note="独立 Validator 复核版本",
                  delivery_eligible=result["delivery_eligible"], op="VALIDATE")
    db.commit()
    return row


def retarget(db: Session, *, plan_id: str, snapshot: dict[str, Any],
             validation: dict[str, Any] | None, operator: str | None,
             note: str | None = None, operation_id: str | None = None,
             expected_hash: str | None = None) -> V351PlanVersion:
    """Append a new draft whose container slots use different types.

    A container swap changes the geometry every placed coordinate is judged
    against, so the previous ``VALIDATED_PLAN`` verdict no longer describes this
    snapshot.  The new row is therefore a DRAFT that carries the freshly
    recomputed verdict: the screen can show the new conclusion immediately,
    while the state honestly says "not re-confirmed yet".

    Optimistic locking is enforced here rather than in the endpoint so every
    caller gets it: ``expected_hash`` must name the version the user was looking
    at, otherwise the edit is rejected instead of silently branching off a
    version they never saw.
    """
    parent = _get(db, plan_id)
    if parent.state == ARCHIVED:
        _fail(409, "CANNOT_EDIT_ARCHIVED_PLAN",
              "已归档方案不可切换柜型；如需继续请先恢复方案",
              plan_id=parent.id, state=parent.state)
    if expected_hash and expected_hash != parent.plan_hash:
        _fail(409, "PLAN_HASH_STALE",
              "该方案已被其他操作更新，请刷新后重试",
              current_plan_hash=parent.plan_hash)
    # 拿"已经被别人接续过的版本"来写入，hash 是对得上的——它一直是那一版的
    # hash，只是那一版已经不是最新版了。只比 hash 会放过这种请求，在旧版本
    # 上再长出一根分支，历史链就分叉了。
    newer = (db.query(V351PlanVersion)
             .filter(V351PlanVersion.parent_id == parent.id)
             .order_by(V351PlanVersion.revision.desc()).first())
    if newer is not None:
        _fail(409, "PLAN_HASH_STALE",
              "该版本已有更新的后继版本，请刷新后基于最新版本操作",
              current_plan_hash=newer.plan_hash, current_plan_id=newer.id,
              current_revision=newer.revision)
    if state_allows(parent.state, DRAFT) is False:
        _fail(409, "ILLEGAL_TRANSITION",
              f"不允许从 {parent.state} 转为 {DRAFT}",
              from_state=parent.state, to_state=DRAFT)
    result = dict(validation or {})
    row = _append(db, case_key=parent.case_key, state=DRAFT, snapshot=snapshot,
                  previous_hash=parent.plan_hash, parent_id=parent.id,
                  algorithm=parent.algorithm, solver_version=parent.solver_version,
                  rule_version=parent.rule_version,
                  container_version=parent.container_version,
                  validation=result, operator=operator,
                  note=note or "切换柜型",
                  delivery_eligible=bool(result.get("delivery_eligible")),
                  op="RETARGET", operation_id=operation_id)
    db.commit()
    return row


def confirm(db: Session, *, plan_id: str, operator: str | None,
            note: str | None = None,
            validation: dict[str, Any] | None = None) -> V351PlanVersion:
    """Explicit human confirmation, only from VALIDATED_PLAN.

    ``validation`` may carry a verdict the caller just recomputed (Gate 1 runs
    the Validator again at confirm time); when omitted the parent's stored
    verdict is reused unchanged.
    """
    parent = _get(db, plan_id)
    if parent.state != VALIDATED:
        _fail(409, "CONFIRM_REQUIRES_VALIDATED",
              "只有已验证方案才能确认；请先运行校验",
              current_state=parent.state, required_state=VALIDATED)
    if not operator:
        _fail(422, "CONFIRM_REQUIRES_OPERATOR",
              "确认正式方案必须记录操作人")
    val = validation if validation is not None else (
        json.loads(parent.validation_json) if parent.validation_json else {})
    row = _append(db, case_key=parent.case_key, state=CONFIRMED,
                  snapshot=_snapshot(parent), previous_hash=parent.plan_hash,
                  parent_id=parent.id, algorithm=parent.algorithm,
                  solver_version=parent.solver_version, rule_version=parent.rule_version,
                  container_version=parent.container_version, validation=val,
                  operator=operator, note=note or "员工显式确认的正式方案",
                  delivery_eligible=bool(val.get("delivery_eligible")), op="CONFIRM")
    db.commit()
    return row


def archive(db: Session, *, plan_id: str, operator: str | None = None) -> V351PlanVersion:
    parent = _get(db, plan_id)
    row = _append(db, case_key=parent.case_key, state=ARCHIVED,
                  snapshot=_snapshot(parent), previous_hash=parent.plan_hash,
                  parent_id=parent.id, algorithm=parent.algorithm,
                  solver_version=parent.solver_version, rule_version=parent.rule_version,
                  container_version=parent.container_version,
                  validation=json.loads(parent.validation_json) if parent.validation_json else None,
                  operator=operator, note="历史归档", op="ARCHIVE")
    db.commit()
    return row


def state_allows(current: str, target: str) -> bool:
    return target in ALLOWED.get(current, set())


def undo(db: Session, *, plan_id: str, operator: str | None) -> V351PlanVersion:
    """Undo = append the parent's snapshot as a new DRAFT; nothing is deleted.

    Gate 1 contract fix.  The previous implementation appended a row whose
    ``parent_id`` pointed at the grandparent while ``previous_hash`` pointed at
    the row being undone — the two disagreed, so the chain could not be walked
    from either side.  It now branches from *this* row (parent_id = current.id,
    previous_hash = current.plan_hash) and carries the parent's content, which
    makes ``redo`` a single deterministic step back.
    """
    current = _get(db, plan_id)
    if not current.parent_id:
        _fail(409, "NO_PARENT_TO_UNDO", "该版本没有父版本，无法撤销",
              plan_id=current.id, state=current.state)
    parent = _get(db, current.parent_id)
    row = _append(db, case_key=current.case_key, state=DRAFT,
                  snapshot=_snapshot(parent), previous_hash=current.plan_hash,
                  parent_id=current.id, algorithm=current.algorithm,
                  solver_version=current.solver_version, rule_version=current.rule_version,
                  container_version=current.container_version, operator=operator,
                  note=f"UNDO from {current.state} {current.id}", op="UNDO")
    db.commit()
    return row


def redo(db: Session, *, plan_id: str, operator: str | None) -> V351PlanVersion:
    """Redo = one step forward, only from a version produced by UNDO.

    Gate 1 fixes the long-standing 409 NO_REDO_TARGET: the old query searched
    for an ARCHIVED *child* of the current hash, but ``undo`` creates a DRAFT,
    so after undo→redo there was never a candidate.  Redo is now defined on the
    row's own operation: an UNDO row's parent is exactly the version that was
    undone.
    """
    current = _get(db, plan_id)
    is_undo = current.op == "UNDO"
    if not is_undo:
        _fail(409, "NO_REDO_TARGET",
              "该版本不是撤销产生的，没有可重做的目标",
              plan_id=current.id, op=current.op)
    if not current.parent_id:
        _fail(409, "NO_REDO_TARGET", "撤销版本缺少父版本，无法重做",
              plan_id=current.id, op=current.op)
    target = _get(db, current.parent_id)
    row = _append(db, case_key=current.case_key, state=DRAFT,
                  snapshot=_snapshot(target), previous_hash=current.plan_hash,
                  parent_id=current.id, algorithm=current.algorithm,
                  solver_version=current.solver_version, rule_version=current.rule_version,
                  container_version=current.container_version, operator=operator,
                  note=f"REDO to {target.state} {target.id}", op="REDO")
    db.commit()
    return row


def restore(db: Session, *, plan_id: str, operator: str | None) -> V351PlanVersion:
    """Restore any historical version (including ARCHIVED) as a NEW draft.

    Restoring never edits the archived row.  It intentionally bypasses the
    `create_draft` guard, which only blocks editing an archived plan in place.
    """
    source = _get(db, plan_id)
    row = _append(db, case_key=source.case_key, state=DRAFT,
                  snapshot=_snapshot(source), previous_hash=source.plan_hash,
                  parent_id=source.id, algorithm=source.algorithm,
                  solver_version=source.solver_version, rule_version=source.rule_version,
                  container_version=source.container_version,
                  validation=json.loads(source.validation_json) if source.validation_json else None,
                  operator=operator, note=f"RESTORE from {source.state} {source.id}",
                  op="RESTORE")
    db.commit()
    return row


def history(db: Session, *, case_key: str) -> dict[str, Any]:
    """Version list for the history dropdown.

    Gate 1R / N-3: each entry used to expose only revision/state/hash, so two
    versions of the same state were indistinguishable in the UI and the user
    could not tell a PLACE from a MOVE.  ``op`` / ``operation_id`` are now passed
    through (they were already stored on the row by ``_append``), together with
    the server's own undo/redo capability bits — the browser must not guess
    those from "history is non-empty".
    """
    rows = (db.query(V351PlanVersion)
            .filter(V351PlanVersion.case_key == case_key)
            .order_by(V351PlanVersion.revision.asc()).all())
    return {
        "case_key": case_key,
        "version_count": len(rows),
        "versions": [{
            "id": r.id, "revision": r.revision, "state": r.state,
            "plan_hash": r.plan_hash, "previous_hash": r.previous_hash,
            "parent_id": r.parent_id, "operator": r.operator, "note": r.note,
            "op": r.op,
            "operation_id": r.operation_id,
            "can_undo": can_undo(r),
            "can_redo": can_redo(r),
            "delivery_eligible": r.delivery_eligible,
            "algorithm": r.algorithm,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        } for r in rows],
    }


def can_undo(row: V351PlanVersion) -> bool:
    return bool(row.parent_id)


def can_redo(row: V351PlanVersion) -> bool:
    """Server capability bit: only an UNDO row has something to redo."""
    return bool(row.op == "UNDO" and row.parent_id)


def chain_ok(db: Session, *, case_key: str) -> dict[str, Any]:
    """Walk the append-only chain and check every link is consistent.

    A link is consistent when ``previous_hash`` equals the parent row's
    ``plan_hash``.  The first row (AUTO) has neither, which is legal.
    """
    rows = (db.query(V351PlanVersion)
            .filter(V351PlanVersion.case_key == case_key)
            .order_by(V351PlanVersion.revision.asc()).all())
    by_id = {r.id: r for r in rows}
    broken: list[dict[str, Any]] = []
    for row in rows:
        if not row.parent_id:
            if row.previous_hash:
                broken.append({"id": row.id, "reason": "ROOT_HAS_PREVIOUS_HASH"})
            continue
        parent = by_id.get(row.parent_id)
        if parent is None:
            broken.append({"id": row.id, "reason": "PARENT_NOT_IN_CASE"})
            continue
        if row.previous_hash != parent.plan_hash:
            broken.append({"id": row.id, "reason": "PREVIOUS_HASH_MISMATCH",
                           "expected": parent.plan_hash, "actual": row.previous_hash})
    return {"case_key": case_key, "version_count": len(rows), "ok": not broken,
            "broken": broken}


def to_dict(row: V351PlanVersion) -> dict[str, Any]:
    # 真实计数由快照现算：``per_bin.unplaced`` 在每个柜里都列同一批未装货，
    # 任何「把 unplaced 求和」的写法都会把一件货算成 N 件。
    from app.services.simple_packing.manual_plan import summarize_snapshot

    snapshot = _snapshot(row)
    return {
        "id": row.id, "case_key": row.case_key, "revision": row.revision,
        "state": row.state, "plan_hash": row.plan_hash,
        "previous_hash": row.previous_hash, "parent_id": row.parent_id,
        "algorithm": row.algorithm, "solver_version": row.solver_version,
        "rule_version": row.rule_version, "container_version": row.container_version,
        "snapshot": snapshot,
        "summary": summarize_snapshot(snapshot),
        "validation": json.loads(row.validation_json) if row.validation_json else None,
        "operator": row.operator, "note": row.note,
        "op": row.op,
        "operation_id": row.operation_id,
        # Capability bits: the UI must not infer these from "history is non-empty".
        "can_undo": can_undo(row),
        "can_redo": can_redo(row),
        "delivery_eligible": row.delivery_eligible,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }
