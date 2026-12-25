"""Excel export for the simple packing result.

The workbook is written from the result dict only -- it never opens the source
packing list, so an export can never alter the uploaded document.  Each sheet
names the module and rule version so a file found later can be traced back to
the rule set that produced it.
"""

from __future__ import annotations

import io

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .rules import MODULE_ID, RULE_VERSION

_HEADER_FILL = PatternFill("solid", fgColor="123D70")
_HEADER_FONT = Font(color="FFFFFF", bold=True, size=10)
_TITLE_FONT = Font(bold=True, size=13, color="123D70")
_THIN = Side(style="thin", color="D6DEE8")
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)


def _sheet(workbook: Workbook, title: str, headers: list[str], rows: list[list],
           widths: list[int] | None = None):
    sheet = workbook.create_sheet(title)
    sheet.append(headers)
    for cell in sheet[1]:
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = _BORDER
    for row in rows:
        sheet.append(row)
    for index, width in enumerate(widths or [], start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.freeze_panes = "A2"
    sheet.row_dimensions[1].height = 28
    return sheet


def build_export(result: dict) -> bytes:
    workbook = Workbook()
    cover = workbook.active
    cover.title = "装箱汇总"

    summary = result.get("summary") or {}
    status = result.get("status") or {}
    container = result.get("container") or {}
    request = result.get("request") or {}

    cover["A1"] = "简易智能装箱 · 装箱结果"
    cover["A1"].font = _TITLE_FONT
    cover["A2"] = f"模块标识：{result.get('module') or MODULE_ID}　规则版本：{result.get('rule_version') or RULE_VERSION}"
    cover["A3"] = f"结果编号：{result.get('result_id') or ''}"
    cover["A4"] = ("说明：本工作簿由装箱结果生成，不修改源箱单；25 kg 为本模块规划规则，"
                   "不代表包装承压能力，也未验证海运绑扎与抗倾覆。")
    cover["A4"].alignment = Alignment(wrap_text=True, vertical="top")
    cover.merge_cells("A4:F4")
    cover.row_dimensions[4].height = 32

    rows = [
        ["箱型", container.get("code"), container.get("name")],
        ["内尺寸 (mm)", f"{container.get('internal_length_mm')} × "
                        f"{container.get('internal_width_mm')} × {container.get('internal_height_mm')}", ""],
        ["门洞 (mm)", f"{container.get('door_width_mm')} × {container.get('door_height_mm')}", ""],
        ["可用高度上限 (mm)", container.get("height_limit_mm"), container.get("height_limit_source")],
        ["最大载重 (kg)", container.get("max_payload_kg"), ""],
        ["申请柜量", request.get("container_count"), f"实际使用 {summary.get('containers_used')}"],
        ["主状态", status.get("primary"), ""],
        ["装载状态", status.get("fill"), ""],
        ["重量平衡状态", status.get("balance"), ""],
        ["叠放重量规则", status.get("stacking_weight"), f"上方累计 ≤ 下方自重 + {request.get('upper_load_tolerance_kg')} kg"],
        ["总件数 / 已装 / 未装", f"{summary.get('total_packages')} / {summary.get('placed_packages')} / {summary.get('unplaced_packages')}", ""],
        ["装入率（按件）", summary.get("package_fill_rate"), ""],
        ["总重量 / 已装重量 (kg)", f"{summary.get('total_weight_kg')} / {summary.get('placed_weight_kg')}", ""],
        ["体积利用率", summary.get("volume_utilization"), ""],
        ["底板利用率", summary.get("floor_utilization"), ""],
        ["垛位数 / 多件垛", f"{summary.get('stack_count')} / {summary.get('multi_package_stack_count')}", ""],
        ["最大层数", summary.get("max_layer_count"), ""],
    ]
    start = 6
    for offset, row in enumerate(rows):
        for column, value in enumerate(row, start=1):
            cell = cover.cell(row=start + offset, column=column, value=value)
            cell.border = _BORDER
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            if column == 1:
                cell.font = Font(bold=True)

    messages = status.get("messages") or []
    if messages:
        message_start = start + len(rows) + 1
        cover.cell(row=message_start, column=1, value="提示与限制").font = Font(bold=True, color="B45309")
        for offset, item in enumerate(messages, start=1):
            cell = cover.cell(row=message_start + offset, column=1,
                              value=f"[{item.get('level')}] {item.get('message')}")
            cover.merge_cells(start_row=message_start + offset, start_column=1,
                              end_row=message_start + offset, end_column=6)
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    cover.column_dimensions["A"].width = 30
    cover.column_dimensions["B"].width = 46
    cover.column_dimensions["C"].width = 46

    _sheet(
        workbook, "垛关系",
        ["垛号", "柜号", "底层货物", "上层货物", "层数", "底层重量(kg)", "上方累计(kg)",
         "重量差(kg)", "允许上限(kg)", "剩余余量(kg)", "垛高(mm)", "垛外廓(mm)",
         "放置 X(mm)", "放置 Y(mm)", "支撑证据", "提示"],
        [
            [
                stack.get("stack_id"),
                (stack.get("container_index") or 0) + 1 if stack.get("container_index") is not None else "",
                stack.get("base_package_id"),
                "、".join(stack.get("upper_package_ids") or []),
                stack.get("layer_count"),
                stack.get("lower_weight_kg"),
                stack.get("upper_total_weight_kg"),
                stack.get("weight_difference_kg"),
                stack.get("weight_limit_kg"),
                stack.get("weight_margin_kg"),
                stack.get("stack_height_mm"),
                "×".join(str(v) for v in (stack.get("stack_footprint_mm") or [])),
                (stack.get("placement") or {}).get("x"),
                (stack.get("placement") or {}).get("y"),
                stack.get("support_evidence"),
                "；".join(stack.get("warnings") or []),
            ]
            for stack in (result.get("stacks") or [])
        ],
        [10, 6, 16, 30, 6, 12, 12, 11, 12, 12, 10, 16, 11, 11, 18, 40],
    )

    _sheet(
        workbook, "逐件位置",
        ["柜号", "垛号", "层", "货物编号", "品名", "X(mm)", "Y(mm)", "Z(mm)",
         "长(mm)", "宽(mm)", "高(mm)", "旋转", "重量(kg)", "重量口径", "承托件"],
        [
            [
                (item.get("container_index") or 0) + 1,
                item.get("stack_id"),
                item.get("tier"),
                item.get("cargo_id"),
                "",
                item.get("x"), item.get("y"), item.get("z"),
                item.get("length_mm"), item.get("width_mm"), item.get("height_mm"),
                "是" if item.get("rotated") else "否",
                item.get("planning_mass_kg"),
                item.get("mass_basis"),
                "、".join(item.get("support_below") or []),
            ]
            for item in (result.get("placements") or [])
        ],
        [6, 9, 5, 18, 22, 10, 10, 9, 10, 10, 10, 6, 11, 14, 18],
    )

    names = {p.get("package_id"): p.get("cargo_name")
             for p in (result.get("packages") or [])}
    sheet = workbook["逐件位置"]
    for row in range(2, sheet.max_row + 1):
        package_id = sheet.cell(row=row, column=4).value
        if package_id in names:
            sheet.cell(row=row, column=5, value=names[package_id])

    _sheet(
        workbook, "未装清单",
        ["货物编号", "品名", "原因代码", "说明"],
        [
            [
                item.get("package_id"),
                item.get("cargo_name"),
                item.get("reason"),
                item.get("message"),
            ]
            for item in (result.get("unplaced") or [])
        ],
        [18, 24, 26, 60],
    )

    rejections = result.get("stacking_rejections") or []
    if rejections:
        _sheet(
            workbook, "叠放拒绝",
            ["上层货物", "拟放承托件", "上方累计(kg)", "允许上限(kg)", "规则上限(kg)", "说明"],
            [
                [
                    item.get("package_id"),
                    item.get("candidate_support"),
                    item.get("upper_total_weight_kg"),
                    item.get("limit_kg"),
                    item.get("rule_limit_kg"),
                    item.get("message"),
                ]
                for item in rejections
            ],
            [16, 18, 14, 14, 14, 60],
        )

    # One row per supporter of every shared bridge, so the area split and the
    # 25 kg check stay traceable to the exact contact patch used by the solver.
    shared_rows: list[list] = []
    for bridge in result.get("shared_loads") or []:
        placement = bridge.get("placement") or {}
        lift = bridge.get("lift") or {}
        for support in bridge.get("support_split") or []:
            shared_rows.append([
                (bridge.get("container_index") or 0) + 1,
                bridge.get("package_id"),
                placement.get("x"), placement.get("y"), placement.get("z"),
                placement.get("length_mm"), placement.get("width_mm"),
                support.get("package_id"),
                support.get("contact_m2"),
                support.get("contact_ratio"),
                support.get("share_kg"),
                lift.get("package_id") or "",
                lift.get("rested_on") or "",
                "；".join(bridge.get("warnings") or []),
            ])
    if shared_rows:
        _sheet(
            workbook, "共同承压",
            ["柜号", "上层货物", "X(mm)", "Y(mm)", "Z(mm)", "长(mm)", "宽(mm)",
             "承托件", "接触面积(m²)", "接触占比", "分摊重量(kg)",
             "垫高货物", "垫高承托件", "提示"],
            shared_rows,
            [6, 14, 10, 10, 9, 10, 10, 14, 14, 11, 14, 12, 12, 64],
        )

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


__all__ = ["build_export"]
