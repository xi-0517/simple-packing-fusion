"""V3.7 HOTFIX — 装柜报告 PDF（真实 Three.js 渲染图）。

与既有 ``v351_engineering_pdf`` 的区别只有一处，但那是全部意义所在：
那份报告的「三维效果图」是 ``loading.diagrams.render_view`` 用代码画的等轴测
示意（几何正确、但它是示意图），用户明确反馈「完全看不到真正的 3D 效果图」。
这里嵌入的是 ``scene_render.render_plan`` 从**当前 Plan 快照**渲出来的 WebGL
画面：真透视、真遮挡、真柜体。

排版原则（来自本轮任务书 §7.4）：
  * 图片占据页面主要视觉面积，不做页脚缩略图；
  * 每柜至少：等轴测大图 + 顶视 + 门端视图；
  * 报告上的每一个数字都来自同一份 Plan 快照，不重新求解、不重算；
  * 渲染失败必须报错指出柜号，不能悄悄产出一份只有文字的 PDF。
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import fitz

A4_LANDSCAPE = (842.0, 595.0)
M = 26.0
NAVY = (0.08, 0.16, 0.29)
INK = (0.13, 0.16, 0.20)
GREY = (0.42, 0.46, 0.51)
LIGHT = (0.93, 0.95, 0.97)
LINE = (0.82, 0.86, 0.90)
RED = (0.70, 0.17, 0.15)
AMBER = (0.72, 0.44, 0.03)
GREEN = (0.05, 0.45, 0.28)

#: 与 module 生命周期里的状态名一致；报告上必须说人话。
STATE_TEXT = {
    "DRAFT_PLAN": "人工装框草案（未验证）",
    "VALIDATED_PLAN": "已通过服务端校验",
    "CONFIRMED_PLAN": "已确认（仍不等于可出运）",
    "AUTO_PLAN": "自动求解原始方案",
    "ARCHIVED_PLAN": "已归档",
}
VERDICT_TEXT = {
    "FEASIBLE": "几何与客户规则均通过",
    "CONDITIONAL": "条件性（存在未装件或规则待补齐）",
    "INFEASIBLE": "不可行（存在物理安全违规）",
}


def _font_file() -> str:
    from app.services.fonts import find_cjk_font
    found = find_cjk_font()
    if found:
        return found
    raise RuntimeError(
        "未找到中文字体，无法生成中文 PDF；请设置环境变量 SPF_CJK_FONT 指向字体文件，"
        "或安装任一中文字体（simhei / msyh / Noto Sans CJK / WenQuanYi）"
    )


#: simhei/msyh 没有上标字形，PyMuPDF 会画成空心方框 —— 报告里出现方框
#: 读者只会以为是数字坏了，所以老实降级成 ASCII。
_GLYPH = {"³": "3", "²": "2", "㎡": "m2", "m³": "m3", "m²": "m2",
          "•": "·", "\u00a0": " ", "\u200b": "", "≥": ">=", "≤": "<="}


def _glyph(text: str) -> str:
    out = str(text)
    for bad, good in _GLYPH.items():
        out = out.replace(bad, good)
    return out


def _cw(ch: str) -> float:
    return 1.0 if ord(ch) > 0x2E7F else 0.52


def _tw(text: str, size: float) -> float:
    return sum(size * _cw(c) for c in _glyph(str(text)))


def _wrap(text: str, width: float, size: float) -> list[str]:
    lines: list[str] = []
    cur = ""
    for ch in str(text):
        if _tw(cur + ch, size) > width and cur:
            lines.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    return lines


class _Doc:
    def __init__(self, header: str) -> None:
        self.doc = fitz.open()
        self.font = _font_file()
        self.header = header
        self.page: fitz.Page | None = None
        self.y = 0.0
        self.pageno = 0

    # -- primitives ---------------------------------------------------------
    def new_page(self, title: str, subtitle: str = "") -> None:
        page = self.doc.new_page(width=A4_LANDSCAPE[0], height=A4_LANDSCAPE[1])
        self.page = page
        self.pageno += 1
        # 字体是页面级资源：每一页都要登记一次，否则 insert_text 会在
        # 第二页起报 "need font file or buffer"。
        page.insert_font(fontname="cjk", fontfile=self.font)
        W = A4_LANDSCAPE[0]
        page.draw_rect(fitz.Rect(0, 0, W, 40), color=None, fill=NAVY)
        page.insert_text((M, 27), title, fontsize=14, fontname="cjk", color=(1, 1, 1))
        if subtitle:
            # 标题栏是页框绘制阶段写的，绕过了 _Doc.text 的字形降级，
            # 所以这里必须自己过一次 _glyph，否则同样的 m³ 会在这里留方框。
            width = _tw(subtitle, 8.4)
            page.insert_text((W - M - width, 26), _glyph(subtitle), fontsize=8.4,
                             fontname="cjk", color=(0.82, 0.87, 0.93))
        self.y = 40 + 14

    def footer(self, note: str = "") -> None:
        page = self.page
        assert page is not None
        W, H = A4_LANDSCAPE
        page.draw_line(fitz.Point(M, H - 22), fitz.Point(W - M, H - 22),
                       color=LINE, width=0.7)
        page.insert_text((M, H - 10), note or self.header, fontsize=7,
                         fontname="cjk", color=GREY)
        right = f"第 {self.pageno} 页"
        page.insert_text((W - M - _tw(right, 7), H - 10), right, fontsize=7,
                         fontname="cjk", color=GREY)

    def text(self, x: float, y: float, text: str, size: float = 8,
             color=INK, bold: bool = False) -> None:
        self.page.insert_text((x, y), _glyph(str(text)), fontsize=size,
                              fontname="cjk", color=color)

    def right(self, right_x: float, y: float, text: str, size: float = 8,
              color=INK) -> None:
        self.text(right_x - _tw(text, size), y, text, size, color)

    def section(self, title: str, note: str = "") -> None:
        self.ensure(34)
        self.text(M, self.y + 10, title, 10, NAVY)
        if note:
            self.text(M + _tw(title, 10) + 8, self.y + 10, note, 7.4, GREY)
        self.y += 16
        self.page.draw_line(fitz.Point(M, self.y), fitz.Point(A4_LANDSCAPE[0] - M, self.y),
                            color=LINE, width=0.7)
        self.y += 8

    def ensure(self, need: float) -> None:
        if self.y + need > A4_LANDSCAPE[1] - 28:
            self.new_page(self.header, "（续）")

    def para(self, text: str, size: float = 8, color=INK, width: float | None = None,
             indent: float = 0) -> None:
        width = width or (A4_LANDSCAPE[0] - 2 * M - indent)
        for line in _wrap(text, width, size):
            self.ensure(size + 4)
            self.text(M + indent, self.y + size, line, size, color)
            self.y += size + 3.4

    def kpi_row(self, items: list[tuple[str, str, tuple[float, float, float]]]) -> None:
        W = A4_LANDSCAPE[0] - 2 * M
        gap = 8
        card_w = (W - gap * (len(items) - 1)) / len(items)
        h = 44
        self.ensure(h + 6)
        for i, (label, value, color) in enumerate(items):
            x = M + i * (card_w + gap)
            r = fitz.Rect(x, self.y, x + card_w, self.y + h)
            self.page.draw_rect(r, color=LINE, fill=(1, 1, 1), width=0.8)
            self.page.draw_line(fitz.Point(x, self.y), fitz.Point(x, self.y + h),
                                color=color, width=2.4)
            self.text(x + 9, self.y + 14, label, 7.2, GREY)
            size = 13.5
            while _tw(value, size) > card_w - 18 and size > 7:
                size -= 0.5
            self.text(x + 9, self.y + 34, value, size, color)
        self.y += h + 8

    def image(self, png: bytes, box: fitz.Rect, caption: str = "",
              caption_color=GREY) -> fitz.Rect:
        """按原图比例放进 box，绝不拉伸。返回实际占位。"""
        pix = fitz.Pixmap(png)
        ratio = min(box.width / pix.width, box.height / pix.height)
        w, h = pix.width * ratio, pix.height * ratio
        x0 = box.x0 + (box.width - w) / 2
        y0 = box.y0
        rect = fitz.Rect(x0, y0, x0 + w, y0 + h)
        self.page.insert_image(rect, stream=png)
        self.page.draw_rect(rect, color=LINE, width=0.6)
        if caption:
            self.text(rect.x0, rect.y1 + 9, caption, 7.2, caption_color)
            return fitz.Rect(rect.x0, rect.y0, rect.x1, rect.y1 + 12)
        return rect

    def table(self, headers: list[str], rows: list[list[Any]], widths: list[float],
              size: float = 7.4, row_h: float = 12.0, max_rows: int | None = None) -> int:
        total = sum(widths)
        avail = A4_LANDSCAPE[0] - 2 * M
        widths = [w * avail / total for w in widths]
        shown = rows if max_rows is None else rows[:max_rows]

        def draw_head() -> None:
            self.ensure(row_h + 6)
            self.page.draw_rect(fitz.Rect(M, self.y, M + avail, self.y + row_h),
                                color=None, fill=LIGHT)
            x = M
            for i, h in enumerate(headers):
                self.text(x + 4, self.y + row_h - 3.6, h, size - 0.3, NAVY)
                x += widths[i]
            self.y += row_h

        draw_head()
        for row in shown:
            if self.y + row_h > A4_LANDSCAPE[1] - 28:
                self.new_page(self.header, "（续）")
                draw_head()
            x = M
            for i, cell in enumerate(row):
                text = str(cell)
                maxw = widths[i] - 8
                while _tw(text, size) > maxw and len(text) > 1:
                    text = text[:-2] + "…"
                self.text(x + 4, self.y + row_h - 3.6, text, size)
                x += widths[i]
            self.y += row_h
            self.page.draw_line(fitz.Point(M, self.y), fitz.Point(M + avail, self.y),
                                color=LINE, width=0.4)
        return len(rows) - len(shown)

    def save(self) -> bytes:
        self.doc.set_metadata({"title": self.header, "creator": "ForwarderDocAI"})
        out = self.doc.tobytes(deflate=True)
        self.doc.close()
        return out


def _bin_stats(bin_row: dict[str, Any]) -> dict[str, Any]:
    coords = bin_row.get("coords") or []
    vol = sum(float(c.get("length_mm") or 0) * float(c.get("width_mm") or 0)
              * float(c.get("height_mm") or 0) for c in coords) / 1e9
    mass = sum(float(c.get("mass_kg") or 0) for c in coords)
    floor = sum(float(c.get("length_mm") or 0) * float(c.get("width_mm") or 0)
                for c in coords if not (c.get("support_below") or [])) / 1e6
    height = max([float(c.get("z") or 0) + float(c.get("height_mm") or 0)
                  for c in coords], default=0.0)
    return {"placed": len(coords), "volume_m3": vol, "mass_kg": mass,
            "floor_m2": floor, "stack_height_mm": height}


def _container_capacity(code: str) -> tuple[float, float, float]:
    from app.services.loading.container_specs import get_profile

    spec = get_profile(code)
    vol = (spec.internal_length_mm * spec.internal_width_mm * spec.internal_height_mm) / 1e9
    floor = (spec.internal_length_mm * spec.internal_width_mm) / 1e6
    return vol, floor, float(getattr(spec, "max_payload_kg", 0) or 0)


def build_manual_3d_pdf(*, snapshot: dict[str, Any], images: dict[int, dict[str, Any]],
                        plan_hash: str, state: str, verdict: dict[str, Any] | None = None,
                        case_key: str = "", operator: str | None = None,
                        file_name: str | None = None,
                        report_name: str | None = None,
                        source_files: list[str] | None = None) -> bytes:
    """组装 PDF。``images`` 来自 ``scene_render.render_plan``，已逐张校验过非空。"""
    from app.services.simple_packing.manual_plan import summarize_snapshot

    summary = summarize_snapshot(snapshot)
    bins = snapshot.get("per_bin") or []
    master = {str(r.get("cargo_id") or r.get("package_id")): r
              for r in snapshot.get("cargo_packages") or []}
    total = summary["total_packages"]
    placed = summary["placed_packages"]
    verdict = verdict or {}
    vstatus = str(verdict.get("status") or "CONDITIONAL")
    header = (f"{report_name} · {case_key or '未命名方案'}" if report_name
              else f"人工装柜报告 · {case_key or '未命名方案'}")

    doc = _Doc(header)

    # ---------------- 第 1 页：总览 ----------------
    doc.new_page("装柜方案总览", f"Plan Hash {plan_hash[:16]}")
    total_vol = sum(b["volume_m3"] for b in summary["per_bin"])
    total_mass = sum(b["mass_kg"] for b in summary["per_bin"])
    codes: dict[str, int] = {}
    for b in bins:
        code = str(b.get("code") or "20GP")
        codes[code] = codes.get(code, 0) + 1
    code_text = " + ".join(f"{n}×{c}" for c, n in codes.items()) or "—"

    color = GREEN if placed == total else (AMBER if placed else RED)
    doc.kpi_row([
        ("柜型 / 柜数", f"{len(bins)} 柜 {code_text}", NAVY),
        ("装载件数", f"{placed} / {total} 件", color),
        ("装载体积", f"{total_vol:.3f} m³", NAVY),
        ("装载重量", f"{total_mass:,.0f} kg", NAVY),
        ("验证结论", VERDICT_TEXT.get(vstatus, vstatus), GREEN if vstatus == "FEASIBLE" else AMBER),
    ])

    doc.section("方案信息")
    rows = [
        ["方案编号", case_key or "—", "状态", STATE_TEXT.get(state, state)],
        ["计划 Hash", plan_hash[:32], "生成时间", datetime.now().strftime("%Y-%m-%d %H:%M")],
        ["操作人", operator or "—", "数据来源", (source_files or ["—"])[0]],
        ["物理包装", f"{total} 件", "已装 / 未装", f"{placed} / {total - placed}"],
        ["渲染图版本", "V3.7 · Three.js WebGL（真实场景）", "规则版本",
         str(snapshot.get("rule_snapshot", {}).get("version") or "—")],
    ]
    doc.table(["项目", "内容", "项目", "内容"], rows, [90, 300, 80, 320], size=7.6, row_h=14)

    doc.section("本报告的 3D 图是怎么来的")
    doc.para("本报告中的全部三维图，都是把**当前方案的实际坐标**交给 Three.js 场景，"
             "用 WebGL 现场渲染出来的画面：柜体按权威柜型内尺寸绘制，货箱按每件的"
             "长宽高与 X/Y/Z 摆放，因此图中的遮挡、间隙、堆垛层数与现场看到的一致。"
             "它不是示意图，也不是预制图片；换一个方案，图就跟着变。", 7.8, GREY)
    doc.para(f"共渲染 {sum(len(v) for v in images.values())} 张视图，"
             f"覆盖 {len(images)} 个柜位 × 每柜 4 个视角（等轴测 / 顶视 / 门端 / 侧视）。",
             7.8, GREY)

    doc.section("装载汇总")
    head = ["柜位", "柜型", "装载", "体积 m³", "体积率", "重量 kg", "载重率", "占地 m²", "垛高 mm"]
    body = []
    for i, b in enumerate(bins):
        st = _bin_stats(b)
        cap_vol, cap_floor, payload = _container_capacity(str(b.get("code") or "20GP"))
        body.append([
            f"柜 {int(b.get('slot', i)) + 1}", b.get("code") or "—",
            f"{st['placed']}",
            f"{st['volume_m3']:.3f}", f"{st['volume_m3'] / cap_vol * 100:.1f}%" if cap_vol else "—",
            f"{st['mass_kg']:,.1f}",
            f"{st['mass_kg'] / payload * 100:.1f}%" if payload else "—",
            f"{st['floor_m2']:.2f} / {cap_floor:.2f}",
            f"{st['stack_height_mm']:,.0f}",
        ])
    doc.table(head, body, [46, 50, 50, 66, 56, 74, 56, 92, 62], size=7.4, row_h=13)
    doc.footer()

    # ---------------- 每柜 3 页 ----------------
    for i, b in enumerate(bins):
        slot = int(b.get("slot", i))
        code = str(b.get("code") or "20GP")
        st = _bin_stats(b)
        cap_vol, cap_floor, payload = _container_capacity(code)
        imgs = images.get(slot) or {}
        from app.services.loading.container_specs import get_profile
        spec = get_profile(code)

        # --- A：等轴测大图 ---
        doc.new_page(f"柜 {slot + 1} · {code} 装载效果（等轴测）",
                     f"已装 {st['placed']} 件 / 方案共 {total} 件")
        doc.kpi_row([
            ("装载件数", f"{st['placed']} 件", NAVY),
            ("体积", f"{st['volume_m3']:.3f} m³", NAVY),
            ("体积率", f"{st['volume_m3'] / cap_vol * 100:.1f}%" if cap_vol else "—", NAVY),
            ("重量", f"{st['mass_kg']:,.0f} kg", NAVY),
            ("载重率", f"{st['mass_kg'] / payload * 100:.1f}%" if payload else "—",
             RED if payload and st["mass_kg"] > payload else NAVY),
        ])
        iso = imgs.get("iso")
        if iso:
            box = fitz.Rect(M, doc.y, A4_LANDSCAPE[0] - M, A4_LANDSCAPE[1] - 44)
            doc.image(iso["png"], box,
                      f"等轴测：内尺寸 {spec.internal_length_mm}×{spec.internal_width_mm}"
                      f"×{spec.internal_height_mm} mm，门高 {spec.door_height_mm} mm；"
                      f"深蓝为柜门方向。本图由 {iso['width']}×{iso['height']} px 实际渲染，未缩放裁剪。")
            doc.y = A4_LANDSCAPE[1] - 34
        doc.footer(f"{header} · 柜 {slot + 1} 等轴测")

        # --- B：顶视 + 门端 ---
        doc.new_page(f"柜 {slot + 1} · {code} 顶视与门端视图",
                     f"占地 {st['floor_m2']:.2f} / {cap_floor:.2f} m² · 垛高 {st['stack_height_mm']:,.0f} mm")
        doc.y = 54
        top = imgs.get("top")
        door = imgs.get("door")
        half = (A4_LANDSCAPE[0] - 2 * M - 12) / 2
        if top:
            doc.image(top["png"], fitz.Rect(M, doc.y, M + half, doc.y + 210),
                      f"顶视图：地板占用 {st['floor_m2']:.2f} m² / {cap_floor:.2f} m²"
                      f"（{st['floor_m2'] / cap_floor * 100:.0f}%），空白处即可利用空间")
        if door:
            doc.image(door["png"], fitz.Rect(M + half + 12, doc.y, A4_LANDSCAPE[0] - M, doc.y + 210),
                      f"门端视图：堆垛 {st['stack_height_mm']:,.0f} mm，门洞净高 {spec.door_height_mm} mm")
        doc.y += 232

        side = imgs.get("side")
        if side:
            doc.image(side["png"], fitz.Rect(M, doc.y, A4_LANDSCAPE[0] - M, doc.y + 150),
                      "侧视图：沿柜长方向的堆垛与纵向空隙")
            doc.y += 172

        doc.footer(f"{header} · 柜 {slot + 1} 多视角")

        # --- C：该柜货物清单 ---
        coords = sorted(b.get("coords") or [],
                        key=lambda c: (int(c.get("tier") or 0), float(c.get("x") or 0),
                                       float(c.get("y") or 0)))
        doc.new_page(f"柜 {slot + 1} · {code} 货物落位清单",
                     f"{len(coords)} 件 · 按层与纵向位置排序")
        body = []
        for c in coords:
            cid = str(c.get("cargo_id"))
            pkg = master.get(cid, {})
            body.append([
                cid,
                str(pkg.get("cargo_name") or "—")[:18],
                f"{float(c.get('length_mm') or 0):.0f}×{float(c.get('width_mm') or 0):.0f}"
                f"×{float(c.get('height_mm') or 0):.0f}",
                f"{float(c.get('mass_kg') or 0):,.1f}",
                f"{int(c.get('tier') or 0) + 1}",
                f"{float(c.get('x') or 0):.0f}, {float(c.get('y') or 0):.0f}, {float(c.get('z') or 0):.0f}",
                "、".join(c.get("support_below") or []) or "柜底",
                "是" if c.get("rotated") else "—",
            ])
        if not body:
            doc.para("本柜当前没有已落位货物（空柜）。", 8.4, GREY)
        else:
            rest = doc.table(["包装号", "货名", "长×宽×高 mm", "重量 kg", "层",
                              "X, Y, Z", "支撑件", "旋转"], body,
                             [104, 150, 118, 66, 32, 118, 128, 38], size=7.2, row_h=11.6)
            if rest:
                doc.para(f"另有 {rest} 行见「整体分配表」。", 7.4, GREY)
        warns = [c for c in coords if c.get("warnings")]
        if warns:
            doc.section("本柜需人工确认项")
            for c in warns[:10]:
                txt = c["warnings"][0] if isinstance(c.get("warnings"), list) else str(c["warnings"])
                doc.para(f"· {c.get('cargo_id')}：{txt}", 7.4, RED)
        doc.footer(f"{header} · 柜 {slot + 1} 清单")

    # ---------------- 末页：分配、未装、风险 ----------------
    doc.new_page("整体货物分配与未装说明", "本页与前面各柜一一对应")
    doc.section("整体分配表")
    body = []
    for i, b in enumerate(bins):
        slot = int(b.get("slot", i))
        for c in (b.get("coords") or []):
            cid = str(c.get("cargo_id"))
            pkg = master.get(cid, {})
            body.append([f"柜 {slot + 1}", str(b.get("code") or "—"), cid,
                         str(pkg.get("cargo_name") or "—")[:20],
                         f"{float(c.get('mass_kg') or 0):,.1f}",
                         str(int(c.get("tier") or 0) + 1)])
    if body:
        doc.table(["柜位", "柜型", "包装号", "货名", "重量 kg", "层"], body,
                  [56, 60, 130, 300, 90, 40], size=7.2, row_h=11.4)
    else:
        doc.para("本方案尚无货物落位。", 8.4, GREY)

    doc.section("未装货物")
    unplaced = summary["unplaced_packages"]
    if not unplaced:
        doc.para("全部物理包装均已落位。", 8.2, GREEN)
    else:
        doc.para(f"共 {len(unplaced)} 件未装。未装不等于丢失：它们仍在方案里，可以继续放入任何柜位；"
                 "但只要有未装件，本方案就不能被当作完成状态。", 7.8, AMBER)
        rows = []
        placeable = {str(r.get("cargo_id") or r.get("package_id"))
                     for r in (snapshot.get("cargo_packages") or [])
                     if r.get("length_mm") and r.get("width_mm") and r.get("height_mm")}
        for cid in unplaced[:60]:
            pkg = master.get(cid, {})
            why = ("缺三维尺寸，无法落位" if cid not in placeable
                   else "尚未放入柜内（用户未放置）")
            rows.append([cid, str(pkg.get("cargo_name") or "—")[:20],
                         f"{float(pkg.get('length_mm') or 0):.0f}×{float(pkg.get('width_mm') or 0):.0f}"
                         f"×{float(pkg.get('height_mm') or 0):.0f}",
                         f"{float(pkg.get('weight_kg') or pkg.get('gross_weight_kg') or 0):,.1f}",
                         why])
        doc.table(["包装号", "货名", "长×宽×高 mm", "重量 kg", "原因"], rows,
                  [120, 190, 120, 80, 220], size=7.2, row_h=11.4)
        if len(unplaced) > 60:
            doc.para(f"（其余 {len(unplaced) - 60} 件从略）", 7.2, GREY)

    doc.section("风险与待确认事项")
    risks: list[str] = []
    if vstatus == "INFEASIBLE":
        risks.append("服务端判定为不可行：" + "、".join(verdict.get("hard_error_codes") or []) +
                     "。这些是物理安全项，不得靠人工摆放绕过。")
    elif vstatus == "CONDITIONAL":
        detail = []
        if verdict.get("customer_error_codes"):
            detail.append("客户规则未补齐：" + "、".join(verdict["customer_error_codes"]))
        if verdict.get("evidence_codes"):
            detail.append("证据不足：" + "、".join(verdict["evidence_codes"]))
        if unplaced:
            detail.append(f"仍有 {len(unplaced)} 件未装")
        risks.append("条件性方案 —— " + ("；".join(detail) or "存在未确认项") +
                     "。条件性结论不等于通过，不能作为出运依据。")
    if state == "DRAFT_PLAN":
        risks.append("本方案是人工装柜**草案**：所有落位已由服务端逐次校验，但整方案尚未"
                     "经过 confirm 流程，报告只反映当前这一版快照。")
    if not risks:
        risks.append("本次校验未发现硬约束与客户规则问题；顶载证据仍以箱单声明为准。")
    for r in risks:
        doc.para("· " + r, 7.6, RED if vstatus == "INFEASIBLE" else AMBER)

    doc.section("口径说明")
    for line in (
        "1. 图中每一个货箱的尺寸、坐标、朝向，都取自本报告所标注 Plan Hash 的那一份快照；"
        "渲染过程不重新求解、不重排、不做任何吸附。",
        "2. 柜体内尺寸与门高来自权威柜型表 container_specs.py:_PROFILES，"
        "不是从箱单或浏览器抄来的。",
        "3. 3D 图由无头浏览器 + WebGL 实时渲染并逐张做过空白检测，"
        "任何一张图渲染失败都会中止导出并指出柜号，不会用文字顶替。",
        "4. 未装货物保留在方案中，可继续放入；但未装 ≠ 丢失，也 ≠ 已验证。",
    ):
        doc.para(line, 7.4, GREY)
    doc.footer(header)

    return doc.save()
