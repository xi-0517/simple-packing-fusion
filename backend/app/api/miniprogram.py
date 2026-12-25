"""微信小程序专用适配路由（增量、隔离、只读优先）。

本模块只做两件事：
  1. 官方通用装箱模板的列表/详情/下载（返回真实 XLSX 字节，SHA-256 可校验）；
  2. 模板填写说明（字段来自正式模板实际表头，不编造）。

红线：
  - 不触碰装箱 Engine、Validator、客户规则、权威柜型、历史箱单、生产 DB；
  - 公共通用模板允许未登录下载；专用模板一律不在此模块暴露；
  - 不暴露服务器绝对路径或内部目录结构；下载文件名经安全清洗；
  - 模板文件内容逐字节来自已交付的正式文件，服务端不重写、不生成。

来源与追溯：
  模板文件随仓库分发，服务端副本位于 app/resources/miniprogram/templates/。
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from app.api.common import envelope

miniprogram_router = APIRouter(prefix="/miniprogram")

_TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "resources" / "miniprogram" / "templates"

# 官方通用模板注册表。字段口径来自正式模板表头与生产解析实测（见最终报告）。
_GENERAL_TEMPLATE = {
    "template_id": "general_packing_import_v1",
    "template_name": "通用装箱导入模板（四列）",
    "template_type": "GENERAL",
    "template_version": "v1",
    "file_name": "通用装箱导入模板_四列.xlsx",
    "purpose": "简易智能装箱通用货物资料录入；填写后上传，由现有 Excel 解析器识别并标准化。",
    "fields": [
        {"column": "A", "header": "包装名称", "required": True, "note": "货物/包装品名，勿留空"},
        {"column": "B", "header": "尺寸", "required": True, "note": "长*宽*高，单位 mm，例如 1150*1150*820"},
        {"column": "C", "header": "每箱毛重", "required": True, "note": "每箱毛重，单位 kg，纯数字"},
        {"column": "D", "header": "件数", "required": True, "note": "物理包装件数，纯数字"},
    ],
    "sheet_name": "装箱清单",
    "sha256": "751290f285f4c6bfa8e845a3b121c625a5e2299e523b3274e6972d8204094b0d",
    "status": "ACTIVE",
    "created_at": "2026-11-30",
    "updated_at": "2026-11-30",
}

_SAFE_NAME = re.compile(r"^[A-Za-z0-9_\-\.\u4e00-\u9fff]+$")


def _template_path(entry: dict) -> Path:
    return _TEMPLATE_DIR / entry["file_name"]


def _template_meta(entry: dict, *, include_sha: bool = True) -> dict:
    path = _template_path(entry)
    size = path.stat().st_size if path.exists() else None
    out = {
        "template_id": entry["template_id"],
        "template_name": entry["template_name"],
        "template_type": entry["template_type"],
        "template_version": entry["template_version"],
        "file_name": entry["file_name"],
        "file_format": "XLSX",
        "file_size": size,
        "purpose": entry["purpose"],
        "fields": entry["fields"],
        "sheet_name": entry["sheet_name"],
        "status": entry["status"],
        "created_at": entry["created_at"],
        "updated_at": entry["updated_at"],
    }
    if include_sha:
        out["file_sha256"] = entry["sha256"]
    return out


@miniprogram_router.get("/templates")
def list_templates(request: Request):
    """官方通用模板列表。只返回通用模板，专用模板不进入公共列表。"""
    return envelope(request, {"templates": [_template_meta(_GENERAL_TEMPLATE)]})


@miniprogram_router.get("/templates/{template_id}")
def get_template(template_id: str, request: Request):
    if template_id != _GENERAL_TEMPLATE["template_id"]:
        raise HTTPException(status_code=404, detail={"code": "TEMPLATE_NOT_FOUND"})
    return envelope(request, _template_meta(_GENERAL_TEMPLATE))


@miniprogram_router.get("/templates/{template_id}/instructions")
def template_instructions(template_id: str, request: Request):
    """填写说明：字段与正式模板表头一致，不编造字段。"""
    if template_id != _GENERAL_TEMPLATE["template_id"]:
        raise HTTPException(status_code=404, detail={"code": "TEMPLATE_NOT_FOUND"})
    instructions = [
        "工作表名称固定为「装箱清单」，请勿修改工作表名称、表头文字与列顺序。",
        "包装名称：填写货物或包装品名，必填。",
        "尺寸：按「长*宽*高」填写，单位 mm（毫米），例如 1150*1150*820；必填。",
        "每箱毛重：填写每箱毛重，单位 kg（千克），只填数字；必填。",
        "件数：填写物理包装件数，只填数字；必填。",
        "四个字段均为必填；留空的单元格不会进入装箱计算。",
        "请勿删除或新增列；请勿修改表头，否则解析器可能无法识别。",
        "填写完成后保存为 .xlsx，回到小程序上传即可进入识别与人工确认。",
    ]
    return envelope(request, {
        "template_id": template_id,
        "instructions": instructions,
        "fields": _GENERAL_TEMPLATE["fields"],
    })


@miniprogram_router.get("/templates/{template_id}/download")
def download_template(template_id: str):
    """下载真实官方模板文件。公共通用模板无需登录；内容为字节一致的已交付文件。"""
    if template_id != _GENERAL_TEMPLATE["template_id"]:
        raise HTTPException(status_code=404, detail={"code": "TEMPLATE_NOT_FOUND"})
    path = _template_path(_GENERAL_TEMPLATE)
    if not path.is_file():
        raise HTTPException(status_code=500, detail={"code": "TEMPLATE_FILE_MISSING"})
    content = path.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    if digest != _GENERAL_TEMPLATE["sha256"]:
        # 内容与发布记录不一致时拒绝下发，避免静默篡改。
        raise HTTPException(status_code=500, detail={"code": "TEMPLATE_SHA_MISMATCH"})
    name = _GENERAL_TEMPLATE["file_name"]
    if not _SAFE_NAME.match(name):
        raise HTTPException(status_code=500, detail={"code": "TEMPLATE_NAME_UNSAFE"})
    from urllib.parse import quote
    headers = {
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name),
        "X-Template-Sha256": digest,
        "X-Template-Version": _GENERAL_TEMPLATE["template_version"],
        "Cache-Control": "no-store",
    }
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=headers,
    )
