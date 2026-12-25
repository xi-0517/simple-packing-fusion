"""三维物理实验室 · 手工装柜 PDF 报告。

为什么单独一个模块，而不是复用 ``export_service.build_pdf_report``
------------------------------------------------------------------
那份报告描述的是 **Canonical Plan**：每一行 placement 都能回到服务端已校验
的方案，plan_hash、交付状态、客户规则判定都在。实验室的布局不是——它是浏览器
内存里的一次手工实验，服务端从未校验过它，也永远不会写库。

把两者塞进同一个函数，只要有一个分支忘了打标签，就会产出一份"看起来像正式
方案"的 PDF。所以这里独立成文件，并在**页眉、页脚、封面声明、文件名**四处
都写明 LAB EXPERIMENT。

三条口径
--------
1. **只呈现，不重算。** 件数、体积、利用率、重量全部读快照里的 summary。
   PDF 层再算一遍就有了第二套算法，迟早和屏幕上对不上，而报告是要签字归档的。
2. **实景图来自浏览器，不伪造。** 图片是前端 WebGL 实时渲染的 PNG dataURL。
   没收到图片就明写"本页缺少实景图"，绝不用后端重绘的矢量图冒充现场画面。
3. **暂存区不并入装载统计。** 它的坐标是暂存局部坐标，混进柜内 XYZ 会让读
   报告的人算出错误的利用率。
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import Any

import fitz

from .export_service import (
    A3_LANDSCAPE,
    AMBER,
    FONT_NAME,
    FONT_PATH,
    GRAPHITE,
    LIGHT,
    MUTED,
    NAVY,
    RED,
    WHITE,
    _insert_text,
    _new_page,
    _right_text,
    _safe,
    decode_capture,
    finalize_pdf,
)

#: 与前端 ``LAB_EXPORT_SCHEMA`` 对应。不匹配时拒绝出图，而不是尽力解析——
#: 一份结构读错的报告比没有报告更危险。
LAB_SNAPSHOT_SCHEMA = "lab-snapshot/1"

#: 单张图片上限（解码后字节）。1600×1000 的 PNG 通常 200–600 KB；10 MB 足够，
#: 同时挡住误传整页 base64 或恶意大包。
MAX_IMAGE_BYTES = 10 * 1024 * 1024

_VIEW_LABELS = {
    "iso": "ISO 等轴三维（实景）",
    "top": "TOP 俯视（实景）",
    "front": "FRONT 柜门正视（实景）",
    "side": "SIDE 侧视（实景）",
}


class LabSnapshotError(ValueError):
    """快照结构不合法。API 层据此返回 422，而不是 500。"""


def _lab_header(page: fitz.Page, title: str, subtitle: str, *,
                name: str, created_at: str, experiment_no: str = "—") -> None:
    """实验室专用页眉：深蓝标题条 + 红色 LAB 警示条。

    红色条是刻意的：正式报告是深蓝 + 琥珀，实验室报告多一条红。任何人把
    两种 PDF 并排放在桌上，不需要读小字就能分清哪一份不能出运。

    右上角三行是刻意分开的：``报告名称`` 可以随用户改（它是这份文件的名字），
    ``实验编号`` 永远是快照里的 ``plan_id``（它是可追溯的锚点，改名会切断追溯）。
    """
    width = page.rect.width
    page.draw_rect(fitz.Rect(0, 0, width, 64), color=None, fill=NAVY)
    page.draw_rect(fitz.Rect(0, 64, width, 86), color=None, fill=RED)
    _insert_text(page, (32, 28), title, 17, WHITE)
    _insert_text(page, (32, 48), subtitle, 9, (0.84, 0.88, 0.93))
    _right_text(page, width - 32, 22, f"报告名称：{_safe(name)}", 9, WHITE)
    _right_text(page, width - 32, 36, f"实验编号：{_safe(experiment_no)}", 7.5,
                (0.84, 0.88, 0.93))
    _right_text(page, width - 32, 49, f"生成时间：{_safe(created_at)}", 7.5, (0.84, 0.88, 0.93))
    _insert_text(page, (32, 78),
                 "LAB EXPERIMENT · 三维物理实验室实验会话 · 非正式装柜方案 · 不得据此出运",
                 9, WHITE)


def _lab_footer(doc: fitz.Document) -> None:
    for index, page in enumerate(doc):
        width, height = page.rect.width, page.rect.height
        page.draw_line(fitz.Point(32, height - 30), fitz.Point(width - 32, height - 30),
                       color=(0.84, 0.88, 0.92), width=0.6)
        _insert_text(page, (32, height - 14),
                     "实验室会话快照 · 未写库 · 未覆盖正式 Plan · 业务结论以服务端 Validator 返回为准",
                     8, MUTED)
        _right_text(page, width - 32, height - 14, f"第 {index + 1} / {doc.page_count} 页", 8, MUTED)


def _card(page: fitz.Page, x: float, y: float, w: float, h: float,
          label: str, value: str) -> None:
    page.draw_rect(fitz.Rect(x, y, x + w, y + h), color=(0.84, 0.88, 0.92), fill=LIGHT)
    _insert_text(page, (x + 12, y + 18), label, 8, MUTED)
    _insert_text(page, (x + 12, y + 40), value, 11, GRAPHITE)


def _fmt(value: Any, digits: int = 0, suffix: str = "") -> str:
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return _safe(value)
    if digits <= 0:
        return f"{number:,.0f}{suffix}"
    return f"{number:,.{digits}f}{suffix}"


#: 与前端 ``SceneEngine.captureView()`` 的产出格式一致；实现放在
#: ``export_service`` 里，因为正式报告也要用同一条解码路径（同一份魔数白名单、
#: 同一个大小上限）。这里只是别名，避免两份解码逻辑各自漂移。
decode_image = decode_capture


def _validate_snapshot(snapshot: Any) -> dict:
    if not isinstance(snapshot, dict):
        raise LabSnapshotError("快照必须是对象")
    if snapshot.get("kind") != "LAB_EXPERIMENT":
        raise LabSnapshotError("这不是实验室快照（kind 必须为 LAB_EXPERIMENT）")
    schema = str(snapshot.get("schema") or "")
    if schema != LAB_SNAPSHOT_SCHEMA:
        raise LabSnapshotError(f"快照结构版本不支持：{schema or '缺失'}（需要 {LAB_SNAPSHOT_SCHEMA}）")
    if not isinstance(snapshot.get("placements"), list):
        raise LabSnapshotError("快照缺少 placements 数组")
    if not isinstance(snapshot.get("summary"), dict):
        raise LabSnapshotError("快照缺少 summary")
    return snapshot


def _page_overview(doc: fitz.Document, snap: dict, *, name: str, created_at: str,
                   experiment_no: str = "") -> None:
    page = _new_page(doc)
    _lab_header(page, "手工装柜实验总览", "LAB EXPERIMENT SUMMARY", name=name,
                created_at=created_at, experiment_no=experiment_no)

    plan = snap.get("plan") or {}
    summary = snap.get("summary") or {}
    interior = plan.get("interior") or {}
    business = snap.get("business") or {}

    _insert_text(page, (32, 116), _safe(name), 22 if len(_safe(name)) <= 22 else 15, NAVY)
    _insert_text(page, (32, 142),
                 f"柜型：{_safe(plan.get('container_code') or '—')}    "
                 f"柜位：第 {_safe(int(plan.get('slot') or 0) + 1)} 柜    "
                 f"方案版本：{_safe(str(plan.get('plan_hash') or '—')[:16])}",
                 10, MUTED)

    utilization = summary.get("volume_utilization")
    # 质量合计与未声明件数：老快照没有 summary 字段，退回按明细求和（明写来源）。
    mass_kg, mass_unknown, mass_derived = _mass_total(snap)
    cards = [
        ("内部尺寸", f"{_fmt(interior.get('length_mm'))} × {_fmt(interior.get('width_mm'))}"
                     f" × {_fmt(interior.get('height_mm'))} mm"),
        ("柜内已装载", f"{_fmt(summary.get('placed_count'))} 件"),
        ("柜外暂存", f"{_fmt(summary.get('staged_count'))} 件（不计入装载）"),
        ("待装池剩余", f"{_fmt(summary.get('pool_count'))} 件"),
        ("装载体积", f"{_fmt(summary.get('placed_volume_m3'), 3)} 立方米"),
        ("体积利用率", f"{_fmt((utilization or 0) * 100, 1)}%"),
        ("装载质量", f"{_fmt(mass_kg, 1)} kg"
                     + ("（按明细求和）" if mass_derived else "")
                     + (f"（{mass_unknown} 件未声明）" if mass_unknown else "")),
        ("实验步数", f"{_fmt(summary.get('history_steps'))} 步"),
        ("快照结构", _safe(snap.get("schema"))),
        ("导出时间", _safe(str(snap.get("exported_at") or created_at))),
        ("业务结论", _safe(business.get("status") or "未校验")),
        ("装载件数 / 清单", f"{_fmt(summary.get('placed_count'))} / "
                            f"{_fmt(summary.get('package_count'))} 件"),
    ]
    x0, y0, cw, ch = 32.0, 168.0, 268.0, 56.0
    for index, (label, value) in enumerate(cards):
        col, row = index % 4, index // 4
        _card(page, x0 + col * (cw + 12), y0 + row * (ch + 12), cw, ch, label, value)

    # ---- 业务结论：这是整份报告最需要被读到的一段
    y = 396.0
    _insert_text(page, (32, y), "业务合规结论（服务端 Validator，dry-run）", 12, NAVY)
    y += 20
    if business:
        status = _safe(business.get("status"))
        severity = _safe(business.get("severity") or "—")
        message = _safe(business.get("message") or "—")
        reason = _safe(business.get("reason") or "—")
        tone = RED if severity in ("error", "hard") else AMBER if severity == "warning" else GRAPHITE
        _insert_text(page, (32, y), f"结论：{status}    严重度：{severity}", 10, tone)
        y += 18
        _insert_text(page, (32, y), f"原因：{reason}", 9, GRAPHITE)
        y += 16
        # 消息可能很长，用 textbox 自动折行，避免越出 A3 右边界。
        page.insert_textbox(fitz.Rect(32, y, page.rect.width - 32, y + 54),
                            message, fontsize=9, color=GRAPHITE,
                            fontname=FONT_NAME, align=0)
        y += 60
        for label, key in (("HARD 错误码", "hard_error_codes"),
                           ("客户规则错误码", "customer_error_codes"),
                           ("告警码", "warning_codes")):
            codes = business.get(key) or []
            if codes:
                _insert_text(page, (32, y), f"{label}：{'、'.join(str(c) for c in codes)}", 8, AMBER)
                y += 15
    else:
        _insert_text(page, (32, y), "本次导出未附带业务校验结论；不代表方案合规。", 9, AMBER)
        y += 18

    # ---- 声明：**锚在页脚上方**而不是跟着上面流。
    #
    # 跟着流走过一版：业务结论只有两三行时，声明会浮在页面中部、下方空出
    # 200 pt 的白；业务结论很长时又会被挤到页脚里。这一段是整份报告唯一
    # "读错会出运"的话，位置必须与上面的文字长度无关。
    decl_y = 714.0
    page.draw_rect(fitz.Rect(32, decl_y - 14, page.rect.width - 32, decl_y + 56),
                   color=None, fill=(1.0, 0.96, 0.94))
    _insert_text(page, (32, decl_y), "本文件的性质", 11, RED)
    page.insert_textbox(
        fitz.Rect(44, decl_y + 4, page.rect.width - 44, decl_y + 52),
        _safe(snap.get("warning")
              or "这是三维物理实验室的实验会话快照，不是正式装柜方案。"),
        fontsize=9, color=GRAPHITE, fontname=FONT_NAME, align=0,
    )

    # ---- 操作历史：说明这份布局是"怎么做出来的"，出问题时这是唯一的线索。
    #
    # 填在"业务结论"与"声明"之间的空白里，**两列排**：30 步的单列会一路顶到
    # 声明块上（实测只放得下 6 条，其余全丢）。列数按剩余高度算，装不下就
    # 只印最近的那些，并写明总数——不静默截断。
    labels = summary.get("history_labels") or []
    if labels:
        top = y + 22
        bottom = decl_y - 34
        rows_per_col = int((bottom - top - 16) // 14)
        if rows_per_col >= 3:
            capacity = rows_per_col * 2
            shown = min(len(labels), capacity)
            window = labels[len(labels) - shown:]   # 取**最近**的，不是最早的
            total_steps = summary.get("history_steps") or len(labels)
            _insert_text(page, (32, top),
                         f"最近操作（共 {_fmt(total_steps)} 步"
                         + (f"，此处为最后 {shown} 步" if shown < len(labels) else "")
                         + "）", 11, NAVY)
            col_w = (page.rect.width - 64) / 2
            for index, label in enumerate(window):
                col, row = index // rows_per_col, index % rows_per_col
                _insert_text(page, (32 + col * col_w, top + 18 + row * 14),
                             f"{len(labels) - shown + index + 1}. {_safe(label)}", 8, GRAPHITE)
        else:
            _insert_text(page, (32, top),
                         f"最近操作共 {_fmt(summary.get('history_steps') or len(labels))} 步"
                         "（本页空间不足，未展开）", 8, MUTED)


def _page_views(doc: fitz.Document, images: dict[str, str], *, name: str,
                created_at: str, snap: dict, experiment_no: str = "") -> None:
    """第 2 页：真实 3D 实景图。

    版式是"1 大 + 3 小 + 右侧读数"而不是 2×2：等轴图是用户认得出的那张，
    给它 720×450 的整块；三个正交视图只用来核对遮挡关系，360×180 足够。
    2×2 的均分会让等轴图缩到 550×332，在 A3 上细节全糊；而右侧那条读数栏
    填掉了主图旁边 400 pt 的空白——报告不是海报，每一寸都该有信息。
    """
    page = _new_page(doc)
    _lab_header(page, "三维实景图", "REAL-TIME WEBGL CAPTURES", name=name,
                created_at=created_at, experiment_no=experiment_no)

    decoded: dict[str, bytes] = {}
    for view in ("iso", "top", "front", "side"):
        png = decode_image(images.get(view, ""))
        if png:
            decoded[view] = png

    if not decoded:
        # 整页只有一句话会像"漏印"。这里把缺图写成可执行的补救步骤——读者
        # 拿到的是"下一步做什么"，而不是一句无能为力的报错。
        _insert_text(page, (32, 130), "本页缺少实景图", 16, RED)
        page.insert_textbox(
            fitz.Rect(32, 158, page.rect.width - 32, 230),
            "导出时浏览器未能提供 WebGL 截图。常见原因：无 GPU 的无头环境、"
            "画布尺寸为 0、渲染上下文丢失。报告仍包含完整的位姿与支撑数据"
            "（见后续页），但请勿把本页当作现场画面。",
            fontsize=10, color=GRAPHITE, fontname=FONT_NAME, align=0,
        )
        steps = (
            "如何补上实景图\n\n"
            "1. 用支持 WebGL 的桌面浏览器（Chrome / Edge）打开装柜工作站，"
            "不要用无头浏览器或远程桌面里的软件渲染。\n\n"
            "2. 进入「简易智能装箱 → M · 人工自主装柜 → 物理实验室」，"
            "确认画面里能正常看到柜体与货物。\n\n"
            "3. 点右上角「导出 PDF 报告」，报告会在第 2 页放入当前视角的四张实景图。"
        )
        inner_w = page.rect.width - 96
        box_h = _textbox_height(steps, inner_w, 10) + 34
        page.draw_rect(fitz.Rect(32, 262, page.rect.width - 32, 262 + box_h),
                       color=(0.84, 0.88, 0.92), fill=LIGHT)
        page.insert_textbox(fitz.Rect(48, 278, 48 + inner_w, 262 + box_h - 16),
                            steps, fontsize=10, color=GRAPHITE,
                            fontname=FONT_NAME, align=0)
        return

    summary = snap.get("summary") or {}
    plan = snap.get("plan") or {}
    _insert_text(page, (32, 104),
                 f"以下图片由浏览器 WebGL 按当前实验布局实时渲染，共 "
                 f"{len(snap.get('placements') or [])} 件在柜。"
                 "标签位置随相机距离换算，不是货物坐标。", 9, MUTED)

    big = decoded.get("iso")
    if big:
        _insert_text(page, (32, 130), _VIEW_LABELS["iso"], 10, NAVY)
        page.insert_image(fitz.Rect(32, 138, 752, 588), stream=big, keep_proportion=True)

    # ---- 右侧读数：与主图并排，说明这张图对应的是哪一柜、装了多少
    panel = fitz.Rect(768, 138, 1158, 588)
    page.draw_rect(panel, color=(0.84, 0.88, 0.92), fill=LIGHT)
    px, py = 784.0, 168.0
    _insert_text(page, (px, py), "这一柜的读数", 10, NAVY)
    py += 22
    rows = [
        ("柜型", _safe(plan.get("container_code") or "—")),
        ("柜位", f"第 {_safe(int(plan.get('slot') or 0) + 1)} 柜"),
        ("柜内件数", f"{_fmt(summary.get('placed_count'))} 件"),
        ("柜外暂存", f"{_fmt(summary.get('staged_count'))} 件"),
        ("待装剩余", f"{_fmt(summary.get('pool_count'))} 件"),
        ("体积利用率", f"{_fmt((summary.get('volume_utilization') or 0) * 100, 1)}%"),
        ("装载质量", f"{_fmt(summary.get('placed_mass_kg'), 1)} kg"),
    ]
    for label, value in rows:
        _insert_text(page, (px, py), label, 8, MUTED)
        _insert_text(page, (px + 110, py), value, 9, GRAPHITE)
        py += 20
    py += 10
    page.draw_line(fitz.Point(px, py), fitz.Point(1158 - 16, py),
                   color=(0.84, 0.88, 0.92), width=0.6)
    py += 20
    page.insert_textbox(
        fitz.Rect(px, py, 1158 - 16, py + 150),
        "读图说明：主图为等轴视角，柜门朝右；小图分别对应俯视、柜门正视、"
        "侧视。图片是浏览器实时渲染的截图，不是后端重绘的示意图——"
        "你在实验室里看到什么，这里就是什么。",
        fontsize=8, color=GRAPHITE, fontname=FONT_NAME, align=0,
    )

    small_views = [v for v in ("top", "front", "side") if v in decoded]
    for index, view in enumerate(small_views):
        x = 32 + index * 372
        _insert_text(page, (x, 612), _VIEW_LABELS[view], 10, NAVY)
        page.insert_image(fitz.Rect(x, 620, x + 360, 800), stream=decoded[view],
                          keep_proportion=True)

    missing = [v for v in ("iso", "top", "front", "side") if v not in decoded]
    if missing:
        _insert_text(page, (32, 806),
                     "缺失视角：" + "、".join(_VIEW_LABELS.get(v, v) for v in missing)
                     + "（渲染失败，未用示意图代替）", 8, AMBER)


def _table_header(page: fitz.Page, columns: list[tuple[str, float]], y: float) -> float:
    x = 32.0
    for label, width in columns:
        page.draw_rect(fitz.Rect(x, y, x + width, y + 20), color=None, fill=NAVY)
        _insert_text(page, (x + 4, y + 14), label, 7, WHITE)
        x += width
    return y + 20


def _table_row(page: fitz.Page, columns: list[tuple[str, float]], values: list[str], y: float) -> float:
    x = 32.0
    for (label, width), value in zip(columns, values):
        page.draw_rect(fitz.Rect(x, y, x + width, y + 20), color=(0.88, 0.91, 0.94), fill=None)
        _insert_text(page, (x + 4, y + 14), value, 7, GRAPHITE)
        x += width
    return y + 20


def _textbox_height(text: str, width: float, fontsize: float = 9) -> float:
    """量出这段文字在给定宽度下要占多少高度（pt）。

    说明框如果按固定高度画，短文本下面就会留出一大块空底色，读起来像少印了
    内容。PyMuPDF 的 ``insert_textbox`` 返回剩余高度，拿它反推即可——量在临时
    页上做，不污染正式页。
    """
    probe = fitz.open()
    try:
        page = probe.new_page(width=max(width, 32), height=4000)
        if os.path.exists(FONT_PATH):
            try:
                page.insert_font(fontname=FONT_NAME, fontfile=FONT_PATH)
            except Exception:
                pass
        left = page.insert_textbox(fitz.Rect(0, 0, width, 4000), text,
                                   fontsize=fontsize, fontname=FONT_NAME, align=0)
        return max(24.0, 4000.0 - float(left))
    finally:
        probe.close()


def _mass_total(snap: dict) -> tuple[float | None, int, bool]:
    """柜内质量合计 → ``(kg, 未声明件数, 是否按明细求和)``。

    快照的 ``summary.placed_mass_kg`` 是权威值（由会话层算好，报告只呈现）。
    但 Gate 49.4 之前导出的快照没有这个字段，直接印会得到「— kg」——而同一页
    的明细里每行都有质量，读者只会认为报告坏了。

    此时退回按明细求和，并把 ``derived=True`` 传出去让调用方**明写来源**。
    这不是"重算口径"：求和用的就是本页打印出来的那些数字，可逐行核对；而
    快照声明的合计与明细求和如果不一致，仍以声明的为准，不在这里纠偏。
    """
    summary = snap.get("summary") or {}
    declared = summary.get("placed_mass_kg")
    if declared is not None:
        try:
            return float(declared), int(summary.get("mass_unknown_count") or 0), False
        except (TypeError, ValueError):
            pass
    rows = snap.get("placements") or []
    if not rows:
        return None, 0, False
    total = 0.0
    unknown = 0
    for row in rows:
        mass = row.get("gross_weight_kg")
        if mass is None:
            unknown += 1
            continue
        try:
            total += float(mass)
        except (TypeError, ValueError):
            unknown += 1
    return round(total, 1), unknown, True


def _page_placements(doc: fitz.Document, snap: dict, *, name: str, created_at: str,
                     experiment_no: str = "") -> None:
    placements = snap.get("placements") or []
    columns = [("编号", 150), ("x", 64), ("y", 64), ("z", 64), ("摆放尺寸 mm", 200),
               ("旋转", 50), ("质量 kg", 84), ("支撑率", 74), ("支撑件", 260), ("落地", 96)]
    rows_per_page = 26
    total = max(1, (len(placements) + rows_per_page - 1) // rows_per_page)
    for page_index in range(total):
        page = _new_page(doc)
        _lab_header(page, "柜内货物明细", f"PLACEMENTS · 第 {page_index + 1}/{total} 页",
                    name=name, created_at=created_at, experiment_no=experiment_no)
        y = _table_header(page, columns, 104.0)
        chunk = placements[page_index * rows_per_page:(page_index + 1) * rows_per_page]
        if not chunk:
            _insert_text(page, (32, y + 18), "本次实验尚未装入任何货物。", 10, MUTED)
            continue
        for row in chunk:
            ratio = row.get("support_ratio")
            values = [
                _safe(row.get("package_id")),
                _fmt(row.get("x_mm")), _fmt(row.get("y_mm")), _fmt(row.get("z_mm")),
                f"{_fmt(row.get('length_mm'))}×{_fmt(row.get('width_mm'))}×{_fmt(row.get('height_mm'))}",
                "是" if row.get("rotated") else "否",
                _fmt(row.get("gross_weight_kg"), 2),
                f"{_fmt((ratio or 0) * 100, 1)}%",
                _safe("、".join(row.get("support_ids") or []) or "—"),
                "地面" if row.get("on_floor") else _safe(row.get("landing_status") or "叠放"),
            ]
            y = _table_row(page, columns, values, y)
            if y > 780:
                break
        # 合计只出现在最后一页：分页时每页都写合计会让读者以为每页各自成册。
        if page_index == total - 1:
            summary = snap.get("summary") or {}
            mass, unknown, derived = _mass_total(snap)
            y += 8
            page.draw_line(fitz.Point(32, y), fitz.Point(32 + sum(w for _, w in columns), y),
                           color=(0.72, 0.78, 0.85), width=0.8)
            y += 6
            _insert_text(page, (32, y + 12),
                         f"合计：{_fmt(summary.get('placed_count'))} 件 · "
                         f"{_fmt(summary.get('placed_volume_m3'), 3)} 立方米 · "
                         f"{_fmt(mass, 1)} kg"
                         # 早于 Gate 49.4 导出的快照没有 placed_mass_kg。此时按明细
                         # 求和并**明写来源**：明细就在同一页上，读者能自己核对；不
                         # 写来源的话，同一个数字会被当成"快照声明的合计"。
                         + ("（按明细求和）" if derived else "")
                         + (f"（{_fmt(unknown)} 件未声明质量）" if unknown else "")
                         + f" · 体积利用率 {_fmt((summary.get('volume_utilization') or 0) * 100, 1)}%",
                         9, NAVY)


def _page_remaining(doc: fitz.Document, snap: dict, *, name: str, created_at: str,
                    experiment_no: str = "") -> None:
    """暂存区与待装池：这两块**不是装载**，必须与柜内明细分开列。"""
    staged = snap.get("staged") or []
    pool = snap.get("pool") or []
    page = _new_page(doc)
    _lab_header(page, "柜外暂存与待装池", "STAGED OUTSIDE / NOT LOADED", name=name,
                created_at=created_at, experiment_no=experiment_no)

    _insert_text(page, (32, 104),
                 "本页货物均未装入柜内，不计入装载件数、体积利用率与重心。"
                 "暂存坐标为暂存区局部坐标（原点 = 暂存区左下角），不是柜内 XYZ。",
                 9, AMBER)

    y = 126.0
    _insert_text(page, (32, y), f"柜外暂存（{len(staged)} 件）", 11, NAVY)
    y += 14
    columns = [("编号", 160), ("名称", 180), ("暂存 x", 110), ("暂存 y", 110),
               ("暂存 z", 110), ("尺寸 mm", 240), ("质量 kg", 110)]
    y = _table_header(page, columns, y)
    for row in staged[:18]:
        values = [
            _safe(row.get("package_id")),
            _safe(row.get("name") or "—"),
            _fmt(row.get("staging_sx_mm")), _fmt(row.get("staging_sy_mm")),
            _fmt(row.get("staging_sz_mm")),
            f"{_fmt(row.get('length_mm'))}×{_fmt(row.get('width_mm'))}×{_fmt(row.get('height_mm'))}",
            _fmt(row.get("gross_weight_kg"), 2),
        ]
        y = _table_row(page, columns, values, y)
    if not staged:
        _insert_text(page, (32, y + 16), "暂存区为空。", 9, MUTED)
        y += 34
    elif len(staged) > 18:
        _insert_text(page, (32, y + 14), f"另有 {len(staged) - 18} 件暂存货未在此页列出。", 8, MUTED)
        y += 32

    y += 24
    _insert_text(page, (32, y), f"待装池（{len(pool)} 件）", 11, NAVY)
    y += 14
    pool_columns = [("编号", 160), ("名称", 400), ("尺寸 mm", 280), ("质量 kg", 120)]
    y = _table_header(page, pool_columns, y)
    for row in pool[:20]:
        values = [
            _safe(row.get("package_id")),
            _safe(row.get("name") or "—"),
            f"{_fmt(row.get('length_mm'))}×{_fmt(row.get('width_mm'))}×{_fmt(row.get('height_mm'))}",
            _fmt(row.get("gross_weight_kg"), 2),
        ]
        y = _table_row(page, pool_columns, values, y)
    if not pool:
        _insert_text(page, (32, y + 16), "待装池为空（货物已全部装入或暂存）。", 9, MUTED)
    elif len(pool) > 20:
        _insert_text(page, (32, y + 14), f"另有 {len(pool) - 20} 件待装货未在此页列出。", 8, MUTED)

    # 口径说明：这三块货物在系统里是三套坐标、三套计数，读者最容易犯的错
    # 就是把暂存货加进装载率，所以必须写清楚"加不加"。
    #
    # 位置跟着表格走（`y + 20`），而不是死钉在 590：钉死的时候，只有一个待装
    # 件的那份报告中间会空出 300 pt 的白，读起来像漏印了一页。加下界 320 是
    # 为了让内容极短时说明块也不会顶到表格上方的标题区；表格长到 540 以下
    # 就直接跳过——说明块不能压在数据行上。
    if y < 540:
        note = (
            "口径说明\n\n"
            "柜内已装载：计入装载件数、装载体积、体积利用率与重心计算；坐标是柜内 XYZ"
            "（原点 = 柜门内左下角）。\n\n"
            "柜外暂存：手工摆到柜门外操作台上的货，尚未入柜。坐标是暂存区局部坐标，"
            "与本页两个表之外的任何装载指标无关；不得把它当成已装载。\n\n"
            "待装池：本次实验未动过的货，保持进入实验室时的原始状态。它们仍然属于"
            "本票清单，只是这一柜没装。\n\n"
            "三块的件数之和等于清单总件数；若不等，说明会话中发生过撤销或清空，"
            "以快照导出时的状态为准。"
        )
        box_top = max(y + 20, 320.0)
        inner_w = page.rect.width - 96
        box_h = _textbox_height(note, inner_w, 9) + 32
        page.draw_rect(fitz.Rect(32, box_top, page.rect.width - 32, box_top + box_h),
                       color=(0.84, 0.88, 0.92), fill=LIGHT)
        page.insert_textbox(
            fitz.Rect(48, box_top + 16, 48 + inner_w, box_top + box_h - 16),
            note, fontsize=9, color=GRAPHITE, fontname=FONT_NAME, align=0,
        )


def build_lab_pdf_report(snapshot: dict, images: dict[str, str] | None = None,
                         *, name: str = "lab-experiment",
                         created_at: str | None = None) -> bytes:
    """把一次实验室会话渲染成 A3 横向 PDF。

    ``images`` 的键是 ``iso`` / ``top`` / ``front`` / ``side``，值是前端
    ``SceneEngine.captureView()`` 产出的 PNG dataURL。缺图不报错，页面上会
    明写"缺少实景图"——报告可以没有照片，但不能有假照片。
    """
    snap = _validate_snapshot(snapshot)
    stamp = created_at or datetime.now().isoformat(timespec="seconds")
    plan = snap.get("plan") or {}
    # 实验编号 = 快照里的 plan_id，**不跟着报告名称改**：报告名称是这份文件
    # 叫什么，实验编号是它对应哪一次手工实验，两者混用会让事后追溯断线。
    experiment_no = str(plan.get("plan_id") or "—")
    if name:
        safe_name = name
    elif experiment_no != "—":
        safe_name = experiment_no
    else:
        safe_name = "lab-experiment"

    doc = fitz.open()
    _page_overview(doc, snap, name=safe_name, created_at=stamp, experiment_no=experiment_no)
    _page_views(doc, images or {}, name=safe_name, created_at=stamp, snap=snap,
                experiment_no=experiment_no)
    _page_placements(doc, snap, name=safe_name, created_at=stamp, experiment_no=experiment_no)
    if (snap.get("staged") or []) or (snap.get("pool") or []):
        _page_remaining(doc, snap, name=safe_name, created_at=stamp,
                        experiment_no=experiment_no)
    _lab_footer(doc)
    payload = finalize_pdf(doc)
    return payload


__all__ = [
    "LAB_SNAPSHOT_SCHEMA",
    "LabSnapshotError",
    "build_lab_pdf_report",
    "decode_image",
]
