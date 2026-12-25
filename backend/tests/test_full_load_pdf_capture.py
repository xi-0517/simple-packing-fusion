"""满载寻优 PDF · 三维实景页。

背景：这份报告此前只有后端按坐标重绘的矢量俯视图。用户要的是"我眼前那一柜"，
所以浏览器把 WebGL 当场渲染的画面一起送上来，报告单出一页放它。

三条口径，测的就是这三条：
  1. ``images=None``（老调用方）**不加页**——升级不能让旧脚本的报告多出一页；
  2. ``images={}``（要了但没截到）**照样加页**并写明原因——少一页会被读成
     "这份报告本来就没有实景图"，那是另一种误导；
  3. 单张坏图只丢那一张，其余照印，并在读数栏注明跳过了几张。

同时守住"不冒充实景"：实景页必须写明它是浏览器实时渲染，且与后页的矢量俯视图
不是一回事。
"""

from __future__ import annotations

import base64

import fitz
import pytest


def _jpeg(width: int = 320, height: int = 200, rgb=(30, 60, 90)) -> str:
    """造一张真 JPEG（含正确魔数），模拟浏览器 captureView 的 dataURL。"""
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, width, height), False)
    pix.set_rect(pix.irect, rgb)
    raw = pix.tobytes("jpeg")
    return "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")


def _solve(app_env, packages: list[dict], codes: list[str]) -> dict:
    payload = {
        "packages": packages,
        "profile_id": "generic",
        "container_codes": codes,
        "options": {"multistart_starts": 1, "alns_iterations": 1, "alns_seconds": 1},
    }
    resp = app_env.post("/api/v1/loading/simple-packing/full-load/solve", json=payload)
    assert resp.status_code == 200, resp.text[:300]
    return resp.json()["data"]


TWO_PKGS = [
    {"cargo_id": "P-1", "cargo_name": "同一品名", "length_mm": 900,
     "width_mm": 800, "height_mm": 600, "gross_weight_kg": 200},
    {"cargo_id": "P-2", "cargo_name": "同一品名", "length_mm": 900,
     "width_mm": 800, "height_mm": 600, "gross_weight_kg": 200},
]


def _pdf(endpoint_result: dict, **extra) -> fitz.Document:
    from app.services.simple_packing.full_load.report_pdf import build_full_load_pdf

    payload = build_full_load_pdf(endpoint_result, "实景测试.xlsx", **extra)
    return fitz.open(stream=payload, filetype="pdf")


def _page_texts(doc: fitz.Document) -> list[str]:
    return [page.get_text() for page in doc]


def test_without_images_keeps_original_page_count(app_env):
    """老调用方：一个字段都不多，页数与以前一致。"""
    result = _solve(app_env, TWO_PKGS, ["20GP"])

    legacy = _pdf(result)
    explicit_empty = _pdf(result, images={})

    assert len(explicit_empty) == len(legacy) + 1
    # 老格式里根本不该出现"三维实景"这几个字。
    assert "三维实景" not in "".join(_page_texts(legacy))


def test_four_views_embed_images_and_one_page(app_env):
    """四张图 → 也只占一页，且页面上真的嵌了 4 张图。"""
    result = _solve(app_env, TWO_PKGS, ["20GP"])
    images = {view: _jpeg() for view in ("iso", "top", "front", "side")}

    doc = _pdf(result, images=images, slot=0)
    text = "".join(_page_texts(doc))

    assert "三维实景" in text
    assert "柜 0" in text
    capture_pages = [p for p in doc if "三维实景" in p.get_text()]
    assert len(capture_pages) == 1
    assert len(capture_pages[0].get_images(full=True)) == 4
    # 必须说清这是浏览器渲染，不是后端重绘。
    assert "浏览器" in capture_pages[0].get_text()
    assert "矢量重绘" in capture_pages[0].get_text()


def test_empty_images_still_prints_a_page_with_reason(app_env):
    """要了图但一张没截到：页要印，原因要写，不能用矢量图顶替。"""
    result = _solve(app_env, TWO_PKGS, ["20GP"])
    doc = _pdf(result, images={}, slot=0)
    text = "".join(_page_texts(doc))

    assert "没有实景图" in text
    assert "为什么没有" in text
    assert "如何补上" in text
    page = next(p for p in doc if "没有实景图" in p.get_text())
    assert page.get_images(full=True) == []
    # 缺图页不该再写"这一页能回答柜内怎么摆"——读者正看着一个空框。
    assert "这一页能回答" not in page.get_text()
    # 骨架要和实景页一致：读数仍在，柜型不能因为没图就丢（请求只给了
    # container_codes 时 container_slots 是空的，这里必须回退取柜型）。
    assert "柜型" in page.get_text()
    assert "20GP" in page.get_text()


def test_broken_image_is_skipped_not_fatal(app_env):
    """一张坏图只丢那一张：其余照印，并在读数栏说明跳过了几张。"""
    result = _solve(app_env, TWO_PKGS, ["20GP"])
    images = {
        "iso": _jpeg(),
        "top": "data:image/jpeg;base64,bm90IGEganBlZw==",   # 魔数不对
        "front": _jpeg(),
        "side": "data:image/jpeg;base64,%%%%",                 # base64 都不合法
    }
    doc = _pdf(result, images=images, slot=0)
    page = next(p for p in doc if "三维实景" in p.get_text())
    text = page.get_text()

    assert len(page.get_images(full=True)) == 2
    assert "未能解码" in text
    assert "2 张" in text


def test_multi_bin_report_says_other_cabinets_are_not_captured(app_env):
    """多柜时只截了当前柜，必须明写其余柜位要重新导出，不能让读者以为全都有图。"""
    packages = [
        {"cargo_id": f"P-{i}", "cargo_name": "大件", "length_mm": 2200,
         "width_mm": 1100, "height_mm": 1100, "gross_weight_kg": 300}
        for i in range(1, 5)
    ]
    result = _solve(app_env, packages, ["20GP", "20GP", "20GP"])
    per_bin = result["result"]["per_bin"]
    assert len(per_bin) > 1, "本次样本没占满多柜，测试前提不成立"

    doc = _pdf(result, images={"iso": _jpeg()}, slot=0)
    text = next(p for p in doc if "三维实景" in p.get_text()).get_text()

    assert f"共 {len(per_bin)} 个柜位" in text
    assert "切到该柜" in text


def test_capture_page_keeps_bytes_small(app_env):
    """四张 320×200 JPEG 的报告仍应是几百 KB 级，不是几十 MB。

    体积小依赖于字体被**子集化**（只有单文件 TrueType 可以）；TTC/OTF 字体
    会被整份嵌入，此时跳过该断言（见 ``app.services.fonts``）。
    """
    from app.services.fonts import find_cjk_font, is_subsettable_cjk_font
    from app.services.simple_packing.full_load.report_pdf import build_full_load_pdf

    if not is_subsettable_cjk_font(find_cjk_font()):
        pytest.skip(f"当前中文字体不可子集化: {find_cjk_font()!r}")

    result = _solve(app_env, TWO_PKGS, ["20GP"])
    images = {view: _jpeg() for view in ("iso", "top", "front", "side")}
    payload = build_full_load_pdf(result, "体积.xlsx", images=images, slot=0)

    assert payload[:4] == b"%PDF"
    assert len(payload) < 2 * 1024 * 1024


def test_aspect_ratio_is_preserved(app_env):
    """按原图比例放置：拉伸会让箱子看起来是歪的。"""
    result = _solve(app_env, TWO_PKGS, ["20GP"])
    doc = _pdf(result, images={"iso": _jpeg(400, 200)}, slot=0)
    page = next(p for p in doc if "三维实景" in p.get_text())
    info = page.get_image_info()[0]
    bbox = info["bbox"]
    width, height = bbox[2] - bbox[0], bbox[3] - bbox[1]

    # 原图 2:1，框内居中后仍应是 2:1（允许 1% 误差）。
    assert width / height == pytest.approx(2.0, rel=0.01)
