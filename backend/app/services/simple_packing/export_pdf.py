"""A3 landscape PDF report for the simple packing result.

The layout deliberately mirrors the professional loading report
(``services/loading/export_service.build_pdf_report``): same A3 landscape page,
same navy header band, same "N 页 / 状态 / 免责" footer, same PyMuPDF writer and
the same SVG -> JPEG embedding of the three views.  What it does *not* do is
import that module: the professional report pulls in the customer rule chain and
the analysis diagrams, and this module has to stay isolated from both.

Everything printed here comes from the result dict the solver returned.  The PDF
never re-opens the uploaded workbook and never recomputes a number, so a report
cannot disagree with the screen it was exported from.
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import Any

import fitz  # PyMuPDF

from .rules import (
    MODULE_ID,
    PACKAGE_REASONS,
    RULE_VERSION,
    UPPER_LOAD_TOLERANCE_KG,
)

A3_LANDSCAPE = (1190.55, 841.89)  # points, 420 x 297 mm

#: Same fallback chain as the professional report: a real CJK face when the
#: machine has one, PyMuPDF's built-in ``china-s`` when it does not.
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
HAIRLINE = (0.84, 0.88, 0.92)

#: Characters the CJK text font has no glyph, spelled out rather than dropped --
#: PyMuPDF draws a hollow box instead of substituting a face, and a filled box in
#: a report reads as a corrupted number.  Same table as the professional export.
_GLYPH_FALLBACK = {
    "m²": "平方米", "m³": "立方米",
    "²": "2", "³": "3",
    "•": "·", "㎡": "平方米",
    "\u00a0": " ", "\u200b": "",
}

_PRIMARY_TEXT = {
    "GEOMETRY_FEASIBLE": "GEOMETRY_FEASIBLE · 几何可行",
    "CONDITIONAL": "CONDITIONAL · 条件性（有未装或未确认项）",
    "INFEASIBLE": "INFEASIBLE · 不可行",
}
_FILL_TEXT = {
    "FILL_COMPLETE": "FILL_COMPLETE · 全部装入",
    "UNPLACED": "UNPLACED · 有货物未装入",
}
_BALANCE_TEXT = {
    "WEIGHT_BALANCED": "WEIGHT_BALANCED · 在已批准容差内",
    "BALANCE_THRESHOLD_UNSET": "BALANCE_THRESHOLD_UNSET · 未设业务容差，仅报数值",
    "WEIGHT_IMBALANCED": "WEIGHT_IMBALANCED · 超出已批准容差",
    "UNKNOWN_WEIGHT": "UNKNOWN_WEIGHT · 含未知重量，无法判断",
}
_STACK_TEXT = {
    "STACKING_WEIGHT_LIMIT_OK": "STACKING_WEIGHT_LIMIT_OK · 全部垛满足 25 kg 规则",
    "STACKING_WEIGHT_LIMIT_BLOCKED": "STACKING_WEIGHT_LIMIT_BLOCKED · 存在被规则拒绝的叠放",
}
_EVIDENCE_TEXT = {
    "declared_stackable": "箱单声明可堆码",
    "dimension_only": "仅按尺寸（未声明顶载）",
    "none": "无支撑证据",
}


# ---------------------------------------------------------------------------
# text and page primitives
# ---------------------------------------------------------------------------
def _safe(text: Any) -> str:
    value = str(text if text is not None else "").replace("\x00", "")
    for bad, good in _GLYPH_FALLBACK.items():
        value = value.replace(bad, good)
    return value


def _clip(text: Any, limit: int) -> str:
    value = _safe(text)
    return value if len(value) <= limit else value[: max(limit - 1, 1)] + "…"


def _text(page: fitz.Page, point: tuple[float, float], text: Any,
          size: float = 10, color=GRAPHITE) -> None:
    page.insert_text(point, _safe(text), fontsize=size, color=color, fontname=FONT_NAME)


def _right(page: fitz.Page, x_right: float, y: float, text: Any,
           size: float = 9, color=GRAPHITE) -> None:
    page.insert_textbox(fitz.Rect(x_right - 520, y - size, x_right, y + 6),
                        _safe(text), fontsize=size, color=color,
                        fontname=FONT_NAME, align=2)


def _wrap(page: fitz.Page, rect: fitz.Rect, text: Any, size: float = 8,
          color=GRAPHITE, align: int = 0) -> float:
    """Draw wrapped text in ``rect``; returns the height actually consumed."""
    result = page.insert_textbox(rect, _safe(text), fontsize=size, color=color,
                                 fontname=FONT_NAME, align=align)
    # insert_textbox returns a negative number when the text did not fit.
    return rect.height if result is None or result < 0 else rect.height - result


def _new_page(doc: fitz.Document) -> fitz.Page:
    page = doc.new_page(width=A3_LANDSCAPE[0], height=A3_LANDSCAPE[1])
    if os.path.exists(FONT_PATH):
        try:
            page.insert_font(fontname=FONT_NAME, fontfile=FONT_PATH)
        except Exception:  # noqa: BLE001 - a missing face must not kill the report
            pass
    return page


def _header(page: fitz.Page, title: str, subtitle: str, result: dict,
            page_no: int, draft: bool) -> None:
    width = page.rect.width
    if draft:
        subtitle = "DRAFT · 预览 · " + subtitle
    page.draw_rect(fitz.Rect(0, 0, width, 64), color=None, fill=NAVY)
    page.draw_rect(fitz.Rect(0, 64, width, 68), color=None, fill=AMBER)
    _text(page, (32, 28), title, 17, WHITE)
    _text(page, (32, 48), subtitle, 9, (0.78, 0.83, 0.89))
    _right(page, width - 32, 28, f"结果编号：{result.get('result_id') or '—'}", 9, WHITE)
    _right(page, width - 32, 48,
           f"{MODULE_ID} · {result.get('rule_version') or RULE_VERSION}", 8,
           (0.78, 0.83, 0.89))
    _text(page, (32, page.rect.height - 12), f"简易智能装箱报告 · 第 {page_no} 页", 8, MUTED)


def _footer(page: fitz.Page, index: int, total: int, status: dict, draft: bool) -> None:
    width, height = page.rect.width, page.rect.height
    page.draw_line(fitz.Point(32, height - 28), fitz.Point(width - 32, height - 28),
                   color=HAIRLINE, width=0.6)
    verdict = _PRIMARY_TEXT.get(str(status.get("primary")), str(status.get("primary") or "—"))
    _text(page, (32, height - 42), f"状态：{verdict}", 8, AMBER)
    _right(page, width - 32, height - 42, f"第 {index} / {total} 页", 8, MUTED)
    _right(page, width - 32, height - 12,
           "25 kg 为规划规则，不代表包装承压能力 · 未验证海运绑扎与抗倾覆 · 单位 mm / kg", 8, MUTED)
    if draft:
        _text(page, (width / 2 - 40, height - 12), "DRAFT · 预览", 9, AMBER)


def _svg_to_jpeg(svg: str, scale: float = 1.4, quality: int = 86) -> bytes:
    """Rasterise the deterministic SVG the viewer also shows.

    ``diagrams.render_view`` already returns a fixed, self-contained SVG, so the
    PDF and the screen cannot diverge: both are pictures of the same placement
    data.  Same approach as the professional report.
    """
    if not svg or "<svg" not in svg:
        raise ValueError("empty or invalid SVG")
    document = fitz.open(stream=svg.encode("utf-8"), filetype="svg")
    page = document[0]
    pixmap = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
    return pixmap.tobytes("jpg", jpg_quality=quality)


def _pct(value: Any) -> str:
    try:
        return f"{float(value) * 100:.1f}%"
    except (TypeError, ValueError):
        return "—"


def _num(value: Any, digits: int = 1, dash: str = "—") -> str:
    if value is None or value == "":
        return dash
    try:
        return f"{float(value):,.{digits}f}"
    except (TypeError, ValueError):
        return dash


# ---------------------------------------------------------------------------
# table helper
# ---------------------------------------------------------------------------
def _table(workbook_page: fitz.Page, columns: list[tuple[str, float]],
           rows: list[list[Any]], y: float, *, row_height: float = 20,
           size: float = 7) -> float:
    """Draw a navy header plus zebra rows; returns the y after the last row."""
    x = 32
    for label, width in columns:
        workbook_page.draw_rect(fitz.Rect(x, y, x + width, y + row_height),
                                color=None, fill=NAVY)
        _text(workbook_page, (x + 4, y + row_height - 6), label, size, WHITE)
        x += width
    y += row_height
    for row in rows:
        x = 32
        for (label, width), value in zip(columns, row):
            workbook_page.draw_rect(fitz.Rect(x, y, x + width, y + row_height),
                                    color=HAIRLINE, fill=None)
            _text(workbook_page, (x + 4, y + row_height - 6), value, size, GRAPHITE)
            x += width
        y += row_height
    return y


def _table_pages(doc: fitz.Document, *, title: str, subtitle: str, result: dict,
                 columns: list[tuple[str, float]], rows: list[list[Any]],
                 start_page: int, draft: bool, rows_per_page: int = 26,
                 row_height: float = 20, size: float = 7,
                 footer_note: str | None = None,
                 note_title: str | None = None,
                 note_rows: list[str] | None = None) -> int:
    """Paginate one table; returns the next free page number."""
    total = max(1, (len(rows) + rows_per_page - 1) // rows_per_page)
    page_no = start_page
    for page_index in range(total):
        page = _new_page(doc)
        _header(page, title, f"{subtitle} · 第 {page_index + 1}/{total} 页",
                result, page_no, draft)
        chunk = rows[page_index * rows_per_page:(page_index + 1) * rows_per_page]
        y = _table(page, columns, chunk, 90.0, row_height=row_height, size=size)
        if footer_note:
            _text(page, (32, y + 10), footer_note, 8, MUTED)
            y += 24
        if not rows:
            _text(page, (32, 96), "（无记录）", 9, MUTED)
        # A short table leaves half a page blank.  Use it for the support chains,
        # which are the part a reviewer actually needs to check the 25 kg rule.
        if page_index == total - 1 and note_rows:
            y += 16
            _text(page, (32, y), note_title or "附加说明", 11, NAVY)
            y += 20
            for line in note_rows[:16]:
                _text(page, (32, y), _clip(line, 130), 8.5, GRAPHITE)
                y += 17
        page_no += 1
    return page_no


# ---------------------------------------------------------------------------
# pages
# ---------------------------------------------------------------------------
def _overview_page(doc: fitz.Document, result: dict, name: str,
                   created: str, draft: bool) -> None:
    container = result.get("container") or {}
    request = result.get("request") or {}
    status = result.get("status") or {}
    summary = result.get("summary") or {}
    verification = result.get("verification") or {}
    floor_diagnosis = result.get("floor_diagnosis") or {}
    layout_mode = str(result.get("layout_mode") or "stack")
    flat_layout = layout_mode == "flat"
    layer_layout = layout_mode == "layer"
    shared_layout = layout_mode == "shared"
    layout_label = (
        "共同承压分层满铺（大底面货跨放多件同高顶面，按接触面积分摊重量）"
        if shared_layout
        else "分层满铺（先铺满柜底，剩余货物逐层叠放）" if layer_layout
        else "平铺排列（全部单层，不叠放）" if flat_layout
        else "成垛叠放（可一件承托多件）"
    )

    page = _new_page(doc)
    _header(page, "装箱方案总览", "SIMPLE PACKING SUMMARY · 装满优先 / 重量平衡 / 一件承托多件",
            result, 1, draft)

    _text(page, (32, 104), name, 22, NAVY)
    _text(page, (32, 130),
          f"状态：{_PRIMARY_TEXT.get(str(status.get('primary')), str(status.get('primary') or '—'))}",
          12, AMBER if status.get("primary") != "GEOMETRY_FEASIBLE" else GRAPHITE)
    _text(page, (32, 150),
          f"柜型：{container.get('code') or '—'} · {container.get('name') or ''}"
          f"    申请柜量：{request.get('container_count')}    已用：{summary.get('containers_used')}"
          f"    生成时间：{created}", 10, MUTED)

    unplaced_count = summary.get("unplaced_packages") or 0
    cards = [
        ("柜型", f"{container.get('code') or '—'} · {_clip(container.get('name') or '', 16)}", ""),
        ("内部尺寸", f"{_num(container.get('internal_length_mm'), 0)} × "
                     f"{_num(container.get('internal_width_mm'), 0)} × "
                     f"{_num(container.get('internal_height_mm'), 0)} mm", ""),
        ("门洞 / 可用高度", f"{_num(container.get('door_width_mm'), 0)} × "
                            f"{_num(container.get('door_height_mm'), 0)} / "
                            f"{_num(container.get('height_limit_mm'), 0)} mm", ""),
        ("已装 / 清单", f"{summary.get('placed_packages', 0)} / {summary.get('total_packages', 0)} 件", ""),
        ("装入率（按件）", _pct(summary.get("package_fill_rate")), ""),
        ("未装件数", f"{unplaced_count} 件", ""),
        ("重量 已装 / 清单", f"{_num(summary.get('placed_weight_kg'))} / "
                             f"{_num(summary.get('total_weight_kg'))} kg", ""),
        ("体积利用率", _pct(summary.get("volume_utilization")), ""),
        ("底板利用率", _pct(summary.get("floor_utilization")), ""),
        ("垛位 / 多件垛", f"{summary.get('stack_count', 0)} / "
                          f"{summary.get('multi_package_stack_count', 0)} 个", ""),
        ("最大层数", f"{summary.get('max_layer_count', 0)} 层", ""),
        ("重量平衡", str(status.get("balance") or "—"),
         _BALANCE_TEXT.get(str(status.get("balance")), "")),
    ]

    x0, y0, cw, ch, gap = 32, 168, 270, 56, 12
    for index, (label, value, note) in enumerate(cards):
        column, row = index % 4, index // 4
        x, y = x0 + column * (cw + gap), y0 + row * (ch + gap)
        page.draw_rect(fitz.Rect(x, y, x + cw, y + ch), color=HAIRLINE, fill=LIGHT)
        _text(page, (x + 12, y + 17), label, 8, MUTED)
        _text(page, (x + 12, y + 35), _clip(value, 36), 9.5, GRAPHITE)
        if note:
            _text(page, (x + 12, y + 49), _clip(note, 36), 7, MUTED)

    y = y0 + 3 * (ch + gap) + 12
    page.draw_line(fitz.Point(32, y), fitz.Point(page.rect.width - 32, y),
                   color=HAIRLINE, width=0.6)
    y += 20
    _text(page, (32, y), "本次装箱规则", 12, NAVY)
    y += 20
    rules = [
        (f"排列方式：{layout_label}；"
         "装满优先：先比实际装入件数，再比未装件数，不为好看的空间利用率少装。"),
        f"叠放重量：一件下层货物承托的上方全部货物累计重量 ≤ 下层自重 + "
        f"{UPPER_LOAD_TOLERANCE_KG:.0f}.0 kg（绝对差值，不是百分比）。",
        "一件承托多件：上层货件必须完整落在下层顶面内、彼此不重叠，整垛以实际外廓占位。",
        "重量平衡：在装入件数相同的候选之间比较纵向/横向分布；未配置业务容差时不下「已平衡」结论。",
    ]
    for line in rules:
        _wrap(page, fitz.Rect(32, y - 10, page.rect.width - 32, y + 6), f"· {line}", 9, GRAPHITE)
        y += 17

    y += 6
    _text(page, (32, y), "执行结果", 12, NAVY)
    y += 18
    verdicts = [
        f"装载：{_FILL_TEXT.get(str(status.get('fill')), str(status.get('fill') or '—'))}",
        f"叠放重量：{_STACK_TEXT.get(str(status.get('stacking_weight')), str(status.get('stacking_weight') or '—'))}",
        f"重量平衡：{_BALANCE_TEXT.get(str(status.get('balance')), str(status.get('balance') or '—'))}",
        f"独立校验：几何违规 {len(verification.get('geometry_violations') or [])} 项，"
        f"重量规则违规 {len(verification.get('weight_rule_violations') or [])} 项，"
        f"覆盖 {verification.get('checked_packages', 0)} 件",
    ]
    if floor_diagnosis:
        floor_note = (
            ("分层模式（含共同承压）下底面积超过柜底属正常，靠多层叠放解决"
             if floor_diagnosis.get("floor_area_exceeded") else "未超柜底面积")
            if (layer_layout or shared_layout)
            else ("平铺超出柜底，无法单层全装" if floor_diagnosis.get("floor_area_exceeded")
                  else "未超柜底面积")
        )
        verdicts.append(
            f"底面积：需 {_num(floor_diagnosis.get('required_floor_m2'), 2)} / "
            f"可用 {_num(floor_diagnosis.get('available_floor_m2'), 2)} 平方米；" + floor_note
        )
    for line in verdicts:
        _text(page, (32, y), _clip(line, 96), 9, GRAPHITE)
        y += 16

    messages = status.get("messages") or []
    if messages:
        y += 6
        _text(page, (32, y), "提示与限制", 12, NAVY)
        y += 18
        for item in messages[:5]:
            level = str(item.get("level") or "info")
            colour = RED if level == "error" else (AMBER if level == "warning" else GRAPHITE)
            _wrap(page, fitz.Rect(32, y - 10, page.rect.width - 32, y + 8),
                  f"[{level}] {item.get('message')}", 8.5, colour)
            y += 16

    containers_payload = result.get("containers") or []
    if containers_payload:
        y += 8
        _text(page, (32, y), "各柜装载与平衡", 12, NAVY)
        columns = [("柜", 34), ("件数", 60), ("重量kg", 90), ("体积率", 80),
                   ("底板率", 80), ("重心 X/Y mm", 170), ("左右差kg", 110),
                   ("左右差%", 100), ("柜状态", 252)]
        rows = []
        for load in containers_payload[:4]:
            balance = load.get("balance") or {}
            rows.append([
                str(int(load.get("index") or 0) + 1),
                str(load.get("placed_packages") or 0),
                _num(load.get("mass_kg")),
                _pct(load.get("volume_utilization")),
                _pct(load.get("floor_utilization")),
                f"{_num(balance.get('cg_x_mm'), 0)} / {_num(balance.get('cg_y_mm'), 0)}",
                _num(balance.get("left_right_difference_kg")),
                _pct(balance.get("left_right_difference_percent")),
                _clip(load.get("balance_status") or "—", 32),
            ])
        y = _table(page, columns, rows, y + 12, row_height=18, size=8)
        if len(containers_payload) > 4:
            _text(page, (32, y + 8),
                  f"其余 {len(containers_payload) - 4} 柜见逐件位置清单中的柜号列。", 8, MUTED)
            y += 20

    variants = result.get("candidate_variants") or []
    if variants:
        chosen = next((item for item in variants if item.get("selected")), None)
        detail = (f"选中：{chosen.get('variant')} · 装入 {chosen.get('placed_package_count')} 件"
                  f" · 用柜 {chosen.get('containers_used')}" if chosen else "无选中方案")
        _wrap(page, fitz.Rect(32, y + 4, page.rect.width - 32, y + 24),
              f"候选方案 {len(variants)} 组（先比装入件数，再比平衡键）；{detail}。", 8.5, NAVY)

    unplaced = result.get("unplaced") or []
    if unplaced:
        y2 = max(y + 34, 700)
        _text(page, (32, y2), f"未装货物（{len(unplaced)} 件，原因见「未装货物」页）", 11, RED)
        y2 += 17
        for item in unplaced[:3]:
            reason = PACKAGE_REASONS.get(str(item.get("reason")), str(item.get("reason") or ""))
            _text(page, (32, y2), _clip(f"· {item.get('package_id')} — {reason}", 110), 8.5, GRAPHITE)
            y2 += 15
        if len(unplaced) > 3:
            _text(page, (32, y2), f"… 其余 {len(unplaced) - 3} 件见「未装货物」页。", 8.5, MUTED)


def _views_page(doc: fitz.Document, result: dict, draft: bool) -> None:
    views = result.get("views") or {}
    if not views:
        return
    container = result.get("container") or {}
    page = _new_page(doc)
    _header(page, "空间视图 · SPATIAL VIEWS",
            f"TOP / SIDE / END · 柜号 {int(result.get('views_container_index') or 0) + 1}",
            result, 2, draft)

    placements = [
        item for item in (result.get("placements") or [])
        if int(item.get("container_index") or 0) == int(result.get("views_container_index") or 0)
    ]
    _text(page, (32, 84),
          f"{container.get('code') or ''} 内尺寸 "
          f"{_num(container.get('internal_length_mm'), 0)} × "
          f"{_num(container.get('internal_width_mm'), 0)} × "
          f"{_num(container.get('internal_height_mm'), 0)} mm · 本柜 {len(placements)} 件 · "
          f"坐标原点为柜门内侧左角",
          8.5, MUTED)

    # The SVGs are 1400 x 914 (ratio 1.53).  A frame with a different ratio lets
    # ``keep_proportion`` shrink the drawing to the shorter side, which left the
    # top view sitting in a third of its box on the first draft.  Every frame
    # below keeps that ratio, so the picture fills it edge to edge.
    layout = [
        ("top", "TOP 俯视图（柜门在左）", fitz.Rect(32, 104, 582, 464)),
        ("side", "SIDE 纵向侧视图", fitz.Rect(600, 104, 1150, 464)),
        ("end", "END 端面视图", fitz.Rect(32, 494, 470, 780)),
    ]
    for key, label, rect in layout:
        svg = views.get(key)
        if not svg:
            continue
        _text(page, (rect.x0, rect.y0 - 6), label, 10, NAVY)
        page.draw_rect(rect, color=HAIRLINE, fill=None)
        try:
            jpeg = _svg_to_jpeg(svg, 1.0, 82)
            inner = fitz.Rect(rect.x0 + 2, rect.y0 + 2, rect.x1 - 2, rect.y1 - 2)
            page.insert_image(inner, stream=jpeg, keep_proportion=True)
        except Exception as exc:  # noqa: BLE001 - an unreadable SVG must not lose the page
            _text(page, (rect.x0 + 8, rect.y0 + 20), f"视图渲染失败：{exc}", 9, RED)

    # The empty fourth cell is used to say what the drawings do and do not prove,
    # rather than leaving a hole where a picture would normally sit.
    note_x, note_y = 604, 500
    note = fitz.Rect(note_x, note_y, 1150, 770)
    page.draw_rect(note, color=HAIRLINE, fill=LIGHT)
    _text(page, (note_x + 16, note_y + 24), "看图须知", 11, NAVY)
    lines = [
        "俯视图自柜门方向看入，左侧为柜门，横向为柜宽，纵向为柜长。",
        "侧视图沿柜长方向投影，可读出各垛的高度与层数。",
        "端面视图自柜门正对柜内，可读出左右分布与门洞通过情况。",
        "图中每个色块是一件货物，坐标来自 placements，未做任何美化或近似；",
        "色块之间留白是真实剩余空间，不是排版间距。",
        "本图只证明几何摆放与叠放关系：包装承压、绑扎、抗滑移未验证。",
    ]
    y = note_y + 46
    for line in lines:
        _wrap(page, fitz.Rect(note_x + 16, y - 10, note_x + 530, y + 8), f"· {line}", 8.5, GRAPHITE)
        y += 22


def _stacks_page(doc: fitz.Document, result: dict, draft: bool) -> int:
    stacks = result.get("stacks") or []
    columns = [("垛号", 50), ("柜", 28), ("底层货物", 90), ("上层货物", 170),
               ("层", 28), ("底层kg", 52), ("上方累计kg", 66), ("差值kg", 50),
               ("允许上限kg", 68), ("垛高mm", 56), ("垛外廓mm", 104),
               ("放置 X/Y mm", 96), ("支撑证据", 96), ("提示", 122)]
    # 1076 pt across, inside the 1126 pt printable width: no column runs off
    # the right edge the way the first draft's 1174 pt table did.
    rows = []
    for stack in stacks:
        footprint = stack.get("stack_footprint_mm") or []
        placement = stack.get("placement") or {}
        rows.append([
            stack.get("stack_id") or "",
            str(int(stack.get("container_index") or 0) + 1),
            _clip(stack.get("base_package_id"), 12),
            _clip("、".join(stack.get("upper_package_ids") or []) or "—", 30),
            str(stack.get("layer_count") or ""),
            _num(stack.get("lower_weight_kg")),
            _num(stack.get("upper_total_weight_kg")),
            _num(stack.get("weight_difference_kg")),
            _num(stack.get("weight_limit_kg")),
            _num(stack.get("stack_height_mm"), 0),
            f"{_num(footprint[0], 0)}×{_num(footprint[1], 0)}" if len(footprint) >= 2 else "—",
            f"{_num(placement.get('x'), 0)} / {_num(placement.get('y'), 0)}",
            _EVIDENCE_TEXT.get(str(stack.get("support_evidence")), str(stack.get("support_evidence") or "—")),
            _clip("；".join(stack.get("warnings") or []) or "—", 26),
        ])
    chains = []
    for stack in stacks[:16]:
        base = stack.get("base_package_id")
        upper = "、".join(stack.get("upper_package_ids") or []) or "无"
        chains.append(
            f"{stack.get('stack_id')}：{base}（自重 {_num(stack.get('lower_weight_kg'))} kg）"
            f" → 承托 {upper}；上方累计 {_num(stack.get('upper_total_weight_kg'))} kg"
            f" ≤ 上限 {_num(stack.get('weight_limit_kg'))} kg，"
            f"余量 {_num(stack.get('weight_margin_kg'))} kg"
        )
    return _table_pages(
        doc, title="垛结构与一件承托多件 · STACK DETAIL",
        subtitle="每垛的上方累计重量与允许上限", result=result,
        columns=columns, rows=rows, start_page=3, draft=draft,
        row_height=28, size=8,
        footer_note="允许上限 = 底层货物自重 + 25.0 kg；差值为负表示上方累计低于底层自重。"
                    "「仅按尺寸」表示箱单未声明可堆码与顶载，承压状态待确认。",
        note_title="支撑链逐垛复核", note_rows=chains,
    )


def _rejections_page(doc: fitz.Document, result: dict, draft: bool, start: int) -> int:
    rejections = result.get("stacking_rejections") or []
    if not rejections:
        return start
    columns = [("上层货物", 120), ("拟放承托件", 130), ("上方累计kg", 110),
               ("允许上限kg", 110), ("规则上限kg", 110), ("说明", 546)]
    rows = [[
        _clip(item.get("package_id"), 16),
        _clip(item.get("candidate_support"), 16),
        _num(item.get("upper_total_weight_kg")),
        _num(item.get("limit_kg")),
        _num(item.get("rule_limit_kg")),
        _clip(item.get("message"), 78),
    ] for item in rejections]
    next_page = _table_pages(
        doc, title="叠放重量拒绝记录 · STACKING REFUSALS",
        subtitle="几何放得下但超过 25 kg 规则的组合", result=result,
        columns=columns, rows=rows, start_page=start, draft=draft,
        footer_note="这些组合未进入方案，相关货物已改为单独成垛或另寻承托件；"
                    "记录在此是为了回答「为什么这两件没有叠在一起」。",
    )
    return next_page


def _shared_page(doc: fitz.Document, result: dict, draft: bool, start: int) -> int:
    bridges = result.get("shared_loads") or []
    if not bridges:
        return start
    columns = [("柜", 32), ("上层货物", 110), ("承托件", 110),
               ("接触面积m²", 100), ("接触占比", 90), ("分摊kg", 90),
               ("垫高与提示", 594)]
    rows: list[list] = []
    for bridge in bridges:
        placement = bridge.get("placement") or {}
        lift = bridge.get("lift") or {}
        position = (f"X{_num(placement.get('x'), 0)} Y{_num(placement.get('y'), 0)} "
                    f"Z{_num(placement.get('z'), 0)} · "
                    f"{_num(placement.get('length_mm'), 0)}×{_num(placement.get('width_mm'), 0)}")
        lift_text = (
            f"垫高 {lift.get('package_id')} → {lift.get('rested_on')} "
            f"z={_num(lift.get('to', {}).get('z'), 0)}；" if lift else ""
        )
        for index, support in enumerate(bridge.get("support_split") or []):
            rows.append([
                str(int(bridge.get("container_index") or 0) + 1),
                _clip(bridge.get("package_id"), 16) if index == 0 else "",
                _clip(support.get("package_id"), 16),
                _num(support.get("contact_m2"), 3),
                _pct(support.get("contact_ratio")),
                _num(support.get("share_kg")),
                _clip(lift_text + position, 82),
            ])
    return _table_pages(
        doc, title="共同承压明细 · SHARED LOAD AREA SPLIT",
        subtitle="大底面货跨放多件同高顶面，重量按接触面积分摊后逐件复核 25 kg",
        result=result, columns=columns, rows=rows, start_page=start, draft=draft,
        footer_note="承托面必须同高、连续且完整覆盖上层底面；每件承托件及其上方链路"
                    "均按「上方累计 ≤ 自重 + 25.0 kg」复核。多件共同受力、包装承压与"
                    "现场绑扎需人工确认，本方案仅为条件可行。",
    )


def _placements_page(doc: fitz.Document, result: dict, draft: bool, start: int) -> int:
    names = {item.get("package_id"): item.get("cargo_name")
             for item in (result.get("packages") or [])}
    base = {item.get("package_id"): item.get("weight_semantics_label")
            for item in (result.get("packages") or [])}
    columns = [("柜", 32), ("垛号", 56), ("层", 32), ("货物编号", 150),
               ("品名", 210), ("X mm", 60), ("Y mm", 60), ("Z mm", 60),
               ("摆放尺寸 mm", 150), ("旋转", 42), ("重量kg", 62),
               ("重量口径", 150), ("承托件", 122)]
    rows = []
    for item in result.get("placements") or []:
        package_id = item.get("cargo_id")
        rows.append([
            str(int(item.get("container_index") or 0) + 1),
            item.get("stack_id") or "—",
            str(int(item.get("tier") or 0) + 1),
            _clip(package_id, 20),
            _clip(names.get(package_id) or "—", 30),
            _num(item.get("x"), 0), _num(item.get("y"), 0), _num(item.get("z"), 0),
            f"{_num(item.get('length_mm'), 0)}×{_num(item.get('width_mm'), 0)}×{_num(item.get('height_mm'), 0)}",
            "是" if item.get("rotated") else "否",
            _num(item.get("planning_mass_kg")),
            _clip(base.get(package_id) or item.get("mass_basis") or "—", 20),
            _clip("、".join(item.get("support_below") or []) or "地面", 18),
        ])
    return _table_pages(
        doc, title="逐件位置清单 · PLACEMENT DETAIL",
        subtitle="坐标原点为柜门内侧左角，X 沿柜长、Y 沿柜宽、Z 向上", result=result,
        columns=columns, rows=rows, start_page=start, draft=draft,
    )


def _unplaced_page(doc: fitz.Document, result: dict, draft: bool, start: int) -> int:
    unplaced = result.get("unplaced") or []
    if not unplaced:
        return start
    columns = [("货物编号", 150), ("品名", 240), ("原因代码", 220),
               ("说明", 516)]
    rows = [[
        _clip(item.get("package_id"), 20),
        _clip(item.get("cargo_name"), 34),
        str(item.get("reason") or ""),
        _clip(PACKAGE_REASONS.get(str(item.get("reason")), item.get("message") or ""), 76),
    ] for item in unplaced]
    return _table_pages(
        doc, title="未装货物 · UNPLACED",
        subtitle="未装原因逐条列出，不为了装满而违反边界或承压规则", result=result,
        columns=columns, rows=rows, start_page=start, draft=draft,
    )


# ---------------------------------------------------------------------------
# public
# ---------------------------------------------------------------------------
def build_pdf(result: dict, *, name: str | None = None, draft: bool = True) -> bytes:
    """Render the whole report; the result dict is the only input."""
    created = datetime.now().isoformat(timespec="seconds")
    container = result.get("container") or {}
    title = name or f"{container.get('code') or '装箱'} 装箱方案"

    doc = fitz.open()
    _overview_page(doc, result, title, created, draft)
    _views_page(doc, result, draft)
    next_page = _stacks_page(doc, result, draft)
    next_page = _rejections_page(doc, result, draft, next_page)
    next_page = _shared_page(doc, result, draft, next_page)
    next_page = _unplaced_page(doc, result, draft, next_page)
    _placements_page(doc, result, draft, next_page)

    status = result.get("status") or {}
    total = doc.page_count
    for index, page in enumerate(doc, start=1):
        _footer(page, index, total, status, draft)

    payload = doc.tobytes()
    doc.close()
    return payload


__all__ = ["build_pdf"]
