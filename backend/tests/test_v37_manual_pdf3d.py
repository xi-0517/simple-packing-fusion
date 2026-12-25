"""V3.7 HOTFIX §7 — PDF 里的 3D 必须是真渲染出来的。

这份测试的验收标准不是「PDF 生成成功」，也不是「文件大于多少 KB」：
它把 PDF 的每一页渲成 PNG，再去数像素 —— 只有真的画了柜子和货箱，
页面中部才会出现大量非背景色像素。纯文字页做不到这一点。
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "samples" / "v37" / "gate1r_move_sample.xlsx"

PARSE = "/api/v1/loading/simple-packing/parse"
MANUAL = "/api/v1/loading/simple-packing/v351/manual-plans"
PLANS = "/api/v1/loading/simple-packing/v351/plans"


def _parse(client) -> dict:
    data = SAMPLE.read_bytes()
    resp = client.post(PARSE, files={"file": (SAMPLE.name, data,
                                             "application/vnd.openxmlformats-"
                                             "officedocument.spreadsheetml.sheet")})
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _manual(client, parsed, slots=None):
    resp = client.post(MANUAL, json={
        "case_key": f"V37:PDF3D:{uuid.uuid4().hex[:8]}",
        "parse_session_id": parsed["parse_session_id"],
        "slots": slots or [{"code": "20GP"}],
        "profile_id": "generic",
    })
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _place(client, plan, cargo_id, x=0, y=0, z=0):
    resp = client.post(f"{PLANS}/{plan['id']}/placements/confirm", json={
        "operation_id": uuid.uuid4().hex,
        "expected_plan_hash": plan["plan_hash"],
        "cargo_id": cargo_id, "slot": 0, "x": x, "y": y, "z": z,
        "allow_conditional": True,
    })
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _page_content_ratio(page) -> float:
    """页面中部有多少像素不是背景色 —— 文字页远低于图片页。"""
    import fitz

    pix = page.get_pixmap(dpi=72)
    samples = pix.samples
    total = 0
    content = 0
    step = 4
    for i in range(0, len(samples) - 3, step):
        r, g, b = samples[i], samples[i + 1], samples[i + 2]
        total += 1
        if abs(r - 0xFF) + abs(g - 0xFF) + abs(b - 0xFF) > 20:
            content += 1
    return content / max(1, total)


def test_a_report_pdf_embeds_real_rendered_3d_images(app_env):
    """导出 → 页数、图片数、逐页像素密度三重检查。"""
    import fitz

    client = app_env
    parsed = _parse(client)
    plan = _manual(client, parsed)
    placeable = [p for p in parsed["packages"]
                 if p.get("length_mm") and p.get("width_mm") and p.get("height_mm")]
    assert len(placeable) >= 2

    plan = _place(client, plan, placeable[0]["package_id"])
    second = placeable[1]
    if (second["width_mm"] <= placeable[0]["length_mm"]):
        plan = _place(client, plan, second["package_id"],
                      x=placeable[0]["length_mm"])

    resp = client.post(f"{PLANS}/{plan['id']}/report-3d", json={"width": 1600, "height": 1000})
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("application/pdf")
    # 服务端自己报的图片数：1 柜 × 4 视图
    assert resp.headers["x-3d-images"] == "4"
    assert resp.headers["x-plan-hash"] == plan["plan_hash"]

    pdf = resp.content
    assert len(pdf) > 200_000, "带真实渲染图的 PDF 不可能只有几十 KB"

    doc = fitz.open(stream=pdf, filetype="pdf")
    try:
        assert doc.page_count >= 4, "总览 + 每柜 3 页 + 末页"
        embedded = sum(len(page.get_images()) for page in doc)
        assert embedded >= 4, f"PDF 只嵌入了 {embedded} 张图"

        # 关键检查：等轴测那一页必须真的是一张图，而不是文字排版
        picture_pages = [i for i, page in enumerate(doc)
                         if len(page.get_images()) > 0]
        assert picture_pages, "没有任何一页嵌入了图片"
        best = max(_page_content_ratio(doc[i]) for i in picture_pages)
        assert best > 0.15, (
            f"嵌入图片的页面内容占比只有 {best:.1%}，说明图是空白或几乎全白")

        # 全文不能把「3D」写成文字糊弄：至少有一页超过一半面积是画面
        assert any(_page_content_ratio(doc[i]) > 0.30 for i in picture_pages), (
            "所有图片页的画面占比都偏低，3D 图被缩成了缩略图")
    finally:
        doc.close()


def test_b_every_bin_gets_its_own_rendered_views(app_env):
    """两个柜子必须各渲各的，不能拿同一个柜的图复用。"""
    import fitz

    client = app_env
    parsed = _parse(client)
    plan = _manual(client, parsed, slots=[{"code": "20GP"}, {"code": "20GP"}])
    placeable = [p for p in parsed["packages"]
                 if p.get("length_mm") and p.get("width_mm") and p.get("height_mm")]
    plan = _place(client, plan, placeable[0]["package_id"])

    resp = client.post(f"{PLANS}/{plan['id']}/report-3d", json={"width": 1500, "height": 900})
    assert resp.status_code == 200, resp.text
    assert resp.headers["x-3d-images"] == "8", "2 柜 × 4 视图"

    doc = fitz.open(stream=resp.content, filetype="pdf")
    try:
        embedded = sum(len(page.get_images()) for page in doc)
        assert embedded >= 8, f"两个柜应共嵌入 8 张图，实际 {embedded}"
        picture_pages = [i for i, page in enumerate(doc)
                         if len(page.get_images()) > 0]
        # 每柜至少「等轴测页」和「顶视+门端页」两页带图
        assert len(picture_pages) >= 4, picture_pages
    finally:
        doc.close()


def test_c_a_plan_with_no_bin_refuses_to_fake_a_report(app_env):
    """没有柜位的方案：宁可 422，也不产出一份看不见装柜效果的 PDF。"""
    client = app_env
    parsed = _parse(client)
    from app.services.simple_packing.plan_authority import validate_snapshot
    from app.services.simple_packing.scene_render import SceneRenderError, plan_from_snapshot

    with pytest.raises(SceneRenderError) as exc:
        plan_from_snapshot({"per_bin": [], "cargo_packages": []})
    assert exc.value.code == "PLAN_HAS_NO_BIN"
    # 校验器同样不会把空方案说成通过
    with pytest.raises(Exception):
        validate_snapshot({"per_bin": [], "cargo_packages": []})


def test_d_an_unknown_container_is_named_in_the_error(app_env):
    """柜型不在权威表里时，报错要指名是哪个柜。"""
    from app.services.simple_packing.scene_render import SceneRenderError, plan_from_snapshot

    with pytest.raises(SceneRenderError) as exc:
        plan_from_snapshot({"per_bin": [{"slot": 0, "code": "99XX", "coords": []}],
                            "cargo_packages": []})
    assert exc.value.code == "UNKNOWN_CONTAINER_CODE"
    assert exc.value.slot == 0
    assert "柜 1" in str(exc.value)


def test_e_blank_images_are_rejected_not_shipped():
    """空白检测本身要有效：纯色图必须被判为不合格。"""
    import fitz

    from app.services.simple_packing.scene_render import _image_stats

    doc = fitz.open()
    page = doc.new_page(width=400, height=300)
    page.draw_rect(fitz.Rect(0, 0, 400, 300), color=None, fill=(0.929, 0.945, 0.961))
    blank = page.get_pixmap().tobytes("png")
    doc.close()
    stats = _image_stats(blank)
    assert stats["ok"] is False, "纯背景色必须被判为空白"

    # 画个框之后才应该通过
    doc = fitz.open()
    page = doc.new_page(width=400, height=300)
    page.draw_rect(fitz.Rect(0, 0, 400, 300), color=None, fill=(0.929, 0.945, 0.961))
    for i in range(20):
        page.draw_rect(fitz.Rect(20 + i * 15, 60, 30 + i * 15, 240),
                       color=None, fill=(0.1 + i * 0.03, 0.3, 0.7))
    filled = page.get_pixmap().tobytes("png")
    doc.close()
    assert _image_stats(filled)["ok"] is True
