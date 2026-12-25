"""Cargo Geometry Library HTTP surface (P1).

Additive and read-first: type catalogue and validation are always available to
anyone with the ``loading`` module; only writes to the customer template store
require write access.  Nothing here writes a LoadingPlan or touches production
rules.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.common import envelope
from app.services.cargo_library import (
    TemplateStore, capability_of, get_store, get_type, list_types,
    validate_instance,
)
from app.services.cargo_library.adapter import (
    annotate_package, apply_envelope, capability_summary,
)
from app.services.cargo_library.space_query import (
    PlacementBox, EmptyBox, query_point, classify_point_batch,
)
from app.services import auth as quote_auth

cargo_library_router = APIRouter(
    prefix="/cargo-library",
    dependencies=[Depends(quote_auth.module_guard("loading"))],
)

# Write guard follows the project convention (module_guard write=True): local/dev
# requests without a token keep working, public/strict deployments still require
# a token with write access.
_write_guard = quote_auth.module_guard("loading", write=True)


class TemplateIn(BaseModel):
    template_id: str | None = None
    name: str
    customer_id: str
    type_id: str
    values: dict = Field(default_factory=dict)
    note: str = ""


class ValidateIn(BaseModel):
    type_id: str
    values: dict = Field(default_factory=dict)


class AnnotateIn(BaseModel):
    package: dict
    type_id: str | None = None
    values: dict = Field(default_factory=dict)
    template_snapshot: dict | None = None
    apply: bool = False


class SpaceQueryIn(BaseModel):
    interior: dict  # authoritative dims from container_specs (length/width/height/door_height mm)
    point: list[float] = Field(default_factory=list)  # [x, y, z]
    placements: list[dict] = Field(default_factory=list)
    empty_boxes: list[dict] = Field(default_factory=list)
    reserved: list[dict] = Field(default_factory=list)
    has_space_analysis: bool = False


@cargo_library_router.get("/types")
def types(request: Request):
    return envelope(request, {
        "schema_version": "cargo-lib-1.0",
        "orientation_policies": ["fixed", "horizontal_90", "upright_4",
                                 "side_allowed", "custom"],
        "weight_states": ["CONFIRMED", "ESTIMATED", "UNKNOWN", "NOT_APPLICABLE"],
        "types": list_types(),
    })


@cargo_library_router.get("/types/{type_id}")
def type_detail(request: Request, type_id: str):
    t = get_type(type_id)
    if not t:
        raise HTTPException(status_code=404, detail={"code": "UNKNOWN_CARGO_TYPE"})
    return envelope(request, {"type": t, "capability": capability_of(type_id)})


@cargo_library_router.post("/validate")
def validate(request: Request, body: ValidateIn):
    return envelope(request, validate_instance(body.type_id, body.values))


@cargo_library_router.get("/templates")
def list_templates(request: Request, customer_id: str | None = None,
                   tier: str | None = None, type_id: str | None = None):
    store: TemplateStore = get_store()
    return envelope(request, {
        "templates": store.list(customer_id=customer_id, tier=tier, type_id=type_id),
    })


@cargo_library_router.get("/templates/{template_id}/history")
def template_history(request: Request, template_id: str):
    return envelope(request, {"versions": get_store().history(template_id)})


@cargo_library_router.put("/templates", dependencies=[Depends(_write_guard)])
def upsert_template(request: Request, body: TemplateIn):
    store: TemplateStore = get_store()
    try:
        row = store.upsert(
            template_id=body.template_id, name=body.name,
            customer_id=body.customer_id, type_id=body.type_id,
            values=body.values, note=body.note,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"code": str(exc).split(":")[0],
                                                     "message": str(exc)})
    return envelope(request, {"template": row})


@cargo_library_router.patch("/templates/{template_id}/enabled",
                            dependencies=[Depends(_write_guard)])
def set_enabled(request: Request, template_id: str, enabled: bool = True):
    row = get_store().set_enabled(template_id, enabled)
    if not row:
        raise HTTPException(status_code=404, detail={"code": "TEMPLATE_NOT_FOUND"})
    return envelope(request, {"template": row})


@cargo_library_router.post("/annotate")
def annotate(request: Request, body: AnnotateIn):
    """Add geometry metadata to a package (no dimension change unless apply=true)."""
    out = annotate_package(body.package, template_snapshot=body.template_snapshot,
                           type_id=body.type_id, values=body.values)
    if body.apply:
        out = apply_envelope(out)
    return envelope(request, {"package": out})


@cargo_library_router.post("/capability-summary")
def capability_summary_api(request: Request, packages: list[dict]):
    return envelope(request, {"summary": capability_summary(packages)})


def _placement_box(d: dict) -> PlacementBox:
    return PlacementBox(
        cargo_id=str(d.get("cargo_id") or ""), x=float(d.get("x") or 0),
        y=float(d.get("y") or 0), z=float(d.get("z") or 0),
        length_mm=float(d.get("length_mm") or 0), width_mm=float(d.get("width_mm") or 0),
        height_mm=float(d.get("height_mm") or 0),
        cargo_name=str(d.get("cargo_name") or ""),
        cargo_type_id=str(d.get("cargo_type_id") or "box"),
    )


def _empty_box(d: dict, id_key: str = "envelope_id") -> EmptyBox:
    return EmptyBox(
        x=float(d.get("x") or d.get("x_mm") or 0),
        y=float(d.get("y") or d.get("y_mm") or 0),
        z=float(d.get("z") or d.get("z_mm") or 0),
        length_mm=float(d.get("length_mm") or 0),
        width_mm=float(d.get("width_mm") or 0),
        height_mm=float(d.get("height_mm") or 0),
        envelope_id=str(d.get(id_key) or ""),
    )


@cargo_library_router.post("/space/query-point")
def space_query_point(request: Request, body: SpaceQueryIn):
    """Classify a point using authoritative placements + EMS empty boxes."""
    if len(body.point) != 3:
        raise HTTPException(status_code=422, detail={"code": "INVALID_POINT"})
    result = query_point(
        float(body.point[0]), float(body.point[1]), float(body.point[2]),
        interior=body.interior,
        placements=[_placement_box(d) for d in body.placements],
        empty_boxes=[_empty_box(d) for d in body.empty_boxes],
        reserved=[_empty_box(d, "id") for d in body.reserved],
        has_space_analysis=body.has_space_analysis,
    )
    return envelope(request, result)
