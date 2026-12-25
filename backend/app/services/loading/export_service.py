"""PNG/ZIP/PDF export built from the same canonical plan and SVG renderers.

Every image is normally rendered from the deterministic SVG string produced by
``diagrams.py`` / ``analysis_diagrams.py``: PyMuPDF is the local SVG rasteriser
and PDF writer, so exports work without a headless browser or network service.

``decode_capture`` lives here because the lab report reuses the same decoder
(one magic-number whitelist, one size cap) rather than growing a second one.
"""

from __future__ import annotations

import base64
import binascii
import io
import json
import os
import zipfile
from datetime import datetime
from typing import Any

import fitz  # PyMuPDF

from .analysis_diagrams import ANALYSIS_VIEWS, render_analysis
from .condition_library import describe_same_size
from .container_specs import ContainerProfile
from .diagrams import render_view
from .solver import Placement
from .weight import compute_balance

VIEWS = ("isometric", "top", "end", "side", "front")
VIEW_LABELS = {
    "isometric": "ISO 等轴三维",
    "top": "TOP 俯视图",
    "end": "FRONT 前视图",
    "front": "FRONT 前视图",
    "side": "SIDE 侧视图",
}
ANALYSIS_LABELS = {
    "cg_plan": "重心空间定位",
    "cg_height": "重心高度定位",
    "left_right": "左右重量分布",
    "front_back": "前后重量分布",
    "zones": "纵向分区重量",
}
A3_LANDSCAPE = (1190.55, 841.89)  # points, 420 x 297 mm
from app.services.fonts import find_cjk_font as _find_cjk_font

FONT_PATH = _find_cjk_font() or r"C:\Windows\Fonts\simhei.ttf"
FONT_NAME = "msyh" if os.path.exists(FONT_PATH) else "china-s"

NAVY = (0.043, 0.122, 0.227)
AMBER = (0.851, 0.467, 0.024)
GRAPHITE = (0.2, 0.255, 0.333)
MUTED = (0.392, 0.455, 0.533)
LIGHT = (0.945, 0.965, 0.984)
WHITE = (1, 1, 1)
RED = (0.725, 0.11, 0.11)


def svg_to_png(svg: str, scale: int = 2) -> bytes:
    """Rasterise an SVG at an integer scale; rejects empty/invalid SVG."""
    if not svg or "<svg" not in svg:
        raise ValueError("empty or invalid SVG")
    document = fitz.open(stream=svg.encode("utf-8"), filetype="svg")
    page = document[0]
    pixmap = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
    return pixmap.tobytes("png")


def svg_to_jpeg(svg: str, scale: float = 1.5, quality: int = 86) -> bytes:
    """Compact raster for PDF embedding (the standalone PNG export stays lossless)."""
    if not svg or "<svg" not in svg:
        raise ValueError("empty or invalid SVG")
    document = fitz.open(stream=svg.encode("utf-8"), filetype="svg")
    page = document[0]
    pixmap = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
    return pixmap.tobytes("jpg", jpg_quality=quality)


def svg_to_pdf_page(svg: str) -> fitz.Document:
    """Open an SVG as a one-page PDF document (used for vector-safe checks)."""
    return fitz.open(stream=svg.encode("utf-8"), filetype="svg")


def _view_svg(view: str, placements: list[Placement], container: ContainerProfile,
              plan: dict, show_cg: bool, draft: bool) -> str:
    return render_view(view, placements, container, status=plan.get("status"),
                       unplaced=(plan.get("solve") or {}).get("unplaced") or [],
                       show_cg=show_cg, draft=draft,
                       strategy=plan.get("strategy"))


def make_view_exports(plan: dict, placements: list[Placement], container: ContainerProfile,
                      *, show_cg: bool = True, draft: bool = False,
                      png_scale: int = 2) -> dict[str, dict[str, bytes | str]]:
    output: dict[str, dict[str, bytes | str]] = {}
    for view in ("isometric", "top", "end", "side", "front"):
        svg = _view_svg(view, placements, container, plan, show_cg, draft)
        output[view] = {"svg": svg, "png": svg_to_png(svg, png_scale)}
    return output


def make_analysis_exports(plan: dict, placements: list[Placement], container: ContainerProfile,
                          *, draft: bool = False, png_scale: int = 2) -> dict[str, dict[str, bytes | str]]:
    output: dict[str, dict[str, bytes | str]] = {}
    for kind in ANALYSIS_VIEWS:
        svg = render_analysis(kind, placements, container, status=plan.get("status"), draft=draft)
        output[kind] = {"svg": svg, "png": svg_to_png(svg, png_scale)}
    return output


#: Characters the CJK text font has no glyph for.  PyMuPDF draws a hollow box
#: rather than substituting a fallback face, so "14.46 m²" came out as "14.46 m□"
#: on a page whose whole point was that number -- and "•" as an empty square in
#: front of every warning.  Spelled out instead of dropped: an area in 平方米
#: reads unambiguously, while a deleted superscript reads as a typo.
_GLYPH_FALLBACK = {
    "m²": "平方米", "m³": "立方米",
    "²": "2", "³": "3",
    "•": "·", "㎡": "平方米",
    "\u00a0": " ", "\u200b": "",
}


def _safe(text: Any) -> str:
    value = str(text or "").replace("\x00", "")
    for bad, good in _GLYPH_FALLBACK.items():
        value = value.replace(bad, good)
    return value


def _insert_text(page: fitz.Page, point: tuple[float, float], text: Any,
                 size: float = 10, color=GRAPHITE, font: str = FONT_NAME) -> None:
    page.insert_text(point, _safe(text), fontsize=size, color=color, fontname=font)


def _right_text(page: fitz.Page, x_right: float, y: float, text: Any,
                size: float = 9, color=GRAPHITE) -> None:
    page.insert_textbox(fitz.Rect(x_right - 500, y - size, x_right, y + 6),
                        _safe(text), fontsize=size, color=color, fontname=FONT_NAME, align=2)


def _new_page(doc: fitz.Document) -> fitz.Page:
    page = doc.new_page(width=A3_LANDSCAPE[0], height=A3_LANDSCAPE[1])
    if os.path.exists(FONT_PATH):
        try:
            page.insert_font(fontname=FONT_NAME, fontfile=FONT_PATH)
        except Exception:
            pass
    return page


def _header(page: fitz.Page, title: str, subtitle: str, plan: dict,
            name: str, created_at: str | None, page_no: int, draft: bool) -> None:
    width = page.rect.width
    if draft:
        subtitle = "DRAFT · 预览 · " + subtitle
    page.draw_rect(fitz.Rect(0, 0, width, 64), color=None, fill=NAVY)
    page.draw_rect(fitz.Rect(0, 64, width, 68), color=None, fill=AMBER)
    _insert_text(page, (32, 28), title, 17, WHITE)
    _insert_text(page, (32, 48), subtitle, 9, (0.78, 0.83, 0.89))
    _right_text(page, width - 32, 28, f"方案编号：{_safe(plan.get('plan_id') or name)}", 9, WHITE)
    _right_text(page, width - 32, 48, f"生成时间：{created_at or datetime.now().isoformat(timespec='seconds')}",
                8, (0.78, 0.83, 0.89))
    page.draw_line(fitz.Point(32, page.rect.height - 28), fitz.Point(width - 32, page.rect.height - 28),
                   color=(0.84, 0.88, 0.92), width=0.6)
    _insert_text(page, (32, page.rect.height - 12),
                 f"智能装柜工程报告 · 第 {page_no} 页", 8, MUTED)
    _right_text(page, width - 32, page.rect.height - 12,
                "统计估算 · 非安全认证 · 单位 mm / kg", 8, MUTED)
    if draft:
        _insert_text(page, (width / 2 - 24, page.rect.height - 12), "DRAFT · 预览", 9, AMBER)


def _status_text(plan: dict) -> str:
    return {"FEASIBLE": "FEASIBLE · 可行", "CONDITIONAL": "CONDITIONAL · 条件性",
            "INFEASIBLE": "INVALID · 不可行", "NOT_ENOUGH_DATA": "NOT ENOUGH DATA · 数据不足",
            "PARTIAL": "PARTIAL · 部分装入", "SEARCH_INCOMPLETE": "SEARCH INCOMPLETE · 搜索未完成",
            }.get(plan.get("status"), str(plan.get("status") or "DRAFT"))


def _planned_mass(placement) -> float | None:
    """The mass a placement was planned with, not the gross field's occupant.

    A net-only manifest leaves ``gross_weight_kg`` empty on purpose; printing
    that field alone would show a dash for every carton in the report.
    """
    for name in ("planning_mass_kg", "gross_weight_kg", "net_weight_kg"):
        value = getattr(placement, name, None)
        if value is not None:
            return float(value)
    return None


def _insert_image(page: fitz.Page, png: bytes, rect: fitz.Rect) -> None:
    page.insert_image(rect, stream=png, keep_proportion=True)


#: 单张实景图上限（解码后字节）。1600×1000 的 JPEG 通常 150–400 KB；10 MB
#: 足够容纳高 DPI 截图，同时挡住误传整页 base64 或恶意大包。
MAX_CAPTURE_BYTES = 10 * 1024 * 1024


def decode_capture(data_url: str) -> bytes | None:
    """``data:image/jpeg;base64,...`` → 图片字节。非法输入返回 None。

    前端 ``SceneEngine.captureView()`` 直接给 dataURL，所以这里要剥前缀。
    不抛异常：一张图坏了不该让整份报告失败——报告可以没有照片，但不能因为
    一张坏图连表格都拿不到。
    """
    if not isinstance(data_url, str) or not data_url.strip():
        return None
    raw = data_url.strip()
    if raw.startswith("data:"):
        _, _, raw = raw.partition(",")
    try:
        payload = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        return None
    if not payload or len(payload) > MAX_CAPTURE_BYTES:
        return None
    # 只接受 PNG / JPEG 魔数，避免把任意字节塞进 PDF。
    if payload[:8] == b"\x89PNG\r\n\x1a\n" or payload[:3] == b"\xff\xd8\xff":
        return payload
    return None


def finalize_pdf(doc: fitz.Document) -> bytes:
    """收尾：字体子集化 + 压缩，然后出字节。

    为什么必须做：``insert_font(fontfile=simhei.ttf)`` 会把**整个** 9.7 MB
    字体嵌进 PDF，一份只有四页的报告因此变成 9.8 MB —— 邮件发不出去，客户端
    加载也慢。子集化后只保留实际用到的字形，同一份报告实测降到 46 KB，而中文
    仍可正常显示与复制。

    子集化失败不致命（内置 CJK 字体、异常字体都可能不支持）：退回原样输出，
    报告照发，只是文件大一点。
    """
    try:
        doc.subset_fonts()
        return doc.tobytes(garbage=4, deflate=True)
    except Exception:
        return doc.tobytes(deflate=True)


def build_pdf_report(plan: dict, placements: list[Placement], container: ContainerProfile,
                     *, name: str, customer_name: str | None = None,
                     source_file_name: str | None = None,
                     created_at: str | None = None, draft: bool = False) -> bytes:
    """Build an A3 landscape engineering report with real vector-derived images."""
    doc = fitz.open()
    balance = compute_balance(placements, container)
    created = created_at or datetime.now().isoformat(timespec="seconds")
    plan_id = _safe(plan.get("plan_id") or name)

    # Page 1 — overview.
    page = _new_page(doc)
    _header(page, "装柜方案总览", "CANONICAL PLAN SUMMARY", plan, name, created, 1, draft)
    _insert_text(page, (32, 108), _safe(name), 22, NAVY)
    _insert_text(page, (32, 134), f"状态：{_status_text(plan)}", 12,
                 AMBER if plan.get("status") == "CONDITIONAL" else GRAPHITE)
    _insert_text(page, (32, 156), f"客户：{_safe(customer_name or '—')}    来源：{_safe(source_file_name or '—')}",
                 10, MUTED)
    strategy = plan.get("strategy") or {}
    if strategy:
        if strategy.get("strategy_code") == "TWO_LAYER_WEIGHT_AWARE":
            layers = plan.get("layer_summary") or {}
            text = (
                "TWO_LAYER_WEIGHT_AWARE 智能双层重量优先：目标 2 层；大体积/大重量优先下层、轻小货物优先上层；"
                f"下层 {layers.get('bottom_count', 0)} 件/{float(layers.get('bottom_mass_kg') or 0):,.1f} kg；"
                f"上层 {layers.get('top_count', 0)} 件/{float(layers.get('top_mass_kg') or 0):,.1f} kg；"
                f"货垛 {layers.get('stack_count', 0)} 组；承压待确认 {layers.get('top_load_unverified_count', 0)} 项。"
                "未知顶载仅作几何试排，不构成承压合格。"
            )
        elif strategy.get("strategy_code") == "N_LAYER_CONSTRAINT_AWARE":
            layers = plan.get("layer_summary") or {}
            same_size = describe_same_size(strategy)
            text = (
                f"N_LAYER_CONSTRAINT_AWARE 原生多层约束求解：层数上限 {strategy.get('target_layers', 0)}；"
                "同底面积成链、重货在下、100% 支撑；"
                f"地面货垛 {layers.get('stack_count', 0)} 组（底层 {layers.get('bottom_count', 0)} 件/"
                f"{float(layers.get('bottom_mass_kg') or 0):,.1f} kg，上层 {layers.get('top_count', 0)} 件/"
                f"{float(layers.get('top_mass_kg') or 0):,.1f} kg）；同尺寸摞放：{same_size}；"
                f"承压待确认 {layers.get('top_load_unverified_count', 0)} 项。"
                "未知顶载仅作几何试排，不构成承压合格。"
            )
        else:
            text = (
                "ONE_SIDE_COMPACT 单侧集中式紧凑布局：目标侧 "
                f"{strategy.get('target_side', 'LEFT')}；主装载区 50%；弹性缓冲区 30%；"
                f"最小预留区 20%；扩展 {'开启' if strategy.get('allow_expansion') else '关闭'}；"
                f"实际扩展 {float(strategy.get('actual_expansion_width_mm') or 0):.0f} mm；右侧 20% 强制预留区不可侵入。"
            )
        _insert_text(page, (32, 176), text, 8, NAVY)
    summary = plan.get("summary") or {}
    quality = plan.get("quality") or {}
    gross_text = (f"{float(quality['total_gross_weight_kg']):,.1f} kg"
                  if quality.get("total_gross_weight_kg") is not None else "来源未声明")
    # "1 件" answers how many; the operator also needs which, because the one
    # left behind is the decision, not the count.
    unplaced_ids = [u.get("cargo_id") for u in (plan.get("solve") or {}).get("unplaced") or []]
    unplaced_text = f"{summary.get('unplaced_count', 0)} 件"
    if unplaced_ids:
        shown = "、".join(str(i) for i in unplaced_ids[:8])
        more = f" 等 {len(unplaced_ids)} 件" if len(unplaced_ids) > 8 else ""
        unplaced_text = f"{unplaced_text}（编号 {shown}{more}）"
    source_total = quality.get("source_weight_kg")
    net_total = quality.get("total_net_weight_kg")
    cards = [
        ("集装箱", f"{container.code} · {container.name}"),
        ("内部尺寸", f"{container.internal_length_mm} × {container.internal_width_mm} × {container.internal_height_mm} mm"),
        ("已装载 / 清单", f"{summary.get('placed_count', len(placements))} / {summary.get('package_count', '—')} 件"),
        ("未装载", unplaced_text),
        ("装柜总重量", f"{summary.get('total_mass_kg') or balance.total_mass_kg:,.1f} kg"),
        ("来源合计 / 明细净重", f"{'—' if source_total is None else source_total} / "
                              f"{'—' if net_total is None else net_total} kg"),
        ("明细毛重合计", gross_text),
        ("占用长度", f"{summary.get('occupied_length_mm', '—')} mm"),
        ("剩余长度（沿柜长一维估计）", f"{summary.get('remaining_length_mm', '—')} mm"),
        ("方案状态", _status_text(plan)),
    ]
    x0, y0, cw, ch = 32, 196, 260, 54
    for i, (label, value) in enumerate(cards):
        col, row = i % 4, i // 4
        x, y = x0 + col * (cw + 12), y0 + row * (ch + 12)
        page.draw_rect(fitz.Rect(x, y, x + cw, y + ch), color=(0.84, 0.88, 0.92), fill=LIGHT)
        _insert_text(page, (x + 12, y + 18), label, 8, MUTED)
        _insert_text(page, (x + 12, y + 38), value, 10, GRAPHITE)
    # Conditions belong on the signed page too.  A PDF that only says which
    # strategy ran leaves a hard stacking rule indistinguishable from a
    # preference, and a per-container rule indistinguishable from a global one.
    conditions = plan.get("conditions") or []
    scope = plan.get("conditions_scope") or {}
    condition_text = "、".join(
        str(item.get("name") or item.get("condition_id")) for item in conditions) or "无"
    if scope:
        applied = "、".join(scope.get("applied") or []) or "无"
        condition_text += f"；本柜（{scope.get('label', '—')}）实际执行：{applied}"
    _insert_text(page, (32, 352), f"本次启用条件：{condition_text}", 8, NAVY)
    density = plan.get("density") or {}
    if density.get("enabled"):
        _insert_text(page, (32, 370),
                     "密集排列为启发式排序（HEURISTIC）；剩余空间为二维底面估计，"
                     "不相连的空白区不得相加当作可用面积。", 8, MUTED)
    issue_lines = [i for i in (quality.get("issues") or []) if i.get("severity") in ("warning", "error")]
    # ``quality.issues`` is what the import step noticed about the data;
    # ``validation.findings`` is what is wrong with the plan.  This page used to
    # read only the former, so a plan whose badge said INVALID printed "无 warning
    # / error 级别质量提示" underneath it -- the report contradicting its own
    # verdict, on the one page a forwarder signs.
    seen = {(i.get("code"), i.get("message")) for i in issue_lines}
    for finding in (plan.get("validation") or {}).get("findings") or []:
        if finding.get("severity") not in ("warning", "error"):
            continue
        key = (finding.get("code"), finding.get("message"))
        if key in seen:
            continue
        seen.add(key)
        issue_lines.append(finding)
    # Errors first: the reason the plan was refused is not one line of twelve.
    issue_lines.sort(key=lambda i: 0 if i.get("severity") == "error" else 1)
    _insert_text(page, (32, 414), "质量与校验提示", 12, NAVY)
    y = 434
    for issue in issue_lines[:8]:
        _insert_text(page, (32, y), f"• [{issue.get('severity')}] {issue.get('code')} · {issue.get('message')}",
                     8, RED if issue.get("severity") == "error" else AMBER)
        y += 16
    if not issue_lines:
        _insert_text(page, (32, 434), "无 warning / error 级别质量提示。", 9, GRAPHITE)
    _insert_text(page, (32, 560), "说明：重心按每件货物均匀密度长方体几何中心估算；几何中心不是法规安全基准，"
                                  "偏移与左右/前后分布不能单独判定运输安全。", 9, MUTED)

    # Page 2 — four spatial views.
    page = _new_page(doc)
    _header(page, "空间视图 · SPATIAL VIEWS", "ISO / TOP / FRONT / SIDE · 同一份 placement 数据", plan, name, created, 2, draft)
    views = [("isometric", "ISO 等轴三维"), ("top", "TOP 俯视图"), ("end", "FRONT 前视图"), ("side", "SIDE 侧视图")]
    for index, (view, label) in enumerate(views):
        svg = _view_svg(view, placements, container, plan, True, draft)
        jpeg = svg_to_jpeg(svg, 1.5)
        col, row = index % 2, index // 2
        x, y = 32 + col * 565, 84 + row * 365
        _insert_text(page, (x, y + 12), label, 10, NAVY)
        _insert_image(page, jpeg, fitz.Rect(x, y + 18, x + 550, y + 350))

    # Page 3 — weight and CG analysis.
    page = _new_page(doc)
    _header(page, "重量与重心分析 · WEIGHT & CG", "CG 空间定位 / 左右 / 前后 / 纵向分区", plan, name, created, 3, draft)
    analysis = [
        ("cg_plan", "重心空间定位"), ("cg_height", "重心高度定位"),
        ("left_right", "左右重量分布"), ("front_back", "前后重量分布"),
        ("zones", "纵向分区重量"),
    ]
    positions = [(32, 84, 560, 330), (596, 84, 560, 330), (32, 430, 360, 330),
                 (404, 430, 360, 330), (776, 430, 380, 330)]
    for (kind, label), (x, y, w, h) in zip(analysis, positions):
        svg = render_analysis(kind, placements, container, status=plan.get("status"), draft=draft)
        jpeg = svg_to_jpeg(svg, 1.35)
        _insert_text(page, (x, y + 12), label, 10, NAVY)
        _insert_image(page, jpeg, fitz.Rect(x, y + 18, x + w, y + h))

    # Page 4+ — cargo detail, paginated.
    rows_per_page = 22
    columns = [("编号", 90), ("x", 55), ("y", 55), ("z", 55), ("摆放尺寸 mm", 150),
               ("层", 35), ("旋转", 45), ("规划质量 kg", 80), ("支撑", 120), ("告警", 340)]
    total_pages = max(1, (len(placements) + rows_per_page - 1) // rows_per_page)
    for page_index in range(total_pages):
        page = _new_page(doc)
        page_no = 4 + page_index
        _header(page, "货物明细 · CARGO DETAIL", f"第 {page_index + 1}/{total_pages} 页", plan, name, created, page_no, draft)
        x, y = 32, 94
        for label, width in columns:
            page.draw_rect(fitz.Rect(x, y, x + width, y + 20), color=None, fill=NAVY)
            _insert_text(page, (x + 4, y + 14), label, 7, WHITE)
            x += width
        y += 20
        for row in placements[page_index * rows_per_page:(page_index + 1) * rows_per_page]:
            values = [
                row.cargo_id, f"{row.x:.0f}", f"{row.y:.0f}", f"{row.z:.0f}",
                f"{row.length_mm:.0f}×{row.width_mm:.0f}×{row.height_mm:.0f}",
                str(row.tier + 1), "是" if row.rotated else "否",
                (f"{_planned_mass(row):.1f}" if _planned_mass(row) is not None else "—"),
                ", ".join(row.support_below) or "—", "; ".join(row.warnings) or "—",
            ]
            x = 32
            for (label, width), value in zip(columns, values):
                page.draw_rect(fitz.Rect(x, y, x + width, y + 20), color=(0.88, 0.91, 0.94), fill=None)
                _insert_text(page, (x + 4, y + 14), value, 7, GRAPHITE)
                x += width
            y += 20

    # Footer status on every page and page count.
    for index, page in enumerate(doc):
        _insert_text(page, (32, page.rect.height - 42), f"状态：{_status_text(plan)}", 8, AMBER)
        _right_text(page, page.rect.width - 32, page.rect.height - 42,
                    f"第 {index + 1} / {doc.page_count} 页", 8, MUTED)
    return finalize_pdf(doc)


def build_plan_summary(plan: dict, placements: list[Placement], container: ContainerProfile,
                       *, name: str) -> bytes:
    balance = compute_balance(placements, container)
    payload = {
        "plan_id": plan.get("plan_id") or name,
        "name": name,
        "status": plan.get("status"),
        "container": {
            "code": container.code,
            "name": container.name,
            "internal_length_mm": container.internal_length_mm,
            "internal_width_mm": container.internal_width_mm,
            "internal_height_mm": container.internal_height_mm,
            "door_width_mm": container.door_width_mm,
            "door_height_mm": container.door_height_mm,
            "max_payload_kg": container.max_payload_kg,
        },
        "summary": plan.get("summary") or {},
        "balance": {
            k: balance.to_dict()[k] for k in (
                "total_mass_kg", "cg_x_mm", "cg_y_mm", "cg_z_mm",
                "offset_x_from_mid_mm", "offset_y_from_centre_mm",
                "left_mass_kg", "right_mass_kg", "front_half_mass_kg",
                "back_half_mass_kg", "zones", "cg_method", "cg_is_estimated",
                "zone_method",
            )
        },
        "placements": [
            {
                "cargo_id": p.cargo_id, "x": p.x, "y": p.y, "z": p.z,
                "length_mm": p.length_mm, "width_mm": p.width_mm, "height_mm": p.height_mm,
                "rotated": p.rotated, "tier": p.tier,
                "gross_weight_kg": p.gross_weight_kg, "mass_basis": p.mass_basis,
                "support_below": p.support_below,
            }
            for p in placements
        ],
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")


def build_export_zip(plan: dict, placements: list[Placement], container: ContainerProfile,
                     *, name: str, draft: bool = False, created_at: str | None = None) -> bytes:
    views = make_view_exports(plan, placements, container, show_cg=True, draft=draft, png_scale=2)
    analysis = make_analysis_exports(plan, placements, container, draft=draft, png_scale=2)
    pdf = build_pdf_report(plan, placements, container, name=name, created_at=created_at, draft=draft)
    summary = build_plan_summary(plan, placements, container, name=name)
    root = "loading-plan-export"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for view in ("isometric", "top", "front", "side"):
            payload = views[view]
            file_key = {"isometric": "ISO", "top": "TOP", "front": "FRONT", "side": "SIDE"}[view]
            archive.writestr(f"{root}/views/{file_key}.svg", payload["svg"])
            archive.writestr(f"{root}/views/{file_key}.png", payload["png"])
        for kind, payload in analysis.items():
            archive.writestr(f"{root}/analysis/{kind}.svg", payload["svg"])
            archive.writestr(f"{root}/analysis/{kind}.png", payload["png"])
        archive.writestr(f"{root}/report/loading-report.pdf", pdf)
        archive.writestr(f"{root}/plan/plan-summary.json", summary)
        archive.writestr(f"{root}/README.txt",
                         "智能装柜工程导出\n"
                         "views/*.svg|png：四视图；analysis/*.svg|png：重量与重心图；\n"
                         "report/loading-report.pdf：A3 横向工程报告；\n"
                         "plan/plan-summary.json：方案、装箱位置与重心摘要。\n"
                         + ("DRAFT 预览文件，不得作为正式交付。\n" if draft else ""))
    return buffer.getvalue()
