"""Loading conditions: the catalogue, validation, and reusable named sets.

Two different things live here and they must not be confused:

* ``/loading/conditions`` is the *library* -- what can be chosen at all.  It is
  code, versioned in git, and an entry that has no solver says so.
* ``/loading/condition-sets`` is what an operator *saved*.  It is a versioned
  database row holding a frozen snapshot of the choices, so a plan from last
  month still quotes last month's parameters after somebody edits the set.

Nothing in this module solves anything.  Validation here answers "is this a
coherent request", never "does the cargo fit".
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import desc
from sqlalchemy.orm import Session

from app.api.common import envelope
from app.db.session import get_db
from app.models.entities import Customer, LoadingConditionSet, uid
from app.services.loading import condition_library as lib

from app.services import auth as quote_auth
conditions_router = APIRouter(dependencies=[Depends(quote_auth.module_guard_any(("customer-rules", "loading")))])


# ------------------------------------------------------------------- payloads
class ValidateRequest(BaseModel):
    conditions: list[dict] = Field(default_factory=list)
    #: Container labels in the run, so a condition scoped to ``C9`` is refused
    #: instead of being carried around and never applied.
    slot_labels: list[str] | None = None


class SetRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    conditions: list[dict] = Field(default_factory=list)
    customer_id: str | None = None
    description: str | None = None


class DuplicateRequest(BaseModel):
    name: str | None = Field(default=None, max_length=255)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _set_payload(row: LoadingConditionSet, *, versions: list[int] | None = None) -> dict:
    try:
        conditions = json.loads(row.conditions_json or "[]")
    except json.JSONDecodeError:
        conditions = []
    try:
        validation = json.loads(row.validation_json or "{}")
    except json.JSONDecodeError:
        validation = {}
    return {
        "set_id": row.id,
        "name": row.name,
        "version": row.version,
        "customer_id": row.customer_id,
        "description": row.description,
        "active": row.active,
        "conditions": conditions,
        "condition_count": len(conditions),
        "validation": validation,
        "versions": versions or [row.version],
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _normalise_or_422(raw: list[dict], slot_labels: list[str] | None) -> lib.ConditionSet:
    try:
        return lib.normalise(raw, slot_labels=slot_labels)
    except lib.ConditionSetError as exc:
        raise HTTPException(status_code=422, detail=exc.to_dict()) from exc


def _customer_or_404(db: Session, customer_id: str | None) -> Customer | None:
    if not customer_id:
        return None
    customer = db.get(Customer, customer_id)
    if not customer or customer.archived_at is not None:
        raise HTTPException(status_code=404, detail={
            "code": "CUSTOMER_NOT_FOUND", "message": "客户不存在或已归档。"})
    return customer


def _latest_versions(db: Session, *, include_archived: bool
                     ) -> list[tuple[LoadingConditionSet, list[int]]]:
    query = db.query(LoadingConditionSet)
    if not include_archived:
        query = query.filter(LoadingConditionSet.active.is_(True))
    rows = query.order_by(desc(LoadingConditionSet.updated_at)).limit(500).all()
    # One row per (customer, name): the highest version, plus the version numbers
    # that exist for that name.  The set is small and a window function would
    # need SQLite >= 3.25, which the target hosts do not all have.
    grouped: dict[tuple[str | None, str], list[LoadingConditionSet]] = {}
    for row in rows:
        grouped.setdefault((row.customer_id, row.name), []).append(row)
    out: list[tuple[LoadingConditionSet, list[int]]] = []
    for group in grouped.values():
        latest = max(group, key=lambda item: item.version)
        out.append((latest, sorted({item.version for item in group})))
    return sorted(out, key=lambda item: (item[0].name, item[0].version))


# -------------------------------------------------------------------- library
@conditions_router.get("/loading/conditions")
def list_conditions(request: Request, implemented_only: bool = False):
    """The whole catalogue, including entries that are not wired yet."""
    return envelope(request, {
        "conditions": lib.catalogue(implemented_only=implemented_only),
        "categories": [
            {"key": key, "label": label} for key, label in lib.CATEGORY_LABELS.items()
        ],
        "types": [
            {"key": lib.HARD, "label": "硬约束", "note": "必须满足，不能为装载率让步"},
            {"key": lib.OBJECTIVE, "label": "优化目标", "note": "影响排序，不影响合法性"},
            {"key": lib.PREFERENCE, "label": "优先偏好", "note": "可以未满足，但必须报告"},
        ],
    })


@conditions_router.post("/loading/conditions/validate", dependencies=[Depends(quote_auth.optional_write)])
def validate_conditions(payload: ValidateRequest, request: Request):
    """Check a selection without saving it and without solving anything.

    The panel uses this so a conflict or a misspelt parameter is reported while
    the operator is still on the panel, rather than after a solve they then have
    to undo.
    """
    conditions = _normalise_or_422(payload.conditions, payload.slot_labels)
    return envelope(request, {
        "conditions": conditions.to_dict(),
        "summary": conditions.summary_text(),
        # The exact block the solver will receive, so the panel can show the
        # request rather than paraphrase it.
        "strategy_preview": conditions.to_strategy_options(),
    })


# ----------------------------------------------------------------- sets CRUD
@conditions_router.get("/loading/condition-sets")
def list_condition_sets(request: Request, include_archived: bool = False,
                        all_versions: bool = False,
                        db: Session = Depends(get_db)):
    if all_versions:
        query = db.query(LoadingConditionSet)
        if not include_archived:
            query = query.filter(LoadingConditionSet.active.is_(True))
        rows = query.order_by(LoadingConditionSet.name,
                              desc(LoadingConditionSet.version)).limit(500).all()
        grouped: dict[tuple[str | None, str], list[LoadingConditionSet]] = {}
        for row in rows:
            grouped.setdefault((row.customer_id, row.name), []).append(row)
        items = [
            _set_payload(rows[0], versions=sorted({r.version for r in rows}))
            for rows in grouped.values()
        ]
    else:
        items = [_set_payload(row, versions=versions) for row, versions in
                 _latest_versions(db, include_archived=include_archived)]
    return envelope(request, items)


@conditions_router.post("/loading/condition-sets", status_code=201, dependencies=[Depends(quote_auth.optional_write)])
def create_condition_set(payload: SetRequest, request: Request,
                         db: Session = Depends(get_db)):
    """Save a combination.  Reusing a name creates the next version."""
    _customer_or_404(db, payload.customer_id)
    conditions = _normalise_or_422(payload.conditions, None)

    previous = (db.query(LoadingConditionSet)
                .filter(LoadingConditionSet.name == payload.name,
                        LoadingConditionSet.customer_id == payload.customer_id)
                .order_by(desc(LoadingConditionSet.version)).first())
    version = (previous.version + 1) if previous else 1

    row = LoadingConditionSet(
        id=uid(),
        customer_id=payload.customer_id,
        name=payload.name,
        version=version,
        description=payload.description,
        conditions_json=json.dumps([item.to_dict() for item in conditions.applied],
                                   ensure_ascii=False),
        validation_json=json.dumps({
            "conflicts": conditions.conflicts,
            "checked_at": _now(),
            "condition_versions": {
                item.condition_id: item.version for item in conditions.applied},
            # State clearly what the empty conflict list means.
            "conflict_scope": "condition_to_condition_only",
        }, ensure_ascii=False),
        active=True,
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    versions = [r.version for r in db.query(LoadingConditionSet)
                .filter(LoadingConditionSet.name == row.name,
                        LoadingConditionSet.customer_id == row.customer_id).all()]
    return envelope(request, _set_payload(row, versions=sorted(versions)))


@conditions_router.get("/loading/condition-sets/{set_id}")
def get_condition_set(set_id: str, request: Request, db: Session = Depends(get_db)):
    row = db.get(LoadingConditionSet, set_id)
    if not row:
        raise HTTPException(status_code=404, detail={
            "code": "CONDITION_SET_NOT_FOUND", "message": "条件组合不存在。"})
    versions = [r.version for r in db.query(LoadingConditionSet)
                .filter(LoadingConditionSet.name == row.name,
                        LoadingConditionSet.customer_id == row.customer_id).all()]
    return envelope(request, _set_payload(row, versions=sorted(versions)))


@conditions_router.get("/loading/condition-sets/{set_id}/versions")
def list_versions(set_id: str, request: Request, db: Session = Depends(get_db)):
    row = db.get(LoadingConditionSet, set_id)
    if not row:
        raise HTTPException(status_code=404, detail={
            "code": "CONDITION_SET_NOT_FOUND", "message": "条件组合不存在。"})
    rows = (db.query(LoadingConditionSet)
            .filter(LoadingConditionSet.name == row.name,
                    LoadingConditionSet.customer_id == row.customer_id)
            .order_by(desc(LoadingConditionSet.version)).all())
    return envelope(request, [_set_payload(item) for item in rows])


@conditions_router.put("/loading/condition-sets/{set_id}", dependencies=[Depends(quote_auth.optional_write)])
def update_condition_set(set_id: str, payload: SetRequest, request: Request,
                         db: Session = Depends(get_db)):
    """Editing saves a new version.  The row the old plan cites is untouched."""
    row = db.get(LoadingConditionSet, set_id)
    if not row:
        raise HTTPException(status_code=404, detail={
            "code": "CONDITION_SET_NOT_FOUND", "message": "条件组合不存在。"})
    _customer_or_404(db, payload.customer_id or row.customer_id)
    conditions = _normalise_or_422(payload.conditions, None)

    name = payload.name or row.name
    customer_id = payload.customer_id if payload.customer_id is not None else row.customer_id
    top = (db.query(LoadingConditionSet)
           .filter(LoadingConditionSet.name == name,
                   LoadingConditionSet.customer_id == customer_id)
           .order_by(desc(LoadingConditionSet.version)).first())

    new_row = LoadingConditionSet(
        id=uid(),
        customer_id=customer_id,
        name=name,
        version=(top.version + 1) if top else row.version + 1,
        description=payload.description if payload.description is not None else row.description,
        conditions_json=json.dumps([item.to_dict() for item in conditions.applied],
                                   ensure_ascii=False),
        validation_json=json.dumps({
            "conflicts": conditions.conflicts,
            "checked_at": _now(),
            "condition_versions": {
                item.condition_id: item.version for item in conditions.applied},
            "conflict_scope": "condition_to_condition_only",
        }, ensure_ascii=False),
        active=True,
    )
    db.add(new_row)
    db.commit()
    db.refresh(new_row)

    versions = [r.version for r in db.query(LoadingConditionSet)
                .filter(LoadingConditionSet.name == new_row.name,
                        LoadingConditionSet.customer_id == new_row.customer_id).all()]
    return envelope(request, _set_payload(new_row, versions=sorted(versions)))


@conditions_router.post("/loading/condition-sets/{set_id}/duplicate", status_code=201, dependencies=[Depends(quote_auth.optional_write)])
def duplicate_condition_set(set_id: str, payload: DuplicateRequest, request: Request,
                            db: Session = Depends(get_db)):
    row = db.get(LoadingConditionSet, set_id)
    if not row:
        raise HTTPException(status_code=404, detail={
            "code": "CONDITION_SET_NOT_FOUND", "message": "条件组合不存在。"})
    name = (payload.name or f"{row.name}（副本）").strip()
    exists = (db.query(LoadingConditionSet)
              .filter(LoadingConditionSet.name == name,
                      LoadingConditionSet.customer_id == row.customer_id).count())
    if exists:
        raise HTTPException(status_code=409, detail={
            "code": "CONDITION_SET_NAME_TAKEN",
            "message": f"条件组合「{name}」已存在，请换一个名称。"})

    copy = LoadingConditionSet(
        id=uid(), customer_id=row.customer_id, name=name, version=1,
        description=row.description, conditions_json=row.conditions_json,
        validation_json=json.dumps({
            "copied_from": {"set_id": row.id, "version": row.version},
            "copied_at": _now(),
        }, ensure_ascii=False),
        active=True,
    )
    db.add(copy)
    db.commit()
    db.refresh(copy)
    return envelope(request, _set_payload(copy))


@conditions_router.post("/loading/condition-sets/{set_id}/archive", dependencies=[Depends(quote_auth.optional_write)])
def archive_condition_set(set_id: str, request: Request, db: Session = Depends(get_db)):
    """Retire every version of this name.

    History stays readable: nothing is deleted, and a plan that cites an old
    version still resolves.  Archiving only removes the set from the picker.
    """
    row = db.get(LoadingConditionSet, set_id)
    if not row:
        raise HTTPException(status_code=404, detail={
            "code": "CONDITION_SET_NOT_FOUND", "message": "条件组合不存在。"})
    rows = (db.query(LoadingConditionSet)
            .filter(LoadingConditionSet.name == row.name,
                    LoadingConditionSet.customer_id == row.customer_id).all())
    for item in rows:
        item.active = False
    db.commit()
    return envelope(request, {"name": row.name, "archived_versions": len(rows),
                              "active": False})
