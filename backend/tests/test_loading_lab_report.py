"""三维物理实验室 PDF 报告：结构、口径与"不许伪造"的边界。

这份报告和正式装柜报告长得像，但性质完全不同：它描述的是浏览器内存里的一次
手工实验，服务端从未校验过，也永远不会写库。所以这里钉三件事：

1. **身份必须写在纸上。** 页眉、页脚、封面声明、文件名四处都要能看出这是
   LAB EXPERIMENT，防止它被当成正式方案出运。
2. **缺图就写缺图。** 没有 WebGL 截图时报告照出，但页面必须明说，不能拿后端
   重绘的矢量图冒充现场画面。
3. **暂存区不并入装载统计。** 它的坐标是暂存局部坐标，混进柜内 XYZ 会让读
   报告的人算出错误的利用率。
"""

from __future__ import annotations

import base64

import fitz
import pytest

from app.services.loading.lab_report import (
    LAB_SNAPSHOT_SCHEMA,
    LabSnapshotError,
    build_lab_pdf_report,
    decode_image,
)


def _jpeg(width: int = 240, height: int = 150, color=(210, 220, 232)) -> bytes:
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, width, height), 0)
    pix.set_rect(pix.irect, color)
    return pix.tobytes("jpg", jpg_quality=90)


def _data_url(payload: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(payload).decode("ascii")


def _snapshot(**overrides) -> dict:
    snap = {
        "schema": LAB_SNAPSHOT_SCHEMA,
        "kind": "LAB_EXPERIMENT",
        "exported_at": "2026-12-07T15:40:00",
        "warning": "这是三维物理实验室的实验会话快照，不是正式装柜方案。",
        "plan": {
            "plan_id": "PLAN-1",
            "plan_hash": "0123456789abcdef",
            "slot": 0,
            "container_code": "20GP",
            "interior": {"length_mm": 5850, "width_mm": 2350, "height_mm": 2350},
        },
        "summary": {
            "placed_count": 2,
            "pool_count": 1,
            "staged_count": 1,
            "package_count": 4,
            "placed_volume_m3": 1.2,
            "interior_volume_m3": 32.3,
            "volume_utilization": 0.037,
            "placed_mass_kg": 180.5,
            "mass_unknown_count": 1,
            "history_steps": 2,
            "history_labels": ["装入 A-1", "移出 B-1 到暂存区"],
        },
        "placements": [
            {
                "package_id": "A-1", "name": "箱A", "x_mm": 0, "y_mm": 0, "z_mm": 0,
                "length_mm": 1000, "width_mm": 800, "height_mm": 600, "rotated": False,
                "gross_weight_kg": 120.5, "volume_m3": 0.48, "support_ids": [],
                "support_ratio": 1.0, "on_floor": True, "landing_status": "SETTLED",
            },
            {
                "package_id": "A-2", "name": None, "x_mm": 0, "y_mm": 0, "z_mm": 600,
                "length_mm": 1000, "width_mm": 800, "height_mm": 600, "rotated": True,
                "gross_weight_kg": None, "volume_m3": 0.48, "support_ids": ["A-1"],
                "support_ratio": 1.0, "on_floor": False, "landing_status": None,
            },
        ],
        "staged": [{
            "package_id": "B-1", "name": "箱B",
            "staging_sx_mm": 100, "staging_sy_mm": 200, "staging_sz_mm": 0,
            "length_mm": 900, "width_mm": 700, "height_mm": 500, "gross_weight_kg": 60.0,
        }],
        "pool": [{
            "package_id": "C-1", "name": "箱C", "length_mm": 800, "width_mm": 600,
            "height_mm": 400, "gross_weight_kg": 30.0,
        }],
        "states": {"A-1": "LAB_PLACED"},
        "baseline_ids": ["A-1"],
        "business": {
            "status": "BUSINESS_FEASIBLE", "severity": "ok", "reason": "VALIDATOR_PASS",
            "message": "服务端校验通过。", "placed_count": 2,
            "hard_error_codes": [], "customer_error_codes": [], "warning_codes": [],
        },
    }
    snap.update(overrides)
    return snap


def _open(pdf: bytes) -> fitz.Document:
    return fitz.open(stream=pdf, filetype="pdf")


def test_report_carries_the_lab_identity_on_every_page():
    """身份标识不能只写在一处：撕掉封面页就认不出这是实验文件。"""
    doc = _open(build_lab_pdf_report(_snapshot(), {}, name="PLAN-1"))
    assert doc.page_count >= 3
    for index in range(doc.page_count):
        text = doc[index].get_text()
        assert "LAB EXPERIMENT" in text, f"第 {index + 1} 页缺少实验标识"
    assert "手工装柜实验总览" in doc[0].get_text()
    assert "非正式装柜方案" in doc[0].get_text()


def test_summary_is_presented_not_recomputed():
    """件数/体积/质量必须原样来自快照。

    如果 PDF 层自己再算一遍，只要有一处忘了跳过 `None` 重量，报告上的数字
    就和屏幕对不上——而报告是要签字归档的。
    """
    doc = _open(build_lab_pdf_report(_snapshot(), {}, name="PLAN-1"))
    text = doc[0].get_text()
    assert "2 件" in text
    assert "180.5 kg" in text
    assert "1 件未声明" in text
    assert "3.7%" in text


def test_real_captures_are_embedded_one_per_view():
    images = {view: _data_url(_jpeg()) for view in ("iso", "top", "front", "side")}
    doc = _open(build_lab_pdf_report(_snapshot(), images, name="PLAN-1"))
    page = doc[1]
    assert len(page.get_images(full=True)) == 4
    text = page.get_text()
    assert "三维实景图" in text
    assert "REAL-TIME WEBGL CAPTURES" in text


def test_missing_captures_say_so_instead_of_drawing_a_substitute():
    """没有截图时必须明写缺图。

    这是整份报告最重要的一条：一份"看起来有图"的实验报告，比一份坦白没图的
    报告危险得多——前者会被当成现场证据。
    """
    doc = _open(build_lab_pdf_report(_snapshot(), {}, name="PLAN-1"))
    page = doc[1]
    text = page.get_text()
    assert "本页缺少实景图" in text
    assert "请勿把本页当作现场画面" in text
    assert len(page.get_images(full=True)) == 0


def test_partial_captures_name_the_missing_views():
    images = {"iso": _data_url(_jpeg()), "top": _data_url(_jpeg())}
    doc = _open(build_lab_pdf_report(_snapshot(), images, name="PLAN-1"))
    text = doc[1].get_text()
    assert "缺失视角" in text
    assert "FRONT" in text and "SIDE" in text
    assert len(doc[1].get_images(full=True)) == 2


def test_staged_cargo_gets_its_own_page_and_is_not_in_the_container_table():
    doc = _open(build_lab_pdf_report(_snapshot(), {}, name="PLAN-1"))
    container_page = doc[2].get_text()
    assert "柜内货物明细" in container_page
    assert "B-1" not in container_page, "暂存货不得出现在柜内明细里"

    staged_page = doc[3].get_text()
    assert "柜外暂存与待装池" in staged_page
    assert "B-1" in staged_page
    assert "不计入装载" in staged_page


def test_font_is_subset_so_the_file_stays_mailable():
    """整份 simhei.ttf 是 9.7 MB；不子集化，四页报告就是 9.8 MB。

    这里用 2 MB 作为上限：子集化后实测约 100 KB，留足余量，同时能抓住
    "某个改动把 insert_font 从每页一次变成每页一份完整字体"这类回归。

    子集化只对单文件 TrueType 生效；在 TTC/OTF 字体（例如 Linux CI 上的
    Noto Sans CJK）环境整份嵌入是预期行为，跳过体积断言而不是误报。
    """
    from app.services.fonts import find_cjk_font, is_subsettable_cjk_font

    if not is_subsettable_cjk_font(find_cjk_font()):
        pytest.skip(f"当前中文字体不可子集化: {find_cjk_font()!r}")
    pdf = build_lab_pdf_report(_snapshot(), {}, name="PLAN-1")
    assert len(pdf) < 2 * 1024 * 1024, f"报告 {len(pdf)} 字节，字体可能未子集化"


@pytest.mark.parametrize("payload", [
    "",
    "data:image/png;base64,not-base64!!",
    "data:image/png;base64," + base64.b64encode(b"not an image").decode(),
])
def test_broken_image_payload_is_ignored_not_fatal(payload):
    """一张图坏了不该让整份报告失败：用户至少该拿到表格部分。"""
    assert decode_image(payload) is None
    doc = _open(build_lab_pdf_report(_snapshot(), {"iso": payload}, name="PLAN-1"))
    assert "本页缺少实景图" in doc[1].get_text()


def test_snapshot_kind_is_enforced():
    """正式 Plan 的快照不能被当成实验室报告出图。"""
    snap = _snapshot(kind="CANONICAL_PLAN")
    with pytest.raises(LabSnapshotError):
        build_lab_pdf_report(snap, {}, name="PLAN-1")


def test_snapshot_schema_is_enforced():
    """结构版本对不上时拒绝出图，而不是尽力解析——读错结构的报告更危险。"""
    snap = _snapshot(schema="lab-snapshot/99")
    with pytest.raises(LabSnapshotError):
        build_lab_pdf_report(snap, {}, name="PLAN-1")


def test_long_business_message_and_error_codes_do_not_overflow():
    business = {
        "status": "BUSINESS_INFEASIBLE", "severity": "error", "reason": "CUSTOMER_HARD",
        "message": "客户规则 DEMO-DLLS-2-4 要求 2–4 层，本次布局只有 1 层。" * 3,
        "placed_count": 2,
        "hard_error_codes": ["HARD_OVERLOAD"],
        "customer_error_codes": ["DEMO-DLLS-2-4", "DEMO-JS-NO-AUTO"],
        "warning_codes": ["TOP_LOAD_UNVERIFIED"],
    }
    doc = _open(build_lab_pdf_report(_snapshot(business=business), {}, name="PLAN-1"))
    text = doc[0].get_text()
    assert "BUSINESS_INFEASIBLE" in text
    assert "HARD_OVERLOAD" in text
    assert "DEMO-DLLS-2-4" in text
    # 文字框不得越出 A3 右边界：任何落在页面外的块都会被 fitz 静默丢弃。
    assert doc[0].rect.width > 1000


# ---------------------------------------------------------------------------
# 版式在真实数据下的健壮性（Gate 49.4 用用户真机快照回归出来的两处）
# ---------------------------------------------------------------------------

def test_legacy_snapshot_without_declared_mass_sums_the_printed_rows():
    """老快照没有 summary.placed_mass_kg，合计不能印成「— kg」。

    同页明细里每行都有质量，合计却是破折号，读者只会认为报告坏了。此时按
    明细求和，并**明写来源**——不能让同一个数字被当成"快照声明的合计"。
    """
    snap = _snapshot()
    snap["summary"].pop("placed_mass_kg")
    snap["summary"].pop("mass_unknown_count")
    snap["placements"][1]["gross_weight_kg"] = None   # 一件未声明

    doc = fitz.open(stream=build_lab_pdf_report(snap, {}, name="LEGACY"), filetype="pdf")
    page = doc[2].get_text()
    assert "按明细求和" in page
    assert "120.5" in page.replace(",", "")           # 只有 A-1 有质量
    assert "1 件未声明质量" in page


def test_declared_mass_wins_over_summing_the_rows():
    """快照声明了合计就以声明为准，不在报告里"纠偏"。"""
    snap = _snapshot()
    snap["summary"]["placed_mass_kg"] = 999.0
    snap["summary"]["mass_unknown_count"] = 0

    doc = fitz.open(stream=build_lab_pdf_report(snap, {}, name="DECLARED"), filetype="pdf")
    page = doc[2].get_text()
    assert "999.0" in page
    assert "按明细求和" not in page


def test_long_history_is_windowed_and_never_reaches_the_declaration():
    """40 步操作历史：只印最近的那些，且不压到「本文件的性质」红框。

    改前是单列 + `y > 790 break`：30 步的报告只印得出 6 条，其余静默丢失，
    而声明块还悬在页面中部。现在两列排、按剩余高度算容量，并写明总数。
    """
    snap = _snapshot()
    snap["summary"]["history_steps"] = 40
    snap["summary"]["history_labels"] = [f"放置 C-{i}" for i in range(40)]

    doc = fitz.open(stream=build_lab_pdf_report(snap, {}, name="LONG"), filetype="pdf")
    page = doc[0]
    text = page.get_text()

    assert "共 40 步" in text
    assert "此处为最后" in text
    assert "本文件的性质" in text, "声明块必须还在"

    # 声明块的红底矩形在 y≈700–770：操作历史任何一行都不能落进这段。
    decl_top = 700.0
    for block in page.get_text("blocks"):
        x0, y0, x1, y1, body = block[0], block[1], block[2], block[3], block[4]
        if "放置 C-" in body:
            assert y1 < decl_top, f"操作历史压到声明块：{body[:24]} @ y={y0:.0f}"


def test_history_is_omitted_with_a_note_when_there_is_no_room():
    """业务结论长到把中段占满时，操作历史降级成一行说明而不是硬挤。"""
    snap = _snapshot()
    snap["summary"]["history_steps"] = 30
    snap["summary"]["history_labels"] = [f"放置 C-{i}" for i in range(30)]
    snap["business"] = {
        "status": "BUSINESS_INFEASIBLE", "severity": "error", "reason": "X",
        "message": "很长的结论。" * 200,
        "hard_error_codes": ["HARD-A", "HARD-B", "HARD-C"],
        "customer_error_codes": ["CUS-1"],
        "warning_codes": ["W-1", "W-2"],
    }

    doc = fitz.open(stream=build_lab_pdf_report(snap, {}, name="TIGHT"), filetype="pdf")
    text = doc[0].get_text()
    # 要么展开（有空间），要么明写未展开；无论哪种都不能丢声明块。
    assert ("此处为最后" in text) or ("未展开" in text)
    assert "本文件的性质" in text
