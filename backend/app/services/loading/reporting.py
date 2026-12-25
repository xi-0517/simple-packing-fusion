"""Report and spreadsheet export generated from the canonical plan.

Both outputs read the same ``plan`` object as the SVG diagrams and the API:
there is no second source of truth.  The HTML report is print-ready (A4) and
embeds the deterministic SVGs; the XLSX export contains the summary, the
normalized manifest, the placements and the validation findings.
"""

from __future__ import annotations

import html
import json
from io import BytesIO
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .condition_library import describe_same_size
from .container_specs import ContainerProfile
from .diagrams import render_view
from .solver import Placement
from . import weight_semantics as wsem

_NAVY = "0B1F3A"
_AMBER = "D97706"
_RED = "B91C1C"
_GREEN = "15803D"
_LIGHT = "F3F6FA"
_LINE = "D7E0EA"

_STATUS_LABEL = {
    "FEASIBLE": ("可行 FEASIBLE", "#15803D"),
    "CONDITIONAL": ("条件性 CONDITIONAL", "#D97706"),
    "INFEASIBLE": ("不可行 INFEASIBLE", "#B91C1C"),
    "NOT_ENOUGH_DATA": ("数据不足 NOT ENOUGH DATA", "#64748B"),
}


def _placements(plan: dict) -> list[Placement]:
    allowed = Placement.__dataclass_fields__.keys()
    return [Placement(**{k: v for k, v in item.items() if k in allowed})
            for item in (plan.get("solve", {}).get("placements") or [])]


def _container(plan: dict) -> ContainerProfile:
    data = plan.get("container") or {}
    allowed = ContainerProfile.__dataclass_fields__.keys()
    return ContainerProfile(**{k: v for k, v in data.items() if k in allowed})


def _e(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def _safe_text(value: Any) -> Any:
    """Neutralise spreadsheet formula injection in exported text cells."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


def _num(value: Any, digits: int = 1) -> str:
    if value is None or value == "":
        return "—"
    try:
        text = f"{float(value):,.{digits}f}"
    except (TypeError, ValueError):
        return _e(value)
    if digits > 0 and "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _contained_items(manifest_entry: dict) -> list[dict]:
    return list(manifest_entry.get("contained_items") or [])


def _single_unit_weight(manifest_entry: dict) -> float | None:
    items = _contained_items(manifest_entry)
    if len(items) != 1:
        return None
    value = items[0].get("unit_weight_kg")
    return float(value) if isinstance(value, (int, float)) else None


def _planned_mass(entry) -> float | None:
    """Mass the solver planned with, for manifest dicts and placements alike.

    ``gross_weight_kg`` is deliberately empty when the source declared only a
    net weight, so reading that field alone would print a dash for every carton
    of such a shipment.
    """
    if isinstance(entry, dict):
        for name in ("planning_mass_kg", "gross_weight_kg", "net_weight_kg"):
            value = entry.get(name)
            if isinstance(value, (int, float)):
                return float(value)
        return None
    for name in ("planning_mass_kg", "gross_weight_kg", "net_weight_kg"):
        value = getattr(entry, name, None)
        if isinstance(value, (int, float)):
            return float(value)
    return None


def _mass_basis_label(entry) -> str:
    """Chinese label for a manifest/placement weight basis, never a raw code."""
    basis = (entry.get("planning_mass_basis") if isinstance(entry, dict)
             else getattr(entry, "planning_mass_basis", None))
    if basis is None:
        basis = (entry.get("gross_weight_basis") if isinstance(entry, dict)
                 else getattr(entry, "gross_weight_basis", None))
    return wsem.label(wsem.normalise_basis(basis), short=True)


def _source_weight_label(value) -> str:
    """Say which weight the source total is, in words a reader can act on."""
    return {"net": "净重", "gross": "毛重"}.get(str(value or ""), "未标注")


#: Reconciliation state and payload basis, in words rather than machine codes.
_WEIGHT_STATUS_ZH = {
    "RECONCILED": "已对账一致",
    "RECONCILIATION_WARNING": "对账存在差异",
    "NO_DECLARATION": "表尾无声明",
    "UNREADABLE": "表尾无法读取",
}
_PAYLOAD_BASIS_ZH = {
    "VERIFIED_GROSS": "已核实毛重",
    "DECLARED_GROSS_ONLY": "仅有整票毛重声明",
    "NET_ONLY": "仅有净重",
    "MISSING": "无可用重量",
}


def _weight_status_label(value) -> str:
    return _WEIGHT_STATUS_ZH.get(str(value or ""), str(value or "—"))


def _payload_basis_label(value) -> str:
    return _PAYLOAD_BASIS_ZH.get(str(value or ""), str(value or "—"))


def _weight_difference_text(quality: dict) -> str:
    """The difference, or an honest statement that it cannot be computed."""
    value = quality.get("weight_difference_kg")
    if isinstance(value, (int, float)):
        return (f"{_num(value, 1)} kg · 对账状态 "
                f"{_weight_status_label(quality.get('weight_evidence', {}).get('status'))}")
    if quality.get("weight_difference_scope") == "SUBSET":
        return "本柜只装整票的一部分，声明值属整票，未做整票对账"
    return "无法对账（缺少可比声明值）"


def _weight_evidence_rows(quality: dict) -> list[tuple[str, str]]:
    """The nine numbers a reader needs before trusting any weight statement.

    Net detail, declared net, declared gross, per-container gross subtotal, the
    known gross, the provisional planning mass, where the weight came from, the
    difference and the verdict.  They are listed separately because collapsing
    them into one "total weight" is exactly how a net weight gets called gross.
    """
    ev = quality.get("weight_evidence") or {}

    def kg(value) -> str:
        return f"{_num(value, 1)} kg" if isinstance(value, (int, float)) else "—"

    def cell(value) -> str:
        return f"来源单元格 {value}" if value else "未识别到来源单元格"

    verified = bool(quality.get("formal_payload_verified"))
    status = _weight_status_label(ev.get("status"))
    return [
        ("明细净重合计", kg(quality.get("total_net_weight_kg"))),
        ("源表声明净重", f"{kg(ev.get('declared_net_kg'))} · {cell(ev.get('declared_net_cell'))}"),
        ("源表声明毛重", f"{kg(ev.get('declared_gross_kg'))} · {cell(ev.get('declared_gross_cell'))}"),
        ("分柜声明毛重合计",
         f"{kg(ev.get('container_gross_total_kg'))} · 各柜 G.W. 小计之和"),
        ("实际已知毛重", kg(quality.get("total_gross_weight_kg"))
         if quality.get("total_gross_weight_kg") is not None else "来源未声明任何毛重"),
        ("暂定规划质量", f"{kg(quality.get('total_planning_mass_kg'))} · "
                    f"{quality.get('planning_mass_basis_label') or '未标注'}"),
        ("重量来源", f"对账状态 {status} · 载荷口径 {_payload_basis_label(ev.get('payload_basis'))}"),
        ("重量差异 / 对账状态", _weight_difference_text(quality)),
        ("载荷结论", "可作正式结论（全部为来源声明毛重）" if verified
         else "暂定（含净重或未核实口径，不能作为正式毛重结论）"),
    ]


def _strategy_note_html(plan: dict) -> str:
    """One paragraph explaining the strategy that produced this plan.

    Returning "" for an unknown code is deliberate: a note that describes the
    wrong strategy is worse than no note at all.
    """
    strategy = plan.get("strategy") or {}
    code = str(strategy.get("strategy_code") or "")
    layers = plan.get("layer_summary") or {}
    if code == "ONE_SIDE_COMPACT":
        return (
            '<div class="note"><strong>ONE_SIDE_COMPACT 单侧集中式紧凑布局</strong>：目标侧 '
            + _e(strategy.get("target_side", "LEFT"))
            + "；主装载区 " + _num(strategy.get("target_width_ratio", 0) * 100, 0)
            + "%；弹性缓冲区 " + _num(strategy.get("buffer_ratio", 0) * 100, 0)
            + "%；最小预留区 " + _num(strategy.get("minimum_reserved_ratio", 0) * 100, 0)
            + "%；扩展 " + ("开启，实际扩展 "
                        + _num(strategy.get("actual_expansion_width_mm"), 0) + " mm"
                        if strategy.get("allow_expansion") else "关闭")
            + "；右侧 20% 强制预留区不可侵入。</div>"
        )
    if code == "TWO_LAYER_WEIGHT_AWARE":
        return (
            '<div class="note"><strong>TWO_LAYER_WEIGHT_AWARE 智能双层重量优先</strong>：目标层数 '
            + _num(strategy.get("target_layers"), 0)
            + "；大体积/大重量优先下层、轻小货物优先上层；下层 "
            + _num(layers.get("bottom_count"), 0) + " 件/"
            + _num(layers.get("bottom_mass_kg"), 1) + " kg；上层 "
            + _num(layers.get("top_count"), 0) + " 件/"
            + _num(layers.get("top_mass_kg"), 1) + " kg；货垛 "
            + _num(layers.get("stack_count"), 0) + " 组；承压待确认 "
            + _num(layers.get("top_load_unverified_count"), 0)
            + " 项。未知顶载仅作几何试排，不构成承压合格。</div>"
        )
    if code == "N_LAYER_CONSTRAINT_AWARE":
        return (
            '<div class="note"><strong>N_LAYER_CONSTRAINT_AWARE 原生多层约束求解</strong>：层数上限 '
            + _num(strategy.get("target_layers"), 0)
            + "；同底面积成链、重货在下、100% 支撑；地面货垛 "
            + _num(layers.get("stack_count"), 0) + " 组（底层 "
            + _num(layers.get("bottom_count"), 0) + " 件/"
            + _num(layers.get("bottom_mass_kg"), 1) + " kg，上层 "
            + _num(layers.get("top_count"), 0) + " 件/"
            + _num(layers.get("top_mass_kg"), 1) + " kg）；同尺寸摞放："
            + _e(describe_same_size(strategy))
            + "；承压待确认 " + _num(layers.get("top_load_unverified_count"), 0)
            + " 项。未知顶载仅作几何试排，不构成承压合格。</div>"
        )
    return ""


def _status(value: str | None) -> tuple[str, str]:
    return _STATUS_LABEL.get(value or "", (value or "DRAFT", "#64748B"))


def _strategy_label(plan: dict) -> str:
    """Name the strategy that actually produced this plan.

    The workbook used to answer this with a two-way test: two-layer, or else
    "ONE_SIDE_COMPACT".  Every native N-layer plan was therefore exported under
    another strategy's name.  The label now follows the code in the plan.
    """
    strategy = plan.get("strategy") or {}
    if not strategy:
        return "常规策略"
    code = str(strategy.get("strategy_code") or "")
    layers = strategy.get("target_layers")
    if code == "TWO_LAYER_WEIGHT_AWARE":
        return ("TWO_LAYER_WEIGHT_AWARE / 目标2层 / 重货在下轻货在上 / "
                "几何试排，承压待确认")
    if code == "N_LAYER_CONSTRAINT_AWARE":
        text = (f"N_LAYER_CONSTRAINT_AWARE / 原生{layers or '?'}层上限 / "
                "同底面积成链 / 重货在下 / 100% 支撑")
        mode = str(strategy.get("same_size_stacking") or "off").lower()
        if mode in ("preferred", "only"):
            text += f" / 同尺寸摞放：{describe_same_size(strategy)}"
        return text + " / 几何试排，承压待确认"
    if code == "ONE_SIDE_COMPACT":
        return ("ONE_SIDE_COMPACT / 目标侧 "
                + str(strategy.get("target_side", "LEFT"))
                + " / 主区50% / 缓冲30% / 预留20% / 扩展"
                + ("开启" if strategy.get("allow_expansion") else "关闭"))
    return code or "常规策略"


def _conditions_html(plan: dict) -> str:
    """What this run was asked to do, and what the solver says it did.

    A plan without this block reads like a neutral arrangement.  It is not: the
    stacking rule can be a hard filter, the compactness target is a heuristic
    that only ranks, and a condition may have been scoped to another container.
    Saying which is which is the difference between a report and a decoration.
    """
    conditions = plan.get("conditions") or []
    same_size = plan.get("same_size") or {}
    density = plan.get("density") or {}
    scope = plan.get("conditions_scope") or {}

    rows: list[str] = []
    for item in conditions:
        parameters = item.get("parameters") or {}
        params = "、".join(f"{key}={value}" for key, value in parameters.items()) or "—"
        applies = item.get("applies_to")
        scope_text = "全部柜位" if not applies else "、".join(str(x) for x in applies)
        rows.append(
            '<tr><td><strong>' + _e(item.get("name") or item.get("condition_id")) + '</strong></td>'
            '<td>' + _e(item.get("condition_type") or "—") + '</td>'
            '<td>' + _e(params) + '</td><td>' + _e(scope_text) + '</td></tr>')
    if not rows:
        rows.append('<tr><td colspan="4" class="muted">本次未启用附加条件</td></tr>')

    execution: list[str] = []
    if same_size:
        execution.append(
            f"同尺寸摞放：{_e(describe_same_size({'same_size_stacking': same_size.get('mode')}))}"
            f"；容差 {_num(same_size.get('tolerance_mm'), 0)} mm；"
            f"货垛 {_num(same_size.get('stack_count'), 0)} 组，满足 "
            f"{_num(same_size.get('satisfied_stacks'), 0)} 组，混尺寸 "
            f"{_num(same_size.get('mixed_stacks'), 0)} 组"
            + ("（该模式为硬约束）" if same_size.get("hard") else "（该模式仅为偏好）"))
    if density.get("enabled"):
        execution.append(
            "密集排列：已启用（" + _e(density.get("method") or "HEURISTIC") + "）；"
            + _e(density.get("method_note") or "")
            + f"；包络内未用底面 {_num(density.get('unused_inside_envelope_m2'), 3)} m²；"
            + _e(density.get("area_note") or ""))
    if scope:
        execution.append(
            "本次柜位 " + _e(scope.get("label") or "—") + " 实际执行："
            + _e("、".join(scope.get("applied") or []) or "无")
            + f"（整票共启用 {_num(scope.get('run_total'), 0)} 项）")
    if not execution:
        execution.append("未启用条件型求解参数。")

    return (
        '<section class="card"><h2>本次执行条件</h2>'
        '<table><thead><tr><th>条件</th><th>类型</th><th>参数</th><th>适用柜位</th></tr></thead>'
        '<tbody>' + "".join(rows) + '</tbody></table>'
        '<div class="note" style="margin-top:10px">'
        + "<br>".join(execution)
        + '</div></section>'
    )


def build_report_html(plan: dict, *, name: str, customer_name: str | None = None,
                      source_file_name: str | None = None,
                      created_at: str | None = None) -> str:
    container = _container(plan)
    placements = _placements(plan)
    unplaced = plan.get("solve", {}).get("unplaced") or []
    status = plan.get("status")
    status_label, status_color = _status(status)
    summary = plan.get("summary") or {}
    quality = plan.get("quality") or {}
    balance = (plan.get("validation") or {}).get("balance") or {}
    findings = (plan.get("validation") or {}).get("findings") or []
    manifest = plan.get("manifest") or []
    order = plan.get("loading_order") or []
    stack_groups = plan.get("stack_groups") or []

    views = {
        "isometric": render_view("isometric", placements, container, status, unplaced,
                                  strategy=plan.get("strategy")),
        "top": render_view("top", placements, container, status, unplaced,
                           strategy=plan.get("strategy")),
        "side": render_view("side", placements, container, status, unplaced,
                            strategy=plan.get("strategy")),
        "end": render_view("end", placements, container, status, unplaced,
                           strategy=plan.get("strategy")),
    }

    def kpi(label: str, value: str, note: str = "") -> str:
        return (f'<div class="kpi"><div class="kpi__label">{_e(label)}</div>'
                f'<div class="kpi__value">{_e(value)}</div>'
                f'<div class="kpi__note">{_e(note)}</div></div>')

    kpis = "".join([
        kpi("包装件数", f"{summary.get('placed_count', len(placements))} / {summary.get('package_count', quality.get('package_count', '—'))}",
            f"{summary.get('line_count', '—')} 个包装组 · {summary.get('contained_item_count', '—')} 个品名行"),
        kpi("已放置质量", f"{_num(summary.get('total_mass_kg'), 1)} kg",
            f"清单规划质量 {_num(quality.get('total_planning_mass_kg'), 1)} kg"
            + ("" if quality.get("formal_payload_verified")
               else "（非来源声明毛重）")),
        kpi("占用长度", f"{_num(summary.get('occupied_length_mm'), 0)} mm",
            f"沿柜长方向一维估计；剩余长 {_num(summary.get('remaining_length_mm'), 0)} mm。"
            "剩余空间为二维底面估计，不相连的空白区不得相加当作可用面积"),
        kpi("纵向重心偏移", f"{_num(balance.get('offset_x_from_mid_mm'), 1)} mm",
            f"相对箱中；横向 {_num(balance.get('offset_y_from_centre_mm'), 1)} mm"),
        kpi("垂直重心", f"{_num(balance.get('cg_z_mm'), 0)} mm",
            "相对箱底"),
        kpi("堆码", f"{summary.get('stacked_count', 0)} 件",
            f"{len(stack_groups)} 组；仅已确认数据"),
    ])

    weight_evidence_rows = "".join(
        f'<tr><th>{_e(label)}</th><td>{_e(value)}</td></tr>'
        for label, value in _weight_evidence_rows(quality)
    )

    issues_rows = "".join(
        f'<tr><td><span class="pill pill--{_e(i.get("severity"))}">{_e(i.get("severity"))}</span></td>'
        f'<td>{_e(i.get("code"))}</td><td>{_e(i.get("message"))}</td></tr>'
        for i in (quality.get("issues") or [])
    ) or '<tr><td colspan="3" class="muted">无数据质量告警</td></tr>'

    findings_rows = "".join(
        f'<tr><td><span class="pill pill--{_e(f.get("severity"))}">{_e(f.get("severity"))}</span></td>'
        f'<td>{_e(f.get("code"))}</td><td>{_e(f.get("message"))}</td></tr>'
        for f in findings
    ) or '<tr><td colspan="3" class="muted">无校验发现</td></tr>'

    order_rows = "".join(
        f'<tr><td>{_e(item.get("sequence"))}</td><td><strong>{_e(item.get("cargo_id"))}</strong></td>'
        f'<td>{_num(item.get("x"), 0)}</td><td>{_num(item.get("y"), 0)}</td>'
        f'<td>{_num(item.get("z"), 0)}</td><td>{_e(item.get("tier"))}</td>'
        f'<td>{_e("、".join(item.get("support_below") or [])) or "—"}</td></tr>'
        for item in order
    ) or '<tr><td colspan="7" class="muted">无已放置包装</td></tr>'

    placement_rows = "".join(
        f'<tr><td><strong>{_e(p.cargo_id)}</strong></td><td>{_num(p.x, 0)}</td>'
        f'<td>{_num(p.y, 0)}</td><td>{_num(p.z, 0)}</td>'
        f'<td>{_num(p.length_mm, 0)}×{_num(p.width_mm, 0)}×{_num(p.height_mm, 0)}</td>'
        f'<td>{_e(p.tier + 1)}</td><td>{_e("是" if p.rotated else "否")}</td>'
        f'<td>{_num(_planned_mass(p), 2)}</td>'
        f'<td>{_e("、".join(p.support_below)) or "—"}</td></tr>'
        for p in placements
    ) or '<tr><td colspan="9" class="muted">无已放置包装</td></tr>'

    manifest_rows = "".join(
        f'<tr><td>{_e(m.get("cargo_id"))}</td><td>{_e(m.get("description") or "—")}</td>'
        f'<td>{_e(m.get("package_type") or "—")}</td><td>{_num(m.get("quantity"), 0)}</td>'
        f'<td>{_num(_single_unit_weight(m), 3)}{"（多品名）" if len(_contained_items(m)) > 1 else ""}</td>'
        f'<td>{_num(m.get("package_count"), 0)}</td>'
        f'<td>{_num(m.get("length_mm"), 0)}×{_num(m.get("width_mm"), 0)}×{_num(m.get("height_mm"), 0)}</td>'
        f'<td>{_num(_planned_mass(m), 2)}</td>'
        f'<td>{_e(_mass_basis_label(m))}</td>'
        f'<td>{_e("是" if m.get("stackable") else "否")}</td>'
        f'<td>{_num(m.get("max_top_load_kg"), 1)}</td>'
        f'<td>{_num(m.get("max_stack_layers"), 0)}</td></tr>'
        for m in manifest
    ) or '<tr><td colspan="12" class="muted">无货物明细</td></tr>'

    contained_entries = [
        (m, item)
        for m in manifest
        for item in (m.get("contained_items") or [])
    ]
    contained_rows = "".join(
        f'<tr><td><strong>{_e(m.get("cargo_id"))}</strong></td>'
        f'<td>{_e(item.get("name") or "—")}</td>'
        f'<td>{_e(item.get("item_code") or "—")}</td>'
        f'<td>{_e(item.get("material") or "—")}</td>'
        f'<td>{_num(item.get("quantity"), 0)}</td>'
        f'<td>{_num(item.get("unit_weight_kg"), 3)}</td>'
        f'<td>{_num(item.get("line_weight_kg"), 3)}</td>'
        f'<td>{_e(item.get("source_row") or item.get("source_row_index"))}</td></tr>'
        for m, item in contained_entries
    )

    zone_rows = "".join(
        f'<tr><td>{_e(z.get("index"))}</td><td>{_num(z.get("from_mm"), 0)}–{_num(z.get("to_mm"), 0)}</td>'
        f'<td>{_num(z.get("mass_kg"), 1)}</td><td>{_num((z.get("share") or 0) * 100, 1)}%</td></tr>'
        for z in (balance.get("zones") or [])
    ) or '<tr><td colspan="4" class="muted">无分区数据</td></tr>'

    unplaced_html = ""
    if unplaced:
        unplaced_html = (
            '<section class="card danger"><h2>未装载货物</h2><table><thead><tr>'
            '<th>编号</th><th>原因</th></tr></thead><tbody>'
            + "".join(f'<tr><td><strong>{_e(u.get("cargo_id"))}</strong></td>'
                      f'<td>{_e(u.get("reason"))}</td></tr>' for u in unplaced)
            + "</tbody></table><p class=\"muted\">未装载件不会在图纸中绘制成已装柜；"
              "需要修改清单、箱型或装箱策略后重新计算。</p></section>"
        )

    notes = "".join(f"<li>{_e(n)}</li>" for n in (balance.get("notes") or []))
    strategy_note = _strategy_note_html(plan)
    conditions_html = _conditions_html(plan)
    meta = " · ".join(part for part in [
        f"方案：{_e(name)}",
        f"客户：{_e(customer_name)}" if customer_name else "",
        f"来源：{_e(source_file_name)}" if source_file_name else "",
        f"保存时间：{_e(created_at)}" if created_at else "",
    ] if part)

    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(name)} · 智能装柜方案</title>
<style>
:root {{ --navy:#{_NAVY}; --amber:#{_AMBER}; --line:#{_LINE}; --muted:#64748b; --bg:#{_LIGHT}; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:#1f2937;
  font-family:'Segoe UI','Microsoft YaHei','Noto Sans SC',Arial,sans-serif; font-size:13px; }}
.page {{ max-width:1480px; margin:0 auto; padding:28px 28px 48px; }}
.hero {{ background:var(--navy); color:#fff; border-radius:14px; padding:28px 32px;
  display:flex; justify-content:space-between; gap:24px; align-items:flex-start; }}
.hero h1 {{ margin:0 0 8px; font-size:28px; letter-spacing:.5px; }}
.hero p {{ margin:0; color:#c7d2e1; }}
.badge {{ display:inline-flex; align-items:center; gap:8px; border-radius:999px;
  padding:8px 16px; font-weight:700; color:{status_color}; background:#fff; white-space:nowrap; }}
.kpis {{ display:grid; grid-template-columns:repeat(6,1fr); gap:12px; margin:18px 0; }}
.kpi {{ background:#fff; border:1px solid var(--line); border-radius:12px; padding:14px 16px; }}
.kpi__label {{ color:var(--muted); font-size:11px; letter-spacing:.4px; text-transform:uppercase; }}
.kpi__value {{ font-size:22px; font-weight:700; margin:6px 0 4px; color:var(--navy); }}
.kpi__note {{ color:var(--muted); font-size:11px; }}
.card {{ background:#fff; border:1px solid var(--line); border-radius:12px;
  padding:18px 20px; margin:16px 0; break-inside:avoid; }}
.card h2 {{ margin:0 0 12px; font-size:16px; color:var(--navy);
  border-left:4px solid var(--amber); padding-left:10px; }}
.card.danger {{ border-color:#fecaca; background:#fff7f7; }}
.meta {{ color:var(--muted); margin:10px 2px 0; }}
.grid2 {{ display:grid; grid-template-columns:1fr 1fr; gap:16px; }}
.grid2 .card {{ margin:0; }}
figure {{ margin:0; }}
figure svg {{ width:100%; height:auto; display:block; border-radius:10px; }}
figcaption {{ color:var(--muted); font-size:11px; margin-top:6px; }}
table {{ width:100%; border-collapse:collapse; font-size:12px; }}
th {{ background:var(--navy); color:#fff; text-align:left; padding:8px 8px; font-weight:600; }}
td {{ padding:7px 8px; border-bottom:1px solid #eef2f7; vertical-align:top; }}
tbody tr:nth-child(even) td {{ background:#fafcff; }}
.pill {{ display:inline-block; border-radius:999px; padding:2px 8px; font-size:10px; font-weight:700; }}
.pill--error {{ background:#fee2e2; color:#b91c1c; }}
.pill--warning {{ background:#fef3c7; color:#b45309; }}
.pill--info {{ background:#e0f2fe; color:#0369a1; }}
.muted {{ color:var(--muted); }}
.note {{ background:#fffbeb; border:1px solid #fde68a; border-radius:10px; padding:12px 16px;
  color:#92400e; font-size:12px; }}
ul {{ margin:6px 0 0 18px; padding:0; }}
footer {{ color:var(--muted); font-size:11px; margin-top:24px; line-height:1.7; }}
@media (max-width:1100px) {{ .kpis {{ grid-template-columns:repeat(3,1fr); }} .grid2 {{ grid-template-columns:1fr; }} }}
@media (max-width:680px) {{ .kpis {{ grid-template-columns:1fr 1fr; }} .hero {{ flex-direction:column; }} }}
@media print {{
  body {{ background:#fff; }} .page {{ max-width:none; padding:0; }}
  .card, .kpi, figure {{ break-inside:avoid; }}
  .hero {{ border-radius:0; }}
  .no-print {{ display:none !important; }}
  @page {{ size:A4 landscape; margin:10mm; }}
}}
</style></head>
<body><div class="page">
<header class="hero">
  <div><h1>智能装柜方案 · {_e(name)}</h1>
  <p>{_e(container.code)} · {_e(container.name)} · 内尺寸 {container.internal_length_mm}×{container.internal_width_mm}×{container.internal_height_mm} mm</p>
  <p>{meta}</p></div>
  <div class="badge">● {_e(status_label)}</div>
</header>
<div class="kpis">{kpis}</div>

<section class="card"><h2>方案摘要与结论</h2>
<p><strong>状态：</strong>{_e(status_label)}。<strong>启发式：</strong>{_e((plan.get('solve') or {}).get('heuristic', '—'))}。</p>
<p class="muted">该方案由确定性矩形装箱启发式生成，不是全局最优解；总体积合格不等于可装柜。现场作业前需复核尺寸、箱门净空、固定方案与承运人要求。</p>
<div class="note">{_e((plan.get('options') or {}).get('stacking_note', ''))}</div>
{strategy_note}
</section>

{conditions_html}

<section class="card"><h2>三维总览</h2>
<figure>{views['isometric']}<figcaption>等轴三维视图，由 placement JSON 按真实 x/y/z 与尺寸绘制。</figcaption></figure>
</section>

<div class="grid2">
<section class="card"><h2>俯视图</h2><figure>{views['top']}</figure></section>
<section class="card"><h2>侧视图</h2><figure>{views['side']}</figure></section>
</div>
<div class="grid2">
<section class="card"><h2>端视图</h2><figure>{views['end']}</figure></section>
<section class="card"><h2>重量与重心</h2>
<table><tbody>
<tr><th>货物总质量</th><td>{_num(balance.get('total_mass_kg'), 1)} kg</td></tr>
<tr><th>质量基准</th><td>{_e(balance.get('weight_basis_label') or balance.get('mass_basis', '—'))}（已知质量 {_e(balance.get('known_mass_count', '—'))} / {_e(balance.get('total_package_count', '—'))} 件）</td></tr>
<tr><th>纵向重心 CG x</th><td>{_num(balance.get('cg_x_mm'), 1)} mm；偏移 {_num(balance.get('offset_x_from_mid_mm'), 1)} mm</td></tr>
<tr><th>横向重心 CG y</th><td>{_num(balance.get('cg_y_mm'), 1)} mm；偏移 {_num(balance.get('offset_y_from_centre_mm'), 1)} mm</td></tr>
<tr><th>垂直重心 CG z</th><td>{_num(balance.get('cg_z_mm'), 1)} mm</td></tr>
<tr><th>左侧 / 右侧质量</th><td>{_num(balance.get('left_mass_kg'), 1)} / {_num(balance.get('right_mass_kg'), 1)} kg</td></tr>
<tr><th>前半 / 后半质量</th><td>{_num(balance.get('front_half_mass_kg'), 1)} / {_num(balance.get('back_half_mass_kg'), 1)} kg</td></tr>
</tbody></table>
{('<ul>' + notes + '</ul>') if notes else ''}
</section>
</div>

{unplaced_html}

<section class="card"><h2>装柜顺序（前 → 门）</h2>
<table><thead><tr><th>序</th><th>包装</th><th>x mm</th><th>y mm</th><th>z mm</th><th>层</th><th>支撑</th></tr></thead>
<tbody>{order_rows}</tbody></table></section>

<section class="card"><h2>货物明细（源表标准化）</h2>
<table><thead><tr><th>编号</th><th>品名</th><th>包装</th><th>数量</th><th>单重 kg/件</th><th>数量件</th>
<th>单件尺寸 mm</th><th>每箱规划质量 kg</th><th>重量口径</th><th>可堆码</th><th>允许顶载 kg</th><th>最大层数</th></tr></thead>
<tbody>{manifest_rows}</tbody></table></section>

{('<section class="card"><h2>包装内明细（合成重量依据）</h2><table><thead><tr>' +
  '<th>包装组</th><th>品名</th><th>品番</th><th>材质</th><th>数量</th>' +
  '<th>单重 kg</th><th>重量小计 kg</th><th>来源行</th></tr></thead><tbody>' +
  contained_rows + '</tbody></table>' +
  '<p class="muted">合成包装重量 = 组内各行重量小计之和；单件规划质量 = 合成重量 / 包装件数；口径按来源声明，未声明毛重时不标毛重。' +
  '</p></section>') if contained_entries else ''}

<section class="card"><h2>货位明细</h2>
<table><thead><tr><th>编号</th><th>x</th><th>y</th><th>z</th><th>摆放尺寸 mm</th><th>层</th>
<th>旋转</th><th>质量 kg</th><th>支撑</th></tr></thead><tbody>{placement_rows}</tbody></table></section>

<section class="card"><h2>重量证据链（统一口径）</h2>
<table><tbody>{weight_evidence_rows}</tbody></table>
<p class="muted">毛重为空表示来源没有声明毛重，不等于 0 kg；规划质量仍按来源声明的净重参与求解，
但载荷结论保持暂定。</p></section>

<div class="grid2">
<section class="card"><h2>数据质量与总计差异</h2>
<table><thead><tr><th>级别</th><th>代码</th><th>说明</th></tr></thead><tbody>{issues_rows}</tbody></table>
<p class="muted">来源声明：{_num(quality.get('source_weight_kg'), 1)} kg（{_e(_source_weight_label(quality.get('source_weight_type')))}）；明细规划质量：{_num(quality.get('total_planning_mass_kg'), 1)} kg；差额：{_num(quality.get('weight_difference_kg'), 1)} kg。</p>
</section>
<section class="card"><h2>独立校验发现</h2>
<table><thead><tr><th>级别</th><th>代码</th><th>说明</th></tr></thead><tbody>{findings_rows}</tbody></table></section>
</div>

<div class="grid2">
<section class="card"><h2>纵向分区载荷</h2>
<table><thead><tr><th>分区</th><th>x 范围 mm</th><th>质量 kg</th><th>占比</th></tr></thead><tbody>{zone_rows}</tbody></table>
<p class="muted">分区载荷用于解释重量分布，不等同于集卡轴荷或地板局部承载校核。</p></section>
<section class="card"><h2>堆码组</h2>
{'<table><thead><tr><th>底层</th><th>成员</th><th>层数</th></tr></thead><tbody>' + ''.join(f'<tr><td>{_e(g.get("base"))}</td><td>{_e("、".join(g.get("members") or []))}</td><td>{_e(g.get("layers"))}</td></tr>' for g in stack_groups) + '</tbody></table>' if stack_groups else '<p class="muted">本方案没有堆码组。</p>'}
</section>
</div>

<footer>
<p>{meta}</p>
<p>本报告由系统按 canonical loading plan 生成；图纸、表格和指标来自同一份 placement 数据。未配置权威平衡阈值时，系统只报告重心数值与偏移，不宣称平衡或轴荷合格。</p>
<p>不替代船公司箱规、专业装柜人员、包装承重复核、公路轴荷计算或船舶配载审批。</p>
</footer>
</div></body></html>"""


def _style_header(ws, row: int, columns: int) -> None:
    fill = PatternFill("solid", fgColor=_NAVY)
    font = Font(color="FFFFFF", bold=True, size=10)
    thin = Side(style="thin", color="D7E0EA")
    for col in range(1, columns + 1):
        cell = ws.cell(row=row, column=col)
        cell.fill = fill
        cell.font = font
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        cell.border = Border(bottom=thin)
    ws.row_dimensions[row].height = 26


def _set_widths(ws, widths: list[int]) -> None:
    for index, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(index)].width = width


def build_export_xlsx(plan: dict, *, name: str, customer_name: str | None = None,
                      source_file_name: str | None = None,
                      created_at: str | None = None) -> bytes:
    wb = Workbook()
    summary_ws = wb.active
    summary_ws.title = "方案摘要"

    container = _container(plan)
    placements = _placements(plan)
    summary = plan.get("summary") or {}
    quality = plan.get("quality") or {}
    balance = (plan.get("validation") or {}).get("balance") or {}
    status_label, _ = _status(plan.get("status"))

    rows: list[tuple[str, Any]] = [
        ("方案名称", name),
        ("方案状态", status_label),
        ("排布策略", _strategy_label(plan)),
        ("客户", customer_name or "—"),
        ("来源文件", source_file_name or "—"),
        ("保存时间", created_at or "—"),
        ("箱型", f"{container.code} · {container.name}"),
        ("内尺寸 mm", f"{container.internal_length_mm}×{container.internal_width_mm}×{container.internal_height_mm}"),
        ("内高（可装载高度）mm", container.internal_height_mm),
        # Reported next to the internal height, never instead of it: the roof
        # drop at the side walls is not a ceiling for the whole floor.
        ("边角高度（箱顶收边）mm",
         container.corner_height_mm if container.corner_height_mm is not None else "未录入"),
        ("边角高度性质",
         ("估算值" if getattr(container, "corner_height_is_approximate", False) else "已录入值")
         if container.corner_height_mm is not None else "—"),
        ("边角高度作用范围",
         "仅靠侧壁且顶部接近收边的提醒；不作为全箱限高，不覆盖内高"
         if container.corner_height_mm is not None else
         "未录入，该几何特征未参与碰撞校验"),
        ("箱门净空 mm", f"{container.door_width_mm}×{container.door_height_mm}"),
        ("最大载荷 kg", container.max_payload_kg),
        ("地板载荷 kg/m²", container.floor_load_kg_per_m2 if container.floor_load_kg_per_m2 is not None else "未配置"),
        ("包装件数", summary.get("package_count", quality.get("package_count"))),
        ("包装组数", summary.get("line_count")),
        ("包装内品名行数", summary.get("contained_item_count")),
        ("已放置", summary.get("placed_count", len(placements))),
        ("未放置", summary.get("unplaced_count", len(plan.get("solve", {}).get("unplaced") or []))),
        ("堆码件数", summary.get("stacked_count", 0)),
        ("货物总质量 kg", summary.get("total_mass_kg")),
        ("质量基准", balance.get("weight_basis_label") or balance.get("mass_basis")),
        ("CG x / y / z mm", f"{balance.get('cg_x_mm')} / {balance.get('cg_y_mm')} / {balance.get('cg_z_mm')}"),
        ("纵向偏移 mm", balance.get("offset_x_from_mid_mm")),
        ("横向偏移 mm", balance.get("offset_y_from_centre_mm")),
        ("占用长度 mm", summary.get("occupied_length_mm")),
        ("剩余长度 mm", summary.get("remaining_length_mm")),
        ("最高装载 mm", summary.get("max_loaded_height_mm")),
        ("来源声明重量 kg", quality.get("source_weight_kg")),
        ("来源声明重量口径", _source_weight_label(quality.get("source_weight_type"))),
        ("明细毛重合计 kg", quality.get("total_gross_weight_kg")),
        ("明细净重合计 kg", quality.get("total_net_weight_kg")),
        ("暂定规划质量合计 kg", quality.get("total_planning_mass_kg")),
        ("规划质量标准", quality.get("planning_mass_basis_label")),
        ("载荷结论可否正式", "可" if quality.get("formal_payload_verified") else "暂定（净重/未核实）"),
        ("重量差额 kg", quality.get("weight_difference_kg") if
         quality.get("weight_difference_kg") is not None else
         ("本柜为部分货物，未做整票对账" if quality.get("weight_difference_scope") == "SUBSET"
          else "—")),
        ("来源体积 m³", quality.get("source_volume_m3")),
        ("明细重算体积 m³", quality.get("total_volume_m3")),
        ("体积差额 m³", quality.get("volume_difference_m3")),
        ("容器参数来源", container.provenance),
    ]
    # The spreadsheet has to say what the run was asked to do, not just what it
    # measured.  A reader comparing two exported plans otherwise cannot tell a
    # hard stacking rule from a preference, or a heuristic ranking from a fact.
    conditions = plan.get("conditions") or []
    rows.append(("本次启用条件", "、".join(
        str(item.get("name") or item.get("condition_id")) for item in conditions) or "无"))
    for item in conditions:
        applies = item.get("applies_to")
        rows.append((
            f"条件 · {item.get('name') or item.get('condition_id')}",
            f"类型 {item.get('condition_type') or '—'}；参数 "
            + (json.dumps(item.get("parameters") or {}, ensure_ascii=False,
                          sort_keys=True))
            + "；适用 " + ("、".join(str(x) for x in applies) if applies else "全部柜位"),
        ))
    same_size = plan.get("same_size") or {}
    if same_size:
        rows.append(("同尺寸摞放执行", (
            f"{describe_same_size({'same_size_stacking': same_size.get('mode')})}；"
            f"货垛 {same_size.get('stack_count', 0)} 组，满足 "
            f"{same_size.get('satisfied_stacks', 0)} 组，混尺寸 {same_size.get('mixed_stacks', 0)} 组"
            + ("（硬约束）" if same_size.get("hard") else "（偏好）"))))
    density = plan.get("density") or {}
    if density.get("enabled"):
        rows.append(("密集排列执行", (
            f"{density.get('method', 'HEURISTIC')}；包络内未用底面 "
            f"{density.get('unused_inside_envelope_m2', '—')} m²")))
        rows.append(("剩余空间口径", density.get("area_note") or
                     "二维底面估计；不相连的空白区不得相加当作可用面积"))
    scope = plan.get("conditions_scope") or {}
    if scope:
        rows.append(("本柜实际执行条件", (
            f"{scope.get('label', '—')}：" + ("、".join(scope.get("applied") or []) or "无")
            + f"；整票启用 {scope.get('run_total', 0)} 项")))
    summary_ws.append(["字段", "值"])
    _style_header(summary_ws, 1, 2)
    for label, value in rows:
        summary_ws.append([_safe_text(label), _safe_text(value)])
    _set_widths(summary_ws, [26, 64])
    summary_ws.freeze_panes = "A2"

    manifest_ws = wb.create_sheet("货物明细")
    headers = ["编号", "品名", "包装", "数量", "单重 kg/件", "数量件",
               "长 mm", "宽 mm", "高 mm", "每箱规划质量 kg", "行规划质量 kg", "重量口径",
               "可旋转", "可堆码", "允许顶载 kg", "最大层数", "重量说明", "来源行"]
    manifest_ws.append(headers)
    _style_header(manifest_ws, 1, len(headers))
    for m in plan.get("manifest") or []:
        refs = m.get("source_refs") or []
        source = "; ".join(
            f"{r.get('sheet')}!{r.get('column')}{int(r.get('row_index', 0)) + 1}"
            for r in refs[:3]
        )
        count = m.get("package_count") or 1
        per = _planned_mass(m)
        manifest_ws.append([
            _safe_text(m.get("cargo_id")), _safe_text(m.get("description")),
            _safe_text(m.get("package_type")),
            m.get("quantity"), _single_unit_weight(m), count,
            m.get("length_mm"), m.get("width_mm"),
            m.get("height_mm"), per, (per * count) if per is not None else None,
            _safe_text(_mass_basis_label(m)), "是" if m.get("can_rotate_90") else "否",
            "是" if m.get("stackable") else "否", m.get("max_top_load_kg"),
            m.get("max_stack_layers"), _safe_text(m.get("weight_note")), _safe_text(source),
        ])
    _set_widths(manifest_ws, [14, 22, 12, 9, 12, 9, 10, 10, 10, 13, 13, 14, 9, 9, 13, 10, 34, 24])
    manifest_ws.freeze_panes = "A2"

    contained_entries = [
        (m, item)
        for m in (plan.get("manifest") or [])
        for item in (m.get("contained_items") or [])
    ]
    if contained_entries:
        contained_ws = wb.create_sheet("包装内明细")
        contained_headers = ["包装组", "品名", "品番", "材质", "数量",
                             "单重 kg", "重量小计 kg", "来源行", "来源单元格"]
        contained_ws.append(contained_headers)
        _style_header(contained_ws, 1, len(contained_headers))
        for m, item in contained_entries:
            refs = item.get("source_refs") or []
            source = "; ".join(
                f"{r.get('sheet')}!{r.get('column')}{int(r.get('row_index', 0)) + 1}"
                for r in refs[:3]
            )
            contained_ws.append([
                _safe_text(m.get("cargo_id")), _safe_text(item.get("name")),
                _safe_text(item.get("item_code")), _safe_text(item.get("material")),
                item.get("quantity"), item.get("unit_weight_kg"),
                item.get("line_weight_kg"),
                item.get("source_row") or item.get("source_row_index"),
                _safe_text(source),
            ])
        _set_widths(contained_ws, [12, 26, 18, 12, 9, 12, 14, 9, 30])
        contained_ws.freeze_panes = "A2"

    placement_ws = wb.create_sheet("装柜位置")
    headers = ["顺序", "编号", "x mm", "y mm", "z mm", "摆放长", "摆放宽", "高",
               "层", "旋转", "质量 kg", "质量基准", "支撑", "告警"]
    placement_ws.append(headers)
    _style_header(placement_ws, 1, len(headers))
    order = {item.get("cargo_id"): item.get("sequence") for item in (plan.get("loading_order") or [])}
    for p in placements:
        placement_ws.append([
            order.get(p.cargo_id), _safe_text(p.cargo_id), p.x, p.y, p.z, p.length_mm,
            p.width_mm, p.height_mm, p.tier + 1, "是" if p.rotated else "否",
            _planned_mass(p), _safe_text(wsem.label(p.mass_basis)), _safe_text(", ".join(p.support_below)),
            _safe_text("; ".join(p.warnings)),
        ])
    _set_widths(placement_ws, [8, 14, 10, 10, 10, 11, 11, 9, 7, 8, 11, 11, 18, 40])
    placement_ws.freeze_panes = "A2"

    issues_ws = wb.create_sheet("校验与风险")
    issues_ws.append(["类别", "级别", "代码", "说明"])
    _style_header(issues_ws, 1, 4)
    for item in (quality.get("issues") or []):
        issues_ws.append(["数据质量", item.get("severity"), _safe_text(item.get("code")),
                          _safe_text(item.get("message"))])
    for item in ((plan.get("validation") or {}).get("findings") or []):
        issues_ws.append(["独立校验", item.get("severity"), _safe_text(item.get("code")),
                          _safe_text(item.get("message"))])
    for item in (plan.get("solve", {}).get("unplaced") or []):
        issues_ws.append(["未装载", "error", "UNPLACED",
                          _safe_text(f"{item.get('cargo_id')}: {item.get('reason')}")])
    _set_widths(issues_ws, [12, 10, 24, 100])
    issues_ws.freeze_panes = "A2"

    output = BytesIO()
    wb.save(output)
    return output.getvalue()
