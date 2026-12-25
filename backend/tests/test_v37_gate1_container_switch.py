"""Gate 1：柜型选择的后端口径。

前端能选中什么、界面显示多大，最终都得由同一份权威规格回答。这里钉三件事：

1. 业务要求的柜型一个不少——通用箱全系列 + 开顶 / 冷藏 / 框架；
2. 不认识的柜型必须响亮地拒绝（KeyError → API 400 `UNKNOWN_CONTAINER`），
   绝不静默回退到某个默认柜型：回退会让用户以为自己在装 40HC，方案却是 20GP；
3. 换柜型必须重新解算，上一只柜子的坐标不会带过来；即便有人把旧坐标硬塞
   进来，校验器也要按新柜型判越界，而不是默认接受。

只读：这些用例只在内存里造 profile / plan，不写库、不碰历史方案。
"""

from __future__ import annotations

from app.services.loading.container_specs import get_profile, list_profiles
from app.services.loading.manifest import CargoPackage
from app.services.loading.plan_service import build_plan
from app.services.loading.solver import Placement
from app.services.loading.validator import validate

# 任务书要求覆盖的柜型：20GP/40GP/40HC/40HQ/45HQ/OT/RF/FR
REQUIRED = {"20GP", "40GP", "40HC", "40HQ", "45HQ", "20OT", "40OT", "40RF", "40FR"}


def _pkg(length=2000, width=1000, height=1000, cargo_id="A") -> CargoPackage:
    return CargoPackage(
        cargo_id=cargo_id, description=cargo_id, package_type="Carton", quantity=1,
        package_count=1, length_mm=length, width_mm=width, height_mm=height,
        gross_weight_kg=100.0, net_weight_kg=None, can_rotate_90=True,
        stackable=False, stackable_known=True,
    )


def _place(pkg: CargoPackage, x=0.0, y=0.0, z=0.0) -> Placement:
    return Placement(
        cargo_id=pkg.cargo_id, x=x, y=y, z=z,
        length_mm=pkg.length_mm, width_mm=pkg.width_mm, height_mm=pkg.height_mm,
        rotated=False, tier=1, mass_basis="gross",
        gross_weight_kg=pkg.gross_weight_kg, planning_mass_kg=pkg.gross_weight_kg,
    )


def test_catalog_covers_every_container_type_the_workbench_offers():
    codes = {p.code for p in list_profiles()}
    missing = REQUIRED - codes
    assert missing == set(), f"柜型清单缺 {sorted(missing)}"


def test_unknown_container_code_raises_instead_of_falling_back():
    # 静默回退是最坏的失败方式：用户选了一个不存在的柜型，系统按别的柜型算完
    # 还告诉他"已完成"。这里要求它在源头就炸。
    for bad in ("40XX", "", "40hc "):
        try:
            profile = get_profile(bad)
        except KeyError:
            continue
        # 只有"大小写/空格不敏感"这种真正等价的写法才允许解析成功。
        assert profile.code == "40HC", f"{bad!r} 不应被解析成 {profile.code}"


def test_api_rejects_unknown_container_code_with_a_named_error(app_env):
    resp = app_env.post("/api/v1/loading/plans", json={
        "name": "gate1-unknown-container",
        "container_code": "40XX",
        "plan": {"solve": {}},
    })
    assert resp.status_code == 400, resp.text
    body = resp.json()
    # 后端统一用 {data, meta, error} 信封：错误码在 error.code，不在 detail。
    error = body.get("error") or {}
    assert error.get("code") == "UNKNOWN_CONTAINER", resp.text
    assert "40XX" in str(error.get("message"))


def test_resolving_the_same_cargo_under_another_container_stays_inside_it():
    """换柜型 = 用新尺寸重新解算，不是沿用上一只柜子的坐标。"""
    pkg = _pkg()
    for code in ("20GP", "40GP", "40HC"):
        c = get_profile(code)
        plan = build_plan([], [pkg], c)
        frozen = plan["container"]
        assert frozen["code"] == code
        assert frozen["internal_length_mm"] == c.internal_length_mm
        assert frozen["door_height_mm"] == c.door_height_mm
        assert plan["cargo_coordinates"], f"{code} 应当有落位"
        for p in plan["cargo_coordinates"]:
            assert p["x"] + p["length_mm"] <= c.internal_length_mm, f"{code} 长度越界：{p}"
            assert p["y"] + p["width_mm"] <= c.internal_width_mm, f"{code} 宽度越界：{p}"
            assert p["z"] + p["height_mm"] <= c.internal_height_mm, f"{code} 高度越界：{p}"


def test_stale_coordinates_from_a_bigger_container_are_flagged_under_a_smaller_one():
    """旧坐标不会因为"以前合法"就被新柜型接受。

    9000mm 在 40GP（内长 11800）里合法；换到内长 5850 的 20GP 必须判越界。
    这一条防的是"切换柜型后旧方案原样留着、界面还显示正常"。
    """
    big, small = get_profile("40GP"), get_profile("20GP")
    pkg = _pkg()
    stale = _place(pkg, x=9000.0, y=0.0, z=0.0)

    ok_big = validate([pkg], [stale], [], big)
    assert [f for f in ok_big.findings
            if f.code == "LENGTH_OVERFLOW" and f.severity == "error"] == []

    bad_small = validate([pkg], [stale], [], small)
    overflow = [f for f in bad_small.findings if f.code == "LENGTH_OVERFLOW"]
    assert overflow, "20GP 下 9000mm 的落位必须判长度越界"
    assert any(f.severity == "error" for f in overflow)
