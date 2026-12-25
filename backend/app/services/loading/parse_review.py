"""Parse confirmation workbench: state machine, review issues, manual fixes.

The universal parser answers "what does this workbook contain".  This module
answers the three questions an operator asks next:

1. **Where is this shipment?**  ``resolve_state`` turns a preview into one of
   six states.  The state is decided here, on the server, and the client only
   renders it -- a screen that computes its own state can disagree with the
   gate that refuses the import.
2. **What exactly is wrong?**  ``review_issues`` gives every finding the ten
   facts an operator needs to act on it: code, severity, description, source
   file, sheet, cell, raw value, what the parser currently concluded, what to
   do about it, and whether the shipment may still proceed.
3. **How do I fix it?**  ``apply_edits`` takes the corrections and re-derives
   every total through the same code that produced them.  A correction is
   applied to the *parse*, not to the numbers on the screen: nothing is
   patched in the response, so a corrected shipment and a shipment that always
   contained the corrected value are indistinguishable downstream.

What this module will not do: turn an acknowledgement into data.  A P0 that
says a package has no size stays blocking however many times it is ticked;
only a value that supplies a size clears it.
"""

from __future__ import annotations

import copy
import uuid
from datetime import datetime, timezone
from typing import Any

from . import cargo_adapter
from .cargo_parser import CargoLine, PackageGroup, Shipment

# ---------------------------------------------------------------------------
# States
# ---------------------------------------------------------------------------
UPLOADED = "UPLOADED"
PARSING = "PARSING"
NEEDS_MAPPING = "NEEDS_MAPPING"
NEEDS_REVIEW = "NEEDS_REVIEW"
READY = "READY"
FAILED = "FAILED"

STATES = (UPLOADED, PARSING, NEEDS_MAPPING, NEEDS_REVIEW, READY, FAILED)

STATE_LABELS = {
    UPLOADED: "已上传，待解析",
    PARSING: "正在解析",
    NEEDS_MAPPING: "需要确认表头与字段列",
    NEEDS_REVIEW: "需要人工核验",
    READY: "可进入装柜",
    FAILED: "解析失败",
}

STATE_HINTS = {
    UPLOADED: "文件已收到，尚未解析。",
    PARSING: "正在读取工作簿，请稍候。",
    NEEDS_MAPPING: "没有找到可用的货物表头，或关键字段列未定位；请选择 Sheet / 表头行并指定字段列。",
    NEEDS_REVIEW: "已识别到货物，但存在必须人工确认的事项；请逐条核验后再确认。",
    READY: "解析完成，未发现阻断项，可以确认并进入装柜。",
    FAILED: "工作簿无法解析为货物清单；请检查文件格式或另存后重新上传。",
}

#: Severity -> the legacy ``level`` the old UI filters on.
SEVERITY_LEVEL = {"P0": "BLOCKING", "P1": "WARNING", "P2": "INFO"}
LEVEL_SEVERITY = {"BLOCKING": "P0", "WARNING": "P1", "INFO": "P2"}


def finding_keys(issues: list[dict]) -> list[str]:
    """A stable key per finding, unique even when several share one code.

    Every audit warning carries the code ``DATA_RECONCILIATION_WARNING`` and is
    told apart only by ``subtype``.  Keying acknowledgement by code made two
    unrelated findings look like one: the "still to acknowledge" hint printed
    the same code twice, and ticking either row ticked both.  A code that occurs
    once keeps the bare code, so sessions recorded before this change stay valid.
    """
    # Only findings a person must answer are keyed for acknowledgement.  A code
    # that occurs once among them keeps the bare code, so sessions recorded
    # before this change -- and every existing test -- stay valid.
    actionable = [(pos, issue) for pos, issue in enumerate(issues)
                  if _severity_of(issue) != "P2"]
    counts: dict[str, int] = {}
    for _pos, issue in actionable:
        code = str(issue.get("code") or "")
        counts[code] = counts.get(code, 0) + 1
    keys: list[str | None] = [None] * len(issues)
    used: set[str] = set()
    for pos, issue in actionable:
        code = str(issue.get("code") or "")
        subtype = issue.get("subtype")
        if counts.get(code, 0) <= 1:
            key = code
        else:
            key = f"{code}::{subtype}" if subtype else code
        key = _unique(key, used)
        used.add(key)
        keys[pos] = key
    # P2 rows are never acknowledged; their key exists only so the workbench can
    # tell two rows apart in the table, and it must not collide with an answer.
    for pos, issue in enumerate(issues):
        if keys[pos] is not None:
            continue
        code = str(issue.get("code") or "")
        subtype = issue.get("subtype")
        key = _unique(f"{code}::{subtype}" if subtype else code, used)
        used.add(key)
        keys[pos] = key
    return [key or "" for key in keys]


def _unique(key: str, used: set[str]) -> str:
    if key not in used:
        return key
    suffix = 2
    while f"{key}#{suffix}" in used:
        suffix += 1
    return f"{key}#{suffix}"


def outstanding_findings(preview: dict | None, *,
                         acknowledged: list[str] | None = None,
                         container_code: str | None = None) -> list[str]:
    """Findings the operator still has to answer before this parse may confirm.

    Two kinds of answer exist, and both are recorded, not implied: ticking a P1
    as understood, and naming the container type the sheet failed to resolve.
    Until both are answered the parse is not ready, no matter what the parser
    itself reported -- the parser cannot know which box the operator will load.

    P2 findings never appear here: they are information, and blocking on them
    would train the operator to click through without reading.

    Each entry is a finding key (see :func:`finding_keys`), not a bare code, so
    two findings that share ``DATA_RECONCILIATION_WARNING`` can be answered one
    at a time.  A bare code is still accepted as an answer to every finding with
    that code, which is what older sessions recorded.
    """
    if not preview:
        return []
    answered = set(acknowledged or [])
    container = preview.get("container") or {}
    container_known = bool(container_code or container.get("code"))
    issues = preview.get("issues") or []
    keys = finding_keys(issues)
    out: list[str] = []
    for issue, key in zip(issues, keys):
        code = str(issue.get("code") or "")
        if not code or _severity_of(issue) == "P2":
            continue
        if key in answered or code in answered:
            continue
        if code == "CONTAINER_TYPE_UNCONFIRMED" and container_known:
            continue
        if key not in out:
            out.append(key)
    return out


def resolve_state(preview: dict | None, *, parsing: bool = False,
                  acknowledged: list[str] | None = None,
                  container_code: str | None = None) -> dict:
    """Decide where this parse stands, and what the operator may do next.

    Only the server decides this.  The order of the checks is the order of the
    gates: a file that was never read cannot be reviewed, a structure that was
    not understood cannot be corrected row by row, and a shipment with a
    blocking finding may not be confirmed at all.

    ``acknowledged`` and ``container_code`` are answers the operator has already
    given.  They are consulted here rather than only in the browser: a P1 that
    nobody has looked at is a reason not to confirm, and the browser must not be
    the only place that knows it.
    """
    if parsing:
        return _state_block(PARSING, "正在解析工作簿。", actions=["wait"])
    if not preview:
        return _state_block(UPLOADED, STATE_HINTS[UPLOADED], actions=["parse"])

    parse_status = str(preview.get("parse_status") or "")
    items = preview.get("items") or []
    blocking = preview.get("blocking_reasons") or []
    container = preview.get("container") or {}
    issues = preview.get("issues") or []

    if parse_status == FAILED:
        return _state_block(FAILED, _first_message(issues) or STATE_HINTS[FAILED],
                            actions=["reupload"])
    if parse_status == NEEDS_MAPPING:
        return _state_block(NEEDS_MAPPING, _first_message(issues) or STATE_HINTS[NEEDS_MAPPING],
                            actions=["select_sheet", "set_header_row", "map_columns"],
                            blocking=blocking, issues=issues, items=items)
    if not items:
        # A header was found but nothing under it was readable as cargo, or a
        # column map produced no rows.  Either way there is nothing to review.
        return _state_block(FAILED, _first_message(issues) or "没有解析出任何货物明细行。",
                            actions=["reupload", "map_columns"],
                            blocking=blocking, issues=issues, items=items)

    if blocking:
        return _state_block(NEEDS_REVIEW, _first_message(blocking),
                            actions=["fix_blocking", "map_columns"],
                            blocking=blocking, issues=issues, items=items,
                            can_confirm=False)

    pending = outstanding_findings(preview, acknowledged=acknowledged,
                                   container_code=container_code)
    if pending:
        container_pending = "CONTAINER_TYPE_UNCONFIRMED" in pending
        actions = ["review_issues", "acknowledge"]
        if container_pending:
            actions = ["review_issues", "set_container", "acknowledge"]
        reason = (STATE_HINTS[NEEDS_REVIEW] if len(pending) > 1
                  else _message_of(preview, pending[0])
                  or "存在需要人工确认的事项。")
        return _state_block(
            NEEDS_REVIEW, reason, actions=actions,
            blocking=blocking, issues=issues, items=items,
            can_confirm=False, outstanding=pending)

    # Everything the parser flagged has been answered.  The container is part of
    # that: an unresolved "40f" is no longer a reason to hold the file, because
    # the operator has just said which box it is.
    if container.get("status") == "NEEDS_CONFIRMATION" and not container.get("code") \
            and not container_code:
        return _state_block(
            NEEDS_REVIEW, "箱型原文不能唯一对应到系统箱型，请先确认箱型。",
            actions=["set_container"], blocking=blocking, issues=issues,
            items=items, can_confirm=False)
    return _state_block(READY, STATE_HINTS[READY], actions=["confirm"],
                        blocking=blocking, issues=issues, items=items)


def _state_block(state: str, reason: str | None, *, actions: list[str],
                 blocking: list | None = None, issues: list | None = None,
                 items: list | None = None,
                 can_confirm: bool | None = None,
                 outstanding: list[str] | None = None) -> dict:
    blocking = blocking or []
    issues = issues or []
    items = items or []
    return {
        "state": state,
        "label": STATE_LABELS[state],
        "reason": reason,
        "hint": STATE_HINTS[state],
        "next_actions": actions,
        "can_confirm": (state == READY if can_confirm is None else can_confirm),
        "can_edit": state in (NEEDS_REVIEW, READY, NEEDS_MAPPING),
        "blocking_count": len(blocking),
        "warning_count": sum(1 for issue in issues
                             if _severity_of(issue) == "P1"),
        "info_count": sum(1 for issue in issues if _severity_of(issue) == "P2"),
        "detail_row_count": len(items),
        # What still stands between this parse and a confirmed one.  Named, so
        # the browser does not have to guess which findings it may ignore.
        "outstanding": list(outstanding or []),
    }


def _message_of(preview: dict, key: str) -> str | None:
    """The message behind a finding key (or a legacy bare code)."""
    issues = preview.get("issues") or []
    keys = finding_keys(issues)
    for issue, finding_key in zip(issues, keys):
        if finding_key == key:
            message = issue.get("message")
            if message:
                return str(message)
    for issue in issues:
        if str(issue.get("code") or "") == key:
            message = issue.get("message")
            if message:
                return str(message)
    return None


def _first_message(issues: list) -> str | None:
    for issue in issues:
        message = issue.get("message")
        if message:
            return str(message)
    return None


# ---------------------------------------------------------------------------
# Issue detail
# ---------------------------------------------------------------------------
#: What the parser concluded, and what the operator can do, per finding code.
#: ``judgment`` describes the current behaviour (not a guess); ``suggestion``
#: names the capability that actually fixes it.
ISSUE_GUIDE: dict[str, dict] = {
    "NO_HEADER": {
        "judgment": "工作簿里没有任何一张表被识别为货物清单。",
        "suggestion": "指定 Sheet 与表头行；若表头写法和既有模板差异很大，请在视图 A 手工指定字段列。",
        "allow_continue": False,
    },
    "SHEET_NOT_FOUND": {
        "judgment": "指定的工作表不存在，或其中没有货物表头。",
        "suggestion": "在顶部重新选择工作表。",
        "allow_continue": False,
    },
    "NO_CARGO_ROWS": {
        "judgment": "表头之下没有识别到货物行。",
        "suggestion": "检查表头行是否选对；若数据从合并单元格开始，请调整表头行后重新解析。",
        "allow_continue": False,
    },
    "PACKAGE_SIZE_MISSING": {
        "judgment": "该包装组没有尺寸，也没有单件体积，无法计算占用空间。",
        "suggestion": "在视图 B 修正该组尺寸，或补录单件体积；两者至少有一个。",
        "allow_continue": False,
    },
    "PACKAGE_COUNT_MISSING": {
        "judgment": "没有读到外包装件数，装柜件数无法确定。",
        "suggestion": "在视图 B 指定该包装组的件数。",
        "allow_continue": False,
    },
    "WEIGHT_RELATION_MISMATCH": {
        "judgment": "毛重小于净重，或同组内重量关系不成立。",
        "suggestion": "核对毛重/净重列是否指错；在视图 A 修正具体行的重量。",
        "allow_continue": True,
    },
    "QUANTITY_RELATION_MISMATCH": {
        "judgment": "单箱数量与总数量对不上。",
        "suggestion": "确认「数量」与「每箱数量」哪一列是件数，必要时在视图 A 修正。",
        "allow_continue": True,
    },
    "GROUP_GROSS_NOT_PER_PACKAGE": {
        "judgment": "整组只申报了一个毛重，该组又不止一件，单件毛重无法确定。",
        "suggestion": "补录每件毛重列；系统不会把整组毛重均摊到各件（那会把误差变成货物重量）。",
        "allow_continue": True,
    },
    "TOTAL_MISMATCH": {
        "judgment": "表尾声明的合计与明细重算结果不一致。",
        "suggestion": "核对该合计行是否为手写汇总；两边的数值都保留，不做调平。",
        "allow_continue": True,
    },
    "VOLUME_MISMATCH": {
        "judgment": "申报体积与尺寸算出的体积不一致。",
        "suggestion": "确认以申报体积还是以尺寸为准，必要时在视图 B 修正尺寸或体积。",
        "allow_continue": True,
    },
    "VOLUME_TWO_BASES": {
        "judgment": "体积存在两种口径：逐行体积与物理包装体积；装柜按物理包装体积，两者都保留。",
        "suggestion": "确认是否存在重复申报的体积列；无需调平，差额本身是信息。",
        "allow_continue": True,
    },
    "PACKAGE_COUNT_IMPLIED": {
        "judgment": "件数是由包装说明推断的，工作表没有独立的件数列。",
        "suggestion": "核对包装说明里的件数；若有独立件数列，请在视图 A 指定该列。",
        "allow_continue": True,
    },
    "PACKAGE_COUNT_SHARED": {
        "judgment": "多个包装组共用同一个件数单元格（合并单元格），按一个外包装处理。",
        "suggestion": "若实际是各自独立的件数，在视图 B 解除共用并分别指定件数。",
        "allow_continue": True,
    },
    "CONTAINER_TYPE_UNCONFIRMED": {
        "judgment": "箱型原文无法唯一对应到系统箱型，暂不作为计算依据。",
        "suggestion": "在顶部选择实际箱型；确认后该条消失，装柜按所选箱型计算。",
        "allow_continue": True,
    },
    "DATA_RECONCILIATION_WARNING": {
        "judgment": "表尾声明的重量合计与明细重算结果不一致。",
        "suggestion": "核对声明合计的单元格；两边数值都保留，不做调平。",
        "allow_continue": True,
    },
}

#: Audit warnings all share one code and are told apart by ``subtype``.
AUDIT_GUIDE: dict[str, dict] = {
    "DETAIL_NET_VS_DECLARED_NET": {
        "judgment": "明细净重之和与表尾声明的净重合计不一致。",
        "suggestion": "核对该合计行是手写汇总还是公式；不调平，差额随报告一起输出。",
    },
    "GROSS_NOT_IN_DETAIL_LINES": {
        "judgment": "表尾声明了 G.W.，明细只有净重——毛重与净重是两个口径，"
                    "差额就是包装重量，不是数据差错。",
        "suggestion": "无需处理：系统按原值读取，不做分摊、不改写；"
                      "装柜规划用明细净重，载荷口径记为整票声明 G.W.。",
    },
    "CONTAINER_GROSS_VS_DECLARED_GROSS": {
        "judgment": "分柜毛重之和与整票声明毛重不一致。",
        "suggestion": "核对各柜声明值是否重复计入同一票货物。",
    },
    "CONTAINER_NET_VS_DECLARED_NET": {
        "judgment": "分柜净重之和与整票声明净重不一致。",
        "suggestion": "核对分柜合计是否漏项或重复。",
    },
    "CONTAINER_CASE_COUNT_VS_PACKAGES": {
        "judgment": "分柜件数之和与实际物理包装数不一致。",
        "suggestion": "核对分柜件数；三种计数分别保留，不互相覆盖。",
    },
    "CONTAINER_ATTRIBUTION_UNAVAILABLE": {
        "judgment": "无法把重量归属到具体柜号。",
        "suggestion": "补充分柜信息，或按整票处理。",
    },
    "NO_DECLARED_TOTAL": {
        "judgment": "工作表没有声明合计行，一切数值来自明细。",
        "suggestion": "无需处理；报告会注明重量来源为明细重算。",
    },
    "PIECE_NET_ROW_MISMATCH": {
        "judgment": "单件净重乘以数量与该行申报净重不一致。",
        "suggestion": "确认净重列是「每件」还是「整行」；单位列可佐证。",
    },
}


def review_issues(preview: dict) -> list[dict]:
    """Every finding, with the ten facts needed to act on it.

    ``cell`` is resolved from the field's mapped column and the issue's row, so
    "净重对不上" comes with ``I5`` rather than a row number the operator has to
    translate.  When a finding is about the whole sheet (a declaration, a
    volume basis) there is no single cell and the field stays ``None`` -- which
    is different from a cell we failed to find.
    """
    mapping = preview.get("mapping") or {}
    container = preview.get("container") or {}
    issues = preview.get("issues") or []
    keys = finding_keys(issues)
    out: list[dict] = []
    for issue, finding_key in zip(issues, keys):
        code = str(issue.get("code") or "UNKNOWN")
        severity = _severity_of(issue)
        guide = _guide_for(issue)
        field = issue.get("field")
        row = issue.get("row")
        cells = issue.get("cells") or []
        cell = _cell_for(field, row, mapping)
        if cell is None and cells:
            cell = _bare_cell(str(cells[0]))
        out.append({
            "code": code,
            "finding_key": finding_key,
            "subtype": issue.get("subtype"),
            "severity": severity,
            "level": SEVERITY_LEVEL[severity],
            "description": issue.get("message") or code,
            "source_file": preview.get("file_name"),
            "sheet": issue.get("sheet") or preview.get("selected_sheet"),
            "row": row,
            "cell": cell,
            "evidence_cells": [_bare_cell(str(item)) for item in cells],
            "raw_value": _raw_value_for(field, row, preview, issue, container),
            "judgment": guide.get("judgment") or _generic_judgment(severity),
            "suggestion": guide.get("suggestion") or _generic_suggestion(severity),
            "allow_continue": (guide.get("allow_continue", severity != "P0")),
            "requires_acknowledgement": severity != "P2",
            "fix_capability": _capability_for(issue),
        })
    return out


def _severity_of(issue: dict) -> str:
    severity = str(issue.get("severity") or "").upper()
    if severity in SEVERITY_LEVEL:
        return severity
    level = str(issue.get("level") or "").upper()
    return LEVEL_SEVERITY.get(level, "P1")


def _guide_for(issue: dict) -> dict:
    subtype = issue.get("subtype")
    if subtype and subtype in AUDIT_GUIDE:
        merged = dict(ISSUE_GUIDE["DATA_RECONCILIATION_WARNING"])
        merged.update(AUDIT_GUIDE[subtype])
        return merged
    return ISSUE_GUIDE.get(str(issue.get("code") or ""), {})


def _generic_judgment(severity: str) -> str:
    return {"P0": "该问题会阻断装柜计算。",
            "P1": "该问题不影响解析，但会影响重量或件数的可信度。",
            "P2": "该问题为提示，系统已按既定口径处理。"}[severity]


def _generic_suggestion(severity: str) -> str:
    return {"P0": "在视图 A / B 中补充缺失数据后重新确认。",
            "P1": "在视图 A / B 中核对该值，或在视图 C 标记已知悉。",
            "P2": "无需修正；确认时一并记录。"}[severity]


def _capability_for(issue: dict) -> str | None:
    code = str(issue.get("code") or "")
    return {
        "PACKAGE_SIZE_MISSING": "group_dimensions",
        "PACKAGE_COUNT_MISSING": "group_package_count",
        "PACKAGE_COUNT_SHARED": "group_split",
        "PACKAGE_COUNT_IMPLIED": "group_package_count",
        "WEIGHT_RELATION_MISMATCH": "line_net_weight",
        "QUANTITY_RELATION_MISMATCH": "line_quantity",
        "VOLUME_MISMATCH": "group_volume",
        "GROUP_GROSS_NOT_PER_PACKAGE": "group_gross_weight",
        "CONTAINER_TYPE_UNCONFIRMED": "container_type",
        "NO_HEADER": "sheet_select",
        "SHEET_NOT_FOUND": "sheet_select",
        "NO_CARGO_ROWS": "header_row",
        "TOTAL_MISMATCH": "mapping_column",
    }.get(code)


def _bare_cell(value: str) -> str:
    """``Sheet!I19`` -> ``I19``.

    The audit names cells with their sheet on purpose (one workbook can hold
    several tables); the workbench shows the sheet in its own column, so the
    cell alone is what an operator can type into Excel's name box.
    """
    if "!" in value:
        return value.rsplit("!", 1)[-1]
    return value


def _cell_for(field: str | None, row, mapping: dict) -> str | None:
    if not field or not row:
        return None
    candidates = [field]
    if field == "weight":
        candidates = ["group_gross_weight", "line_net_weight", "package_gross_weight"]
    if field == "volume":
        candidates = ["volume_per_package", "volume_total", "volume_cbm"]
    for name in candidates:
        entry = mapping.get(name) or {}
        column = entry.get("column")
        if column:
            return f"{column}{row}"
    return None


def _raw_value_for(field: str | None, row, preview: dict, issue: dict,
                   container: dict) -> Any:
    """What the cell actually said, before any interpretation."""
    if issue.get("declared_kg") is not None or issue.get("detail_sum_kg") is not None:
        return {"declared_kg": issue.get("declared_kg"),
                "detail_sum_kg": issue.get("detail_sum_kg"),
                "difference_kg": issue.get("difference_kg")}
    if field == "container_type":
        return {"raw": container.get("raw"), "token": container.get("token"),
                "source_row": container.get("source_row")}
    if not field or not row:
        return None
    for group in preview.get("groups") or []:
        for line in group.get("lines") or []:
            if line.get("source_row") == row:
                raw = line.get("raw") or {}
                if field in raw:
                    return raw[field]
        if field in ("package_count", "group_gross_weight", "volume_per_package"):
            # Group-level values are read once per group; the first line that
            # carries the value is the cell the operator will look at.
            if group.get("package_count_anchor_row") == row and field == "package_count":
                line = (group.get("lines") or [{}])[0]
                return (line.get("raw") or {}).get("package_count")
    return None


# ---------------------------------------------------------------------------
# Manual corrections
# ---------------------------------------------------------------------------
#: The twelve field corrections, grouped the way the workbench presents them.
#: ``requires_reparse`` is honest about cost: changing which column holds the
#: net weight cannot be applied to an already-read row, so the client must send
#: the workbook through ``/inspect`` again with the new mapping.
EDIT_CAPABILITIES: list[dict] = [
    # -- mapping: the reading of the sheet itself --------------------------
    {"key": "mapping_column", "group": "mapping", "label": "指定字段列",
     "scope": "shipment", "requires_reparse": True,
     "targets": ["cargo_name", "cargo_code", "item_quantity", "package_count",
                 "piece_net_weight", "line_net_weight", "group_gross_weight",
                 "dimensions", "volume_per_package"],
     "help": "把某个字段指到另一列上；整张表按新列重新解析。"},
    {"key": "sheet_select", "group": "mapping", "label": "切换工作表",
     "scope": "shipment", "requires_reparse": True, "targets": [],
     "help": "货物在另一张表上时，切换后重新解析。"},
    {"key": "header_row", "group": "mapping", "label": "修正表头行",
     "scope": "shipment", "requires_reparse": True, "targets": [],
     "help": "表头上下错位时指定真正的表头行。"},
    {"key": "unit_override", "group": "mapping", "label": "修正列单位",
     "scope": "shipment", "requires_reparse": True,
     "targets": ["dimensions", "line_net_weight", "piece_net_weight",
                 "group_gross_weight", "volume_per_package"],
     "help": "尺寸列写成 cm、重量列写成 g 时，改单位而不是改数字。"},
    # -- detail lines ------------------------------------------------------
    {"key": "line_quantity", "group": "line", "label": "修正明细数量",
     "scope": "line", "field": "item_quantity", "unit": "件",
     "requires_reparse": False,
     "help": "改一行货物的数量；若该行有单件净重，行净重随之重算。"},
    {"key": "line_net_weight", "group": "line", "label": "修正行净重",
     "scope": "line", "field": "line_net_weight", "unit": "kg",
     "requires_reparse": False,
     "help": "改一行的净重；所在组的净重合计随之重算。"},
    {"key": "line_label", "group": "line", "label": "修正品名/货号",
     "scope": "line", "field": "cargo_name", "unit": None,
     "requires_reparse": False,
     "help": "货描、货号识别错误时直接改正，不影响计算。"},
    # -- package groups ----------------------------------------------------
    {"key": "group_package_count", "group": "group", "label": "修正包装件数",
     "scope": "group", "field": "package_count", "unit": "件",
     "requires_reparse": False,
     "help": "指定该包装组的物理件数；物理包装数与体积随之重算。"},
    {"key": "group_dimensions", "group": "group", "label": "修正包装尺寸",
     "scope": "group", "field": "dimensions", "unit": "mm",
     "requires_reparse": False,
     "help": "长宽高任一错误都改这里；体积按新尺寸重算（申报体积例外，见下）。"},
    {"key": "group_volume", "group": "group", "label": "修正单件体积",
     "scope": "group", "field": "volume_per_package_m3", "unit": "m³",
     "requires_reparse": False,
     "help": "只有体积没有尺寸时用这一项；不反推尺寸。"},
    {"key": "group_gross_weight", "group": "group", "label": "修正包装毛重",
     "scope": "group", "field": "gross_weight_total_kg", "unit": "kg",
     "requires_reparse": False,
     "help": "整组毛重；单件毛重仍按「申报即单件」的规则处理，不均摊。"},
    {"key": "group_package_type", "group": "group", "label": "修正包装类型",
     "scope": "group", "field": "package_type", "unit": None,
     "requires_reparse": False,
     "help": "木箱/纸箱/托盘等；影响堆叠与承重规则。"},
]

#: Structural corrections, beyond the twelve.  They change how many packages
#: exist rather than what one package says, so they are listed separately.
STRUCTURAL_CAPABILITIES: list[dict] = [
    {"key": "group_split", "group": "structure", "label": "解除共用件数",
     "scope": "family", "requires_reparse": False,
     "help": "多个包装组共用一个合并的件数单元格时，把它们拆成各自独立的件数。"},
    {"key": "group_merge", "group": "structure", "label": "合并为同一外包装",
     "scope": "family", "requires_reparse": False,
     "help": "两个包装组实际装在同一个外箱里时，合并为一个物理包装。"},
]

NUMBER_FIELDS = {
    "item_quantity", "line_net_weight", "package_count",
    "length_mm", "width_mm", "height_mm", "volume_per_package_m3",
    "gross_weight_total_kg",
}

#: Which findings a correction answers.  A finding describes a state the parse
#: is in; once the operator supplies the missing fact the state no longer
#: exists, and leaving the finding on screen would ask the same question twice.
#: ``VOLUME_MISMATCH`` is deliberately absent from ``group_dimensions``: keeping
#: a declared volume while correcting the size leaves the two disagreeing, and
#: that disagreement is still a fact.
_ANSWERED: dict[str, set[str]] = {
    "line_quantity": {"QUANTITY_RELATION_MISMATCH"},
    "line_net_weight": {"WEIGHT_RELATION_MISMATCH", "PIECE_NET_ROW_MISMATCH"},
    "line_label": set(),
    "group_package_count": {"PACKAGE_COUNT_MISSING", "PACKAGE_COUNT_SHARED",
                            "PACKAGE_COUNT_IMPLIED"},
    "group_dimensions": {"PACKAGE_SIZE_MISSING"},
    "group_volume": {"PACKAGE_SIZE_MISSING", "VOLUME_MISMATCH"},
    "group_gross_weight": {"GROUP_GROSS_NOT_PER_PACKAGE", "WEIGHT_RELATION_MISMATCH"},
    "group_package_type": set(),
    "group_split": {"PACKAGE_COUNT_SHARED"},
    "group_merge": {"PACKAGE_COUNT_SHARED"},
}


def _group_rows(shipment: Shipment, key: Any) -> set[int]:
    group = _find_group(shipment, key)
    if group is None:
        return set()
    rows = {line.source_row for line in group.lines}
    if group.package_count_anchor_row is not None:
        rows.add(group.package_count_anchor_row)
    return rows


def _prune_answered(shipment: Shipment,
                    answered: list[tuple[set[str], set[int]]]) -> None:
    if not answered:
        return
    for codes, rows in answered:
        if not codes:
            continue
        for group in shipment.groups:
            group_rows = _group_rows(shipment, group.group_key)
            if rows and not (group_rows & rows):
                continue
            group.issues = [issue for issue in (group.issues or [])
                            if issue.get("code") not in codes]
        shipment.issues = [
            issue for issue in (shipment.issues or [])
            if not (issue.get("code") in codes
                    and (not rows or issue.get("row") in rows))
        ]


def capabilities() -> list[dict]:
    return copy.deepcopy(EDIT_CAPABILITIES + STRUCTURAL_CAPABILITIES)


def apply_edits(preview: dict, edits: list[dict], *,
                operator: str | None = None) -> dict:
    """Apply corrections and rebuild the preview from the corrected parse.

    Each edit is applied to the canonical shipment, then the whole preview is
    regenerated by ``preview_from_shipment`` -- the same function the initial
    parse used.  Totals are therefore not adjusted, they are recomputed, and a
    package edited to 40 cartons is 40 cartons everywhere: in the three counts,
    in the volume, in the weight audit and in the packages handed to the solver.

    Only the group an edit touches is re-derived.  Recomputing every group from
    its lines would silently "fix" a declared total that genuinely disagrees
    with the detail -- which is a finding, not an error.
    """
    shipment = cargo_adapter.rehydrate(preview)
    log: list[dict] = []
    reparse: list[dict] = []
    touched_groups: set[str] = set()
    answered: list[tuple[set[str], set[int]]] = []

    for raw_edit in edits:
        edit = dict(raw_edit)
        key = str(edit.get("capability") or edit.get("key") or "")
        spec = _spec_for(key)
        if spec is None:
            raise ValueError(f"未知的修正能力：{key}")
        if spec.get("requires_reparse"):
            reparse.append({"capability": key, "label": spec["label"],
                            "target": edit.get("target"), "value": edit.get("value"),
                            "reason": edit.get("reason"), "operator": operator})
            log.append(_log_entry(edit, spec, before=None, after=edit.get("value"),
                                  note="该修正需要按新映射重新解析整个工作簿",
                                  operator=operator, applied=False))
            continue
        if spec["scope"] == "line":
            entry = _apply_line(shipment, edit, spec, operator)
            touched_groups.add(entry.get("group_key") or "")
            answered.append((_ANSWERED[spec["key"]],
                             {int(entry["target"])} if entry.get("target") else set()))
        elif spec["scope"] == "group":
            entry = _apply_group(shipment, edit, spec, operator)
            touched_groups.add(entry.get("group_key") or "")
            answered.append((_ANSWERED[spec["key"]],
                             _group_rows(shipment, entry.get("group_key"))))
        elif spec["scope"] == "family":
            entry = _apply_family(shipment, edit, spec, operator)
            for key in (edit.get("targets") or []):
                touched_groups.add(str(key))
                answered.append((_ANSWERED[spec["key"]], _group_rows(shipment, key)))
        else:
            raise ValueError(f"修正能力 {key} 的作用域未知")
        log.append(entry)

    for key in touched_groups:
        group = _find_group(shipment, key)
        if group is not None:
            _rederive_group(group)
    _prune_answered(shipment, answered)

    fresh = cargo_adapter.rebuild(preview, shipment)
    fresh["edit_log"] = log
    fresh["edited"] = bool(log)
    fresh["requires_reparse"] = bool(reparse)
    if reparse:
        fresh["reparse_hints"] = _reparse_hints(preview, reparse)
    return fresh


def _spec_for(key: str) -> dict | None:
    for spec in EDIT_CAPABILITIES + STRUCTURAL_CAPABILITIES:
        if spec["key"] == key:
            return spec
    return None


def _log_entry(edit: dict, spec: dict, *, before, after, operator: str | None,
               note: str | None = None, applied: bool = True,
               group_key: str | None = None) -> dict:
    return {
        "edit_id": edit.get("edit_id") or uuid.uuid4().hex[:12],
        "capability": spec["key"],
        "label": spec["label"],
        "scope": spec["scope"],
        "target": edit.get("target"),
        "field": edit.get("field") or spec.get("field"),
        "before": before,
        "after": after,
        "unit": spec.get("unit"),
        "source_cell": edit.get("source_cell"),
        "reason": edit.get("reason"),
        "operator": operator or edit.get("operator"),
        "applied": applied,
        "note": note,
        "group_key": group_key,
        "at": datetime.now(timezone.utc).isoformat(),
    }


def _coerce(field: str, value: Any) -> Any:
    if value is None or value == "":
        return None
    if field in NUMBER_FIELDS:
        if isinstance(value, bool):
            raise ValueError(f"{field} 不是数值")
        try:
            return float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{field} 需要数值，收到 {value!r}") from exc
    return str(value).strip()


def _apply_line(shipment: Shipment, edit: dict, spec: dict,
                operator: str | None) -> dict:
    field = spec["field"]
    line = _find_line(shipment, edit.get("target"))
    if line is None:
        raise ValueError(f"找不到第 {edit.get('target')} 行的货物明细")
    value = _coerce(field, edit.get("value"))
    before = getattr(line, field, None)
    if field == "item_quantity":
        setattr(line, "item_quantity", value)
        # A per-piece net weight makes the line total a consequence, not an
        # independent number.  Without one the declared line net stays as it is.
        if line.piece_net_weight_kg is not None and value is not None:
            setattr(line, "line_net_weight_kg",
                    round(line.piece_net_weight_kg * value, 3))
    elif field == "line_net_weight":
        setattr(line, "line_net_weight_kg", value)
        # The row now states its own total; a per-piece figure that disagrees
        # would otherwise be used to recompute it again.
        if value is not None and line.piece_net_weight_kg is not None:
            pieces = line.item_quantity or 1
            if pieces:
                line.piece_net_weight_kg = round(value / pieces, 6)
    else:
        if not hasattr(line, field):
            raise ValueError(f"字段 {field} 不是货物明细上的字段")
        setattr(line, field, value)
    return _log_entry({**edit, "field": field}, spec, before=before, after=value,
                      operator=operator, group_key=line.group_key)


def _apply_group(shipment: Shipment, edit: dict, spec: dict,
                 operator: str | None) -> dict:
    field = spec["field"]
    group = _find_group(shipment, edit.get("target"))
    if group is None:
        raise ValueError(f"找不到包装组 {edit.get('target')}")
    note = None
    if field == "dimensions":
        dims = edit.get("value") or {}
        before = [group.length_mm, group.width_mm, group.height_mm]
        for axis in ("length_mm", "width_mm", "height_mm"):
            if axis in dims:
                setattr(group, axis, _coerce(axis, dims.get(axis)))
        after = [group.length_mm, group.width_mm, group.height_mm]
        group.dimension_basis = "manual"
        if str(group.volume_basis or "").startswith("declared"):
            note = "该组体积为申报值，未随尺寸改写；如需以尺寸为准，请另行修正单件体积"
        return _log_entry({**edit, "field": field}, spec, before=before, after=after,
                          operator=operator, note=note, group_key=group.group_key)
    value = _coerce(field, edit.get("value"))
    if not hasattr(group, field):
        raise ValueError(f"字段 {field} 不是包装组上的字段")
    before = getattr(group, field, None)
    setattr(group, field, value)
    if field == "volume_per_package_m3" and value is not None:
        group.volume_basis = "manual"
    if field == "gross_weight_total_kg" and value is not None:
        group.gross_weight_basis = "group_total_manual"
    if field == "package_type" and value is not None:
        note = "包装类型只影响堆叠与承重规则，不改变重量与体积"
    return _log_entry({**edit, "field": field}, spec, before=before, after=value,
                      operator=operator, note=note, group_key=group.group_key)


def _apply_family(shipment: Shipment, edit: dict, spec: dict,
                  operator: str | None) -> dict:
    keys = edit.get("targets") or ([edit.get("target")] if edit.get("target") else [])
    groups = [_find_group(shipment, key) for key in keys]
    groups = [group for group in groups if group is not None]
    if len(groups) < 2 and spec["key"] == "group_merge":
        raise ValueError("合并包装组至少需要两个组")
    if not groups:
        raise ValueError("找不到要处理的包装组")
    before = {group.group_key: group.package_count for group in groups}
    if spec["key"] == "group_split":
        counts = edit.get("value") or {}
        for group in groups:
            group.package_count_anchor_row = None
            if isinstance(counts, dict) and group.group_key in counts:
                group.package_count = _coerce("package_count", counts[group.group_key])
            elif isinstance(counts, (int, float)):
                group.package_count = float(counts)
        note = "已解除共用件数单元格；各组按自己的件数单独计数"
    else:
        anchor = min((group.package_count_anchor_row
                      for group in groups
                      if group.package_count_anchor_row is not None), default=None)
        if anchor is None:
            anchor = (groups[0].lines[0].source_row
                      if groups[0].lines else None)
        for group in groups:
            group.package_count_anchor_row = anchor
            if groups[0].package_count is not None:
                group.package_count = groups[0].package_count
        note = "已合并为同一外包装：只计一个物理包装"
    for group in groups:
        _rederive_group(group)
    after = {group.group_key: group.package_count for group in groups}
    return _log_entry({**edit, "field": "package_count"}, spec, before=before,
                      after=after, operator=operator, note=note,
                      group_key=",".join(before))


def _find_line(shipment: Shipment, target: Any) -> CargoLine | None:
    if target is None:
        return None
    try:
        row = int(target)
    except (TypeError, ValueError):
        # A line may also be addressed as ``group_key:index``.
        if isinstance(target, str) and ":" in target:
            key, _, index = target.partition(":")
            group = _find_group(shipment, key)
            if group is None:
                return None
            try:
                return group.lines[int(index)]
            except (IndexError, ValueError):
                return None
        return None
    for group in shipment.groups:
        for line in group.lines:
            if line.source_row == row:
                return line
    return None


def _find_group(shipment: Shipment, key: Any) -> PackageGroup | None:
    if key is None:
        return None
    for group in shipment.groups:
        if group.group_key == str(key):
            return group
    return None


def _rederive_group(group: PackageGroup) -> None:
    """Recompute the aggregates of one edited group, and only those.

    Each recomputation is guarded by the basis that produced the original
    value.  A group whose net total was never the sum of its lines keeps the
    declared total; a group whose mass was planned from a declared gross keeps
    that gross.  Overwriting them here would erase exactly the disagreement the
    audit exists to report.
    """
    nets = [_line_net(line) for line in group.lines]
    if any(value is not None for value in nets):
        group.net_weight_total_kg = round(sum(value or 0 for value in nets), 3)
    volume = group.computed_volume_m3
    if volume is not None and str(group.volume_basis or "") in (
            "", "missing", "computed", "computed_from_dimensions", "computed_from_size"):
        # A declared or manually entered volume is a decision, not a
        # consequence: it must not be overwritten by arithmetic on the size.
        group.volume_per_package_m3 = round(volume, 6)
        group.volume_basis = "computed_from_dimensions"
    if group.gross_weight_total_kg is not None:
        if (group.package_count or 1) == 1:
            group.planning_mass_kg = group.gross_weight_total_kg
            group.planning_mass_basis = "gross_group_total_single_package"
        else:
            group.planning_mass_kg = None
            group.planning_mass_basis = "group_gross_not_per_package"
    elif group.net_weight_total_kg is not None:
        group.planning_mass_kg = group.net_weight_total_kg
        group.planning_mass_basis = "net_only"


def _line_net(line: CargoLine) -> float | None:
    if line.line_net_weight_kg is not None:
        return line.line_net_weight_kg
    if line.piece_net_weight_kg is not None and line.item_quantity is not None:
        return round(line.piece_net_weight_kg * line.item_quantity, 3)
    return None


def _reparse_hints(preview: dict, reparse: list[dict]) -> dict:
    """Turn the re-parse corrections into arguments for the next ``/inspect``."""
    hints: dict[str, Any] = {
        "sheet_name": preview.get("selected_sheet"),
        "header_row": preview.get("header_row"),
        # Canonical fields only.  The preview also lists legacy aliases
        # (``net_weight_kg`` next to ``line_net_weight``); feeding both back
        # would let the stale alias overwrite the correction, because both
        # resolve to the same field.
        "mapping": {k: v.get("column") for k, v in (preview.get("mapping") or {}).items()
                    if isinstance(v, dict) and v.get("column")
                    and not v.get("canonical_field")},
        "units": {},
    }
    for item in reparse:
        key = item["capability"]
        if key == "sheet_select":
            hints["sheet_name"] = item["value"]
        elif key == "header_row":
            hints["header_row"] = int(item["value"])
        elif key == "mapping_column":
            target = item.get("target")
            if isinstance(target, dict):
                hints["mapping"].update(target)
            elif target:
                hints["mapping"][str(target)] = item["value"]
        elif key == "unit_override":
            target = item.get("target")
            if isinstance(target, dict):
                hints["units"].update(target)
            elif target:
                hints["units"][str(target)] = item["value"]
    # One object for the parser: a column and, where the operator supplied one,
    # the unit that column is written in.
    override: dict[str, Any] = {}
    for field, column in hints["mapping"].items():
        unit = hints["units"].get(field)
        override[field] = {"column": column, "unit": unit} if unit else column
    for field, unit in hints["units"].items():
        override.setdefault(field, {"unit": unit})
    hints["mapping_override"] = override
    return hints


# ---------------------------------------------------------------------------
# The review block the API returns
# ---------------------------------------------------------------------------
def build_review(preview: dict, *, acknowledged: list[str] | None = None,
                 container_code: str | None = None) -> dict:
    """Everything the confirmation workbench needs, in one object.

    ``acknowledged`` and ``container_code`` are the operator's recorded answers;
    passing them makes the state block describe the session as it stands, not as
    it was the moment the workbook was read.
    """
    issues = review_issues(preview)
    state = resolve_state(preview, acknowledged=acknowledged,
                          container_code=container_code)
    summary = preview.get("summary") or {}
    container = preview.get("container") or {}
    return {
        "state": state,
        "issues": issues,
        "counts": {
            "cargo_item_line_count": summary.get("cargo_item_line_count"),
            "package_group_count": summary.get("package_group_count"),
            "physical_package_count": summary.get("physical_package_count"),
        },
        "views": {
            "original_rows": {
                "title": "A 原始明细",
                "row_count": len(preview.get("cargo_lines") or []),
                "rows": preview.get("cargo_lines") or [],
            },
            "structure_tree": {
                "title": "B 包装组与物理包装",
                "groups": preview.get("groups") or [],
                "packages": preview.get("packages") or [],
            },
            "issues": {
                "title": "C 异常核验",
                "total": len(issues),
                "by_severity": _count_severities(issues),
                "rows": issues,
            },
        },
        "capabilities": capabilities(),
        "container": {
            "raw": container.get("raw"),
            "token": container.get("token"),
            # The parser writes ``status``/``code``; older previews carry the
            # ``container_type_*`` spelling, so both are read rather than
            # letting the panel silently believe the box was never in doubt.
            "status": container.get("status") or container.get("container_type_status"),
            "code": container.get("code") or container.get("container_type"),
        },
        "acknowledged": list(acknowledged or []),
        "can_confirm": state["can_confirm"],
    }


def _count_severities(issues: list[dict]) -> dict:
    counts = {"P0": 0, "P1": 0, "P2": 0}
    for issue in issues:
        counts[issue["severity"]] = counts.get(issue["severity"], 0) + 1
    return counts
