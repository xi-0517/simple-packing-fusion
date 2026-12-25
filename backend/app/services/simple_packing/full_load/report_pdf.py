"""满载寻优 PDF 报告：逐件搭配、例外清单、空间利用率与连续剩余空间。

PyMuPDF 直接绘制（与已验证的 CJ 报告同一路线），不依赖无头浏览器。
所有数字来自求解结果及最终落位的独立空间复算；禁止硬编码件数或尺寸。

**三维实景页**（``images`` 非 None 时才有）：图片是浏览器 WebGL 当场渲染的
画面，包含用户自己转过的相机与打开的图层。它不是后端重绘——本文件其余页里
的俯视图是矢量重绘，两者必须分开标注，否则读报告的人会把"示意图"当成"现场"。
"""

from __future__ import annotations

from typing import Any

import fitz

from .arrangement import analyze_container_space, build_full_arrangement

W, H = 842.0, 595.0          # A4 横向
M = 30.0
NAVY = (0.10, 0.19, 0.32)
INK = (0.14, 0.16, 0.19)
GREY = (0.42, 0.45, 0.50)
LINE = (0.83, 0.85, 0.88)
RED = (0.72, 0.20, 0.18)
AMBER = (0.75, 0.45, 0.05)
GREEN = (0.08, 0.50, 0.31)
FILL_SOFT = (0.96, 0.97, 0.99)
FILL_WARN = (0.99, 0.91, 0.88)


def _font_path() -> str:
    from app.services.fonts import find_cjk_font
    found = find_cjk_font()
    if found:
        return found
    raise RuntimeError(
        "未找到中文字体，无法生成中文 PDF；请设置环境变量 SPF_CJK_FONT 指向字体文件，"
        "或安装任一中文字体（simhei / msyh / Noto Sans CJK / WenQuanYi）"
    )


def _cw(ch: str) -> float:
    return 1.0 if ord(ch) > 0x2E7F else 0.52


def _tw(text: str, size: float) -> float:
    return sum(size * _cw(ch) for ch in str(text))


def _txt(page, x: float, y: float, text: str, size: float = 8.0,
         color=INK) -> None:
    page.insert_text((x, y), str(text), fontsize=size, fontname="sh", color=color)


def _txt_r(page, right: float, y: float, text: str, size: float = 8.0,
           color=INK) -> None:
    _txt(page, right - _tw(text, size), y, text, size, color)


def _wrap(text: str, width: float, size: float) -> list[str]:
    lines, cur = [], ""
    for ch in str(text):
        if _tw(cur + ch, size) > width and cur:
            lines.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    return lines or [""]


class _Doc:
    """自动分页的画布，页眉页脚统一。"""

    def __init__(self, result: dict, filename: str | None):
        self.doc = fitz.open()
        self.font = _font_path()
        self.result = result
        self.filename = filename or "满载寻优箱单"
        self.page = None
        self.y = 0.0
        self.page_no = 0

    def new_page(self, title: str) -> None:
        self.page_no += 1
        self.page = self.doc.new_page(width=W, height=H)
        self.page.insert_font(fontname="sh", fontfile=self.font)
        self.page.draw_rect(fitz.Rect(0, 0, W, 46), color=None, fill=NAVY)
        _txt(self.page, M, 18, "简易智能装箱 · 满载寻优（Shadow 研究）", 7.4,
             (0.72, 0.79, 0.88))
        _txt(self.page, M, 37, title, 11.5, (1, 1, 1))
        _txt_r(self.page, W - M, 37, self.result.get("result_id", ""), 8,
               (0.72, 0.79, 0.88))
        self.y = 60.0

    def ensure(self, needed: float, title: str) -> None:
        if self.page is None or self.y + needed > H - 44:
            self.new_page(title)

    def footer(self) -> None:
        for page in self.doc:
            page.draw_line(fitz.Point(M, H - 34), fitz.Point(W - M, H - 34),
                           color=LINE, width=0.5)
            _txt(page, M, H - 20,
                 "Shadow 研究输出：几何/规则证据不等于出运许可，顶载与绑扎仍待确认",
                 6.6, GREY)
            _txt_r(page, W - M, H - 20, f"{page.number + 1} / {len(self.doc)}",
                   6.6, GREY)

    def section(self, title: str, note: str = "") -> None:
        self.ensure(26, title)
        _txt(self.page, M, self.y, title, 9.0, NAVY)
        if note:
            _txt(self.page, M + _tw(title, 9.0) + 8, self.y, note, 6.6, GREY)
        self.y += 12

    def para(self, text: str, size: float = 7.6, color=INK) -> None:
        for line in _wrap(text, W - 2 * M, size):
            self.ensure(size * 1.6, "说明（续）")
            _txt(self.page, M, self.y, line, size, color)
            self.y += size * 1.5

    def table(self, headers: list[str], rows: list[list[Any]], widths: list[float],
              title: str = "", size: float = 7.2) -> None:
        if title:
            self.section(title)
        lead = size * 1.42
        for row in [headers, *rows]:
            cells = [_wrap(c, widths[i] - 8, size) for i, c in enumerate(row)]
            height = max(15.0, max(len(c) for c in cells) * lead + 6)
            self.ensure(height + 2, title or "明细（续）")
            if row is headers:
                self.page.draw_rect(
                    fitz.Rect(M, self.y, M + sum(widths), self.y + height),
                    color=None, fill=(0.92, 0.95, 0.98))
            x = M
            for i, lines in enumerate(cells):
                ty = self.y + 4 + size * 0.86
                for line in lines:
                    _txt(self.page, x + 4, ty, line, size, NAVY if row is headers else INK)
                    ty += lead
                x += widths[i]
            self.page.draw_line(
                fitz.Point(M, self.y + height),
                fitz.Point(M + sum(widths), self.y + height),
                color=LINE, width=0.4)
            self.y += height
        self.y += 8

    def top_view(self, bins: list[dict], slots: list[dict], title: str) -> None:
        self.new_page(title)
        for entry in bins:
            coords = entry.get("coords") or []
            if not coords:
                continue
            self.ensure(210, title)
            slot = entry.get("slot")
            code = slots[slot].get("code") if isinstance(slots, list) and slot < len(slots) else ""
            spec = (entry.get("container_dimensions_mm") or {})
            length = float(spec.get("internal_length_mm") or 5850)
            width = float(spec.get("internal_width_mm") or 2350)
            scale = min(700.0 / length, 170.0 / width)
            ox, oy = M + 18, self.y + 18
            self.page.draw_rect(
                fitz.Rect(ox, oy, ox + length * scale, oy + width * scale),
                color=GREY, width=0.7)
            palette = [(0.19, 0.40, 0.66), (0.76, 0.35, 0.14), (0.08, 0.52, 0.45),
                       (0.49, 0.31, 0.68), (0.70, 0.46, 0.05)]
            for c in coords:
                x = ox + float(c["x"]) * scale
                y = oy + float(c["y"]) * scale
                rect = fitz.Rect(x, y,
                                 x + float(c["length_mm"]) * scale,
                                 y + float(c["width_mm"]) * scale)
                color = palette[int(c.get("tier") or 0) % len(palette)]
                self.page.draw_rect(rect, color=color, fill=color, fill_opacity=0.35,
                                    width=0.5)
                if rect.width > 28 and rect.height > 9:
                    _txt(self.page, x + 2, y + 9, c["cargo_id"], 5.2, INK)
            self.y = oy + width * scale + 22
            _txt(self.page, ox, self.y,
                 f"柜位 {slot} · {code} · 实落位 {len(coords)} 件 · 箱头在左 / 柜门在右",
                 7.4, NAVY)
            self.y += 18

    # ------------------------------------------------------------ 三维实景页
    def capture_page(self, images: dict[str, str], slot: int | None,
                     per_bin: list[dict], slots: list[dict]) -> None:
        """「三维实景」页：浏览器当场渲染的那一柜。

        图片为空时**也印一页**并写明原因。少一页看起来像"这份报告本来就没有
        实景图"，而事实是"这次导出没截到"，两者对读报告的人是不同的信息。

        只有 ``images is None``（调用方根本没提这个需求）才不加页——那是老调用
        方的原格式，不能因为升级而让它们的报告无故多一页。
        """
        from app.services.loading.export_service import decode_capture

        decoded: dict[str, bytes] = {}
        broken = 0
        for key in ("iso", "top", "front", "side"):
            raw = images.get(key)
            if not raw:
                continue
            data = decode_capture(raw)
            if data is None:
                broken += 1
                continue
            decoded[key] = data

        code = ""
        if isinstance(slot, int) and isinstance(slots, list) and 0 <= slot < len(slots):
            code = str((slots[slot] or {}).get("code") or "")
        if not code:
            # 请求里只给了 `container_codes`（内置柜型）时 `container_slots` 是空的，
            # 这里不能就此印"—"：柜型是读数栏里读者第一眼要找的东西。
            codes = (self.result.get("request") or {}).get("container_codes") or []
            if isinstance(slot, int) and 0 <= slot < len(codes):
                code = str(codes[slot] or "")
        cabinet = f"柜 {slot}" if isinstance(slot, int) else "柜位未标注"
        self.new_page(f"三维实景 · {cabinet}" + (f"（{code}）" if code else ""))

        entry = next((b for b in per_bin if b.get("slot") == slot), {})
        if not decoded:
            self._capture_missing(broken, images, slot, code, entry, per_bin)
            return

        # 主图：等轴优先；没有等轴就用第一张能用的（报告不能因为少了某个视角就没图）。
        main_key = "iso" if "iso" in decoded else next(iter(decoded))
        main_box = fitz.Rect(M, 58, M + 480, 358)
        self._place_capture(decoded[main_key], main_box)
        _txt(self.page, M, 371,
             f"等轴视角 · 导出时页面上的相机（含用户当时的旋转与缩放）", 7.0, GREY)

        small_keys = [k for k in ("top", "front", "side") if k in decoded]
        if small_keys:
            label = {"top": "俯视", "front": "正视", "side": "侧视"}
            for i, key in enumerate(small_keys):
                box = fitz.Rect(M + i * 260, 384, M + i * 260 + 250, 540)
                self._place_capture(decoded[key], box)
                _txt(self.page, box.x0, 553, label.get(key, key), 7.0, GREY)

        self._capture_notes(slot, code, entry, per_bin, broken, len(decoded))

    def _place_capture(self, data: bytes, box: fitz.Rect) -> None:
        """按原图比例放进 box 并画细边框（不拉伸：变形会让货看起来歪）。"""
        rect = box
        try:
            pix = fitz.Pixmap(data)
            if pix.width and pix.height:
                ratio = min(box.width / pix.width, box.height / pix.height)
                w, h = pix.width * ratio, pix.height * ratio
                rect = fitz.Rect(box.x0 + (box.width - w) / 2, box.y0 + (box.height - h) / 2,
                                 box.x0 + (box.width + w) / 2, box.y0 + (box.height + h) / 2)
        except Exception:  # pragma: no cover - 尺寸读不出时退回铺满
            pass
        try:
            self.page.insert_image(rect, stream=data)
        except Exception:  # pragma: no cover - 单张坏图不阻断整页
            return
        self.page.draw_rect(rect, color=LINE, width=0.6)

    def _capture_notes(self, slot: int | None, code: str, entry: dict,
                       per_bin: list[dict], broken: int, used: int) -> None:
        """右侧读数与口径，不重复正文表格，只回答"这张图是什么"。"""
        x = M + 495
        width = W - M - x
        y = 66.0
        rows: list[tuple[str, str]] = [
            ("柜位", f"{slot}" if isinstance(slot, int) else "—"),
            ("柜型", code or "—"),
            ("本柜装入", f"{entry.get('placed', 0)} / {entry.get('count', 0)}"),
            ("本柜体积", f"{entry.get('volume_m3', 0)} m3"),
            ("可用视角", f"{used} / 4"),
        ]
        _txt(self.page, x, y, "本页读数", 9.0, NAVY)
        y += 14
        for key, value in rows:
            _txt(self.page, x, y, key, 7.2, GREY)
            _txt_r(self.page, W - M, y, str(value), 8.0, INK)
            y += 13
        y += 6
        for line in _wrap(
            "图片由浏览器 WebGL 在导出那一刻实时渲染，包含用户当时的相机角度、"
            "缩放与图层开关；它与后页的俯视图不同——那几张是后端按坐标矢量重绘的"
            "示意图，不是现场画面。", width, 7.0):
            _txt(self.page, x, y, line, 7.0, GREY)
            y += 10.5
        y += 10
        # 只有真的放了图才谈"这一页能回答什么"。缺图页上写这两句是自相矛盾：
        # 读者正看着一个空框，却被告诉"这一页能回答柜内怎么摆"。
        if used:
            for line in _wrap("这一页能回答：柜内实际怎么摆、有没有明显空洞、"
                              "上下层看起来是否真的坐实。", width, 7.0):
                _txt(self.page, x, y, line, 7.0, INK)
                y += 10.5
            for line in _wrap("这一页回答不了：能不能出运。顶载、绑扎、客户 HARD 规则"
                              "要看后面的例外页与结论，照片好看不等于合规。", width, 7.0):
                _txt(self.page, x, y, line, 7.0, INK)
                y += 10.5
        if len(per_bin) > 1 and isinstance(slot, int):
            y += 4
            for line in _wrap(
                f"本次结果共 {len(per_bin)} 个柜位，本页只含柜 {slot}。其余柜位请在页面上"
                f"切到该柜后再导出一次。", width, 7.0):
                _txt(self.page, x, y, line, 7.0, AMBER)
                y += 10.5
        if broken:
            y += 4
            for line in _wrap(f"{broken} 张图未能解码（格式或体积不合格），已跳过。",
                              width, 7.0):
                _txt(self.page, x, y, line, 7.0, RED)
                y += 10.5
        self.y = max(566.0, y)

    def _capture_missing(self, broken: int, images: dict[str, str], slot: int | None,
                         code: str, entry: dict, per_bin: list[dict]) -> None:
        """缺图页：保留实景页的骨架（占位框 + 读数栏），把"为什么没有"和
        "怎么补"写清楚。

        为什么不能只印几句话：上一版就是一页三段小字、下面四分之三空白，读起来
        像漏印了一页。骨架一致时，读者一眼就知道"这页本该放照片，但这次没有"，
        而且读数仍然在——柜位、件数、体积不依赖照片就能给出。
        """
        box = fitz.Rect(M, 58, M + 480, 358)
        self.page.draw_rect(box, color=GREY, width=0.8, dashes="[5 4] 0")
        title = "没有实景图"
        _txt(self.page, box.x0 + (box.width - _tw(title, 16)) / 2, box.y0 + 152,
             title, 16, RED)
        hint = "这一柜的画面没有取到"
        _txt(self.page, box.x0 + (box.width - _tw(hint, 8.4)) / 2, box.y0 + 174,
             hint, 8.4, GREY)
        # 正文从占位框下方开始，否则 section 会把标题画在框里。
        self.y = 372.0

        self.section("为什么没有")
        if broken:
            self.para(f"导出时送了 {broken} 张画面，全部未能解码（只接受 PNG/JPEG，"
                      f"单张不超过 10 MB）。报告照常生成，其余页的表格与结论不受影响。",
                      7.8, RED)
        elif images:
            self.para("导出时送的画面字段为空，浏览器端没有拿到可用的截图。", 7.8, RED)
        else:
            self.para("导出时未能从三维工作台取得画面。", 7.8, RED)
        self.section("如何补上")
        self.para("1. 在页面上切到要出图的那个柜位，确认三维工作台已经显示出柜内货物。", 7.6)
        self.para("2. 若画布是空白或提示 WebGL 不可用，先换用支持 WebGL 的浏览器"
                  "（无 GPU 的无头环境、远程桌面精简模式常拿不到渲染上下文）。", 7.6)
        self.para("3. 重新点「导出 PDF」；仍失败时报告会保留这一页说明，不会静默去掉。", 7.6)
        self.para("注意：本报告其余页里的柜内俯视图是后端按坐标矢量重绘的示意图，"
                  "不能当作实景照片使用。", 7.4, AMBER)

        self._capture_notes(slot, code, entry, per_bin, broken, 0)


def build_full_load_pdf(result: dict, file_name: str | None = None,
                        images: dict[str, str] | None = None,
                        slot: int | None = None,
                        report_name: str | None = None) -> bytes:
    """从求解结果生成 PDF；缺少分析字段时按同一事实源即时重算。

    ``images``：
      · ``None`` —— 调用方没要求实景页（老格式，页数不变）；
      · ``{}``   —— 要求了但一张也没截到，印一页缺图说明；
      · 非空     —— 印「三维实景」页，只放能解码的图。

    ``report_name``：用户自填的报告名，只印在摘要上方，**不覆盖**「箱单」一行
    ——那一行是数据出处（源工作簿），改名会让人以为换了一份箱单。
    """
    profile = ((result.get("rule_snapshot") or {}).get("profile") or {})
    arrangement = result.get("arrangement") or build_full_arrangement(result, [], profile)
    space = result.get("space") or analyze_container_space(result)
    final = result.get("result") or {}
    per_bin = final.get("per_bin") or []
    slots = (result.get("request") or {}).get("container_slots") or []
    doc = _Doc(result, file_name)
    doc.new_page("装箱总览与口径声明")
    if report_name:
        doc.para(f"报告名称：{report_name}")
    doc.section("结果摘要")
    doc.table(["项目", "数值", "项目", "数值"], [
        ["箱单", doc.filename, "结果编号", result.get("result_id") or "—"],
        ["客户档案", (result.get("profile") or {}).get("name") or "通用",
         "规则版本", (result.get("rule_snapshot") or {}).get("version") or "—"],
        ["柜型柜量", " + ".join(str(s.get("code") or s.get("container_code") or "?")
                             for s in (result.get("request") or {}).get("container_slots") or [])
         or " / ".join((result.get("request") or {}).get("container_codes") or []),
         "规则SHA256", ((result.get("rule_snapshot") or {}).get("sha256") or "通用")[:16]],
        ["装入 / 总件", f"{final.get('placed', 0)} / {final.get('total', 0)}",
         "装入体积", f"{final.get('occupy_m3', 0)} m3"],
        ["空间利用率", f"{(space.get('totals') or {}).get('volume_utilization')}",
         "剩余体积", f"{(space.get('totals') or {}).get('residual_volume_m3')} m3"],
        ["规则违规数", final.get("violations", 0),
         "绝对硬约束数", final.get("blocking_violations", 0)],
        ["同箱同名对数", (final.get("cohesion") or {}).get("same_bin_name_pairs", 0),
         "同名叠放对数", (final.get("cohesion") or {}).get("same_name_stack_pairs", 0)],
        ["例外预览", "开启" if (result.get("exception_preview") or {}).get("enabled") else "关闭",
         "可出运", "否（Shadow，证据缺口未消除）"],
    ], [110, 280, 110, 282])
    doc.section("口径声明")
    for note in result.get("notes") or []:
        doc.para(f"· {note}")
    doc.para("· 例外分为「客户规则/目标偏差」和「排版偏好偏差」两类；"
             "所有例外均按原规则识别，不因任何预览设置而消失。")
    doc.para("· 连续空余长方体来自最终落位的独立重算；候选可部分重叠，不得相加，"
             "也不保证任意指定货物能放入。")

    # 实景页紧跟在总览之后：读报告的人第一眼要看到"用户眼前的那一柜"，
    # 而不是先看三页表格再翻到最后一页才发现有照片。
    if images is not None:
        doc.capture_page(images, slot, per_bin, slots)

    doc.new_page("逐柜利用率与连续剩余空间")
    space_by_slot = {e.get("slot"): e for e in space.get("per_bin") or []}
    stack_by_slot = {e.get("slot"): e for e in arrangement.get("per_bin") or []}
    summary_rows: list[list[Any]] = []
    for b in per_bin:
        slot = b.get("slot")
        s_entry = space_by_slot.get(slot) or {}
        a_entry = stack_by_slot.get(slot) or {}
        biggest = max((box.get("volume_m3") or 0)
                      for box in s_entry.get("continuous_empty_boxes") or []) if s_entry.get("continuous_empty_boxes") else 0
        code = "—"
        if isinstance(slot, int) and slot < len(slots) and isinstance(slots[slot], dict):
            code = slots[slot].get("code") or "—"
        summary_rows.append([
            slot, code,
            f"{b.get('placed', 0)} / {b.get('count', 0)}",
            b.get("volume_m3", 0),
            (s_entry.get("metrics") or {}).get("volume_utilization", "—"),
            (s_entry.get("metrics") or {}).get("residual_volume_m3", "—"),
            round(float(biggest), 4),
            a_entry.get("stack_count", "—"),
        ])
    doc.table(["柜位", "柜型", "装入/本柜", "体积m3", "利用率", "剩余m3",
               "最大连续空余(m3)", "同垛数"], summary_rows,
              [42, 60, 76, 68, 72, 72, 110, 62], "柜位汇总")
    boxes: list[dict] = []
    for e in space.get("per_bin") or []:
        for box in e.get("continuous_empty_boxes") or []:
            boxes.append({"slot": e.get("slot"), **box})
    boxes.sort(key=lambda b: float(b.get("volume_m3") or 0), reverse=True)
    doc.table(["柜位", "空腔ID", "起点 X/Y/Z (mm)", "长×宽×高 (mm)", "体积m3"], [
        [b.get("slot"), b.get("envelope_id"),
         f"{b.get('x_mm', 0):.0f} / {b.get('y_mm', 0):.0f} / {b.get('z_mm', 0):.0f}",
         f"{b.get('length_mm', 0):.0f}×{b.get('width_mm', 0):.0f}×{b.get('height_mm', 0):.0f}",
         round(float(b.get("volume_m3") or 0), 4)]
        for b in boxes[:18]
    ], [50, 80, 190, 240, 100], "最大连续空余长方体（按体积降序，前 18 个）")

    doc.new_page("逐件搭配明细")
    doc.table(["柜位", "件号", "品名", "垛ID", "层/位", "坐标 X/Y/Z", "承托件",
               "同名同柜", "例外"], [
        [i.get("slot"), i.get("cargo_id"), i.get("cargo_name"),
         i.get("stack_id"),
         f"{i.get('stack_layers')}/{i.get('position_in_stack')}",
         f"{i.get('x', 0):.0f}/{i.get('y', 0):.0f}/{i.get('z', 0):.0f}",
         ", ".join(i.get("support_below") or []) or "地面",
         i.get("same_name_in_bin"),
         ", ".join(i.get("exception_codes") or []) or "—"]
        for i in arrangement.get("items") or []
    ], [36, 76, 128, 96, 42, 118, 104, 52, 198], size=6.6)

    rule_exc = [e for e in (arrangement.get("exceptions") or [])
                if e.get("severity") == "customer_rule"]
    pref_exc = [e for e in (arrangement.get("exceptions") or [])
                if e.get("severity") != "customer_rule"]
    doc.new_page("例外与未装货物几何试放")
    doc.table(["代码", "件号", "柜位", "类别", "说明"], [
        [e.get("code"), e.get("cargo_id"), e.get("slot"), e.get("severity"),
         e.get("message")]
        for e in rule_exc[:60]
    ], [176, 80, 42, 82, 462], "违反客户规则但已落位的货物", size=6.8)
    if not rule_exc:
        doc.para("本次未检出「违反客户规则但已落位」的货物。", 7.4, GREEN)
    doc.table(["代码", "件号", "柜位", "类别", "说明"], [
        [e.get("code"), e.get("cargo_id"), e.get("slot"), e.get("severity"),
         e.get("message")]
        for e in pref_exc[:70]
    ], [176, 80, 42, 82, 462], "排版偏好偏差（同色同柜 / 同名同箱同名叠放）", size=6.8)
    fit_rows: list[list[Any]] = []
    for e in space.get("per_bin") or []:
        for f in e.get("unplaced_geometric_fit") or []:
            best = f.get("best") or {}
            fit_rows.append([
                e.get("slot"), f.get("cargo_id"),
                best.get("envelope_id", "—"),
                f"{best.get('x_mm', 0):.0f}/{best.get('y_mm', 0):.0f}/{best.get('z_mm', 0):.0f}",
                f"{best.get('length_mm', 0):.0f}×{best.get('width_mm', 0):.0f}×{best.get('height_mm', 0):.0f}",
                f.get("matched_envelope_count", 0),
                "GEOMETRIC_TRIAL_ONLY",
            ])
    doc.table(["柜位", "件号", "空腔ID", "试放起点 X/Y/Z", "尺寸 mm", "候选数", "性质"],
              fit_rows, [42, 90, 72, 170, 180, 60, 228],
              "未装货物的连续空腔几何试放（不是 Solver 落位，不是承压结论）", size=6.8)
    if not fit_rows:
        doc.para("本次没有未装货物，或没有可用于试放的连续空腔。", 7.4, GREEN)

    doc.top_view(per_bin, slots, "柜内俯视图（Solver 实落位）")
    doc.footer()
    try:
        doc.doc.subset_fonts()  # 全量 simhei 约 9 MB，子集化后通常 <300 KB
    except (RuntimeError, ValueError):  # pragma: no cover - 字体不支持子集时保持原样
        pass
    payload = doc.doc.tobytes(garbage=3, deflate=True)
    doc.doc.close()
    return payload
