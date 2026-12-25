"""Excel cargo-list import API and reusable mapping profiles."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import desc
from sqlalchemy.orm import Session

from app.api.common import envelope
from app.db.session import get_db
from app.models.entities import (
    CargoExcelTemplate, CargoParseSession, CustomerRuleProfile, FileRecord, uid,
)
from app.services.loading import cargo_adapter, template_match
from app.services.loading.container_slots import normalise_slots, resolve_slots
from app.services.loading.container_specs import get_profile
from app.services.loading.manifest import CargoPackage
from app.services.loading.plan_service import build_plan

from app.services import auth as quote_auth
excel_router = APIRouter(dependencies=[Depends(quote_auth.module_guard("excel"))])

#: Box type used only when neither a customer profile nor an explicit type is
#: given.  It is never a stand-in for "the caller said nothing" once a profile
#: is selected: the profile's own container plan must win.
DEFAULT_CONTAINER_CODE = "40GP"
#: A single order will not legitimately exceed this; a larger value is a client
#: bug, and silently accepting it would multiply the solve cost.
MAX_CONTAINER_COUNT = 20


def _parse_slots(raw: str | None) -> list | None:
    """Read the per-slot dimension payload sent by the page.

    Kept as JSON in a form field rather than a nested model because the endpoint
    is multipart: a shipment's slots and its workbook travel in the same request,
    and re-encoding the file to get a JSON body would be worse than this.
    """
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail={
            "code": "INVALID_SLOTS", "message": "箱位尺寸不是合法 JSON"}) from exc
    if not isinstance(data, list) or not data:
        raise HTTPException(status_code=400, detail={
            "code": "INVALID_SLOTS", "message": "箱位尺寸必须是非空数组"})
    for index, item in enumerate(data):
        if isinstance(item, str):
            continue
        if not isinstance(item, dict):
            raise HTTPException(status_code=400, detail={
                "code": "INVALID_SLOTS",
                "message": f"第 {index + 1} 个箱位格式不合法"})
    return data


def _resolve_container_codes(container_code: str | None,
                             container_codes: list[str] | None,
                             container_count: int | None) -> list[str]:
    """Turn the optional form fields into an explicit list of box types.

    ``container_code`` keeps the original single-box contract;
    ``container_codes`` allows a real multi-container order, and
    ``container_count`` repeats whichever type was named (or the profile
    default).  An empty list means "the caller did not choose", which the
    profile branch must interpret as "use the customer's own plan" - the old
    ``Form("40GP")`` default made that state unreachable and turned every
    profile import into one 40GP.
    """
    explicit = [part.strip().upper()
                for value in (container_codes or [])
                for part in str(value).split(",")
                if part and part.strip()]
    single = (container_code or "").strip().upper()
    if explicit and single and single not in explicit:
        raise HTTPException(status_code=400, detail={
            "code": "CONTAINER_CODE_CONFLICT",
            "message": f"箱型参数冲突：container_code={single} 不在 container_codes 中",
        })
    codes = explicit or ([single] if single else [])
    if container_count is not None:
        if container_count < 1:
            raise HTTPException(status_code=400, detail={
                "code": "INVALID_CONTAINER_COUNT", "message": "柜数必须 ≥ 1",
            })
        if container_count > MAX_CONTAINER_COUNT:
            raise HTTPException(status_code=400, detail={
                "code": "CONTAINER_COUNT_TOO_LARGE",
                "message": f"柜数 {container_count} 超出上限 {MAX_CONTAINER_COUNT}",
            })
        if not codes:
            codes = [DEFAULT_CONTAINER_CODE]
        if len(codes) == 1:
            codes = codes * container_count
        elif len(codes) != container_count:
            raise HTTPException(status_code=400, detail={
                "code": "CONTAINER_COUNT_MISMATCH",
                "message": f"柜型 {len(codes)} 个，与柜数 {container_count} 不一致",
            })
    return codes


def _unknown_container(codes: list[str]) -> list[str]:
    missing = []
    for code in codes:
        try:
            get_profile(code)
        except KeyError:
            missing.append(code)
    return sorted(set(missing))


class TemplateCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    customer_id: str | None = None
    structure_hash: str | None = None
    structure: dict | None = None
    sheet_name: str | None = None
    header_row: int | None = None
    mapping: dict = Field(default_factory=dict)
    options: dict = Field(default_factory=dict)


class TemplateUpdate(BaseModel):
    name: str | None = None
    active: bool | None = None
    mapping: dict | None = None
    options: dict | None = None
    structure: dict | None = None
    sheet_name: str | None = None
    header_row: int | None = None
    #: Why a new version was cut.  Stored with the version it created.
    note: str | None = None


class TemplateLearn(BaseModel):
    """Turn a confirmed parse into a reusable template.

    ``confirm`` is not decoration: learning a mapping from a session nobody
    confirmed would bake an unreviewed column choice into every future import
    of that customer's files, and the mistake would then look like the parser's
    own reading.
    """

    session_id: str
    name: str = Field(min_length=1, max_length=255)
    customer_id: str | None = None
    confirm: bool = False
    options: dict = Field(default_factory=dict)


def _template_payload(row: CargoExcelTemplate) -> dict:
    return {
        "template_id": row.id, "customer_id": row.customer_id, "name": row.name,
        "version": row.version, "structure_hash": row.structure_hash,
        "structure": json.loads(row.structure_json or "{}"),
        "source_session_id": row.source_session_id,
        "sheet_name": row.sheet_name, "header_row": row.header_row,
        "mapping": json.loads(row.mapping_json or "{}"),
        "options": json.loads(row.options_json or "{}"), "active": row.active,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
    }


def _next_version(db: Session, name: str, customer_id: str | None,
                  *, archive: bool = True) -> int:
    """The next version number for this (customer, name), archiving the old one.

    Old versions are never rewritten or deleted: an import made last month can
    still be reproduced, and "which mapping did we use then" stays answerable.
    """
    prior = db.query(CargoExcelTemplate).filter(
        CargoExcelTemplate.name == name,
        CargoExcelTemplate.customer_id == customer_id,
    ).order_by(desc(CargoExcelTemplate.version)).first()
    if prior is None:
        return 1
    if archive:
        db.query(CargoExcelTemplate).filter(
            CargoExcelTemplate.name == name,
            CargoExcelTemplate.customer_id == customer_id,
            CargoExcelTemplate.active.is_(True),
        ).update({CargoExcelTemplate.active: False})
    return prior.version + 1


@excel_router.get("/loading/excel/templates")
def list_templates(request: Request, customer_id: str | None = None,
                   active_only: bool = True, db: Session = Depends(get_db)):
    query = db.query(CargoExcelTemplate)
    if customer_id:
        query = query.filter(CargoExcelTemplate.customer_id == customer_id)
    if active_only:
        query = query.filter(CargoExcelTemplate.active.is_(True))
    rows = query.order_by(desc(CargoExcelTemplate.updated_at)).all()
    return envelope(request, [_template_payload(row) for row in rows])


@excel_router.post("/loading/excel/templates", status_code=201, dependencies=[Depends(quote_auth.optional_write)])
def create_template(payload: TemplateCreate, request: Request, db: Session = Depends(get_db)):
    version = _next_version(db, payload.name, payload.customer_id)
    structure = payload.structure or {}
    row = CargoExcelTemplate(
        customer_id=payload.customer_id, name=payload.name, version=version,
        structure_hash=payload.structure_hash or structure.get("signature"),
        structure_json=json.dumps(structure, ensure_ascii=False),
        sheet_name=payload.sheet_name or structure.get("sheet"),
        header_row=payload.header_row if payload.header_row is not None
        else structure.get("header_row"),
        mapping_json=json.dumps(payload.mapping, ensure_ascii=False),
        options_json=json.dumps(payload.options, ensure_ascii=False),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return envelope(request, _template_payload(row))


@excel_router.post("/loading/excel/templates/learn", status_code=201, dependencies=[Depends(quote_auth.optional_write)])
def learn_template(payload: TemplateLearn, request: Request, db: Session = Depends(get_db)):
    """Save the mapping a *confirmed* parse used, as a template for next time."""
    if not payload.confirm:
        raise HTTPException(status_code=422, detail={
            "code": "LEARN_REQUIRES_EXPLICIT_CONFIRMATION",
            "message": "保存模板需要操作员明确确认；请传 confirm=true",
        })
    session_row = db.get(CargoParseSession, payload.session_id)
    if not session_row:
        raise HTTPException(status_code=404, detail={"code": "SESSION_NOT_FOUND",
                                                     "message": "解析记录不存在"})
    if session_row.status != "CONFIRMED":
        raise HTTPException(status_code=422, detail={
            "code": "LEARN_REQUIRES_CONFIRMED_SESSION",
            "message": "只有已确认的解析结果才能存为模板；请先在解析确认工作台确认",
        })
    preview = json.loads(session_row.preview_json or "{}")
    if not preview:
        raise HTTPException(status_code=409, detail={
            "code": "SESSION_HAS_NO_PREVIEW", "message": "该解析记录没有解析结果"})
    structure = template_match.structure_features(preview)
    mapping = template_match.mapping_from_structure(structure)
    if not mapping:
        raise HTTPException(status_code=422, detail={
            "code": "TEMPLATE_EMPTY_MAPPING", "message": "该解析结果没有可保存的字段映射"})
    customer_id = payload.customer_id or session_row.customer_id
    version = _next_version(db, payload.name, customer_id)
    row = CargoExcelTemplate(
        customer_id=customer_id, name=payload.name, version=version,
        structure_hash=structure.get("signature"),
        structure_json=json.dumps(structure, ensure_ascii=False),
        source_session_id=session_row.id,
        sheet_name=preview.get("selected_sheet"),
        header_row=preview.get("header_row"),
        mapping_json=json.dumps(mapping, ensure_ascii=False),
        options_json=json.dumps(payload.options, ensure_ascii=False),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return envelope(request, _template_payload(row))


@excel_router.get("/loading/excel/templates/{template_id}")
def get_template(template_id: str, request: Request, db: Session = Depends(get_db)):
    row = db.get(CargoExcelTemplate, template_id)
    if not row:
        raise HTTPException(status_code=404, detail={"code": "TEMPLATE_NOT_FOUND",
                                                     "message": "Excel 映射档案不存在"})
    return envelope(request, _template_payload(row))


@excel_router.get("/loading/excel/templates/{template_id}/versions")
def list_template_versions(template_id: str, request: Request,
                           db: Session = Depends(get_db)):
    """Every version of this profile, newest first. History is never overwritten."""
    row = db.get(CargoExcelTemplate, template_id)
    if not row:
        raise HTTPException(status_code=404, detail={"code": "TEMPLATE_NOT_FOUND",
                                                     "message": "Excel 映射档案不存在"})
    rows = db.query(CargoExcelTemplate).filter(
        CargoExcelTemplate.name == row.name,
        CargoExcelTemplate.customer_id == row.customer_id,
    ).order_by(desc(CargoExcelTemplate.version)).all()
    return envelope(request, [_template_payload(item) for item in rows])


@excel_router.put("/loading/excel/templates/{template_id}", dependencies=[Depends(quote_auth.optional_write)])
def update_template(template_id: str, payload: TemplateUpdate, request: Request,
                    db: Session = Depends(get_db)):
    """Edit a profile by cutting a new version -- never by rewriting the old one.

    An edit that mutated the row in place would change what a *past* import
    meant: the file is gone, the mapping it was read with is the only evidence
    left.  So the old row keeps its mapping and is archived, and the new row
    carries the change with its own version number.
    """
    row = db.get(CargoExcelTemplate, template_id)
    if not row:
        raise HTTPException(status_code=404, detail={"code": "TEMPLATE_NOT_FOUND",
                                                     "message": "Excel 映射档案不存在"})
    new_name = payload.name or row.name
    if payload.active is not None and not any(
            item is not None for item in (payload.mapping, payload.options,
                                          payload.structure, payload.sheet_name,
                                          payload.header_row, payload.name)):
        # Archiving / restoring is a flag on this version, not a new version.
        row.active = payload.active
        db.commit()
        db.refresh(row)
        return envelope(request, _template_payload(row))
    structure = payload.structure if payload.structure is not None \
        else json.loads(row.structure_json or "{}")
    mapping = payload.mapping if payload.mapping is not None \
        else json.loads(row.mapping_json or "{}")
    options = payload.options if payload.options is not None \
        else json.loads(row.options_json or "{}")
    if not any(item is not None for item in
               (payload.mapping, payload.options, payload.structure,
                payload.sheet_name, payload.header_row, payload.name)):
        # An "update" that changes nothing should not create a version.
        return envelope(request, _template_payload(row))

    version = _next_version(db, new_name, row.customer_id)
    clone = CargoExcelTemplate(
        customer_id=row.customer_id, name=new_name, version=version,
        structure_hash=(structure or {}).get("signature") or row.structure_hash,
        structure_json=json.dumps(structure, ensure_ascii=False),
        source_session_id=row.source_session_id,
        sheet_name=payload.sheet_name if payload.sheet_name is not None else row.sheet_name,
        header_row=payload.header_row if payload.header_row is not None else row.header_row,
        mapping_json=json.dumps(mapping, ensure_ascii=False),
        options_json=json.dumps({**options, **({"version_note": payload.note}
                                              if payload.note else {})},
                                ensure_ascii=False),
    )
    db.add(clone)
    db.commit()
    db.refresh(clone)
    return envelope(request, _template_payload(clone))


@excel_router.delete("/loading/excel/templates/{template_id}", dependencies=[Depends(quote_auth.optional_write)])
def archive_template(template_id: str, request: Request, db: Session = Depends(get_db)):
    row = db.get(CargoExcelTemplate, template_id)
    if not row:
        raise HTTPException(status_code=404, detail={"code": "TEMPLATE_NOT_FOUND",
                                                     "message": "Excel 映射档案不存在"})
    row.active = False
    db.commit()
    return envelope(request, {"template_id": template_id, "active": False})


def _load_optional_mapping(raw: str | None) -> dict | None:
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail={"code": "INVALID_MAPPING",
                                                     "message": "字段映射不是合法 JSON"}) from exc
    if value is not None and not isinstance(value, dict):
        raise HTTPException(status_code=400, detail={"code": "INVALID_MAPPING",
                                                     "message": "字段映射必须是对象"})
    return value


def _saved_templates(db: Session, customer_id: str | None) -> list[dict]:
    """Active templates this file could belong to, newest version first.

    Scoped to the customer when one is named; otherwise every unassigned
    template is a candidate, because a file dropped in without a customer still
    has to find its own layout.  A customer-specific template is never offered
    to another customer -- a shared layout would apply one customer's column
    corrections to another's sheet.
    """
    query = db.query(CargoExcelTemplate).filter(CargoExcelTemplate.active.is_(True))
    if customer_id:
        query = query.filter(CargoExcelTemplate.customer_id == customer_id)
    else:
        query = query.filter(CargoExcelTemplate.customer_id.is_(None))
    rows = query.order_by(desc(CargoExcelTemplate.version)).all()
    out = []
    for row in rows:
        try:
            structure = json.loads(row.structure_json or "{}")
        except json.JSONDecodeError:
            structure = {}
        if not structure:
            # A template saved before structures existed still carries its
            # mapping; rebuild the little structure that mapping implies.
            structure = _structure_from_mapping(row)
        out.append({"template_id": row.id, "name": row.name, "version": row.version,
                    "structure": structure, "row": row,
                    "version_no": row.version})
    return out


def _structure_from_mapping(row: CargoExcelTemplate) -> dict:
    mapping = json.loads(row.mapping_json or "{}")
    fields = {field: {"column": column, "header": template_match.normalise_header(field),
                      "header_raw": field, "unit": None, "method": "legacy_template"}
              for field, column in mapping.items() if column}
    return {"sheet": row.sheet_name, "header_row": row.header_row,
            "column_count": None, "headers": [], "fields": fields,
            "signature": row.structure_hash}


def _inspect_upload(buffer: bytes, filename: str, mapping: dict | None,
                    sheet_name: str | None, header_row: int | None,
                    template_id: str | None,
                    db: Session,
                    customer_id: str | None = None) -> tuple[dict, "object"]:
    """Parse through the universal core and return (preview, shipment).

    The shipment is returned alongside the preview so the import route expands
    packages from the same parse it just showed the operator -- not from a
    second, independent reading of the file.
    """
    template = None
    if template_id:
        template = db.get(CargoExcelTemplate, template_id)
        if not template:
            raise HTTPException(status_code=404, detail={"code": "TEMPLATE_NOT_FOUND",
                                                         "message": "Excel 映射档案不存在"})
        mapping = mapping or json.loads(template.mapping_json or "{}")
        sheet_name = sheet_name or template.sheet_name
        header_row = header_row or template.header_row
    shipment = cargo_adapter.parse_document(
        buffer, filename, sheet_name=sheet_name, header_row=header_row,
        mapping_override=mapping, customer_id=customer_id)
    preview = cargo_adapter.adapt_preview(shipment, buffer, filename)
    preview["template_id"] = template.id if template else None
    # The multi-container solve used to call build_plan([]) and lost every
    # file-level check.  Keep the rows those checks actually read -- the sheet's
    # summary row and any cell whose formula has no cached value -- in the
    # preview, so the confirmation session carries the same evidence as a fresh
    # upload.  Storing the entire grid again is unnecessary: the preview already
    # has ``sheets``.  A legacy .xls cannot be read this way; in that case the
    # plan-level scope note says the row scan was not available.
    try:
        from app.services.loading.manifest import read_cargo_rows
        preview["cargo_rows"] = [
            row.to_dict() for row in read_cargo_rows(buffer)
            if row.is_summary or any(c.cached_missing for c in row.cells.values())
        ]
    except Exception:  # noqa: BLE001 - xls / macro workbooks without a cached grid
        preview["cargo_rows"] = []
    # An explicit mapping or template always wins.  Otherwise the layout is
    # matched against saved structures: the sheet/header/columns signature
    # excludes the field *choices* on purpose, so a re-uploaded layout finds its
    # saved mapping even when the user corrected a column in the template.
    if template or mapping or sheet_name is not None:
        if template:
            template.last_used_at = datetime.now(timezone.utc)
            db.commit()
        return preview, shipment
    candidates = _saved_templates(db, customer_id)
    if not candidates:
        return preview, shipment
    current = preview.get("structure") or template_match.structure_features(preview)
    match = template_match.best_match(current, candidates)
    if not match:
        preview["template_match"] = {"matched": False,
                                     "reason": "没有结构相近的解析模板"}
        return preview, shipment
    saved = match["row"]
    # The template knows where the fields *were*.  Re-locate each one in this
    # sheet before applying anything: a file that gained a column would
    # otherwise be read from the old letters and produce plausible nonsense.
    resolved, notes = template_match.resolve_mapping(
        match["structure"], current, match)
    if not resolved:
        preview["template_match"] = {
            "matched": True, "applied": False,
            "reason": "结构相近，但字段列都无法按表头定位，未套用模板",
            "score": match["score"],
        }
        return preview, shipment
    remapped = cargo_adapter.parse_document(
        buffer, filename, sheet_name=saved.sheet_name or sheet_name,
        header_row=saved.header_row or header_row,
        mapping_override=resolved, customer_id=customer_id)
    mapped = cargo_adapter.adapt_preview(remapped, buffer, filename)
    mapped["structure_hash"] = preview.get("structure_hash")
    mapped["template_id"] = saved.id
    # The score travels with the decision: a template applied at 0.74 is a
    # different claim from one applied at 1.0, and the operator can see which.
    mapped["applied_template"] = {
        "template_id": saved.id, "name": saved.name, "version": saved.version,
        "match_score": match["score"],
        "field_score": match["field_score"],
        "header_score": match["header_score"],
        "matched_fields": match["matched_fields"],
        "resolved_fields": notes,
        "same_sheet": match["same_sheet"],
    }
    mapped["template_match"] = {"matched": True, "applied": True,
                                "score": match["score"],
                                "threshold": template_match.MATCH_THRESHOLD}
    saved.last_used_at = datetime.now(timezone.utc)
    db.commit()
    return mapped, remapped


@excel_router.post("/loading/excel/inspect", dependencies=[Depends(quote_auth.optional_write)])
async def inspect_upload(request: Request, file: UploadFile | None = File(None),
                         file_id: str | None = Form(None),
                         customer_id: str | None = Form(None),
                         mapping_json: str | None = Form(None),
                         sheet_name: str | None = Form(None),
                         header_row: int | None = Form(None),
                         template_id: str | None = Form(None),
                         db: Session = Depends(get_db)):
    # The workbench flow uploads once and then inspects, corrects and imports
    # the same stored file by id.  Reading the buffer straight from storage
    # keeps inspection and import looking at identical bytes.
    if file_id:
        from app.api.loading import _read_file_bytes
        buffer = _read_file_bytes(db, None, file_id)
        record = db.get(FileRecord, file_id)
        filename = (record.original_name if record else None) or "cargo.xlsx"
        # A stored file already knows its customer; an explicit one still wins.
        customer_id = customer_id or (record.customer_id if record else None)
    else:
        if file is None:
            raise HTTPException(status_code=400, detail={
                "code": "NO_FILE",
                "message": "请上传货物清单文件，或指定已上传的文件 ID。",
            })
        buffer = await file.read()
        filename = file.filename or "cargo.xlsx"
    if not buffer:
        raise HTTPException(status_code=400, detail={"code": "EMPTY_FILE", "message": "文件为空"})
    mapping = _load_optional_mapping(mapping_json)
    preview, _shipment = _inspect_upload(buffer, filename, mapping, sheet_name,
                                        header_row, template_id, db, customer_id)
    return envelope(request, preview)


def _parse_acknowledged(raw: str | None) -> list[str]:
    """Read an explicit answer list from a form field.

    A script that has no session may still answer a finding by naming it.  The
    value has to be a JSON array of finding codes; anything else is a client
    bug, not something to guess at.
    """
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


@excel_router.post("/loading/excel/import", dependencies=[Depends(quote_auth.optional_write)])
async def import_cargo(request: Request, file: UploadFile | None = File(None),
                       file_id: str | None = Form(None),
                       session_id: str | None = Form(None),
                       acknowledged: str | None = Form(None),
                       container_code: str | None = Form(None),
                       container_codes: list[str] | None = Form(None),
                       container_count: int | None = Form(None),
                       slots_json: str | None = Form(None),
                       customer_id: str | None = Form(None),
                       mapping_json: str | None = Form(None),
                       sheet_name: str | None = Form(None),
                       header_row: int | None = Form(None),
                       template_id: str | None = Form(None),
                       strategy_json: str | None = Form(None),
                       customer_profile_id: str | None = Form(None),
                       db: Session = Depends(get_db)):
    # A confirmed parse session is the only source of packages for a plan that
    # came through the workbench.  The corrections the operator made live in
    # that session; re-parsing the file here would quietly throw them away and
    # solve the uncorrected workbook instead.  A caller that names no session
    # still gets the file parsed, but it then has to answer the same findings
    # this endpoint now checks -- "the UI prevents it" was never a gate.
    if session_id and (file is not None or file_id):
        raise HTTPException(status_code=400, detail={
            "code": "SESSION_OR_FILE",
            "message": "session_id 与 file/file_id 不能同时提供：确认后的会话就是唯一数据源",
        })
    session_row = db.get(CargoParseSession, session_id) if session_id else None
    if session_id and session_row is None:
        raise HTTPException(status_code=404, detail={
            "code": "SESSION_NOT_FOUND", "message": "解析记录不存在",
        })
    if session_row is not None:
        if session_row.status != "CONFIRMED":
            raise HTTPException(status_code=422, detail={
                "code": "SESSION_NOT_CONFIRMED",
                "message": "该解析记录尚未确认，不能进入装柜计算",
                "session_id": session_row.id,
                "state": session_row.review_state,
            })
        preview = json.loads(session_row.preview_json or "{}")
        if not preview.get("packages"):
            raise HTTPException(status_code=409, detail={
                "code": "SESSION_HAS_NO_PREVIEW",
                "message": "该解析记录没有保存包装清单，请重新解析",
            })
        filename = session_row.file_name or "cargo.xlsx"
        customer_id = customer_id or session_row.customer_id
        container_code = container_code or session_row.container_code
        answers = json.loads(session_row.acknowledged_json or "[]")
    else:
        # A workbook can arrive either as a fresh upload or as an already-stored
        # file.  Both go through the same parser so the two paths cannot disagree
        # about weights — the older parse-file path reads only net weight here.
        if file_id:
            from app.api.loading import _read_file_bytes
            buffer = _read_file_bytes(db, None, file_id)
            record = db.get(FileRecord, file_id)
            filename = (record.original_name if record else None) or "cargo.xlsx"
            customer_id = customer_id or (record.customer_id if record else None)
        else:
            if file is None:
                raise HTTPException(status_code=400, detail={
                    "code": "NO_FILE",
                    "message": "请上传货物清单文件，或指定已上传的文件 ID。",
                })
            buffer = await file.read()
            filename = file.filename or "cargo.xlsx"
        if not buffer:
            raise HTTPException(status_code=400, detail={"code": "EMPTY_FILE", "message": "文件为空"})
        preview, shipment = _inspect_upload(buffer, filename,
                                            _load_optional_mapping(mapping_json), sheet_name,
                                            header_row, template_id, db, customer_id)
        answers = _parse_acknowledged(acknowledged)
    blocking = preview.get("blocking_reasons") or []
    if blocking or not preview.get("packages"):
        raise HTTPException(status_code=422, detail={
            "code": "CARGO_IMPORT_BLOCKED", "message": "货物清单存在阻断项，不能进入装柜计算",
            "preview": preview,
        })
    strategy = None
    if strategy_json:
        try:
            strategy = json.loads(strategy_json)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail={"code": "INVALID_STRATEGY",
                                                         "message": "装柜策略不是合法 JSON"}) from exc
    slot_payload = _parse_slots(slots_json)
    codes = _resolve_container_codes(container_code, container_codes, container_count)
    if slot_payload:
        # The slot list is the authority once it is present: it may name more
        # boxes than ``container_count`` did, and each entry carries its own code.
        codes = [spec.code for spec in normalise_slots(slot_payload, codes)]
    # The confirmation gate, applied to every caller and not just to the one
    # that remembered to name a session.  A P0 already blocks above; this blocks
    # the P1 that nobody answered -- solving anyway would produce a plan whose
    # risk notes were never read.
    from app.services.loading import parse_review
    gate_code = container_code or (codes[0] if codes else None)
    gate_state = parse_review.resolve_state(preview, acknowledged=answers,
                                            container_code=gate_code)
    if gate_state.get("outstanding"):
        raise HTTPException(status_code=422, detail={
            "code": "PARSE_CONFIRMATION_REQUIRED",
            "message": "解析结果还有未核验的事项，请先在工作台逐条确认，再进入装柜",
            "outstanding": gate_state["outstanding"],
            "state": gate_state,
        })
    missing = _unknown_container(codes)
    if missing:
        raise HTTPException(status_code=400, detail={
            "code": "UNKNOWN_CONTAINER",
            "message": f"未知箱型：{', '.join(missing)}",
        })
    # The packages come from the same parse that produced the preview.  They are
    # already one entry per physical package, so nothing is expanded again here:
    # expanding a second time is what turned 80 cartons into 2,065.
    try:
        packages = [CargoPackage(**item) for item in preview["packages"]]
    except TypeError as exc:
        raise HTTPException(status_code=422, detail={
            "code": "CARGO_IMPORT_BLOCKED",
            "message": f"解析结果无法转换为包装清单：{exc}",
            "preview": preview,
        }) from exc
    if customer_profile_id:
        profile_row = db.get(CustomerRuleProfile, customer_profile_id)
        if not profile_row:
            raise HTTPException(status_code=404, detail={"code": "PROFILE_NOT_FOUND",
                                                         "message": "客户规则档案不存在"})
        from app.api.customer_profiles import _payload
        from app.services.loading import condition_library
        from app.services.loading.multi_container import plan_multi_container
        profile = _payload(profile_row)
        try:
            multi = plan_multi_container(
                packages, codes or None, strategy, profile,
                weight_audit=preview.get("weight_audit"), slots=slot_payload,
                rows=preview.get("cargo_rows") or [],
            )
        except condition_library.ConditionSetError as exc:
            raise HTTPException(status_code=422, detail=exc.to_dict()) from exc
        return envelope(request, {
            "preview": preview, "packages": [p.to_dict() for p in packages],
            "multi": multi, "customer_profile": profile,
            "weight_audit": preview.get("weight_audit"),
            "requested_container_codes": codes or list(
                (profile.get("defaults") or {}).get("container_types") or []),
            "container_codes": [c.get("container_code") for c in multi.get("containers", [])],
            "session_id": session_row.id if session_row is not None else None,
            "confirmed": session_row is not None,
        })
    if len(codes) > 1:
        raise HTTPException(status_code=400, detail={
            "code": "MULTI_CONTAINER_REQUIRES_PROFILE",
            "message": "多柜方案必须指定客户规则档案；请传 customer_profile_id",
        })
    code = codes[0] if codes else DEFAULT_CONTAINER_CODE
    if slot_payload:
        # One box, but the operator may still have changed its dimensions.
        _, single_profiles = resolve_slots(slot_payload, [code])
        single_container = single_profiles[0]
    else:
        single_container = get_profile(code)
    try:
        plan = build_plan([], packages, single_container,
                          strategy_options=strategy,
                          weight_audit=preview.get("weight_audit"))
    except KeyError as exc:
        raise HTTPException(status_code=400, detail={"code": "UNKNOWN_CONTAINER",
                                                     "message": f"未知箱型：{code}"}) from exc
    return envelope(request, {
        "preview": preview, "packages": [p.to_dict() for p in packages], "plan": plan,
        "weight_audit": preview.get("weight_audit"),
        "container_codes": [code],
        "session_id": session_row.id if session_row is not None else None,
        "confirmed": session_row is not None,
    })


# ---------------------------------------------------------------------------
# Parse confirmation sessions
# ---------------------------------------------------------------------------
class ParseSessionPayload(BaseModel):
    """What the operator was looking at, and what they changed.

    The preview travels whole: a session must be readable after the workbook is
    gone, and re-deriving it would mean parsing the file again with a newer
    parser -- which is exactly the drift this row exists to prevent.
    """

    file_id: str | None = None
    file_name: str
    customer_id: str | None = None
    file_sha256: str | None = None
    preview: dict
    mapping: dict | None = None
    container_code: str | None = None
    edits: list[dict] = Field(default_factory=list)
    acknowledged: list[str] = Field(default_factory=list)
    confirm: bool = False
    session_id: str | None = None
    #: Free-text note the operator can attach to the confirmation.
    note: str | None = None


def _session_payload(row: CargoParseSession) -> dict:
    return {
        "session_id": row.id,
        "file_id": row.file_id,
        "file_name": row.file_name,
        "file_sha256": row.file_sha256,
        "customer_id": row.customer_id,
        "parser_version": row.parser_version,
        "parse_status": row.parse_status,
        "state": row.review_state or row.parse_status,
        "status": row.status,
        "sheet_name": row.sheet_name,
        "header_row": row.header_row,
        "structure_hash": row.structure_hash,
        "cargo_item_line_count": row.cargo_item_line_count,
        "package_group_count": row.package_group_count,
        "physical_package_count": row.physical_package_count,
        "item_quantity": row.item_quantity,
        "net_weight_kg": row.net_weight_kg,
        "gross_weight_kg": row.gross_weight_kg,
        "planning_mass_kg": row.planning_mass_kg,
        "planning_mass_basis": row.planning_mass_basis,
        "source_row_volume_total_m3": row.source_row_volume_total_m3,
        "physical_package_volume_total_m3": row.physical_package_volume_total_m3,
        "container_raw": row.container_raw,
        "container_code": row.container_code,
        "container_source": row.container_source,
        "mapping": json.loads(row.mapping_json or "{}"),
        "edits": json.loads(row.edits_json or "[]"),
        "edit_count": len(json.loads(row.edits_json or "[]")),
        "acknowledged": json.loads(row.acknowledged_json or "[]"),
        "blocking_reasons": json.loads(row.blocking_json or "[]"),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "confirmed_at": row.confirmed_at.isoformat() if row.confirmed_at else None,
    }


@excel_router.post("/loading/excel/parse-sessions", status_code=201, dependencies=[Depends(quote_auth.optional_write)])
def save_parse_session(payload: ParseSessionPayload, request: Request,
                       db: Session = Depends(get_db)):
    """Record a parse, and optionally confirm it.

    Confirming is the gate between "the file was read" and "loading may start":
    it is refused while a P0 stands, because an operator acknowledging a missing
    package size does not supply one.
    """
    preview = payload.preview or {}
    summary = preview.get("summary") or {}
    blocking = preview.get("blocking_reasons") or []
    if payload.confirm and blocking:
        raise HTTPException(status_code=422, detail={
            "code": "CONFIRM_BLOCKED_BY_P0",
            "message": "存在阻断项，确认后也不能进入装柜；请先修正数据",
            "blocking_reasons": blocking,
        })
    row = db.get(CargoParseSession, payload.session_id) if payload.session_id else None
    if row is None:
        row = CargoParseSession(id=uid(), file_name=payload.file_name)
        db.add(row)
    row.file_id = payload.file_id or row.file_id
    row.file_name = payload.file_name
    row.file_sha256 = payload.file_sha256 or row.file_sha256
    row.customer_id = payload.customer_id or row.customer_id
    row.parser_version = str(preview.get("parser_version") or "")
    row.parse_status = str(preview.get("parse_status") or "READY")
    row.sheet_name = preview.get("selected_sheet")
    row.header_row = preview.get("header_row")
    row.structure_hash = preview.get("structure_hash")
    row.cargo_item_line_count = int(summary.get("cargo_item_line_count") or 0)
    row.package_group_count = int(summary.get("package_group_count") or 0)
    row.physical_package_count = int(summary.get("physical_package_count") or 0)
    row.item_quantity = summary.get("item_quantity")
    row.net_weight_kg = summary.get("net_weight_kg")
    row.gross_weight_kg = summary.get("gross_weight_kg")
    row.planning_mass_kg = summary.get("planning_mass_kg")
    row.planning_mass_basis = summary.get("planning_mass_basis")
    row.source_row_volume_total_m3 = summary.get("source_row_volume_total_m3")
    row.physical_package_volume_total_m3 = summary.get("physical_package_volume_total_m3")
    container = preview.get("container") or {}
    row.container_raw = container.get("raw")
    row.container_source = str(container.get("status")
                               or container.get("container_type_status") or "NOT_FOUND")
    if payload.container_code:
        row.container_code = payload.container_code.strip().upper()
    row.mapping_json = json.dumps(payload.mapping or preview.get("mapping") or {},
                                  ensure_ascii=False)
    row.edits_json = json.dumps(payload.edits, ensure_ascii=False)
    row.acknowledged_json = json.dumps(payload.acknowledged, ensure_ascii=False)
    row.blocking_json = json.dumps(blocking, ensure_ascii=False)
    row.review_state = _review_state(preview, payload.acknowledged,
                                     row.container_code)
    row.preview_json = json.dumps(preview, ensure_ascii=False)
    if not row.base_preview_json or row.base_preview_json == "{}":
        # What the workbook itself produced.  Kept separately so a corrected
        # session can still show its own starting point -- and can be reverted.
        row.base_preview_json = json.dumps(preview, ensure_ascii=False)
    if payload.confirm:
        if not row.container_code:
            raise HTTPException(status_code=422, detail={
                "code": "CONTAINER_TYPE_REQUIRED",
                "message": "请先确认箱型，再确认解析结果",
            })
        row.status = "CONFIRMED"
        row.confirmed_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(row)
    return envelope(request, _session_payload(row))


def _review_state(preview: dict, acknowledged: list[str] | None = None,
                  container_code: str | None = None) -> str:
    from app.services.loading import parse_review
    return parse_review.resolve_state(
        preview, acknowledged=acknowledged, container_code=container_code)["state"]


class EditPayload(BaseModel):
    """Corrections to apply, plus the acknowledgement trail they belong with."""

    edits: list[dict] = Field(default_factory=list)
    acknowledged: list[str] | None = None
    operator: str | None = None


class ConfirmPayload(BaseModel):
    container_code: str | None = None
    acknowledged: list[str] = Field(default_factory=list)
    note: str | None = None
    operator: str | None = None


class AcknowledgePayload(BaseModel):
    """The operator's answers while reviewing, recorded before the confirm click.

    ``acknowledged`` is the full set of P1 codes read so far (the panel always
    sends the whole list, so unticking a box removes it); ``container_code`` is
    the box the sheet failed to resolve.
    """

    acknowledged: list[str] | None = None
    container_code: str | None = None
    operator: str | None = None


def _load_session(session_id: str, db: Session) -> CargoParseSession:
    row = db.get(CargoParseSession, session_id)
    if not row:
        raise HTTPException(status_code=404, detail={"code": "SESSION_NOT_FOUND",
                                                     "message": "解析记录不存在"})
    return row


@excel_router.post("/loading/excel/parse-sessions/{session_id}/edits", dependencies=[Depends(quote_auth.optional_write)])
def apply_parse_edits(session_id: str, payload: EditPayload, request: Request,
                      db: Session = Depends(get_db)):
    """Apply manual corrections to a stored parse and re-derive every total.

    Each call appends to the session's edit log and re-derives the preview from
    the corrected parse -- nothing is patched in place.  A correction that
    changes *which column* holds a value cannot be applied to rows that were
    already read; those come back as ``requires_reparse`` with the arguments for
    the next ``/inspect`` call, rather than being silently ignored.
    """
    from app.services.loading import parse_review

    row = _load_session(session_id, db)
    preview = json.loads(row.preview_json or "{}")
    if not preview:
        raise HTTPException(status_code=409, detail={
            "code": "SESSION_HAS_NO_PREVIEW",
            "message": "该解析记录没有保存解析结果，请重新解析",
        })
    try:
        updated = parse_review.apply_edits(preview, payload.edits,
                                           operator=payload.operator)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={
            "code": "EDIT_REJECTED", "message": str(exc)}) from exc
    new_edits = updated.get("edit_log") or []
    existing = json.loads(row.edits_json or "[]")
    row.edits_json = json.dumps(existing + [e for e in new_edits
                                            if e.get("applied")], ensure_ascii=False)
    if payload.acknowledged is not None:
        row.acknowledged_json = json.dumps(payload.acknowledged, ensure_ascii=False)
    # Corrections do not un-read what the operator has already read, so the
    # recorded answers travel with the re-derived preview.  Without this the
    # banner would fall back to NEEDS_REVIEW after every edit, contradicting the
    # confirmation the session already holds.
    acknowledged = json.loads(row.acknowledged_json or "[]")
    updated["issues"] = _without_answered_container_issue(updated, row.container_code)
    updated["review"] = parse_review.build_review(
        updated, acknowledged=acknowledged, container_code=row.container_code)
    row.preview_json = json.dumps(updated, ensure_ascii=False)
    row.review_state = _review_state(updated, acknowledged, row.container_code)
    _write_summary(row, updated)
    db.commit()
    db.refresh(row)
    return envelope(request, {
        "session": _session_payload(row),
        "preview": updated,
        "review": updated.get("review"),
        "applied": [e for e in new_edits if e.get("applied")],
        "requires_reparse": updated.get("requires_reparse"),
        "reparse_hints": updated.get("reparse_hints"),
    })


@excel_router.post("/loading/excel/parse-sessions/{session_id}/revert", dependencies=[Depends(quote_auth.optional_write)])
def revert_parse_edits(session_id: str, request: Request, db: Session = Depends(get_db)):
    """Throw away every correction and go back to what the workbook said."""
    row = _load_session(session_id, db)
    base = json.loads(row.base_preview_json or "{}")
    if not base:
        raise HTTPException(status_code=409, detail={
            "code": "SESSION_HAS_NO_BASE",
            "message": "该解析记录没有保存原始解析结果，无法撤销修正",
        })
    row.preview_json = json.dumps(base, ensure_ascii=False)
    row.edits_json = "[]"
    acknowledged = json.loads(row.acknowledged_json or "[]")
    row.review_state = _review_state(base, acknowledged, row.container_code)
    _write_summary(row, base)
    db.commit()
    db.refresh(row)
    return envelope(request, {"session": _session_payload(row), "preview": base,
                              "review": base.get("review")})


@excel_router.post("/loading/excel/parse-sessions/{session_id}/acknowledge", dependencies=[Depends(quote_auth.optional_write)])
def acknowledge_parse_session(session_id: str, payload: AcknowledgePayload,
                              request: Request, db: Session = Depends(get_db)):
    """Record the operator's answers: which findings were read, which box it is.

    Both answers change whether the file may be confirmed, so both are written
    down here rather than held in the browser until the confirm click.  The
    response carries the re-derived review block, so the banner and the confirm
    button describe the same state the confirm endpoint will enforce.
    """
    from app.services.loading import parse_review

    row = _load_session(session_id, db)
    preview = json.loads(row.preview_json or "{}")
    if not preview:
        raise HTTPException(status_code=409, detail={
            "code": "SESSION_HAS_NO_PREVIEW",
            "message": "该解析记录没有保存解析结果，请重新解析",
        })
    if payload.acknowledged is not None:
        known = {str(code) for code in payload.acknowledged}
        row.acknowledged_json = json.dumps(sorted(known), ensure_ascii=False)
    if payload.container_code:
        code = payload.container_code.strip().upper()
        container = dict(preview.get("container") or {})
        container["code"] = code
        container["status"] = "CONFIRMED"
        container["confirmed_by"] = "operator"
        preview["container"] = container
        row.container_code = code
        row.container_source = row.container_source or "operator"
    acknowledged = json.loads(row.acknowledged_json or "[]")
    preview["issues"] = _without_answered_container_issue(preview, row.container_code)
    review = parse_review.build_review(preview, acknowledged=acknowledged,
                                       container_code=row.container_code)
    preview["review"] = review
    row.preview_json = json.dumps(preview, ensure_ascii=False)
    row.review_state = review["state"]["state"]
    db.commit()
    db.refresh(row)
    return envelope(request, {
        "session": _session_payload(row),
        "review": review,
        "state": review["state"],
    })


def _without_answered_container_issue(preview: dict,
                                      container_code: str | None) -> list[dict]:
    """Drop the container finding once the operator has named the box.

    The finding is what asked the question; keeping it in the list after it has
    been answered would leave a permanent P1 on a file the operator has already
    dealt with, and would make "P1 = 0" impossible to reach honestly.
    """
    issues = preview.get("issues") or []
    if not container_code:
        return issues
    return [issue for issue in issues
            if str(issue.get("code") or "") != "CONTAINER_TYPE_UNCONFIRMED"]


@excel_router.post("/loading/excel/parse-sessions/{session_id}/confirm", dependencies=[Depends(quote_auth.optional_write)])
def confirm_parse_session(session_id: str, payload: ConfirmPayload, request: Request,
                          db: Session = Depends(get_db)):
    """Confirm the parse.  This is the gate before loading, not a formality."""
    from app.services.loading import parse_review

    row = _load_session(session_id, db)
    preview = json.loads(row.preview_json or "{}")
    if payload.container_code:
        row.container_code = payload.container_code.strip().upper()
    acknowledged = sorted({*(json.loads(row.acknowledged_json or "[]")),
                           *(payload.acknowledged or [])})
    state = parse_review.resolve_state(preview, acknowledged=acknowledged,
                                       container_code=row.container_code)
    blocking = preview.get("blocking_reasons") or []
    if blocking:
        raise HTTPException(status_code=422, detail={
            "code": "CONFIRM_BLOCKED_BY_P0",
            "message": "存在阻断项，确认后也不能进入装柜；请先修正数据",
            "blocking_reasons": blocking,
        })
    if not row.container_code:
        raise HTTPException(status_code=422, detail={
            "code": "CONTAINER_TYPE_REQUIRED",
            "message": "请先确认箱型，再确认解析结果",
        })
    if state["state"] in ("FAILED", "NEEDS_MAPPING"):
        raise HTTPException(status_code=422, detail={
            "code": "CONFIRM_NOT_POSSIBLE",
            "message": f"当前状态为 {state['label']}，不能确认",
            "state": state,
        })
    if state["state"] == "NEEDS_REVIEW" and state.get("outstanding"):
        # The browser already blocks this button; the endpoint blocks it too,
        # because "the UI prevents it" is not a gate -- the API is.
        raise HTTPException(status_code=422, detail={
            "code": "CONFIRM_BLOCKED_BY_UNACKNOWLEDGED",
            "message": "还有未核验的 P1 事项，请先在视图 C 逐条确认",
            "outstanding": state["outstanding"],
            "state": state,
        })
    row.status = "CONFIRMED"
    row.review_state = "READY"
    row.acknowledged_json = json.dumps(acknowledged, ensure_ascii=False)
    container = dict(preview.get("container") or {})
    container["code"] = row.container_code
    container["status"] = "CONFIRMED"
    preview["container"] = container
    preview["issues"] = _without_answered_container_issue(preview, row.container_code)
    preview["review"] = parse_review.build_review(preview, acknowledged=acknowledged,
                                                  container_code=row.container_code)
    row.preview_json = json.dumps(preview, ensure_ascii=False)
    row.confirmed_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(row)
    return envelope(request, {"session": _session_payload(row),
                              "state": preview["review"]["state"]})


def _write_summary(row: CargoParseSession, preview: dict) -> None:
    """Keep the denormalised columns in step with the preview they describe."""
    summary = preview.get("summary") or {}
    row.parser_version = str(preview.get("parser_version") or row.parser_version or "")
    row.parse_status = str(preview.get("parse_status") or row.parse_status or "READY")
    row.sheet_name = preview.get("selected_sheet") or row.sheet_name
    row.header_row = preview.get("header_row")
    row.structure_hash = preview.get("structure_hash") or row.structure_hash
    row.cargo_item_line_count = int(summary.get("cargo_item_line_count") or 0)
    row.package_group_count = int(summary.get("package_group_count") or 0)
    row.physical_package_count = int(summary.get("physical_package_count") or 0)
    row.item_quantity = summary.get("item_quantity")
    row.net_weight_kg = summary.get("net_weight_kg")
    row.gross_weight_kg = summary.get("gross_weight_kg")
    row.planning_mass_kg = summary.get("planning_mass_kg")
    row.planning_mass_basis = summary.get("planning_mass_basis")
    row.source_row_volume_total_m3 = summary.get("source_row_volume_total_m3")
    row.physical_package_volume_total_m3 = summary.get("physical_package_volume_total_m3")
    row.blocking_json = json.dumps(preview.get("blocking_reasons") or [],
                                   ensure_ascii=False)


@excel_router.get("/loading/excel/parse-sessions/{session_id}")
def get_parse_session(session_id: str, request: Request, db: Session = Depends(get_db)):
    row = db.get(CargoParseSession, session_id)
    if not row:
        raise HTTPException(status_code=404, detail={"code": "SESSION_NOT_FOUND",
                                                     "message": "解析记录不存在"})
    return envelope(request, {**_session_payload(row),
                              "preview": json.loads(row.preview_json or "{}")})


@excel_router.get("/loading/excel/parse-sessions")
def list_parse_sessions(request: Request, file_id: str | None = None,
                        customer_id: str | None = None, limit: int = 20,
                        db: Session = Depends(get_db)):
    query = db.query(CargoParseSession)
    if file_id:
        query = query.filter(CargoParseSession.file_id == file_id)
    if customer_id:
        query = query.filter(CargoParseSession.customer_id == customer_id)
    rows = query.order_by(desc(CargoParseSession.created_at)).limit(max(1, min(limit, 100))).all()
    return envelope(request, [_session_payload(row) for row in rows])
