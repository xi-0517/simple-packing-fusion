"""Deterministic SVG diagrams rendered from the canonical placement data.

Every diagram is code-drawn from the same placement JSON used by the text plan
and the validator -- never from a generative image model.  Views: top (length x
width), side (length x height), end (width x height), and an isometric
projection.  The drawings are to scale (or state the scale), include the
container outline, front/door labels, axes, units, package IDs, a stable colour
legend, dimension lines and a status badge.  Unplaced packages are not drawn as
loaded; an invalid / conditional plan is watermarked.

The renderer deliberately uses a small, fixed visual system (deep navy, white,
graphite, amber and cyan) so that the same package has the same colour in every
view and repeated runs are byte-for-byte deterministic.
"""

from __future__ import annotations

import hashlib
import math
from xml.sax.saxutils import escape

from .container_specs import ContainerProfile
from . import weight_semantics as wsem
from .solver import Placement
from .weight import WeightBalance, compute_balance

# ------------------------------------------------------------------ design system
NAVY = "#0B1F3A"
NAVY_2 = "#132A4A"
GRAPHITE = "#334155"
MUTED = "#64748B"
LINE = "#D7E0EA"
GRID = "#E5EBF2"
BG = "#F3F6FA"
WHITE = "#FFFFFF"
AMBER = "#D97706"
AMBER_SOFT = "#FEF3C7"
CYAN = "#0E7490"
RED = "#B91C1C"
RED_SOFT = "#FEE2E2"
GREEN = "#15803D"
GREEN_SOFT = "#DCFCE7"
FONT = "'Segoe UI','Microsoft YaHei','Noto Sans SC',Arial,sans-serif"

PALETTE = [
    "#2A6F97", "#0E7490", "#D97706", "#B45309", "#2F6F4E",
    "#7C3AED", "#9A3412", "#1D3557", "#475569", "#0369A1",
    "#4D7C0F", "#A21CAF",
]

STATUS_META = {
    "FEASIBLE": ("FEASIBLE · 可行", GREEN, GREEN_SOFT),
    "CONDITIONAL": ("CONDITIONAL · 条件性", AMBER, AMBER_SOFT),
    "INFEASIBLE": ("INVALID · 不可行", RED, RED_SOFT),
    "NOT_ENOUGH_DATA": ("NOT ENOUGH DATA · 数据不足", MUTED, "#E2E8F0"),
    # Part of the cargo is inside and part is not: that is a different picture
    # from "invalid", and neither is a delivery.
    "PARTIAL": ("PARTIAL · 部分装入", AMBER, AMBER_SOFT),
    "SEARCH_INCOMPLETE": ("SEARCH INCOMPLETE · 搜索未完成", MUTED, "#E2E8F0"),
}
WATERMARK_TEXT = {
    "INFEASIBLE": "INVALID / DRAFT",
    "CONDITIONAL": "DRAFT / CONDITIONAL",
    "NOT_ENOUGH_DATA": "NOT ENOUGH DATA",
    "PARTIAL": "PARTIAL / DRAFT",
    "SEARCH_INCOMPLETE": "SEARCH INCOMPLETE / DRAFT",
}


def _esc(text) -> str:
    return escape(str(text), {'"': "&quot;", "'": "&apos;"})


def _n(value: float | None, digits: int = 0) -> str:
    if value is None:
        return "—"
    if digits <= 0:
        return f"{value:.0f}"
    return f"{value:.{digits}f}".rstrip("0").rstrip(".")


def _color_map(placements: list[Placement]) -> dict[str, str]:
    """Stable colour per cargo ID, identical in every view of the same plan."""
    ids = sorted({p.cargo_id for p in placements})
    return {cid: PALETTE[i % len(PALETTE)] for i, cid in enumerate(ids)}


def _shade(hex_color: str, factor: float) -> str:
    hex_color = hex_color.lstrip("#")
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (0, 2, 4))
    if factor >= 0:
        r = int(r + (255 - r) * factor)
        g = int(g + (255 - g) * factor)
        b = int(b + (255 - b) * factor)
    else:
        r = int(r * (1 + factor))
        g = int(g * (1 + factor))
        b = int(b * (1 + factor))
    return f"#{r:02x}{g:02x}{b:02x}"


def _text(x: float, y: float, content, size: int = 12, fill: str = GRAPHITE,
          anchor: str = "start", weight: int | None = None, extra: str = "") -> str:
    weight_attr = f' font-weight="{weight}"' if weight else ""
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" '
            f'text-anchor="{anchor}"{weight_attr}{extra}>{_esc(content)}</text>')


def _line(x1, y1, x2, y2, stroke=NAVY, width=1, dash=None) -> str:
    dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
    return (f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
            f'stroke="{stroke}" stroke-width="{width}"{dash_attr}/>')


def _arrow_defs(prefix: str) -> str:
    return (
        f'<defs>'
        f'<marker id="{prefix}-arrow" viewBox="0 0 10 10" refX="9" refY="5" '
        f'markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        f'<path d="M0,0 L10,5 L0,10 z" fill="{GRAPHITE}"/></marker>'
        f'<pattern id="{prefix}-hatch" width="6" height="6" patternUnits="userSpaceOnUse" '
        f'patternTransform="rotate(45)"><line x1="0" y1="0" x2="0" y2="6" '
        f'stroke="{AMBER}" stroke-width="1.2" opacity="0.65"/></pattern>'
        f'</defs>'
    )


def _dim_h(x1: float, x2: float, y: float, label: str, prefix: str) -> str:
    return (
        f'<line x1="{x1:.1f}" y1="{y:.1f}" x2="{x2:.1f}" y2="{y:.1f}" '
        f'stroke="{GRAPHITE}" stroke-width="1" marker-start="url(#{prefix}-arrow)" '
        f'marker-end="url(#{prefix}-arrow)"/>'
        f'<line x1="{x1:.1f}" y1="{y - 5:.1f}" x2="{x1:.1f}" y2="{y + 5:.1f}" stroke="{GRAPHITE}"/>'
        f'<line x1="{x2:.1f}" y1="{y - 5:.1f}" x2="{x2:.1f}" y2="{y + 5:.1f}" stroke="{GRAPHITE}"/>'
        + _text((x1 + x2) / 2, y - 7, label, 11, GRAPHITE, "middle", 600)
    )


def _dim_v(x: float, y1: float, y2: float, label: str, prefix: str) -> str:
    return (
        f'<line x1="{x:.1f}" y1="{y1:.1f}" x2="{x:.1f}" y2="{y2:.1f}" '
        f'stroke="{GRAPHITE}" stroke-width="1" marker-start="url(#{prefix}-arrow)" '
        f'marker-end="url(#{prefix}-arrow)"/>'
        f'<line x1="{x - 5:.1f}" y1="{y1:.1f}" x2="{x + 5:.1f}" y2="{y1:.1f}" stroke="{GRAPHITE}"/>'
        f'<line x1="{x - 5:.1f}" y1="{y2:.1f}" x2="{x + 5:.1f}" y2="{y2:.1f}" stroke="{GRAPHITE}"/>'
        + _text(x - 8, (y1 + y2) / 2, label, 11, GRAPHITE, "middle", 600,
                f' transform="rotate(-90 {x - 8:.1f} {(y1 + y2) / 2:.1f})"')
    )


def _status_badge(status: str | None, x: float, y: float, width: int = 236) -> list[str]:
    label, color, soft = STATUS_META.get(status or "", (status or "DRAFT", MUTED, "#E2E8F0"))
    return [
        f'<rect x="{x}" y="{y}" width="{width}" height="38" rx="19" fill="{soft}" '
        f'stroke="{color}" stroke-width="1.2"/>',
        f'<circle cx="{x + 18}" cy="{y + 19}" r="5" fill="{color}"/>',
        _text(x + 32, y + 24, label, 12, color, "start", 600),
    ]


def _header(title: str, subtitle: str, status: str | None, width: int,
            placements: list[Placement], container: ContainerProfile,
            view_label: str) -> list[str]:
    total_mass = sum(wsem.mass_of(p) or 0 for p in placements)
    parts = [
        f'<rect x="0" y="0" width="{width}" height="104" fill="{NAVY}"/>',
        f'<rect x="0" y="98" width="{width}" height="6" fill="{AMBER}"/>',
        _text(56, 42, title, 22, WHITE, "start", 700),
        _text(56, 72, subtitle, 12, "#C7D2E1"),
        _text(width - 56, 36, container.code, 15, WHITE, "end", 700),
        _text(width - 56, 58, f"{container.internal_length_mm}×{container.internal_width_mm}×"
                              f"{container.internal_height_mm} mm", 11, "#C7D2E1", "end"),
        _text(width - 56, 78, f"{view_label} · 共 {len(placements)} 件 · {total_mass:,.1f} kg",
              11, "#C7D2E1", "end"),
    ]
    parts.extend(_status_badge(status, 56, 112))
    return parts


def _legend(placements: list[Placement], colors: dict[str, str], unplaced: list[dict],
            y: float, width: int, prefix: str) -> tuple[list[str], float]:
    """Return legend SVG and the y coordinate after it."""
    parts = [
        _line(56, y - 14, width - 56, y - 14, LINE, 1),
        _text(56, y + 4, "图例 / LEGEND", 11, NAVY, "start", 700),
    ]
    entries: list[tuple[str, str, bool, int]] = []
    placed_tiers = {p.cargo_id: p.tier for p in placements}
    for cid in sorted(colors):
        entries.append((cid, colors[cid], False, placed_tiers.get(cid, 0)))
    for item in unplaced:
        entries.append((str(item.get("cargo_id")), RED, True, 0))
    entries.sort(key=lambda e: (e[2], e[0]))
    columns = 5 if len(entries) > 12 else 4
    col_width = (width - 112) / columns
    row_height = 22
    for index, (cid, color, is_unplaced, tier) in enumerate(entries):
        row, col = divmod(index, columns)
        x = 56 + col * col_width
        cy = y + 24 + row * row_height
        parts.append(f'<rect x="{x:.1f}" y="{cy - 9:.1f}" width="12" height="12" rx="2" '
                     f'fill="{color}" stroke="{NAVY}" stroke-width="0.6"/>')
        label = f"{cid} · 未装载" if is_unplaced else (f"{cid} · L{tier + 1}" if tier else cid)
        parts.append(_text(x + 18, cy + 1, label, 10, RED if is_unplaced else GRAPHITE))
    rows = math.ceil(len(entries) / columns) if entries else 0
    # The note used to share the header line and landed on top of the last
    # legend column once the legend filled five columns.  It gets its own line
    # below the entries now, and the returned height grows with it.
    parts.append(_text(width - 56, y + 24 + rows * row_height,
                       "颜色稳定映射 · 斜纹/缩进 = 堆码上层 · 各视图一致", 10, MUTED, "end"))
    return parts, y + 40 + rows * row_height


def _watermark(width: int, height: int, status: str | None, draft: bool = False) -> str:
    if not draft:
        return ""
    label = WATERMARK_TEXT.get(status or "", "DRAFT")
    if not label:
        return ""
    color = RED if status == "INFEASIBLE" else AMBER if status == "CONDITIONAL" else MUTED
    return (
        f'<g opacity="0.16" pointer-events="none">'
        f'<text x="{width / 2:.0f}" y="{height / 2:.0f}" text-anchor="middle" '
        f'font-size="64" font-weight="800" fill="{color}" letter-spacing="6" '
        f'transform="rotate(-16 {width / 2:.0f} {height / 2:.0f})">{label}</text></g>'
    )


def _unplaced_banner(unplaced: list[dict], x: float, y: float, width: float) -> tuple[list[str], float]:
    if not unplaced:
        return [], 0.0
    ids = "、".join(str(item.get("cargo_id")) for item in unplaced[:18])
    more = f" 等 {len(unplaced)} 件" if len(unplaced) > 18 else ""
    height = 46 if len(unplaced) <= 18 else 62
    parts = [
        f'<rect x="{x:.1f}" y="{y:.1f}" width="{width:.1f}" height="{height}" rx="6" '
        f'fill="{RED_SOFT}" stroke="{RED}" stroke-width="1"/>',
        _text(x + 14, y + 20, f"未装载 {len(unplaced)} 件：{ids}{more}", 11, RED, "start", 700),
        _text(x + 14, y + 38, "以下图示只绘制已放置的包装；未装载件不得当作已装柜。", 10, RED),
    ]
    return parts, height


def _scale_bar(x: float, y: float, scale: float, prefix: str) -> list[str]:
    """Draw a 1 m or 2 m scale bar for the current mm->px scale."""
    metres = 1 if scale >= 0.25 else 2 if scale >= 0.08 else 5
    length = metres * 1000 * scale
    return [
        _line(x, y, x + length, y, GRAPHITE, 2),
        _line(x, y - 5, x, y + 5, GRAPHITE, 1.5),
        _line(x + length, y - 5, x + length, y + 5, GRAPHITE, 1.5),
        _text(x + length / 2, y - 8, f"{metres} m", 10, GRAPHITE, "middle", 600),
    ]


def _cg_cross(cx: float, cy: float, color: str = MUTED, size: float = 9) -> list[str]:
    return [
        f'<line x1="{cx - size:.1f}" y1="{cy:.1f}" x2="{cx + size:.1f}" y2="{cy:.1f}" '
        f'stroke="{color}" stroke-width="1.4"/>',
        f'<line x1="{cx:.1f}" y1="{cy - size:.1f}" x2="{cx:.1f}" y2="{cy + size:.1f}" '
        f'stroke="{color}" stroke-width="1.4"/>',
        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="2.2" fill="{WHITE}" stroke="{color}" stroke-width="1.2"/>',
    ]


def _cg_top(balance: WeightBalance, ox: float, oy: float, scale: float) -> list[str]:
    if balance.cg_x_mm is None or balance.cg_y_mm is None:
        return []
    cx = ox + balance.cg_x_mm * scale
    cy = oy + balance.cg_y_mm * scale
    gx = ox + balance.container_center_x_mm * scale
    gy = oy + balance.container_center_y_mm * scale
    dx = balance.offset_x_from_mid_mm or 0
    dy = balance.offset_y_from_centre_mm or 0
    return [
        f'<g data-cg="true" data-cg-x="{balance.cg_x_mm:g}" data-cg-y="{balance.cg_y_mm:g}" '
        f'data-cg-z="{balance.cg_z_mm:g}">',
        _line(gx, gy, cx, cy, AMBER, 1.6, "6 4"),
        *_cg_cross(gx, gy, MUTED, 10),
        _text(gx + 8, gy - 8, "几何中心", 9, MUTED, "start", 600),
        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="9" fill="{WHITE}" opacity="0.95"/>',
        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="6" fill="{AMBER}" stroke="{WHITE}" stroke-width="1.4"/>',
        f'<title>整体重心 CGx={balance.cg_x_mm:.1f} mm, CGy={balance.cg_y_mm:.1f} mm, '
        f'CGz={balance.cg_z_mm:.1f} mm</title>',
        _text(cx + 13, cy - 10, "CG", 10, AMBER, "start", 800),
        _text(cx + 13, cy + 2, f"ΔX {dx:+.0f} / ΔY {dy:+.0f} mm", 8, GRAPHITE, "start", 600),
        "</g>",
    ]


def _cg_side(balance: WeightBalance, ox: float, floor_y: float, scale: float) -> list[str]:
    if balance.cg_x_mm is None or balance.cg_z_mm is None:
        return []
    cx = ox + balance.cg_x_mm * scale
    cy = floor_y - balance.cg_z_mm * scale
    gx = ox + balance.container_center_x_mm * scale
    gy = floor_y - balance.container_center_z_mm * scale
    return [
        f'<g data-cg="true" data-cg-x="{balance.cg_x_mm:g}" data-cg-z="{balance.cg_z_mm:g}">',
        _line(gx, gy, cx, cy, AMBER, 1.6, "6 4"),
        *_cg_cross(gx, gy, MUTED, 10),
        _line(cx, cy, cx, floor_y, AMBER, 1, "3 3"),
        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="9" fill="{WHITE}" opacity="0.95"/>',
        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="6" fill="{AMBER}" stroke="{WHITE}" stroke-width="1.4"/>',
        f'<title>整体重心 CGx={balance.cg_x_mm:.1f} mm, CGz={balance.cg_z_mm:.1f} mm</title>',
        _text(cx + 13, cy - 8, "CG", 10, AMBER, "start", 800),
        _text(cx + 13, cy + 4, f"CGz {balance.cg_z_mm:.0f} mm", 8, GRAPHITE, "start", 600),
        "</g>",
    ]


def _cg_end(balance: WeightBalance, ox: float, floor_y: float, scale: float) -> list[str]:
    if balance.cg_y_mm is None or balance.cg_z_mm is None:
        return []
    cx = ox + balance.cg_y_mm * scale
    cy = floor_y - balance.cg_z_mm * scale
    gx = ox + balance.container_center_y_mm * scale
    gy = floor_y - balance.container_center_z_mm * scale
    return [
        f'<g data-cg="true" data-cg-y="{balance.cg_y_mm:g}" data-cg-z="{balance.cg_z_mm:g}">',
        _line(gx, gy, cx, cy, AMBER, 1.6, "6 4"),
        *_cg_cross(gx, gy, MUTED, 10),
        _line(cx, cy, cx, floor_y, AMBER, 1, "3 3"),
        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="9" fill="{WHITE}" opacity="0.95"/>',
        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="6" fill="{AMBER}" stroke="{WHITE}" stroke-width="1.4"/>',
        f'<title>整体重心 CGy={balance.cg_y_mm:.1f} mm, CGz={balance.cg_z_mm:.1f} mm</title>',
        _text(cx + 13, cy - 8, "CG", 10, AMBER, "start", 800),
        "</g>",
    ]


def _cg_iso(balance: WeightBalance, project, container: ContainerProfile) -> list[str]:
    if balance.cg_x_mm is None:
        return []
    cx, cy = project(balance.cg_x_mm, balance.cg_y_mm or 0, balance.cg_z_mm or 0)
    gx, gy = project(container.internal_length_mm / 2,
                     container.internal_width_mm / 2,
                     container.internal_height_mm / 2)
    return [
        f'<g data-cg="true" data-cg-x="{balance.cg_x_mm:g}" data-cg-y="{balance.cg_y_mm:g}" '
        f'data-cg-z="{balance.cg_z_mm:g}">',
        _line(gx, gy, cx, cy, AMBER, 1.8, "7 5"),
        *_cg_cross(gx, gy, MUTED, 10),
        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="10" fill="{WHITE}" opacity="0.96"/>',
        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="7" fill="{AMBER}" stroke="{WHITE}" stroke-width="1.5"/>',
        f'<title>整体重心 CGx={balance.cg_x_mm:.1f} mm, CGy={balance.cg_y_mm or 0:.1f} mm, '
        f'CGz={balance.cg_z_mm or 0:.1f} mm</title>',
        _text(cx + 14, cy - 8, "CG", 10, AMBER, "start", 800),
        "</g>",
    ]


def _one_side_regions(ox: float, oy: float, length_px: float, width_px: float,
                      strategy: dict) -> list[str]:
    """Shade the three ONE_SIDE_COMPACT bands on the existing top projection."""
    regions = strategy.get("regions") or {}
    width_mm = float(strategy.get("width_mm") or 0)
    if not regions or width_mm <= 0:
        return []
    colors = {
        "left_main": ("#DBEAFE", "#2563EB", "A · 左侧主装载区 50%"),
        "buffer": ("#FFEDD5", "#F59E0B", "B · 弹性缓冲区 30%"),
        "right_reserved": ("#E2E8F0", "#64748B", "C · 右侧强制预留区 20%"),
    }
    out: list[str] = []
    for key in ("left_main", "buffer", "right_reserved"):
        region = regions.get(key)
        if not region:
            continue
        start = float(region["start_mm"]) / width_mm * width_px
        end = float(region["end_mm"]) / width_mm * width_px
        fill, stroke, label = colors[key]
        out.append(
            f'<g data-one-side-region="{key}" data-start-mm="{region["start_mm"]:g}" '
            f'data-end-mm="{region["end_mm"]:g}">'
            f'<rect x="{ox:.1f}" y="{oy + start:.1f}" width="{length_px:.1f}" '
            f'height="{end - start:.1f}" fill="{fill}" fill-opacity="0.50" '
            f'stroke="{stroke}" stroke-width="1.1" stroke-dasharray="6 3"/>'
            f'<text x="{ox + 10:.1f}" y="{oy + (start + end) / 2 + 4:.1f}" '
            f'fill="{stroke}" font-size="11" font-weight="700">{_esc(label)}</text>'
        )
        if key == "right_reserved":
            out.append(
                f'<text x="{ox + length_px - 12:.1f}" y="{oy + (start + end) / 2 + 4:.1f}" '
                f'fill="{stroke}" font-size="10" font-weight="700" text-anchor="end">LOCKED / 不侵入</text>'
            )
        out.append("</g>")
    return out


def _top_one_side_view(placements: list[Placement], container: ContainerProfile,
                       status: str | None, unplaced: list[dict], strategy: dict,
                       show_cg: bool = True, draft: bool = False) -> str:
    """Top view with the container head at the top and the doors at the bottom.

    Existing plans keep the length-horizontal top view; only the one-side
    strategy gets this rotated presentation so the operator's requested visual
    direction is unambiguous.
    """
    width, height = 1080, 1620
    colors = _color_map(placements)
    ox, oy = 190, 230
    max_w, max_h = 700, 1160
    scale = min(max_w / container.internal_width_mm, max_h / container.internal_length_mm)
    W = container.internal_width_mm * scale
    L = container.internal_length_mm * scale
    ox = 190 + (max_w - W) / 2
    oy = 220
    parts = _header("俯视图 · ONE_SIDE_COMPACT", "柜头在上 · 柜门在下 · 左壁在左 · 右壁在右 · 单位 mm",
                    status, width, placements, container, "单侧俯视")
    parts.append(f'<rect x="56" y="160" width="{width - 112}" height="{height - 260}" rx="10" '
                 f'fill="{WHITE}" stroke="{LINE}"/>')

    # Three width bands: A blue, B orange, C gray/locked.
    regions = strategy.get("regions") or {}
    band_meta = {
        "left_main": ("#DBEAFE", "#2563EB", "A · 50%"),
        "buffer": ("#FFEDD5", "#F59E0B", "B · 30%"),
        "right_reserved": ("#E2E8F0", "#64748B", "C · 20% LOCKED"),
    }
    width_mm = float(strategy.get("width_mm") or container.internal_width_mm)
    for key in ("left_main", "buffer", "right_reserved"):
        region = regions.get(key)
        if not region:
            continue
        x0 = ox + float(region["start_mm"]) / width_mm * W
        x1 = ox + float(region["end_mm"]) / width_mm * W
        fill, stroke, label = band_meta[key]
        parts.append(f'<rect x="{x0:.1f}" y="{oy:.1f}" width="{x1 - x0:.1f}" height="{L:.1f}" '
                     f'fill="{fill}" fill-opacity="0.60" stroke="{stroke}" stroke-width="1.2" '
                     f'stroke-dasharray="7 4" data-region="{key}"/>')
        parts.append(_text((x0 + x1) / 2, oy - 12, label, 9, stroke, "middle", 700))
        parts.append(_text((x0 + x1) / 2, oy + L + 18,
                           f"{float(region['ratio']) * 100:.0f}% · {float(region['end_mm']) - float(region['start_mm']):.0f} mm",
                           9, stroke, "middle"))

    # Grid and container outline.
    step = 1000
    x = 0
    while x <= container.internal_width_mm + 1:
        gx = ox + x * scale
        parts.append(_line(gx, oy, gx, oy + L, GRID, 0.75))
        if x and x % 1000 == 0:
            parts.append(_text(gx, oy + L + 40, f"{x / 1000:g}m", 8, MUTED, "middle"))
        x += step
    z = 0
    while z <= container.internal_length_mm + 1:
        gy = oy + z * scale
        parts.append(_line(ox, gy, ox + W, gy, GRID, 0.75))
        if z and z % 2000 == 0:
            parts.append(_text(ox - 10, gy + 3, f"{z / 1000:g}m", 8, MUTED, "end"))
        z += step
    parts.append(f'<rect x="{ox:.1f}" y="{oy:.1f}" width="{W:.1f}" height="{L:.1f}" '
                 f'fill="none" stroke="{NAVY}" stroke-width="2.4"/>')
    parts.append(_line(ox, oy, ox + W, oy, NAVY, 5))
    parts.append(_line(ox, oy + L, ox + W, oy + L, AMBER, 2.5, "7 5"))
    parts.append(_text(ox + W / 2, oy - 40, "柜头 / FRONT (x=0)", 12, NAVY, "middle", 700))
    parts.append(_text(ox + W / 2, oy + L + 62, "柜门 / DOORS", 12, AMBER, "middle", 700))
    parts.append(_text(ox - 26, oy + L / 2, "左壁 / LEFT", 10, "#2563EB", "middle", 700)
                 .replace("<text ", '<text transform="rotate(-90 %s %s)" ' % (ox - 26, oy + L / 2)))
    parts.append(_text(ox + W + 26, oy + L / 2, "右壁 / RIGHT", 10, "#64748B", "middle", 700)
                 .replace("<text ", '<text transform="rotate(90 %s %s)" ' % (ox + W + 26, oy + L / 2)))

    # Packages: display x = cross-container (y), display y = front-to-door (x).
    for p in sorted(placements, key=lambda q: (q.tier, q.x, q.y, q.cargo_id)):
        px = ox + p.y * scale
        py = oy + p.x * scale
        pw = p.width_mm * scale
        ph = p.length_mm * scale
        color = colors.get(p.cargo_id, PALETTE[0])
        parts.append(
            f'<g data-cargo-id="{_esc(p.cargo_id)}" data-x="{p.x:g}" data-y="{p.y:g}" '
            f'data-z="{p.z:g}" data-tier="{p.tier}" data-rotated="{str(p.rotated).lower()}">'
            f'<rect x="{px:.1f}" y="{py:.1f}" width="{pw:.1f}" height="{ph:.1f}" rx="2" '
            f'fill="{color}" fill-opacity="0.92" stroke="{WHITE}" stroke-width="1"/>'
        )
        if p.tier > 0:
            parts.append(f'<rect x="{px:.1f}" y="{py:.1f}" width="{pw:.1f}" height="{ph:.1f}" '
                         f'rx="2" fill="url(#top-hatch)" stroke="{AMBER}" stroke-width="1.4"/>')
        if pw >= 46 and ph >= 26:
            parts.append(_text(px + pw / 2, py + ph / 2 - 2, p.cargo_id, 10, WHITE, "middle", 700))
            parts.append(_text(px + pw / 2, py + ph / 2 + 11,
                               f"{p.width_mm:.0f}×{p.length_mm:.0f}", 8, WHITE, "middle"))
        if p.tier > 0:
            parts.append(_text(px + pw - 6, py + 11, f"T{p.tier + 1}", 8, "#FDE68A", "end", 700))
        parts.append("</g>")

    if show_cg:
        balance = compute_balance(placements, container)
        if balance.cg_x_mm is not None and balance.cg_y_mm is not None:
            cx = ox + balance.cg_y_mm * scale
            cy = oy + balance.cg_x_mm * scale
            parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="10" fill="{WHITE}" opacity="0.96"/>'
                         f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="7" fill="{AMBER}" stroke="{WHITE}" stroke-width="1.5"/>')
            parts.append(_text(cx + 14, cy - 8, "CG", 10, AMBER, "start", 800))

    parts.append(_dim_h(ox, ox + W, oy + L + 86, f"内宽 {container.internal_width_mm} mm", "top"))
    parts.append(_dim_v(ox - 60, oy, oy + L, f"内长 {container.internal_length_mm} mm", "top"))
    parts.append(_text(ox, oy + L + 150,
                       f"目标侧 {strategy.get('target_side', 'LEFT')} · "
                       f"扩展 {'ON' if strategy.get('allow_expansion') else 'OFF'} · "
                       f"实际扩展 {float(strategy.get('actual_expansion_width_mm') or 0):.0f} mm",
                       10, MUTED, "start"))
    if unplaced:
        parts.append(_text(ox + W, oy + L + 172,
                           f"未装载 {len(unplaced)} 件（详见方案）", 10, RED, "end", 700))
    parts.append(_watermark(width, height, status, draft))
    body = "".join(parts)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
            f'width="{width}" height="{height}" font-family="{FONT}" '
            f'data-view="top" data-one-side="true" data-status="{_esc(status or "")}" role="img">'
            f'<title>{_esc("单侧集中式俯视图")}</title>{_arrow_defs("top")}'
            f'<rect width="{width}" height="{height}" fill="{BG}"/>{body}</svg>')


def _top_view(placements: list[Placement], container: ContainerProfile,
              status: str | None, unplaced: list[dict], show_cg: bool = True,
              draft: bool = False, strategy: dict | None = None) -> str:
    width = 1400
    colors = _color_map(placements)
    canvas_x, canvas_y, max_w, max_h = 100, 190, 1200, 400
    scale = min(max_w / container.internal_length_mm, max_h / container.internal_width_mm)
    L = container.internal_length_mm * scale
    W = container.internal_width_mm * scale
    ox = canvas_x + (max_w - L) / 2
    oy = canvas_y + (max_h - W) / 2
    parts = _header("俯视图 · TOP VIEW", "箱体长×宽投影 · 箱头在左，箱门在右 · 单位 mm", status,
                    width, placements, container, "俯视")
    parts.append(f'<rect x="56" y="160" width="{width - 112}" height="470" rx="10" '
                 f'fill="{WHITE}" stroke="{LINE}"/>')

    # 1 m grid and ticks.
    step = 1000
    x = 0
    while x <= container.internal_length_mm + 1:
        gx = ox + x * scale
        parts.append(_line(gx, oy, gx, oy + W, GRID, 0.8))
        if x and x % 2000 == 0:
            parts.append(_text(gx, oy + W + 16, f"{x / 1000:g}m", 9, MUTED, "middle"))
        x += step
    y = 0
    while y <= container.internal_width_mm + 1:
        gy = oy + y * scale
        parts.append(_line(ox, gy, ox + L, gy, GRID, 0.8))
        if y and y % 1000 == 0:
            parts.append(_text(ox - 8, gy + 3, f"{y / 1000:g}m", 9, MUTED, "end"))
        y += step

    # Container body, front wall, door opening.
    parts.append(f'<rect x="{ox:.1f}" y="{oy:.1f}" width="{L:.1f}" height="{W:.1f}" '
                 f'fill="#FBFDFF" stroke="{NAVY}" stroke-width="2.2"/>')
    parts.append(_line(ox, oy, ox, oy + W, NAVY, 5))
    parts.append(_line(ox + L, oy, ox + L, oy + W, AMBER, 2.4, "7 5"))
    parts.append(_text(ox + 8, oy - 10, "箱头 / FRONT · x=0", 11, NAVY, "start", 700))
    parts.append(_text(ox + L - 8, oy - 10, "箱门 / DOORS", 11, AMBER, "end", 700))
    if strategy:
        code = strategy.get("strategy_code")
        if code == "ONE_SIDE_COMPACT":
            parts.extend(_one_side_regions(ox, oy, L, W, strategy))
            parts.append(_text(ox, oy - 28,
                               f"ONE_SIDE_COMPACT · {strategy.get('target_side', 'LEFT')} · "
                               f"扩展 {'ON' if strategy.get('allow_expansion') else 'OFF'}",
                               10, "#2563EB", "start", 700))
        elif code == "TWO_LAYER_WEIGHT_AWARE":
            parts.append(_text(ox, oy - 28,
                               "TWO_LAYER_WEIGHT_AWARE · 重货下层 / 轻货上层 · "
                               f"货垛 {strategy.get('layer_summary', {}).get('stack_count', '—')} 组 · "
                               "斜纹/缩进块 = 上层",
                               10, NAVY, "start", 700))

    # Packages.  A stacked package shares its support's footprint, so drawing
    # both at full size would hide the lower label.  The lower package is drawn
    # full-size with its label at the bottom edge; the upper package keeps an
    # exact dashed footprint outline and is drawn as a smaller inset block.
    stack_children: dict[str, list[str]] = {}
    for p in placements:
        for support in p.support_below:
            stack_children.setdefault(support, []).append(p.cargo_id)

    for p in sorted(placements, key=lambda q: (q.tier, q.cargo_id)):
        px = ox + p.x * scale
        py = oy + p.y * scale
        pw = p.length_mm * scale
        ph = p.width_mm * scale
        color = colors.get(p.cargo_id, PALETTE[0])
        parts.append(
            f'<g data-cargo-id="{_esc(p.cargo_id)}" data-x="{p.x:g}" data-y="{p.y:g}" '
            f'data-z="{p.z:g}" data-tier="{p.tier}" data-rotated="{str(p.rotated).lower()}">'
        )
        if p.tier == 0:
            parts.append(
                f'<rect x="{px:.1f}" y="{py:.1f}" width="{pw:.1f}" height="{ph:.1f}" rx="1.5" '
                f'fill="{color}" fill-opacity="0.92" stroke="{WHITE}" stroke-width="0.9"/>'
            )
            if stack_children.get(p.cargo_id):
                parts.append(_text(px + 4, py + ph - 4, p.cargo_id, 9, WHITE, "start", 700))
            elif pw >= 34 and ph >= 16:
                parts.append(_text(px + pw / 2, py + ph / 2 + 4, p.cargo_id, 10, WHITE, "middle", 700))
        else:
            # Exact footprint outline, then the schematic inset block.
            inset_w = max(14.0, pw * 0.62)
            inset_h = max(12.0, ph * 0.62)
            ix = px + (pw - inset_w) / 2
            iy = py + (ph - inset_h) / 2
            parts.append(
                f'<rect x="{px:.1f}" y="{py:.1f}" width="{pw:.1f}" height="{ph:.1f}" rx="1.5" '
                f'fill="none" stroke="{color}" stroke-width="1.1" stroke-dasharray="4 3"/>'
            )
            parts.append(
                f'<rect x="{ix:.1f}" y="{iy:.1f}" width="{inset_w:.1f}" height="{inset_h:.1f}" rx="1.5" '
                f'fill="{color}" fill-opacity="0.95" stroke="{WHITE}" stroke-width="0.9"/>'
                f'<rect x="{ix:.1f}" y="{iy:.1f}" width="{inset_w:.1f}" height="{inset_h:.1f}" rx="1.5" '
                f'fill="url(#top-hatch)" stroke="none"/>'
            )
            if inset_w >= 30 and inset_h >= 15:
                parts.append(_text(ix + inset_w / 2, iy + inset_h / 2 + 3, p.cargo_id, 9, WHITE, "middle", 700))
            if p.support_below and inset_w >= 58:
                parts.append(_text(ix + inset_w / 2, iy + inset_h - 3,
                                   f"↑{p.support_below[0]}", 7, "#FDE68A", "middle", 600))
        if p.tier > 0 and pw >= 24:
            parts.append(f'<circle cx="{px + pw - 8:.1f}" cy="{py + 8:.1f}" r="7" fill="{AMBER}"/>'
                         + _text(px + pw - 8, py + 11, f"{p.tier + 1}", 8, WHITE, "middle", 700))
        parts.append("</g>")

    # The centre line is drawn after the cargo, not before it.  Under a full
    # load the line and its label were drawn first and then covered by the
    # boxes, which left the one reference every lateral-balance question is
    # measured against invisible on exactly the plans that need it.
    parts.append(_line(ox, oy + W / 2, ox + L, oy + W / 2, "#475569", 1.2, "6 4"))
    if show_cg:
        _bal = compute_balance(placements, container)
        offset = _bal.offset_y_from_centre_mm
        label = "横向中心线 y=" + f"{container.internal_width_mm / 2:g}"
        if offset is not None:
            label += f"　重心 ΔY {offset:+.1f} mm"
        # A white plate under the caption: mid-width is where the cargo sits,
        # and a label drawn straight onto a dark box is a label nobody reads.
        plate_w = 6.4 * len(label) + 12
        parts.append(f'<rect x="{ox + 2:.1f}" y="{oy + W / 2 - 14:.1f}" '
                     f'width="{plate_w:.1f}" height="15" rx="3" fill="{WHITE}" '
                     f'fill-opacity="0.92" stroke="#CBD5E1" stroke-width="0.6"/>')
        parts.append(_text(ox + 8, oy + W / 2 - 3, label, 9, "#334155", "start", 600))

    # Occupied envelope.
    if placements:
        occ_x = max(p.x + p.length_mm for p in placements) * scale
        occ_y = max(p.y + p.width_mm for p in placements) * scale
        parts.append(f'<rect x="{ox:.1f}" y="{oy:.1f}" width="{occ_x:.1f}" height="{occ_y:.1f}" '
                     f'fill="none" stroke="{AMBER}" stroke-width="1.4" stroke-dasharray="6 4"/>')

    if show_cg:
        parts.extend(_cg_top(compute_balance(placements, container), ox, oy, scale))

    # Dimensions and scale.
    parts.append(_dim_h(ox, ox + L, oy + W + 46, f"内长 {container.internal_length_mm} mm", "top"))
    parts.append(_dim_v(ox - 46, oy, oy + W, f"内宽 {container.internal_width_mm} mm", "top"))
    parts.extend(_scale_bar(ox, oy + W + 78, scale, "top"))
    parts.append(_text(ox + L, oy + W + 78, "x → 箱门；y → 右侧", 10, MUTED, "end"))

    legend_y = 672
    legend_parts, bottom = _legend(placements, colors, unplaced, legend_y, width, "top")
    banner, banner_h = _unplaced_banner(unplaced, 56, bottom + 4, width - 112)
    height = int(bottom + banner_h + 70)
    parts.extend(legend_parts)
    parts.extend(banner)
    parts.append(_text(56, height - 20,
                       "图示由同一份 placement JSON 代码渲染，未使用生成式图像；"
                       "堆码上层以缩进块+斜纹表示（实际投影与下层相同）。",
                       9, MUTED))
    parts.append(_text(width - 56, height - 20, "单位：mm / kg", 9, MUTED, "end"))
    parts.append(_watermark(width, height, status, draft))
    body = "".join(parts)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
            f'width="{width}" height="{height}" font-family="{FONT}" '
            f'data-view="top" data-status="{_esc(status or "")}" role="img">'
            f'<title>{_esc("装柜俯视图")}</title>{_arrow_defs("top")}'
            f'<rect width="{width}" height="{height}" fill="{BG}"/>{body}</svg>')


def _side_view(placements: list[Placement], container: ContainerProfile,
               status: str | None, unplaced: list[dict], show_cg: bool = True,
               draft: bool = False) -> str:
    width = 1400
    colors = _color_map(placements)
    canvas_x, canvas_y, max_w, max_h = 100, 190, 1200, 360
    scale = min(max_w / container.internal_length_mm, max_h / container.internal_height_mm)
    L = container.internal_length_mm * scale
    H = container.internal_height_mm * scale
    ox = canvas_x + (max_w - L) / 2
    oy = canvas_y + (max_h - H) / 2
    floor_y = oy + H
    parts = _header("侧视图 · SIDE VIEW", "箱体长×高投影 · 堆码层级与顶部余量 · 单位 mm", status,
                    width, placements, container, "侧视")
    parts.append(f'<rect x="56" y="160" width="{width - 112}" height="440" rx="10" '
                 f'fill="{WHITE}" stroke="{LINE}"/>')

    # 1 m grid.
    x = 0
    while x <= container.internal_length_mm + 1:
        gx = ox + x * scale
        parts.append(_line(gx, oy, gx, floor_y, GRID, 0.8))
        if x and x % 2000 == 0:
            parts.append(_text(gx, floor_y + 16, f"{x / 1000:g}m", 9, MUTED, "middle"))
        x += 1000
    z = 0
    while z <= container.internal_height_mm + 1:
        gy = floor_y - z * scale
        parts.append(_line(ox, gy, ox + L, gy, GRID, 0.8))
        if z and z % 500 == 0:
            parts.append(_text(ox - 8, gy + 3, f"{z / 1000:g}m", 9, MUTED, "end"))
        z += 500

    parts.append(f'<rect x="{ox:.1f}" y="{oy:.1f}" width="{L:.1f}" height="{H:.1f}" '
                 f'fill="#FBFDFF" stroke="{NAVY}" stroke-width="2.2"/>')
    parts.append(_line(ox, oy, ox, floor_y, NAVY, 5))
    parts.append(_line(ox + L, oy, ox + L, floor_y, AMBER, 2.4, "7 5"))
    parts.append(_text(ox + 8, oy - 10, "箱头 / FRONT", 11, NAVY, "start", 700))
    parts.append(_text(ox + L - 8, oy - 10, "箱门 / DOORS", 11, AMBER, "end", 700))
    door_y = floor_y - container.door_height_mm * scale
    parts.append(_line(ox + L, door_y, ox + L, floor_y, AMBER, 3))
    parts.append(_text(ox + L - 6, door_y - 5, f"门净高 {container.door_height_mm}", 9, AMBER, "end"))

    # Roof drop at the side walls.
    #
    # Drawn as a short curve at each end rather than a line across the box.  The
    # corner height is where the arched roof meets the wall, so a straight line
    # spanning the whole length would read as a ceiling and invite somebody to
    # treat it as a uniform limit — which it is not: cargo in the middle of the
    # box may reach the full internal height.
    corner_mm = getattr(container, "corner_height_mm", None)
    if corner_mm:
        corner_y = floor_y - corner_mm * scale
        drop = min(90.0, L * 0.08)
        for x0, direction in ((ox, 1), (ox + L, -1)):
            parts.append(
                f'<path d="M {x0:.1f} {corner_y:.1f} Q {x0 + direction * drop * 0.6:.1f} '
                f'{corner_y:.1f} {x0 + direction * drop:.1f} {oy:.1f}" fill="none" '
                f'stroke="{MUTED}" stroke-width="1.2" stroke-dasharray="5 4"/>'
            )
        approximate = getattr(container, "corner_height_is_approximate", False)
        parts.append(_text(ox + drop + 8, corner_y + 12,
                           f"边角高度{'约 ' if approximate else ''}{corner_mm}（箱顶收边，不覆盖内高）",
                           9, MUTED, "start"))

    for p in placements:
        px = ox + p.x * scale
        py = floor_y - (p.z + p.height_mm) * scale
        pw = p.length_mm * scale
        ph = p.height_mm * scale
        color = colors.get(p.cargo_id, PALETTE[0])
        parts.append(
            f'<g data-cargo-id="{_esc(p.cargo_id)}" data-x="{p.x:g}" data-y="{p.y:g}" '
            f'data-z="{p.z:g}" data-tier="{p.tier}">'
            f'<rect x="{px:.1f}" y="{py:.1f}" width="{pw:.1f}" height="{ph:.1f}" rx="1.5" '
            f'fill="{color}" fill-opacity="0.92" stroke="{WHITE}" stroke-width="0.9"/>'
            + (f'<rect x="{px:.1f}" y="{py:.1f}" width="{pw:.1f}" height="{ph:.1f}" rx="1.5" '
               f'fill="url(#side-hatch)" stroke="none"/>' if p.tier > 0 else "")
        )
        if pw >= 38 and ph >= 15:
            parts.append(_text(px + pw / 2, py + ph / 2 + 4, p.cargo_id, 10, WHITE, "middle", 700))
        parts.append("</g>")

    parts.append(_dim_h(ox, ox + L, floor_y + 46, f"内长 {container.internal_length_mm} mm", "side"))
    parts.append(_dim_v(ox - 46, oy, floor_y, f"内高 {container.internal_height_mm} mm", "side"))
    parts.extend(_scale_bar(ox, floor_y + 78, scale, "side"))
    if placements:
        top = min(floor_y - (p.z + p.height_mm) * scale for p in placements)
        parts.append(_line(ox, top, ox + L, top, AMBER, 1, "4 4"))
        parts.append(_text(ox + L, top - 4, f"最高装载 {max(p.z + p.height_mm for p in placements):.0f} mm",
                           9, AMBER, "end"))

    if show_cg:
        parts.extend(_cg_side(compute_balance(placements, container), ox, floor_y, scale))

    legend_y = 640
    legend_parts, bottom = _legend(placements, colors, unplaced, legend_y, width, "side")
    banner, banner_h = _unplaced_banner(unplaced, 56, bottom + 4, width - 112)
    height = int(bottom + banner_h + 70)
    parts.extend(legend_parts)
    parts.extend(banner)
    parts.append(_text(56, height - 20,
                       "侧视为长×高投影，同一纵向位置的左右包装会重叠；"
                       "全部编号以图例/俯视为准。堆码安全性以校验结果为准。",
                       9, MUTED))
    parts.append(_text(width - 56, height - 20, "单位：mm / kg", 9, MUTED, "end"))
    parts.append(_watermark(width, height, status, draft))
    body = "".join(parts)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
            f'width="{width}" height="{height}" font-family="{FONT}" '
            f'data-view="side" data-status="{_esc(status or "")}" role="img">'
            f'<title>{_esc("装柜侧视图")}</title>{_arrow_defs("side")}'
            f'<rect width="{width}" height="{height}" fill="{BG}"/>{body}</svg>')


def _end_view(placements: list[Placement], container: ContainerProfile,
              status: str | None, unplaced: list[dict], show_cg: bool = True,
              draft: bool = False) -> str:
    width = 1100
    colors = _color_map(placements)
    canvas_x, canvas_y, max_w, max_h = 90, 190, 650, 380
    scale = min(max_w / container.internal_width_mm, max_h / container.internal_height_mm)
    W = container.internal_width_mm * scale
    H = container.internal_height_mm * scale
    ox = canvas_x + (max_w - W) / 2
    oy = canvas_y + (max_h - H) / 2
    floor_y = oy + H
    parts = _header("端视图 · END VIEW", "箱门端 · 横向占宽与左右余量 · 单位 mm", status,
                    width, placements, container, "端视")
    parts.append(f'<rect x="56" y="160" width="{width - 112}" height="460" rx="10" '
                 f'fill="{WHITE}" stroke="{LINE}"/>')

    for z in range(0, container.internal_height_mm + 1, 500):
        gy = floor_y - z * scale
        parts.append(_line(ox, gy, ox + W, gy, GRID, 0.8))
        if z:
            parts.append(_text(ox - 8, gy + 3, f"{z / 1000:g}m", 9, MUTED, "end"))
    for yy in range(0, container.internal_width_mm + 1, 500):
        gx = ox + yy * scale
        parts.append(_line(gx, oy, gx, floor_y, GRID, 0.8))
        if yy:
            parts.append(_text(gx, floor_y + 16, f"{yy / 1000:g}m", 9, MUTED, "middle"))

    parts.append(f'<rect x="{ox:.1f}" y="{oy:.1f}" width="{W:.1f}" height="{H:.1f}" '
                 f'fill="#FBFDFF" stroke="{NAVY}" stroke-width="2.2"/>')
    door_left = ox + (container.internal_width_mm - container.door_width_mm) / 2 * scale
    door_right = door_left + container.door_width_mm * scale
    door_top = floor_y - container.door_height_mm * scale
    parts.append(f'<rect x="{door_left:.1f}" y="{door_top:.1f}" width="{door_right - door_left:.1f}" '
                 f'height="{floor_y - door_top:.1f}" fill="none" stroke="{AMBER}" stroke-width="2.2" '
                 f'stroke-dasharray="7 5"/>')
    parts.append(_text(ox + W / 2, oy - 10, "箱门端 / DOOR END", 11, AMBER, "middle", 700))
    parts.append(_line(ox + W / 2, oy, ox + W / 2, floor_y, "#94A3B8", 1, "3 5"))
    parts.append(_text(ox + 6, floor_y + 34, "← 左 y=0", 9, MUTED))
    parts.append(_text(ox + W - 6, floor_y + 34, "右 →", 9, MUTED, "end"))
    parts.append(_text(door_left + 6, door_top + 14, f"门净宽 {container.door_width_mm}", 9, AMBER))

    for p in placements:
        px = ox + p.y * scale
        py = floor_y - (p.z + p.height_mm) * scale
        pw = p.width_mm * scale
        ph = p.height_mm * scale
        color = colors.get(p.cargo_id, PALETTE[0])
        parts.append(
            f'<g data-cargo-id="{_esc(p.cargo_id)}" data-y="{p.y:g}" data-z="{p.z:g}" '
            f'data-tier="{p.tier}">'
            f'<rect x="{px:.1f}" y="{py:.1f}" width="{pw:.1f}" height="{ph:.1f}" rx="1.5" '
            f'fill="{color}" fill-opacity="0.92" stroke="{WHITE}" stroke-width="0.9"/>'
            + (f'<rect x="{px:.1f}" y="{py:.1f}" width="{pw:.1f}" height="{ph:.1f}" rx="1.5" '
               f'fill="url(#end-hatch)" stroke="none"/>' if p.tier > 0 else "")
        )
        if pw >= 30 and ph >= 15:
            parts.append(_text(px + pw / 2, py + ph / 2 + 4, p.cargo_id, 9, WHITE, "middle", 700))
        parts.append("</g>")

    parts.append(_dim_h(ox, ox + W, floor_y + 46, f"内宽 {container.internal_width_mm} mm", "end"))
    parts.append(_dim_v(ox - 46, oy, floor_y, f"内高 {container.internal_height_mm} mm", "end"))
    parts.extend(_scale_bar(ox, floor_y + 78, scale, "end"))

    if show_cg:
        parts.extend(_cg_end(compute_balance(placements, container), ox, floor_y, scale))

    legend_y = 680
    legend_parts, bottom = _legend(placements, colors, unplaced, legend_y, width, "end")
    banner, banner_h = _unplaced_banner(unplaced, 56, bottom + 4, width - 112)
    height = int(bottom + banner_h + 70)
    parts.extend(legend_parts)
    parts.extend(banner)
    parts.append(_text(56, height - 20,
                       "端视为端面投影，沿箱长重叠的包装不会重复绘制；全部件数见图例。"
                       "不代表地板局部承载或轴荷合格。", 9, MUTED))
    parts.append(_text(width - 56, height - 20, "单位：mm / kg", 9, MUTED, "end"))
    parts.append(_watermark(width, height, status, draft))
    body = "".join(parts)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
            f'width="{width}" height="{height}" font-family="{FONT}" '
            f'data-view="end" data-status="{_esc(status or "")}" role="img">'
            f'<title>{_esc("装柜端视图")}</title>{_arrow_defs("end")}'
            f'<rect width="{width}" height="{height}" fill="{BG}"/>{body}</svg>')


def _isometric_view(placements: list[Placement], container: ContainerProfile,
                    status: str | None, unplaced: list[dict], show_cg: bool = True,
                    draft: bool = False) -> str:
    width = 1400
    colors = _color_map(placements)
    L, W, H = container.internal_length_mm, container.internal_width_mm, container.internal_height_mm
    cos30, sin30 = math.cos(math.radians(30)), math.sin(math.radians(30))

    def raw(x: float, y: float, z: float) -> tuple[float, float]:
        return (x - y) * cos30, (x + y) * sin30 - z

    corners = [raw(x, y, z) for x in (0, L) for y in (0, W) for z in (0, H)]
    umin = min(c[0] for c in corners)
    umax = max(c[0] for c in corners)
    vmin = min(c[1] for c in corners)
    vmax = max(c[1] for c in corners)
    max_w, max_h = 1180, 520
    scale = min(max_w / (umax - umin), max_h / (vmax - vmin))
    ox = 110 + (max_w - (umax - umin) * scale) / 2 - umin * scale
    oy = 190 + (max_h - (vmax - vmin) * scale) / 2 - vmin * scale

    def p(x: float, y: float, z: float) -> tuple[float, float]:
        u, v = raw(x, y, z)
        return ox + u * scale, oy + v * scale

    parts = _header("等轴三维视图 · ISOMETRIC", "按 x/y/z 坐标与真实尺寸投影 · 画家算法消隐 · 单位 mm",
                    status, width, placements, container, "等轴")
    parts.append(f'<rect x="56" y="160" width="{width - 112}" height="610" rx="10" '
                 f'fill="{WHITE}" stroke="{LINE}"/>')

    # Floor grid.
    for gx in range(0, L + 1, 1000):
        a, b = p(gx, 0, 0), p(gx, W, 0)
        parts.append(_line(a[0], a[1], b[0], b[1], GRID, 0.8))
    for gy in range(0, W + 1, 500):
        a, b = p(0, gy, 0), p(L, gy, 0)
        parts.append(_line(a[0], a[1], b[0], b[1], GRID, 0.8))

    # Container wireframe: hidden edges dashed, visible edges solid.
    def edge(a, b, stroke=NAVY, sw=1.4, dash=None):
        parts.append(_line(a[0], a[1], b[0], b[1], stroke, sw, dash))

    c000, cL00, c0W0, cLW0 = p(0, 0, 0), p(L, 0, 0), p(0, W, 0), p(L, W, 0)
    c00H, cL0H, c0WH, cLWH = p(0, 0, H), p(L, 0, H), p(0, W, H), p(L, W, H)
    # Floor.
    edge(c000, cL00, NAVY, 1.8)
    edge(c000, c0W0, NAVY, 1.8)
    edge(cL00, cLW0, NAVY, 1.2, "5 4")
    edge(c0W0, cLW0, NAVY, 1.2, "5 4")
    # Verticals.
    for a, b in ((c000, c00H), (cL00, cL0H), (c0W0, c0WH), (cLW0, cLWH)):
        edge(a, b, NAVY, 1.2, "5 4")
    # Roof.
    for a, b in ((c00H, cL0H), (c00H, c0WH), (cL0H, cLWH), (c0WH, cLWH)):
        edge(a, b, NAVY, 1.0, "4 5")

    # Boxes far-to-near; only the three camera-facing faces are drawn.
    for pl in sorted(placements, key=lambda q: (q.x + q.y + q.z, q.cargo_id)):
        x0, y0, z0 = pl.x, pl.y, pl.z
        x1, y1, z1 = x0 + pl.length_mm, y0 + pl.width_mm, z0 + pl.height_mm
        color = colors.get(pl.cargo_id, PALETTE[0])
        q = {
            "000": p(x0, y0, z0), "100": p(x1, y0, z0), "010": p(x0, y1, z0), "110": p(x1, y1, z0),
            "001": p(x0, y0, z1), "101": p(x1, y0, z1), "011": p(x0, y1, z1), "111": p(x1, y1, z1),
        }
        faces = [
            # top
            ([q["001"], q["101"], q["111"], q["011"]], _shade(color, 0.28)),
            # x = x1 (right/east)
            ([q["100"], q["110"], q["111"], q["101"]], _shade(color, -0.18)),
            # y = y1 (front/south)
            ([q["010"], q["110"], q["111"], q["011"]], color),
        ]
        parts.append(f'<g data-cargo-id="{_esc(pl.cargo_id)}" data-x="{pl.x:g}" '
                     f'data-y="{pl.y:g}" data-z="{pl.z:g}" data-tier="{pl.tier}">')
        for points, fill in faces:
            pts = " ".join(f"{pt[0]:.1f},{pt[1]:.1f}" for pt in points)
            parts.append(f'<polygon points="{pts}" fill="{fill}" fill-opacity="0.96" '
                         f'stroke="{NAVY}" stroke-width="0.7" stroke-linejoin="round"/>')
        # Label on the top face if there is room.
        t0, t1, t2, t3 = q["001"], q["101"], q["111"], q["011"]
        top_w = max(math.dist(t0, t1), math.dist(t3, t2))
        top_h = max(math.dist(t0, t3), math.dist(t1, t2))
        if top_w >= 34 and top_h >= 14:
            cx = (t0[0] + t1[0] + t2[0] + t3[0]) / 4
            cy = (t0[1] + t1[1] + t2[1] + t3[1]) / 4
            parts.append(_text(cx, cy + 4, pl.cargo_id, 9, WHITE, "middle", 700))
        if pl.tier > 0:
            cx = (t0[0] + t1[0] + t2[0] + t3[0]) / 4
            cy = (t0[1] + t1[1] + t2[1] + t3[1]) / 4
            parts.append(f'<circle cx="{cx:.1f}" cy="{cy - 12:.1f}" r="6" fill="{AMBER}"/>'
                         + _text(cx, cy - 9, f"{pl.tier + 1}", 7, WHITE, "middle", 700))
        parts.append("</g>")

    # Near edges drawn last so the envelope stays readable.
    edge(cL00, cLW0, AMBER, 1.8)
    edge(cLW0, cLWH, AMBER, 1.2, "5 4")
    parts.append(_text(cL00[0] + 6, cL00[1] + 18, "箱门 / DOORS（近端）", 10, AMBER, "start", 700))
    parts.append(_text(100, 205, "箱头 / FRONT（远端）", 10, NAVY, "start", 700))
    parts.append(_text(100, 724, f"投影比例 1:{1000 / scale:.0f}（按坐标）", 9, MUTED))
    parts.extend(_scale_bar(100, 752, scale, "iso"))

    if show_cg:
        parts.extend(_cg_iso(compute_balance(placements, container), p, container))

    legend_y = 770
    legend_parts, bottom = _legend(placements, colors, unplaced, legend_y, width, "iso")
    banner, banner_h = _unplaced_banner(unplaced, 56, bottom + 4, width - 112)
    height = int(bottom + banner_h + 70)
    parts.extend(legend_parts)
    parts.extend(banner)
    parts.append(_text(56, height - 20,
                       "三维仅用于空间关系展示；精确尺寸以俯视/侧视与 placement JSON 为准。",
                       9, MUTED))
    parts.append(_text(width - 56, height - 20, "单位：mm / kg", 9, MUTED, "end"))
    parts.append(_watermark(width, height, status, draft))
    body = "".join(parts)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
            f'width="{width}" height="{height}" font-family="{FONT}" '
            f'data-view="isometric" data-status="{_esc(status or "")}" role="img">'
            f'<title>{_esc("装柜等轴三维图")}</title>{_arrow_defs("iso")}'
            f'<rect width="{width}" height="{height}" fill="{BG}"/>{body}</svg>')


def render_view(view: str, placements: list[Placement], container: ContainerProfile,
                status: str | None = None, unplaced: list[dict] | None = None,
                show_cg: bool = True, draft: bool = False,
                strategy: dict | None = None, layer_filter: str | None = None) -> str:
    unplaced = unplaced or []
    if layer_filter == "bottom":
        placements = [p for p in placements if p.tier == 0]
    elif layer_filter == "top":
        placements = [p for p in placements if p.tier > 0]
    if view == "top":
        if strategy and strategy.get("strategy_code") == "ONE_SIDE_COMPACT":
            return _top_one_side_view(placements, container, status, unplaced, strategy,
                                      show_cg=show_cg, draft=draft)
        return _top_view(placements, container, status, unplaced, show_cg=show_cg,
                         draft=draft, strategy=strategy)
    if view == "side":
        return _side_view(placements, container, status, unplaced, show_cg=show_cg, draft=draft)
    if view in ("end", "front"):
        return _end_view(placements, container, status, unplaced, show_cg=show_cg, draft=draft)
    if view == "isometric":
        return _isometric_view(placements, container, status, unplaced, show_cg=show_cg, draft=draft)
    raise KeyError(f"unknown view: {view}")
