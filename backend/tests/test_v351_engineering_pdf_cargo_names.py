"""工程报告明细表显示货名（与物理实验室同源）。

物理实验室报告（manual_3d_pdf）的货名取自冻结快照 ``cargo_packages``，
工程报告此前只印 cargo_id。本测试守住：
* 客户版/内部版明细表都印 cargo_name；
* 没有 cargo_name 但有 description 时按同义字段兜底；
* 两者都没有时印占位符「—」，绝不虚构；
* 货名来自同一份冻结快照，不改 coords 结构。
"""
from __future__ import annotations

import fitz
import pytest

from app.services.simple_packing.v351_engineering_pdf import (
    _cargo_names,
    _name_of,
    build_client_pdf,
    build_internal_pdf,
)

HASH = "4" * 64


def _frozen() -> dict:
    per_bin = [{
        "slot": 0,
        "code": "20GP",
        "coords": [
            {"cargo_id": "A-1", "x": 0, "y": 0, "z": 0,
             "length_mm": 500, "width_mm": 400, "height_mm": 300, "mass_kg": 50},
            {"cargo_id": "A-2", "x": 600, "y": 0, "z": 0,
             "length_mm": 500, "width_mm": 400, "height_mm": 300, "mass_kg": 40},
            {"cargo_id": "A-3", "x": 1200, "y": 0, "z": 0,
             "length_mm": 500, "width_mm": 400, "height_mm": 300, "mass_kg": 30},
        ],
        "unplaced": ["A-4"],
    }]
    return {
        "plan_id": "plan-names-test",
        "plan_hash": HASH,
        "frozen_at": "2026-12-09T10:00:00",
        "plan_snapshot": {
            "per_bin": per_bin,
            "cargo_packages": [
                {"cargo_id": "A-1", "cargo_name": "大理石台面板"},
                {"cargo_id": "A-2", "description": "陶瓷卫浴套装"},  # 同义字段兜底
                {"cargo_id": "A-3"},                                  # 无名称 → 占位符
                {"cargo_id": "A-4", "cargo_name": "未装测试件"},
            ],
        },
        "validation": {},
    }


def _text(pdf: bytes) -> str:
    doc = fitz.open(stream=pdf, filetype="pdf")
    t = "".join(p.get_text() for p in doc)
    doc.close()
    return t


def test_cargo_names_maps_master_rows():
    names = _cargo_names(_frozen())
    assert names == {"A-1": "大理石台面板", "A-2": "陶瓷卫浴套装", "A-4": "未装测试件"}


def test_name_of_falls_back_to_placeholder():
    names = _cargo_names(_frozen())
    assert _name_of(names, "A-3") == "—"
    assert _name_of(names, "不存在") == "—"
    assert _name_of(names, "A-1") == "大理石台面板"


def test_name_of_flattens_and_truncates():
    names = {"X": "  多\n行  超长货名" + "字" * 40}
    got = _name_of(names, "X", limit=10)
    assert "\n" not in got
    assert got.endswith("...")
    assert len(got) == 13  # 10 字 + "..."


@pytest.mark.parametrize("builder", [build_client_pdf, build_internal_pdf])
def test_detail_table_prints_cargo_names(builder):
    text = _text(builder(_frozen()))
    assert "货名" in text
    assert "大理石台面板" in text
    assert "陶瓷卫浴套装" in text


@pytest.mark.parametrize("builder", [build_client_pdf, build_internal_pdf])
def test_unplaced_list_prints_cargo_name(builder):
    text = _text(builder(_frozen()))
    assert "A-4（未装测试件）" in text


def test_missing_name_never_fabricated():
    """没有 cargo_name/description 的包只印占位符，不拿 cargo_id 冒充货名。

    明细表逐单元格换行：A-3 的货名单元格就是单独一行「—」。
    """
    # VIS-1 明细列改为 编号/货名/XYZ/尺寸/朝向/件数/体积/重量口径/支撑/约束：
    # A-3 的货名单元格仍是独立一行「—」，下一格是 XYZ 坐标（不是货物编号或柜号）。
    text = _text(build_client_pdf(_frozen()))
    assert "A-3\n—\n(" in text
    assert "A-3\nA-3" not in text


@pytest.mark.parametrize("kind", ["client", "internal"])
def test_endpoint_prints_name_from_stored_plan(app_env, kind):
    """端点只能从已确认的正式方案出图：货名须来自 DB 里的 cargo_packages。"""
    import test_v351_plan_contract as base

    packages = [base._cargo("A")]  # cargo_name = "测试货物 A"
    auto = base._create(app_env, "names-endpoint", base._snapshot(packages=packages), packages)
    placed = base._confirm(app_env, auto["id"], auto["plan_hash"], "A").json()["data"]
    validated = app_env.post(
        f"/api/v1/loading/simple-packing/v351/plans/{placed['id']}/validate",
        json={"validation": {"hard_error_codes": [], "top_load_evidence_verified": True}})
    assert validated.status_code == 200, validated.text
    validated_row = validated.json()["data"]
    confirmed = app_env.post(
        f"/api/v1/loading/simple-packing/v351/plans/{validated_row['id']}/confirm",
        json={"operator": "qa"})
    assert confirmed.status_code == 200, confirmed.text
    plan = confirmed.json()["data"]

    resp = app_env.post(
        f"/api/v1/loading/simple-packing/v351/report/{kind}",
        json={"frozen": {"plan_id": plan["id"], "plan_hash": plan["plan_hash"]}})
    assert resp.status_code == 200, resp.text
    text = _text(resp.content)
    assert "货名" in text
    assert "测试货物 A" in text


# ---------------------------------------------------------------------------
# 3D 视图放大：SVG 原生比例约 1.55/1.74，旧报告塞进 380×95（4:1）扁框只占一条，
# 看不清。放大后显示框高度须显著大于旧值，且等比不变形。
# ---------------------------------------------------------------------------

def _max_image_rect(pdf: bytes) -> tuple[float, float]:
    doc = fitz.open(stream=pdf, filetype="pdf")
    biggest = (0.0, 0.0)
    for page in doc:
        for img in page.get_images(full=True):
            for rect in page.get_image_rects(img[0]):
                if rect.width * rect.height > biggest[0] * biggest[1]:
                    biggest = (rect.width, rect.height)
    doc.close()
    return biggest


def test_internal_view_images_are_enlarged_and_not_squashed():
    """内部版两张 3D 视图的显示框高度须 >200pt（旧值仅 95pt）。"""
    w, h = _max_image_rect(build_internal_pdf(_frozen()))
    assert h > 200, f"视图仍被塞进扁框：{w:.0f}×{h:.0f}"
    # 等比：框宽高比应接近原生 1.55 左右，不能是 4:1 的扁条
    assert 1.3 < w / h < 2.2, f"视图被拉伸变形：{w:.0f}×{h:.0f}"


def test_client_view_images_are_enlarged_and_not_squashed():
    """客户版三张视图：显示框高度须 >140pt（旧值仅 103pt）。"""
    w, h = _max_image_rect(build_client_pdf(_frozen()))
    assert h > 140, f"视图仍太小：{w:.0f}×{h:.0f}"
    assert 1.3 < w / h < 2.2, f"视图被拉伸变形：{w:.0f}×{h:.0f}"
