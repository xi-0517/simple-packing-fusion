"""On-site loading guide export (P6) from the SAME authoritative result.

Produces a step-by-step, layer-by-layer loading instruction document (PDF).
It NEVER re-solves: every coordinate, tier, support and exception comes from
the full_load result (arrangement items + per_bin coords).  This is an additive
export, independent of the already-verified report_pdf.py main flow.
"""

from __future__ import annotations

from .report_pdf import _Doc, INK, NAVY


def _build_layers(result: dict) -> dict:
    """Group placed items by slot -> tier -> base stack, from authoritative data."""
    items = (result.get("arrangement") or {}).get("items") or []
    layers: dict[int, dict[int, list[dict]]] = {}
    for it in items:
        slot = int(it.get("slot") or 0)
        tier = int(it.get("tier") if it.get("tier") is not None else 0)
        layers.setdefault(slot, {}).setdefault(tier, []).append(it)
    return layers


def build_loading_guide_pdf(result: dict, file_name: str | None = None,
                            report_name: str | None = None) -> bytes:
    """Export a layer-by-layer on-site loading guide as PDF bytes."""
    doc = _Doc(result, file_name)
    final = result.get("result") or {}
    layers = _build_layers(result)

    doc.new_page("现场装柜指导 · 逐层装载顺序")
    doc.section("使用说明")
    if report_name:
        doc.para(f"报告名称：{report_name}")
    doc.para("本指导来自同一份已算装载结果，不重新计算坐标；每件给出柜位、层级、坐标、方向、承托件与例外。")
    doc.para("装载顺序按「先底层、后上层」编排；同层内按 x 由柜头到柜门、y 由左壁到右壁排序，便于现场从上到下、从里到外执行。")
    doc.para("Shadow 研究输出：本指导不构成出运许可，顶载证据、绑扎与固定设施仍须现场确认。")

    for slot in sorted(layers):
        tiers = layers[slot]
        bin_meta = next((b for b in (final.get("per_bin") or []) if b.get("slot") == slot), {})
        doc.section(f"柜位 {slot + 1} · 共 {len(tiers)} 层 · 装入 {bin_meta.get('placed', '—')} 件",
                    f"本柜件数 {bin_meta.get('count', '—')}")
        for tier in sorted(tiers):
            rows = sorted(tiers[tier], key=lambda i: (float(i.get("x") or 0), float(i.get("y") or 0)))
            doc.para(f"第 {tier} 层（{len(rows)} 件）：按下列顺序摆放", size=8.0, color=NAVY)
            table_rows = []
            for seq, it in enumerate(rows, 1):
                exc = it.get("exception_codes") or []
                table_rows.append([
                    seq,
                    it.get("cargo_id"),
                    (it.get("cargo_name") or "")[:18],
                    f"{it.get('x')},{it.get('y')},{it.get('z')}",
                    f"{it.get('length_mm')}x{it.get('width_mm')}x{it.get('height_mm')}",
                    "旋转90" if it.get("rotated") else "原向",
                    ",".join(it.get("support_below") or []) or "地面",
                    ",".join(exc) if exc else "—",
                ])
            doc.table(
                ["序", "编号", "名称", "坐标(x,y,z)", "尺寸mm", "方向", "承托件", "例外"],
                table_rows,
                [26, 70, 118, 96, 130, 52, 118, 80],
                size=6.8,
            )

    # weight / fixing notes section
    doc.new_page("固定设施与待确认事项")
    doc.section("承压与固定提醒")
    doc.para("· 上层货物对下层产生的累计毛重须不超过下层声明顶载；缺少顶载声明的件在报告中标记为未验证，不得视为无限承载。")
    doc.para("· 桶装货需防滚/防滑，铸件与设备需垫木、支架或绑扎；固定设施占用空间未计入本几何结果，现场须预留。")
    doc.para("· 跨柜同名货、同柜混色等属偏好/目标偏差，已在逐件例外列标出，供现场复核，不作为硬违规。")

    doc.footer()
    try:
        doc.doc.subset_fonts()  # 全量 simhei ~9 MB -> 子集通常 <300 KB
    except Exception:
        pass
    payload = doc.doc.tobytes(garbage=3, deflate=True)
    doc.doc.close()
    return payload
