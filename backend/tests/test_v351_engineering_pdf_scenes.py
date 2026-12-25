"""工程报告（客户展示版 / 内部工程版）的三维实景节。

这一节的三态口径与满载寻优一致，但形状不同（按柜位分组，不是单柜四视角）：

* 不传 ``scenes``  → 报告与以前一样，但**这一节仍然出现**，只印一句"没取到图"；
* ``{}``           → 同上（明确"这次没截到"）；
* 非空             → 有图的柜位各出一页，没图的柜位在节内明写是哪一柜。

章节编号是写死的：早先的实现把整节做成可选，没图时编号会从"三"直接跳到
"五"，读者以为是漏印。下面的用例就是守这条。
"""

from __future__ import annotations

import base64

import fitz
import pytest

from app.services.simple_packing.v351_engineering_pdf import (
    _font as simhei_path,
    build_client_pdf,
    build_internal_pdf,
    inspect_pdf,
    scenes_for_bins,
)

HASH = "4" * 64


def _frozen(bins: int = 2) -> dict:
    per_bin = []
    for i in range(bins):
        per_bin.append({
            "slot": i,
            "code": "20GP",
            "coords": [{
                "cargo_id": f"A-{i}", "x": 0.0, "y": 0.0, "z": 0.0,
                "length_mm": 500.0, "width_mm": 400.0, "height_mm": 300.0, "mass_kg": 50.0,
            }],
            "unplaced": [],
        })
    per_bin[-1]["unplaced"] = ["B-9"]
    return {
        "plan_id": "plan-scene-test",
        "plan_hash": HASH,
        "frozen_at": "2026-12-08T10:00:00",
        "plan_snapshot": {"per_bin": per_bin},
        "validation": {},
    }


def _jpeg() -> str:
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 160, 100), False)
    pix.set_rect(pix.irect, (30, 60, 90))
    return "data:image/jpeg;base64," + base64.b64encode(pix.tobytes("jpeg")).decode()


def _pages(pdf: bytes) -> list[fitz.Page]:
    return list(fitz.open(stream=pdf, filetype="pdf"))


def _text(pages: list[fitz.Page]) -> str:
    return "".join(p.get_text() for p in pages)


@pytest.mark.parametrize("builder", [build_client_pdf, build_internal_pdf])
def test_section_present_even_without_scenes(builder):
    """老调用方不传 scenes：这一节要出现，且明写没有图。"""
    pages = _pages(builder(_frozen()))
    text = _text(pages)
    # VIS-1：报告改为固定七部分，三维实景归入「二、三维装箱布局（三维实景：…）」。
    assert "三维装箱布局（三维实景" in text
    assert "本次导出没有取到任何实景画面" in text
    # 不能因为没有图就凭空多出实景页
    assert not any("三维实景 ·" in p.get_text() for p in pages)


def test_empty_dict_behaves_like_missing():
    """``{}`` 是"要放图但没截到"，读者看到的说明必须与不传时一致。"""
    a = _text(_pages(build_client_pdf(_frozen())))
    b = _text(_pages(build_client_pdf(_frozen(), {})))
    assert a == b


def test_scene_page_only_for_bins_that_have_pictures():
    """只有一个柜位给了图：那一柜出一页，其余柜位在节内明写没有。"""
    pages = _pages(build_client_pdf(_frozen(2), {"0": {"iso": _jpeg(), "top": _jpeg()}}))
    titles = [p.get_text().split("\n")[1] for p in pages]

    # 节标题也会被印成续页页眉（"四、三柜三维实景…"），所以只认实景页的页眉形状。
    scene_titles = [t for t in titles if t.startswith("三维实景 ·")]
    assert len(scene_titles) == 1
    assert "柜1" in scene_titles[0]
    assert "柜2" not in scene_titles[0]

    # 柜2 没图这件事必须说出来，而不是静默省略
    assert "柜2：本次没有实景图" in _text(pages)
    # 有图时不该再印"一张都没取到"
    assert "本次导出没有取到任何实景画面" not in _text(pages)


def test_scene_page_carries_the_picture():
    pages = _pages(build_client_pdf(_frozen(1), {"0": {"iso": _jpeg()}}))
    scene = next(p for p in pages if "三维实景 ·" in p.get_text())
    assert len(scene.get_images(full=True)) >= 1


def test_section_numbering_does_not_skip_without_scenes():
    """没图时编号仍连续：三 → 四 → 五，不能出现"三"后面直接"五"。"""
    text = _text(_pages(build_client_pdf(_frozen())))
    for n in ("三、", "四、", "五、", "六、"):
        assert n in text, f"缺少章节 {n}"


def test_internal_numbering_keeps_following_sections():
    """VIS-1：两版统一固定七部分，章节编号不跳号、顺序固定。"""
    sections = [
        "一、装箱总览", "二、三维装箱布局", "三、工程正投影视图", "四、单柜货物明细",
        "五、重量与空间统计", "六、未装货物及原因", "七、验证与交付记录",
    ]
    for builder in (build_client_pdf, build_internal_pdf):
        text = _text(_pages(builder(_frozen())))
        positions = [text.index(s) for s in sections]
        assert positions == sorted(positions), f"{builder.__name__} 七部分顺序错乱: {positions}"
    # 旧结构（把实景做成"三柜"独立节、明细在七）不再出现
    assert "三柜三维实景" not in _text(_pages(build_internal_pdf(_frozen())))


def test_broken_pictures_do_not_break_the_report():
    """坏图只让那一柜没图，整份报告的表格与结论照常出。"""
    pages = _pages(build_client_pdf(_frozen(2), {"0": {"iso": "data:image/jpeg;base64,bm90LWFuLWltYWdl"}}))
    text = _text(pages)
    assert "本次导出没有取到任何实景画面" in text
    assert "四、单柜货物明细" in text and "六、未装货物及原因" in text
    assert not any(p.get_text().split("\n")[1].startswith("三维实景 ·") for p in pages)


def test_scenes_for_bins_takes_only_known_views():
    """视角名白名单之外的东西不进报告（避免后端盲收任意键）。"""
    scenes = {"0": {"iso": _jpeg(), "hacked": _jpeg(), "side": "not-a-data-url"}}
    bins = [{"slot": 0, "code": "20GP"}]
    got = scenes_for_bins(scenes, bins)
    assert set(got[0]) == {"iso"}


def test_cubic_metre_glyph_is_not_printed_as_a_box():
    """``m³`` 的上标 3 必须真的画出来。

    SimHei 没有「³」这个字形（``has_glyph`` = 0），只用它排版会印成方框
    `体积(m□)`：文本还能复制，画面上却是缺字。备用字体补字后，PDF 里不应
    留下 U+0000 的空字形。
    """
    pages = _pages(build_client_pdf(_frozen(1)))
    text = _text(pages)
    assert "m³" in text
    assert "\x00" not in text


def test_inspector_treats_null_glyph_as_missing():
    """导出前那道缺字形闸门要能抓到 U+0000。

    字体缺字时 PyMuPDF 写的是码位 0，既不是 U+FFFD 也不是"□"；只查这两样
    的闸门会放行一份画面上有方框的报告。这里故意排一个私用区码位（任何常规
    中文字体都没有这个字形），不依赖"SimHei 恰好没有 ³"这一款字体的特性。
    """
    doc = fitz.open()
    page = doc.new_page(width=300, height=80)
    page.insert_font(fontname="v351", fontfile=simhei_path())
    page.insert_text((20, 40), "体积 \ue000", fontsize=14, fontname="v351")
    broken = doc.tobytes()
    doc.close()
    assert inspect_pdf(broken)["has_replacement_glyph"] is True

    # 修好之后同一份报告必须干净
    assert inspect_pdf(build_client_pdf(_frozen(1)))["has_replacement_glyph"] is False


# ---------------------------------------------------------------------------
# 端点契约：request body 的 scenes 真的落进 PDF 里
# ---------------------------------------------------------------------------

def _confirmed_plan(app_env) -> dict:
    """走完整链路拿到 CONFIRMED_PLAN（报告只认这个状态）。"""
    import test_v351_plan_contract as base

    packages = [base._cargo("A")]
    auto = base._create(app_env, "gate49-7-report-scenes", base._snapshot(packages=packages), packages)
    placed = base._confirm(app_env, auto["id"], auto["plan_hash"], "A").json()["data"]
    validated = app_env.post(
        f"/api/v1/loading/simple-packing/v351/plans/{placed['id']}/validate",
        json={"validation": {"hard_error_codes": [], "top_load_evidence_verified": True}})
    assert validated.status_code == 200, validated.text
    row = validated.json()["data"]
    confirmed = app_env.post(
        f"/api/v1/loading/simple-packing/v351/plans/{row['id']}/confirm",
        json={"operator": "qa"})
    assert confirmed.status_code == 200, confirmed.text
    return confirmed.json()["data"]


@pytest.mark.parametrize("kind", ["client", "internal"])
def test_endpoint_embeds_supplied_scenes(app_env, kind):
    plan = _confirmed_plan(app_env)
    resp = app_env.post(
        f"/api/v1/loading/simple-packing/v351/report/{kind}",
        json={"frozen": {"plan_id": plan["id"], "plan_hash": plan["plan_hash"]},
              "scenes": {"0": {"iso": _jpeg(), "top": _jpeg()}},
              "file_name": "场景测试"})
    assert resp.status_code == 200, resp.text
    assert resp.headers["x-report-kind"] == kind
    pages = _pages(resp.content)
    text = _text(pages)
    assert "三维实景" in text
    assert any(p.get_text().split("\n")[1].startswith("三维实景 · 柜1") for p in pages)


def test_endpoint_without_scenes_still_prints_the_section(app_env):
    plan = _confirmed_plan(app_env)
    resp = app_env.post(
        "/api/v1/loading/simple-packing/v351/report/client",
        json={"frozen": {"plan_id": plan["id"], "plan_hash": plan["plan_hash"]}})
    assert resp.status_code == 200, resp.text
    text = _text(_pages(resp.content))
    assert "三维装箱布局（三维实景" in text
    assert "本次导出没有取到任何实景画面" in text





@pytest.mark.parametrize("kind", ["client", "internal"])
def test_endpoint_honours_custom_report_name(app_env, kind):
    """用户填的报告名：进文件名前段，也印在「任务基础信息」里。

    两版共用一个名字，靠 ``_客户展示版`` / ``_内部工程版`` 后缀区分——不能因为
    改了名就分不出给谁看的那一份。
    """
    from urllib.parse import unquote

    plan = _confirmed_plan(app_env)
    resp = app_env.post(
        f"/api/v1/loading/simple-packing/v351/report/{kind}",
        json={"frozen": {"plan_id": plan["id"], "plan_hash": plan["plan_hash"]},
              "file_name": "场景测试", "report_name": "示例机械-3柜-8月批次"})
    assert resp.status_code == 200, resp.text
    disposition = unquote(resp.headers["content-disposition"])
    tag = "客户展示版" if kind == "client" else "内部工程版"
    assert f"示例机械-3柜-8月批次_{tag}_" in disposition
    text = _text(_pages(resp.content))
    assert "报告名称" in text and "示例机械-3柜-8月批次" in text
