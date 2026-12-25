"""Reusable container dimension templates.

An operator who works with a "20GP, usable length 5850" box should not retype
those four numbers on every shipment.  A template is that named set of
dimensions, stored in the database so it is visible from any machine, survives a
cleared browser cache, and can be cited by a saved scenario.

Templates are deliberately separate objects from the presets:

* creating one never mutates ``container_specs._PROFILES``;
* a slot that wears a template records ``template_id`` in its snapshot, so the
  dimensions can be traced back to the row that produced them even after the
  template is later edited or deleted;
* deleting a template never changes a plan that already used it — the plan's own
  ``container`` block is the record, and templates are only an input.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.api.common import envelope
from app.db.session import get_db
from app.models.entities import ContainerDimensionTemplate
from app.services.loading.container_specs import get_profile

from app.services import auth as quote_auth
templates_router = APIRouter(dependencies=[Depends(quote_auth.module_guard("templates"))])

_ALLOWED_TYPES = {"dry", "open_top", "reefer", "flat_rack"}


class TemplateCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    container_code: str = Field(min_length=1, max_length=16)
    container_type: str = "dry"
    internal_length_mm: int
    internal_width_mm: int
    internal_height_mm: int
    corner_height_mm: int | None = None
    corner_height_is_approximate: bool = True
    max_payload_kg: float | None = None
    floor_load_kg_per_m2: float | None = None
    note: str | None = None
    customer_id: str | None = None


class TemplateUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    container_code: str | None = None
    container_type: str | None = None
    internal_length_mm: int | None = None
    internal_width_mm: int | None = None
    internal_height_mm: int | None = None
    corner_height_mm: int | None = None
    corner_height_is_approximate: bool | None = None
    max_payload_kg: float | None = None
    floor_load_kg_per_m2: float | None = None
    note: str | None = None


def _payload(row: ContainerDimensionTemplate) -> dict:
    return {
        "template_id": row.id,
        "name": row.name,
        "container_code": row.container_code,
        "container_type": row.container_type,
        "internal_length_mm": row.internal_length_mm,
        "internal_width_mm": row.internal_width_mm,
        "internal_height_mm": row.internal_height_mm,
        "corner_height_mm": row.corner_height_mm,
        "corner_height_is_approximate": row.corner_height_is_approximate,
        "max_payload_kg": row.max_payload_kg,
        "floor_load_kg_per_m2": row.floor_load_kg_per_m2,
        "note": row.note,
        "customer_id": row.customer_id,
        "capacity_m3": round(
            (row.internal_length_mm * row.internal_width_mm
             * row.internal_height_mm) / 1e9, 3),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _clean_code(code: str) -> str:
    text = (code or "").strip().upper()
    try:
        get_profile(text)
    except KeyError as exc:
        raise HTTPException(status_code=422, detail={
            "code": "UNKNOWN_CONTAINER",
            "message": f"未知箱型：{code}",
        }) from exc
    return text


def _validate(data: dict, *, require_all: bool) -> dict:
    """Check the dimension set before it is written.

    The rules mirror ``ContainerProfile``: a box has three positive internal
    dimensions, and the roof edge (when given) sits at or below the internal
    height.  Refusing here means a bad template can never reach a solve.
    """
    out: dict = {}
    for key in ("internal_length_mm", "internal_width_mm", "internal_height_mm"):
        value = data.get(key)
        if value is None:
            if require_all:
                raise HTTPException(status_code=422, detail={
                    "code": "INVALID_DIMENSIONS", "message": f"{key} 不能为空"})
            continue
        try:
            number = int(round(float(value)))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail={
                "code": "INVALID_DIMENSIONS",
                "message": f"{key} 不是数字：{value!r}"}) from exc
        if number <= 0:
            raise HTTPException(status_code=422, detail={
                "code": "INVALID_DIMENSIONS", "message": f"{key} 必须为正数"})
        out[key] = number

    height = out.get("internal_height_mm")
    if height is None and not require_all:
        height = None
    if "corner_height_mm" in data:
        corner = data.get("corner_height_mm")
        if corner in (None, ""):
            out["corner_height_mm"] = None
        else:
            try:
                corner_int = int(round(float(corner)))
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail={
                    "code": "INVALID_DIMENSIONS",
                    "message": f"corner_height_mm 不是数字：{corner!r}"}) from exc
            if corner_int <= 0:
                raise HTTPException(status_code=422, detail={
                    "code": "INVALID_DIMENSIONS",
                    "message": "corner_height_mm 必须为正数"})
            out["corner_height_mm"] = corner_int

    if out.get("corner_height_mm") is not None and height is not None:
        if out["corner_height_mm"] > height:
            raise HTTPException(status_code=422, detail={
                "code": "INVALID_DIMENSIONS",
                "message": "边角高度不能大于内部高度",
            })

    if "container_type" in data:
        kind = str(data.get("container_type") or "dry").strip().lower()
        if kind not in _ALLOWED_TYPES:
            raise HTTPException(status_code=422, detail={
                "code": "INVALID_CONTAINER_TYPE",
                "message": f"container_type 必须是 {sorted(_ALLOWED_TYPES)} 之一",
            })
        out["container_type"] = kind

    for key in ("max_payload_kg", "floor_load_kg_per_m2"):
        if key in data:
            value = data.get(key)
            if value in (None, ""):
                out[key] = None
            else:
                try:
                    number = float(value)
                except (TypeError, ValueError) as exc:
                    raise HTTPException(status_code=422, detail={
                        "code": "INVALID_DIMENSIONS",
                        "message": f"{key} 不是数字：{value!r}"}) from exc
                if number <= 0:
                    raise HTTPException(status_code=422, detail={
                        "code": "INVALID_DIMENSIONS", "message": f"{key} 必须为正数"})
                out[key] = number
    return out


def _name_taken(db: Session, name: str, customer_id: str | None,
                exclude_id: str | None = None) -> bool:
    query = db.query(ContainerDimensionTemplate).filter(
        func.lower(ContainerDimensionTemplate.name) == name.strip().lower())
    if customer_id:
        query = query.filter(ContainerDimensionTemplate.customer_id == customer_id)
    else:
        query = query.filter(ContainerDimensionTemplate.customer_id.is_(None))
    if exclude_id:
        query = query.filter(ContainerDimensionTemplate.id != exclude_id)
    return query.first() is not None


@templates_router.get("/loading/container-templates")
def list_templates(request: Request, customer_id: str | None = None,
                   db: Session = Depends(get_db)):
    query = db.query(ContainerDimensionTemplate)
    if customer_id:
        query = query.filter(ContainerDimensionTemplate.customer_id == customer_id)
    rows = query.order_by(ContainerDimensionTemplate.name.asc()).all()
    return envelope(request, [_payload(row) for row in rows])


@templates_router.post("/loading/container-templates", status_code=201, dependencies=[Depends(quote_auth.optional_write)])
def create_template(payload: TemplateCreate, request: Request, db: Session = Depends(get_db)):
    data = payload.model_dump()
    code = _clean_code(data["container_code"])
    checked = _validate(data, require_all=True)
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail={
            "code": "INVALID_NAME", "message": "模板名称不能为空"})
    if _name_taken(db, name, payload.customer_id):
        raise HTTPException(status_code=409, detail={
            "code": "DUPLICATE_TEMPLATE_NAME",
            "message": f"已存在同名模板：{name}"})
    row = ContainerDimensionTemplate(
        name=name,
        customer_id=payload.customer_id,
        container_code=code,
        container_type=checked.get("container_type", "dry"),
        internal_length_mm=checked["internal_length_mm"],
        internal_width_mm=checked["internal_width_mm"],
        internal_height_mm=checked["internal_height_mm"],
        corner_height_mm=checked.get("corner_height_mm"),
        corner_height_is_approximate=payload.corner_height_is_approximate,
        max_payload_kg=checked.get("max_payload_kg"),
        floor_load_kg_per_m2=checked.get("floor_load_kg_per_m2"),
        note=payload.note,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return envelope(request, _payload(row))


@templates_router.get("/loading/container-templates/{template_id}")
def get_template(template_id: str, request: Request, db: Session = Depends(get_db)):
    row = db.get(ContainerDimensionTemplate, template_id)
    if not row:
        raise HTTPException(status_code=404, detail={
            "code": "TEMPLATE_NOT_FOUND", "message": "模板不存在"})
    return envelope(request, _payload(row))


@templates_router.patch("/loading/container-templates/{template_id}", dependencies=[Depends(quote_auth.optional_write)])
def update_template(template_id: str, payload: TemplateUpdate, request: Request,
                    db: Session = Depends(get_db)):
    row = db.get(ContainerDimensionTemplate, template_id)
    if not row:
        raise HTTPException(status_code=404, detail={
            "code": "TEMPLATE_NOT_FOUND", "message": "模板不存在"})
    data = payload.model_dump(exclude_unset=True)
    if "container_code" in data and data["container_code"]:
        row.container_code = _clean_code(data.pop("container_code"))
    else:
        data.pop("container_code", None)
    if "name" in data and data["name"] is not None:
        name = str(data.pop("name")).strip()
        if not name:
            raise HTTPException(status_code=422, detail={
                "code": "INVALID_NAME", "message": "模板名称不能为空"})
        if _name_taken(db, name, row.customer_id, exclude_id=row.id):
            raise HTTPException(status_code=409, detail={
                "code": "DUPLICATE_TEMPLATE_NAME",
                "message": f"已存在同名模板：{name}"})
        row.name = name
    checked = _validate(data, require_all=False)
    # A partial update can lower the height below an existing corner height; the
    # comparison has to be done against the merged result, not the incoming keys.
    height = checked.get("internal_height_mm", row.internal_height_mm)
    corner = checked.get("corner_height_mm", row.corner_height_mm)
    if corner is not None and height is not None and corner > height:
        raise HTTPException(status_code=422, detail={
            "code": "INVALID_DIMENSIONS", "message": "边角高度不能大于内部高度"})
    for key, value in checked.items():
        setattr(row, key, value)
    if "corner_height_is_approximate" in data and data["corner_height_is_approximate"] is not None:
        row.corner_height_is_approximate = bool(data["corner_height_is_approximate"])
    if "note" in data:
        row.note = data["note"]
    db.commit()
    db.refresh(row)
    return envelope(request, _payload(row))


@templates_router.delete("/loading/container-templates/{template_id}", dependencies=[Depends(quote_auth.optional_write)])
def delete_template(template_id: str, request: Request, db: Session = Depends(get_db)):
    row = db.get(ContainerDimensionTemplate, template_id)
    if not row:
        raise HTTPException(status_code=404, detail={
            "code": "TEMPLATE_NOT_FOUND", "message": "模板不存在"})
    db.delete(row)
    db.commit()
    # Existing plans keep their own container block, so deleting a template never
    # rewrites history — it only removes a shortcut for next time.
    return envelope(request, {"template_id": template_id, "deleted": True})
