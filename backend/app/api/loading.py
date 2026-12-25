"""Smart loading-planner API.

Endpoints:
* GET  /loading/containers              -- available container profiles
* POST /loading/parse                   -- upload an XLSX cargo workbook -> rows + lines + plan
* POST /loading/parse-file              -- parse an already-uploaded customer file
* POST /loading/solve                   -- solve from a (possibly corrected) manifest
* POST /loading/diagrams                -- render SVG views from an unsaved plan
* POST /loading/analysis                -- render weight/CG SVGs from an unsaved plan
* POST /loading/export/preview          -- DRAFT ZIP/PDF from an unsaved plan
* POST /loading/export/preview/view     -- DRAFT single-view SVG/PNG
* POST /loading/plans                   -- persist a plan
* GET  /loading/plans                   -- list saved plans
* GET  /loading/plans/{id}              -- fetch one plan
* GET  /loading/plans/{id}/diagram      -- SVG/PNG (view=top|side|end|front|isometric)
* GET  /loading/plans/{id}/analysis/{kind} -- CG/balance/zone SVG/PNG
* GET  /loading/plans/{id}/export.zip   -- formal ZIP (views + analysis + PDF + summary)
* GET  /loading/plans/{id}/export.pdf   -- formal A3 landscape engineering PDF
* GET  /loading/plans/{id}/report       -- print-ready HTML report
* GET  /loading/plans/{id}/export.xlsx  -- styled Excel workbook
* GET  /loading/plans/{id}/manifest.csv -- normalized manifest CSV

All file access is by database identifier; a stored path is re-resolved and
must stay inside the managed source storage folder.
"""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import desc
from sqlalchemy.orm import Session

from app.api.common import envelope
from app.core.config import settings
from app.db.session import get_db
from app.models.entities import Customer, FileRecord, LoadingPlan
from app.services.loading import condition_library
from app.services.loading.analysis_diagrams import ANALYSIS_VIEWS, render_analysis
from app.services.loading.container_specs import (
    ContainerProfile, apply_overrides, get_profile, list_profiles,
)
from app.services.loading.diagrams import render_view
from app.services.loading.export_service import build_export_zip, build_pdf_report, svg_to_png
from app.services.loading.manifest import CargoPackage, CargoRow, CellValue
from app.services.loading.multi_container import plan_multi_container
from app.services.loading.option_generator import generate_options
from app.services.loading.plan_hash import compute_plan_hash, verify_plan_hash
from app.services.loading.plan_service import build_plan
from app.services.loading.strategy_modes import (
    enforce_experiment_permission, resolve_strategy_mode,
)
from app.services.loading.reporting import build_export_xlsx, build_report_html

from app.services import auth as quote_auth
loading_router = APIRouter(dependencies=[Depends(quote_auth.module_guard("loading"))])

_VIEW_NAMES = {"top", "side", "end", "front", "isometric"}
_ANALYSIS_NAMES = set(ANALYSIS_VIEWS)
_STATUSES = {"FEASIBLE", "CONDITIONAL", "INFEASIBLE", "NOT_ENOUGH_DATA",
             "PARTIAL", "SEARCH_INCOMPLETE"}


# ---------------------------------------------------------------- schemas
class ParseFileRequest(BaseModel):
    customer_id: str | None = None
    file_id: str
    container_code: str = "40GP"
    container_overrides: dict | None = None
    expand_quantity: bool = False
    allow_stacking: bool = False
    strategy: dict | None = None
    #: Optional operator preferences (Phase D).  Kept as its own field rather
    #: than buried inside ``strategy`` so a client cannot lose it by replacing
    #: the strategy block; both spellings reach the same reader.
    loading_preferences: dict | None = None
    #: A P1 that has been read.  Solving without it is refused, exactly as on
    #: /loading/excel/import; the caller says what it read, the server records it.
    acknowledged: list[str] | None = None


class SolveRequest(BaseModel):
    rows: list[dict] = Field(default_factory=list)
    packages: list[dict] = Field(min_length=1)
    container_code: str = "40GP"
    container_overrides: dict | None = None
    allow_stacking: bool = False
    strategy: dict | None = None
    #: Packing conditions, compiled here into the strategy keys a solver reads.
    #: Refused rather than ignored when one of them has no solver.
    conditions: list[dict] | None = None
    #: Optional loading preferences.  Absent means "no preference", which is not
    #: the same as "a preference that was not met".
    loading_preferences: dict | None = None
    #: Footer declarations from the import step.  Optional: an old client that
    #: never sends it still solves, it just cannot reconcile against the deck.
    weight_audit: dict | None = None
    #: V3.0 P1: opt-in multi-strategy candidate optimization (Base/Layered/
    #: Residual -> independent re-validation -> entry path -> graded winner).
    #: Default False: an old client that omits it gets the unchanged Base path.
    candidate_optimization: bool = False
    candidate_optimization_options: dict | None = None
    #: V3.0 P4: production (default) / shadow (compare only) / experiment
    #: (adopt a qualifying winner). Requires loading-experiments write access
    #: whenever it is not production.
    strategy_mode: str = "production"


class PlanOptionsRequest(BaseModel):
    """Ask for several plans, each one proven to carry the whole manifest."""

    rows: list[dict] = Field(default_factory=list)
    packages: list[dict] = Field(min_length=1)
    #: Restrict the search to these container types; empty means "the library's
    #: own list".  Kept as an override so a customer who only ships 40GP is not
    #: quoted a 20GP plan they cannot book.
    container_types: list[str] = Field(default_factory=list)
    max_containers: int = Field(default=3, ge=1, le=5)
    max_options: int = Field(default=4, ge=1, le=6)
    #: The search stops here rather than returning half an answer without
    #: saying why.  A timeout is reported as a timeout, not as "装不下".
    time_budget_s: float = Field(default=45.0, ge=5.0, le=240.0)
    allow_stacking: bool = True
    strategy: dict | None = None
    conditions: list[dict] | None = None
    loading_preferences: dict | None = None
    weight_audit: dict | None = None


class AdoptOptionRequest(BaseModel):
    """Re-solve one offered plan so the page can render and export it."""

    rows: list[dict] = Field(default_factory=list)
    packages: list[dict] = Field(min_length=1)
    container_codes: list[str] = Field(min_length=1)
    assignment: list[list[str]]
    allow_stacking: bool = True
    strategy: dict | None = None
    conditions: list[dict] | None = None
    loading_preferences: dict | None = None
    weight_audit: dict | None = None


class SavePlanRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    customer_id: str | None = None
    source_file_id: str | None = None
    container_code: str
    plan: dict
    input_data: dict = Field(default_factory=dict)
    customer_profile_id: str | None = None
    customer_profile_version: int | None = None
    customer_profile_snapshot: dict = Field(default_factory=dict)
    #: The conditions this run actually used.  Stored as a frozen snapshot: the
    #: ids and parameters are copied, never looked up again at load time, so
    #: editing a saved condition set cannot change an old plan.
    conditions: list[dict] | None = None
    #: Provenance, when the selection came from a saved set.  Optional, and it
    #: never replaces the snapshot above.
    condition_set_id: str | None = None
    condition_set_version: int | None = None


class DiagramRequest(BaseModel):
    plan: dict
    views: list[str] = Field(default_factory=lambda: ["top", "side", "end", "isometric"])
    show_cg: bool = True
    draft: bool = True
    layer: str = "all"


class AnalysisRequest(BaseModel):
    plan: dict
    kinds: list[str] = Field(default_factory=lambda: list(ANALYSIS_VIEWS))
    draft: bool = True


class PreviewExportRequest(BaseModel):
    plan: dict
    name: str = "current-plan"
    format: str = "pdf"  # pdf | zip
    draft: bool = True


class PreviewViewRequest(BaseModel):
    plan: dict
    name: str = "current-plan"
    view: str = "top"
    format: str = "svg"  # svg | png
    scale: int = 2
    show_cg: bool = True
    draft: bool = True
    layer: str = "all"


# ---------------------------------------------------------------- helpers
def _row_from_dict(data: dict) -> CargoRow:
    cells = {
        k: CellValue(
            raw=v.get("raw"),
            column_letter=v.get("column_letter"),
            header=v.get("header"),
            formula=v.get("formula"),
            cached_missing=bool(v.get("cached_missing")),
        )
        for k, v in (data.get("cells") or {}).items()
        if isinstance(v, dict)
    }
    try:
        row_index = int(data.get("row_index", 0) or 0)
    except (TypeError, ValueError):
        row_index = 0
    return CargoRow(sheet=data.get("sheet", ""), row_index=row_index,
                    cells=cells, is_summary=bool(data.get("is_summary")))


def _package_from_dict(data: dict) -> CargoPackage:
    allowed = CargoPackage.__dataclass_fields__.keys()
    values = {k: v for k, v in data.items() if k in allowed}
    if not values.get("cargo_id"):
        raise TypeError("cargo_id is required")
    numeric = ("quantity", "package_count", "length_mm", "width_mm", "height_mm",
               "gross_weight_kg", "net_weight_kg", "max_top_load_kg",
               "declared_gross_weight_kg")
    for key in numeric:
        value = values.get(key)
        if value in (None, ""):
            values[key] = None
            continue
        try:
            values[key] = float(value)
        except (TypeError, ValueError) as exc:
            raise TypeError(f"{key} 必须是数字") from exc
    if values.get("package_count") is None:
        values["package_count"] = 1
    if values["package_count"] < 1:
        raise TypeError("package_count 必须 >= 1")
    for key in ("length_mm", "width_mm", "height_mm"):
        if values.get(key) is not None and values[key] <= 0:
            values[key] = None
    for key in ("can_rotate_90", "stackable", "stackable_known", "fragile",
                "manual_override"):
        if key in values and isinstance(values[key], str):
            text = values[key].strip().lower()
            values[key] = text in ("1", "true", "yes", "y", "是", "可", "允许")
    if values.get("max_stack_layers") not in (None, ""):
        values["max_stack_layers"] = int(float(values["max_stack_layers"]))
    else:
        values["max_stack_layers"] = None
    if not isinstance(values.get("source_refs"), list):
        values["source_refs"] = []
    if not isinstance(values.get("override_fields"), list):
        values["override_fields"] = []
    if not isinstance(values.get("contained_items"), list):
        values["contained_items"] = []
    return CargoPackage(**values)


def _placement_from_dict(data: dict):
    from app.services.loading.solver import Placement
    allowed = Placement.__dataclass_fields__.keys()
    return Placement(**{k: v for k, v in data.items() if k in allowed})


def _container(code: str, overrides: dict | None) -> ContainerProfile:
    try:
        return apply_overrides(get_profile(code), overrides)
    except KeyError as exc:
        raise HTTPException(status_code=400, detail={"code": "UNKNOWN_CONTAINER",
                            "message": f"未知箱型：{code}"}) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail={"code": "INVALID_CONTAINER_OVERRIDE",
                            "message": f"集装箱参数不合法：{exc}"}) from exc


def _read_file_bytes(db: Session, customer_id: str | None, file_id: str) -> bytes:
    """Resolve an uploaded file by ID and enforce the managed storage root."""
    record = db.get(FileRecord, file_id)
    if not record:
        raise HTTPException(status_code=404, detail={"code": "FILE_NOT_FOUND",
                            "message": "文件不存在。"})
    if customer_id is not None and record.customer_id != customer_id:
        raise HTTPException(status_code=404, detail={"code": "CUSTOMER_FILE_NOT_FOUND",
                            "message": "该文件不属于当前客户。"})
    if record.purpose != "source":
        raise HTTPException(status_code=422, detail={"code": "NOT_A_SOURCE_FILE",
                            "message": "该记录不是货物清单源文件。"})
    target = Path(record.stored_path).resolve()
    root = (settings.storage_dir / "original").resolve()
    if not (root == target.parent or root in target.parents):
        raise HTTPException(status_code=403, detail={"code": "FILE_PATH_NOT_ALLOWED",
                            "message": "该文件不在受控存储目录内，无法读取。"})
    if not target.is_file():
        raise HTTPException(status_code=404, detail={"code": "FILE_MISSING_ON_DISK",
                            "message": "文件记录存在但磁盘文件缺失。"})
    return target.read_bytes()


def _parse_payload(buffer: bytes, container_code: str, overrides: dict | None,
                   expand_quantity: bool, allow_stacking: bool,
                   strategy: dict | None = None, *,
                   acknowledged: list[str] | None = None) -> dict:
    """Legacy parse entry point, served by the universal core.

    This path used to build packages from ``manifest.build_packages`` alone,
    which read a ``N.W. KG/PC`` column as the weight of one *carton* -- 1,474.3
    kg for DEMO2026001 instead of its 47,636.9 kg -- and read every goods row as a
    package, so a 9-carton booking note became 2,065 packages.

    It now parses through ``cargo_adapter``, the same adapter
    ``/loading/excel/import`` uses, so the two entries cannot disagree about
    lines, groups, packages or weights.  The response keeps its old shape
    (``rows`` / ``packages`` / ``plan`` / ``weight_audit``) and gains the
    canonical counts alongside it.

    ``expand_quantity`` is accepted for contract compatibility and is now a
    no-op: the canonical model always yields one package per *physical*
    package, so there is nothing left to expand.
    """
    from app.services.loading import cargo_adapter

    del expand_quantity
    try:
        shipment = cargo_adapter.parse_document(buffer, "cargo.xlsx")
        preview = cargo_adapter.adapt_preview(shipment, buffer, "cargo.xlsx")
        packages = cargo_adapter.adapt_packages(shipment)
        rows = [_row_from_dict(row)
                for row in cargo_adapter.adapt_rows(shipment, preview)]
        container = _container(container_code, overrides)
        plan = build_plan(rows, packages, container, allow_stacking=allow_stacking,
                          strategy_options=strategy,
                          weight_audit=preview.get("weight_audit"))
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 - malformed workbook must be a 422
        raise HTTPException(status_code=422, detail={
            "code": "CARGO_PARSE_FAILED",
            "message": f"货物清单解析失败：{exc.__class__.__name__}: {exc}",
        }) from exc
    from app.services.loading import parse_review

    summary = preview["summary"]
    review = parse_review.build_review(preview, acknowledged=acknowledged,
                                       container_code=container_code)
    return {
        "rows": [r.to_dict() for r in rows],
        "packages": [p.to_dict() for p in packages],
        "plan": plan,
        "weight_audit": preview.get("weight_audit"),
        # The canonical picture travels with the legacy payload: a client that
        # only reads rows/packages still sees why those numbers are what they
        # are, and an operator can see what needs confirming before solving.
        # ``canonical`` is the same dict ``/loading/excel/import`` puts under
        # ``preview.summary``, so the two entries can be compared field by field.
        "canonical": summary,
        "parser_version": preview.get("parser_version"),
        "parse_status": preview.get("parse_status"),
        "cargo_item_line_count": summary["cargo_item_line_count"],
        "package_group_count": summary["package_group_count"],
        "physical_package_count": summary["physical_package_count"],
        "volume_audit": preview.get("volume_audit"),
        "blocking_reasons": preview.get("blocking_reasons") or [],
        "warnings": preview.get("warnings") or [],
        "container": preview.get("container"),
        "groups": preview.get("groups"),
        "cargo_lines": preview.get("cargo_lines"),
        # ``resolve_state`` reads ``items`` to decide whether the file produced
        # anything reviewable.  Leaving it out of this payload made every
        # legacy parse look like "no rows were read", so the state came back
        # FAILED and the confirmation gate below passed everything: a gate that
        # cannot see the cargo cannot hold it back.
        "items": preview.get("items") or [],
        # Same block the workbench reads, so this legacy caller can see what
        # stands between it and a plan instead of receiving one unasked.
        "issues": preview.get("issues") or [],
        "review": review,
    }


def _parse_overrides(raw: str | None) -> dict | None:
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail={"code": "INVALID_CONTAINER_OVERRIDE",
                            "message": "container_overrides 不是合法 JSON。"}) from exc
    if value is not None and not isinstance(value, dict):
        raise HTTPException(status_code=400, detail={"code": "INVALID_CONTAINER_OVERRIDE",
                            "message": "container_overrides 必须是对象。"})
    return value


def _container_from_plan(plan: dict) -> ContainerProfile:
    """Reconstruct and validate the container block of a saved plan."""
    data = plan.get("container") or {}
    if not isinstance(data, dict):
        raise HTTPException(status_code=422, detail={"code": "INVALID_PLAN",
                            "message": "方案集装箱信息格式不合法。"})
    code = str(data.get("code") or "").strip().upper()
    try:
        base = get_profile(code).to_dict()
    except KeyError as exc:
        raise HTTPException(status_code=422, detail={"code": "INVALID_PLAN",
                            "message": f"方案中的箱型不可识别：{code}"}) from exc
    merged = {**base, **data}
    merged["code"] = code
    int_fields = ("internal_length_mm", "internal_width_mm", "internal_height_mm",
                  "door_width_mm", "door_height_mm", "corner_height_mm")
    float_fields = ("max_payload_kg", "floor_load_kg_per_m2", "max_cg_offset_x_mm",
                    "max_cg_offset_y_mm", "max_cg_height_mm")
    try:
        for key in int_fields:
            if merged.get(key) is None:
                continue
            merged[key] = int(round(float(merged[key])))
        for key in float_fields:
            if merged.get(key) is None:
                continue
            merged[key] = float(merged[key])
        # A roof-edge height without an accompanying provenance flag cannot be
        # claimed as a measurement, so it stays approximate.  Saying "approximate"
        # about an unknown figure costs a softer warning; saying "exact" about it
        # would cost a false precision.
        if data.get("corner_height_mm") is not None and "corner_height_is_approximate" not in data:
            merged["corner_height_is_approximate"] = True
        if "corner_height_is_approximate" in merged:
            merged["corner_height_is_approximate"] = bool(
                merged["corner_height_is_approximate"])
        # A snapshot that predates the corner-height field describes a box whose
        # roof edge we know nothing about.  Borrowing today's preset figure would
        # invent geometry for somebody else's container, so it stays unrecorded —
        # and an unrecorded corner takes no part in the collision check.
        if "corner_height_mm" not in data:
            merged["corner_height_mm"] = None
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail={"code": "INVALID_PLAN",
                            "message": f"方案集装箱参数不合法：{exc}"}) from exc
    allowed = ContainerProfile.__dataclass_fields__.keys()
    try:
        return ContainerProfile(**{k: v for k, v in merged.items() if k in allowed})
    except TypeError as exc:
        raise HTTPException(status_code=422, detail={"code": "INVALID_PLAN",
                            "message": f"方案集装箱参数不完整：{exc}"}) from exc


def _objects_from_plan(plan: dict) -> tuple[ContainerProfile, list]:
    container = _container_from_plan(plan)
    placements = [
        _placement_from_dict(p)
        for p in (plan.get("solve", {}).get("placements") or [])
        if isinstance(p, dict)
    ]
    return container, placements


def _validate_plan_payload(plan: dict) -> None:
    """Validate the shape of a plan before it is persisted."""
    if not isinstance(plan, dict):
        raise HTTPException(status_code=422, detail={"code": "INVALID_PLAN",
                            "message": "方案必须是对象。"})
    _container_from_plan(plan)
    solve = plan.get("solve")
    if not isinstance(solve, dict) or not isinstance(solve.get("placements"), list):
        raise HTTPException(status_code=422, detail={"code": "INVALID_PLAN",
                            "message": "方案缺少 placements 列表。"})
    placements = solve["placements"]
    if len(placements) > 20000:
        raise HTTPException(status_code=422, detail={"code": "INVALID_PLAN",
                            "message": "包装数量异常，拒绝保存。"})
    for index, item in enumerate(placements):
        if not isinstance(item, dict) or not isinstance(item.get("cargo_id"), str):
            raise HTTPException(status_code=422, detail={"code": "INVALID_PLAN",
                                "message": f"第 {index + 1} 个 placement 缺少 cargo_id。"})
        for key in ("x", "y", "z", "length_mm", "width_mm", "height_mm"):
            value = item.get(key)
            if not isinstance(value, (int, float)) or value < 0 or value > 100000:
                raise HTTPException(status_code=422, detail={"code": "INVALID_PLAN",
                                    "message": f"{item['cargo_id']} 的 {key} 不是合法数值。"})
        if not isinstance(item.get("support_below", []), list):
            raise HTTPException(status_code=422, detail={"code": "INVALID_PLAN",
                                "message": f"{item['cargo_id']} 的支撑信息格式不合法。"})


def _require_plan_hash(record: LoadingPlan, plan: dict) -> dict:
    """Refuse to render/export a saved plan whose content no longer matches.

    The stored hash is the seal added at save time; recomputing it from the
    exact ``plan_json`` being read proves that diagrams and exports are driven
    by the same verified coordinates.  Legacy rows without a hash are reported
    as MISSING and keep working -- we do not mutate historical data to add one.
    """
    check = verify_plan_hash(plan)
    if check["status"] == "MISMATCH":
        raise HTTPException(status_code=409, detail={
            "code": "PLAN_HASH_MISMATCH",
            "message": "方案内容与其保存时的稳定哈希不一致，已拒绝展示或导出，防止不同版本的坐标被混用。",
            "plan_id": record.id,
            "stored_hash": check.get("stored"),
            "actual_hash": check.get("actual"),
        })
    return check


def _plan_for_record(record: LoadingPlan) -> tuple[dict, ContainerProfile, list]:
    plan = json.loads(record.plan_json or "{}")
    _require_plan_hash(record, plan)
    container = _container_from_plan(plan)
    placements = [_placement_from_dict(p)
                  for p in (plan.get("solve", {}).get("placements") or [])
                  if isinstance(p, dict)]
    return plan, container, placements


#: Statuses that describe a computation with no delivery behind it.  A file
#: named "...-装柜导出.zip" asserts that the cargo fits; these statuses say it
#: does not, and no amount of hiding an export button changes what a caller who
#: knows the URL can obtain.
# PARTIAL belongs here: cargo left on the floor is not a delivery, even when
# most of it fitted.  SEARCH_INCOMPLETE does too -- "we stopped looking" is not
# a statement anyone should sign a shipping document on.
NOT_DELIVERABLE_STATUSES = {"INFEASIBLE", "NOT_ENOUGH_DATA", "PARTIAL",
                            "SEARCH_INCOMPLETE"}

_DELIVERABLE_REASONS = {
    "INFEASIBLE": "货物放不进指定的箱型，方案状态为「不可行」，不能作为正式交付。",
    "NOT_ENOUGH_DATA": "缺少尺寸或重量，方案状态为「数据不足」，尚未形成可交付的装柜结果。",
    "PARTIAL": "只装入了部分包装，其余未能放入该箱型，不能作为正式交付。",
    "SEARCH_INCOMPLETE": "求解未完成，不能确认全部货物是否可装入，不能作为正式交付。",
}


def _deliverable_state(record: LoadingPlan, placements: list | None = None) -> dict:
    """Whether this saved plan may leave the system as a formal delivery.

    The decision belongs to the server.  Hiding the button in the browser is not
    a gate: the endpoints are reachable with a plan id, and the files they
    produce carry the plan's name, so a draft that looks official travels
    further than the screen it came from.

    Historical plans need no migration: they were saved with a status already,
    and only the two statuses that describe "there is no result here" are
    refused.  An unreviewed but real plan keeps exporting exactly as before.
    """
    status = (record.status or "").upper()
    if status in NOT_DELIVERABLE_STATUSES:
        return {
            "deliverable": False,
            "status": status,
            "reason": _DELIVERABLE_REASONS.get(status, "该方案不能作为正式交付。"),
        }
    if placements is not None and not placements:
        return {
            "deliverable": False,
            "status": status,
            "reason": "该方案没有已放置的货物，导出文件里没有装柜结果，不能作为正式交付。",
        }
    return {"deliverable": True, "status": status, "reason": None}


def _require_deliverable(record: LoadingPlan, placements: list | None = None) -> dict:
    """Refuse a formal export that would misrepresent the plan, and say why.

    The refusal is actionable: it names the status, gives a sentence a person can
    read, and points at the draft route, which is the supported way to get a file
    out of a plan that is not deliverable.
    """
    state = _deliverable_state(record, placements)
    if state["deliverable"]:
        return state
    raise HTTPException(status_code=409, detail={
        "code": "PLAN_NOT_DELIVERABLE",
        "message": state["reason"],
        "status": state["status"],
        "plan_id": record.id,
        # The draft route always stamps its output, so the file says what it is
        # even after it has been detached from this screen.
        "draft_export": "/api/v1/loading/export/preview",
    })


def _official_headers(status: str | None, plan_hash: str | None = None) -> dict:
    """Mark a response as a formal delivery, so a caller can tell them apart."""
    headers = {"X-Content-Type-Options": "nosniff", "X-Export-Kind": "official",
               "X-Plan-Status": (status or "").upper()}
    if plan_hash:
        # Bind the bytes to the verified plan that produced them. Legacy plans
        # simply omit the header; they are never rewritten just to gain one.
        headers["X-Plan-Hash"] = plan_hash
    return headers


def _draft_headers(filename: str) -> dict:
    """Mark a response as a preview, in the headers as well as the filename.

    The watermark is inside the file; this is the same statement in a place a
    script can read before it forwards the bytes to a customer.
    """
    return {"X-Content-Type-Options": "nosniff", "X-Export-Kind": "draft",
            "X-Export-Watermark": "DRAFT",
            "Content-Disposition": _attachment(filename)}


def _attachment(filename: str) -> str:
    safe = re.sub(r'[\r\n"\\]', "_", filename or "loading-plan")
    ascii_name = safe.encode("ascii", "ignore").decode("ascii") or "loading-plan"
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(safe)}'


def _date_stamp() -> str:
    return datetime.now().strftime("%Y%m%d")


def _csv_safe(value):
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


def _answered_list(raw: str | None, entry: str) -> list[str]:
    """Read the answer list a form-encoded legacy caller may send."""
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail={
            "code": "INVALID_ACKNOWLEDGED",
            "message": "acknowledged 必须是 JSON 数组（异常代码列表）",
        }) from exc
    if not isinstance(parsed, list):
        raise HTTPException(status_code=400, detail={
            "code": "INVALID_ACKNOWLEDGED",
            "message": "acknowledged 必须是 JSON 数组（异常代码列表）",
        })
    return [str(item) for item in parsed if str(item).strip()]


def _require_answered(result: dict, entry: str) -> None:
    """Refuse to hand back a plan while a finding is still unread."""
    state = (result.get("review") or {}).get("state") or {}
    outstanding = state.get("outstanding") or []
    if not outstanding:
        return
    raise HTTPException(status_code=422, detail={
        "code": "PARSE_CONFIRMATION_REQUIRED",
        "message": "解析结果还有未核验的事项，请先在工作台逐条确认，再进入装柜",
        "outstanding": outstanding,
        "entry": entry,
        "state": state,
    })


# ---------------------------------------------------------------- endpoints
@loading_router.get("/loading/containers")
def containers(request: Request):
    return envelope(request, [c.to_dict() for c in list_profiles()])


@loading_router.post("/loading/parse", dependencies=[Depends(quote_auth.optional_write)])
async def parse_upload(
    request: Request,
    file: UploadFile = File(...),
    container_code: str = Form("40GP"),
    expand_quantity: bool = Form(False),
    allow_stacking: bool = Form(False),
    customer_id: str | None = Form(None),
    container_overrides: str | None = Form(None),
    strategy: str | None = Form(None),
    loading_preferences: str | None = Form(None),
    acknowledged: str | None = Form(None),
):
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in (".xlsx", ".xlsm"):
        raise HTTPException(status_code=400, detail={
            "code": "UNSUPPORTED_CARGO_FILE",
            "message": "货物清单目前仅支持 XLSX/XLSM；旧版 .xls 请另存为 .xlsx 后上传。",
        })
    overrides = _parse_overrides(container_overrides)
    buffer = await file.read()
    if not buffer:
        raise HTTPException(status_code=400, detail={"code": "EMPTY_FILE",
                            "message": "上传文件为空。"})
    if len(buffer) > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail={"code": "FILE_TOO_LARGE",
                            "message": "货物清单超过允许的上传大小。"})
    result = _parse_payload(buffer, container_code, overrides,
                            expand_quantity, allow_stacking,
                            _with_preferences(
                                _parse_overrides(strategy) if strategy else None,
                                _parse_json_object(loading_preferences,
                                                   "loading_preferences")),
                            acknowledged=_answered_list(acknowledged, "/loading/parse"))
    _require_answered(result, "/loading/parse")
    return envelope(request, result)


@loading_router.post("/loading/parse-file", dependencies=[Depends(quote_auth.optional_write)])
def parse_existing(payload: ParseFileRequest, request: Request, db: Session = Depends(get_db)):
    buffer = _read_file_bytes(db, payload.customer_id, payload.file_id)
    result = _parse_payload(buffer, payload.container_code,
                            payload.container_overrides,
                            payload.expand_quantity, payload.allow_stacking,
                            _with_preferences(payload.strategy,
                                              payload.loading_preferences),
                            acknowledged=payload.acknowledged)
    _require_answered(result, "/loading/parse-file")
    return envelope(request, result)


def _parse_json_object(raw: str | None, field: str) -> dict | None:
    """Parse an optional JSON object form field, naming the field on failure.

    ``_parse_overrides`` names ``container_overrides`` in its errors; reusing it
    for a different field would tell the uploader to fix the wrong parameter.
    """
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail={
            "code": "INVALID_JSON",
            "message": f"{field} 不是合法 JSON。"}) from exc
    if value is not None and not isinstance(value, dict):
        raise HTTPException(status_code=400, detail={
            "code": "INVALID_JSON",
            "message": f"{field} 必须是对象。"})
    return value


def _with_preferences(strategy: dict | None,
                      preferences: dict | None) -> dict | None:
    """Merge the optional preference block into the strategy the solver reads.

    One merge point for every endpoint that can solve: a preference that reached
    only one of them would make the same manifest pack differently depending on
    which button was pressed.  The dedicated field wins over a copy nested in
    ``strategy`` because it is the newer, typed statement of intent.
    """
    if not preferences:
        return strategy
    merged = dict(strategy or {})
    merged["loading_preferences"] = json.loads(json.dumps(preferences))
    return merged


def _strategy_with_conditions(strategy: dict | None,
                              conditions: list[dict] | None) -> dict | None:
    """Compile conditions, turning a bad selection into a 422.

    The compilation itself lives in the condition library because the
    multi-container endpoint compiles the same list; this wrapper only owns the
    HTTP translation.
    """
    try:
        return condition_library.compile_strategy(strategy, conditions)
    except condition_library.ConditionSetError as exc:
        raise HTTPException(status_code=422, detail=exc.to_dict()) from exc


@loading_router.post("/loading/solve", dependencies=[Depends(quote_auth.optional_write)])
def solve(payload: SolveRequest, request: Request,
          user=Depends(quote_auth.get_optional_user)):
    rows = [_row_from_dict(r) for r in payload.rows]
    try:
        packages = [_package_from_dict(p) for p in payload.packages]
    except TypeError as exc:
        raise HTTPException(status_code=400, detail={"code": "INVALID_MANIFEST",
                            "message": f"清单字段不合法：{exc}"}) from exc
    strategy = _with_preferences(
        _strategy_with_conditions(payload.strategy, payload.conditions),
        payload.loading_preferences)
    # V3.0 P4: the resolved mode is carried inside strategy_options so the
    # service layer stays transport-agnostic. Absent fields leave production
    # byte-for-byte unchanged; any other mode is permission-gated first.
    mode = resolve_strategy_mode(payload.strategy_mode, payload.candidate_optimization)
    enforce_experiment_permission(mode, user)
    if mode != "production":
        strategy = dict(strategy or {})
        strategy["strategy_mode"] = mode
        strategy["candidate_optimization"] = True
        if payload.candidate_optimization_options:
            strategy["candidate_optimization_options"] = payload.candidate_optimization_options
    container = _container(payload.container_code, payload.container_overrides)
    try:
        plan = build_plan(rows, packages, container, allow_stacking=payload.allow_stacking,
                          strategy_options=strategy,
                          weight_audit=payload.weight_audit)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail={
            "code": "LOADING_SOLVE_FAILED",
            "message": f"装柜计算失败：{exc.__class__.__name__}: {exc}",
        }) from exc
    return envelope(request, plan)


@loading_router.post("/loading/plan-options", dependencies=[Depends(quote_auth.optional_write)])
def plan_options(payload: PlanOptionsRequest, request: Request):
    """Several plans, each one proven by the solver rather than asserted."""
    try:
        packages = [_package_from_dict(p) for p in payload.packages]
    except TypeError as exc:
        raise HTTPException(status_code=400, detail={
            "code": "INVALID_MANIFEST", "message": f"清单字段不合法：{exc}"}) from exc
    strategy = _with_preferences(
        _strategy_with_conditions(payload.strategy, payload.conditions),
        payload.loading_preferences)
    result = generate_options(
        packages,
        strategy=strategy,
        allow_stacking=payload.allow_stacking,
        max_containers=payload.max_containers,
        max_options=payload.max_options,
        time_budget_s=payload.time_budget_s,
        container_types=payload.container_types or None,
        rows=[_row_from_dict(r) for r in payload.rows],
    )
    # The conditions echo travels with the options for the same reason it does
    # with a plan: a comparison between two plans is only meaningful if the
    # reader can see whether they were produced under the same rules.
    result["conditions"] = (strategy or {}).get("conditions")
    result["strategy_code_source"] = (strategy or {}).get("strategy_code_source")
    return envelope(request, result)


@loading_router.post("/loading/plan-options/adopt", dependencies=[Depends(quote_auth.optional_write)])
def adopt_plan_option(payload: AdoptOptionRequest, request: Request):
    """Turn one offered split into the same plan shape a normal run returns.

    Without this the comparison would be a table of numbers the operator cannot
    open, export or save -- a plan you cannot look at is not a plan.
    """
    try:
        packages = [_package_from_dict(p) for p in payload.packages]
    except TypeError as exc:
        raise HTTPException(status_code=400, detail={
            "code": "INVALID_MANIFEST", "message": f"清单字段不合法：{exc}"}) from exc
    strategy = _with_preferences(
        _strategy_with_conditions(payload.strategy, payload.conditions),
        payload.loading_preferences)
    if payload.allow_stacking is False:
        strategy = dict(strategy or {})
        strategy["target_layers"] = 1
    try:
        result = plan_multi_container(
            packages, payload.container_codes, strategy, None,
            weight_audit=payload.weight_audit, assignment=payload.assignment,
            rows=[_row_from_dict(r) for r in payload.rows])
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail={
            "code": "LOADING_SOLVE_FAILED",
            "message": f"按此分法复算失败：{exc.__class__.__name__}: {exc}",
        }) from exc
    return envelope(request, result)


@loading_router.post("/loading/diagrams", dependencies=[Depends(quote_auth.optional_write)])
def diagrams(payload: DiagramRequest, request: Request):
    """Render deterministic SVG views from an unsaved canonical plan."""
    plan = payload.plan
    container, placements = _objects_from_plan(plan)
    unplaced = plan.get("solve", {}).get("unplaced") or []
    output = {}
    for view in payload.views:
        if view not in _VIEW_NAMES:
            raise HTTPException(status_code=400, detail={"code": "UNKNOWN_VIEW",
                                "message": f"未知视图：{view}"})
        output[view] = render_view(view, placements, container,
                                   status=plan.get("status"), unplaced=unplaced,
                                   show_cg=payload.show_cg, draft=payload.draft,
                                   strategy=plan.get("strategy"), layer_filter=payload.layer)
    return envelope(request, output)


@loading_router.post("/loading/analysis", dependencies=[Depends(quote_auth.optional_write)])
def analysis(payload: AnalysisRequest, request: Request):
    """Render deterministic weight/CG SVGs from an unsaved canonical plan."""
    plan = payload.plan
    container, placements = _objects_from_plan(plan)
    output = {}
    for kind in payload.kinds:
        if kind not in _ANALYSIS_NAMES:
            raise HTTPException(status_code=400, detail={"code": "UNKNOWN_ANALYSIS",
                                "message": f"未知分析图：{kind}"})
        output[kind] = render_analysis(kind, placements, container,
                                       status=plan.get("status"), draft=payload.draft)
    return envelope(request, output)


@loading_router.post("/loading/plans", status_code=201, dependencies=[Depends(quote_auth.optional_write)])
def save_plan(payload: SavePlanRequest, request: Request, db: Session = Depends(get_db)):
    customer = None
    if payload.customer_id:
        customer = db.get(Customer, payload.customer_id)
        if not customer or customer.archived_at is not None:
            raise HTTPException(status_code=404, detail={"code": "CUSTOMER_NOT_FOUND",
                                "message": "客户不存在或已归档。"})
    try:
        get_profile(payload.container_code)
    except KeyError as exc:
        raise HTTPException(status_code=400, detail={"code": "UNKNOWN_CONTAINER",
                            "message": f"未知箱型：{payload.container_code}"}) from exc
    if not isinstance(payload.plan, dict) or not payload.plan.get("solve"):
        raise HTTPException(status_code=422, detail={"code": "INVALID_PLAN",
                            "message": "方案数据不完整，无法保存。"})
    if payload.plan.get("status") not in _STATUSES:
        raise HTTPException(status_code=422, detail={"code": "INVALID_PLAN_STATUS",
                            "message": "方案状态不合法。"})
    _validate_plan_payload(payload.plan)
    # The hash is recomputed server-side from the exact content being saved.
    # A client-supplied hash is NEVER trusted: an operator may legitimately
    # adjust the status/conditions before saving, and a stale hash from the
    # solve response must not refuse that save. The authoritative seal is the
    # one computed here, over the payload that is actually persisted.
    computed_plan_hash = compute_plan_hash(payload.plan)
    stored_plan = dict(payload.plan)
    stored_plan["plan_hash"] = computed_plan_hash
    if payload.source_file_id:
        record = db.get(FileRecord, payload.source_file_id)
        if not record:
            raise HTTPException(status_code=404, detail={"code": "FILE_NOT_FOUND",
                                "message": "来源文件不存在。"})
        if payload.customer_id and record.customer_id not in (None, payload.customer_id):
            raise HTTPException(status_code=404, detail={"code": "CUSTOMER_FILE_NOT_FOUND",
                                "message": "来源文件不属于当前客户。"})

    existing = (db.query(LoadingPlan)
                .filter(LoadingPlan.name == payload.name,
                        LoadingPlan.customer_id == payload.customer_id)
                .count())

    # Conditions are frozen here, not resolved later.  A saved set can be edited
    # or archived afterwards; a plan that cites it must keep the numbers it was
    # actually solved with, so the snapshot is what gets stored.
    raw_conditions = payload.conditions
    if raw_conditions is None:
        raw_conditions = payload.plan.get("conditions") or None
    conditions_json = None
    if raw_conditions is not None:
        try:
            condition_set = condition_library.normalise(raw_conditions)
        except condition_library.ConditionSetError as exc:
            raise HTTPException(status_code=422, detail=exc.to_dict()) from exc
        conditions_json = json.dumps(
            [item.to_dict() for item in condition_set.applied], ensure_ascii=False)

    input_data = dict(payload.input_data)
    # Freeze the box positions too.  A multi-container plan carries canonical
    # ``slot_specs`` (what the solver actually used); a single-container plan
    # only has what the page sent.  Preferring the solved list is what stops a
    # later UI edit from quietly rewriting the record of a finished plan.
    frozen_slots = payload.plan.get("slot_specs") or input_data.get("slots") or None
    if payload.condition_set_id:
        # Provenance only.  Reading the live set at load time would let a later
        # edit rewrite this plan's configuration.
        input_data["condition_set"] = {
            "set_id": payload.condition_set_id,
            "version": payload.condition_set_version,
            "snapshot_stored": conditions_json is not None,
        }

    record = LoadingPlan(
        name=payload.name,
        customer_id=payload.customer_id,
        source_file_id=payload.source_file_id,
        container_code=payload.container_code,
        status=payload.plan.get("status", "NOT_ENOUGH_DATA"),
        input_json=json.dumps(input_data, ensure_ascii=False),
        plan_json=json.dumps(stored_plan, ensure_ascii=False),
        plan_hash=computed_plan_hash,
        conditions_json=conditions_json,
        slots_json=json.dumps(frozen_slots, ensure_ascii=False) if frozen_slots else None,
        customer_profile_id=payload.customer_profile_id,
        customer_profile_version=payload.customer_profile_version,
        customer_profile_snapshot_json=json.dumps(payload.customer_profile_snapshot, ensure_ascii=False),
        revision=existing + 1,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return envelope(request, _plan_record_payload(record))


@loading_router.get("/loading/plans")
def list_plans(request: Request, customer_id: str | None = None,
               db: Session = Depends(get_db)):
    query = db.query(LoadingPlan)
    if customer_id is not None:
        query = query.filter(LoadingPlan.customer_id == customer_id)
    records = query.order_by(desc(LoadingPlan.created_at)).limit(200).all()
    return envelope(request, [_plan_record_payload(r) for r in records])


@loading_router.get("/loading/plans/{plan_id}")
def get_plan(plan_id: str, request: Request, db: Session = Depends(get_db)):
    record = db.get(LoadingPlan, plan_id)
    if not record:
        raise HTTPException(status_code=404, detail={"code": "PLAN_NOT_FOUND",
                            "message": "装柜方案不存在。"})
    data = _plan_record_payload(record)
    data["plan"] = json.loads(record.plan_json or "{}")
    # Expose the check instead of silently trusting the row: a MISMATCH tells
    # the operator the stored plan was altered after save. Formal exports go
    # through _plan_for_record and refuse that state.
    data["plan_hash_check"] = verify_plan_hash(data["plan"])
    data["input_data"] = json.loads(record.input_json or "{}")
    return envelope(request, data)


@loading_router.get("/loading/plans/{plan_id}/diagram")
def plan_diagram(plan_id: str, view: str, request: Request, download: bool = False,
                 format: str = "svg", scale: int = 2, show_cg: bool = True,
                 draft: bool = False, layer: str = "all", db: Session = Depends(get_db)):
    record = db.get(LoadingPlan, plan_id)
    if not record:
        raise HTTPException(status_code=404, detail={"code": "PLAN_NOT_FOUND",
                            "message": "装柜方案不存在。"})
    if view not in _VIEW_NAMES:
        raise HTTPException(status_code=400, detail={"code": "UNKNOWN_VIEW",
                            "message": f"未知视图：{view}"})
    plan, container, placements = _plan_for_record(record)
    svg = render_view(view, placements, container, status=record.status,
                      unplaced=plan.get("solve", {}).get("unplaced") or [],
                      show_cg=show_cg, draft=draft,
                      strategy=plan.get("strategy"), layer_filter=layer)
    # A view is a picture, not a delivery: it is stamped DRAFT when it was
    # drawn from an unsaved or unreviewed plan, and the header says which
    # of the two this response is without opening it.
    headers = {"X-Content-Type-Options": "nosniff",
               "X-Export-Kind": "draft" if draft else "view"}
    if getattr(record, "plan_hash", None):
        headers["X-Plan-Hash"] = record.plan_hash
    output_format = (format or "svg").lower()
    if output_format == "png":
        content = svg_to_png(svg, max(2, min(3, int(scale or 2))))
        media_type = "image/png"
        extension = f"{scale}x.png"
    else:
        content = svg
        media_type = "image/svg+xml"
        extension = "svg"
    if download:
        headers["Content-Disposition"] = _attachment(f"{record.name}-{view}-{_date_stamp()}-{extension}")
    return Response(content=content, media_type=media_type, headers=headers)


@loading_router.get("/loading/plans/{plan_id}/analysis/{kind}")
def plan_analysis(plan_id: str, kind: str, request: Request, download: bool = False,
                  format: str = "svg", scale: int = 2, draft: bool = False,
                  db: Session = Depends(get_db)):
    record = db.get(LoadingPlan, plan_id)
    if not record:
        raise HTTPException(status_code=404, detail={"code": "PLAN_NOT_FOUND",
                            "message": "装柜方案不存在。"})
    if kind not in _ANALYSIS_NAMES:
        raise HTTPException(status_code=400, detail={"code": "UNKNOWN_ANALYSIS",
                            "message": f"未知分析图：{kind}"})
    plan, container, placements = _plan_for_record(record)
    svg = render_analysis(kind, placements, container, status=record.status, draft=draft)
    # A view is a picture, not a delivery: it is stamped DRAFT when it was
    # drawn from an unsaved or unreviewed plan, and the header says which
    # of the two this response is without opening it.
    headers = {"X-Content-Type-Options": "nosniff",
               "X-Export-Kind": "draft" if draft else "view"}
    if getattr(record, "plan_hash", None):
        headers["X-Plan-Hash"] = record.plan_hash
    output_format = (format or "svg").lower()
    if output_format == "png":
        content = svg_to_png(svg, max(2, min(3, int(scale or 2))))
        media_type = "image/png"
        extension = f"{scale}x.png"
    else:
        content = svg
        media_type = "image/svg+xml"
        extension = "svg"
    if download:
        headers["Content-Disposition"] = _attachment(f"{record.name}-{kind}-{_date_stamp()}-{extension}")
    return Response(content=content, media_type=media_type, headers=headers)


@loading_router.get("/loading/plans/{plan_id}/export.zip")
def plan_export_zip(plan_id: str, db: Session = Depends(get_db)):
    record = db.get(LoadingPlan, plan_id)
    if not record:
        raise HTTPException(status_code=404, detail={"code": "PLAN_NOT_FOUND",
                            "message": "装柜方案不存在。"})
    plan, container, placements = _plan_for_record(record)
    _require_deliverable(record, placements)
    plan.setdefault("plan_id", record.id)
    payload = build_export_zip(plan, placements, container, name=record.name,
                               draft=False,
                               created_at=record.created_at.isoformat() if record.created_at else None)
    return Response(
        content=payload, media_type="application/zip",
        headers={**_official_headers(record.status, getattr(record, "plan_hash", None)),
                 "Content-Disposition": _attachment(f"{record.name}-装柜导出-{_date_stamp()}.zip")},
    )


@loading_router.get("/loading/plans/{plan_id}/export.pdf")
def plan_export_pdf(plan_id: str, db: Session = Depends(get_db)):
    record = db.get(LoadingPlan, plan_id)
    if not record:
        raise HTTPException(status_code=404, detail={"code": "PLAN_NOT_FOUND",
                            "message": "装柜方案不存在。"})
    plan, container, placements = _plan_for_record(record)
    _require_deliverable(record, placements)
    plan.setdefault("plan_id", record.id)
    customer = db.get(Customer, record.customer_id) if record.customer_id else None
    source = db.get(FileRecord, record.source_file_id) if record.source_file_id else None
    payload = build_pdf_report(
        plan, placements, container, name=record.name,
        customer_name=customer.name if customer else None,
        source_file_name=source.original_name if source else None,
        created_at=record.created_at.isoformat() if record.created_at else None,
        draft=False,
    )
    return Response(
        content=payload, media_type="application/pdf",
        headers={**_official_headers(record.status, getattr(record, "plan_hash", None)),
                 "Content-Disposition": _attachment(f"{record.name}-装柜工程报告-{_date_stamp()}.pdf")},
    )


@loading_router.post("/loading/export/preview", dependencies=[Depends(quote_auth.optional_write)])
def preview_export(payload: PreviewExportRequest):
    """Draft-only ZIP/PDF for an unsaved plan; always carries a DRAFT watermark."""
    plan = payload.plan
    container, placements = _objects_from_plan(plan)
    name = payload.name or "current-plan"
    output_format = (payload.format or "pdf").lower()
    if output_format == "zip":
        content = build_export_zip(plan, placements, container, name=name, draft=True)
        media_type = "application/zip"
        extension = "zip"
    elif output_format == "pdf":
        content = build_pdf_report(plan, placements, container, name=name, draft=True)
        media_type = "application/pdf"
        extension = "pdf"
    else:
        raise HTTPException(status_code=400, detail={"code": "UNKNOWN_EXPORT_FORMAT",
                            "message": "format 仅支持 pdf 或 zip。"})
    return Response(
        content=content, media_type=media_type,
        headers=_draft_headers(f"{name}-DRAFT-preview-{_date_stamp()}.{extension}"),
    )


@loading_router.post("/loading/export/preview/view", dependencies=[Depends(quote_auth.optional_write)])
def preview_export_view(payload: PreviewViewRequest):
    """Draft-only single-view SVG/PNG from an unsaved plan."""
    plan = payload.plan
    container, placements = _objects_from_plan(plan)
    if payload.view not in _VIEW_NAMES:
        raise HTTPException(status_code=400, detail={"code": "UNKNOWN_VIEW",
                            "message": f"未知视图：{payload.view}"})
    svg = render_view(payload.view, placements, container, status=plan.get("status"),
                      unplaced=plan.get("solve", {}).get("unplaced") or [],
                      show_cg=payload.show_cg, draft=True,
                      strategy=plan.get("strategy"), layer_filter=payload.layer)
    output_format = (payload.format or "svg").lower()
    if output_format == "png":
        content = svg_to_png(svg, max(2, min(3, int(payload.scale or 2))))
        media_type = "image/png"
        extension = f"{payload.scale}x.png"
    else:
        content = svg
        media_type = "image/svg+xml"
        extension = "svg"
    return Response(
        content=content, media_type=media_type,
        headers=_draft_headers(
            f"{payload.name or 'current-plan'}-{payload.view}-DRAFT-{_date_stamp()}-{extension}"),
    )


@loading_router.get("/loading/plans/{plan_id}/report")
def plan_report(plan_id: str, db: Session = Depends(get_db)):
    record = db.get(LoadingPlan, plan_id)
    if not record:
        raise HTTPException(status_code=404, detail={"code": "PLAN_NOT_FOUND",
                            "message": "装柜方案不存在。"})
    plan, _container, _placements = _plan_for_record(record)
    _require_deliverable(record, _placements)
    customer = db.get(Customer, record.customer_id) if record.customer_id else None
    source = db.get(FileRecord, record.source_file_id) if record.source_file_id else None
    html = build_report_html(
        plan, name=record.name,
        customer_name=customer.name if customer else None,
        source_file_name=source.original_name if source else None,
        created_at=record.created_at.isoformat() if record.created_at else None,
    )
    return Response(content=html, media_type="text/html; charset=utf-8",
                    headers={**_official_headers(record.status, getattr(record, "plan_hash", None)),
                             "Content-Disposition": f'inline; filename="loading-plan-{record.id}.html"'})


@loading_router.get("/loading/plans/{plan_id}/export.xlsx")
def plan_export(plan_id: str, db: Session = Depends(get_db)):
    record = db.get(LoadingPlan, plan_id)
    if not record:
        raise HTTPException(status_code=404, detail={"code": "PLAN_NOT_FOUND",
                            "message": "装柜方案不存在。"})
    plan, _container, _placements = _plan_for_record(record)
    _require_deliverable(record, _placements)
    customer = db.get(Customer, record.customer_id) if record.customer_id else None
    source = db.get(FileRecord, record.source_file_id) if record.source_file_id else None
    payload = build_export_xlsx(
        plan, name=record.name,
        customer_name=customer.name if customer else None,
        source_file_name=source.original_name if source else None,
        created_at=record.created_at.isoformat() if record.created_at else None,
    )
    filename = f"{record.name}-装柜方案.xlsx"
    return Response(
        content=payload,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={**_official_headers(record.status, getattr(record, "plan_hash", None)),
                 "Content-Disposition": _attachment(filename)},
    )


@loading_router.get("/loading/plans/{plan_id}/manifest.csv")
def plan_manifest_csv(plan_id: str, db: Session = Depends(get_db)):
    record = db.get(LoadingPlan, plan_id)
    if not record:
        raise HTTPException(status_code=404, detail={"code": "PLAN_NOT_FOUND",
                            "message": "装柜方案不存在。"})
    plan = json.loads(record.plan_json or "{}")
    # The manifest is one of the five files an operator sends out as a package,
    # so it answers to the same rule: it is not offered on its own out of a plan
    # that has no delivery behind it.  A draft preview stays available.
    _require_deliverable(
        record, list(plan.get("solve", {}).get("placements") or []))
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["cargo_id", "description", "package_type", "quantity",
                     "package_count", "length_mm", "width_mm", "height_mm",
                     "gross_weight_kg_per_package", "gross_weight_basis",
                     "stackable", "max_top_load_kg", "max_stack_layers"])
    for m in plan.get("manifest") or []:
        writer.writerow([_csv_safe(m.get("cargo_id")), _csv_safe(m.get("description")),
                         _csv_safe(m.get("package_type")),
                         m.get("quantity"), m.get("package_count"),
                         m.get("length_mm"), m.get("width_mm"), m.get("height_mm"),
                         m.get("gross_weight_kg"), _csv_safe(m.get("gross_weight_basis")),
                         m.get("stackable"), m.get("max_top_load_kg"),
                         m.get("max_stack_layers")])
    payload = ("\ufeff" + buffer.getvalue()).encode("utf-8")
    return Response(
        content=payload, media_type="text/csv; charset=utf-8",
        headers={**_official_headers(record.status, getattr(record, "plan_hash", None)),
                 "Content-Disposition": _attachment(f"{record.name}-manifest.csv")},
    )


def _plan_record_payload(record: LoadingPlan) -> dict:
    return {
        "plan_id": record.id,
        "name": record.name,
        "customer_id": record.customer_id,
        "source_file_id": record.source_file_id,
        "container_code": record.container_code,
        "status": record.status,
        # P2: stored seal. NULL means a pre-P2 legacy plan (never back-filled).
        "plan_hash": getattr(record, "plan_hash", None),
        "customer_profile_id": record.customer_profile_id,
        "customer_profile_version": record.customer_profile_version,
        "customer_profile_snapshot": json.loads(record.customer_profile_snapshot_json or "{}"),
        # NULL means the plan predates the condition library.  Reported as null
        # rather than [] so a reader can tell "no conditions" from "not recorded".
        "conditions": (json.loads(record.conditions_json)
                       if record.conditions_json else None),
        # NULL means "saved before slots were recorded", not "one container".
        "slots": (json.loads(record.slots_json)
                  if getattr(record, "slots_json", None) else None),
        "revision": record.revision,
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "updated_at": record.updated_at.isoformat() if record.updated_at else None,
    }
