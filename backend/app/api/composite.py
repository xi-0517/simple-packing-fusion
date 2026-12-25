"""CR-01 B — Composite Loading Unit HTTP surface (``/composite/*``).

Workspace endpoints for batch entry (SKU_BATCH), virtual groups and unitized
loads, whole-unit transforms, single-piece adjustment, split / expand /
recombine, and the cast-iron-crate special stacking scenario.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.common import envelope
from app.db.session import get_db
from app.services import auth as quote_auth
from app.services.composite import service as comp

composite_router = APIRouter(
    prefix="/composite",
    dependencies=[Depends(quote_auth.module_guard("simple-packing"))],
)


def _operator(user: Any, supplied: str | None = None) -> str | None:
    if user is not None:
        name = getattr(user, "email", None) or getattr(user, "username", None)
        if name and str(name).strip():
            return str(name).strip()
    text = (supplied or "").strip()
    return text or None


class CargoTypeIn(BaseModel):
    sku_code: str = ""
    name: str = ""
    length_mm: float = 0
    width_mm: float = 0
    height_mm: float = 0
    unit_weight_kg: float = 0
    packaging_type: str | None = None
    can_rotate_90: bool = True
    orientation: dict = Field(default_factory=dict)
    stackable: bool | None = None
    stackable_known: bool | None = None
    max_stack_layers: int | None = None
    max_top_load_kg: float | None = None
    top_load_bearing_known: bool = False
    fragile: bool = False
    moisture_sensitive: bool = False
    attributes: dict = Field(default_factory=dict)


class BatchIn(BaseModel):
    cargo_type_id: str | None = None
    sku_code: str | None = None
    batch_code: str | None = None
    name: str | None = None
    quantity: int = 0
    operation_id: str | None = None


class BatchQuantityIn(BaseModel):
    quantity: int


class CompositeIn(BaseModel):
    composite_kind: str = "VIRTUAL_GROUP"
    name: str = ""
    cargo_ids: list[str] = Field(default_factory=list)
    batch_id: str | None = None
    layout: dict = Field(default_factory=dict)
    origin: dict = Field(default_factory=dict)
    unitized_spec: dict = Field(default_factory=dict)
    # SKU_BATCH convenience fields (input-layer quantity only).
    sku_code: str | None = None
    quantity: int | None = None
    batch_code: str | None = None
    operation_id: str | None = None
    operator: str | None = None


class OperationIn(BaseModel):
    operation_id: str = ""
    op_type: str = ""
    params: dict = Field(default_factory=dict)
    dx: float | None = None
    dy: float | None = None
    dz: float | None = None
    z: float | None = None
    angle: int | None = None
    rotation: int | None = None
    cargo_id: str | None = None
    cargo_ids: list[str] | None = None
    persist: bool = True
    preview: bool = False
    expected_hash: str | None = None
    plan_id: str | None = None
    expected_plan_hash: str | None = None
    plan_preview: bool = False
    commit_plan: bool = True
    slot: int = 0
    operator: str | None = None


class RecombineIn(BaseModel):
    name: str | None = None
    cargo_ids: list[str] = Field(default_factory=list)
    layout: dict = Field(default_factory=dict)
    origin: dict = Field(default_factory=dict)
    operation_id: str | None = None
    operator: str | None = None


class ScenarioIn(BaseModel):
    base_sku: str = ""
    top_sku: str = ""
    top_count: int = 1
    layout: dict = Field(default_factory=lambda: {"rows": 4, "cols": 3, "layers": 1})
    container_code: str = "40GP"
    customer_scope: str | None = None
    operator: str | None = None


def _op_error(exc: Exception) -> HTTPException:
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, ValueError):
        return HTTPException(422, detail={"code": "COMPOSITE_INVALID", "message": str(exc)})
    return HTTPException(400, detail={"code": "COMPOSITE_ERROR",
                                      "message": f"{type(exc).__name__}: {exc}"})


# ---------------------------------------------------------------------------
# cargo types
# ---------------------------------------------------------------------------

@composite_router.get("/cargo-types")
def list_cargo_types(request: Request, db=Depends(get_db)):
    try:
        rows = comp.list_cargo_types(db)
        return envelope(request, {"cargo_types": [comp.cargo_type_view(r) for r in rows],
                                  "count": len(rows)})
    finally:
        db.close()


@composite_router.post("/cargo-types", dependencies=[Depends(quote_auth.optional_write)])
def create_cargo_type(payload: CargoTypeIn, request: Request, db=Depends(get_db),
                      user: Any = Depends(quote_auth.get_optional_user)):
    try:
        row = comp.create_cargo_type(db, payload.model_dump(), _operator(user))
        return envelope(request, comp.cargo_type_view(row))
    except Exception as exc:
        raise _op_error(exc)
    finally:
        db.close()


@composite_router.get("/cargo-types/{ident}")
def get_cargo_type(ident: str, request: Request, db=Depends(get_db)):
    try:
        return envelope(request, comp.cargo_type_view(comp.get_cargo_type(db, ident)))
    except Exception as exc:
        raise _op_error(exc)
    finally:
        db.close()


@composite_router.patch("/cargo-types/{ident}",
                        dependencies=[Depends(quote_auth.optional_write)])
def update_cargo_type(ident: str, payload: dict, request: Request, db=Depends(get_db)):
    try:
        return envelope(request, comp.cargo_type_view(comp.update_cargo_type(db, ident, payload)))
    except Exception as exc:
        raise _op_error(exc)
    finally:
        db.close()


# ---------------------------------------------------------------------------
# SKU_BATCH (input-layer batches)
# ---------------------------------------------------------------------------

@composite_router.get("/batches")
def list_batches(request: Request, db=Depends(get_db)):
    try:
        rows = comp.list_batches(db)
        return envelope(request, {"batches": [comp.batch_view(db, r) for r in rows]})
    finally:
        db.close()


@composite_router.post("/batches", dependencies=[Depends(quote_auth.optional_write)])
def create_batch(payload: BatchIn, request: Request, db=Depends(get_db),
                 user: Any = Depends(quote_auth.get_optional_user)):
    try:
        batch = comp.create_batch(db, payload.model_dump(), _operator(user))
        return envelope(request, comp.batch_view(db, batch))
    except Exception as exc:
        raise _op_error(exc)
    finally:
        db.close()


@composite_router.get("/batches/{batch_id}")
def get_batch(batch_id: str, request: Request, db=Depends(get_db)):
    try:
        return envelope(request, comp.batch_view(db, comp.get_batch(db, batch_id)))
    except Exception as exc:
        raise _op_error(exc)
    finally:
        db.close()


@composite_router.patch("/batches/{batch_id}/quantity",
                        dependencies=[Depends(quote_auth.optional_write)])
def adjust_batch(batch_id: str, payload: BatchQuantityIn, request: Request,
                 db=Depends(get_db)):
    try:
        batch = comp.adjust_batch_quantity(db, batch_id, payload.model_dump())
        return envelope(request, comp.batch_view(db, batch))
    except Exception as exc:
        raise _op_error(exc)
    finally:
        db.close()


# ---------------------------------------------------------------------------
# composites
# ---------------------------------------------------------------------------

@composite_router.get("/composites")
def list_composites(request: Request, status: str | None = None,
                    kind: str | None = None, db=Depends(get_db)):
    try:
        rows = comp.list_composites(db, status=status, kind=kind)
        return envelope(request, {"composites": [comp.composite_view(r) for r in rows],
                                  "count": len(rows)})
    finally:
        db.close()


@composite_router.post("/composites", dependencies=[Depends(quote_auth.optional_write)])
def create_composite(payload: CompositeIn, request: Request, db=Depends(get_db),
                     user: Any = Depends(quote_auth.get_optional_user)):
    try:
        data = payload.model_dump()
        operator = _operator(user, data.pop("operator", None))
        return envelope(request, comp.create_composite(db, data, operator))
    except Exception as exc:
        raise _op_error(exc)
    finally:
        db.close()


@composite_router.get("/composites/{composite_id}")
def get_composite(composite_id: str, request: Request, db=Depends(get_db)):
    try:
        return envelope(request, comp.composite_view(comp.get_composite(db, composite_id)))
    except Exception as exc:
        raise _op_error(exc)
    finally:
        db.close()


@composite_router.get("/composites/{composite_id}/versions")
def composite_versions(composite_id: str, request: Request, db=Depends(get_db)):
    try:
        comp.get_composite(db, composite_id)
        return envelope(request, {"composite_id": composite_id,
                                  "versions": comp.composite_versions(db, composite_id)})
    except Exception as exc:
        raise _op_error(exc)
    finally:
        db.close()


@composite_router.post("/composites/{composite_id}/operations",
                       dependencies=[Depends(quote_auth.optional_write)])
def apply_operation(composite_id: str, payload: OperationIn, request: Request,
                    db=Depends(get_db),
                    user: Any = Depends(quote_auth.get_optional_user)):
    try:
        data = payload.model_dump(exclude_none=True)
        operator = _operator(user, data.pop("operator", None))
        result = comp.apply_operation(db, composite_id, data, operator=operator)
        return envelope(request, result)
    except Exception as exc:
        raise _op_error(exc)
    finally:
        db.close()


@composite_router.post("/composites/{composite_id}/recombine",
                       dependencies=[Depends(quote_auth.optional_write)])
def recombine(composite_id: str, payload: RecombineIn, request: Request,
              db=Depends(get_db),
              user: Any = Depends(quote_auth.get_optional_user)):
    try:
        data = payload.model_dump()
        operator = _operator(user, data.pop("operator", None))
        return envelope(request, comp.recombine_composite(db, composite_id, data, operator))
    except Exception as exc:
        raise _op_error(exc)
    finally:
        db.close()


# ---------------------------------------------------------------------------
# special scenario
# ---------------------------------------------------------------------------

@composite_router.post("/scenarios/cast-iron-stack")
def cast_iron_stack_scenario(payload: ScenarioIn, request: Request, db=Depends(get_db)):
    """Large cast-iron crate at the bottom + apparel cartons stacked on top."""
    try:
        return envelope(request, comp.evaluate_top_load_scenario(db, payload.model_dump()))
    except Exception as exc:
        raise _op_error(exc)
    finally:
        db.close()
