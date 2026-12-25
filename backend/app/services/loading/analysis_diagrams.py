"""Deterministic engineering SVGs for weight and centre-of-gravity analysis.

Every value comes from :func:`app.services.loading.weight.compute_balance`; the
frontend does not recalculate CG or balance shares.  These are statistical
visualisations, not structural or regulatory safety certificates.
"""

from __future__ import annotations

import math

from .container_specs import ContainerProfile
from .diagrams import (
    AMBER, AMBER_SOFT, BG, FONT, GRAPHITE, GRID, LINE, MUTED, NAVY, PALETTE,
    RED, WHITE, _arrow_defs, _dim_h, _dim_v, _esc, _line, _n, _status_badge,
    _text, _watermark,
)
from .solver import Placement
from .weight import WeightBalance, compute_balance

ANALYSIS_VIEWS = ("cg_plan", "cg_height", "left_right", "front_back", "zones")


def _analysis_header(title: str, subtitle: str, status: str | None,
                     container: ContainerProfile, width: int) -> list[str]:
    parts = [
        f'<rect x="0" y="0" width="{width}" height="104" fill="{NAVY}"/>',
        f'<rect x="0" y="98" width="{width}" height="6" fill="{AMBER}"/>',
        _text(56, 42, title, 22, WHITE, "start", 700),
        _text(56, 72, subtitle, 12, "#C7D2E1"),
        _text(width - 56, 36, container.code, 15, WHITE, "end", 700),
        _text(width - 56, 58,
              f"{container.internal_length_mm}×{container.internal_width_mm}×"
              f"{container.internal_height_mm} mm", 11, "#C7D2E1", "end"),
        _text(width - 56, 78, "单位：mm / kg · 统计估算，不是安全认证", 10, "#C7D2E1", "end"),
    ]
    parts.extend(_status_badge(status, 56, 112))
    return parts


def _metric_panel(x: float, y: float, width: float, balance: WeightBalance) -> list[str]:
    rows = [
        ("集装箱几何中心 X", f"{_n(balance.container_center_x_mm, 1)} mm"),
        ("集装箱几何中心 Y", f"{_n(balance.container_center_y_mm, 1)} mm"),
        ("实际重心 CGx", f"{_n(balance.cg_x_mm, 1)} mm"),
        ("实际重心 CGy", f"{_n(balance.cg_y_mm, 1)} mm"),
        ("实际重心 CGz", f"{_n(balance.cg_z_mm, 1)} mm"),
        ("X 方向偏移 ΔX", f"{balance.offset_x_from_mid_mm:+.1f} mm" if balance.offset_x_from_mid_mm is not None else "—"),
        ("Y 方向偏移 ΔY", f"{balance.offset_y_from_centre_mm:+.1f} mm" if balance.offset_y_from_centre_mm is not None else "—"),
        ("总重量", f"{balance.total_mass_kg:,.1f} kg"),
    ]
    height = 54 + len(rows) * 30
    parts = [
        f'<rect x="{x:.1f}" y="{y:.1f}" width="{width:.1f}" height="{height}" rx="10" '
        f'fill="{WHITE}" stroke="{LINE}"/>',
        _text(x + 18, y + 28, "重心坐标 / CG DATA", 13, NAVY, "start", 700),
        _line(x + 18, y + 38, x + width - 18, y + 38, LINE, 1),
    ]
    for index, (label, value) in enumerate(rows):
        cy = y + 62 + index * 30
        parts.append(_text(x + 18, cy, label, 10, MUTED))
        parts.append(_text(x + width - 18, cy, value, 12, GRAPHITE, "end", 700))
    return parts


def _panel_note(x: float, y: float, width: float, text: str) -> list[str]:
    return [
        f'<rect x="{x:.1f}" y="{y:.1f}" width="{width:.1f}" height="64" rx="8" fill="{AMBER_SOFT}" '
        f'stroke="{AMBER}" stroke-width="0.8"/>',
        _text(x + 12, y + 20, text, 10, GRAPHITE, "start", 600),
        _text(x + 12, y + 38, "重心为均匀密度长方体几何中心估算，不是实测值。", 9, MUTED),
        _text(x + 12, y + 54, "几何中心不是法规安全基准；偏移量不能单独判定运输安全。", 9, MUTED),
    ]


def _wrap_svg(width: int, height: int, view: str, title: str, body: list[str],
              draft: bool, status: str | None) -> str:
    parts = list(body)
    if draft:
        parts.append(_watermark(width, height, status, draft=True))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" font-family="{FONT}" '
        f'data-analysis="{view}" data-status="{_esc(status or "")}" role="img">'
        f'<title>{_esc(title)}</title>{_arrow_defs(view)}'
        f'<rect width="{width}" height="{height}" fill="{BG}"/>{"".join(parts)}</svg>'
    )


def _cg_plan(balance: WeightBalance, container: ContainerProfile,
             status: str | None, draft: bool) -> str:
    width, height = 1200, 700
    parts = _analysis_header("重心空间定位 · CG PLAN", "集装箱内部俯视坐标 · 箱头在左，箱门在右 · 单位 mm",
                             status, container, width)
    panel_w = 300
    plot_x, plot_y, plot_w, plot_h = 80, 190, 760, 360
    scale = min(plot_w / container.internal_length_mm, plot_h / container.internal_width_mm)
    L = container.internal_length_mm * scale
    W = container.internal_width_mm * scale
    ox = plot_x + (plot_w - L) / 2
    oy = plot_y + (plot_h - W) / 2
    parts.append(f'<rect x="56" y="160" width="{plot_w + 48}" height="430" rx="10" fill="{WHITE}" stroke="{LINE}"/>')

    x = 0
    while x <= container.internal_length_mm + 1:
        gx = ox + x * scale
        parts.append(_line(gx, oy, gx, oy + W, GRID, 0.8))
        if x and x % 2000 == 0:
            parts.append(_text(gx, oy + W + 16, f"{x / 1000:g}m", 9, MUTED, "middle"))
        x += 1000
    y = 0
    while y <= container.internal_width_mm + 1:
        gy = oy + y * scale
        parts.append(_line(ox, gy, ox + L, gy, GRID, 0.8))
        if y and y % 1000 == 0:
            parts.append(_text(ox - 8, gy + 3, f"{y / 1000:g}m", 9, MUTED, "end"))
        y += 1000

    parts.append(f'<rect x="{ox:.1f}" y="{oy:.1f}" width="{L:.1f}" height="{W:.1f}" fill="#FBFDFF" '
                 f'stroke="{NAVY}" stroke-width="2.2"/>')
    parts.append(_line(ox, oy, ox, oy + W, NAVY, 5))
    parts.append(_line(ox + L, oy, ox + L, oy + W, AMBER, 2.4, "7 5"))
    parts.append(_text(ox + 8, oy - 10, "箱头 / FRONT · x=0", 11, NAVY, "start", 700))
    parts.append(_text(ox + L - 8, oy - 10, "箱门 / DOORS · x=L", 11, AMBER, "end", 700))
    parts.append(_line(ox, oy + W / 2, ox + L, oy + W / 2, "#94A3B8", 1, "3 5"))
    parts.append(_line(ox + L / 2, oy, ox + L / 2, oy + W, "#94A3B8", 1, "3 5"))
    parts.append(_text(ox + L / 2, oy + W / 2 - 5, "几何中心", 9, MUTED, "middle"))

    if balance.cg_x_mm is not None and balance.cg_y_mm is not None:
        cx = ox + balance.cg_x_mm * scale
        cy = oy + balance.cg_y_mm * scale
        gx = ox + balance.container_center_x_mm * scale
        gy = oy + balance.container_center_y_mm * scale
        dx = balance.offset_x_from_mid_mm or 0
        dy = balance.offset_y_from_centre_mm or 0
        parts += [
            f'<g data-cg="true" data-cg-x="{balance.cg_x_mm:g}" data-cg-y="{balance.cg_y_mm:g}" '
            f'data-cg-z="{balance.cg_z_mm:g}">',
            _line(gx, gy, cx, cy, AMBER, 2, "7 5"),
            # offset projections
            _line(gx, gy, cx, gy, AMBER, 1, "3 3"),
            _line(cx, gy, cx, cy, AMBER, 1, "3 3"),
            f'<line x1="{gx - 12:.1f}" y1="{gy:.1f}" x2="{gx + 12:.1f}" y2="{gy:.1f}" stroke="{MUTED}" stroke-width="1.5"/>',
            f'<line x1="{gx:.1f}" y1="{gy - 12:.1f}" x2="{gx:.1f}" y2="{gy + 12:.1f}" stroke="{MUTED}" stroke-width="1.5"/>',
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="11" fill="{WHITE}" opacity="0.96"/>',
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="7" fill="{AMBER}" stroke="{WHITE}" stroke-width="1.5"/>',
            f'<title>整体重心 CGx={balance.cg_x_mm:.1f}, CGy={balance.cg_y_mm:.1f}, CGz={balance.cg_z_mm:.1f} mm</title>',
            _text(cx + 15, cy - 12, "CG", 11, AMBER, "start", 800),
            _text(gx + 10, gy + 26, "几何中心", 9, MUTED, "start", 600),
            "</g>",
        ]
        callout_x = ox + L - 238
        callout_y = oy + 12
        parts += [
            f'<rect x="{callout_x:.1f}" y="{callout_y:.1f}" width="226" height="48" rx="6" '
            f'fill="{WHITE}" fill-opacity="0.96" stroke="{AMBER}" stroke-width="0.8"/>',
            _text(callout_x + 10, callout_y + 18,
                  f"实际重心 ({balance.cg_x_mm:.0f}, {balance.cg_y_mm:.0f}) mm", 9, GRAPHITE, "start", 700),
            _text(callout_x + 10, callout_y + 36,
                  f"ΔX {dx:+.1f} mm · ΔY {dy:+.1f} mm", 9, AMBER, "start", 700),
        ]

    parts.append(_dim_h(ox, ox + L, oy + W + 46, f"内长 {container.internal_length_mm} mm", "cg_plan"))
    parts.append(_dim_v(ox - 46, oy, oy + W, f"内宽 {container.internal_width_mm} mm", "cg_plan"))
    parts.append(_text(ox + L, oy + W + 78, "x → 箱门；y → 右侧", 10, MUTED, "end"))

    parts.extend(_metric_panel(870, 190, panel_w, balance))
    parts.extend(_panel_note(870, 500, panel_w,
                             f"总重 {balance.total_mass_kg:,.1f} kg · 质量基准 {balance.weight_basis_label or balance.mass_basis}"))
    return _wrap_svg(width, height, "cg_plan", "重心空间定位图", parts, draft, status)


def _cg_height(balance: WeightBalance, container: ContainerProfile,
               status: str | None, draft: bool) -> str:
    width, height = 1200, 640
    parts = _analysis_header("重心高度定位 · CG HEIGHT", "集装箱内部侧视坐标 · 箱头在左，箱门在右 · 单位 mm",
                             status, container, width)
    panel_w = 300
    plot_x, plot_y, plot_w, plot_h = 80, 190, 760, 330
    scale = min(plot_w / container.internal_length_mm, plot_h / container.internal_height_mm)
    L = container.internal_length_mm * scale
    H = container.internal_height_mm * scale
    ox = plot_x + (plot_w - L) / 2
    oy = plot_y + (plot_h - H) / 2
    floor_y = oy + H
    parts.append(f'<rect x="56" y="160" width="{plot_w + 48}" height="400" rx="10" fill="{WHITE}" stroke="{LINE}"/>')

    for x in range(0, container.internal_length_mm + 1, 1000):
        gx = ox + x * scale
        parts.append(_line(gx, oy, gx, floor_y, GRID, 0.8))
        if x and x % 2000 == 0:
            parts.append(_text(gx, floor_y + 16, f"{x / 1000:g}m", 9, MUTED, "middle"))
    for z in range(0, container.internal_height_mm + 1, 500):
        gy = floor_y - z * scale
        parts.append(_line(ox, gy, ox + L, gy, GRID, 0.8))
        if z:
            parts.append(_text(ox - 8, gy + 3, f"{z / 1000:g}m", 9, MUTED, "end"))

    parts.append(f'<rect x="{ox:.1f}" y="{oy:.1f}" width="{L:.1f}" height="{H:.1f}" fill="#FBFDFF" '
                 f'stroke="{NAVY}" stroke-width="2.2"/>')
    parts.append(_line(ox, oy, ox, floor_y, NAVY, 5))
    parts.append(_line(ox + L, oy, ox + L, floor_y, AMBER, 2.4, "7 5"))
    parts.append(_text(ox + 8, oy - 10, "箱头 / FRONT", 11, NAVY, "start", 700))
    parts.append(_text(ox + L - 8, oy - 10, "箱门 / DOORS", 11, AMBER, "end", 700))
    parts.append(_line(ox, floor_y - container.internal_height_mm / 2 * scale, ox + L,
                       floor_y - container.internal_height_mm / 2 * scale, "#94A3B8", 1, "3 5"))

    if balance.cg_x_mm is not None and balance.cg_z_mm is not None:
        cx = ox + balance.cg_x_mm * scale
        cy = floor_y - balance.cg_z_mm * scale
        gx = ox + balance.container_center_x_mm * scale
        gy = floor_y - balance.container_center_z_mm * scale
        parts += [
            f'<g data-cg="true" data-cg-x="{balance.cg_x_mm:g}" data-cg-z="{balance.cg_z_mm:g}">',
            _line(gx, gy, cx, cy, AMBER, 2, "7 5"),
            _line(cx, cy, cx, floor_y, AMBER, 1.2, "4 3"),
            f'<line x1="{gx - 12:.1f}" y1="{gy:.1f}" x2="{gx + 12:.1f}" y2="{gy:.1f}" stroke="{MUTED}" stroke-width="1.5"/>',
            f'<line x1="{gx:.1f}" y1="{gy - 12:.1f}" x2="{gx:.1f}" y2="{gy + 12:.1f}" stroke="{MUTED}" stroke-width="1.5"/>',
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="11" fill="{WHITE}" opacity="0.96"/>',
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="7" fill="{AMBER}" stroke="{WHITE}" stroke-width="1.5"/>',
            f'<title>整体重心 CGx={balance.cg_x_mm:.1f}, CGz={balance.cg_z_mm:.1f} mm</title>',
            _text(cx + 15, cy - 10, "实际重心 CG", 11, AMBER, "start", 800),
            _text(cx + 15, cy + 5, f"CGz {balance.cg_z_mm:.1f} mm", 9, GRAPHITE, "start", 600),
            "</g>",
        ]
        parts.append(_text(gx + 10, gy + 16, "几何中心高度", 9, MUTED, "start", 600))

    parts.append(_dim_h(ox, ox + L, floor_y + 46, f"内长 {container.internal_length_mm} mm", "cg_height"))
    parts.append(_dim_v(ox - 46, oy, floor_y, f"内高 {container.internal_height_mm} mm", "cg_height"))
    parts.extend(_metric_panel(870, 190, 270, balance))
    parts.extend(_panel_note(870, 500, 270, "CGz 从柜底起算，虚线为柜内净高一半。"))
    return _wrap_svg(width, height, "cg_height", "重心高度定位图", parts, draft, status)


def _balance_bars(balance: WeightBalance, container: ContainerProfile,
                  left_label: str, right_label: str,
                  left_mass: float, right_mass: float, left_share: float,
                  right_share: float, diff: float, diff_percent: float,
                  status: str | None, draft: bool, kind: str) -> str:
    width, height = 1100, 560
    title = "左右重量分布 · LEFT / RIGHT" if kind == "left_right" else "前后重量分布 · FRONT / BACK"
    subtitle = ("以集装箱中线 y=W/2 为界" if kind == "left_right"
                else "以集装箱中点 x=L/2 为界；前=箱头，后=箱门")
    parts = _analysis_header(title, subtitle, status, container, width)
    total = left_mass + right_mass
    x, y, bar_w, bar_h = 80, 220, 940, 86
    split = x + (bar_w * (left_mass / total) if total else bar_w / 2)
    parts += [
        f'<rect x="{x}" y="{y}" width="{bar_w}" height="{bar_h}" rx="8" fill="{WHITE}" stroke="{LINE}"/>',
        f'<rect x="{x}" y="{y}" width="{split - x:.1f}" height="{bar_h}" rx="8" fill="{PALETTE[0]}"/>',
        f'<rect x="{split:.1f}" y="{y}" width="{x + bar_w - split:.1f}" height="{bar_h}" rx="8" fill="{PALETTE[1]}"/>',
        _text(x + 18, y + 30, left_label, 14, WHITE, "start", 700),
        _text(x + 18, y + 58, f"{left_mass:,.1f} kg · {left_share * 100:.1f}%", 13, WHITE, "start", 600),
        _text(x + bar_w - 18, y + 30, right_label, 14, WHITE, "end", 700),
        _text(x + bar_w - 18, y + 58, f"{right_mass:,.1f} kg · {right_share * 100:.1f}%", 13, WHITE, "end", 600),
    ]
    # Midpoint reference line.
    mid = x + bar_w / 2
    parts += [
        _line(mid, y - 12, mid, y + bar_h + 12, GRAPHITE, 1.2, "4 4"),
        _text(mid, y - 18, "几何中线", 9, MUTED, "middle", 600),
    ]
    cards = [
        (left_label, f"{left_mass:,.1f} kg", f"{left_share * 100:.1f}%"),
        (right_label, f"{right_mass:,.1f} kg", f"{right_share * 100:.1f}%"),
        ("两侧差值", f"{diff:+,.1f} kg", f"{diff_percent:+.2f}%"),
        ("总重量", f"{total:,.1f} kg", "100.0%"),
    ]
    for index, (label, value, share) in enumerate(cards):
        cx = 80 + index * 235
        parts += [
            f'<rect x="{cx}" y="350" width="215" height="92" rx="8" fill="{WHITE}" stroke="{LINE}"/>',
            _text(cx + 14, 376, label, 11, MUTED),
            _text(cx + 14, 408, value, 18, GRAPHITE, "start", 700),
            _text(cx + 14, 428, share, 11, MUTED),
        ]
    parts.append(_text(80, 486, "仅展示重量统计与几何分布，不据此判定左右/前后配重是否安全。", 10, MUTED))
    return _wrap_svg(width, height, kind, title, parts, draft, status)


def _zones(balance: WeightBalance, container: ContainerProfile,
           status: str | None, draft: bool) -> str:
    width, height = 1200, 540
    parts = _analysis_header("纵向分区重量 · LONGITUDINAL ZONES",
                             "按货物重心 x 归属到等长四区 · 单位 mm / kg", status, container, width)
    x, y, bar_w, bar_h = 80, 230, 1040, 96
    parts.append(f'<rect x="56" y="160" width="{width - 112}" height="320" rx="10" fill="{WHITE}" stroke="{LINE}"/>')
    zone_width = bar_w / len(balance.zones) if balance.zones else bar_w
    for index, zone in enumerate(balance.zones):
        zx = x + index * zone_width
        mass = zone.get("mass_kg", 0)
        share = zone.get("share", 0)
        fill = PALETTE[index % len(PALETTE)]
        parts += [
            f'<rect x="{zx:.1f}" y="{y}" width="{zone_width:.1f}" height="{bar_h}" '
            f'fill="{fill}" fill-opacity="{0.35 + min(0.55, share):.2f}" stroke="{WHITE}" stroke-width="2"/>',
            _text(zx + 12, y + 28, f"Z{index + 1}", 15, WHITE, "start", 800),
            _text(zx + 12, y + 52, f"{mass:,.1f} kg", 13, WHITE, "start", 700),
            _text(zx + 12, y + 72, f"{share * 100:.1f}%", 11, WHITE, "start", 600),
            _text(zx + 12, y + bar_h + 22, f"{zone.get('from_mm', 0):.0f}–{zone.get('to_mm', 0):.0f} mm",
                  9, GRAPHITE, "start", 600),
        ]
    if balance.cg_x_mm is not None:
        cgx = x + (balance.cg_x_mm / container.internal_length_mm) * bar_w
        parts += [
            f'<g data-cg="true" data-cg-x="{balance.cg_x_mm:g}">',
            _line(cgx, y - 22, cgx, y + bar_h + 18, AMBER, 2.2, "6 4"),
            f'<circle cx="{cgx:.1f}" cy="{y - 22:.1f}" r="6" fill="{AMBER}" stroke="{WHITE}" stroke-width="1.4"/>',
            _text(cgx, y - 34, f"CGx {balance.cg_x_mm:.0f}", 10, AMBER, "middle", 800),
            "</g>",
        ]
    parts.append(_dim_h(x, x + bar_w, y + bar_h + 54, f"内长 {container.internal_length_mm} mm", "zones"))
    parts.append(_text(80, 438, "分区重量 = 每件货物 100% 归入其重心 x 所在区；四区合计必须等于装柜总重量。",
                       10, MUTED))
    parts.append(_text(80, 458, f"合计校验：{sum(z.get('mass_kg', 0) for z in balance.zones):,.1f} kg / "
                                f"装柜总重 {balance.total_mass_kg:,.1f} kg", 11, GRAPHITE, "start", 700))
    return _wrap_svg(width, height, "zones", "纵向分区重量图", parts, draft, status)


def render_analysis(kind: str, placements: list[Placement], container: ContainerProfile,
                    status: str | None = None, draft: bool = False) -> str:
    balance = compute_balance(placements, container)
    if kind == "cg_plan":
        return _cg_plan(balance, container, status, draft)
    if kind == "cg_height":
        return _cg_height(balance, container, status, draft)
    if kind == "left_right":
        return _balance_bars(balance, container, "左侧 LEFT", "右侧 RIGHT",
                             balance.left_mass_kg, balance.right_mass_kg,
                             balance.left_share, balance.right_share,
                             balance.left_right_difference_kg,
                             balance.left_right_difference_percent,
                             status, draft, "left_right")
    if kind == "front_back":
        return _balance_bars(balance, container, "前半 FRONT", "后半 BACK",
                             balance.front_half_mass_kg, balance.back_half_mass_kg,
                             balance.front_share, balance.back_share,
                             balance.front_back_difference_kg,
                             balance.front_back_difference_percent,
                             status, draft, "front_back")
    if kind == "zones":
        return _zones(balance, container, status, draft)
    raise KeyError(f"unknown analysis view: {kind}")
