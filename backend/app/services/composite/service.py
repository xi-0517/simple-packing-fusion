"""CR-01 B — Composite Loading Unit domain service.

Three-level cargo model::

    CargoType (SKU master, shared attributes)
      -> CargoInstance (one physical piece, unique cargo_id, never merged)
      -> CompositeUnit (VIRTUAL_GROUP or UNITIZED_LOAD)

``SKU_BATCH`` is an *input-layer* grouping only: ``create_batch`` records a
``CompositeBatch`` with ``quantity`` separate ``CargoInstance`` rows.  It is
never a physical unit and cannot be placed in a plan by itself.

Invariants
----------
* Coordinates are integer-ish millimetres rounded to 3 decimals; operations
  never mutate a member's identity or silently drop a remainder piece.
* Every applied operation appends one immutable ``CompositeUnitVersion`` and
  one idempotent ``CompositeOperation`` row.  Preview computes the same state
  but writes nothing; a failed operation writes nothing (rollback).
* ``expected_hash`` (precondition) guards against editing a stale composite.
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.entities import uid
from app.models.rule_v2 import (
    CargoInstance,
    CargoType,
    CompositeBatch,
    CompositeOperation,
    CompositeUnit,
    CompositeUnitVersion,
)

COMPOSITE_KINDS = ("SKU_BATCH", "VIRTUAL_GROUP", "UNITIZED_LOAD")
PHYSICAL_KINDS = ("VIRTUAL_GROUP", "UNITIZED_LOAD")
OP_TYPES = ("MOVE", "LIFT", "ROTATE", "SINGLE_ADJUST", "SPLIT", "EXPAND", "UNPLACE")
_EPS = 0.5  # mm tolerance for overlap checks


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _fail(http_status: int, code: str, message: str, **extra: Any) -> None:
    detail = {"code": code, "message": message}
    detail.update(extra)
    raise HTTPException(status_code=http_status, detail=detail)


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _r3(value: float) -> float:
    return round(float(value) + 0.0, 3)


def _sha(value: Any) -> str:
    return hashlib.sha256(_dumps(value).encode("utf-8")).hexdigest()


def _num(data: dict[str, Any], *keys: str, default: float | None = None) -> float | None:
    for key in keys:
        if key in data and data[key] is not None and data[key] != "":
            try:
                return float(data[key])
            except (TypeError, ValueError):
                _fail(422, "FIELD_NOT_NUMERIC", f"字段 {key} 必须是数值", field=key)
    return default


# ---------------------------------------------------------------------------
# CargoType
# ---------------------------------------------------------------------------

def cargo_type_view(row: CargoType) -> dict[str, Any]:
    return {
        "id": row.id,
        "sku_code": row.sku_code,
        "name": row.name,
        "length_mm": row.length_mm,
        "width_mm": row.width_mm,
        "height_mm": row.height_mm,
        "unit_weight_kg": row.unit_weight_kg,
        "packaging_type": row.packaging_type,
        "can_rotate_90": row.can_rotate_90,
        "orientation": _loads(row.orientation_json, {}),
        "stackable": row.stackable,
        "stackable_known": row.stackable_known,
        "max_stack_layers": row.max_stack_layers,
        "max_top_load_kg": row.max_top_load_kg,
        "top_load_bearing_known": row.top_load_bearing_known,
        "fragile": row.fragile,
        "moisture_sensitive": row.moisture_sensitive,
        "attributes": _loads(row.attributes_json, {}),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def cargo_type_package(row: CargoType, cargo_id: str | None = None) -> dict[str, Any]:
    """Map a CargoType to the package dict consumed by Rule Center V2."""
    return {
        "cargo_id": cargo_id or row.sku_code,
        "cargo_type_id": row.id,
        "sku_code": row.sku_code,
        "cargo_name": row.name,
        "length_mm": row.length_mm,
        "width_mm": row.width_mm,
        "height_mm": row.height_mm,
        "gross_weight_kg": row.unit_weight_kg,
        "weight_kg": row.unit_weight_kg,
        "packaging_type": row.packaging_type,
        "stackable": row.stackable,
        "stackable_known": row.stackable_known,
        "max_stack_layers": row.max_stack_layers,
        "max_top_load_kg": row.max_top_load_kg,
        "top_load_bearing_known": row.top_load_bearing_known,
        "fragile": row.fragile,
        "moisture_sensitive": row.moisture_sensitive,
    }


def create_cargo_type(db: Session, data: dict[str, Any], operator: str | None = None) -> CargoType:
    sku = str(data.get("sku_code") or "").strip()
    if not sku:
        _fail(422, "SKU_CODE_REQUIRED", "sku_code 不能为空")
    if db.query(CargoType).filter(CargoType.sku_code == sku).first() is not None:
        _fail(409, "SKU_CODE_EXISTS", f"SKU {sku} 已存在")
    name = str(data.get("name") or sku).strip()
    dims = []
    for key in ("length_mm", "width_mm", "height_mm"):
        val = _num(data, key)
        if val is None or val <= 0:
            _fail(422, "CARGO_DIMENSION_INVALID", f"{key} 必须为正数", field=key)
        dims.append(val)
    weight = _num(data, "unit_weight_kg", "weight_kg")
    if weight is None or weight < 0:
        _fail(422, "CARGO_WEIGHT_INVALID", "unit_weight_kg 必须为非负数")
    stackable = data.get("stackable")
    stackable_known = bool(data.get("stackable_known", stackable is not None))
    if stackable is not None and not stackable_known:
        stackable_known = True
    row = CargoType(
        sku_code=sku, name=name,
        length_mm=dims[0], width_mm=dims[1], height_mm=dims[2],
        unit_weight_kg=weight,
        packaging_type=data.get("packaging_type"),
        can_rotate_90=bool(data.get("can_rotate_90", True)),
        orientation_json=_dumps(data.get("orientation") or {}),
        stackable=(bool(stackable) if stackable is not None else None),
        stackable_known=stackable_known,
        max_stack_layers=(int(data["max_stack_layers"]) if data.get("max_stack_layers") is not None else None),
        max_top_load_kg=(_num(data, "max_top_load_kg")),
        top_load_bearing_known=bool(data.get("top_load_bearing_known", False)),
        fragile=bool(data.get("fragile", False)),
        moisture_sensitive=bool(data.get("moisture_sensitive", False)),
        attributes_json=_dumps(data.get("attributes") or {}),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def list_cargo_types(db: Session) -> list[CargoType]:
    return db.query(CargoType).order_by(CargoType.sku_code).all()


def get_cargo_type(db: Session, ident: str) -> CargoType:
    row = (db.query(CargoType)
           .filter((CargoType.id == ident) | (CargoType.sku_code == ident)).first())
    if row is None:
        _fail(404, "CARGO_TYPE_NOT_FOUND", f"找不到货物类型 {ident}")
    return row


def update_cargo_type(db: Session, ident: str, data: dict[str, Any]) -> CargoType:
    """Update master attributes.  Missing evidence flags remain explicit."""
    row = get_cargo_type(db, ident)
    simple = ("name", "packaging_type", "can_rotate_90", "stackable", "stackable_known",
              "max_stack_layers", "max_top_load_kg", "top_load_bearing_known",
              "fragile", "moisture_sensitive", "unit_weight_kg",
              "length_mm", "width_mm", "height_mm")
    for key in simple:
        if key in data:
            setattr(row, key, data[key])
    if "attributes" in data:
        row.attributes_json = _dumps(data["attributes"] or {})
    if "orientation" in data:
        row.orientation_json = _dumps(data["orientation"] or {})
    if row.length_mm <= 0 or row.width_mm <= 0 or row.height_mm <= 0:
        _fail(422, "CARGO_DIMENSION_INVALID", "尺寸必须为正数")
    if row.unit_weight_kg < 0:
        _fail(422, "CARGO_WEIGHT_INVALID", "重量不能为负")
    db.commit()
    db.refresh(row)
    return row


# ---------------------------------------------------------------------------
# SKU_BATCH — input-layer quantity batch
# ---------------------------------------------------------------------------

def instance_view(row: CargoInstance) -> dict[str, Any]:
    return {
        "id": row.id,
        "cargo_id": row.cargo_id,
        "cargo_type_id": row.cargo_type_id,
        "batch_id": row.batch_id,
        "instance_index": row.instance_index,
        "length_mm": row.length_mm,
        "width_mm": row.width_mm,
        "height_mm": row.height_mm,
        "weight_kg": row.weight_kg,
        "status": row.status,
        "composite_id": row.composite_id,
    }


def batch_view(db: Session, row: CompositeBatch) -> dict[str, Any]:
    instances = (db.query(CargoInstance)
                 .filter(CargoInstance.batch_id == row.id,
                         CargoInstance.status == "ACTIVE")
                 .order_by(CargoInstance.instance_index).all())
    return {
        "id": row.id,
        "mode": "SKU_BATCH",
        "is_physical_unit": False,
        "is_input_layer_only": True,
        "cargo_type_id": row.cargo_type_id,
        "batch_code": row.batch_code,
        "name": row.name,
        "quantity": row.quantity,
        "active_count": len(instances),
        "total_weight_kg": row.total_weight_kg,
        "cargo_ids": [i.cargo_id for i in instances],
        "instances": [instance_view(i) for i in instances],
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def create_batch(db: Session, data: dict[str, Any], operator: str | None = None) -> CompositeBatch:
    type_row = None
    if data.get("cargo_type_id"):
        type_row = get_cargo_type(db, str(data["cargo_type_id"]))
    elif data.get("sku_code"):
        type_row = get_cargo_type(db, str(data["sku_code"]))
    if type_row is None:
        _fail(422, "CARGO_TYPE_REQUIRED", "必须提供 cargo_type_id 或 sku_code")
    try:
        quantity = int(data.get("quantity") or 0)
    except (TypeError, ValueError):
        quantity = 0
    if quantity <= 0 or quantity > 5000:
        _fail(422, "BATCH_QUANTITY_INVALID", "quantity 必须为 1..5000 的整数")
    existing_codes = {r.batch_code for r in db.query(CompositeBatch).all()}
    batch_code = str(data.get("batch_code") or "").strip()
    if not batch_code:
        seq = 1
        while f"{type_row.sku_code}-B{seq:02d}" in existing_codes:
            seq += 1
        batch_code = f"{type_row.sku_code}-B{seq:02d}"
    elif batch_code in existing_codes:
        _fail(409, "BATCH_CODE_EXISTS", f"批次号 {batch_code} 已存在")
        # unreachable
    batch = CompositeBatch(
        cargo_type_id=type_row.id, batch_code=batch_code,
        name=str(data.get("name") or f"{type_row.name} × {quantity}"),
        quantity=quantity, total_weight_kg=_r3(quantity * type_row.unit_weight_kg),
    )
    db.add(batch)
    db.flush()
    for i in range(quantity):
        db.add(CargoInstance(
            cargo_type_id=type_row.id, batch_id=batch.id,
            cargo_id=f"{batch_code}-{i + 1:04d}", instance_index=i,
            length_mm=type_row.length_mm, width_mm=type_row.width_mm,
            height_mm=type_row.height_mm, weight_kg=type_row.unit_weight_kg,
            status="ACTIVE",
        ))
    db.commit()
    db.refresh(batch)
    return batch


def list_batches(db: Session) -> list[CompositeBatch]:
    return db.query(CompositeBatch).order_by(CompositeBatch.created_at).all()


def get_batch(db: Session, batch_id: str) -> CompositeBatch:
    row = db.get(CompositeBatch, batch_id)
    if row is None:
        _fail(404, "BATCH_NOT_FOUND", f"找不到批次 {batch_id}")
    return row


def adjust_batch_quantity(db: Session, batch_id: str, data: dict[str, Any]) -> CompositeBatch:
    """Grow/shrink a SKU batch; shrinking never touches instances already in units."""
    batch = get_batch(db, batch_id)
    type_row = db.get(CargoType, batch.cargo_type_id)
    try:
        new_qty = int(data.get("quantity"))
    except (TypeError, ValueError):
        _fail(422, "BATCH_QUANTITY_INVALID", "quantity 必须为整数")
    if new_qty <= 0 or new_qty > 5000:
        _fail(422, "BATCH_QUANTITY_INVALID", "quantity 必须为 1..5000 的整数")
    active = (db.query(CargoInstance)
              .filter(CargoInstance.batch_id == batch.id,
                      CargoInstance.status == "ACTIVE")
              .order_by(CargoInstance.instance_index).all())
    current = len(active)
    if new_qty > current:
        # Include RETIRED rows so a grow after shrink never reuses a cargo_id
        # that already existed (cargo_instances.cargo_id is globally unique).
        all_rows = (db.query(CargoInstance)
                    .filter(CargoInstance.batch_id == batch.id).all())
        max_index = max((i.instance_index for i in all_rows), default=-1)
        for offset in range(1, new_qty - current + 1):
            idx = max_index + offset
            db.add(CargoInstance(
                cargo_type_id=batch.cargo_type_id, batch_id=batch.id,
                cargo_id=f"{batch.batch_code}-{idx + 1:04d}", instance_index=idx,
                length_mm=type_row.length_mm, width_mm=type_row.width_mm,
                height_mm=type_row.height_mm, weight_kg=type_row.unit_weight_kg,
                status="ACTIVE",
            ))
    elif new_qty < current:
        removable = [i for i in reversed(active) if not i.composite_id]
        need = current - new_qty
        if len(removable) < need:
            _fail(409, "BATCH_INSTANCE_IN_USE",
                  "待减少的货物实例已被组合单元占用，不能直接从批次删除",
                  in_use=current - len(removable), need=need)
        for inst in removable[:need]:
            inst.status = "RETIRED"
    batch.quantity = new_qty
    batch.total_weight_kg = _r3(new_qty * type_row.unit_weight_kg)
    batch.name = f"{type_row.name} × {new_qty}"
    db.commit()
    db.refresh(batch)
    return batch


# ---------------------------------------------------------------------------
# geometry
# ---------------------------------------------------------------------------

def _footprint(member: dict[str, Any]) -> tuple[float, float]:
    rot = int(member.get("rotation") or 0) % 360
    L, W = float(member["length_mm"]), float(member["width_mm"])
    if rot in (90, 270):
        return W, L
    return L, W


def _rotate_vec(x: float, y: float, angle: int) -> tuple[float, float]:
    a = angle % 360
    if a == 90:
        return -y, x
    if a == 180:
        return -x, -y
    if a == 270:
        return y, -x
    return x, y


def _member_world(member: dict[str, Any], origin: dict[str, float]) -> dict[str, Any]:
    local = member.get("local") or {}
    return {
        "x": _r3(float(origin.get("x", 0)) + float(local.get("x", 0))),
        "y": _r3(float(origin.get("y", 0)) + float(local.get("y", 0))),
        "z": _r3(float(origin.get("z", 0)) + float(local.get("z", 0))),
    }


def compute_envelope(state: dict[str, Any]) -> dict[str, Any]:
    origin = state["origin"]
    kind = state["composite_kind"]
    if kind == "UNITIZED_LOAD":
        spec = state.get("unitized_spec") or {}
        outer_l = float(spec.get("outer_length_mm") or spec.get("length_mm") or 0)
        outer_w = float(spec.get("outer_width_mm") or spec.get("width_mm") or 0)
        outer_h = float(spec.get("outer_height_mm") or spec.get("height_mm") or 0)
        rotated = bool(state.get("unit_rotated_90"))
        length, width = (outer_w, outer_l) if rotated else (outer_l, outer_w)
        gross = float(spec.get("gross_weight_kg") or state.get("total_weight_kg") or 0)
        return {
            "length_mm": _r3(length), "width_mm": _r3(width), "height_mm": _r3(outer_h),
            "origin": {k: _r3(float(origin.get(k, 0))) for k in ("x", "y", "z")},
            "gross_weight_kg": _r3(gross),
            "volume_m3": _r3(length * width * outer_h / 1e9),
            "max_x_mm": _r3(float(origin.get("x", 0)) + length),
            "max_y_mm": _r3(float(origin.get("y", 0)) + width),
            "max_z_mm": _r3(float(origin.get("z", 0)) + outer_h),
        }
    members = state.get("members") or []
    max_x = max_y = max_z = 0.0
    weight = 0.0
    for m in members:
        fx, fy = _footprint(m)
        local = m.get("local") or {}
        max_x = max(max_x, float(local.get("x", 0)) + fx)
        max_y = max(max_y, float(local.get("y", 0)) + fy)
        max_z = max(max_z, float(local.get("z", 0)) + float(m["height_mm"]))
        weight += float(m.get("weight_kg") or 0)
    ox, oy, oz = float(origin.get("x", 0)), float(origin.get("y", 0)), float(origin.get("z", 0))
    return {
        "length_mm": _r3(max_x), "width_mm": _r3(max_y), "height_mm": _r3(max_z),
        "origin": {"x": _r3(ox), "y": _r3(oy), "z": _r3(oz)},
        "gross_weight_kg": _r3(weight),
        "volume_m3": _r3(max_x * max_y * max_z / 1e9),
        "max_x_mm": _r3(ox + max_x), "max_y_mm": _r3(oy + max_y),
        "max_z_mm": _r3(oz + max_z),
    }


def _has_overlap(a: dict[str, Any], b: dict[str, Any]) -> bool:
    ax, ay = _footprint(a)
    bx, by = _footprint(b)
    al, bl = a["local"], b["local"]
    ox = min(al["x"] + ax, bl["x"] + bx) - max(al["x"], bl["x"])
    oy = min(al["y"] + ay, bl["y"] + by) - max(al["y"], bl["y"])
    oz = min(al["z"] + a["height_mm"], bl["z"] + b["height_mm"]) - max(al["z"], bl["z"])
    return ox > _EPS and oy > _EPS and oz > _EPS


def _check_overlaps(members: list[dict[str, Any]]) -> None:
    for i in range(len(members)):
        for j in range(i + 1, len(members)):
            if _has_overlap(members[i], members[j]):
                _fail(422, "COMPOSITE_MEMBER_OVERLAP",
                      "组合内成员几何重叠，请调整位置",
                      cargo_ids=[members[i]["cargo_id"], members[j]["cargo_id"]])


def layout_members(
    instances: list[tuple[CargoInstance, CargoType]],
    layout: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Arrange members on a rows×cols grid, layer by layer.

    Non-divisible quantities are NOT dropped: the remainder occupies the final
    partial layer in row-major order (``remainder_count`` / ``remainder_policy``).
    """
    layout = dict(layout or {})
    rows = int(layout.get("rows") or 4)
    cols = int(layout.get("cols") or 3)
    if rows < 1 or cols < 1 or rows > 50 or cols > 50:
        _fail(422, "LAYOUT_INVALID", "rows/cols 必须在 1..50 之间")
    gap = float(layout.get("gap_mm") or 0.0)
    if gap < 0:
        _fail(422, "LAYOUT_INVALID", "gap_mm 不能为负")
    n = len(instances)
    if n == 0:
        return [], {"rows": rows, "cols": cols, "layers": 0, "count": 0}
    # Uniform grid slot sized by the largest footprint/height among members.
    slot_x = max((max(i.width_mm, i.length_mm) for i, _ in instances), default=0.0)
    # Use intrinsic orientation: default rotation 0 -> footprint (length, width)
    slot_x = max(float(i.length_mm) for i, _ in instances)
    slot_y = max(float(i.width_mm) for i, _ in instances)
    slot_z = max(float(i.height_mm) for i, _ in instances)
    per_layer = rows * cols
    layers = math.ceil(n / per_layer)
    explicit_layers = layout.get("layers")
    if explicit_layers is not None and int(explicit_layers) > layers:
        layers = int(explicit_layers)
    members: list[dict[str, Any]] = []
    for idx, (inst, type_row) in enumerate(instances):
        layer = idx // per_layer
        within = idx % per_layer
        row = within // cols
        col = within % cols
        rotation = 0
        if (type_row.can_rotate_90 is False) or (rows == 1 and cols == 1):
            rotation = 0
        members.append({
            "cargo_id": inst.cargo_id,
            "instance_id": inst.id,
            "cargo_type_id": inst.cargo_type_id,
            "sku_code": type_row.sku_code,
            "length_mm": float(inst.length_mm),
            "width_mm": float(inst.width_mm),
            "height_mm": float(inst.height_mm),
            "weight_kg": float(inst.weight_kg),
            "rotation": rotation,
            "tier": layer,
            "can_rotate_90": bool(type_row.can_rotate_90),
            "local": {
                "x": _r3(col * (slot_x + gap)),
                "y": _r3(row * (slot_y + gap)),
                "z": _r3(layer * (slot_z + gap)),
            },
        })
    remainder = n % per_layer
    full_layers = n // per_layer
    spec = {
        "rows": rows,
        "cols": cols,
        "layers": layers,
        "per_layer": per_layer,
        "capacity_per_layer": per_layer,
        "count": n,
        "full_layers": full_layers,
        "remainder_count": remainder,
        "remainder_policy": "KEEP_AS_PARTIAL_LAYER" if remainder else "EXACT_FIT",
        "remainder_groups": ([remainder] if remainder else []),
        "slot_mm": {"x": _r3(slot_x), "y": _r3(slot_y), "z": _r3(slot_z)},
        "gap_mm": gap,
    }
    return members, spec


def _state_hash(state: dict[str, Any]) -> str:
    return _sha({
        "composite_id": state.get("composite_id"),
        "name": state.get("name"),
        "composite_kind": state.get("composite_kind"),
        "status": state.get("status"),
        "origin": state.get("origin"),
        "layout_spec": state.get("layout_spec"),
        "unitized_spec": state.get("unitized_spec"),
        "members": [
            {
                "cargo_id": m["cargo_id"],
                "local": m["local"],
                "rotation": int(m.get("rotation") or 0),
                "length_mm": m["length_mm"],
                "width_mm": m["width_mm"],
                "height_mm": m["height_mm"],
                "weight_kg": m["weight_kg"],
                "tier": int(m.get("tier") or 0),
            }
            for m in state.get("members") or []
        ],
        "envelope": state.get("envelope"),
    })


def _state_from_unit(unit: CompositeUnit) -> dict[str, Any]:
    envelope = _loads(unit.envelope_json, {})
    return {
        "composite_id": unit.id,
        "name": unit.name,
        "composite_kind": unit.composite_kind,
        "status": unit.status,
        "origin": dict(envelope.get("origin") or {"x": 0.0, "y": 0.0, "z": 0.0}),
        "layout_spec": _loads(unit.layout_spec_json, {}),
        "unitized_spec": _loads(unit.unitized_spec_json, None),
        "members": _loads(unit.members_json, []),
        "envelope": envelope,
        "total_count": unit.total_count,
        "total_weight_kg": unit.total_weight_kg,
        "batch_id": unit.batch_id,
    }


def composite_view(unit: CompositeUnit) -> dict[str, Any]:
    envelope = _loads(unit.envelope_json, {})
    members = _loads(unit.members_json, [])
    origin = envelope.get("origin") or {"x": 0.0, "y": 0.0, "z": 0.0}
    world_members = []
    for m in members:
        world_members.append({
            "cargo_id": m["cargo_id"],
            "cargo_type_id": m.get("cargo_type_id"),
            "sku_code": m.get("sku_code"),
            "local": m.get("local"),
            "world": _member_world(m, origin),
            "rotation": int(m.get("rotation") or 0),
            "rotated": int(m.get("rotation") or 0) % 180 == 90,
            "length_mm": m.get("length_mm"),
            "width_mm": m.get("width_mm"),
            "height_mm": m.get("height_mm"),
            "weight_kg": m.get("weight_kg"),
            "tier": m.get("tier", 0),
        })
    return {
        "id": unit.id,
        "composite_id": unit.id,
        "name": unit.name,
        "composite_kind": unit.composite_kind,
        "is_physical_unit": True,
        "is_single_entity": unit.composite_kind == "UNITIZED_LOAD",
        "batch_id": unit.batch_id,
        "status": unit.status,
        "origin": origin,
        "envelope": envelope,
        "layout_spec": _loads(unit.layout_spec_json, {}),
        "unitized_spec": _loads(unit.unitized_spec_json, None),
        "members": world_members,
        "member_count": len(world_members),
        "total_count": unit.total_count,
        "total_weight_kg": unit.total_weight_kg,
        "plan_ref": unit.plan_ref,
        "current_version": unit.current_version,
        "current_hash": unit.current_hash,
        "created_by": unit.created_by,
        "created_at": unit.created_at.isoformat() if unit.created_at else None,
        "updated_at": unit.updated_at.isoformat() if unit.updated_at else None,
    }


def get_composite(db: Session, composite_id: str) -> CompositeUnit:
    unit = db.get(CompositeUnit, composite_id)
    if unit is None:
        _fail(404, "COMPOSITE_NOT_FOUND", f"找不到组合单元 {composite_id}")
    return unit


def list_composites(db: Session, *, status: str | None = None,
                    kind: str | None = None) -> list[CompositeUnit]:
    q = db.query(CompositeUnit)
    if status:
        q = q.filter(CompositeUnit.status == status.upper())
    if kind:
        q = q.filter(CompositeUnit.composite_kind == kind.upper())
    return q.order_by(CompositeUnit.created_at).all()


def composite_versions(db: Session, composite_id: str) -> list[dict[str, Any]]:
    rows = (db.query(CompositeUnitVersion)
            .filter(CompositeUnitVersion.composite_id == composite_id)
            .order_by(CompositeUnitVersion.version).all())
    return [{
        "id": r.id,
        "composite_id": r.composite_id,
        "version": r.version,
        "content_hash": r.content_hash,
        "operation_id": r.operation_id,
        "operator": r.operator,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    } for r in rows]


# ---------------------------------------------------------------------------
# creation
# ---------------------------------------------------------------------------

def _resolve_instances(db: Session, data: dict[str, Any],
                       *, release_from: str | None = None) -> list[tuple[CargoInstance, CargoType]]:
    cargo_ids = list(data.get("cargo_ids") or [])
    batch_id = data.get("batch_id")
    if cargo_ids:
        instances = (db.query(CargoInstance)
                     .filter(CargoInstance.cargo_id.in_(cargo_ids),
                             CargoInstance.status == "ACTIVE").all())
        found = {i.cargo_id for i in instances}
        missing = [cid for cid in cargo_ids if cid not in found]
        if missing:
            _fail(404, "CARGO_INSTANCE_NOT_FOUND", "部分货物实例不存在或已失效",
                  cargo_ids=missing[:20])
        order = {cid: idx for idx, cid in enumerate(cargo_ids)}
        instances.sort(key=lambda i: order.get(i.cargo_id, 0))
        if len(set(cargo_ids)) != len(cargo_ids):
            _fail(422, "CARGO_ID_DUPLICATE", "cargo_ids 中存在重复项")
    elif batch_id:
        batch = get_batch(db, str(batch_id))
        instances = (db.query(CargoInstance)
                     .filter(CargoInstance.batch_id == batch.id,
                             CargoInstance.status == "ACTIVE")
                     .order_by(CargoInstance.instance_index).all())
        if not instances:
            _fail(422, "BATCH_EMPTY", "该批次没有可用货物实例")
    else:
        _fail(422, "MEMBERS_REQUIRED", "必须提供 cargo_ids 或 batch_id")
    for inst in instances:
        if inst.composite_id and inst.composite_id != release_from:
            owner = db.get(CompositeUnit, inst.composite_id)
            if owner is not None and owner.status in ("ACTIVE", "UNPLACED"):
                _fail(409, "CARGO_ALREADY_IN_COMPOSITE",
                      f"货物 {inst.cargo_id} 已属于组合单元 {owner.id}",
                      cargo_id=inst.cargo_id, composite_id=owner.id)
    types = {t.id: t for t in db.query(CargoType)
             .filter(CargoType.id.in_({i.cargo_type_id for i in instances})).all()}
    return [(inst, types[inst.cargo_type_id]) for inst in instances]


def _validate_unique_members(instances: list[tuple[CargoInstance, CargoType]]) -> None:
    seen: set[str] = set()
    for inst, _ in instances:
        if inst.cargo_id in seen:
            _fail(422, "CARGO_ID_DUPLICATE", f"成员 {inst.cargo_id} 重复")
        seen.add(inst.cargo_id)


def _build_group_state(
    db: Session, composite_id: str, name: str, data: dict[str, Any],
    instances: list[tuple[CargoInstance, CargoType]], *, batch_id: str | None = None,
) -> dict[str, Any]:
    layout = data.get("layout") or {}
    members, spec = layout_members(instances, layout)
    origin_in = data.get("origin") or {}
    origin = {
        "x": _r3(_num(origin_in, "x", default=_num(data, "x", default=0.0)) or 0.0),
        "y": _r3(_num(origin_in, "y", default=_num(data, "y", default=0.0)) or 0.0),
        "z": _r3(_num(origin_in, "z", default=_num(data, "z", default=0.0)) or 0.0),
    }
    if origin["z"] < 0:
        _fail(422, "COMPOSITE_Z_NEGATIVE", "组合原点 z 不能为负")
    _check_overlaps(members)
    state: dict[str, Any] = {
        "composite_id": composite_id,
        "name": name,
        "composite_kind": "VIRTUAL_GROUP",
        "status": "ACTIVE",
        "origin": origin,
        "layout_spec": spec,
        "unitized_spec": None,
        "members": members,
        "batch_id": batch_id,
        "total_count": len(members),
        "total_weight_kg": _r3(sum(m["weight_kg"] for m in members)),
    }
    state["envelope"] = compute_envelope(state)
    return state


def _build_unitized_state(
    db: Session, composite_id: str, name: str, data: dict[str, Any],
    instances: list[tuple[CargoInstance, CargoType]],
) -> dict[str, Any]:
    spec_in = data.get("unitized_spec") or {}
    outer_l = _num(spec_in, "outer_length_mm", "length_mm")
    outer_w = _num(spec_in, "outer_width_mm", "width_mm")
    outer_h = _num(spec_in, "outer_height_mm", "height_mm")
    gross = _num(spec_in, "gross_weight_kg", "weight_kg")
    if not outer_l or not outer_w or not outer_h or outer_l <= 0 or outer_w <= 0 or outer_h <= 0:
        _fail(422, "UNITIZED_SPEC_INVALID",
              "UNITIZED_LOAD 必须提供外廓尺寸 outer_length_mm/outer_width_mm/outer_height_mm")
    if gross is None or gross <= 0:
        _fail(422, "UNITIZED_SPEC_INVALID", "UNITIZED_LOAD 必须提供 gross_weight_kg")
    tare = _num(spec_in, "tare_weight_kg", default=0.0) or 0.0
    members: list[dict[str, Any]] = []
    member_weight = 0.0
    if instances:
        members, spec = layout_members(instances, data.get("layout") or {"rows": 1, "cols": len(instances)})
        env = compute_envelope({"composite_kind": "VIRTUAL_GROUP", "origin": {"x": 0, "y": 0, "z": 0}, "members": members})
        if env["length_mm"] > outer_l + 1e-6 or env["width_mm"] > outer_w + 1e-6 or env["height_mm"] > outer_h + 1e-6:
            _fail(422, "UNITIZED_MEMBERS_EXCEED_OUTER",
                  "成员排布超出单元外廓尺寸", outer={"length_mm": outer_l, "width_mm": outer_w, "height_mm": outer_h},
                  members_envelope={"length_mm": env["length_mm"], "width_mm": env["width_mm"], "height_mm": env["height_mm"]})
        member_weight = sum(m["weight_kg"] for m in members)
        if member_weight + tare > gross + 0.01:
            _fail(422, "UNITIZED_WEIGHT_EXCEEDS_GROSS",
                  "成员重量与皮重之和超过单元毛重", member_weight_kg=member_weight,
                  tare_weight_kg=tare, gross_weight_kg=gross)
    unitized_spec = {
        "outer_length_mm": outer_l, "outer_width_mm": outer_w, "outer_height_mm": outer_h,
        "gross_weight_kg": gross, "tare_weight_kg": tare,
        "pallet_type": spec_in.get("pallet_type"),
        "stackable": spec_in.get("stackable"),
        "max_stack_layers": spec_in.get("max_stack_layers"),
        "max_top_load_kg": spec_in.get("max_top_load_kg"),
        "wrapping": spec_in.get("wrapping"),
        "seal_no": spec_in.get("seal_no"),
        "single_entity": True,
    }
    origin_in = data.get("origin") or {}
    origin = {
        "x": _r3(_num(origin_in, "x", default=_num(data, "x", default=0.0)) or 0.0),
        "y": _r3(_num(origin_in, "y", default=_num(data, "y", default=0.0)) or 0.0),
        "z": _r3(_num(origin_in, "z", default=_num(data, "z", default=0.0)) or 0.0),
    }
    if origin["z"] < 0:
        _fail(422, "COMPOSITE_Z_NEGATIVE", "组合原点 z 不能为负")
    state: dict[str, Any] = {
        "composite_id": composite_id,
        "name": name,
        "composite_kind": "UNITIZED_LOAD",
        "status": "ACTIVE",
        "origin": origin,
        "layout_spec": {"rows": 1, "cols": len(members), "layers": 1, "count": len(members)},
        "unitized_spec": unitized_spec,
        "members": members,
        "batch_id": None,
        "unit_rotated_90": False,
        "total_count": len(members) or 1,
        "total_weight_kg": _r3(gross),
    }
    state["envelope"] = compute_envelope(state)
    return state


def _persist_new_composite(
    db: Session, unit: CompositeUnit, state: dict[str, Any], *, operation_id: str,
    operator: str | None, extra_version_op: str = "CREATE",
) -> CompositeUnit:
    content_hash = _state_hash(state)
    unit.name = state["name"]
    unit.composite_kind = state["composite_kind"]
    unit.batch_id = state.get("batch_id")
    unit.layout_spec_json = _dumps(state["layout_spec"])
    unit.members_json = _dumps(state["members"])
    unit.envelope_json = _dumps(state["envelope"])
    unit.total_count = int(state["total_count"])
    unit.total_weight_kg = float(state["total_weight_kg"])
    unit.unitized_spec_json = (_dumps(state["unitized_spec"])
                               if state.get("unitized_spec") else None)
    unit.plan_ref = state.get("plan_ref")
    unit.current_version = 1
    unit.current_hash = content_hash
    unit.status = state["status"]
    unit.created_by = operator
    db.add(unit)
    db.flush()
    db.add(CompositeUnitVersion(
        composite_id=unit.id, version=1,
        content_json=_dumps({**state, "version": 1, "op_type": extra_version_op}),
        content_hash=content_hash, operation_id=operation_id, operator=operator,
    ))
    for m in state["members"]:
        inst = db.get(CargoInstance, m["instance_id"])
        if inst is not None:
            inst.composite_id = unit.id
    return unit


def create_composite(db: Session, data: dict[str, Any], operator: str | None = None) -> dict[str, Any]:
    kind = str(data.get("composite_kind") or data.get("kind") or "VIRTUAL_GROUP").upper()
    if kind == "SKU_BATCH":
        batch = create_batch(db, data, operator)
        return {"mode": "SKU_BATCH", "is_physical_unit": False,
                "is_input_layer_only": True, "batch": batch_view(db, batch),
                "message": "SKU_BATCH 仅为输入层批量，不生成物理组合单元；请用实例创建 VIRTUAL_GROUP 或 UNITIZED_LOAD"}
    if kind not in PHYSICAL_KINDS:
        _fail(422, "COMPOSITE_KIND_INVALID", f"composite_kind 必须是 {COMPOSITE_KINDS} 之一")
    if kind == "UNITIZED_LOAD" and not data.get("cargo_ids") and not data.get("batch_id"):
        # P3.1：整箱 / 托盘自身即单一不可分实体时，无散件成员（空 cargo_ids 且
        # 不引用批次）；成员包络/重量校验天然通过，total_count=1。
        # 仅对 UNITIZED_LOAD 放开，VIRTUAL_GROUP 仍走 MEMBERS_REQUIRED。
        instances: list[tuple[CargoInstance, CargoType]] = []
    else:
        instances = _resolve_instances(db, data)
    _validate_unique_members(instances)
    name = str(data.get("name") or "").strip()
    if not name:
        name = f"组合-{kind}-{len(instances)}件"
    unit = CompositeUnit(id=uid(), name=name, composite_kind=kind)
    if kind == "VIRTUAL_GROUP":
        if len(instances) < 1:
            _fail(422, "MEMBERS_REQUIRED", "虚拟货组至少需要 1 件货物")
        if not name:
            _fail(422, "COMPOSITE_NAME_REQUIRED", "组合名称不能为空")
        state = _build_group_state(db, unit.id, name, data, instances,
                                   batch_id=(str(data["batch_id"]) if data.get("batch_id") else None))
    else:
        state = _build_unitized_state(db, unit.id, name, data, instances)
        # UNITIZED_LOAD may reference a single batch for traceability only.
        state["batch_id"] = str(data["batch_id"]) if data.get("batch_id") else None
    operation_id = str(data.get("operation_id") or f"CREATE:{unit.id}").strip()
    _persist_new_composite(db, unit, state, operation_id=operation_id, operator=operator)
    db.commit()
    db.refresh(unit)
    view = composite_view(unit)
    view["operation_id"] = operation_id
    view["version"] = 1
    view["content_hash"] = unit.current_hash
    return view


# ---------------------------------------------------------------------------
# operations (pure state transitions)
# ---------------------------------------------------------------------------

def _param(data: dict[str, Any], key: str, top: dict[str, Any], default: Any = None) -> Any:
    if key in data:
        return data[key]
    if key in top:
        return top[key]
    return default


def _extract_params(data: dict[str, Any]) -> dict[str, Any]:
    raw = data.get("params")
    params = dict(raw) if isinstance(raw, dict) else {}
    for key in ("dx", "dy", "dz", "x", "y", "z", "angle", "rotation", "cargo_id",
                "cargo_ids", "slot", "slot_index"):
        if key in data and key not in params:
            params[key] = data[key]
    return params


def _apply_op(state: dict[str, Any], op_type: str, params: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    import copy

    new = copy.deepcopy(state)
    new["members"] = new.get("members") or []
    detached: list[dict[str, Any]] = []
    kind = new["composite_kind"]

    if op_type in ("MOVE", "LIFT"):
        origin = new["origin"]
        if "z" in params and params.get("z") is not None and op_type == "LIFT":
            dz = float(params["z"]) - float(origin.get("z", 0))
        elif "z" in params and params.get("z") is not None and "dz" not in params:
            dz = float(params["z"]) - float(origin.get("z", 0))
        else:
            dz = float(params.get("dz") or 0)
        dx = float(params.get("dx") or 0)
        dy = float(params.get("dy") or 0)
        new_origin = {
            "x": _r3(float(origin.get("x", 0)) + dx),
            "y": _r3(float(origin.get("y", 0)) + dy),
            "z": _r3(float(origin.get("z", 0)) + dz),
        }
        if new_origin["z"] < -1e-6:
            _fail(422, "COMPOSITE_Z_NEGATIVE", "移动后组合 z 坐标为负（不得低于地面）")
        new["origin"] = new_origin
        # Members' local coordinates are untouched: relative layout preserved.
        new["envelope"] = compute_envelope(new)
        return new, detached

    if op_type == "ROTATE":
        try:
            angle = int(params.get("angle", params.get("rotation", 0)))
        except (TypeError, ValueError):
            angle = 0
        angle = angle % 360
        if angle not in (90, 180, 270):
            _fail(422, "ROTATE_ANGLE_INVALID", "整体旋转角度仅支持 90/180/270")
        origin = new["origin"]
        if kind == "UNITIZED_LOAD":
            if angle in (90, 270):
                new["unit_rotated_90"] = not bool(state.get("unit_rotated_90"))
            # Rotate embedded members consistently when present.
            members = new["members"]
            if members:
                new.update(_rotate_members(state, members, angle, origin))
            new["envelope"] = compute_envelope(new)
            return new, detached
        rotated = _rotate_members(state, new["members"], angle, origin)
        new.update(rotated)
        new["envelope"] = compute_envelope(new)
        return new, detached

    if op_type == "SINGLE_ADJUST":
        cid = str(params.get("cargo_id") or "").strip()
        if not cid:
            _fail(422, "CARGO_ID_REQUIRED", "单件调整必须指定 cargo_id")
        member = next((m for m in new["members"] if m["cargo_id"] == cid), None)
        if member is None:
            _fail(404, "MEMBER_NOT_FOUND", f"组合中不存在成员 {cid}")
        if params.get("rotation") is not None:
            rot = int(params["rotation"]) % 360
            if rot not in (0, 90, 180, 270):
                _fail(422, "ROTATE_ANGLE_INVALID", "单件旋转角度仅支持 0/90/180/270")
            if rot % 180 == 90 and not member.get("can_rotate_90", True):
                _fail(422, "ROTATE_NOT_ALLOWED", f"货物 {cid} 不允许 90° 旋转")
            current_rot = int(member.get("rotation") or 0)
            if (rot - current_rot) % 360 not in (0, 90, 180, 270):
                _fail(422, "ROTATE_ANGLE_INVALID", "旋转角度必须为 90° 的倍数")
            member["rotation"] = rot
        local = member["local"]
        new_local = {
            "x": _r3(float(local.get("x", 0)) + float(params.get("dx") or 0)),
            "y": _r3(float(local.get("y", 0)) + float(params.get("dy") or 0)),
            "z": _r3(float(local.get("z", 0)) + float(params.get("dz") or 0)),
        }
        if new_local["x"] < -1e-6 or new_local["y"] < -1e-6 or new_local["z"] < -1e-6:
            _fail(422, "COMPOSITE_NEGATIVE_LOCAL", "单件调整后局部坐标不能为负")
        member["local"] = new_local
        _check_overlaps(new["members"])
        new["envelope"] = compute_envelope(new)
        return new, detached

    if op_type == "SPLIT":
        if kind != "VIRTUAL_GROUP":
            _fail(422, "SPLIT_UNSUPPORTED_UNITIZED", " UNITIZED_LOAD 是单一实体，不支持拆分；请使用 EXPAND 或 UNPLACE")
        ids = params.get("cargo_ids") or []
        if not isinstance(ids, list) or not ids:
            _fail(422, "SPLIT_CARGO_IDS_REQUIRED", "SPLIT 必须提供 cargo_ids")
        member_ids = [m["cargo_id"] for m in new["members"]]
        missing = [c for c in ids if c not in member_ids]
        if missing:
            _fail(404, "MEMBER_NOT_FOUND", "部分成员不在该组合中", cargo_ids=missing[:20])
        keep = [m for m in new["members"] if m["cargo_id"] not in set(ids)]
        if not keep:
            _fail(422, "SPLIT_INVALID_SCOPE", "不能拆分全部成员；请使用 EXPAND 展开")
        origin = new["origin"]
        for m in new["members"]:
            if m["cargo_id"] in set(ids):
                detached.append({
                    "cargo_id": m["cargo_id"], "instance_id": m.get("instance_id"),
                    "local": m["local"], "world": _member_world(m, origin),
                    "rotation": int(m.get("rotation") or 0),
                    "length_mm": m["length_mm"], "width_mm": m["width_mm"],
                    "height_mm": m["height_mm"], "weight_kg": m["weight_kg"],
                })
        new["members"] = keep
        new["total_count"] = len(keep)
        new["total_weight_kg"] = _r3(sum(m["weight_kg"] for m in keep))
        new["envelope"] = compute_envelope(new)
        return new, detached

    if op_type == "EXPAND":
        if kind != "VIRTUAL_GROUP":
            _fail(422, "EXPAND_UNSUPPORTED_UNITIZED", "UNITIZED_LOAD 为实体集成，不能展开为散件")
        origin = new["origin"]
        for m in new["members"]:
            detached.append({
                "cargo_id": m["cargo_id"], "instance_id": m.get("instance_id"),
                "local": m["local"], "world": _member_world(m, origin),
                "rotation": int(m.get("rotation") or 0),
                "length_mm": m["length_mm"], "width_mm": m["width_mm"],
                "height_mm": m["height_mm"], "weight_kg": m["weight_kg"],
            })
        new["status"] = "EXPANDED"
        return new, detached

    if op_type == "UNPLACE":
        new["status"] = "UNPLACED"
        return new, detached

    _fail(422, "OP_TYPE_INVALID", f"不支持的操作类型 {op_type}，可选 {OP_TYPES}")


def _rotate_members(state: dict[str, Any], members: list[dict[str, Any]],
                    angle: int, origin: dict[str, float]) -> dict[str, Any]:
    out_members: list[dict[str, Any]] = []
    for m in members:
        fx, fy = _footprint(m)
        local = m.get("local") or {}
        cx = float(local.get("x", 0)) + fx / 2.0
        cy = float(local.get("y", 0)) + fy / 2.0
        rcx, rcy = _rotate_vec(cx, cy, angle)
        new_rot = (int(m.get("rotation") or 0) + angle) % 360
        nm = dict(m)
        nm["rotation"] = new_rot
        nfx, nfy = _footprint(nm)
        nm["local"] = {"x": rcx - nfx / 2.0, "y": rcy - nfy / 2.0, "z": float(local.get("z", 0))}
        out_members.append(nm)
    min_x = min((m["local"]["x"] for m in out_members), default=0.0)
    min_y = min((m["local"]["y"] for m in out_members), default=0.0)
    shift_x, shift_y = -min_x, -min_y
    if abs(shift_x) > 1e-6 or abs(shift_y) > 1e-6:
        for m in out_members:
            m["local"]["x"] = _r3(m["local"]["x"] + shift_x)
            m["local"]["y"] = _r3(m["local"]["y"] + shift_y)
    new_origin = {
        "x": _r3(float(origin.get("x", 0)) + shift_x),
        "y": _r3(float(origin.get("y", 0)) + shift_y),
        "z": _r3(float(origin.get("z", 0))),
    }
    if new_origin["x"] < -1e-6 or new_origin["y"] < -1e-6:
        # Keep the group anchored inside the non-negative floor; do not silently
        # move the world anchor negative on rotation.
        off_x = max(0.0, -new_origin["x"])
        off_y = max(0.0, -new_origin["y"])
        new_origin["x"] = _r3(new_origin["x"] + off_x)
        new_origin["y"] = _r3(new_origin["y"] + off_y)
        for m in out_members:
            m["local"]["x"] = _r3(m["local"]["x"] - off_x)
            m["local"]["y"] = _r3(m["local"]["y"] - off_y)
    return {"members": out_members, "origin": new_origin}


# ---------------------------------------------------------------------------
# operation persistence / preview
# ---------------------------------------------------------------------------

def _composite_state_view(state: dict[str, Any], *, version: int, content_hash: str,
                          persisted: bool) -> dict[str, Any]:
    origin = state["origin"]
    members_view = []
    for m in state.get("members") or []:
        members_view.append({
            "cargo_id": m["cargo_id"],
            "cargo_type_id": m.get("cargo_type_id"),
            "sku_code": m.get("sku_code"),
            "local": m.get("local"),
            "world": _member_world(m, origin),
            "rotation": int(m.get("rotation") or 0),
            "rotated": int(m.get("rotation") or 0) % 180 == 90,
            "length_mm": m["length_mm"], "width_mm": m["width_mm"],
            "height_mm": m["height_mm"], "weight_kg": m["weight_kg"],
            "tier": int(m.get("tier") or 0),
        })
    return {
        "composite_id": state["composite_id"],
        "name": state["name"],
        "composite_kind": state["composite_kind"],
        "status": state["status"],
        "origin": origin,
        "envelope": state.get("envelope"),
        "layout_spec": state.get("layout_spec"),
        "unitized_spec": state.get("unitized_spec"),
        "members": members_view,
        "member_count": len(members_view),
        "total_count": state.get("total_count"),
        "total_weight_kg": state.get("total_weight_kg"),
        "current_version": version,
        "content_hash": content_hash,
        "persisted": persisted,
    }


def apply_operation(
    db: Session, composite_id: str, data: dict[str, Any], *,
    operator: str | None = None,
) -> dict[str, Any]:
    """Apply one transform / split / expand / unplace.  Preview writes nothing."""
    unit = get_composite(db, composite_id)
    operation_id = str(data.get("operation_id") or "").strip()
    if not operation_id:
        _fail(422, "OPERATION_ID_REQUIRED", "必须提供 operation_id 以保证幂等")
    op_type = str(data.get("op_type") or data.get("operation") or "").upper()
    if op_type not in OP_TYPES:
        _fail(422, "OP_TYPE_INVALID", f"不支持的操作类型 {op_type}，可选 {OP_TYPES}")
    params = _extract_params(data)
    request_hash = _sha({"op_type": op_type, "params": params})

    existing = (db.query(CompositeOperation)
                .filter(CompositeOperation.composite_id == composite_id,
                        CompositeOperation.operation_id == operation_id).first())
    if existing is not None:
        if existing.request_hash != request_hash:
            _fail(409, "OPERATION_ID_CONFLICT",
                  "该 operation_id 已用于不同的组合操作请求，请生成新的操作号",
                  existing_op_type=existing.op_type)
        result = _loads(existing.result_json, {})
        result["idempotent_replay"] = True
        result["persisted"] = True
        result["preview"] = False
        return result

    preview = bool(data.get("preview")) or data.get("persist") is False
    expected_hash = data.get("expected_hash") or data.get("expected_composite_hash")
    if not preview and expected_hash and str(expected_hash) != unit.current_hash:
        _fail(409, "COMPOSITE_HASH_MISMATCH",
              "组合单元已被其他操作更新，请刷新后重试",
              current_hash=unit.current_hash, expected_hash=expected_hash)

    state = _state_from_unit(unit)
    if state["status"] in ("EXPANDED", "SUPERSEDED"):
        _fail(409, "COMPOSITE_NOT_ACTIVE",
              f"组合单元状态为 {state['status']}，不能再执行整体操作",
              status=state["status"])
    new_state, detached = _apply_op(state, op_type, params)
    new_version = unit.current_version + 1
    new_hash = _state_hash(new_state)

    # Plan bridge: validate expanded placement & decide preview/commit before
    # writing any composite row so a rejection leaves zero rows behind.
    plan_result = None
    plan_id = data.get("plan_id")
    persist = not preview
    if plan_id:
        from app.services.composite import plan_bridge
        plan_result = plan_bridge.preview_or_commit(
            db, unit, state, new_state, {**data, "_content_hash": new_hash},
            operator=operator, new_version=new_version,
            commit_plan=bool(persist and data.get("commit_plan", True)
                             and not data.get("plan_preview")),
            op_type=op_type, operation_id=operation_id,
        )
        if plan_result and plan_result.get("mode") == "PREVIEW":
            # Plan preview requested: neither composite nor plan is written.
            persist = False

    result = {
        "composite": _composite_state_view(new_state, version=new_version,
                                          content_hash=new_hash, persisted=persist),
        "composite_id": composite_id,
        "operation_id": operation_id,
        "op_type": op_type,
        "params": params,
        "previous_hash": unit.current_hash,
        "content_hash": new_hash,
        "version": new_version,
        "detached": detached,
        "plan": plan_result,
        "persisted": persist,
        "preview": not persist,
        "idempotent_replay": False,
    }

    if not persist:
        return result

    try:
        # 1. append operation + version rows, update current pointer
        db.add(CompositeOperation(
            composite_id=composite_id, operation_id=operation_id, op_type=op_type,
            request_hash=request_hash, expected_hash=expected_hash,
            status="APPLIED", result_version=new_version,
            result_json=_dumps({**result, "persisted": True}),
        ))
        db.add(CompositeUnitVersion(
            composite_id=composite_id, version=new_version,
            content_json=_dumps({**new_state, "version": new_version, "op_type": op_type}),
            content_hash=new_hash, operation_id=operation_id, operator=operator,
        ))
        unit.name = new_state["name"]
        unit.status = new_state["status"]
        unit.layout_spec_json = _dumps(new_state.get("layout_spec") or {})
        unit.members_json = _dumps(new_state.get("members") or [])
        unit.envelope_json = _dumps(new_state.get("envelope") or {})
        unit.total_count = int(new_state.get("total_count") or 0)
        unit.total_weight_kg = float(new_state.get("total_weight_kg") or 0.0)
        if new_state.get("unitized_spec") is not None:
            unit.unitized_spec_json = _dumps(new_state["unitized_spec"])
        unit.current_version = new_version
        unit.current_hash = new_hash
        if plan_result and plan_result.get("plan_version_id"):
            unit.plan_ref = str(plan_result["plan_version_id"])
        # Update instance ownership for detached members.
        if op_type in ("EXPAND", "SPLIT"):
            detach_ids = {d["cargo_id"] for d in detached}
            for inst in (db.query(CargoInstance)
                         .filter(CargoInstance.composite_id == composite_id,
                                 CargoInstance.cargo_id.in_(detach_ids)).all()):
                inst.composite_id = None
        db.flush()

        # 2. plan bridge commit happens last in the same transaction; if it
        #    raises, the session rollback below removes every composite write.
        if plan_result and plan_result.get("mode") == "PREVIEW_DEFERRED":
            from app.services.composite import plan_bridge
            plan_result = plan_bridge.commit_plan(
                db, unit, new_state, data, operator=operator,
                new_version=new_version, op_type=op_type, operation_id=operation_id,
                content_hash=new_hash,
            )
            result["plan"] = plan_result
            if plan_result.get("plan_version_id"):
                unit.plan_ref = str(plan_result["plan_version_id"])
            op_row = (db.query(CompositeOperation)
                      .filter(CompositeOperation.composite_id == composite_id,
                              CompositeOperation.operation_id == operation_id).first())
            if op_row is not None:
                op_row.result_json = _dumps({**result, "persisted": True})
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise
    db.refresh(unit)
    result["composite"]["persisted"] = True
    result["persisted"] = True
    result["preview"] = False
    return result


def recombine_composite(db: Session, composite_id: str, data: dict[str, Any],
                        operator: str | None = None) -> dict[str, Any]:
    """Dissolve/replace ``composite_id`` with a newly laid out group.

    Same members by default; a different layout / subset may be supplied.  The
    old composite becomes SUPERSEDED (new immutable version), the new one gets
    a fresh id and version 1.  Validation failures write nothing.
    """
    source = get_composite(db, composite_id)
    if source.status == "SUPERSEDED":
        _fail(409, "COMPOSITE_ALREADY_SUPERSEDED", "该组合单元已被重组替代")
    src_state = _state_from_unit(source)
    if not data.get("cargo_ids") and not data.get("batch_id"):
        data = {**data, "cargo_ids": [m["cargo_id"] for m in src_state["members"]]}
    instances = _resolve_instances(db, data, release_from=composite_id)
    _validate_unique_members(instances)
    new_id = uid()
    name = str(data.get("name") or src_state.get("name") or f"重组-{len(instances)}件").strip()
    layout = data.get("layout") or src_state.get("layout_spec") or {}
    state_data = {"layout": layout, "origin": data.get("origin") or src_state.get("origin") or {}}
    new_state = _build_group_state(db, new_id, name, state_data, instances,
                                   batch_id=src_state.get("batch_id") if not data.get("batch_id") else str(data.get("batch_id")))
    operation_id = str(data.get("operation_id") or f"RECOMBINE:{new_id}").strip()
    existing_op = (db.query(CompositeOperation)
                   .filter(CompositeOperation.composite_id == composite_id,
                           CompositeOperation.operation_id == operation_id).first())
    if existing_op is not None:
        result = _loads(existing_op.result_json, {})
        result["idempotent_replay"] = True
        return result

    new_unit = CompositeUnit(id=new_id, name=name, composite_kind="VIRTUAL_GROUP")
    new_version = source.current_version + 1
    source_superseded = {**src_state, "status": "SUPERSEDED"}
    source_hash = _state_hash(source_superseded)
    try:
        _persist_new_composite(db, new_unit, new_state, operation_id=f"CREATE:{new_id}",
                               operator=operator)
        # append superseded version to source (append-only)
        db.add(CompositeUnitVersion(
            composite_id=composite_id, version=new_version,
            content_json=_dumps({**source_superseded, "version": new_version,
                                 "op_type": "RECOMBINE", "replaced_by": new_id}),
            content_hash=source_hash, operation_id=operation_id, operator=operator,
        ))
        source.status = "SUPERSEDED"
        source.current_version = new_version
        source.current_hash = source_hash
        for m in src_state["members"]:
            inst = db.get(CargoInstance, m.get("instance_id")) if m.get("instance_id") else None
            if inst is not None and inst.composite_id == composite_id:
                inst.composite_id = None
        for m in new_state["members"]:
            inst = db.get(CargoInstance, m["instance_id"])
            if inst is not None:
                inst.composite_id = new_id
        result = {
            "composite": _composite_state_view(new_state, version=1,
                                              content_hash=_state_hash(new_state),
                                              persisted=True),
            "new_composite": None,
            "replaced_composite_id": composite_id,
            "operation_id": operation_id,
            "previous_hash": source_hash,
            "content_hash": _state_hash(new_state),
            "version": 1,
            "persisted": True,
            "preview": False,
            "idempotent_replay": False,
            "plan": None,
        }
        db.add(CompositeOperation(
            composite_id=composite_id, operation_id=operation_id, op_type="RECOMBINE",
            request_hash=_sha({"op_type": "RECOMBINE", "data": data}),
            expected_hash=data.get("expected_hash"), status="APPLIED",
            result_version=new_version, result_json=_dumps(result),
        ))
        db.flush()
        db.refresh(new_unit)
        result["new_composite"] = composite_view(new_unit)
        result["composite"] = _composite_state_view(new_state, version=1,
                                                    content_hash=new_unit.current_hash,
                                                    persisted=True)
        # rewrite op result with full new_composite view
        op_row = (db.query(CompositeOperation)
                  .filter(CompositeOperation.composite_id == composite_id,
                          CompositeOperation.operation_id == operation_id).first())
        if op_row is not None:
            op_row.result_json = _dumps(result)
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise
    return result


# ---------------------------------------------------------------------------
# special scenario: cast-iron crate base + apparel cartons on top
# ---------------------------------------------------------------------------

def evaluate_top_load_scenario(db: Session, data: dict[str, Any]) -> dict[str, Any]:
    """Evaluate stacking apparel cartons on top of a large cast-iron crate.

    Evidence rule: without explicit top-load bearing evidence the verdict stays
    UNKNOWN/CONDITIONAL; with evidence the load is recomputed independently
    (weight, capacity margin and bearing-area fit).  The Rule Center only
    compiles constraints — final legality belongs to the independent Validator.
    """
    from app.services.rule_v2 import engine as rule_engine

    base_ident = str(data.get("base_sku") or data.get("base_cargo_type_id") or "").strip()
    top_ident = str(data.get("top_sku") or data.get("top_cargo_type_id") or "").strip()
    if not base_ident or not top_ident:
        _fail(422, "SCENARIO_INPUT_INVALID", "必须提供 base_sku 与 top_sku")
    base = get_cargo_type(db, base_ident)
    top = get_cargo_type(db, top_ident)
    try:
        top_count = int(data.get("top_count") or 0)
    except (TypeError, ValueError):
        top_count = 0
    if top_count <= 0:
        _fail(422, "SCENARIO_INPUT_INVALID", "top_count 必须为正整数")
    layout = data.get("layout") or {"rows": 4, "cols": 3, "layers": 1}
    rows = max(1, int(layout.get("rows") or 4))
    cols = max(1, int(layout.get("cols") or 3))

    top_packages = []
    for i in range(top_count):
        pkg = cargo_type_package(top, f"{top.sku_code}-TOP-{i + 1:04d}")
        top_packages.append(pkg)
    packages = [cargo_type_package(base, base.sku_code)] + top_packages
    context = {
        "container_code": data.get("container_code") or "40GP",
        "customer_scope": data.get("customer_scope"),
    }
    evaluation = rule_engine.evaluate(db, packages, context, persist=False,
                                      operator=data.get("operator"))

    bearing_known = bool(base.top_load_bearing_known)
    capacity = base.max_top_load_kg if bearing_known else None
    stackable_known = bool(base.stackable_known)
    evidence_complete = bool(bearing_known and capacity is not None and stackable_known)

    top_weight = _r3(top_count * top.unit_weight_kg)
    per_layer_slots = rows * cols
    used_layers = math.ceil(top_count / per_layer_slots)
    per_layer_count = min(top_count, per_layer_slots)
    layer_rows = min(rows, math.ceil(per_layer_count / cols))
    layer_cols = min(cols, per_layer_count)
    top_footprint_area = layer_cols * top.length_mm * layer_rows * top.width_mm  # mm²
    base_top_area = base.length_mm * base.width_mm
    area_ok = top_footprint_area <= base_top_area + 1e-6
    area_ratio = round(top_footprint_area / base_top_area, 4) if base_top_area else None
    within_zone = bool(area_ok)

    load_check = {
        "top_count": top_count,
        "top_weight_kg": top_weight,
        "capacity_kg": capacity,
        "capacity_known": bearing_known and capacity is not None,
        "weight_ok": (top_weight <= capacity + 1e-6) if capacity is not None else None,
        "margin_kg": _r3(capacity - top_weight) if capacity is not None else None,
        "top_footprint_area_mm2": top_footprint_area,
        "base_top_area_mm2": base_top_area,
        "bearing_area_ratio": area_ratio,
        "bearing_area_ok": area_ok,
        "bearing_zone_within_base": within_zone,
        "arrangement": {"rows": rows, "cols": cols, "layers_used": used_layers,
                        "slots_per_layer": per_layer_slots},
        "stackable": base.stackable,
        "stackable_known": stackable_known,
        "top_load_bearing_known": bearing_known,
    }

    if base.stackable is False:
        verdict = "NOT_ALLOWED"
        reasons = ["BASE_NOT_STACKABLE"]
    elif not evidence_complete:
        verdict = "UNKNOWN_REQUIRES_EVIDENCE"
        reasons = []
        if not bearing_known or capacity is None:
            reasons.append("TOP_LOAD_BEARING_EVIDENCE_MISSING")
        if not stackable_known:
            reasons.append("STACKABILITY_EVIDENCE_MISSING")
    elif not load_check["weight_ok"]:
        verdict = "VIOLATION_TOP_LOAD_EXCEEDED"
        reasons = ["TOP_LOAD_EXCEEDED"]
    elif not area_ok:
        verdict = "VIOLATION_BEARING_AREA_EXCEEDED"
        reasons = ["TOP_LOAD_AREA_EXCEEDED"]
    else:
        verdict = "FEASIBLE_INDEPENDENT_RECOMPUTE"
        reasons = []

    return {
        "scenario": "large_cast_iron_crate_bottom_apparel_cartons_on_top",
        "base": cargo_type_view(base),
        "top": cargo_type_view(top),
        "verdict": verdict,
        "reasons": reasons,
        "evidence_complete": evidence_complete,
        "independent_recompute": verdict in ("FEASIBLE_INDEPENDENT_RECOMPUTE",
                                             "VIOLATION_TOP_LOAD_EXCEEDED",
                                             "VIOLATION_BEARING_AREA_EXCEEDED"),
        "load_check": load_check,
        "rule_evaluation": {
            "status": evaluation.get("status"),
            "snapshot_hash": evaluation.get("snapshot_hash"),
            "fired_rules": evaluation.get("fired_rules"),
            "outputs": evaluation.get("outputs"),
            "conflicts": evaluation.get("conflicts"),
            "unknowns": evaluation.get("unknowns"),
            "is_authoritative": False,
        },
        "is_authoritative": False,
        "validator_note": "规则中心仅编译约束/条件；最终方案合法性仍由独立 Validator 判定",
    }
