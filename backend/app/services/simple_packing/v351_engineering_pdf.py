"""V3.5.1 Gate 6 — professional engineering report PDFs (client / internal).

Both reports are rendered from ONE frozen Plan snapshot.  No solve is invoked
here; 3D drawings are deterministic code-drawn SVG -> PNG from frozen coords.
Chinese glyphs come from simhei/msyh and are subset before delivery.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Any

import fitz

from app.services.loading import weight_semantics as wsem
from app.services.loading.container_specs import get_profile
from app.services.loading.diagrams import render_view
from app.services.loading.export_service import decode_capture
from app.services.loading.solver import Placement

W, H = 842.0, 595.0  # A4 landscape
M = 28.0
NAVY = (0.08, 0.16, 0.29)
INK = (0.13, 0.16, 0.20)
GREY = (0.43, 0.46, 0.51)
RED = (0.72, 0.18, 0.16)
AMBER = (0.74, 0.45, 0.05)
GREEN = (0.07, 0.48, 0.30)
LINE = (0.84, 0.87, 0.90)


def _font() -> str:
    from app.services.fonts import find_cjk_font
    found = find_cjk_font()
    if found:
        return found
    raise RuntimeError(
        "未找到中文字体；请设置环境变量 SPF_CJK_FONT 指向字体文件，"
        "或安装任一中文字体（simhei / msyh / Noto Sans CJK / WenQuanYi）"
    )


def _cw(ch: str) -> float:
    return 1.0 if ord(ch) > 0x2E7F else 0.52


def _tw(text: str, size: float) -> float:
    return sum(size * _cw(ch) for ch in str(text))


_COVER: dict[str, bool] = {}
_SUB_FONT: str | None = None


def _sub_font() -> str | None:
    """备用字体：只有它补得上 SimHei 没有的字形。"""
    global _SUB_FONT
    if _SUB_FONT is None:
        from pathlib import Path
        from app.services.fonts import cjk_font_candidates, find_cjk_font
        primary = find_cjk_font()
        _SUB_FONT = next(
            (p for p in cjk_font_candidates() if p != primary and Path(p).exists()), ""
        )
    return _SUB_FONT or None


def _covered(ch: str) -> bool:
    """SimHei 有没有这个字形。

    SimHei 缺「³ / ²」这类上标数字（``has_glyph`` 返回 0），直接用它会**印成方框**：
    文本还能复制，画面上却是 ``体积(m□)``。字形缺失时不能只靠"看着像不像"发现，
    所以按字符查一次、缓存起来。
    """
    ok = _COVER.get(ch)
    if ok is None:
        ok = True  # 查不到字体时按能用处理，避免整段文字因异常画不出来
        try:
            ok = bool(fitz.Font(fontfile=_font()).has_glyph(ord(ch)))
        except Exception:
            ok = True
        _COVER[ch] = ok
    return ok


def _txt(page, x, y, text, size=7.4, color=INK):
    """写字。缺字形的字符逐段换备用字体，其余仍用 SimHei。

    只有 m³ 里那个上标 3 会走到备用字体，所以整行看起来仍是同一套字；
    代价是这一行要按段插三次而不是一次，宽度用同一个 ``_tw`` 估算，
    与 ``_right`` / ``_wrap`` 的口径保持一致。
    """
    s = str(text)
    if not any(not _covered(ch) for ch in s):
        page.insert_text((x, y), s, fontsize=size, fontname="v351", color=color)
        return
    if not _sub_font():
        page.insert_text((x, y), s, fontsize=size, fontname="v351", color=color)
        return
    runs: list[list] = []
    for ch in s:
        ok = _covered(ch)
        if runs and runs[-1][0] == ok:
            runs[-1][1] += ch
        else:
            runs.append([ok, ch])
    cx = x
    for ok, part in runs:
        page.insert_text((cx, y), part, fontsize=size,
                         fontname="v351" if ok else "v351u", color=color)
        cx += _tw(part, size)


def _right(page, right, y, text, size=7.4, color=INK):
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


TEMPLATE_VERSION = "VIS1-2026.12.15"


def freeze_snapshot(plan_snapshot: dict[str, Any], validation: dict[str, Any] | None = None,
                    *, plan_id: str = "", rule_version: str = "",
                    container_version: str = "container_specs.py:_PROFILES",
                    plan_hash: str | None = None,
                    plan_revision: int = 0,
                    scene_capture: dict[str, Any] | None = None,
                    template_version: str | None = None) -> dict[str, Any]:
    """Freeze every value used by the two reports; both consume the SAME dict.

    `plan_hash` must be the authoritative plan identity when the source plan
    provides one.  The report additionally records a digest of the frozen
    reporting payload so export consistency can be checked without pretending
    that a report-generation timestamp is part of the plan identity.

    VIS-1 additions (append-only keys): ``plan_revision``, ``template_version``
    and ``scene_capture`` (source/verification marker bound to ``plan_hash``).
    """
    frozen = {
        "plan_id": plan_id,
        "plan_snapshot": plan_snapshot,
        "validation": validation or {},
        "rule_version": rule_version,
        "container_version": container_version,
        "plan_revision": int(plan_revision or 0),
        "template_version": str(template_version or TEMPLATE_VERSION),
        "scene_capture": scene_capture or {
            "source": "NONE", "source_verified": False, "marker": "NO_SCENES",
            "plan_hash": str(plan_hash or ""),
        },
        "frozen_at": datetime.now().isoformat(timespec="seconds"),
    }
    frozen["plan_hash"] = str(plan_hash or hashlib.sha256(json.dumps(
        frozen, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest())
    frozen["frozen_payload_digest"] = hashlib.sha256(json.dumps(
        frozen, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()
    return frozen


def report_status(frozen: dict[str, Any]) -> str:
    """Derive the drawing badge status from the frozen Validator result.

    Never hard-codes CONDITIONAL: missing validation is NOT_ENOUGH_DATA; any
    hard/customer violation is INFEASIBLE; evidence gaps or missing delivery
    eligibility stay CONDITIONAL; only a clean fully-evidenced result is FEASIBLE.
    """
    val = frozen.get("validation")
    if not isinstance(val, dict) or not val:
        return "NOT_ENOUGH_DATA"
    if (val.get("hard_error_codes") or []) or (val.get("customer_error_codes") or []):
        return "INFEASIBLE"
    if not (val.get("support_evidence_verified") and val.get("top_load_evidence_verified")):
        return "CONDITIONAL"
    if val.get("delivery_eligible") is not True:
        return "CONDITIONAL"
    return "FEASIBLE"


def _profile_for_bin(b: dict[str, Any]) -> tuple[Any | None, str]:
    """Resolve the real container profile from ``b['code']`` (no 20GP fallback)."""
    code = str(b.get("code") or "").strip()
    if not code:
        return None, "未提供"
    try:
        return get_profile(code), code
    except Exception:
        return None, code


def unplaced_items(frozen: dict[str, Any]) -> list[dict[str, Any]]:
    """Unified unplaced list: placed-set complement, deduplicated, A–I annotated.

    ``per_bin[].unplaced`` repeats the same unplaced cargo in every bin, so it
    must never be summed.  The canonical set is ``cargo_packages - placed_ids``
    (plus any unplaced id present only in legacy bins/unplaceable for old
    snapshots).  Original ``reason``/``message`` are preserved verbatim; the
    A–I classification comes from ``unplaced_reasons.annotate``.
    """
    from app.services.simple_packing import unplaced_reasons as ur

    snap = frozen.get("plan_snapshot") or {}
    bins = _per_bin(frozen)
    master: dict[str, str] = {}
    order: list[str] = []
    for row in (snap.get("cargo_packages") or []):
        if not isinstance(row, dict):
            continue
        cid = str(row.get("cargo_id") or row.get("package_id") or "").strip()
        if not cid:
            continue
        name = str(row.get("cargo_name") or row.get("description") or row.get("name") or "").strip()
        master[cid] = name
        if cid not in order:
            order.append(cid)
    placed = {str(c.get("cargo_id") or "") for b in bins for c in (b.get("coords") or [])}
    reasons: dict[str, dict[str, Any]] = {}

    def put(cid: Any, reason: Any = None, message: Any = None,
            code: Any = None) -> None:
        cid = str(cid or "").strip()
        if not cid:
            return
        cur = reasons.get(cid)
        if cur is None or (cur.get("reason") is None and reason is not None):
            # F-02: carry the stable machine code through to the unified
            # classifier; legacy entries without a code still work.
            reasons[cid] = {"reason": reason, "message": message, "code": code}

    for src in (snap.get("unplaceable"), snap.get("unplaced")):
        if isinstance(src, list):
            for u in src:
                if isinstance(u, dict):
                    put(u.get("cargo_id") or u.get("package_id"),
                        u.get("reason"), u.get("message") or u.get("detail"),
                        u.get("code"))
                elif isinstance(u, str):
                    put(u)
        elif isinstance(src, dict):
            for cid, val in src.items():
                if isinstance(val, dict):
                    put(cid, val.get("reason"), val.get("message"), val.get("code"))
                else:
                    put(cid, val)
    for b in bins:
        for u in (b.get("unplaced") or []):
            if isinstance(u, dict):
                put(u.get("cargo_id") or u.get("package_id"), u.get("reason"),
                    u.get("message"), u.get("code"))
            elif isinstance(u, str):
                put(u)

    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for cid in order:
        if cid in placed or cid in seen:
            continue
        seen.add(cid)
        raw = reasons.get(cid) or {"reason": None, "message": None, "code": None}
        entry = {"cargo_id": cid,
                 "cargo_name": master.get(cid, ""),
                 "code": raw.get("code"),
                 "reason": raw.get("reason"),
                 "message": raw.get("message")}
        out.append(ur.annotate(entry))
    for cid, raw in reasons.items():
        if cid in placed or cid in seen:
            continue
        seen.add(cid)
        entry = {"cargo_id": cid, "cargo_name": master.get(cid, ""),
                 "code": raw.get("code"),
                 "reason": raw.get("reason"), "message": raw.get("message")}
        out.append(ur.annotate(entry))
    return out


def weight_stats(coords: list[dict[str, Any]]) -> dict[str, Any]:
    """Only verified gross weights count as formal G.W.

    Net/planning/unlabelled masses are summed separately and never relabelled,
    converted or used to derive formal residual payload.  A missing mass is a
    data gap, not zero.
    """
    verified_kg = 0.0
    verified_n = 0
    other_kg = 0.0
    other_n = 0
    missing_n = 0
    other_bases: dict[str, int] = {}
    for c in coords:
        basis = wsem.normalise_basis(c.get("mass_basis") or c.get("weight_semantics"))
        raw = c.get("mass_kg")
        try:
            mass = float(raw) if raw is not None and raw != "" else None
        except (TypeError, ValueError):
            mass = None
        if mass is None:
            missing_n += 1
            continue
        if wsem.is_verified_gross(basis):
            verified_kg += mass
            verified_n += 1
        else:
            other_kg += mass
            other_n += 1
            other_bases[basis] = other_bases.get(basis, 0) + 1
    total = len(coords)
    complete = total > 0 and missing_n == 0 and other_n == 0
    formal_kg = round(verified_kg, 1) if complete else None
    unverified_n = other_n + missing_n
    return {
        "total": total, "complete": complete,
        "verified_kg": round(verified_kg, 1), "verified_n": verified_n,
        "other_kg": round(other_kg, 1), "other_n": other_n, "missing_n": missing_n,
        "unverified_n": unverified_n, "other_bases": other_bases,
        "formal_kg": formal_kg,
    }


def formal_gross_text(ws: dict[str, Any]) -> str:
    if ws["total"] == 0:
        return "—"
    if ws["complete"]:
        return f"{ws['verified_kg']:.1f} kg（{ws['verified_n']} 件已核实 G.W.）"
    if ws["verified_n"] == 0:
        extra = f"；规划/未核实 {ws['other_kg']:.1f} kg（{ws['other_n']} 件）" if ws["other_n"] else ""
        missing = f"；缺失 {ws['missing_n']} 件" if ws["missing_n"] else ""
        return f"无法确定（已核实 G.W. 0 件{extra}{missing}）"
    extra = f"；规划/未核实 {ws['other_kg']:.1f} kg（{ws['other_n']} 件）" if ws["other_n"] else ""
    missing = f"；缺失 {ws['missing_n']} 件" if ws["missing_n"] else ""
    return f"无法确定（已核实 {ws['verified_kg']:.1f} kg / {ws['verified_n']} 件{extra}{missing}）"


def _weight_cell(c: dict[str, Any]) -> str:
    basis = wsem.normalise_basis(c.get("mass_basis") or c.get("weight_semantics"))
    raw = c.get("mass_kg")
    try:
        mass = float(raw) if raw is not None and raw != "" else None
    except (TypeError, ValueError):
        mass = None
    if mass is None:
        return "重量缺失"
    if wsem.is_verified_gross(basis):
        return f"G.W. {mass:.1f} kg"
    return f"规划质量 {mass:.1f} kg（{basis}，未核实毛重）"


def container_summary(bins: list[dict[str, Any]]) -> str:
    counts: dict[str, int] = {}
    for b in bins:
        code = str(b.get("code") or "").strip() or "柜型未提供"
        counts[code] = counts.get(code, 0) + 1
    if not counts:
        return "—"
    return " + ".join(f"{n} × {code}" for code, n in counts.items())


def _per_bin(frozen: dict[str, Any]) -> list[dict[str, Any]]:
    snap = frozen.get("plan_snapshot") or {}
    bins = snap.get("per_bin") or (snap.get("result") or {}).get("per_bin") or []
    return [b for b in bins if isinstance(b, dict)]


def _cargo_names(frozen: dict[str, Any]) -> dict[str, str]:
    """``cargo_id → 货名``，取自同一份冻结快照的货物清单。

    与物理实验室报告（``manual_3d_pdf``）完全同源：只读 ``cargo_packages``
    里箱单原件的 ``cargo_name`` / ``description``。``coords`` 本身不带名称，
    因此不在报告里另造字段、不改 Canonical Plan 的坐标结构；缺名称的包保持
    "—"，绝不虚构。这样报告里的货名与实验室里看到的是同一串文字。
    """
    snap = frozen.get("plan_snapshot") or {}
    names: dict[str, str] = {}
    for row in (snap.get("cargo_packages") or []):
        if not isinstance(row, dict):
            continue
        cid = str(row.get("cargo_id") or row.get("package_id") or "").strip()
        if not cid:
            continue
        name = str(row.get("cargo_name") or row.get("description")
                   or row.get("name") or "").strip()
        if name:
            names[cid] = name
    return names


def _name_of(names: dict[str, str], cargo_id: Any, limit: int = 30) -> str:
    """报告单元格里的货名：压平换行、温和截断，缺名返回占位符。"""
    raw = " ".join(str(names.get(str(cargo_id) or "") or "").split())
    if not raw:
        return "—"
    return raw[:limit] + ("..." if len(raw) > limit else "")


def _placements(b: dict[str, Any]) -> list[Placement]:
    """Rebuild report Placements from frozen coords, preserving weight semantics.

    A coord carries ``mass_basis`` (the ``weight_semantics`` class) alongside
    ``mass_kg`` (the planning mass).  Hard-coding ``mass_basis="gross"`` here
    used to relabel a net-only or unlabelled weight as a verified gross weight in
    every engineering drawing — a cargo could show "毛重" in the report while the
    source packing list only declared N.W.  We now read the stored basis and only
    fill ``gross_weight_kg`` when that basis is actually a verified gross class;
    the planning mass is always kept so balance/CG still see the real magnitude.
    """
    out = []
    for c in b.get("coords") or []:
        basis = wsem.normalise_basis(
            c.get("mass_basis") or c.get("weight_semantics")
        )
        mass = c.get("mass_kg")
        try:
            mass = float(mass) if mass is not None else None
        except (TypeError, ValueError):
            mass = None
        gross = mass if (mass is not None and wsem.is_verified_gross(basis)) else None
        out.append(Placement(
            cargo_id=str(c.get("cargo_id") or ""),
            x=float(c.get("x") or 0), y=float(c.get("y") or 0), z=float(c.get("z") or 0),
            length_mm=float(c.get("length_mm") or 0), width_mm=float(c.get("width_mm") or 0),
            height_mm=float(c.get("height_mm") or 0),
            rotated=bool(c.get("rotated")), tier=int(c.get("tier") or 0),
            mass_basis=basis, gross_weight_kg=gross,
            planning_mass_kg=mass,
            support_below=list(c.get("support_below") or []),
            warnings=list(c.get("warnings") or []),
        ))
    return out


def _view_png(view: str, b: dict[str, Any], frozen: dict[str, Any],
              unplaced: list[dict[str, Any]] | None = None) -> bytes | None:
    """Deterministic engineering drawing for one bin; None when profile unknown.

    Status comes from ``report_status(frozen)`` (same source as section 7), never
    a hard-coded CONDITIONAL.  Container profile comes from ``b['code']`` via
    ``get_profile``; a missing/unknown code returns None so the caller prints
    "未提供" instead of drawing the cargo inside a fabricated 20GP box.
    """
    profile, _code = _profile_for_bin(b)
    if profile is None:
        return None
    svg = render_view(
        view, _placements(b), profile,
        status=report_status(frozen),
        unplaced=[{"cargo_id": u.get("cargo_id"), "reason": u.get("reason")}
                  for u in (unplaced or [])],
        show_cg=False, draft=False,
    )
    doc = fitz.open(stream=svg.encode("utf-8"), filetype="svg")
    pix = doc[0].get_pixmap(matrix=fitz.Matrix(1.6, 1.6), alpha=False)
    data = pix.tobytes("png")
    doc.close()
    return data


VIEW_LABELS = {"iso": "等轴视角", "top": "俯视", "front": "正视", "side": "侧视", "end": "端视",
               "isometric": "等轴测视图"}


def decode_scene(entry: Any) -> dict[str, bytes]:
    """把 `{view: dataURL}` 解成 `{view: 图片字节}`；坏图跳过，不抛异常。

    与满载寻优、实验室共用同一个解码器（`export_service.decode_capture`）：
    只认 PNG/JPEG 魔数、单张 10 MB 上限。一张图坏了不该让整份报告失败——
    实景页可以少一张，表格、坐标与结论必须照常出。
    """
    out: dict[str, bytes] = {}
    if not isinstance(entry, dict):
        return out
    for view, data in entry.items():
        if view not in VIEW_LABELS or not isinstance(data, str):
            continue
        raw = decode_capture(data)
        if raw:
            out[view] = raw
    return out


def scenes_for_bins(scenes: Any, bins: list[dict[str, Any]]) -> list[dict[str, bytes]]:
    """按柜位取画面。JSON 的键永远是字符串，所以要同时试 `0` 与 `"0"`。

    只按**数组下标**对齐，不按 `bin.slot` 猜：冻结快照里 `per_bin` 的顺序就是
    报告里"柜 1 / 柜 2 / 柜 3"的顺序，两者必须是同一套编号。
    """
    if not isinstance(scenes, dict):
        return [{} for _ in bins]
    out: list[dict[str, bytes]] = []
    for i, b in enumerate(bins):
        entry = scenes.get(str(b.get("slot", i)))
        if entry is None:
            entry = scenes.get(str(i))
        if entry is None:
            entry = scenes.get(i)  # 直接调用（非 JSON）时可能真的是 int 键
        out.append(decode_scene(entry))
    return out


class _Doc:

    def __init__(self, frozen: dict[str, Any], version: str,
                 report_name: str | None = None, report_meta: dict[str, Any] | None = None):
        self.frozen = frozen
        self.version = version
        self.report_name = report_name
        self.meta = report_meta or {}
        self.doc = fitz.open()
        self.font = _font()
        self.page = None
        self.y = 0.0

    def new_page(self, title: str):
        self.page = self.doc.new_page(width=W, height=H)
        self.page.insert_font(fontname="v351", fontfile=self.font)
        # 备用字体只为补 SimHei 缺的字形（上标 ³ 等）。注册失败就整份报告
        # 退回单字体——不能因为一个补字字体注册不上就让导出失败。
        sub = _sub_font()
        if sub and sub != self.font:
            try:
                self.page.insert_font(fontname="v351u", fontfile=sub)
            except Exception:
                global _SUB_FONT
                _SUB_FONT = ""
        self.page.draw_rect(fitz.Rect(0, 0, W, 42), color=None, fill=NAVY)
        label = "客户展示版" if self.version == "client" else "内部工程版"
        _txt(self.page, M, 17, f"专业装柜工程报告 · {label}", 7.2, (0.76, 0.83, 0.91))
        _txt(self.page, M, 34, title, 11.2, (1, 1, 1))
        _right(self.page, W - M, 34, self.frozen.get("plan_id", ""), 7.6, (0.76, 0.83, 0.91))
        if self.meta.get("preview"):
            # 未确认方案只允许出预览；每一页都写清楚，不能靠封面一句话免除误读。
            self.page.draw_rect(fitz.Rect(0, 42, W, 56), color=None, fill=AMBER)
            _txt(self.page, M, 52, "PREVIEW · 预览 · 非已确认正式方案，不得作为出运或交付凭据",
                 8.0, (0.18, 0.14, 0.08))
        self.y = 68.0 if self.meta.get("preview") else 56.0

    def ensure(self, need: float, title: str):
        if self.page is None or self.y + need > H - 38:
            self.new_page(title)

    def section(self, title: str):
        self.ensure(24, title)
        _txt(self.page, M, self.y, title, 9.2, NAVY)
        self.y += 13

    def scene_page(self, index: int, b: dict[str, Any], scene: dict[str, bytes]) -> None:
        """一整页三维实景：1 张大图 + 最多 3 张小图 + 右侧读数。

        图是浏览器在导出那一刻渲染的画面（含当时的相机、缩放与图层）。它与
        上一节「按冻结坐标确定性绘制」的效果图**不是同一件东西**：那张可复现、
        可核对尺寸，这张只是现场画面。页面上必须写清这个区别，否则读者会拿一张
        照片去核对毫米级尺寸。
        """
        code = str(b.get("code") or "")
        self.new_page(f"三维实景 · 柜{index + 1}" + (f"（{code}）" if code else ""))
        coords = b.get("coords") or []
        ws = weight_stats(coords)
        vol = sum(float(c.get("length_mm") or 0) * float(c.get("width_mm") or 0)
                  * float(c.get("height_mm") or 0) for c in coords) / 1e9
        sc = self.frozen.get("scene_capture") or {}
        marker = str(sc.get("marker") or "UNVERIFIED_SOURCE")
        _txt(self.page, M, self.y, f"图片来源：客户端上传截图 · {marker}（未能证明与正式 Plan 快照一一对应，仅供实景参考）",
             6.4, AMBER)
        self.y += 11

        left = 520.0
        main = scene.get("iso") or scene.get("isometric") or next(iter(scene.values()))
        top = self.y
        main_h = left / 1.6
        self.page.insert_image(fitz.Rect(M, top, M + left, top + main_h), stream=main)
        _txt(self.page, M, top + main_h + 10,
             "等轴视角 · 浏览器 WebGL 导出时实时渲染（含当时的相机角度、缩放与图层开关）",
             6.6, GREY)

        # 其余视角排一行；缺哪个就少哪个，不拿占位图凑数。
        smalls = [(v, scene[v]) for v in ("top", "front", "side") if v in scene]
        if smalls:
            w = (left - 8 * (len(smalls) - 1)) / len(smalls)
            h = w / 1.6
            sy = top + main_h + 24
            sx = M
            for view, png in smalls:
                self.page.insert_image(fitz.Rect(sx, sy, sx + w, sy + h), stream=png)
                _txt(self.page, sx, sy + h + 8, VIEW_LABELS[view], 6.4, GREY)
                sx += w + 8

        x = M + left + 12
        width = W - M - x
        y = top
        for key, value in (
            ("柜型", code or "未提供"),
            ("已装 / 未装", f"{len(coords)} / {len(unplaced_items(self.frozen))} 件"),
            ("已核实 G.W.", formal_gross_text(ws)),
            ("货物体积", f"{vol:.3f} m³"),
        ):
            _txt(self.page, x, y, key, 6.8, GREY)
            _txt(self.page, x, y + 10, value, 8.6, INK)
            y += 30
        for line in _wrap("这一页是现场画面，用来快速判断有没有明显悬空、空洞或遮挡；"
                          "它回答不了能不能出运——顶载、绑扎与客户规则要看后面的验证页。",
                          width, 6.8):
            _txt(self.page, x, y, line, 6.8, INK)
            y += 9.6
        y += 5
        for line in _wrap("与上一节的区别：上一节的效果图由冻结坐标确定性绘制，可复现、"
                          "可核对尺寸；这一节只是当时的画面，不参与任何计算。",
                          width, 6.8):
            _txt(self.page, x, y, line, 6.8, GREY)
            y += 9.6
        # 整页已经画满：把游标推到页底，下一节自然换页。
        self.y = H - 60

    def para(self, text: str, size=7.2, color=INK):
        for line in _wrap(text, W - 2 * M, size):
            self.ensure(size * 1.5, "说明（续）")
            _txt(self.page, M, self.y, line, size, color)
            self.y += size * 1.45

    def table(self, headers: list[str], rows: list[list[Any]], widths: list[float], title=""):
        if title:
            self.section(title)
        rh = 13.0
        self.ensure(rh * 2, title or "明细（续）")
        x0 = M
        self.page.draw_rect(fitz.Rect(x0, self.y - 9, x0 + sum(widths), self.y + rh - 9),
                            color=None, fill=(0.92, 0.95, 0.98))
        x = x0
        for head, w in zip(headers, widths):
            _txt(self.page, x + 2, self.y + 1, head, 6.8, NAVY)
            x += w
        self.y += rh
        for row in rows:
            if self.y + rh > H - 38:
                self.new_page((title or "明细") + "（续）")
                x = M
                for head, w in zip(headers, widths):
                    _txt(self.page, x + 2, self.y + 1, head, 6.8, NAVY)
                    x += w
                self.y += rh
            x = x0
            for cell, w in zip(row, widths):
                text = _wrap(str(cell), w - 4, 6.5)[0]
                _txt(self.page, x + 2, self.y + 1, text, 6.5, INK)
                x += w
            self.page.draw_line(fitz.Point(x0, self.y + 4), fitz.Point(x0 + sum(widths), self.y + 4),
                                color=LINE, width=0.4)
            self.y += rh

    def footer(self):
        meta = self.meta or {}
        rid = str(meta.get("report_id") or "")
        rv = meta.get("report_version")
        rv_txt = f"v{rv}" if isinstance(rv, int) else "v—"
        ts = str(meta.get("export_timestamp") or self.frozen.get("frozen_at") or "")[:19].replace("T", " ")
        for page in self.doc:
            page.draw_line(fitz.Point(M, H - 30), fitz.Point(W - M, H - 30), color=LINE, width=0.5)
            _txt(page, M, H - 17,
                 "几何/支撑验证 ≠ 承压验证 ≠ 客户规则合规 ≠ 出运资格；未验证状态一律保留",
                 6.0, GREY)
            _right(page, W - M, H - 17,
                   f"Report {rid[:8] or '—'} · {rv_txt} · {ts or '—'} · "
                   f"Plan Hash {self.frozen.get('plan_hash','')[:16]} · 第 {page.number + 1}/{len(self.doc)} 页",
                   5.6, GREY)

    def finish(self) -> bytes:
        self.footer()
        # PyMuPDF exposes subset_fonts on Document, not on Page.
        self.doc.subset_fonts()
        data = self.doc.tobytes(garbage=4, deflate=True)
        self.doc.close()
        return data


def _stats(bins: list[dict[str, Any]]) -> dict[str, float]:
    coords = [c for b in bins for c in (b.get("coords") or [])]
    mass = sum(float(c.get("mass_kg") or 0) for c in coords)
    volume = sum(float(c.get("length_mm") or 0) * float(c.get("width_mm") or 0)
                 * float(c.get("height_mm") or 0) / 1e9 for c in coords)
    return {"placed": len(coords), "mass_kg": mass, "volume_m3": volume, "unplaced": 0}


def _safety_flags(frozen: dict[str, Any]) -> list[tuple[str, bool, str]]:
    snap = frozen.get("plan_snapshot") or {}
    val = frozen.get("validation") or {}
    hard = list(val.get("hard_error_codes") or [])
    cust = list(val.get("customer_error_codes") or [])
    approved = set(val.get("approved_exception_rule_ids") or [])
    return [
        ("几何验证通过", not hard, "无 hard 违规" if not hard else ",".join(hard)),
        ("支撑验证通过", bool(val.get("support_evidence_verified")), "证据来自独立 Validator"),
        ("承压/顶载验证通过", bool(val.get("top_load_evidence_verified")),
         "当前证据缺口，未认定合格" if not val.get("top_load_evidence_verified") else "已验证"),
        ("客户规则严格符合", not cust, "无 customer 违规" if not cust else ",".join(cust)),
        ("例外已授权", not cust or all(c in approved for c in cust), "逐件绑定审批状态"),
        ("人工已确认", bool(snap.get("confirmed_by")), str(snap.get("confirmed_by") or "未确认")),
        ("出运资格已满足", bool(val.get("delivery_eligible")), "VALIDATED 不等于出运资格"),
    ]


def _emit_scenes(d: _Doc, bins: list[dict[str, Any]], scenes: Any) -> None:
    """三维实景子节：有图的柜位一页一张，没图的柜位明写"为什么没有"。

    这一节**总是出现**在第二部分里（哪怕一张图也没有），章节编号固定；
    图片一律按客户端上传标记 UNVERIFIED_SOURCE（除非冻结元信息证明来源）。
    """
    pictures = scenes_for_bins(scenes, bins)
    if not any(pictures):
        d.para("本次导出没有取到任何实景画面：导出时浏览器没有交出可用截图"
               "（无 GPU、WebGL 上下文丢失，或导出前没有打开对应柜位都会这样）。"
               "工程正投影视图由冻结坐标确定性绘制，落位仍可核对。", 7.2, AMBER)
        return
    for i, (b, sc) in enumerate(zip(bins, pictures)):
        if not sc:
            d.para(f"柜{i+1}：本次没有实景图（导出时未打开该柜位；工程正投影视图按冻结坐标绘制）。",
                   7.0, GREY)
            continue
        d.scene_page(i, b, sc)


def _render_view_grid(d: _Doc, frozen: dict[str, Any], bins: list[dict[str, Any]],
                      ups: list[dict[str, Any]], views: tuple[str, ...],
                      box_w: float = 370.0, box_h: float = 228.0) -> None:
    """2×2工程视图网格（每柜四视图：俯视/侧视/端视/等轴测）。"""
    cols = 2
    gap_x, gap_y = 16.0, 20.0
    for i, b in enumerate(bins):
        profile, code = _profile_for_bin(b)
        d.ensure(24, f"柜{i+1} 工程视图（续）")
        _txt(d.page, M, d.y, f"柜 {i+1} · {code} · 已装 {len(b.get('coords') or [])} 件", 7.6, NAVY)
        d.y += 11
        if profile is None:
            d.para("柜型代码缺失或不在权威 container_specs.py:_PROFILES 中：按「未提供」记录，"
                   "不套用默认柜型尺寸，不绘制工程视图。", 6.8, AMBER)
            continue
        for idx, view in enumerate(views):
            col = idx % cols
            if col == 0:
                d.ensure(box_h + 24, f"柜{i+1} 工程视图（续）")
                row_y = d.y
            x = M + col * (box_w + gap_x)
            png = _view_png(view, b, frozen, ups)
            if png is not None:
                d.page.insert_image(fitz.Rect(x, row_y, x + box_w, row_y + box_h), stream=png)
                _txt(d.page, x + 2, row_y + box_h + 10,
                     f"{VIEW_LABELS.get(view, view)} · 冻结坐标确定性绘制", 6.4, GREY)
            if col == cols - 1 or idx == len(views) - 1:
                d.y = row_y + box_h + gap_y


def _capacity_section(d: _Doc, frozen: dict[str, Any], bins: list[dict[str, Any]],
                      *, detailed: bool) -> None:
    """第五部分：柜型容量明细 + 重量与空间统计（仅已核实 G.W. 参与正式口径）。"""
    cap_rows: list[list[Any]] = []
    load_rows: list[list[Any]] = []
    for i, b in enumerate(bins):
        profile, code = _profile_for_bin(b)
        coords = b.get("coords") or []
        ws = weight_stats(coords)
        vol = sum(float(c.get("length_mm") or 0) * float(c.get("width_mm") or 0)
                  * float(c.get("height_mm") or 0) for c in coords) / 1e9
        if profile is not None:
            floor = profile.internal_length_mm * profile.internal_width_mm / 1e6
            cap = floor * profile.internal_height_mm / 1000.0
            dims = f"{profile.internal_length_mm}×{profile.internal_width_mm}×{profile.internal_height_mm}"
            door = f"{profile.door_width_mm}×{profile.door_height_mm}"
            maxpay = f"{profile.max_payload_kg:.0f}"
            fl = (f"{profile.floor_load_kg_per_m2:.0f}"
                  if profile.floor_load_kg_per_m2 is not None else "未提供")
            cap_rows.append([f"柜{i+1}", code, dims, door, f"{floor:.2f}", f"{cap:.2f}", maxpay, fl])
        else:
            floor = cap = None
            cap_rows.append([f"柜{i+1}", code, "未提供", "未提供", "未提供", "未提供", "未提供", "未提供"])
        util = f"{vol / cap * 100:.1f}%" if cap else "未提供"
        if profile is not None and ws["complete"]:
            residual = f"{max(0.0, profile.max_payload_kg - ws['verified_kg']):.1f}"
            over = (f"超载 {max(0.0, ws['verified_kg'] - profile.max_payload_kg):.1f} kg"
                    if ws["verified_kg"] > profile.max_payload_kg else "未超载")
        else:
            residual = "无法确定"
            over = "无法确定（未全部核实 G.W.）" if ws["total"] else "—"
        load_rows.append([f"柜{i+1}", str(len(coords)), f"{vol:.3f}", util,
                          formal_gross_text(ws), residual, over])

    d.para("柜型参数与容量明细（来源：container_specs.py:_PROFILES · get_profile，按各柜 b['code'] 逐柜读取；"
           "不设 20GP 默认回退）：", 7.2, NAVY)
    d.table(["柜位", "柜型", "内部尺寸 L×W×H(mm)", "门洞 W×H(mm)", "地板面积(m²)",
             "名义容积(m³)", "最大载重(kg)", "地板承载(kg/m²)"],
            cap_rows, [40, 60, 180, 120, 80, 90, 100, 116])
    d.para("装载与重量（仅已核实 G.W. 参与正式毛重与剩余载重；口径混杂或覆盖不完整时显示「无法确定」）：",
           7.2, NAVY)
    d.table(["柜位", "已装件数", "已装体积(m³)", "体积利用率", "已核实 G.W.", "剩余载重(kg)", "超载/口径说明"],
            load_rows, [40, 80, 100, 100, 180, 110, 176])

    all_coords = [c for b in bins for c in (b.get("coords") or [])]
    ws_all = weight_stats(all_coords)
    if ws_all["total"] == 0:
        d.para("重量口径：本方案没有已装货物记录（—）。", 7.0, GREY)
    elif ws_all["complete"]:
        d.para(f"重量口径：全部已装件均为已核实 G.W.，正式毛重合计 {ws_all['verified_kg']:.1f} kg"
               f"（{ws_all['verified_n']} 件）；剩余载重 = 最大载重 − 已核实 G.W.。", 7.0, INK)
    else:
        bases = "、".join(f"{k}×{v}" for k, v in ws_all["other_bases"].items()) or "无"
        d.para(f"重量口径：未全部核实为 G.W.——已核实 {ws_all['verified_n']} 件 / {ws_all['verified_kg']:.1f} kg；"
               f"未核实 {ws_all['other_n']} 件 / {ws_all['other_kg']:.1f} kg（口径 {bases}）；"
               f"缺失 {ws_all['missing_n']} 件。正式 G.W. 与剩余载重显示「无法确定」，"
               "禁止用 N.W. 或规划质量换算/推算正式剩余载重。", 7.0, AMBER)
    if detailed:
        snap = frozen.get("plan_snapshot") or {}
        pkg_n = len(snap.get("cargo_packages") or [])
        d.para(f"原始物理包装 {pkg_n if pkg_n else '—'} 件（来源 cargo_packages，不重算、不改写）；"
               "计费/统计口径与原始单据语义一致，列内按原口径分列。", 6.8, GREY)
        for i, b in enumerate(bins):
            sp = b.get("space") or {}
            if sp:
                d.para(f"柜{i+1} 剩余空间：residual_m3={sp.get('residual_m3', '未分析')}；"
                       f"连续空腔 {len(sp.get('continuous_empty_boxes') or [])} 个（空腔可重叠，禁止相加）。",
                       6.8, GREY)


def _unplaced_section(d: _Doc, frozen: dict[str, Any], *, detailed: bool) -> None:
    """第六部分：统一未装清单 + A–I 分类（去重计数，不按 per_bin 求和）。"""
    ups = unplaced_items(frozen)
    names = _cargo_names(frozen)
    if not ups:
        d.para("未装货物：无（cargo_packages 与已落位集合的差集为空）。", 7.0, INK)
        return
    d.para(f"未装货物共 {len(ups)} 件（统一来源 cargo_packages − 已落位，去重计数；"
           "per_bin.unplaced 每柜重复列同一批货，禁止求和）。原始 reason/message 原样保留：",
           7.0, GREY)

    def disp_name(u: dict[str, Any]) -> str:
        cid = str(u.get("cargo_id") or "")
        n = names.get(cid) or str(u.get("cargo_name") or "")
        return n[:24] if n else "—"

    # 旧版报告这段文字被回归用例锁定：A-4（未装测试件）
    d.para("未装摘要：" + "、".join(f"{u.get('cargo_id')}（{disp_name(u)}）" for u in ups), 7.0, INK)
    rows = []
    for u in ups:
        cid = str(u.get("cargo_id") or "")
        rows.append([
            cid, disp_name(u),
            str(u.get("reason") or "—")[:24],
            str(u.get("code") or u.get("reason") or "—")[:24],
            str(u.get("category") or u.get("reason_category") or "F_SEARCH_MISS"),
            str(u.get("reason_category_label") or "")[:40],
            "是" if u.get("retryable") else "否",
            "是" if u.get("adjustable") else "否",
            str(u.get("message") or "—")[:60],
        ])
    d.table(["货物编号", "货名", "原因代码(原始)", "统一码", "A–I 类别", "类别说明",
             "可重试", "可调整", "原始说明"],
            rows, [95, 100, 90, 90, 105, 130, 48, 48, 80])
    if detailed:
        d.para("说明：统一码与 A–I 类别由 unplaced_reasons.resolve_reason 单一权威判定，"
               "机器码优先、无码时用受控文本规则并标注 source；"
               "未知原因落 UNIDENTIFIED 不猜测。裸 NO_SPACE 仍按既有口径落 "
               "F_SEARCH_MISS（未找到位置，不等于几何不可能）；"
               "原始 reason/message 不改写、不丢失。", 6.8, GREY)


def _delivery_section(d: _Doc, frozen: dict[str, Any], *, detailed: bool,
                      report_name: str | None, report_meta: dict[str, Any] | None) -> None:
    """第七部分：验证与交付记录（两版都有；客户版可略去内部技术备注）。"""
    meta = report_meta or {}
    snap = frozen.get("plan_snapshot") or {}
    val = frozen.get("validation") or {}
    rows = [[name, "是" if ok else "否", detail] for name, ok, detail in _safety_flags(frozen)]
    d.table(["验证项", "结果", "说明"], rows, [150, 60, 576])
    st = report_status(frozen)
    d.para(f"报告推导状态：{st}（由冻结 validation 推导，与工程图徽章同源）；"
           f"delivery_eligible={bool(val.get('delivery_eligible'))}；VALIDATED ≠ 出运资格。"
           "任何 hard 违规存在时不得以无风险口吻描述。", 7.0,
           RED if st == "INFEASIBLE" else (AMBER if st != "FEASIBLE" else GREEN))
    meta_rows = [
        ["报告 ID", str(meta.get("report_id") or "—（直接调用，未落库）")],
        ["报告版本", str(meta.get("report_version") or "—")],
        ["模板版本", str(meta.get("template_version") or frozen.get("template_version") or TEMPLATE_VERSION)],
        ["导出时间", str(meta.get("export_timestamp") or frozen.get("frozen_at") or "—")],
        ["Plan ID / Revision", f"{frozen.get('plan_id') or '—'} / {frozen.get('plan_revision', 0)}"],
        ["Plan Hash", str(frozen.get("plan_hash") or "—")],
        ["冻结快照摘要", str(frozen.get("frozen_payload_digest") or "—")],
    ]
    d.table(["追溯项", "值"], meta_rows, [150, 636])
    sc = frozen.get("scene_capture") or {}
    marker = str(sc.get("marker") or "NO_SCENES")
    d.para(f"实景图片来源：{sc.get('source', 'NONE')}；标记 {marker}；来源校验 "
           f"{bool(sc.get('source_verified'))}。客户端上传截图无法证明与正式 Plan/快照一一对应时一律标记 "
           "UNVERIFIED_SOURCE，不作为可信正式素材。", 7.0,
           AMBER if marker == "UNVERIFIED_SOURCE" else GREY)
    if detailed:
        d.para(f"hard_error_codes: {val.get('hard_error_codes') or []}；"
               f"customer_error_codes: {val.get('customer_error_codes') or []}；"
               f"evidence_codes: {val.get('evidence_codes') or []}", 6.8, INK)
        d.para(f"支撑证据：{bool(val.get('support_evidence_verified'))}；"
               f"顶载证据：{bool(val.get('top_load_evidence_verified'))}。证据缺口不得认定为合格。",
               6.8, INK)
        exceptions = snap.get("exceptions") or val.get("approved_exceptions") or []
        if exceptions:
            d.table(["cargo_id", "rule_id", "审批状态"],
                    [[e.get("cargo_id"), e.get("rule_id"), e.get("approval_status")] for e in exceptions],
                    [250, 330, 206])
        else:
            d.para("逐件例外清单：无。", 7.0)
        vh = snap.get("version_history") or []
        if vh:
            d.table(["版本", "状态", "Hash", "操作者"],
                    [[r.get("revision", "—"), r.get("state", "—"),
                      str(r.get("plan_hash", ""))[:16], r.get("operator", "—")] for r in vh],
                    [120, 220, 300, 146])
        d.para(f"算法追溯：求解器 {snap.get('algorithm') or 'SIMPLE_PACKING_FULL_LOAD'}；"
               f"规则版本 {frozen.get('rule_version') or '—'}；"
               f"柜型版本 {frozen.get('container_version') or '—'}；"
               "报告由冻结快照生成，不重新求解、不重算。", 6.8, GREY)


VIEWS_FOUR = ("top", "side", "end", "isometric")


def build_client_pdf(frozen: dict[str, Any], scenes: Any = None,
                     report_name: str | None = None,
                     report_meta: dict[str, Any] | None = None) -> bytes:
    """客户展示版：固定七部分（总览 / 三维布局 / 工程视图 / 明细 / 统计 / 未装 / 交付）。"""
    d = _Doc(frozen, "client", report_name=report_name, report_meta=report_meta)
    bins = _per_bin(frozen)
    snap = frozen.get("plan_snapshot") or {}
    coords_all = [c for b in bins for c in (b.get("coords") or [])]
    ws = weight_stats(coords_all)
    ups = unplaced_items(frozen)
    placed_n = len(coords_all)
    volume = sum(float(c.get("length_mm") or 0) * float(c.get("width_mm") or 0)
                 * float(c.get("height_mm") or 0) for c in coords_all) / 1e9

    d.new_page("装箱工程报告 · 总览")
    d.section("一、装箱总览")
    rows: list[list[Any]] = []
    if report_name:
        rows.append(["报告名称", report_name])
    rows += [
        ["客户/公司", snap.get("customer_name") or snap.get("detected_company") or "—"],
        ["报告方案日期", str(frozen.get("frozen_at") or "")[:10]],
        ["指定集装箱", container_summary(bins)],
        ["总包装件数 / 已装 / 未装", f"{placed_n + len(ups)} / {placed_n} / {len(ups)} 件"],
        ["已核实 G.W.", formal_gross_text(ws)],
        ["总体积", f"{volume:.3f} m³"],
        ["Plan 编号 / Hash", f"{frozen.get('plan_id') or '—'} / {str(frozen.get('plan_hash') or '')[:16]}"],
        ["Plan Revision", str(frozen.get("plan_revision", 0))],
        ["验证状态", f"{report_status(frozen)}（详见第七部分）"],
    ]
    d.table(["项目", "内容"], rows, [140, 646])

    d.section("二、三维装箱布局（三维实景：浏览器导出时画面）")
    _emit_scenes(d, bins, scenes)

    d.section("三、工程正投影视图（俯视 / 侧视 / 端视 / 等轴测）")
    _render_view_grid(d, frozen, bins, ups, VIEWS_FOUR)

    d.section("四、单柜货物明细")
    names = _cargo_names(frozen)
    for i, b in enumerate(bins):
        profile, code = _profile_for_bin(b)
        coords = b.get("coords") or []
        d.ensure(26, f"柜{i+1} 货物明细（续）")
        _txt(d.page, M, d.y, f"柜 {i+1} · {code} · 已装 {len(coords)} 件", 7.6, NAVY)
        d.y += 11
        rows4: list[list[Any]] = []
        for c in coords:
            cid = str(c.get("cargo_id") or "")
            L = float(c.get("length_mm") or 0)
            Wd = float(c.get("width_mm") or 0)
            Ht = float(c.get("height_mm") or 0)
            z = float(c.get("z") or 0)
            supp = ",".join(str(x) for x in (c.get("support_below") or [])) or ("柜底" if z <= 0.5 else "—")
            warn = ";".join(str(w) for w in (c.get("warnings") or [])) or "—"
            rows4.append([
                cid, _name_of(names, cid),
                f"({float(c.get('x') or 0):.0f},{float(c.get('y') or 0):.0f},{z:.0f})",
                f"{L:.0f}×{Wd:.0f}×{Ht:.0f}",
                "R" if c.get("rotated") else "N",
                "1", f"{L * Wd * Ht / 1e9:.3f}", _weight_cell(c), supp, warn,
            ])
        d.table(["货物编号", "货名", "XYZ 最小角(mm)", "长×宽×高(mm)", "朝向", "件数",
                 "体积(m³)", "重量口径(kg)", "支撑/接触", "约束/告警"],
                rows4, [80, 100, 100, 105, 30, 30, 55, 120, 76, 90])

    d.section("五、重量与空间统计")
    _capacity_section(d, frozen, bins, detailed=False)

    d.section("六、未装货物及原因")
    _unplaced_section(d, frozen, detailed=False)

    d.section("七、验证与交付记录")
    _delivery_section(d, frozen, detailed=False, report_name=report_name, report_meta=report_meta)
    return d.finish()


def build_internal_pdf(frozen: dict[str, Any], scenes: Any = None,
                       report_name: str | None = None,
                       report_meta: dict[str, Any] | None = None) -> bytes:
    """内部工程版：同一 frozen、同样固定七部分，附内部技术明细。"""
    d = _Doc(frozen, "internal", report_name=report_name, report_meta=report_meta)
    bins = _per_bin(frozen)
    snap = frozen.get("plan_snapshot") or {}
    coords_all = [c for b in bins for c in (b.get("coords") or [])]
    ws = weight_stats(coords_all)
    ups = unplaced_items(frozen)
    placed_n = len(coords_all)
    volume = sum(float(c.get("length_mm") or 0) * float(c.get("width_mm") or 0)
                 * float(c.get("height_mm") or 0) for c in coords_all) / 1e9

    d.new_page("工程报告 · 内部技术版")
    d.section("一、装箱总览与冻结信息")
    rows: list[list[Any]] = []
    if report_name:
        rows.append(["报告名称", report_name])
    rows += [
        ["Plan ID", str(frozen.get("plan_id") or "—")],
        ["Plan Hash", str(frozen.get("plan_hash") or "—")],
        ["Plan Revision", str(frozen.get("plan_revision", 0))],
        ["冻结时间", str(frozen.get("frozen_at") or "—")],
        ["规则版本", str(frozen.get("rule_version") or "—")],
        ["柜型版本", str(frozen.get("container_version") or "—")],
        ["指定集装箱", container_summary(bins)],
        ["总包装件数 / 已装 / 未装", f"{placed_n + len(ups)} / {placed_n} / {len(ups)} 件"],
        ["已核实 G.W.", formal_gross_text(ws)],
        ["总体积", f"{volume:.3f} m³"],
        ["验证状态", f"{report_status(frozen)}（详见第七部分）"],
    ]
    d.table(["项目", "内容"], rows, [150, 636])

    d.section("二、三维装箱布局（三维实景：浏览器导出时画面）")
    _emit_scenes(d, bins, scenes)

    d.section("三、工程正投影视图（俯视 / 侧视 / 端视 / 等轴测）")
    _render_view_grid(d, frozen, bins, ups, VIEWS_FOUR)

    d.section("四、单柜货物明细")
    names = _cargo_names(frozen)
    for i, b in enumerate(bins):
        profile, code = _profile_for_bin(b)
        coords = b.get("coords") or []
        d.ensure(26, f"柜{i+1} 货物明细（续）")
        _txt(d.page, M, d.y, f"柜 {i+1} · {code} · 已装 {len(coords)} 件", 7.6, NAVY)
        d.y += 11
        rows4: list[list[Any]] = []
        for c in coords:
            cid = c.get("cargo_id")
            supp = ",".join(c.get("support_below") or []) or "地面"
            warn = ";".join(str(w) for w in (c.get("warnings") or [])) or "—"
            rows4.append([
                cid, _name_of(names, cid), f"bin{i+1}",
                f"{float(c.get('x') or 0):.0f}", f"{float(c.get('y') or 0):.0f}",
                f"{float(c.get('z') or 0):.0f}",
                f"{float(c.get('length_mm') or 0):.0f}",
                f"{float(c.get('width_mm') or 0):.0f}",
                f"{float(c.get('height_mm') or 0):.0f}",
                "R" if c.get("rotated") else "N",
                f"{float(c.get('mass_kg') or 0):.1f}",
                str(wsem.normalise_basis(c.get("mass_basis") or c.get("weight_semantics"))),
                supp, warn,
            ])
        d.table(["cargo_id", "货名", "bin", "x", "y", "z", "dx", "dy", "dz", "朝向",
                 "质量(kg)", "重量口径", "支撑", "告警"],
                rows4, [78, 108, 30, 34, 34, 34, 36, 36, 36, 30, 44, 62, 82, 112])

    d.section("五、重量与空间统计")
    _capacity_section(d, frozen, bins, detailed=True)

    d.section("六、未装货物及原因")
    _unplaced_section(d, frozen, detailed=True)

    d.section("七、验证与交付记录")
    _delivery_section(d, frozen, detailed=True, report_name=report_name, report_meta=report_meta)
    return d.finish()


def inspect_pdf(data: bytes) -> dict[str, Any]:
    """Semantic verification; deliberately NOT a byte-hash comparison."""
    doc = fitz.open(stream=data, filetype="pdf")
    text = "\n".join(page.get_text() for page in doc)
    result = {
        "pages": len(doc),
        # U+0000 也要算缺字形：SimHei 没有「³」，缺字时 PyMuPDF 会把那个码位
        # 写成 0（文本能复制，画面上是方框）。只查 U+FFFD 与 "□" 抓不到它——
        # 早先工程报告里的「体积(m³)」就是这样一路印成了「体积(m□)」。
        "has_replacement_glyph": "\ufffd" in text or "□" in text or "\x00" in text,
        "has_plan_hash_prefix": bool(frozen_prefix(text)),
        "text_chars": len(text),
        "image_count": sum(len(page.get_images(full=True)) for page in doc),
    }
    doc.close()
    return result


def frozen_prefix(text: str) -> str:
    # A report may print a bare "Plan Hash" label before the value line.
    # Return the first line that actually carries a 16-hex prefix; otherwise
    # semantic inspection reports a false negative even though the PDF is OK.
    for line in text.splitlines():
        if "Plan Hash" not in line:
            continue
        value = line.split("Plan Hash", 1)[1].strip()[:16]
        if re.fullmatch(r"[0-9a-fA-F]{16}", value):
            return value
    return ""
