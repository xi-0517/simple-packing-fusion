"""Independent HTTP surface for the simple packing module.

Deliberately its own prefix (``/loading/simple-packing``) and its own request and
response shapes.  It does not call ``plan_service``, does not read a customer
rule profile and does not write a ``LoadingPlan``: the professional loading page
keeps behaving exactly as before, and nothing here can change it.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field

from app.api.common import envelope
from app.services.auth.ownership import bind_case_owner, check_case_owner, require_plan_owner, require_case_owner
from app.core.config import settings
from app.db.session import get_db
from app.services.loading import cargo_adapter, template_match
from app.services.loading.container_specs import apply_overrides, get_profile, list_profiles
from app.services.simple_packing import MODULE_ID, RULE_VERSION, solve_packing
from app.services.simple_packing.parse_anchor import (
    AmendmentRejected,
    build_manual_package,
    file_digest,
    packages_digest,
)
from app.services.simple_packing.quality_gate import (
    VERDICT_BLOCKED,
    assess as assess_quality,
)
from app.services.simple_packing.export import build_export
from app.services.simple_packing.export_pdf import build_pdf
from app.services.simple_packing.service import SolveOptions
from app.services.simple_packing.rules import UPPER_LOAD_TOLERANCE_KG

from app.services import auth as quote_auth
simple_packing_router = APIRouter(dependencies=[Depends(quote_auth.module_guard("simple-packing"))])


class SimplePackageIn(BaseModel):
    package_id: str | None = None
    cargo_id: str | None = None
    cargo_name: str | None = None
    description: str | None = None
    quantity: float | None = None
    pieces: float | None = None
    length_mm: float | None = None
    width_mm: float | None = None
    height_mm: float | None = None
    weight_kg: float | None = None
    weight_semantics: str | None = None
    weight_source: str | None = None
    weight_unit: str | None = None
    stackable_declared: bool | None = None
    declared_top_load_kg: float | None = None
    # V3.7: the declared constraints and count provenance the parser produces.
    # They were being silently dropped by this model, so a round trip through
    # the API lost them and a solve could not be anchored to the parse.
    fragile: bool | None = None
    max_stack_layers: int | None = None
    min_stack_layers: int | None = None
    exact_stack_layers: int | None = None
    package_count_basis: str | None = None
    remarks: str | None = None
    p_sales_exact_two_layers: bool = False
    color_group: str | None = None
    can_rotate_90: bool = True
    issues: list[dict] = Field(default_factory=list)
    source_refs: list[dict] = Field(default_factory=list)


class SimpleSolveIn(BaseModel):
    packages: list[SimplePackageIn] = Field(default_factory=list)
    container_code: str = "40GP"
    container_count: int = 1
    allow_stacking: bool = True
    layout_mode: str = "stack"
    include_views: bool = True
    view_container_index: int = 0
    container_overrides: dict | None = None
    #: V3.7 P0-6/R2: which recorded parse these packages claim to come from.
    #: Required by default — see ``anchor_policy``.
    parse_session_id: str | None = None
    #: DEPRECATED (V3.7 R2).  Retained only so old clients do not 422 on an
    #: unknown field.  It is **ignored**: a correction is authorised by a
    #: recorded amendment, never by a flag the browser sets about itself.
    edited_after_parse: bool = False
    #: ``require`` (default) refuses a solve with no parse session;
    #: ``legacy`` is an explicit, recorded opt-out for old clients.
    anchor_policy: str = "require"


def _attachment(filename: str) -> str:
    """Content-Disposition 的两个名字。

    ``filename*`` 是 UTF-8 的，现代浏览器优先用它；``filename`` 是给老客户端的
    ASCII 兜底。兜底必须**保留真实扩展名**——这里原来硬编码成 ``.xlsx``，于是
    PDF 导出在老浏览器会被存成 .xlsx；中文名全被剥掉时也不能只剩一个 "_"。
    """
    safe = re.sub(r'[\r\n"\\]', "_", filename or "simple-packing")
    suffix = Path(safe).suffix
    ascii_name = safe.encode("ascii", "ignore").decode("ascii").strip(" ._")
    if not ascii_name or ascii_name.lower() == suffix.lower().lstrip("."):
        ascii_name = f"report{suffix}"
    return (f'attachment; filename="{ascii_name}"; '
            f"filename*=UTF-8''{quote(safe)}")


#: 报告名称最长保留多少字。文件名在 Excel/网盘/邮件附件里都要能读，48 字够写
#: "客户 + 柜型 + 批次"，再长就会被文件管理器截断成同一串前缀。
REPORT_NAME_LIMIT = 48


def _clean_report_name(raw: str | None) -> str:
    """把用户填的报告名整理成能直接当文件名的形状。

    只做"能不能当名字"的清理，**不改内容顺序**：控制字符换成空格、把路径分隔符
    与 Windows 保留字符换成下划线、连续空白压成一个、去掉首尾的点与空格、剥掉
    用户自己带的 ``.pdf``（后缀由服务端唯一决定，否则会出现 ``xx.pdf.pdf``），
    最后截到 ``REPORT_NAME_LIMIT``。

    返回空串表示"没填"——调用方必须回落到系统默认名。绝不返回一个只剩标点的
    名字，也绝不因为用户填了怪名字就抛 422：命名是便利功能，不该阻断导出。
    """
    name = re.sub(r"[\x00-\x1f\x7f]", " ", raw or "")
    name = re.sub(r'[\\/:*?"<>|]', "_", name)
    name = re.sub(r"\s+", " ", name)
    while name.lower().endswith(".pdf"):
        name = name[:-4]
    name = name.strip(" .")[:REPORT_NAME_LIMIT].strip(" .")
    # 只有标点/下划线也算"没填"：它做文件名毫无信息量，还会覆盖上一次导出。
    return "" if not re.search(r"[^\W_]", name, re.UNICODE) else name


@simple_packing_router.get("/loading/simple-packing/containers")
def simple_containers(request: Request):
    """Same container profiles the professional page reads -- one source of truth."""
    return envelope(request, {
        "module": MODULE_ID,
        "rule_version": RULE_VERSION,
        "upper_load_tolerance_kg": UPPER_LOAD_TOLERANCE_KG,
        "containers": [c.to_dict() for c in list_profiles()],
    })


#: 简易装箱自定义柜型库（工具自身配置，不触碰生产柜型常量）。
CONTAINER_LIBRARY_FILE = (Path(__file__).resolve().parents[1] / "resources"
                          / "simple_packing_container_library.json")
#: 允许逐柜覆盖的字段；其它键一律丢弃，内置规格永不写回。
CONTAINER_EDITABLE_FIELDS = (
    "internal_length_mm", "internal_width_mm", "internal_height_mm",
    "door_width_mm", "door_height_mm", "max_payload_kg", "floor_load_kg_per_m2",
    "container_type",
)


def _read_container_library() -> dict:
    try:
        data = json.loads(CONTAINER_LIBRARY_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"version": 1, "containers": []}
    if not isinstance(data, dict) or not isinstance(data.get("containers"), list):
        return {"version": 1, "containers": []}
    return data


def _validate_library_item(raw: dict) -> dict:
    """校验一条自定义柜型：数值口径复用生产 apply_overrides，不另设容差。"""
    if not isinstance(raw, dict):
        raise ValueError("柜型条目必须是对象")
    item_id = str(raw.get("id") or "").strip()
    name = str(raw.get("name") or "").strip()
    code = str(raw.get("code") or "").strip().upper()
    if not item_id or not name or not code:
        raise ValueError("自定义柜型需要 id、名称和基于的内置柜型")
    try:
        base = get_profile(code)
    except KeyError as exc:
        raise ValueError(f"基于的内置柜型不存在：{code}") from exc
    raw_overrides = raw.get("overrides") if isinstance(raw.get("overrides"), dict) else {}
    overrides: dict = {}
    for key in CONTAINER_EDITABLE_FIELDS:
        if key in raw_overrides and raw_overrides[key] not in (None, ""):
            overrides[key] = raw_overrides[key]
    # apply_overrides 会做类型转换、正数校验、门高/角高一致性校验。
    resolved = apply_overrides(base, overrides)
    clean = {key: getattr(resolved, key) for key in overrides}
    return {"id": item_id, "name": name, "code": code, "overrides": clean}


def _enrich_library_item(item: dict) -> dict:
    """把覆盖项解析成实际规格供界面展示；解析失败如实标为无效。"""
    try:
        resolved = apply_overrides(get_profile(str(item["code"])), item.get("overrides") or {})
        spec = {key: getattr(resolved, key) for key in CONTAINER_EDITABLE_FIELDS}
        valid = True
    except (KeyError, ValueError):
        spec, valid = {}, False
    return {**item, "resolved": spec, "valid": valid}


class ContainerLibraryIn(BaseModel):
    containers: list[dict] = Field(default_factory=list)


@simple_packing_router.get("/loading/simple-packing/container-library")
def container_library(request: Request):
    """内置柜型（只读）+ 自定义柜型（可编辑）。内置规格来自唯一权威源。"""
    data = _read_container_library()
    customs = [_enrich_library_item(x) for x in data["containers"]]
    return envelope(request, {
        "module": MODULE_ID,
        "source": str(CONTAINER_LIBRARY_FILE.relative_to(CONTAINER_LIBRARY_FILE.parents[2])),
        "builtins": [c.to_dict() for c in list_profiles()],
        "customs": customs,
        "editable_fields": list(CONTAINER_EDITABLE_FIELDS),
    })


@simple_packing_router.post("/loading/simple-packing/container-library",
                            dependencies=[Depends(quote_auth.optional_write)])
def save_container_library(payload: ContainerLibraryIn, request: Request):
    """保存自定义柜型库。只写工具自己的 JSON，不修改内置预设或历史方案。"""
    raw_items = payload.containers
    if len(raw_items) > 50:
        raise HTTPException(status_code=422, detail={
            "code": "CONTAINER_LIBRARY_TOO_LARGE", "message": "自定义柜型最多 50 条"})
    items: list[dict] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_items):
        try:
            item = _validate_library_item(raw)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail={
                "code": "CONTAINER_LIBRARY_INVALID",
                "message": f"第 {index + 1} 条柜型无效：{exc}"}) from exc
        if item["id"] in seen:
            raise HTTPException(status_code=422, detail={
                "code": "CONTAINER_LIBRARY_DUPLICATE_ID",
                "message": f"柜型 id 重复：{item['id']}"})
        seen.add(item["id"])
        items.append(item)
    data = {"version": 1, "note": _read_container_library().get("note", ""),
            "containers": items}
    tmp = CONTAINER_LIBRARY_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(CONTAINER_LIBRARY_FILE)
    return envelope(request, {"saved": len(items),
                              "containers": [_enrich_library_item(x) for x in items]})


@simple_packing_router.post("/loading/simple-packing/parse", dependencies=[Depends(quote_auth.optional_write)])
async def simple_parse(request: Request, file: UploadFile = File(...),
                       column_mapping: str | None = Form(default=None),
                       selected_sheet: str | None = Form(default=None),
                       customer_id: str | None = Form(default=None),
                       user: Any = Depends(quote_auth.get_optional_user),
                       db=Depends(get_db)):
    """Read a packing list into the simple module's own package list.

    The parse goes through ``cargo_adapter`` -- the same adapter the workbench
    uses -- so lines, groups and weights cannot disagree with the professional
    entry.  Nothing is solved here and nothing is persisted.

    V2.1 import recognition: ``column_mapping`` is an optional JSON string with
    four keys (name/size/weight/quantity), each a column letter such as "B".
    It is translated into the parser's canonical mapping override, so the
    operator's confirmed four-column choice drives recognition.  Unspecified
    keys fall back to the parser's automatic detection.
    """
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in (".xlsx", ".xlsm"):
        raise HTTPException(status_code=400, detail={
            "code": "UNSUPPORTED_CARGO_FILE",
            "message": "简易装箱目前仅支持 XLSX/XLSM；旧版 .xls 请另存为 .xlsx 后上传。",
        })
    buffer = await file.read()
    if not buffer:
        raise HTTPException(status_code=400, detail={
            "code": "EMPTY_FILE", "message": "上传文件为空。"})
    if len(buffer) > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail={
            "code": "FILE_TOO_LARGE", "message": "货物清单超过允许的上传大小。"})

    from app.services.simple_packing.service import build_packages
    from openpyxl.utils import column_index_from_string

    override: dict[str, int] | None = None
    override_note: list[str] = []
    if column_mapping:
        try:
            chosen = json.loads(column_mapping)
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=422, detail={
                "code": "INVALID_COLUMN_MAPPING", "message": str(exc)})
        if not isinstance(chosen, dict):
            raise HTTPException(status_code=422, detail={
                "code": "INVALID_COLUMN_MAPPING", "message": "列映射必须是对象"})
        override = {}
        for label, spec in chosen.items():
            if label not in FOUR_COLUMN_FIELDS:
                raise HTTPException(status_code=422, detail={
                    "code": "INVALID_COLUMN_MAPPING",
                    "message": f"未知列类别：{label}"})
            fields = FOUR_COLUMN_FIELDS[label]
            canonical_field = fields[0]
            letter = None
            if isinstance(spec, str):
                letter = spec
            elif isinstance(spec, dict):
                letter = spec.get("column")
                if spec.get("field") in fields:
                    canonical_field = spec["field"]
            if not letter:
                continue
            try:
                idx = column_index_from_string(str(letter).strip().upper()) - 1
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(status_code=422, detail={
                    "code": "INVALID_COLUMN_MAPPING",
                    "message": f"非法列字母 {letter}: {exc}"})
            override[canonical_field] = idx
            override_note.append(f"{label}→{letter}({canonical_field})")
        override = override or None

    template_receipt: dict | None = None
    try:
        # V4 A5: when a customer is named and the operator did not pin a manual
        # mapping, reuse the SAME saved-template system the Excel-import module
        # uses (no second template store).  ``_inspect_upload`` applies the
        # customer-scoped template, re-locates fields by header, and returns the
        # preview + shipment from that single parse.  Manual mapping / explicit
        # sheet still win, preserving all existing behaviour.
        if customer_id and not override and selected_sheet is None:
            from app.api.excel_import import _inspect_upload
            preview, shipment = _inspect_upload(
                buffer, file.filename or "cargo.xlsx", None, None, None, None,
                db, customer_id=customer_id)
            template_receipt = {
                "customer_id": customer_id,
                "applied_template": preview.get("applied_template"),
                "template_match": preview.get("template_match"),
                "template_id": preview.get("template_id"),
            }
        else:
            shipment = cargo_adapter.parse_document(
                buffer, file.filename or "cargo.xlsx",
                sheet_name=selected_sheet, mapping_override=override,
                customer_id=customer_id)
            preview = cargo_adapter.adapt_preview(shipment, buffer, file.filename or "cargo.xlsx")
        cargo = cargo_adapter.adapt_packages(shipment)
        packages = build_packages(cargo)
    except Exception as exc:  # noqa: BLE001 - a malformed workbook is a 422
        raise HTTPException(status_code=422, detail={
            "code": "CARGO_PARSE_FAILED",
            "message": f"货物清单解析失败：{exc.__class__.__name__}: {exc}",
        }) from exc

    if not packages:
        raise HTTPException(status_code=422, detail={
            "code": "NO_CARGO_ROWS", "message": "没有从该文件中读到任何货物行。"})

    totals = {}
    try:
        totals = shipment.totals()
    except Exception:  # noqa: BLE001 - totals must never block a readable parse
        totals = {}

    summary = {
        "total_packages": len(packages),
        "total_weight_kg": round(
            sum(p.weight_kg for p in packages if p.weight_known), 3),
        "unknown_weight_packages": sum(1 for p in packages if not p.weight_known),
        "unverified_weight_semantics_packages": sum(
            1 for p in packages if p.weight_known and p.weight_semantics != "gross"),
        "missing_dimension_packages": sum(1 for p in packages if not p.has_geometry),
        # P0-6: the three counts a solve can be reconciled against.  Before
        # this the response could not even say how many goods lines it read,
        # so "the sheet said 732 cartons" had nothing to be compared with.
        "cargo_item_line_count": totals.get("cargo_item_line_count"),
        "package_group_count": totals.get("package_group_count"),
        "physical_package_count": totals.get("physical_package_count"),
        "implied_count_packages": sum(
            1 for p in packages
            if getattr(p, "package_count_basis", "declared") == "implied_single_package"),
    }

    # --- P0-6: record the parse so a later solve can be judged against it ---
    session_row, session_error = _record_parse_session(
        buffer=buffer, file_name=file.filename, sheet=selected_sheet,
        packages=packages, summary=summary,
        recognition_mode="manual_override" if override_note else "automatic",
        user=user, preview=preview)
    if session_error:
        summary["parse_session_error"] = session_error

    # V3.7 质量门禁：解析阶段就把结论说清楚，别等到求解才崩在内部措辞上。
    quality = assess_quality(
        [p.to_dict() for p in packages],
        implied_count_packages=summary.get("implied_count_packages") or 0)

    return envelope(request, {
        "module": MODULE_ID,
        "rule_version": RULE_VERSION,
        "file_name": file.filename,
        "file_sha256": file_digest(buffer),
        "parse_session_id": getattr(session_row, "id", None),
        "package_digest": getattr(session_row, "package_digest",
                                  None) or packages_digest(p.to_dict() for p in packages),
        "column_recognition": {
            "mode": "manual_override" if override_note else (
                "saved_template" if (template_receipt or {}).get("applied_template") else "automatic"),
            "applied": override_note,
            "selected_sheet": selected_sheet,
        },
        # V4 A5: provenance of any reused customer template mapping.  Absent when
        # no customer was named or no template applied — never a fabricated hit.
        "template_receipt": template_receipt,
        "parse_status": preview.get("parse_status"),
        "quality_gate": quality,
        "packages": [p.to_dict() for p in packages],
        "summary": summary,
        "blocking_reasons": preview.get("blocking_reasons") or [],
        "warnings": preview.get("warnings") or [],
    })


def _solve(payload: SimpleSolveIn) -> dict:
    if not payload.packages:
        raise HTTPException(status_code=422, detail={
            "code": "NO_PACKAGES", "message": "没有待装货物，无法计算装箱方案。"})
    if payload.container_count < 1 or payload.container_count > 50:
        raise HTTPException(status_code=422, detail={
            "code": "INVALID_CONTAINER_COUNT", "message": "柜量必须在 1~50 之间。"})
    if payload.layout_mode not in ("stack", "flat", "layer", "shared"):
        raise HTTPException(status_code=422, detail={
            "code": "INVALID_LAYOUT_MODE",
            "message": "排列方式仅支持 stack（成垛）、flat（平铺）、layer（分层满铺）"
                       "或 shared（共同承压分层满铺）。"})
    options = SolveOptions(
        allow_stacking=bool(payload.allow_stacking),
        layout_mode=payload.layout_mode,
        container_overrides=payload.container_overrides,
        include_views=bool(payload.include_views),
        view_container_index=int(payload.view_container_index or 0),
    )
    try:
        return solve_packing(
            [item.model_dump() for item in payload.packages],
            container_code=payload.container_code,
            container_count=payload.container_count,
            options=options,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={
            "code": "SIMPLE_PACKING_REJECTED", "message": str(exc)}) from exc


@simple_packing_router.post("/loading/simple-packing/solve", dependencies=[Depends(quote_auth.optional_write)])
def simple_solve(payload: SimpleSolveIn, request: Request):
    anchor = _verify_solve_anchor(
        parse_session_id=payload.parse_session_id,
        packages=[item.model_dump() for item in payload.packages],
        anchor_policy=payload.anchor_policy)
    result = _solve(payload)
    result["solve_anchor"] = anchor
    # V5.6 / A3: additive, redacted run record for traceability.  Never feeds
    # back into the solver or changes any placement / validation decision.
    from app.services.simple_packing.fingerprints import (
        FINGERPRINT_VERSION, build_run_record,
    )
    result["run_record"] = build_run_record(
        request_id=getattr(request.state, "request_id", None),
        rows=result.get("packages") or [],
        rules_source="CustomerRuleProfile",
        rules_version=result.get("rule_version"),
        algorithm_version=f"simple-2d-{FINGERPRINT_VERSION}",
        elapsed_s=None,
        placed_count=(result.get("summary") or {}).get("placed_packages"),
        unplaced=result.get("unplaced") or [],
        validator_status=result.get("status"),
        delivery_eligible=None,
    )
    return envelope(request, result)


@simple_packing_router.post("/loading/simple-packing/export", dependencies=[Depends(quote_auth.optional_write)])
def simple_export(payload: SimpleSolveIn, request: Request):
    result = _solve(payload)
    content = build_export(result)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    filename = f"简易装箱_{result['container']['code']}_{stamp}.xlsx"
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": _attachment(filename),
            "X-Content-Type-Options": "nosniff",
            "X-Module": MODULE_ID,
            "X-Rule-Version": RULE_VERSION,
        },
    )


@simple_packing_router.post("/loading/simple-packing/export-pdf", dependencies=[Depends(quote_auth.optional_write)])
def simple_export_pdf(payload: SimpleSolveIn, request: Request):
    """A3 landscape engineering report, laid out like the professional one.

    The payload is the same solve request the page just used: the PDF is a
    rendering of that result, not a second solve with a different input.  Views
    are asked for explicitly so the three drawings are part of the report.
    """
    payload.include_views = True
    result = _solve(payload)
    content = build_pdf(
        result,
        name=f"{result['container']['code']} 装箱方案 · {result['result_id']}",
        draft=True,
    )
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    filename = f"简易装箱_{result['container']['code']}_{stamp}.pdf"
    return Response(
        content=content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": _attachment(filename),
            "X-Content-Type-Options": "nosniff",
            "X-Module": MODULE_ID,
            "X-Rule-Version": RULE_VERSION,
            "X-Result-Id": result["result_id"],
        },
    )


# ---------------------------------------------------------------------------
# V2.1 满载寻优（Full Load Optimizer）— 独立模式，Shadow
# ---------------------------------------------------------------------------

class FullLoadSolveIn(BaseModel):
    packages: list[dict] = Field(default_factory=list)
    profile_id: str = "generic"
    container_codes: list[str] = Field(default_factory=list)
    #: 逐柜规格：{"code": "20GP", "overrides": {...}}，来自自定义柜型库。
    slots: list[dict] = Field(default_factory=list)
    detected_company: str | None = None
    profile_confirmed: bool = False
    options: dict = Field(default_factory=dict)
    rows: list[dict] = Field(default_factory=list)


def _full_load_db_profile(row) -> dict:
    """把数据库中的客户规则档案展开成引擎可直接消费的完整字典。

    ``list_profiles`` 只需要元数据即可渲染下拉，但 ``load_profile`` 必须拿到
    rules/defaults/aliases 才能让规则真正生效。此前只传元数据，选中 db: 档案
    求解时会落到 UNKNOWN_PROFILE 或静默退化为无规则。
    """
    return {
        "profile_id": str(row.id),
        "customer_id": row.customer_id,
        "name": row.name,
        "version": row.version,
        "enabled": row.enabled,
        "aliases": json.loads(row.aliases_json or "[]"),
        "rules": json.loads(row.rules_json or "[]"),
        "defaults": json.loads(row.defaults_json or "{}"),
        "objectives": json.loads(row.objectives_json or "[]"),
        "validation": json.loads(row.validation_json or "{}"),
    }


@simple_packing_router.get("/loading/simple-packing/full-load/profiles")
def full_load_profiles(request: Request):
    """可选客户规则档案清单（通用 + 所有客户 JSON + DB 已启用档案）。"""
    from app.services.simple_packing.full_load import list_rule_profiles
    from app.models.entities import CustomerRuleProfile
    from app.db.session import get_db
    db = next(get_db())
    try:
        rows = [_full_load_db_profile(r) for r in db.query(CustomerRuleProfile).all()]
    finally:
        db.close()
    return envelope(request, {"profiles": list_rule_profiles(rows)})


@simple_packing_router.post("/loading/simple-packing/full-load/solve",
                            dependencies=[Depends(quote_auth.optional_write)])
def full_load_solve(payload: FullLoadSolveIn, request: Request):
    """客户规则驱动的满载寻优；客户不一致且未确认时返回 422 门禁。"""
    from app.services.simple_packing.full_load import solve_full_load
    from app.models.entities import CustomerRuleProfile
    from app.db.session import get_db
    db_profiles: list[dict] = []
    if str(payload.profile_id).startswith("db:"):
        db = next(get_db())
        try:
            db_profiles = [_full_load_db_profile(r)
                           for r in db.query(CustomerRuleProfile).all()]
        finally:
            db.close()
    result = solve_full_load(
        payload.packages,
        profile_id=payload.profile_id,
        container_codes=payload.container_codes,
        slots=payload.slots,
        detected_company=payload.detected_company,
        profile_confirmed=payload.profile_confirmed,
        options=payload.options,
        rows=payload.rows,
        db_profiles=db_profiles,
    )
    if result.get("stopped") and result.get("reason") == "CUSTOMER_PROFILE_MISMATCH_UNCONFIRMED":
        raise HTTPException(status_code=422, detail={
            "code": "CUSTOMER_PROFILE_MISMATCH_UNCONFIRMED",
            "warnings": result["warnings"],
        })
    return envelope(request, result)


class MultiPlanIn(BaseModel):
    """Gate Z6：多方案候选请求。

    ``constraint`` 是**用户对柜型/柜量的授权语义**（FIXED / PREFERRED /
    FLEXIBLE），不是求解参数。服务端只在这个授权范围内枚举组合，
    不会自动加柜、不会自动换柜型。
    """

    packages: list[dict] = Field(default_factory=list)
    profile_id: str = "generic"
    fixed_codes: list[str] = Field(default_factory=list)
    mode: str = "FIXED"
    allowed_codes: list[str] = Field(default_factory=list)
    min_count: int | None = None
    max_count: int | None = None
    allow_mix: bool = False
    allow_add_count: bool = True
    max_candidates: int = 8
    slots: list[dict] = Field(default_factory=list)
    detected_company: str | None = None
    profile_confirmed: bool = False
    rows: list[dict] = Field(default_factory=list)
    options: dict = Field(default_factory=dict)
    deadline_seconds: float = 60.0
    per_candidate_seconds: float = 20.0


@simple_packing_router.post("/loading/simple-packing/full-load/multi-plan",
                            dependencies=[Depends(quote_auth.optional_write)])
def full_load_multi_plan(payload: MultiPlanIn, request: Request):
    """生成多套候选装箱方案；**不写任何 Plan**。

    每个候选都是一次独立的 ``solve_full_load``，合法性来自该次调用内的生产
    Validator。响应里的 ``candidates[].payload`` 是"选中该候选后用作当前方案"
    所需的最小完整快照，前端不再自行拼装坐标。
    """
    from app.services.simple_packing.multi_plan import (
        MultiPlanConstraintError,
        PlanConstraint,
        generate_multi_plan,
    )
    from app.models.entities import CustomerRuleProfile
    from app.db.session import get_db

    if not payload.packages:
        raise HTTPException(status_code=422, detail={"code": "PACKAGES_REQUIRED"})
    try:
        constraint = PlanConstraint(
            mode=payload.mode,
            fixed_codes=tuple(payload.fixed_codes or ()),
            allowed_codes=tuple(payload.allowed_codes or ()),
            min_count=payload.min_count,
            max_count=payload.max_count,
            allow_mix=payload.allow_mix,
            allow_add_count=payload.allow_add_count,
            max_candidates=payload.max_candidates,
        )
    except MultiPlanConstraintError as exc:
        raise HTTPException(status_code=422, detail={
            "code": "INVALID_PLAN_CONSTRAINT", "message": str(exc)}) from exc

    db_profiles: list[dict] = []
    if str(payload.profile_id).startswith("db:"):
        db = next(get_db())
        try:
            db_profiles = [_full_load_db_profile(r)
                           for r in db.query(CustomerRuleProfile).all()]
        finally:
            db.close()
    result = generate_multi_plan(
        payload.packages,
        constraint,
        profile_id=payload.profile_id,
        detected_company=payload.detected_company,
        profile_confirmed=payload.profile_confirmed,
        rows=payload.rows,
        slots=payload.slots,
        db_profiles=db_profiles,
        solve_options=payload.options,
        deadline_seconds=payload.deadline_seconds,
        per_candidate_seconds=payload.per_candidate_seconds,
    )
    return envelope(request, result)


class PlacementSearchIn(BaseModel):
    """V3.5 拖放补装：主动位置搜索请求。鼠标位置仅作偏好区域，不作最终坐标。"""
    packages: list[dict] = Field(default_factory=list)
    cargo_id: str = ""
    slot: int = 0
    profile_id: str = "generic"
    container_codes: list[str] = Field(default_factory=list)
    slots: list[dict] = Field(default_factory=list)
    rows: list[dict] = Field(default_factory=list)
    detected_company: str | None = None
    profile_confirmed: bool = False
    preferred_point: list[float] | None = None


@simple_packing_router.post("/loading/simple-packing/full-load/search-placement",
                            dependencies=[Depends(quote_auth.optional_write)])
def full_load_search_placement(payload: PlacementSearchIn, request: Request):
    """对目标柜重解，返回目标货物的真实合法落位候选（含独立验证）。不写任何 Plan。"""
    from app.services.simple_packing.placement_search import search_placement
    from app.models.entities import CustomerRuleProfile
    from app.db.session import get_db

    if not payload.cargo_id:
        raise HTTPException(status_code=422, detail={"code": "CARGO_ID_REQUIRED"})
    if not payload.packages:
        raise HTTPException(status_code=422, detail={"code": "PACKAGES_REQUIRED"})
    if not payload.container_codes:
        raise HTTPException(status_code=422, detail={"code": "CONTAINER_CODES_REQUIRED"})

    db_profiles: list[dict] = []
    if str(payload.profile_id).startswith("db:"):
        db = next(get_db())
        try:
            db_profiles = [_full_load_db_profile(r)
                           for r in db.query(CustomerRuleProfile).all()]
        finally:
            db.close()
    result = search_placement(
        packages=payload.packages, cargo_id=payload.cargo_id, slot=payload.slot,
        profile_id=payload.profile_id, container_codes=payload.container_codes,
        slots=payload.slots or None, rows=payload.rows or None,
        detected_company=payload.detected_company,
        profile_confirmed=payload.profile_confirmed,
        preferred_point=payload.preferred_point, db_profiles=db_profiles,
    )
    return envelope(request, result)


class FullLoadPdfIn(BaseModel):
    """复用页面上已有的求解结果，不再跑一次耗时求解。

    ``images`` 是浏览器 WebGL 实时渲染的 JPEG dataURL（键为 iso/top/front/side）。
    与 ``V351LabReportIn.images`` 的差别只有一处：**默认值是 None 而不是 {}**。
    这个端点有历史调用方（脚本、E2E、旧前端），它们不带这个字段；``None`` 保持
    "原格式、不加页"，``{}`` 才是"本次就是要放图但一张也没截到"，报告须因此印
    一页缺图说明。两者混为一谈会让旧调用方凭空多出一页。
    """

    result: dict = Field(default_factory=dict)
    file_name: str | None = None
    #: 用户自己填的报告名；给了就用它当文件名并在报告里印出来，留空沿用系统默认名。
    #: 与 ``file_name``（源箱单文件名）不是一回事：那份是**出处**，不能改名。
    report_name: str | None = None
    #: {'iso'|'top'|'front'|'side': 'data:image/jpeg;base64,...'}；None = 老调用方。
    images: dict[str, str] | None = None
    #: 被截图的柜位（0 基）。报告标题据此写"柜 N"，多柜时说明其余柜位未截。
    slot: int | None = None


@simple_packing_router.post("/loading/simple-packing/full-load/export-pdf",
                            dependencies=[Depends(quote_auth.optional_write)])
def full_load_export_pdf(payload: FullLoadPdfIn, request: Request):
    """逐件搭配 + 例外 + 空间利用率 + 连续剩余空间的 PDF 报告。

    ``images`` 非 None 时报告多一页「三维实景」：图上写的是浏览器此刻渲染的
    画面（含用户自己转过的相机），不是后端按坐标重绘的示意图。图片坏掉、
    超限或格式不对时只丢那一张，报告照出。
    """
    from app.services.simple_packing.full_load.report_pdf import build_full_load_pdf
    result = payload.result or {}
    if not result or not isinstance(result.get("result"), dict):
        raise HTTPException(status_code=422, detail={
            "code": "FULL_LOAD_RESULT_REQUIRED",
            "message": "请先运行满载寻优，再用本次结果导出 PDF",
        })
    # 名字清理只做一次：报告里印的和文件名用的是**同一个**字符串，分两次算
    # 万一规则以后改成带状态（比如大小写），就会出现两处不一致。
    named = _clean_report_name(payload.report_name)
    content = build_full_load_pdf(result, payload.file_name,
                                  images=payload.images, slot=payload.slot,
                                  report_name=named)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    filename = (f"{named}.pdf" if named
                else f"满载寻优_{result.get('result_id') or 'report'}_{stamp}.pdf")
    return Response(
        content=content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": _attachment(filename),
            "X-Content-Type-Options": "nosniff",
            "X-Module": MODULE_ID,
            "X-Result-Id": str(result.get("result_id") or ""),
        },
    )


@simple_packing_router.post("/loading/simple-packing/full-load/export-guide-pdf",
                            dependencies=[Depends(quote_auth.optional_write)])
def full_load_export_guide_pdf(payload: FullLoadPdfIn, request: Request):
    """逐层现场装柜指导 PDF，来自同一份已算结果，不重新求解。"""
    from app.services.simple_packing.full_load.guide_export import build_loading_guide_pdf
    result = payload.result or {}
    if not result or not isinstance(result.get("result"), dict):
        raise HTTPException(status_code=422, detail={
            "code": "FULL_LOAD_RESULT_REQUIRED",
            "message": "请先运行满载寻优，再用本次结果导出装柜指导",
        })
    named = _clean_report_name(payload.report_name)
    content = build_loading_guide_pdf(result, payload.file_name, report_name=named)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    filename = (f"{named}.pdf" if named
                else f"现场装柜指导_{result.get('result_id') or 'guide'}_{stamp}.pdf")
    return Response(
        content=content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": _attachment(filename),
            "X-Content-Type-Options": "nosniff",
            "X-Module": MODULE_ID,
            "X-Result-Id": str(result.get("result_id") or ""),
        },
    )


# ---------------------------------------------------------------------------
# 导入页四列识别（名称 / 尺寸 / 毛重 / 数量）
# ---------------------------------------------------------------------------

#: 用户可见的四列名头 → 解析器规范字段。毛重优先逐箱毛重，退回行总重。
FOUR_COLUMN_FIELDS = {
    "name": ("cargo_name", "cargo_code", "description"),
    "size": ("dimensions", "length_mm", "width_mm", "height_mm"),
    "weight": ("package_gross_weight", "gross_weight", "line_total_weight",
               "line_net_weight", "piece_net_weight"),
    "quantity": ("package_count", "item_quantity"),
}


@simple_packing_router.post("/loading/simple-packing/detect-columns",
                            dependencies=[Depends(quote_auth.optional_write)])
async def simple_detect_columns(request: Request, file: UploadFile = File(...)):
    """识别上传箱单的表头行与四列（名称/尺寸/毛重/数量）。

    只读扫描，不解析货物、不落库。返回每列的候选（列字母 + 表头文字 + 置信度），
    供导入页展示并让用户确认/覆盖。
    """
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in (".xlsx", ".xlsm"):
        raise HTTPException(status_code=400, detail={"code": "UNSUPPORTED_CARGO_FILE"})
    buffer = await file.read()
    if not buffer:
        raise HTTPException(status_code=422, detail={"code": "EMPTY_FILE"})
    from app.services.loading import cargo_parser as cp
    from openpyxl.utils import get_column_letter

    company_text = None
    try:
        preview_shipment = cargo_adapter.parse_document(buffer, file.filename or "cargo.xlsx")
        company_text = getattr(preview_shipment, "company_text", None)
    except Exception:  # noqa: BLE001 - detection is best-effort
        pass

    sheets_out = []
    for sh in cp._load_sheets(buffer, file.filename or "cargo.xlsx"):
        ranked = cp._rank_headers(sh)
        best = ranked[0] if ranked else None
        mapping = best.get("mapping") if best else {}
        labels = best.get("labels") if best else {}
        confidence = best.get("confidence") if best else {}
        sheet_four: dict[str, list[dict]] = {}
        for label, fields in FOUR_COLUMN_FIELDS.items():
            candidates = []
            for field in fields:
                if field in mapping:
                    col = mapping[field]
                    candidates.append({
                        "field": field,
                        "column": get_column_letter(col + 1),
                        "header": str(labels.get(col) or "").strip(),
                        "confidence": round(float(confidence.get(field) or 0), 3),
                    })
            sheet_four[label] = candidates
        sheets_out.append({
            "sheet": sh["name"],
            "header_row": (best.get("header_row") + 1) if best else None,
            "score": best.get("score") if best else None,
            "all_fields": [
                {"field": f, "column": get_column_letter(c + 1),
                 "header": str(labels.get(c) or "").strip()}
                for f, c in sorted(mapping.items(), key=lambda kv: kv[1])
            ],
            "four_columns": sheet_four,
        })
    return envelope(request, {
        "module": MODULE_ID,
        "file_name": file.filename,
        "detected_company": company_text,
        "sheets": sheets_out,
        "note": ("识别结果仅供核对；四列可手动覆盖后传给 parse 的 column_mapping。"
                 "毛重在 TOTAL.W / N.W 单列箱单中按示例客户口径作逐箱毛重读取。"),
    })


# ---------------------------------------------------------------------------
# V3.5.1 Gate 5 — professional plan lifecycle (append-only, new table only).
# ---------------------------------------------------------------------------
class V351PlanCreateIn(BaseModel):
    case_key: str = Field(min_length=1, max_length=255)
    snapshot: dict = Field(default_factory=dict)
    algorithm: str = "SIMPLE_PACKING_FULL_LOAD"
    solver_version: str = "V3.5.1"
    rule_version: str = "unknown"
    container_version: str = "container_specs.py:_PROFILES"
    operator: str | None = None
    note: str | None = None
    #: FINAL-POLISH F-01: authoritative customer-rule profile hint.  The server
    #: re-loads the profile by this id via load_profile(); client-supplied
    #: profile *content* inside snapshot.rule_snapshot is never trusted.
    #: Optional for wire compatibility with older clients.
    profile_id: str | None = None
    #: V3.6 Gate 1: the cargo master and slot configuration the solve actually
    #: used.  They are written *into* the snapshot (and therefore into the hash)
    #: so later server-side re-validation has authoritative data instead of a
    #: browser-supplied rearrangement.  Optional for backward compatibility.
    packages: list[dict] | None = None
    slots: list[dict] | None = None
    #: V3.7 P0-6: the parse this solve is anchored to.  When supplied the
    #: server re-derives the package digest and refuses to write a plan whose
    #: inputs no longer match what was parsed.
    parse_session_id: str | None = None
    #: DEPRECATED (V3.7 R2): ignored.  Kept for wire compatibility only.
    edited_after_parse: bool = False
    #: ``require`` (default) refuses plan creation with no parse session.
    anchor_policy: str = "require"


class V351PlanDraftIn(BaseModel):
    snapshot: dict = Field(default_factory=dict)
    operator: str | None = None
    note: str | None = None
    algorithm: str | None = None
    #: Gate 1: a draft must state which version it branched from.
    expected_plan_hash: str | None = None


class V351PlanValidateIn(BaseModel):
    #: Kept for wire compatibility; the server recomputes the verdict and
    #: ignores any caller-supplied codes (see the route docstring).
    validation: dict = Field(default_factory=dict)
    operator: str | None = None


class V351PlacementConfirmIn(BaseModel):
    """One manual placement.  The client proposes only a pose, never a snapshot."""

    operation_id: str = Field(min_length=8, max_length=64)
    expected_plan_hash: str = Field(min_length=16, max_length=64)
    cargo_id: str = Field(min_length=1, max_length=120)
    #: Stable identity when the caller has one (Gate 2-0 makes this mandatory).
    physical_package_id: str | None = None
    slot: int = Field(ge=0)
    x: float
    y: float
    z: float
    rotated: bool = False
    operator: str | None = None
    note: str | None = None
    #: 人工装柜专用开关：允许写入「物理安全通过、但客户规则暂时未满足」的
    #: 中间态。逐件放置时 CUSTOMER_MIN_LAYERS_VIOLATED 这类规则必然先违规
    #: （第一件永远凑不出第二层），若一律 422，人工装柜根本无法开始。
    #:
    #: 边界写死在这里，不放宽：
    #:   * HARD / PHYSICAL 码（重叠、越界、悬空、超载）任何情况都拒绝；
    #:   * 置 True 只影响 customer 码，且写入的版本带 status=CONDITIONAL 与
    #:     pending_customer_codes，最终 confirm 仍要求全部通过；
    #:   * 默认 False，自动方案与旧客户端行为一字不变。
    allow_conditional: bool = False


class V351PlanConfirmIn(BaseModel):
    operator: str | None = None
    note: str | None = None


class V351PlacementMoveIn(BaseModel):
    """Move an already-placed cargo to a new pose (same bin or another bin).

    Gate 1R / phase 6: a move is ONE atomic edit — the cargo is never deleted from
    its old position before the new one is judged together with it.
    """

    operation_id: str = Field(min_length=8, max_length=64)
    expected_plan_hash: str = Field(min_length=16, max_length=64)
    cargo_id: str = Field(min_length=1, max_length=120)
    from_slot: int | None = Field(default=None, ge=0)
    to_slot: int = Field(ge=0)
    x: float
    y: float
    z: float
    rotated: bool = False
    operator: str | None = None
    note: str | None = None
    #: 同 V351PlacementConfirmIn.allow_conditional：只对 customer 码生效。
    allow_conditional: bool = False


class V351PlacementPreviewIn(BaseModel):
    """Non-writing pose preview (3D drag).  Never appends a version."""

    cargo_id: str = Field(min_length=1, max_length=120)
    slot: int = Field(ge=0)
    x: float
    y: float
    z: float
    rotated: bool = False
    expected_plan_hash: str | None = None


class V351ContainerSwitchIn(BaseModel):
    """人工装柜：把某个柜位的柜型换掉。

    ``dry_run`` 是默认值：预检只算不写，界面据此先把「换过去会怎样」讲清楚，
    用户确认后再用同一个请求体（``dry_run=false``）落成一个新版本。
    """

    operation_id: str = Field(min_length=8, max_length=64)
    expected_plan_hash: str = Field(min_length=16, max_length=64)
    #: [{"slot": 0, "code": "20GP"}] — 只列要改的柜位，未列出的保持原样。
    slots: list[dict] = Field(min_length=1)
    dry_run: bool = True
    operator: str | None = None
    note: str | None = None
    #: 预检判为不可行时，是否仍然切换（坐标原样保留，由 Validator 如实判失败）。
    #: 默认 False：非法方案不该被悄悄写进去，也不该被悄悄回退成旧柜型。
    allow_infeasible: bool = False


class V351LabValidateIn(BaseModel):
    """三维物理操控实验室：把一份实验布局交给正式 Validator 判业务合法性。

    实验室的物理落地只证明"站得住"，不证明"允许这样装"。这个请求体里只有
    位姿，没有快照、没有版本号：服务端读自己那份 Plan，把目标柜位的 coords
    换成实验布局后跑 `validate_snapshot`，**不写库**。
    """

    slot: int = Field(ge=0)
    #: [{cargo_id, x, y, z, rotated}] — 尺寸与重量一律按货物主数据重算。
    placements: list[dict] = Field(default_factory=list)
    #: 可选乐观锁：只用于把"实验室基于哪一版"标出来，不匹配就提示会话过期。
    expected_plan_hash: str | None = None


class V351LabReportIn(BaseModel):
    """三维物理实验室 → PDF 装箱报告。

    与 ``V351LabValidateIn`` 的区别：那份只送位姿、由服务端读 Plan 重算；
    这份送的是**完整实验快照**，因为报告要记录的是"用户手工装出来的这一柜"，
    包括已被移出柜内、还躺在暂存区或待装池里的货——这些在正式 Plan 里不存在。

    ``images`` 是浏览器 WebGL 实时渲染的 PNG dataURL，可选。缺图时报告照出，
    页面上会明写"缺少实景图"，绝不用后端重绘的矢量图冒充现场画面。
    """

    snapshot: dict
    #: {'iso'|'top'|'front'|'side': 'data:image/png;base64,...'}
    images: dict[str, str] = Field(default_factory=dict)
    name: str | None = None


class V351ManualPlanIn(BaseModel):
    """从空柜开始的人工装柜方案。

    与自动求解的区别不是「少几个字段」，而是根本不调用求解器：货物全部以
    未装状态进入方案，坐标由用户后续一件一件给出。
    """

    case_key: str = Field(min_length=1, max_length=200)
    parse_session_id: str = Field(min_length=1, max_length=64)
    #: [{"code": "20GP"}, {"code": "40GP"}] — 柜型必须在权威柜型表里。
    slots: list[dict] = Field(min_length=1)
    profile_id: str = "generic"
    operator: str | None = None
    note: str | None = None


class V351PlanArchiveIn(BaseModel):
    operator: str | None = None


def _v351_operator(user: Any, supplied: str | None) -> str | None:
    """Prefer the authenticated identity; fall back to an explicitly supplied name.

    Whitespace-only is *not* a signature.  Before this stripped check, ``"  "``
    sailed through as a truthy string and an anonymous correction could be
    recorded as if someone had signed it.
    """
    if user is not None:
        name = getattr(user, "username", None) or getattr(user, "display_name", None)
        if name and str(name).strip():
            return str(name).strip()
    text = (supplied or "").strip()
    return text or None


def _v351_db():
    from app.db.session import get_db
    return next(get_db())


def _record_parse_session(*, buffer: bytes, file_name: str | None,
                          sheet: str | None, packages: list, summary: dict,
                          recognition_mode: str, user: Any,
                          preview: dict | None = None):
    """Persist one parse so a later solve can be checked against it (P0-6).

    Reuses the existing ``CargoParseSession`` table the Excel-import module
    already writes: a parse session is one concept across the product, and
    inventing a second one would make "same file, two answers" possible.

    Returns ``(row, error_message)``.  A storage failure must NOT fail the
    parse itself — the operator's file is still readable — but it must be
    visible, so the caller surfaces ``parse_session_error`` in the summary
    instead of pretending an anchor exists.
    """
    from app.models.entities import CargoParseSession
    from app.services.loading.cargo_adapter import PARSER_VERSION

    # Excel 解析输出的是 parser 对象；手动录入走同一张 CargoParseSession，
    # 但载荷已经是归一化后的 dict。两种来源都必须从这里进入同一 digest，
    # 不能因为来源不同就出现两套"当前货物"口径。
    rows = [
        p.to_dict() if callable(getattr(p, "to_dict", None)) else dict(p)
        for p in packages
    ]
    digits = packages_digest(rows)
    # Keep the full read-only parser preview so the shared parse-review state
    # machine can see the detail rows it needs.  ``packages`` remains the sole
    # digest authority: preview is evidence, never a second cargo source.
    stored_preview = dict(preview or {})
    stored_preview["packages"] = rows
    try:
        db = _v351_db()
    except Exception as exc:  # noqa: BLE001
        return None, f"{exc.__class__.__name__}: {exc}"
    try:
        row = CargoParseSession(
            file_name=file_name or "cargo.xlsx",
            file_sha256=file_digest(buffer),
            parser_version=PARSER_VERSION,
            parse_status="READY",
            review_state="READY",
            # DRAFT, not CONFIRMED: recording what was read is not the operator
            # agreeing to use it.
            status="DRAFT",
            sheet_name=sheet,
            cargo_item_line_count=int(summary.get("cargo_item_line_count") or 0),
            package_group_count=int(summary.get("package_group_count") or 0),
            physical_package_count=int(summary.get("physical_package_count") or 0),
            gross_weight_kg=summary.get("total_weight_kg"),
            mapping_json=json.dumps({
                "recognition_mode": recognition_mode,
                "module": MODULE_ID,
            }, ensure_ascii=False),
            base_preview_json=json.dumps(stored_preview, ensure_ascii=False),
            preview_json=json.dumps(stored_preview, ensure_ascii=False),
            packages_json=json.dumps(rows, ensure_ascii=False),
            package_digest=digits,
            # Before any correction the "current" digest IS the parsed one.  It
            # diverges only when an amendment is recorded, which is what makes
            # "the file said X, we agreed to use Y" readable at a glance.
            current_digest=digits,
            amendment_count=0,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return row, None
    except Exception as exc:  # noqa: BLE001 - never block a readable workbook
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return None, f"{exc.__class__.__name__}: {exc}"
    finally:
        try:
            db.close()
        except Exception:  # noqa: BLE001
            pass


def _load_parse_session(parse_session_id: str):
    """Load a recorded parse, or raise the structured error that explains why."""
    from app.models.entities import CargoParseSession

    db = _v351_db()
    try:
        row = db.get(CargoParseSession, parse_session_id)
    finally:
        db.close()
    if row is None:
        raise HTTPException(status_code=404, detail={
            "code": "PARSE_SESSION_NOT_FOUND",
            "message": "找不到该解析会话：服务端没有这次解析的记录，无法校验货物数据。"
                       "请重新上传箱单后再求解。"})
    return row


def _current_parse_packages(session, db=None) -> list[dict]:
    """The package list a solve must match: latest recorded correction, else the
    parse itself.

    ``db`` may be passed in so the caller's transaction sees its own writes;
    opening a second connection here would read a stale row while the caller
    still holds an uncommitted amendment.
    """
    from sqlalchemy import select
    from app.models.entities import CargoParseAmendment

    own_db = False
    if db is None:
        try:
            db = _v351_db()
            own_db = True
        except Exception:  # noqa: BLE001 - fall back to the parse
            db = None
    if db is not None:
        try:
            latest = db.execute(
                select(CargoParseAmendment)
                .where(CargoParseAmendment.session_id == session.id)
                .order_by(CargoParseAmendment.sequence.desc())
                .limit(1)
            ).scalar_one_or_none()
            if latest is not None:
                try:
                    rows = json.loads(latest.resulting_packages_json or "[]")
                    if isinstance(rows, list) and rows:
                        return rows
                except (ValueError, TypeError):
                    pass
        except Exception:  # noqa: BLE001 - never fail a check on a lookup
            pass
        finally:
            if own_db:
                try:
                    db.close()
                except Exception:  # noqa: BLE001
                    pass
    try:
        rows = json.loads(session.packages_json or "[]")
    except (ValueError, TypeError):
        rows = []
    return rows if isinstance(rows, list) else []


def _verify_solve_anchor(*, parse_session_id: str | None,
                         packages: list[dict],
                         anchor_policy: str = "require") -> dict:
    """Compare the posted packages with the parse the server actually recorded.

    ``anchor_policy`` decides what a session-less request means:

    * ``require`` (default, and what the product UI sends) — refused.  A solve
      that names no parse cannot prove its numbers came from a workbook, so it
      does not get to produce an authoritative plan.
    * ``legacy`` — explicitly declared old-client path.  Allowed, but recorded
      as unanchored so nobody can mistake it for a verified input later.

    A mismatch is never resolvable by a client-side boolean.  It is resolvable
    only by a recorded amendment (``POST …/parse-sessions/{id}/amendments``)
    that names what changed, why, and by whom.
    """
    from app.services.simple_packing.parse_anchor import (
        anchor_from_session,
        diff_packages,
        unanchored_block,
    )

    if anchor_policy not in ("require", "legacy"):
        raise HTTPException(status_code=422, detail={
            "code": "INVALID_ANCHOR_POLICY",
            "message": "anchor_policy 仅支持 require（默认）或 legacy。",
            "anchor_policy": anchor_policy,
        })

    if not parse_session_id:
        if anchor_policy == "legacy":
            return unanchored_block(packages, reason="LEGACY_CLIENT_DECLARED")
        raise HTTPException(status_code=422, detail={
            "code": "PARSE_SESSION_REQUIRED",
            "message": "本次求解没有引用服务端解析会话，无法证明货物数据来自箱单解析。"
                       "请先上传箱单后再求解（请求需带 parse_session_id）。"
                       "旧版客户端必须显式声明 anchor_policy=legacy。",
            "anchor_policy": anchor_policy,
        })

    session = _load_parse_session(parse_session_id)
    if not session.package_digest:
        # A session row written before the anchor existed cannot prove anything.
        # Saying so is the only honest answer; inventing a digest now would make
        # an unverifiable parse look verified.
        raise HTTPException(status_code=409, detail={
            "code": "PARSE_SESSION_NOT_ANCHORABLE",
            "message": "该解析会话早于数据锚点机制，没有可校验的摘要，无法作为求解依据。"
                       "请重新上传箱单以生成可校验的会话。",
            "session_id": session.id,
        })

    expected_digest = session.current_digest or session.package_digest
    recorded = _current_parse_packages(session)
    client_digest = packages_digest(packages)
    if client_digest == expected_digest:
        return anchor_from_session(
            session, verified=True, client_digest=client_digest,
            amendment_count=int(session.amendment_count or 0))

    differences = diff_packages(recorded, packages)
    raise HTTPException(status_code=409, detail={
        "code": "PARSE_DIGEST_MISMATCH",
        "message": "求解用的货物数据与本次解析记录不一致（件数、尺寸、重量、"
                   "堆叠或旋转约束被改动）。如确为人工修正，请先调用"
                   "「记录人工修改」接口登记改动、原因与操作人，登记后摘要会自动更新；"
                   "浏览器不能仅凭 edited_after_parse=true 绕过校验。",
        "session_id": session.id,
        "expected_digest": expected_digest,
        "received_digest": client_digest,
        "differences": differences,
        "amendment_count": int(session.amendment_count or 0),
        "how_to_fix": f"POST /api/v1/loading/simple-packing/v351/parse-sessions/"
                      f"{session.id}/amendments",
    })


class AmendmentIn(BaseModel):
    """One operator correction, with the attribution a correction needs."""

    package_id: str = Field(min_length=1)
    op: str = "update"  # update | add | remove
    changes: dict = Field(default_factory=dict)
    reason: str = Field(min_length=2, max_length=500)
    operator: str | None = None


class ManualParseSessionIn(BaseModel):
    """Create an anchored parse session from manual cargo entry (no Excel)."""

    packages: list[dict] = Field(min_length=1)
    reason: str = Field(min_length=2, max_length=500)
    operator: str | None = None


@simple_packing_router.post(
    "/loading/simple-packing/v351/manual-parse-sessions",
    dependencies=[Depends(quote_auth.optional_write)])
def v351_create_manual_parse_session(payload: ManualParseSessionIn, request: Request,
                                     user: Any = Depends(quote_auth.get_optional_user)):
    """Create a parse-session anchor for cargo typed by the operator.

    There is no workbook, so the file digest is the sha256 of the canonical
    manual entry itself.  The session still lives in ``CargoParseSession`` and
    every later change uses the same amendment ledger as an Excel parse.
    """
    operator = _v351_operator(user, payload.operator)
    if not operator:
        raise HTTPException(status_code=422, detail={
            "code": "MANUAL_CARGO_REQUIRES_OPERATOR",
            "message": "手动录入货物必须署名：请提供 operator 或使用已登录账号。",
        })
    rows: list[dict] = []
    seen: set[str] = set()
    for raw in payload.packages:
        package_id = str(raw.get("package_id") or raw.get("cargo_id") or "").strip()
        if not package_id:
            raise HTTPException(status_code=422, detail={
                "code": "MANUAL_CARGO_ID_REQUIRED",
                "message": "每件手动货物都必须有独立 package_id。",
            })
        if package_id in seen:
            raise HTTPException(status_code=422, detail={
                "code": "MANUAL_CARGO_DUPLICATE_ID",
                "message": f"手动货物 ID 重复：{package_id}",
            })
        seen.add(package_id)
        try:
            row, _ledger = build_manual_package(package_id, raw)
        except AmendmentRejected as exc:
            raise HTTPException(status_code=422, detail={
                "code": exc.code, "message": exc.message, **exc.extra}) from exc
        rows.append(row)
    source = json.dumps({"source": "MANUAL_ENTRY", "reason": payload.reason,
                         "operator": operator, "packages": rows},
                        ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    buffer = source.encode("utf-8")
    summary = {
        "cargo_item_line_count": len(rows),
        "package_group_count": len(rows),
        "physical_package_count": len(rows),
        "total_weight_kg": round(sum(float(r.get("weight_kg") or 0) for r in rows), 3),
    }
    session, error = _record_parse_session(
        buffer=buffer, file_name="MANUAL_ENTRY", sheet=None, packages=rows,
        summary=summary, recognition_mode="MANUAL_ENTRY", user=user,
        preview={"source": "MANUAL_ENTRY", "reason": payload.reason,
                 "operator": operator})
    if session is None:
        raise HTTPException(status_code=500, detail={
            "code": "MANUAL_PARSE_SESSION_FAILED",
            "message": f"手动货物解析会话写入失败：{error}",
        })
    return envelope(request, {
        "parse_session_id": session.id,
        "current_digest": session.current_digest or session.package_digest,
        "amendment_count": 0,
        "file_sha256": session.file_sha256,
        "parser_version": session.parser_version,
        "packages": rows,
        "reason": payload.reason,
        "operator": operator,
    })


@simple_packing_router.post(
    "/loading/simple-packing/v351/parse-sessions/{session_id}/amendments",
    dependencies=[Depends(quote_auth.optional_write)])
def v351_record_amendment(session_id: str, payload: AmendmentIn, request: Request,
                          user: Any = Depends(quote_auth.get_optional_user)):
    """Record an operator correction against a parse, append-only.

    This is the *only* way a solve may use numbers that differ from the parse.
    Everything the browser used to be able to assert (``edited_after_parse``) is
    replaced by a server-side row naming the field, the old value, the new
    value, the reason and the operator.
    """
    from app.models.entities import CargoParseAmendment, CargoParseSession
    from app.services.simple_packing.parse_anchor import (
        AmendmentRejected,
        amendment_block,
        apply_amendment,
        packages_digest,
    )

    operator = _v351_operator(user, payload.operator)
    if not operator:
        raise HTTPException(status_code=422, detail={
            "code": "AMENDMENT_REQUIRES_OPERATOR",
            "message": "记录人工修改必须署名：请提供 operator 或使用已登录账号。",
        })

    # One transaction for the whole write.  ``_load_parse_session`` returns a
    # detached row, and mutating a detached row changes nothing on commit —
    # which silently produced ``amendment_count: 0`` while the ledger row was
    # already written.  Re-loading inside this session keeps both halves of the
    # write atomic.
    db = _v351_db()
    try:
        session = db.get(CargoParseSession, session_id)
        if session is None:
            raise HTTPException(status_code=404, detail={
                "code": "PARSE_SESSION_NOT_FOUND",
                "message": "找不到该解析会话：服务端没有这次解析的记录，无法校验货物数据。"
                           "请重新上传箱单后再求解。"})
        if not session.package_digest:
            raise HTTPException(status_code=409, detail={
                "code": "PARSE_SESSION_NOT_ANCHORABLE",
                "message": "该解析会话没有可校验的摘要，无法登记修改。请重新上传箱单。",
                "session_id": session.id,
            })

        current = _current_parse_packages(session, db)
        try:
            new_packages, ledger = apply_amendment(
                current, package_id=payload.package_id,
                changes=payload.changes, op=payload.op)
        except AmendmentRejected as exc:
            raise HTTPException(status_code=422, detail={
                "code": exc.code, "message": exc.message, **exc.extra}) from exc

        new_digest = packages_digest(new_packages)
        before_digest = session.current_digest or session.package_digest
        if new_digest == before_digest:
            raise HTTPException(status_code=422, detail={
                "code": "AMENDMENT_CHANGES_NOTHING",
                "message": "提交的值与当前值相同，没有产生任何修改。",
            })

        row = CargoParseAmendment(
            session_id=session.id,
            sequence=int(session.amendment_count or 0) + 1,
            package_id=payload.package_id,
            changes_json=json.dumps(ledger, ensure_ascii=False, default=str),
            reason=payload.reason.strip(),
            operator=operator,
            before_digest=before_digest,
            resulting_digest=new_digest,
            resulting_packages_json=json.dumps(new_packages, ensure_ascii=False,
                                               default=str),
        )
        db.add(row)
        session.amendment_count = int(session.amendment_count or 0) + 1
        session.current_digest = new_digest
        db.commit()
        db.refresh(row)
        block = amendment_block(
            session_id=session.id, sequence=row.sequence, amendment_id=row.id,
            ledger=ledger, reason=row.reason, operator=operator,
            resulting_digest=new_digest)
        return envelope(request, {
            "amendment": {**block, "created_at": row.created_at.isoformat()
                          if row.created_at else None},
            "package_id": payload.package_id,
            "op": payload.op,
            "previous_digest": before_digest,
            "current_digest": new_digest,
            "amendment_count": int(session.amendment_count),
            # 前端必须用服务端归一化后的同一份货物主数据继续 solve，
            # 不能自己猜派生字段，否则 digest 会立刻失配。
            "packages": new_packages,
        })
    except HTTPException:
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        raise
    except Exception as exc:  # noqa: BLE001
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        raise HTTPException(status_code=500, detail={
            "code": "AMENDMENT_WRITE_FAILED",
            "message": f"记录人工修改失败：{exc.__class__.__name__}",
        }) from exc
    finally:
        try:
            db.close()
        except Exception:  # noqa: BLE001
            pass


@simple_packing_router.get(
    "/loading/simple-packing/v351/parse-sessions/{session_id}/amendments")
def v351_list_amendments(session_id: str, request: Request):
    """The correction chain of one parse, oldest first."""
    from sqlalchemy import select
    from app.models.entities import CargoParseAmendment

    session = _load_parse_session(session_id)
    db = _v351_db()
    try:
        rows = db.execute(
            select(CargoParseAmendment)
            .where(CargoParseAmendment.session_id == session.id)
            .order_by(CargoParseAmendment.sequence.asc())
        ).scalars().all()
        items = []
        for row in rows:
            try:
                changes = json.loads(row.changes_json or "[]")
            except (ValueError, TypeError):
                changes = []
            items.append({
                "amendment_id": row.id,
                "sequence": row.sequence,
                "package_id": row.package_id,
                "changes": changes,
                "reason": row.reason,
                "operator": row.operator,
                "before_digest": row.before_digest,
                "resulting_digest": row.resulting_digest,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            })
    finally:
        db.close()
    return envelope(request, {
        "session_id": session.id,
        "original_digest": session.package_digest,
        "current_digest": session.current_digest or session.package_digest,
        "amendment_count": int(session.amendment_count or 0),
        "items": items,
    })


def _snapshot_with_cargo(snapshot: dict, packages: list[dict] | None,
                         slots: list[dict] | None) -> dict:
    """Embed the solve's cargo master into the snapshot before hashing.

    Gate 1: without this the server has coordinates but no authoritative
    dimensions/weights/rotation flags, and the only way to re-validate a manual
    placement would be to trust the browser's copy of the cargo list.
    """
    out = dict(snapshot)
    if packages:
        out["cargo_packages"] = [
            {k: v for k, v in row.items() if not str(k).startswith("_")}
            for row in packages if isinstance(row, dict)
        ]
    if slots:
        out["container_slots"] = [s for s in slots if isinstance(s, dict)]
    return out


@simple_packing_router.post("/loading/simple-packing/v351/plans",
                            dependencies=[Depends(quote_auth.optional_write)])
def v351_create_plan(payload: V351PlanCreateIn, request: Request,
                     user: Any = Depends(quote_auth.get_optional_user)):
    from app.services.simple_packing.v351_plan_lifecycle import create_auto, to_dict
    db = _v351_db()
    try:
        anchor = _verify_solve_anchor(
            parse_session_id=payload.parse_session_id,
            packages=[p for p in (payload.packages or []) if isinstance(p, dict)],
            anchor_policy=payload.anchor_policy)
        # V3.7 质量门禁：缺三维的货物在几何上无处可放，早拒绝比让求解器
        # 在深处报 NO_VALID_CARGO 更有用。条件结论不拦，但要写进快照。
        gate = assess_quality(payload.packages or [])
        if gate["verdict"] == VERDICT_BLOCKED:
            raise HTTPException(status_code=422, detail={
                "code": "QUALITY_GATE_BLOCKED",
                "message": gate["summary"],
                "verdict": gate["verdict"],
                "blocking": gate["blocking"],
                "blocking_count": gate["blocking_count"],
            })
        snapshot = _snapshot_with_cargo(payload.snapshot, payload.packages, payload.slots)
        snapshot["solve_anchor"] = anchor
        snapshot["quality_gate"] = gate

        # FINAL-POLISH F-01 — authoritative rule snapshot for AUTO plans.
        # Before this fix the browser only sent a bare ``rule_version`` string;
        # the server stored it as a column but never wrote snapshot.rule_snapshot,
        # so validate_snapshot() silently degraded to an empty profile (no
        # customer HARD rule at all).  The manual-plan path already resolves the
        # profile with load_profile(); do the same here.  Client profile content
        # is treated as an id hint only — never copied into the snapshot.
        from app.services.simple_packing.full_load.profiles import (
            list_profiles, load_profile,
        )

        def _rule_db_rows() -> list[dict]:
            # Same read path as full_load_profiles / full_load_solve; do not
            # invent a second DB access route.
            from app.models.entities import CustomerRuleProfile
            from app.db.session import get_db
            rule_db = next(get_db())
            try:
                return [_full_load_db_profile(r)
                        for r in rule_db.query(CustomerRuleProfile).all()]
            finally:
                rule_db.close()

        client_rule = snapshot.get("rule_snapshot")
        client_rule = client_rule if isinstance(client_rule, dict) else {}
        profile_id = payload.profile_id or client_rule.get("profile_id")
        reverse_lookup = (not profile_id and payload.rule_version not in
                          (None, "", "unknown"))
        db_rows = (_rule_db_rows()
                   if str(profile_id or "").startswith("db:") or reverse_lookup
                   else None)
        if not profile_id and reverse_lookup:
            matches = [p for p in list_profiles(db_rows)
                       if str(p.get("version")) == str(payload.rule_version)]
            if len(matches) == 1:
                profile_id = matches[0]["profile_id"]
        if profile_id:
            try:
                profile_obj = load_profile(str(profile_id), db_rows)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail={
                    "code": "UNKNOWN_PROFILE", "message": str(exc)}) from exc
            authoritative = dict(profile_obj["snapshot"])
            authoritative_version = str(authoritative.get("version") or "unknown")
            if payload.rule_version and str(payload.rule_version) != authoritative_version:
                authoritative["rule_snapshot_version_mismatch"] = {
                    "client_rule_version": str(payload.rule_version),
                    "authoritative_version": authoritative_version,
                    "warning": "客户端 rule_version 与权威档案不一致，已按 load_profile 结果覆盖",
                }
            snapshot["rule_snapshot"] = authoritative
            rule_version = authoritative_version
        else:
            # Historical compatibility: an unresolvable old version is NOT
            # silently represented as "no restrictions".  Keep the old flow
            # alive but mark the snapshot explicitly; validate_snapshot() will
            # surface the marker in its verdict.
            legacy_version = client_rule.get("version") or payload.rule_version or "unknown"
            snapshot["rule_snapshot"] = {
                "profile_id": None,
                "version": str(legacy_version),
                "profile": None,
                "resolution": "UNRESOLVED",
                "warning": "无法从 profile_id / rule_version 反查权威客户规则档案，"
                           "客户 HARD 规则无法证明已执行；旧流程不因此被拒绝，"
                           "但验证结论会显式标记。",
            }
            rule_version = str(legacy_version)

        row = create_auto(db, case_key=payload.case_key, snapshot=snapshot,
                          algorithm=payload.algorithm, solver_version=payload.solver_version,
                          rule_version=rule_version,
                          container_version=payload.container_version,
                          operator=_v351_operator(user, payload.operator), note=payload.note)
        bind_case_owner(db, row.case_key, getattr(user, "username", None))
        return envelope(request, to_dict(row))
    finally:
        db.close()


class V3ConfirmedSessionRunIn(BaseModel):
    """Run the V3 contract-gated chain from one confirmed parse session.

    The browser does not send package numbers here: they are re-read from the
    server's parse session and must match its digest.  This is the production
    entry for the Release Readiness A1 chain, not a second solver.
    """

    parse_session_id: str = Field(min_length=1)
    case_key: str | None = Field(default=None, max_length=255)
    profile_id: str = "generic"
    container_codes: list[str] = Field(default_factory=list)
    slots: list[dict] = Field(default_factory=list)
    rows: list[dict] = Field(default_factory=list)
    options: dict = Field(default_factory=dict)
    detected_company: str | None = None
    profile_confirmed: bool = False
    operator: str | None = None
    note: str | None = None


@simple_packing_router.post(
    "/loading/simple-packing/v3/confirmed-session/run",
    dependencies=[Depends(quote_auth.optional_write)],
)
def v3_run_confirmed_session(payload: V3ConfirmedSessionRunIn, request: Request,
                             user: Any = Depends(quote_auth.get_optional_user)):
    """Confirmed Excel parse -> V3 gate -> production solver -> V351 validate.

    Authority boundary: the solver output is a non-authoritative candidate; the
    AUTO_PLAN and VALIDATED_PLAN rows are written by the existing V351 lifecycle
    endpoints, and the verdict is computed by the existing server-side Validator
    route.  This composition endpoint adds no rule and relaxes no check.
    """
    import uuid

    from app.models.entities import CargoParseSession, CustomerRuleProfile
    from app.services.simple_packing.full_load import solve_full_load
    from app.services.simple_packing.v3_packing_application import (
        build_v351_snapshot,
        confirm_parse_packages,
        normalization_provenance,
        packing_request_for_confirmed_source,
        solve_confirmed_cargo,
    )
    from app.v3_contracts import ConfirmationError

    db = _v351_db()
    try:
        session = db.get(CargoParseSession, payload.parse_session_id)
        if session is None:
            raise HTTPException(status_code=404, detail={
                "code": "PARSE_SESSION_NOT_FOUND",
                "message": "找不到该解析会话，无法执行 V3 正式业务链。",
                "parse_session_id": payload.parse_session_id,
            })
        if str(session.status or "").upper() != "CONFIRMED":
            raise HTTPException(status_code=409, detail={
                "code": "PARSE_SESSION_NOT_CONFIRMED",
                "message": "解析会话尚未确认；V3 正式业务链只接受已确认货物。",
                "parse_session_id": session.id,
                "status": session.status,
            })

        packages = _current_parse_packages(session, db)
        if not packages:
            raise HTTPException(status_code=422, detail={
                "code": "PARSE_SESSION_NO_PACKAGES",
                "message": "该解析会话没有可求解的物理包装。",
                "parse_session_id": session.id,
            })
        anchor = _verify_solve_anchor(
            parse_session_id=session.id, packages=packages, anchor_policy="require")

        try:
            confirmed = confirm_parse_packages(
                packages,
                import_id=session.id,
                source_file=getattr(session, "file_name", None),
                provenance={
                    "file_sha256": getattr(session, "file_sha256", None),
                    "parse_status": getattr(session, "parse_status", None),
                    "review_state": getattr(session, "review_state", None),
                    "package_digest": getattr(session, "package_digest", None),
                },
            )
        except (ConfirmationError, TypeError, ValueError) as exc:
            problems = getattr(exc, "problems", None)
            raise HTTPException(status_code=422, detail={
                "code": "V3_CONFIRMATION_BLOCKED",
                "message": "V3 货物确认门拒绝该解析结果：" + str(exc),
                "problems": problems,
                "parse_session_id": session.id,
            }) from exc

        db_profiles: list[dict] = []
        if str(payload.profile_id).startswith("db:"):
            db_profiles = [_full_load_db_profile(row)
                           for row in db.query(CustomerRuleProfile).all()]

        detected_company = payload.detected_company or getattr(session, "customer_id", None)
        request_view = packing_request_for_confirmed_source(
            confirmed,
            packages,
            profile_id=payload.profile_id,
            container_codes=payload.container_codes,
            detected_company=detected_company,
            profile_confirmed=payload.profile_confirmed,
            options=payload.options,
            db_profiles=db_profiles,
            rows=payload.rows,
            slots=payload.slots,
        )
        solution = solve_confirmed_cargo(
            confirmed, request_view, solve_full_load,
            normalization_evidence=normalization_provenance(packages))
        if solution.solver_stopped:
            raise HTTPException(status_code=422, detail={
                "code": "V3_SOLVER_STOPPED",
                "message": "生产求解器未产出候选方案。",
                "reason": solution.stop_reason,
                "warnings": solution.solver_result.get("warnings") or [],
            })

        snapshot = build_v351_snapshot(
            solution,
            parse_session_id=session.id,
            profile_id=payload.profile_id,
            source_file=getattr(session, "file_name", None),
        )
        snapshot["solve_anchor"] = anchor
        case_key = payload.case_key or f"V3-{session.id}-{uuid.uuid4().hex[:8]}"
        operator = _v351_operator(user, payload.operator)
        auto_payload = V351PlanCreateIn(
            case_key=case_key,
            snapshot=snapshot,
            algorithm="SIMPLE_PACKING_FULL_LOAD + V3_CONFIRMED_SESSION_APPLICATION",
            solver_version="V3.5.1",
            rule_version=str(solution.solver_result.get("rule_version") or "unknown"),
            container_version="container_specs.py:_PROFILES",
            operator=operator,
            note=payload.note,
            profile_id=payload.profile_id,
            packages=packages,
            slots=payload.slots,
            parse_session_id=session.id,
            anchor_policy="require",
        )
        auto_response = v351_create_plan(auto_payload, request, user)
        auto_plan = (auto_response or {}).get("data") or {}
        plan_id = auto_plan.get("id")
        if not plan_id:
            raise HTTPException(status_code=500, detail={
                "code": "V3_PLAN_CREATE_FAILED",
                "message": "V351 生命周期未返回新建方案 id。",
            })

        validation_response = v351_validate(
            plan_id, V351PlanValidateIn(operator=operator), request, user)
        validated = (validation_response or {}).get("data") or {}

        return envelope(request, {
            "parse_session_id": session.id,
            "case_key": case_key,
            "confirmation": snapshot["v3_confirmation"],
            "solver": {
                "result_id": solution.candidate.candidate_id,
                "stopped": solution.solver_stopped,
                "cargo_count": solution.solver_result.get("cargo_count"),
                "elapsed_seconds": solution.solver_result.get("elapsed_seconds"),
                "candidate_is_authoritative_plan": False,
                "candidate_authority": solution.candidate.authority_reference,
                "authority": "V351",
            },
            "auto_plan": {
                "id": auto_plan.get("id"),
                "revision": auto_plan.get("revision"),
                "state": auto_plan.get("state"),
                "plan_hash": auto_plan.get("plan_hash"),
            },
            "validated_plan": {
                "id": validated.get("id"),
                "revision": validated.get("revision"),
                "state": validated.get("state"),
                "plan_hash": validated.get("plan_hash"),
                "validation": validated.get("validation"),
                "delivery_eligible": bool(validated.get("delivery_eligible")),
            },
            "authoritative_plan_id": validated.get("id") or plan_id,
            "authority": "V351",
        })
    finally:
        db.close()


@simple_packing_router.post("/loading/simple-packing/v351/manual-plans",
                            dependencies=[Depends(quote_auth.optional_write)])
def v351_create_manual_plan(payload: V351ManualPlanIn, request: Request,
                            user: Any = Depends(quote_auth.get_optional_user)):
    """创建一个**空柜**人工装柜方案：所有物理包装处于未装状态。

    这里不调用求解器、不生成坐标、不要求先有 AUTO_PLAN。货物主数据仍然
    必须来自服务端记录的解析会话（``parse_session_id``），因此后续每一个
    PLACE / MOVE 都能被服务端用同一份主数据重新算尺寸、重量与支撑 ——
    人工入口降低的是「谁来排」的门槛，不是「谁说了算」。
    """
    from app.services.simple_packing.manual_plan import (
        build_empty_snapshot, manual_case_key, summarize_snapshot,
    )
    from app.services.simple_packing.v351_plan_lifecycle import create_manual, to_dict

    session = _load_parse_session(payload.parse_session_id)
    packages = _current_parse_packages(session)
    if not packages:
        raise HTTPException(status_code=422, detail={
            "code": "PARSE_SESSION_NO_PACKAGES",
            "message": "该解析会话没有货物记录，无法建立人工装柜方案；请重新上传箱单。"})

    # 锚点：人工方案同样必须证明货物数据来自这次解析，而不是浏览器兜里的一份。
    anchor = _verify_solve_anchor(parse_session_id=payload.parse_session_id,
                                  packages=packages, anchor_policy="require")
    # 质量门禁只报不拦：缺尺寸的货留在清单里（用户看得见），但落位时会被
    # CARGO_MISSING_DIMENSION 拒绝，先在 unplaceable 里说清楚。
    gate = assess_quality(packages)

    from app.services.simple_packing.full_load.profiles import load_profile
    try:
        profile_obj = load_profile(payload.profile_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={
            "code": "UNKNOWN_PROFILE", "message": str(exc)}) from exc

    try:
        snapshot = build_empty_snapshot(
            packages=packages, slots=payload.slots,
            rule_snapshot=profile_obj["snapshot"],
            parse_session_id=payload.parse_session_id,
            file_name=getattr(session, "file_name", None),
            anchor=anchor, operator=_v351_operator(user, payload.operator),
            note=payload.note)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={
            "code": "MANUAL_PLAN_INVALID", "message": str(exc)}) from exc
    snapshot["quality_gate"] = gate

    db = _v351_db()
    try:
        row = create_manual(
            db, case_key=manual_case_key(payload.case_key), snapshot=snapshot,
            rule_version=str(profile_obj["snapshot"].get("version") or "unknown"),
            container_version="container_specs.py:_PROFILES",
            operator=_v351_operator(user, payload.operator), note=payload.note)
        bind_case_owner(db, row.case_key, getattr(user, "username", None))
        data = to_dict(row)
        data["manual"] = {
            "mode": "MANUAL",
            "summary": summarize_snapshot(snapshot),
            "quality_gate": gate,
            "unplaceable": snapshot.get("unplaceable") or [],
            "slots": [{"slot": s["slot"], "code": s["code"],
                       "interior": s["interior"]} for s in snapshot["container_slots"]],
        }
        return envelope(request, data)
    finally:
        db.close()


class V351ContainerSlotEditIn(BaseModel):
    """动态增加/删除空柜位；已装货柜位绝不删除，只新增版本不覆盖历史。"""

    operation_id: str = Field(min_length=8, max_length=64)
    expected_plan_hash: str = Field(min_length=16, max_length=64)
    action: str  # add | remove
    code: str | None = None
    slot: int | None = None
    operator: str | None = None
    note: str | None = None


@simple_packing_router.post(
    "/loading/simple-packing/v351/plans/{plan_id}/container-slots",
    dependencies=[Depends(quote_auth.optional_write), Depends(require_plan_owner)])
def v351_edit_container_slots(plan_id: str, payload: V351ContainerSlotEditIn,
                              request: Request,
                              user: Any = Depends(quote_auth.get_optional_user)):
    """Add an empty container or remove the last empty container from a plan.

    The snapshot is copied and appended as a new DRAFT through the same lifecycle
    used by moves.  Removing a container with placements is refused on the server
    even if the browser forgot to check, and re-numbering a middle slot is refused
    because coordinates are addressed by slot.
    """
    from app.models.v351_plan import V351PlanVersion
    from app.services.simple_packing.manual_plan import _validate_slots
    from app.services.simple_packing.v351_plan_lifecycle import retarget, to_dict

    operator = _v351_operator(user, payload.operator)
    if not operator:
        raise HTTPException(status_code=422, detail={
            "code": "CONTAINER_EDIT_REQUIRES_OPERATOR",
            "message": "增删柜位必须署名：请提供 operator 或使用已登录账号。",
        })
    if payload.action not in ("add", "remove"):
        raise HTTPException(status_code=422, detail={
            "code": "INVALID_CONTAINER_ACTION", "message": "柜位操作只支持 add / remove",
        })

    db = _v351_db()
    try:
        parent = db.get(V351PlanVersion, plan_id)
        if parent is None:
            raise HTTPException(status_code=404, detail={
                "code": "PLAN_NOT_FOUND", "message": f"方案 {plan_id} 不存在",
            })
        snapshot = json.loads(json.dumps(to_dict(parent)["snapshot"], ensure_ascii=False))
        slots = [dict(s) for s in (snapshot.get("container_slots") or [])
                 if isinstance(s, dict)]
        bins = [dict(b) for b in (snapshot.get("per_bin") or []) if isinstance(b, dict)]
        existing_slots = [int(s.get("slot", i)) for i, s in enumerate(slots)]

        if payload.action == "add":
            code = str(payload.code or "").strip()
            if not code:
                raise HTTPException(status_code=422, detail={
                    "code": "CONTAINER_CODE_REQUIRED", "message": "新增柜位必须指定柜型",
                })
            try:
                new_slot_row = _validate_slots([{"code": code}])[0]
            except ValueError as exc:
                raise HTTPException(status_code=422, detail={
                    "code": "CONTAINER_CODE_INVALID", "message": str(exc),
                }) from exc
            new_slot = max(existing_slots, default=-1) + 1
            new_slot_row["slot"] = new_slot
            new_slot_row["container_id"] = f"{plan_id}:{new_slot}"
            new_slot_row["container_label"] = f"C{new_slot + 1}"
            slots.append(new_slot_row)
            master_ids = [str(r.get("cargo_id") or r.get("package_id") or "")
                          for r in (snapshot.get("cargo_packages") or [])
                          if isinstance(r, dict)]
            placed_ids = {str(c.get("cargo_id") or "")
                          for b in bins for c in (b.get("coords") or [])
                          if isinstance(c, dict)}
            bins.append({
                "slot": new_slot, "code": code, "coords": [],
                "unplaced": [cid for cid in master_ids if cid and cid not in placed_ids],
                "placed": 0, "count": 0, "volume_m3": 0.0, "mass_kg": 0.0,
                "stack_height_mm": 0.0, "hard_errors": [], "customer_errors": [],
                "blocking_errors": [],
                "container_id": new_slot_row["container_id"],
                "container_label": new_slot_row["container_label"],
            })
            note = payload.note or f"新增空柜位 C{new_slot + 1}（{code}）"
        else:
            if payload.slot is None:
                raise HTTPException(status_code=422, detail={
                    "code": "CONTAINER_SLOT_REQUIRED", "message": "删除柜位必须指定 slot",
                })
            target = int(payload.slot)
            bin_row = next((b for b in bins if int(b.get("slot", -1)) == target), None)
            if bin_row is None:
                raise HTTPException(status_code=404, detail={
                    "code": "CONTAINER_SLOT_NOT_FOUND", "message": f"柜位 {target + 1} 不存在",
                })
            coords = bin_row.get("coords") or []
            if coords:
                raise HTTPException(status_code=422, detail={
                    "code": "CONTAINER_NOT_EMPTY",
                    "message": f"柜位 {target + 1} 已有 {len(coords)} 件货物，不能删除；请先跨柜转移或撤回。",
                    "slot": target, "placed_count": len(coords),
                })
            if target != max(existing_slots, default=-1):
                raise HTTPException(status_code=422, detail={
                    "code": "ONLY_LAST_SLOT_REMOVABLE",
                    "message": "只能删除最后一个空柜位；中间柜位承载坐标编号，不能原地删除后重排。",
                    "slot": target,
                })
            if len(bins) <= 1:
                raise HTTPException(status_code=422, detail={
                    "code": "LAST_CONTAINER_REQUIRED", "message": "至少要保留一个柜位",
                })
            slots = [s for s in slots if int(s.get("slot", -1)) != target]
            bins = [b for b in bins if int(b.get("slot", -1)) != target]
            note = payload.note or f"删除空柜位 C{target + 1}"

        snapshot["container_slots"] = slots
        snapshot["per_bin"] = bins
        snapshot["placed"] = sum(len(b.get("coords") or []) for b in bins)
        if isinstance(snapshot.get("manual_loading"), dict):
            snapshot["manual_loading"]["slot_count"] = len(slots)
            snapshot["manual_loading"]["validated"] = False
        # 柜位变了，旧验证结论不再描述这份快照；这里明确清空，不能继承 PASS。
        row = retarget(
            db, plan_id=parent.id, snapshot=snapshot, validation={},
            operator=operator, note=note,
            operation_id=payload.operation_id,
            expected_hash=payload.expected_plan_hash)
        return envelope(request, to_dict(row))
    finally:
        db.close()


class V351ManualUnplaceIn(BaseModel):
    """把一件已放货物撤回未装池（同一原子写，不需要新的生命周期操作）。"""

    operation_id: str = Field(min_length=8, max_length=64)
    expected_plan_hash: str = Field(min_length=16, max_length=64)
    cargo_id: str = Field(min_length=1, max_length=120)
    operator: str | None = None
    note: str | None = None


@simple_packing_router.post("/loading/simple-packing/v351/plans/{plan_id}/placements/unplace",
                            dependencies=[Depends(quote_auth.optional_write), Depends(require_plan_owner)])
def v351_unplace(plan_id: str, payload: V351ManualUnplaceIn, request: Request,
                 user: Any = Depends(quote_auth.get_optional_user)):
    """撤回一件已落位货物：删除坐标、回到未装池。

    人工装柜里「放错了想重新来」是常态，如果只能靠移动，用户会被迫把一件
    货摆到某个合法位置才能继续。撤回同样是一次原子编辑 + 独立复核 + 追加
    版本，不存在的行不可撤回（409 而不是静默成功）。
    """
    from app.models.v351_plan import V351PlanVersion
    from app.services.simple_packing.plan_authority import locate_cargo, validate_snapshot
    from app.services.simple_packing.v351_plan_lifecycle import (
        ARCHIVED, _get, create_draft, to_dict,
    )
    db = _v351_db()
    try:
        current = _get(db, plan_id)
        if current.state == ARCHIVED:
            raise HTTPException(409, {"code": "PLAN_ARCHIVED",
                                      "message": "已归档版本不可编辑"})
        if payload.expected_plan_hash != current.plan_hash:
            raise HTTPException(409, {
                "code": "PLAN_HASH_STALE",
                "message": "该方案已被其他操作更新，请刷新后重试",
                "current_plan_hash": current.plan_hash})
        replay = (db.query(V351PlanVersion)
                  .filter(V351PlanVersion.operation_id == payload.operation_id,
                          V351PlanVersion.case_key == current.case_key)
                  .order_by(V351PlanVersion.revision.desc()).first())
        if replay is not None:
            if replay.parent_id != current.id:
                raise HTTPException(409, {
                    "code": "OPERATION_ID_CONFLICT",
                    "message": "该 operation_id 已用于其他版本，请生成新的操作号"})
            return envelope(request, to_dict(replay))

        base = json.loads(current.snapshot_json)
        found = locate_cargo(base, payload.cargo_id)
        if found is None:
            raise HTTPException(409, {
                "code": "CARGO_NOT_PLACED",
                "message": f"{payload.cargo_id} 当前不在柜内，无需撤回"})
        import copy as _copy
        edited = _copy.deepcopy(base)
        bin_row = next(b for b in edited["per_bin"]
                       if int(b.get("slot", -1)) == int(found["slot"]))
        bin_row["coords"] = [c for c in (bin_row.get("coords") or [])
                             if str(c.get("cargo_id")) != payload.cargo_id]
        bin_row["placed"] = len(bin_row["coords"])
        # 回到共享未装池：每个柜都看得见它，用户可以放进任何一个柜。
        for b in edited["per_bin"]:
            pool = [str(i) for i in (b.get("unplaced") or [])]
            if payload.cargo_id not in pool:
                pool.append(payload.cargo_id)
            b["unplaced"] = pool
        edited["unplaced"] = [str(i) for i in (edited.get("unplaced") or [])]
        if payload.cargo_id not in edited["unplaced"]:
            edited["unplaced"].append(payload.cargo_id)
        edited["placed"] = sum(len(b.get("coords") or []) for b in edited["per_bin"])

        verdict = validate_snapshot(edited)
        if verdict["hard_error_codes"]:
            raise HTTPException(422, {
                "code": "PLACEMENT_REJECTED",
                "message": "撤回后服务端独立校验未通过，本次未写入任何版本",
                "hard_error_codes": verdict["hard_error_codes"],
                "current_plan_hash": current.plan_hash})
        row = create_draft(db, parent_id=current.id, snapshot=edited,
                           operator=_v351_operator(user, payload.operator),
                           note=payload.note or f"撤回 {payload.cargo_id} 回未装池",
                           operation_id=payload.operation_id, op="UNPLACE")
        data = to_dict(row)
        data["verdict"] = verdict
        data["unplaced_from_slot"] = int(found["slot"])
        return envelope(request, data)
    finally:
        db.close()


class V351SupportSurfacesIn(BaseModel):
    """查询某个柜位当前的「可承托水平面」清单。"""

    slot: int = 0


@simple_packing_router.post(
    "/loading/simple-packing/v351/plans/{plan_id}/support-surfaces",
    dependencies=[Depends(quote_auth.optional_write), Depends(require_plan_owner)])
def v351_support_surfaces(plan_id: str, payload: V351SupportSurfacesIn) -> dict[str, Any]:
    """列出该柜当前真实存在的承托面候选（§3.3 / §6.2）。

    这里刻意不给「推荐位」。用户要的是"我能不能放在这个高度"，所以返回的是
    当前几何下**确实存在**的水平承托面：

      · 柜底（z=0）；
      · 每一件已落位货物的顶面 —— 顶面同高的多件会合并成一个联合面，
        并给出它们投影的**并集**面积（重叠不重复计算）。

    每个候选都带支撑件清单，前端据此提示"这一层由哪几件托着"，
    但能不能放、放上去合不合规，仍然只有确认时的 Validator 说了算。
    """
    from app.services.loading.support_geometry import union_area
    from app.services.simple_packing.v351_plan_lifecycle import _get

    db = _v351_db()
    try:
        row = _get(db, plan_id)
        snapshot = json.loads(row.snapshot_json)
    finally:
        db.close()

    bin_row = next((b for b in (snapshot.get("per_bin") or [])
                    if int(b.get("slot", -1)) == int(payload.slot)), None)
    if bin_row is None:
        raise HTTPException(422, {"code": "SLOT_NOT_IN_PLAN",
                                  "message": f"柜位 {payload.slot} 不在该 Plan 中"})

    interior = (bin_row.get("interior") or {})
    coords = list(bin_row.get("coords") or [])
    L = float(interior.get("length_mm") or 0)
    W = float(interior.get("width_mm") or 0)
    H = float(interior.get("height_mm") or 0)
    door_h = float(interior.get("door_height_mm") or H)

    surfaces: list[dict[str, Any]] = [{
        "z_mm": 0.0, "kind": "FLOOR", "support_ids": [], "cargo_count": 0,
        "area_mm2": round(L * W, 3),
        "note": "柜底，整片可用（被占用的部分由已落位货物决定）",
    }]
    levels: dict[float, list[dict[str, Any]]] = {}
    for c in coords:
        top = round(float(c.get("z") or 0) + float(c.get("height_mm") or 0), 3)
        levels.setdefault(top, []).append(c)
    for top in sorted(levels):
        items = levels[top]
        if top > min(H, door_h) + 1:
            continue
        rects = [(float(c.get("x") or 0), float(c.get("y") or 0),
                  float(c.get("length_mm") or 0), float(c.get("width_mm") or 0))
                 for c in items]
        surfaces.append({
            "z_mm": top,
            "kind": "CARGO_TOP",
            "support_ids": [str(c.get("cargo_id")) for c in items],
            "cargo_count": len(items),
            "area_mm2": round(union_area(rects), 3),
            "note": ("单件顶面" if len(items) == 1
                     else f"{len(items)} 件顶面同高，构成联合承托面"),
        })

    return envelope({
        "slot": int(payload.slot),
        "interior": {"length_mm": L, "width_mm": W,
                     "height_mm": H, "door_height_mm": door_h},
        # 高度上限要同时受柜内净高与柜门净高约束：几何上能塞进柜顶，
        # 不等于能从门推进去。两者取小，是这里唯一"替用户预先约束"的地方。
        "max_height_mm": min(H, door_h),
        "surfaces": surfaces,
    })


class V351Report3DIn(BaseModel):
    """基于**当前 Plan 快照**导出带真实 3D 渲染图的 PDF。"""

    #: 可选：把报告标题/来源文件名带上，纯展示用，不进 hash。
    title: str | None = None
    file_name: str | None = None
    #: 用户自己填的报告名（文件名 + 页眉标题）。留空沿用 ``人工装柜报告 · 案号``。
    report_name: str | None = None
    #: 渲染分辨率。低于 1400 的宽度在 A4 上会发虚，故设下限。
    width: int = Field(default=1900, ge=1400, le=3200)
    height: int = Field(default=1150, ge=800, le=2000)


@simple_packing_router.post(
    "/loading/simple-packing/v351/plans/{plan_id}/report-3d",
    dependencies=[Depends(quote_auth.optional_write), Depends(require_plan_owner)])
def v351_report_3d(plan_id: str, payload: V351Report3DIn, request: Request):
    """导出人工装柜报告：PDF 里是这次方案真实渲出来的三维画面。

    与旧导出的区别就是「图从哪来」：这里调用 ``scene_render``，用无头浏览器 +
    Three.js 把快照画出来，逐张做空白检测，任何一张失败都 422 并指出柜号。
    宁可导出失败，也不产出一份看不见装柜效果的 PDF。
    """
    import tempfile
    from pathlib import Path as _Path

    from app.services.simple_packing.manual_3d_pdf import build_manual_3d_pdf
    from app.services.simple_packing.plan_authority import validate_snapshot
    from app.services.simple_packing.scene_render import (
        SceneRenderError, plan_from_snapshot, render_plan,
    )
    from app.services.simple_packing.v351_plan_lifecycle import _get

    db = _v351_db()
    try:
        row = _get(db, plan_id)
        snapshot = json.loads(row.snapshot_json)
        try:
            verdict = validate_snapshot(snapshot)
        except HTTPException:
            # 校验器对「快照缺货物主数据」等结构问题会直接抛 422；
            # 报告仍然可以出，但必须带上真实原因，不能假装验证通过。
            verdict = {"status": "CONDITIONAL", "hard_error_codes": [],
                       "customer_error_codes": [], "evidence_codes": [],
                       "note": "该快照无法被服务端重新校验（缺货物主数据）",
                       "delivery_eligible": False}
        try:
            plan = plan_from_snapshot(snapshot)
            with tempfile.TemporaryDirectory(prefix="plan3d-") as tmp:
                images = render_plan(plan, out_dir=_Path(tmp),
                                     width=payload.width, height=payload.height)
                content = build_manual_3d_pdf(
                    snapshot=snapshot, images=images, plan_hash=row.plan_hash,
                    state=row.state, verdict=verdict, case_key=row.case_key,
                    operator=row.operator, file_name=payload.file_name,
                    report_name=_clean_report_name(payload.report_name),
                    source_files=[str((snapshot.get("source") or {}).get("file_name") or "—")])
        except SceneRenderError as exc:
            raise HTTPException(status_code=422, detail={
                "code": exc.code,
                "message": str(exc),
                "slot": (exc.slot + 1) if exc.slot is not None else None,
                "view": exc.view,
                "how_to_fix": "3D 图必须来自真实渲染，不能用文字或示意图顶替。"
                              "请检查服务器上 Node.js 与 Chromium 是否可用后重试。",
            }) from exc

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        base = _clean_report_name(payload.report_name)
        if not base:
            base = payload.file_name or f"人工装柜_{row.case_key.split('|')[0]}_{stamp}"
        filename = base if base.lower().endswith(".pdf") else base + ".pdf"
        return Response(
            content=content, media_type="application/pdf",
            headers={
                "Content-Disposition": _attachment(filename),
                "X-Content-Type-Options": "nosniff",
                "X-Module": MODULE_ID,
                "X-Plan-Hash": row.plan_hash,
                "X-Plan-State": row.state,
                "X-3D-Images": str(sum(len(v) for v in images.values())),
                "X-3D-Renderer": "three.js/WebGL headless",
            })
    finally:
        db.close()


@simple_packing_router.post("/loading/simple-packing/v351/plans/{plan_id}/draft",
                            dependencies=[Depends(quote_auth.optional_write), Depends(require_plan_owner)])
def v351_create_draft(plan_id: str, payload: V351PlanDraftIn, request: Request,
                      user: Any = Depends(quote_auth.get_optional_user)):
    """Legacy whole-snapshot branch.

    Kept so older clients keep working, but it is no longer a trusted write:
    the caller must name the base hash, and the resulting snapshot is re-judged
    by the independent Validator before it is stored.  New code should use
    ``/placements/confirm`` and let the server do the arithmetic.
    """
    from app.services.simple_packing.plan_authority import validate_snapshot
    from app.services.simple_packing.v351_plan_lifecycle import _get, create_draft, to_dict
    db = _v351_db()
    try:
        parent = _get(db, plan_id)
        if not payload.expected_plan_hash:
            raise HTTPException(409, {
                "code": "EXPECTED_PLAN_HASH_REQUIRED",
                "message": "写入草稿必须携带基准版本 Hash，避免覆盖他人编辑；"
                           "人工装柜请改用 placements/confirm"})
        if payload.expected_plan_hash != parent.plan_hash:
            raise HTTPException(409, {
                "code": "PLAN_HASH_STALE",
                "message": "该方案已被其他操作更新，请刷新后重试",
                "current_plan_hash": parent.plan_hash})
        # FINAL-POLISH CLOSEOUT F-04 — trust boundary.  This legacy whole-snapshot
        # branch used to validate and store the client's cargo master verbatim;
        # ``validate_snapshot`` only checks self-consistency (coord dims vs the
        # same client-supplied master), so a caller could swap dimensions/weights
        # and still pass.  Overwrite the authoritative master fields from the
        # parent version's stored snapshot before validating/storing.  Only the
        # layout/draft fields (coords/unplaced/placed/...) remain client-controlled.
        # The authoritative /placements/confirm path is untouched.
        import json as _json
        from app.services.simple_packing.v351_plan_lifecycle import _snapshot as _parent_snapshot
        base_snapshot = _parent_snapshot(parent)
        final_snapshot = dict(payload.snapshot)
        for key in ("cargo_packages", "container_slots", "rule_snapshot"):
            if key in base_snapshot:
                final_snapshot[key] = base_snapshot[key]
        verdict = validate_snapshot(final_snapshot)
        if verdict["hard_error_codes"] or verdict["customer_error_codes"]:
            raise HTTPException(422, {
                "code": "PLACEMENT_REJECTED",
                "message": "服务端独立校验未通过，草稿未写入",
                "hard_error_codes": verdict["hard_error_codes"],
                "customer_error_codes": verdict["customer_error_codes"]})
        row = create_draft(db, parent_id=plan_id, snapshot=final_snapshot,
                           operator=_v351_operator(user, payload.operator),
                           note=payload.note, algorithm=payload.algorithm)
        return envelope(request, to_dict(row))
    finally:
        db.close()


@simple_packing_router.post("/loading/simple-packing/v351/plans/{plan_id}/validate",
                            dependencies=[Depends(quote_auth.optional_write), Depends(require_plan_owner)])
def v351_validate(plan_id: str, payload: V351PlanValidateIn, request: Request,
                  user: Any = Depends(quote_auth.get_optional_user)):
    """Run the independent Validator server-side on the stored snapshot.

    The request body may still carry a ``validation`` object (older clients send
    one) but it is ignored: hard/customer codes, evidence state and the delivery
    flag are all recomputed here.  That is the whole point of the endpoint —
    before Gate 1 it stored whatever verdict the browser claimed.
    """
    from app.services.simple_packing.plan_authority import validate_snapshot
    from app.services.simple_packing.v351_plan_lifecycle import _get, to_dict, validate
    db = _v351_db()
    try:
        row = _get(db, plan_id)
        verdict = validate_snapshot(json.loads(row.snapshot_json))
        if payload.validation.get("approved_exception_rule_ids"):
            # Exceptions require Gate 1R's approval workflow; a request body may
            # not whitelist its own violations.
            verdict["approved_exception_rule_ids"] = []
        validated = validate(db, plan_id=plan_id, validation=verdict,
                             operator=_v351_operator(user, payload.operator))
        return envelope(request, to_dict(validated))
    finally:
        db.close()


@simple_packing_router.post(
    "/loading/simple-packing/v351/plans/{plan_id}/container-type",
    dependencies=[Depends(quote_auth.optional_write), Depends(require_plan_owner)])
def v351_switch_container_type(plan_id: str, payload: V351ContainerSwitchIn,
                               request: Request,
                               user: Any = Depends(quote_auth.get_optional_user)):
    """把人工方案里某个柜位的柜型换掉（预检 → 落库两个阶段）。

    为什么需要这个端点
    ------------------
    柜型不是界面标签，而是 ``snapshot.container_slots[].code`` 加一份内部
    尺寸——Validator 读的就是它（``plan_authority._container_for``）。此前只有
    创建时能选柜型，方案一旦建好就没有任何入口能改，用户摆了半天想换柜只能
    整份重做，这就是"柜型切不了"的真实原因。

    行为约定
    --------
    * ``dry_run`` 只算不写：逐件报告新柜型下哪个方向超了多少毫米、超载多少
      公斤、门高是否过得去。
    * 落库时**只换柜体规格**，一个坐标都不动：换柜型不是重新求解，静默挪货
      会让用户看不懂自己的方案为什么变了。
    * 预检判为不可行时默认拒绝写入（422），要写入必须显式
      ``allow_infeasible``——非法方案不能被悄悄存下来，也不能被悄悄回退成
      旧柜型。
    * 写入走 append-only 版本链，旧版本原样保留；返回的新版本带刚刚用新柜型
      重算的 Validator 结论。
    """
    from app.models.v351_plan import V351PlanVersion
    from app.services.simple_packing.container_switch import apply_switch, preview_switch
    from app.services.simple_packing.plan_authority import validate_snapshot
    from app.services.simple_packing.v351_plan_lifecycle import ARCHIVED, _get, retarget, to_dict

    db = _v351_db()
    try:
        current = _get(db, plan_id)
        if current.state == ARCHIVED:
            raise HTTPException(409, {"code": "PLAN_ARCHIVED",
                                      "message": "已归档方案不可切换柜型"})
        if payload.expected_plan_hash != current.plan_hash:
            raise HTTPException(409, {
                "code": "PLAN_HASH_STALE",
                "message": "该方案已被其他操作更新，请刷新后重试",
                "current_plan_hash": current.plan_hash})

        snapshot = json.loads(current.snapshot_json)

        # 什么都没改就别造一个空版本：前端下拉的 onChange 可能被重复触发。
        current_codes = {int(s.get("slot", i)): str(s.get("code") or "")
                         for i, s in enumerate(snapshot.get("container_slots") or [])
                         if isinstance(s, dict)}
        changes_requested = {
            int(raw.get("slot")): str(raw.get("code") or "").strip()
            for raw in payload.slots if isinstance(raw, dict)
            and str(raw.get("code") or "").strip()
            and str(raw.get("slot", "")).lstrip("-").isdigit()
        }
        if changes_requested and all(current_codes.get(k) == v
                                     for k, v in changes_requested.items()):
            raise HTTPException(409, {
                "code": "CONTAINER_SWITCH_NOOP",
                "message": "所选柜型与当前柜型相同，无需切换",
                "slots": current_codes})

        report = preview_switch(snapshot, payload.slots)
        if not report["changes"]:
            raise HTTPException(422, {
                "code": "CONTAINER_SWITCH_INVALID",
                "message": "没有任何柜位可以切换；请检查柜型代码与柜位号",
                "violations": report["violations"]})

        if payload.dry_run:
            return envelope(request, {
                "dry_run": True,
                **report,
                "current_plan_hash": current.plan_hash,
                "message": ("新柜型可用，确认后即可切换" if report["feasible"]
                            else f"新柜型下有 {report['counts']['blocking']} 项越界/超载，"
                                 "切换后方案将判为不可行"),
            })

        if not report["feasible"] and not payload.allow_infeasible:
            raise HTTPException(422, {
                "code": "CONTAINER_SWITCH_INFEASIBLE",
                "message": ("新柜型下已有货物越界或超载，未写入任何版本。"
                            "请先调整货物位置，或显式接受为不可行方案"),
                "violations": report["violations"],
                "counts": report["counts"],
                "current_plan_hash": current.plan_hash})

        replay = (db.query(V351PlanVersion)
                  .filter(V351PlanVersion.operation_id == payload.operation_id,
                          V351PlanVersion.case_key == current.case_key)
                  .order_by(V351PlanVersion.revision.desc()).first())
        if replay is not None:
            if replay.parent_id != current.id:
                raise HTTPException(409, {
                    "code": "OPERATION_ID_CONFLICT",
                    "message": "该 operation_id 已用于其他版本，请生成新的操作号"})
            return envelope(request, to_dict(replay))

        switched = apply_switch(snapshot, payload.slots)
        verdict = validate_snapshot(switched)
        label = "、".join(f"柜{c['slot'] + 1} {c['from']}→{c['to']}"
                          for c in report["changes"])
        note = payload.note or f"切换柜型：{label}"
        if not report["feasible"]:
            note += "｜显式接受不可行预检：" + "；".join(
                v["detail"] for v in report["blocking"][:5])
        row = retarget(db, plan_id=plan_id, snapshot=switched, validation=verdict,
                       operator=_v351_operator(user, payload.operator), note=note,
                       operation_id=payload.operation_id,
                       expected_hash=payload.expected_plan_hash)
        data = to_dict(row)
        data["switch"] = report
        data["verdict"] = verdict
        return envelope(request, data)
    finally:
        db.close()


@simple_packing_router.post(
    "/loading/simple-packing/v351/plans/{plan_id}/lab-validate",
    dependencies=[Depends(quote_auth.optional_write), Depends(require_plan_owner)])
def v351_lab_validate(plan_id: str, payload: V351LabValidateIn, request: Request,
                      user: Any = Depends(quote_auth.get_optional_user)):
    """实验室布局 → 业务结论（dry-run，绝不写库）。

    为什么单独开一个端点而不是复用 `placements/confirm`
    -------------------------------------------------
    `confirm` 是**写**：它追加版本、改正式 Plan。实验室的全部承诺是"退出即
    丢弃"，所以它必须走一条只读路径。但只读不等于放宽：这里调用的就是正式
    方案的 `validate_snapshot`，同一份货物主数据、同一份客户档案、同一套硬
    规则。实验室因此能说清"物理落地了，但客户承重/层数规则不允许"，而不是
    把几何通过冒充业务通过。

    返回三态：``BUSINESS_FEASIBLE`` / ``BUSINESS_INFEASIBLE`` /
    ``BUSINESS_UNKNOWN``。快照不一致或数据不足以判断时只报 UNKNOWN，不猜。
    """
    from app.models.v351_plan import V351PlanVersion
    from app.services.simple_packing.lab_validate import validate_lab_layout
    from app.services.simple_packing.v351_plan_lifecycle import _get

    db = _v351_db()
    try:
        row = _get(db, plan_id)
        snapshot = json.loads(row.snapshot_json)
        current_hash = str(row.plan_hash)
        expected = (payload.expected_plan_hash or "").strip()
        # 版本是否过期有两层：一是调用方拿的 hash 对不上这一行，二是这一行
        # 已经不是该 case 的最新版本（`plan_id` 指向旧版本时 hash 仍然自洽，
        # 只比 hash 会漏掉）。后者才是"方案被柜型切换接续过"的真实形态。
        newer = (db.query(V351PlanVersion)
                 .filter(V351PlanVersion.case_key == row.case_key,
                         V351PlanVersion.revision > row.revision)
                 .order_by(V351PlanVersion.revision.desc()).first())
        stale = bool(newer) or (bool(expected) and expected != current_hash)
        result = validate_lab_layout(snapshot, slot=payload.slot,
                                     placements=payload.placements)
        result["plan_hash"] = current_hash
        result["plan_revision"] = int(row.revision)
        result["plan_id"] = str(row.id)
        result["stale"] = stale
        if newer is not None:
            result["current_plan_id"] = str(newer.id)
            result["current_plan_hash"] = str(newer.plan_hash)
            result["current_revision"] = int(newer.revision)
        if stale:
            result["stale_message"] = (
                "实验会话基于的方案版本已经过期（柜型或布局已被更新，"
                f"当前最新为第 {int(newer.revision) if newer else int(row.revision)} 版），"
                "本结论不适用于当前方案；请退出并重新进入实验室")
        return envelope(request, result)
    finally:
        db.close()


@simple_packing_router.post(
    "/loading/simple-packing/v351/plans/{plan_id}/lab-report.pdf",
    dependencies=[Depends(quote_auth.optional_write), Depends(require_plan_owner)])
def v351_lab_report(plan_id: str, payload: V351LabReportIn, request: Request):
    """实验室会话 → PDF 装箱报告（只读，绝不写库）。

    为什么必须存在
    --------------
    实验室没有持久化，刷新即丢。JSON 快照能抢救数据，但没法给人看——业务
    要的是一份能打印、能归档、能摊在桌上的东西。这个端点把快照 + 浏览器实时
    渲染的 3D 实景图拼成 A3 报告，并在页眉、页脚、封面声明、文件名四处都写
    明 LAB EXPERIMENT，防止它被当成正式方案出运。

    为什么不复用 ``/loading/plans/{id}/export.pdf``
    ------------------------------------------------
    那条路径要求 ``_require_deliverable``（服务端已校验、状态可交付），并且只
    读数据库里的 Canonical Plan。实验室的布局服务端从未见过，硬塞进去等于
    伪造一份方案。所以这里只校验快照结构，不碰 Plan、不写库、不追加版本。
    """
    from app.services.loading.lab_report import LabSnapshotError, build_lab_pdf_report

    # plan_id 只用于确认这一柜确实存在，不参与报告内容：报告描述的是用户手工
    # 装出来的那一柜，而不是数据库里那一版。
    db = _v351_db()
    try:
        from app.services.simple_packing.v351_plan_lifecycle import _get
        _get(db, plan_id)
    finally:
        db.close()

    name = _clean_report_name(payload.name)
    try:
        # 空名字要传空串而不是 "lab-experiment"：报告层会自行回落到快照里的
        # plan_id，否则页眉会印一句毫无信息量的 "lab-experiment"。
        pdf = build_lab_pdf_report(payload.snapshot, payload.images, name=name)
    except LabSnapshotError as error:
        raise HTTPException(status_code=422, detail={
            "code": "LAB_SNAPSHOT_INVALID", "message": str(error)}) from error

    stamp = datetime.now().strftime("%Y%m%d")
    plan = payload.snapshot.get("plan") or {}
    code = str(plan.get("container_code") or "LAB")
    placed = int((payload.snapshot.get("summary") or {}).get("placed_count") or 0)
    # 用户命名优先；没填才回到 ``lab-柜型-件数-日期-装箱报告.pdf`` 这套默认名。
    # 默认名里的柜型/件数/日期不是装饰：同一天导十次时，只有它们能区分版本。
    filename = (f"{name}.pdf" if name
                else f"lab-{code}-{placed}pcs-{stamp}-装箱报告.pdf")
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "X-Content-Type-Options": "nosniff",
            # 与正式报告区分：任何脚本在读字节前就能看出这是实验文件。
            "X-Export-Kind": "lab-experiment",
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
        },
    )


@simple_packing_router.post(
    "/loading/simple-packing/v351/plans/{plan_id}/placements/confirm",
    dependencies=[Depends(quote_auth.optional_write), Depends(require_plan_owner)])
def v351_confirm_placement(plan_id: str, payload: V351PlacementConfirmIn, request: Request,
                           user: Any = Depends(quote_auth.get_optional_user)):
    """Confirm ONE manual placement, computed from the authoritative plan.

    Contract (Gate 1 §5.2):
      * the client sends a pose, not a snapshot;
      * the server reads the stored snapshot, applies the single change itself,
        derives support/tier from geometry and re-runs the independent Validator;
      * a failed validation writes nothing (no partial plan);
      * a stale ``expected_plan_hash`` returns 409;
      * the same ``operation_id`` returns the same version instead of appending.
    """
    from app.models.v351_plan import V351PlanVersion
    from app.services.simple_packing.plan_authority import apply_placement, validate_snapshot
    from app.services.simple_packing.v351_plan_lifecycle import (
        ARCHIVED, _get, create_draft, to_dict,
    )
    db = _v351_db()
    try:
        current = _get(db, plan_id)
        if current.state == ARCHIVED:
            raise HTTPException(409, {"code": "PLAN_ARCHIVED",
                                      "message": "已归档版本不可编辑"})
        if payload.expected_plan_hash != current.plan_hash:
            raise HTTPException(409, {
                "code": "PLAN_HASH_STALE",
                "message": "该方案已被其他操作更新，请刷新后重试",
                "current_plan_hash": current.plan_hash})
        import json as _json
        replay = (db.query(V351PlanVersion)
                  .filter(V351PlanVersion.operation_id == payload.operation_id,
                          V351PlanVersion.case_key == current.case_key)
                  .order_by(V351PlanVersion.revision.desc()).first())
        if replay is not None:
            if replay.parent_id != current.id:
                raise HTTPException(409, {
                    "code": "OPERATION_ID_CONFLICT",
                    "message": "该 operation_id 已用于其他版本，请生成新的操作号"})
            return envelope(request, to_dict(replay))

        base_snapshot = _json.loads(current.snapshot_json)
        edited = apply_placement(base_snapshot, cargo_id=payload.cargo_id, slot=payload.slot,
                                 x=payload.x, y=payload.y, z=payload.z,
                                 rotated=payload.rotated)
        verdict = validate_snapshot(edited["snapshot"])
        # 物理安全是不可协商的：任何情况都零写入。
        # 客户规则在人工逐件放置时允许显式降级为 CONDITIONAL（见
        # allow_conditional 的注释），但降级必须写进本版本的验证结论，
        # 且最终 confirm 仍然要求全部通过。
        pending_customer = list(verdict["customer_error_codes"])
        if verdict["hard_error_codes"] or (pending_customer and not payload.allow_conditional):
            raise HTTPException(422, {
                "code": "PLACEMENT_REJECTED",
                "message": ("服务端独立校验未通过，本次未写入任何版本"
                            if not pending_customer else
                            "该位置违反客户规则；人工装柜可显式接受为条件性放置"
                            "（allow_conditional），但需要最终补齐"),
                "hard_error_codes": verdict["hard_error_codes"],
                "customer_error_codes": pending_customer,
                "coord": edited["coord"],
                "current_plan_hash": current.plan_hash})
        note = payload.note or (
            f"人工落位 {payload.cargo_id} → 柜{payload.slot + 1} "
            f"({payload.x:g},{payload.y:g},{payload.z:g})")
        if pending_customer:
            note += f"｜条件性：客户规则待补齐 {','.join(pending_customer)}"
        row = create_draft(db, parent_id=current.id, snapshot=edited["snapshot"],
                           operator=_v351_operator(user, payload.operator),
                           note=note,
                           operation_id=payload.operation_id,
                           # Gate 1R / N-3: label the operation so the history
                           # list can show PLACE instead of a generic DRAFT.
                           op="PLACE")
        data = to_dict(row)
        data["placement"] = edited["coord"]
        data["verdict"] = verdict
        data["conditional"] = bool(pending_customer)
        data["pending_customer_codes"] = pending_customer
        return envelope(request, data)
    finally:
        db.close()


@simple_packing_router.post(
    "/loading/simple-packing/v351/plans/{plan_id}/placements/preview",
    dependencies=[Depends(quote_auth.optional_write), Depends(require_plan_owner)])
def v351_preview_placement(plan_id: str, payload: V351PlacementPreviewIn, request: Request):
    """Judge ONE candidate pose without writing anything.

    Gate 1R §8.1 layer 2: the 3D workbench needs a real verdict while dragging,
    but every mouse move must not append a version.  This runs the same
    independent Validator a confirm would run and returns the verdict only.
    """
    from app.services.simple_packing.plan_authority import preview_placement
    from app.services.simple_packing.v351_plan_lifecycle import _get
    db = _v351_db()
    try:
        current = _get(db, plan_id)
        if payload.expected_plan_hash and payload.expected_plan_hash != current.plan_hash:
            raise HTTPException(409, {
                "code": "PLAN_HASH_STALE",
                "message": "该方案已被其他操作更新，预览结果已失效",
                "current_plan_hash": current.plan_hash})
        result = preview_placement(json.loads(current.snapshot_json),
                                   cargo_id=payload.cargo_id, slot=payload.slot,
                                   x=payload.x, y=payload.y, z=payload.z,
                                   rotated=payload.rotated)
        return envelope(request, {
            "plan_id": current.id, "plan_hash": current.plan_hash,
            "legal": result["legal"], "coord": result["coord"],
            "verdict": result["verdict"], "written": False,
        })
    finally:
        db.close()


@simple_packing_router.post(
    "/loading/simple-packing/v351/plans/{plan_id}/placements/move",
    dependencies=[Depends(quote_auth.optional_write), Depends(require_plan_owner)])
def v351_move_placement(plan_id: str, payload: V351PlacementMoveIn, request: Request,
                        user: Any = Depends(quote_auth.get_optional_user)):
    """Relocate an already-placed cargo atomically (same bin or cross-bin).

    Contract:
      * one snapshot edit — the cargo is removed from the old bin and inserted
        into the target bin before anything is validated, so a rejected move can
        never leave the cargo in neither bin (or in both);
      * server recomputes dimensions/support/tier from the stored master;
      * ``expected_plan_hash`` guards against overwriting another edit;
      * the same ``operation_id`` replays the same version.
    """
    from app.models.v351_plan import V351PlanVersion
    from app.services.simple_packing.plan_authority import move_cargo, validate_snapshot
    from app.services.simple_packing.v351_plan_lifecycle import (
        ARCHIVED, _get, create_draft, to_dict,
    )
    db = _v351_db()
    try:
        current = _get(db, plan_id)
        if current.state == ARCHIVED:
            raise HTTPException(409, {"code": "PLAN_ARCHIVED",
                                      "message": "已归档版本不可编辑"})
        if payload.expected_plan_hash != current.plan_hash:
            raise HTTPException(409, {
                "code": "PLAN_HASH_STALE",
                "message": "该方案已被其他操作更新，请刷新后重试",
                "current_plan_hash": current.plan_hash})
        replay = (db.query(V351PlanVersion)
                  .filter(V351PlanVersion.operation_id == payload.operation_id,
                          V351PlanVersion.case_key == current.case_key)
                  .order_by(V351PlanVersion.revision.desc()).first())
        if replay is not None:
            if replay.parent_id != current.id:
                raise HTTPException(409, {
                    "code": "OPERATION_ID_CONFLICT",
                    "message": "该 operation_id 已用于其他版本，请生成新的操作号"})
            return envelope(request, to_dict(replay))

        base_snapshot = json.loads(current.snapshot_json)
        moved = move_cargo(base_snapshot, cargo_id=payload.cargo_id,
                           to_slot=payload.to_slot, x=payload.x, y=payload.y, z=payload.z,
                           rotated=payload.rotated, from_slot=payload.from_slot)
        verdict = validate_snapshot(moved["snapshot"])
        pending_customer = list(verdict["customer_error_codes"])
        if verdict["hard_error_codes"] or (pending_customer and not payload.allow_conditional):
            raise HTTPException(422, {
                "code": "PLACEMENT_REJECTED",
                "message": "移动后服务端独立校验未通过，本次未写入任何版本",
                "hard_error_codes": verdict["hard_error_codes"],
                "customer_error_codes": pending_customer,
                "coord": moved["coord"],
                "current_plan_hash": current.plan_hash})
        note = payload.note or (
            f"移动 {payload.cargo_id} 柜{moved['from_slot'] + 1} → "
            f"柜{moved['to_slot'] + 1} "
            f"({payload.x:g},{payload.y:g},{payload.z:g})")
        if pending_customer:
            note += f"｜条件性：客户规则待补齐 {','.join(pending_customer)}"
        row = create_draft(db, parent_id=current.id, snapshot=moved["snapshot"],
                           operator=_v351_operator(user, payload.operator),
                           note=note,
                           operation_id=payload.operation_id, op="MOVE")
        data = to_dict(row)
        data["placement"] = moved["coord"]
        data["from_slot"] = moved["from_slot"]
        data["to_slot"] = moved["to_slot"]
        data["verdict"] = verdict
        data["conditional"] = bool(pending_customer)
        data["pending_customer_codes"] = pending_customer
        return envelope(request, data)
    finally:
        db.close()


@simple_packing_router.post("/loading/simple-packing/v351/plans/{plan_id}/confirm",
                            dependencies=[Depends(quote_auth.optional_write), Depends(require_plan_owner)])
def v351_confirm(plan_id: str, payload: V351PlanConfirmIn, request: Request,
                 user: Any = Depends(quote_auth.get_optional_user)):
    """Human confirmation of a VALIDATED plan, re-judged at confirm time.

    Gate 1: the validated verdict may be minutes old and the snapshot is the
    only thing that matters, so the Validator is run again here.  A plan whose
    evidence/validity changed in between is refused instead of being promoted.
    """
    from app.services.simple_packing.plan_authority import validate_snapshot
    from app.services.simple_packing.v351_plan_lifecycle import _get, confirm, to_dict
    db = _v351_db()
    try:
        current = _get(db, plan_id)
        if current.state == "VALIDATED_PLAN":
            verdict = validate_snapshot(json.loads(current.snapshot_json))
            if verdict["hard_error_codes"] or verdict["customer_error_codes"]:
                raise HTTPException(409, {
                    "code": "CONFIRM_REVALIDATION_FAILED",
                    "message": "确认前服务端复验未通过，方案未被提升",
                    "hard_error_codes": verdict["hard_error_codes"],
                    "customer_error_codes": verdict["customer_error_codes"]})
        else:
            verdict = None
        row = confirm(db, plan_id=plan_id, operator=_v351_operator(user, payload.operator),
                      note=payload.note, validation=verdict)
        return envelope(request, to_dict(row))
    finally:
        db.close()


@simple_packing_router.post("/loading/simple-packing/v351/plans/{plan_id}/archive",
                            dependencies=[Depends(quote_auth.optional_write), Depends(require_plan_owner)])
def v351_archive(plan_id: str, payload: V351PlanArchiveIn, request: Request,
                 user: Any = Depends(quote_auth.get_optional_user)):
    from app.services.simple_packing.v351_plan_lifecycle import archive, to_dict
    db = _v351_db()
    try:
        row = archive(db, plan_id=plan_id, operator=_v351_operator(user, payload.operator))
        return envelope(request, to_dict(row))
    finally:
        db.close()


@simple_packing_router.post("/loading/simple-packing/v351/plans/{plan_id}/undo",
                            dependencies=[Depends(quote_auth.optional_write), Depends(require_plan_owner)])
def v351_undo(plan_id: str, payload: V351PlanArchiveIn, request: Request,
              user: Any = Depends(quote_auth.get_optional_user)):
    from app.services.simple_packing.v351_plan_lifecycle import undo, to_dict
    db = _v351_db()
    try:
        row = undo(db, plan_id=plan_id, operator=_v351_operator(user, payload.operator))
        return envelope(request, to_dict(row))
    finally:
        db.close()


@simple_packing_router.post("/loading/simple-packing/v351/plans/{plan_id}/redo",
                            dependencies=[Depends(quote_auth.optional_write), Depends(require_plan_owner)])
def v351_redo(plan_id: str, payload: V351PlanArchiveIn, request: Request,
              user: Any = Depends(quote_auth.get_optional_user)):
    from app.services.simple_packing.v351_plan_lifecycle import redo, to_dict
    db = _v351_db()
    try:
        row = redo(db, plan_id=plan_id, operator=_v351_operator(user, payload.operator))
        return envelope(request, to_dict(row))
    finally:
        db.close()


@simple_packing_router.post("/loading/simple-packing/v351/plans/{plan_id}/restore",
                            dependencies=[Depends(quote_auth.optional_write), Depends(require_plan_owner)])
def v351_restore(plan_id: str, payload: V351PlanArchiveIn, request: Request,
                 user: Any = Depends(quote_auth.get_optional_user)):
    from app.services.simple_packing.v351_plan_lifecycle import restore, to_dict
    db = _v351_db()
    try:
        row = restore(db, plan_id=plan_id, operator=_v351_operator(user, payload.operator))
        return envelope(request, to_dict(row))
    finally:
        db.close()


@simple_packing_router.get("/loading/simple-packing/v351/plans/{plan_id}",
                           dependencies=[Depends(require_plan_owner)])
def v351_get_plan(plan_id: str, request: Request):
    from app.services.simple_packing.v351_plan_lifecycle import _get, to_dict
    db = _v351_db()
    try:
        return envelope(request, to_dict(_get(db, plan_id)))
    finally:
        db.close()


@simple_packing_router.get("/loading/simple-packing/v351/history",
                           dependencies=[Depends(require_case_owner)])
def v351_history(case_key: str, request: Request):
    from app.services.simple_packing.v351_plan_lifecycle import history
    db = _v351_db()
    try:
        return envelope(request, history(db, case_key=case_key))
    finally:
        db.close()


class V351ReportIn(BaseModel):
    """V3.5.1 Gate 6：两版报告共用同一冻结快照，导出端点不重新求解。"""
    frozen: dict = Field(default_factory=dict)
    file_name: str | None = None
    #: 用户自己填的报告名：进了它就用它当文件名前段，并印在「任务基础信息」里。
    report_name: str | None = None
    # 三维实景：`{"0": {"iso": "data:image/jpeg;base64,...", ...}, ...}`。
    # 省略 = 老调用方，报告同样有这一节，但只印"本次没取到图"的说明（章节号固定，
    # 不能因为没图就跳号）；传空字典 = 明确没截到；非空 = 有图的柜位各出一页。
    scenes: dict[str, dict[str, str]] | None = None


def _scene_capture_meta(scenes: dict | None, plan_hash: str) -> dict:
    """Bind the scene captures to the plan hash and record trustworthiness.

    Browser/client uploads cannot be cryptographically proven to match the
    frozen Plan snapshot, so they are explicitly marked UNVERIFIED_SOURCE and
    never treated as trusted formal material.
    """
    if not isinstance(scenes, dict) or not scenes:
        return {"source": "NONE", "source_verified": False, "marker": "NO_SCENES",
                "plan_hash": str(plan_hash or ""), "bins": []}
    return {
        "source": "CLIENT_UPLOAD", "source_verified": False,
        "marker": "UNVERIFIED_SOURCE", "plan_hash": str(plan_hash or ""),
        "bins": sorted(str(k) for k in scenes.keys()), "captured_at": None,
        "note": "客户端上传截图，无法证明与正式 Plan 快照一一对应，仅供参考",
    }


def _v351_pdf_response(frozen: dict, version: str, file_name: str | None,
                       scenes: dict[str, dict[str, str]] | None = None,
                       report_name: str | None = None) -> Response:
    import hashlib as _hashlib
    from uuid import uuid4

    from sqlalchemy import func
    from sqlalchemy.exc import IntegrityError, SQLAlchemyError

    from app.models.v351_plan import V351PlanVersion, V351ReportExport
    from app.services.simple_packing.v351_engineering_pdf import (
        TEMPLATE_VERSION, build_client_pdf, build_internal_pdf, freeze_snapshot, inspect_pdf,
    )
    from app.services.simple_packing.v351_plan_lifecycle import _fail, to_dict

    def _digest(value) -> str:
        return _hashlib.sha256(
            json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
        ).hexdigest()

    # Gate 6 red line: reports are generated from a CONFIRMED stored plan, never
    # from an arbitrary screen snapshot.  The caller may not invent the hash or
    # alter the coordinates after confirmation.
    plan_id = str(frozen.get("plan_id") or "")
    # Never let the request body choose a DB session: a caller-supplied `_db`
    # was only ever a test shortcut and could point the export at another
    # database.  The session always comes from the application's own get_db
    # dependency (which tests isolate via configure_engine).
    db = _v351_db()
    try:
        row = db.query(V351PlanVersion).filter(V351PlanVersion.id == plan_id).first()
        if row is None:
            _fail(404, "PLAN_NOT_FOUND", f"方案 {plan_id} 不存在", plan_id=plan_id)
        if row.state != "CONFIRMED_PLAN":
            _fail(422, "REPORT_REQUIRES_CONFIRMED_PLAN",
                  "报告只能由已确认的正式方案生成",
                  current_state=row.state, required_state="CONFIRMED_PLAN")
        authoritative = to_dict(row)
        if str(frozen.get("plan_hash") or "") != authoritative["plan_hash"]:
            _fail(422, "FROZEN_PLAN_HASH_MISMATCH",
                  "冻结快照的 Hash 与服务端正式方案不一致，报告已拒绝生成",
                  expected_plan_hash=authoritative["plan_hash"],
                  supplied_plan_hash=str(frozen.get("plan_hash") or ""))
        supplied = frozen.get("plan_snapshot")
        if supplied is not None and json.dumps(supplied, sort_keys=True, ensure_ascii=False, default=str) != \
                json.dumps(authoritative["snapshot"], sort_keys=True, ensure_ascii=False, default=str):
            _fail(422, "FROZEN_PLAN_SNAPSHOT_MISMATCH",
                  "冻结快照内容与服务端正式方案不一致，报告已拒绝生成")
        plan_hash = str(authoritative["plan_hash"])
        plan_revision = int(authoritative.get("revision") or 0)
        scene_meta = _scene_capture_meta(scenes, plan_hash)
        frozen = freeze_snapshot(
            authoritative["snapshot"], authoritative.get("validation"),
            plan_id=authoritative["id"], rule_version=str(row.rule_version or "unknown"),
            container_version=str(row.container_version or "container_specs.py:_PROFILES"),
            plan_hash=plan_hash, plan_revision=plan_revision,
            scene_capture=scene_meta, template_version=TEMPLATE_VERSION,
        )
        snapshot_hash = _digest(frozen.get("plan_snapshot") or {})
        validator_hash = _digest(frozen.get("validation") or {})
    finally:
        db.close()

    named = _clean_report_name(report_name)
    tag = "客户展示版" if version == "client" else "内部工程版"
    stamp = datetime.now().strftime("%Y%m%d")
    base = named or re.sub(r"[^\w\u4e00-\u9fff\-]", "_", file_name or "示例贸易_装柜工程报告")[:90]
    filename = f"{base}_{tag}_{stamp}.pdf"

    # Version allocation + append-only record inside one transaction with a
    # unique (plan_id, plan_hash, report_kind, report_version) constraint.
    # A concurrent writer that grabs the same version triggers IntegrityError,
    # and the whole build+insert is retried with the next free version.
    pdf = b""
    rid = ""
    next_v = 0
    ts = ""
    prev_count = 0
    plan_changed = False
    check: dict = {}
    last_exc: Exception | None = None
    for _attempt in range(6):
        db2 = _v351_db()
        try:
            rid = str(uuid4())
            prev_count = int(db2.query(func.count(V351ReportExport.report_id)).filter(
                V351ReportExport.plan_id == plan_id,
                V351ReportExport.report_kind == version,
            ).scalar() or 0)
            plan_changed = db2.query(V351ReportExport.report_id).filter(
                V351ReportExport.plan_id == plan_id,
                V351ReportExport.report_kind == version,
                V351ReportExport.plan_hash != plan_hash,
            ).first() is not None
            max_v = db2.query(func.max(V351ReportExport.report_version)).filter(
                V351ReportExport.plan_id == plan_id,
                V351ReportExport.plan_hash == plan_hash,
                V351ReportExport.report_kind == version,
            ).scalar()
            next_v = int(max_v or 0) + 1
            ts = datetime.now().isoformat(timespec="seconds")
            meta = {
                "report_id": rid, "report_version": next_v,
                "export_timestamp": ts,
                "template_version": str(frozen.get("template_version") or TEMPLATE_VERSION),
            }
            pdf = (build_client_pdf(frozen, scenes, report_name=named, report_meta=meta)
                   if version == "client"
                   else build_internal_pdf(frozen, scenes, report_name=named, report_meta=meta))
            check = inspect_pdf(pdf)
            if check["has_replacement_glyph"]:
                _fail(500, "PDF_FONT_GLYPH_MISSING",
                      "报告 PDF 存在缺字形（可能显示为方框），已阻止导出", detail=check)
            db2.add(V351ReportExport(
                report_id=rid, plan_id=plan_id, plan_hash=plan_hash,
                plan_revision=plan_revision, report_version=next_v, report_kind=version,
                source_snapshot_hash=snapshot_hash,
                validator_result_hash=validator_hash,
                report_payload_digest=_hashlib.sha256(pdf).hexdigest(),
                export_timestamp=datetime.now(), template_version=meta["template_version"],
                report_name=named, file_name=filename,
                scene_capture_json=json.dumps(scene_meta, ensure_ascii=False),
            ))
            db2.commit()
            last_exc = None
            break
        except HTTPException:
            db2.rollback()
            raise
        except IntegrityError as exc:
            db2.rollback()
            last_exc = exc
            continue
        except SQLAlchemyError as exc:
            db2.rollback()
            last_exc = exc
            continue
        finally:
            db2.close()
    else:
        _fail(409, "REPORT_VERSION_CONFLICT",
              "报告版本分配发生并发冲突，未生成重复版本，请重试", detail=str(last_exc or ""))

    return Response(
        content=pdf, media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
                 "X-Report-Kind": version,
                 "X-Report-Id": rid,
                 "X-Report-Version": str(next_v),
                 "X-Report-Version-Count": str(prev_count + 1),
                 "X-Report-Template-Version": str(frozen.get("template_version") or TEMPLATE_VERSION),
                 "X-Report-Export-Timestamp": ts,
                 "X-Report-Plan-Changed": "true" if plan_changed else "false",
                 "X-Plan-Hash": plan_hash},
    )


class WorkstationPdfIn(BaseModel):
    """智能装箱工作站动态报告：只传方案身份，不传任何可改的快照/坐标。"""

    plan_id: str = Field(min_length=1, max_length=64)
    file_name: str | None = None
    report_name: str | None = None
    version: str = "client"  # client | internal
    allow_preview: bool = False
    scenes: dict[str, dict[str, str]] | None = None


@simple_packing_router.post(
    "/loading/simple-packing/workstation/export-pdf",
    dependencies=[Depends(quote_auth.optional_write)])
def workstation_export_pdf(payload: WorkstationPdfIn, request: Request):
    """按最终方案快照导出动态多柜报告。

    正式报告只从服务端 CONFIRMED_PLAN 快照生成；未确认方案必须显式
    ``allow_preview=True``，报告每一页都会打上 PREVIEW 标记。前端不能
    提交快照、Validator 结果或 plan_hash，也就不能把预览洗成正式报告。
    """
    from uuid import uuid4

    from app.models.v351_plan import V351PlanVersion
    from app.services.simple_packing.v351_engineering_pdf import (
        TEMPLATE_VERSION, build_client_pdf, build_internal_pdf, freeze_snapshot, inspect_pdf,
    )
    from app.services.simple_packing.v351_plan_lifecycle import to_dict

    if payload.version not in ("client", "internal"):
        raise HTTPException(status_code=422, detail={
            "code": "INVALID_REPORT_VERSION",
            "message": "报告版本只支持 client 或 internal",
        })
    db = _v351_db()
    try:
        row = db.get(V351PlanVersion, payload.plan_id)
        if row is None:
            raise HTTPException(status_code=404, detail={
                "code": "PLAN_NOT_FOUND", "message": f"方案 {payload.plan_id} 不存在",
            })
        authoritative = to_dict(row)
        rule_version = str(row.rule_version or "unknown")
        container_version = str(row.container_version or "container_specs.py:_PROFILES")
    finally:
        db.close()

    plan_hash = str(authoritative.get("plan_hash") or "")
    snapshot = authoritative.get("snapshot") or {}
    validation = authoritative.get("validation") or {}
    state = str(authoritative.get("state") or "")
    preview = state != "CONFIRMED_PLAN"
    if preview and not payload.allow_preview:
        raise HTTPException(status_code=422, detail={
            "code": "REPORT_REQUIRES_CONFIRMED_PLAN_OR_PREVIEW",
            "message": "方案尚未确认。要导出预览报告必须显式声明 allow_preview，报告会标注预览状态。",
            "current_state": state,
        })

    named = _clean_report_name(payload.report_name)
    scene_meta = _scene_capture_meta(payload.scenes, plan_hash)
    if not preview:
        # 正式导出走既有 append-only 报告账本：hash/snapshot 在服务端二次核对。
        frozen_for_audit = {
            "plan_id": authoritative.get("id"),
            "plan_hash": plan_hash,
            "plan_snapshot": snapshot,
        }
        return _v351_pdf_response(
            frozen_for_audit, payload.version, payload.file_name, payload.scenes, named)

    frozen = freeze_snapshot(
        snapshot, validation,
        plan_id=authoritative.get("id") or "",
        rule_version=rule_version,
        container_version=container_version,
        plan_hash=plan_hash,
        plan_revision=int(authoritative.get("revision") or 0),
        scene_capture=scene_meta,
        template_version=TEMPLATE_VERSION,
    )
    meta = {
        "report_id": str(uuid4()), "report_version": 0,
        "export_timestamp": datetime.now().isoformat(timespec="seconds"),
        "preview": True, "plan_state": state,
    }
    pdf = (build_client_pdf(frozen, payload.scenes, report_name=named, report_meta=meta)
           if payload.version == "client"
           else build_internal_pdf(frozen, payload.scenes, report_name=named, report_meta=meta))
    check = inspect_pdf(pdf)
    if check["has_replacement_glyph"]:
        raise HTTPException(status_code=500, detail={
            "code": "PDF_FONT_GLYPH_MISSING",
            "message": "报告 PDF 存在缺字形（可能显示为方框），已阻止导出", "detail": check,
        })
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base = named or re.sub(r"[^\w\u4e00-\u9fff\-]", "_", payload.file_name or "装箱方案")[:90]
    filename = f"PREVIEW_{base}_{stamp}.pdf"
    status = "PREVIEW" if preview else "OFFICIAL"
    return Response(
        content=pdf, media_type="application/pdf",
        headers={
            "Content-Disposition": _attachment(filename),
            "X-Content-Type-Options": "nosniff",
            "X-Module": MODULE_ID,
            "X-Report-Kind": payload.version,
            "X-Report-State": status,
            "X-Plan-Id": str(authoritative.get("id") or ""),
            "X-Plan-State": state,
            "X-Plan-Hash": plan_hash,
            "X-Plan-Revision": str(authoritative.get("revision") or 0),
            "X-Validator-Status": "PREVIEW_UNCONFIRMED" if preview else "SEE_REPORT",
        },
    )


@simple_packing_router.post("/loading/simple-packing/v351/report/client")
def v351_report_client(payload: V351ReportIn, request: Request):
    return _v351_pdf_response(payload.frozen, "client", payload.file_name, payload.scenes,
                              payload.report_name)


@simple_packing_router.post("/loading/simple-packing/v351/report/internal")
def v351_report_internal(payload: V351ReportIn, request: Request):
    return _v351_pdf_response(payload.frozen, "internal", payload.file_name, payload.scenes,
                              payload.report_name)


# ---------------------------------------------------------------------------
# V4 Phase D7 — Lab Draft persistence (working copy, never a formal plan)
# ---------------------------------------------------------------------------
class LabDraftSaveIn(BaseModel):
    plan_id: str = Field(min_length=1, max_length=36)
    plan_hash: str | None = None
    plan_revision: int | None = None
    snapshot: dict = Field(default_factory=dict)
    label: str | None = Field(default=None, max_length=255)


@simple_packing_router.post("/loading/simple-packing/v351/lab-drafts")
def v351_lab_draft_save(payload: LabDraftSaveIn, request: Request):
    """Save a 3D lab working copy.  Never touches the formal Plan."""
    from app.models.entities import LabDraft
    from app.services.simple_packing.lab_draft import compare_plan_identity
    db = _v351_db()
    try:
        # Capture the live plan identity at save time so restore can detect a
        # later change.  Missing plan is allowed (draft may be saved offline),
        # but the draft is then marked UNKNOWN, never CLEAN.
        live = None
        try:
            from app.services.simple_packing.v351_plan_lifecycle import _get, to_dict as _plan_to_dict
            _obj = _get(db, payload.plan_id)
            live = _plan_to_dict(_obj) if _obj is not None else None
        except Exception:
            live = None
        identity = compare_plan_identity(
            {"plan_id": payload.plan_id, "plan_hash": payload.plan_hash,
             "plan_revision": payload.plan_revision}, live)
        row = LabDraft(
            plan_id=payload.plan_id,
            plan_hash=payload.plan_hash,
            plan_revision=payload.plan_revision,
            snapshot_json=json.dumps(payload.snapshot, ensure_ascii=False),
            label=payload.label,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return envelope(request, {
            "id": row.id, "plan_id": row.plan_id, "label": row.label,
            "plan_hash": row.plan_hash, "plan_revision": row.plan_revision,
            "identity_at_save": identity,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        })
    finally:
        db.close()


@simple_packing_router.get("/loading/simple-packing/v351/lab-drafts")
def v351_lab_draft_list(plan_id: str, request: Request):
    from app.models.entities import LabDraft
    db = _v351_db()
    try:
        rows = (db.query(LabDraft).filter(LabDraft.plan_id == plan_id)
                .order_by(LabDraft.updated_at.desc()).all())
        return envelope(request, {"plan_id": plan_id, "drafts": [{
            "id": r.id, "plan_id": r.plan_id, "label": r.label,
            "plan_hash": r.plan_hash, "plan_revision": r.plan_revision,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "updated_at": r.updated_at.isoformat() if r.updated_at else None,
        } for r in rows]})
    finally:
        db.close()


@simple_packing_router.get("/loading/simple-packing/v351/lab-drafts/{draft_id}")
def v351_lab_draft_restore(draft_id: str, request: Request):
    """Restore a lab draft with mandatory plan-identity conflict detection.

    A CONFLICT/UNKNOWN verdict is returned to the caller; the draft is never
    auto-applied onto a changed plan.
    """
    from app.models.entities import LabDraft
    from app.services.simple_packing.lab_draft import compare_plan_identity
    db = _v351_db()
    try:
        row = db.query(LabDraft).filter(LabDraft.id == draft_id).first()
        if row is None:
            raise HTTPException(404, {"code": "LAB_DRAFT_NOT_FOUND",
                                      "message": "实验室草稿不存在"})
        live = None
        try:
            from app.services.simple_packing.v351_plan_lifecycle import _get, to_dict as _plan_to_dict
            obj = _get(db, row.plan_id)
            live = _plan_to_dict(obj) if obj is not None else None
        except Exception:
            live = None
        identity = compare_plan_identity(
            {"plan_id": row.plan_id, "plan_hash": row.plan_hash,
             "plan_revision": row.plan_revision}, live)
        snapshot = json.loads(row.snapshot_json) if row.snapshot_json else {}
        return envelope(request, {
            "id": row.id, "plan_id": row.plan_id, "label": row.label,
            "identity": identity,
            # Only expose the snapshot when the version check is clean.
            "snapshot": snapshot if identity["status"] == "CLEAN" else None,
            "restore_allowed": identity["status"] == "CLEAN",
        })
    finally:
        db.close()


@simple_packing_router.delete("/loading/simple-packing/v351/lab-drafts/{draft_id}")
def v351_lab_draft_delete(draft_id: str, request: Request):
    from app.models.entities import LabDraft
    db = _v351_db()
    try:
        row = db.query(LabDraft).filter(LabDraft.id == draft_id).first()
        if row is None:
            raise HTTPException(404, {"code": "LAB_DRAFT_NOT_FOUND",
                                      "message": "实验室草稿不存在"})
        db.delete(row)
        db.commit()
        return envelope(request, {"deleted": draft_id})
    finally:
        db.close()
