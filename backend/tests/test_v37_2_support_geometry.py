"""V3.7.2 M3/M4 — 多箱联合承托的几何与支撑图测试。

分两种测试：
  · 纯几何：``support_geometry`` 算什么（接触并集、覆盖比例、重心、跨度）。
  · 端到端：把 placements 交给真正的 ``loading.validator.validate``，看它
    是否如实地放行/拒绝，以及支撑图重算之后上层货物会怎样。

刻意不做的事：不为了让用例通过去放宽覆盖阈值，也不把"几何撑住"写成
"承压合格"——后者只有 Validator 说了算。
"""

from __future__ import annotations

from app.services.loading.container_specs import get_profile
from app.services.loading.manifest import CargoPackage
from app.services.loading.solver import Placement
from app.services.loading.support_geometry import (
    analyze_support,
    find_support_cycles,
    union_area,
)
from app.services.loading.validator import validate
from app.services.simple_packing.plan_authority import recompute_supports

BOX = {"l": 1000.0, "w": 1000.0, "h": 800.0}


def coord(cid: str, x: float, y: float, z: float, l: float, w: float, h: float) -> dict:
    return {"cargo_id": cid, "x": x, "y": y, "z": z,
            "length_mm": l, "width_mm": w, "height_mm": h}


def pkg(cid: str, l: float, w: float, h: float, mass: float = 100.0, *,
        stackable_known: bool = True, stackable: bool = True,
        top_load: float | None = 500.0, layers: int | None = 3) -> CargoPackage:
    return CargoPackage(
        cargo_id=cid, description=cid, package_type="Box", quantity=1,
        package_count=1, length_mm=l, width_mm=w, height_mm=h,
        gross_weight_kg=mass, net_weight_kg=None, can_rotate_90=True,
        stackable=stackable, stackable_known=stackable_known,
        max_top_load_kg=top_load, max_stack_layers=layers,
    )


def place(cid: str, x: float, y: float, z: float, l: float, w: float, h: float,
          *, support: list[str] | None = None, tier: int = 0,
          mass: float = 100.0) -> Placement:
    return Placement(
        cargo_id=cid, x=x, y=y, z=z, length_mm=l, width_mm=w, height_mm=h,
        rotated=False, tier=tier, mass_basis="gross",
        gross_weight_kg=mass, planning_mass_kg=mass,
        support_below=list(support or []),
    )


def run(placements: list[Placement], packages: list[CargoPackage],
        constraints: dict | None = None):
    return validate(packages, placements, [], get_profile("20GP"),
                    constraints=constraints or {})


def codes(result) -> set[str]:
    return {f.code for f in result.findings if f.severity == "error"}


def warnings(result) -> set[str]:
    return {f.code for f in result.findings if f.severity == "warning"}


# ===========================================================================
# 10.1 场景一：A、B 同一层，C 放在两者顶部
# ===========================================================================
def test_three_box_joint_support_is_fully_covered():
    a = coord("A", 0, 0, 0, 1000, 1000, 800)
    b = coord("B", 1000, 0, 0, 1000, 1000, 800)
    c = coord("C", 0, 0, 800, 2000, 1000, 600)

    r = analyze_support(c, [a, b])
    assert r.verdict == "FULL"
    assert r.ratio == 1.0
    assert r.support_ids == ["A", "B"]
    assert r.center_supported is True
    assert r.max_gap_mm == 0.0


def test_joint_support_passes_the_real_validator():
    placements = [
        place("A", 0, 0, 0, 1000, 1000, 800),
        place("B", 1000, 0, 0, 1000, 1000, 800),
        place("C", 0, 0, 800, 2000, 1000, 600, support=["A", "B"], tier=1),
    ]
    packages = [pkg("A", 1000, 1000, 800), pkg("B", 1000, 1000, 800),
                pkg("C", 2000, 1000, 600)]
    result = run(placements, packages)
    assert "INSUFFICIENT_SUPPORT" not in codes(result)
    assert "CENTER_OF_MASS_UNSUPPORTED" not in codes(result)
    assert "SUPPORT_GAP" not in codes(result)


# ===========================================================================
# 10.1 场景二：A、B 之间有间隙，C 横跨
# ===========================================================================
def test_gap_between_supports_is_measured_not_ignored():
    a = coord("A", 0, 0, 0, 1000, 1000, 800)
    b = coord("B", 1600, 0, 0, 1000, 1000, 800)
    c = coord("C", 0, 0, 800, 2600, 1000, 600)

    r = analyze_support(c, [a, b])
    # 两段 1000 宽，中间 600 的缝 —— 并集 2000，不是 2600
    assert r.contact_area_mm2 == 2_000_000
    assert round(r.ratio, 3) == 0.769
    # 真正需要跨越的是那道 600 的缝，不是 y 方向的整宽
    assert r.max_gap_mm == 600
    # 重心在 x=1300，正好落在缝里
    assert r.center == (1300.0, 500.0)
    assert r.center_supported is False


def test_bridge_gap_is_flagged_by_the_validator():
    placements = [
        place("A", 0, 0, 0, 1000, 1000, 800),
        place("B", 1600, 0, 0, 1000, 1000, 800),
        place("C", 0, 0, 800, 2600, 1000, 600, support=["A", "B"], tier=1),
    ]
    packages = [pkg("A", 1000, 1000, 800), pkg("B", 1000, 1000, 800),
                pkg("C", 2600, 1000, 600)]
    result = run(placements, packages)
    # 覆盖不足与重心悬空都要出现；不能因为"有两个 support id"就放行
    assert "INSUFFICIENT_SUPPORT" in codes(result)
    assert "CENTER_OF_MASS_UNSUPPORTED" in codes(result)


def test_union_area_does_not_double_count_overlap():
    rects = [(0, 0, 1000, 1000), (500, 0, 1000, 1000)]
    assert union_area(rects) == 1_500_000


def test_overlapping_supports_do_not_inflate_coverage():
    """两件下层重叠 500mm，真实覆盖只有 1500×1000，不是 2000×1000。"""
    a = coord("A", 0, 0, 0, 1000, 1000, 800)
    b = coord("B", 500, 0, 0, 1000, 1000, 800)
    c = coord("C", 0, 0, 800, 2000, 1000, 600)
    r = analyze_support(c, [a, b])
    assert r.contact_area_mm2 == 1_500_000
    assert round(r.ratio, 3) == 0.75


# ===========================================================================
# 10.1 场景四：C 只极小接触 A，主要靠 B
# ===========================================================================
def test_tiny_contact_does_not_count_as_support():
    a = coord("A", 0, 0, 0, 100, 1000, 800)      # 只有 100 宽
    b = coord("B", 100, 0, 0, 1000, 1000, 800)
    c = coord("C", 0, 0, 800, 1100, 1000, 600)
    r = analyze_support(c, [a, b])
    assert r.support_ids == ["A", "B"]
    # 100/1100 ≈ 9% 来自 A —— 不能因为"有两个支撑 id"就说没问题
    a_patch = next(p for p in r.patches if p.cargo_id == "A")
    assert a_patch.area_mm2 == 100_000
    assert r.ratio == 1.0          # 合起来确实盖满了
    # 但单独看 A 的贡献极小，这份数据必须能被读者看到
    assert a_patch.area_mm2 / r.contact_area_mm2 < 0.1


# ===========================================================================
# 10.1 场景五：底面覆盖 A、B，但两者高度不同
# ===========================================================================
def test_height_mismatch_is_not_treated_as_coplanar():
    a = coord("A", 0, 0, 0, 1000, 1000, 800)
    b = coord("B", 1000, 0, 0, 1000, 1000, 700)   # 顶面 700，比 C 底面低 100
    c = coord("C", 0, 0, 800, 2000, 1000, 600)
    r = analyze_support(c, [a, b])
    assert r.verdict == "PARTIAL"
    assert r.support_ids == ["A"]
    assert len(r.height_mismatch) == 1
    assert r.height_mismatch[0]["cargo_id"] == "B"
    assert r.height_mismatch[0]["delta_mm"] == -100


def test_height_mismatch_is_reported_by_the_validator():
    placements = [
        place("A", 0, 0, 0, 1000, 1000, 800),
        place("B", 1000, 0, 0, 1000, 1000, 700),
        place("C", 0, 0, 800, 2000, 1000, 600, support=["A", "B"], tier=1),
    ]
    packages = [pkg("A", 1000, 1000, 800), pkg("B", 1000, 1000, 700),
                pkg("C", 2000, 1000, 600)]
    result = run(placements, packages)
    assert "SUPPORT_GAP" in codes(result)
    assert "SUPPORT_HEIGHT_MISMATCH" in warnings(result)


# ===========================================================================
# 10.2 多支撑：三件 / 四件 / 不对称
# ===========================================================================
def test_three_supports_cover_fully():
    lowers = [coord("A", 0, 0, 0, 1000, 1000, 800),
              coord("B", 1000, 0, 0, 1000, 1000, 800),
              coord("C1", 2000, 0, 0, 1000, 1000, 800)]
    upper = coord("T", 0, 0, 800, 3000, 1000, 600)
    r = analyze_support(upper, lowers)
    assert r.verdict == "FULL"
    assert r.support_ids == ["A", "B", "C1"]


def test_four_supports_in_two_rows():
    lowers = [coord("A", 0, 0, 0, 1000, 500, 800),
              coord("B", 1000, 0, 0, 1000, 500, 800),
              coord("C", 0, 500, 0, 1000, 500, 800),
              coord("D", 1000, 500, 0, 1000, 500, 800)]
    upper = coord("T", 0, 0, 800, 2000, 1000, 600)
    r = analyze_support(upper, lowers)
    assert r.verdict == "FULL"
    assert r.ratio == 1.0
    assert len(r.patches) == 4


def test_asymmetric_partial_coverage_reports_true_ratio():
    lowers = [coord("A", 0, 0, 0, 700, 1000, 800),
              coord("B", 700, 0, 0, 300, 1000, 800)]
    upper = coord("T", 0, 0, 800, 1200, 1000, 600)
    r = analyze_support(upper, lowers)
    assert round(r.ratio, 3) == 0.833
    # 重心 x=600 落在 A 的覆盖区内，所以重心这一项是通过的。
    # 真正的问题是右侧 200mm 悬空——这必须由覆盖比例抓出来，而不是靠重心。
    # 两个量各管一件事，不能用一个去替另一个。
    assert r.center == (600.0, 500.0)
    assert r.center_supported is True
    assert r.max_gap_mm == 200
    assert r.verdict == "PARTIAL"


# ===========================================================================
# 10.1 场景六：A、B 承托 C，C 上再放 D（多层）
# ===========================================================================
def test_multi_layer_support_chain_keeps_tiers():
    coords = [
        coord("A", 0, 0, 0, 1000, 1000, 800),
        coord("B", 1000, 0, 0, 1000, 1000, 800),
        coord("C", 0, 0, 800, 2000, 1000, 600),
        coord("D", 0, 0, 1400, 2000, 1000, 400),
    ]
    recompute_supports(coords)
    by = {c["cargo_id"]: c for c in coords}
    assert by["A"]["support_below"] == []
    assert by["B"]["support_below"] == []
    assert by["C"]["support_below"] == ["A", "B"]
    assert by["C"]["tier"] == 1
    assert by["D"]["support_below"] == ["C"]
    assert by["D"]["tier"] == 2
    # 支撑明细必须真的算出来，而不是只有 ID
    assert by["C"]["support_detail"]["verdict"] == "FULL"


def test_multi_layer_passes_validator():
    placements = [
        place("A", 0, 0, 0, 1000, 1000, 800),
        place("B", 1000, 0, 0, 1000, 1000, 800),
        place("C", 0, 0, 800, 2000, 1000, 600, support=["A", "B"], tier=1),
        place("D", 0, 0, 1400, 2000, 1000, 400, support=["C"], tier=2),
    ]
    packages = [pkg("A", 1000, 1000, 800), pkg("B", 1000, 1000, 800),
                pkg("C", 2000, 1000, 600), pkg("D", 2000, 1000, 400)]
    result = run(placements, packages)
    assert "INSUFFICIENT_SUPPORT" not in codes(result)
    assert "STACK_LAYERS_EXCEEDED" not in codes(result)


# ===========================================================================
# M4：移动下层货物 → 支撑图必须重算，上层不能留着过期引用
# ===========================================================================
def test_moving_a_support_recomputes_the_upper_support_set():
    coords = [
        coord("A", 0, 0, 0, 1000, 1000, 800),
        coord("B", 1000, 0, 0, 1000, 1000, 800),
        coord("C", 0, 0, 800, 2000, 1000, 600),
    ]
    recompute_supports(coords)
    assert {c["cargo_id"]: c for c in coords}["C"]["support_below"] == ["A", "B"]

    # 把 A 挪到别处（不再托着 C）
    coords[0]["x"] = 3000
    recompute_supports(coords)
    by = {c["cargo_id"]: c for c in coords}
    # 不能再指着 A；C 现在只有 B 托着，覆盖 50% —— 由 Validator 判不足
    assert by["C"]["support_below"] == ["B"]
    assert by["C"]["support_detail"]["verdict"] == "PARTIAL"

    result = run(
        [place("A", 3000, 0, 0, 1000, 1000, 800),
         place("B", 1000, 0, 0, 1000, 1000, 800),
         place("C", 0, 0, 800, 2000, 1000, 600, support=["B"], tier=1)],
        [pkg("A", 1000, 1000, 800), pkg("B", 1000, 1000, 800),
         pkg("C", 2000, 1000, 600)],
    )
    assert "INSUFFICIENT_SUPPORT" in codes(result)


def test_floating_package_is_still_rejected():
    placements = [place("C", 0, 0, 800, 2000, 1000, 600)]
    result = run(placements, [pkg("C", 2000, 1000, 600)])
    assert "FLOATING_PACKAGE" in codes(result)


# ===========================================================================
# 支撑图成环
# ===========================================================================
def test_support_cycle_is_detected():
    coords = [
        {"cargo_id": "A", "support_below": ["B"]},
        {"cargo_id": "B", "support_below": ["A"]},
    ]
    cycles = find_support_cycles(coords)
    assert cycles, "环形支撑必须被检出"
    assert set(cycles[0][:-1]) == {"A", "B"}


def test_acyclic_graph_has_no_cycles():
    coords = [
        {"cargo_id": "A", "support_below": []},
        {"cargo_id": "B", "support_below": []},
        {"cargo_id": "C", "support_below": ["A", "B"]},
        {"cargo_id": "D", "support_below": ["C"]},
    ]
    assert find_support_cycles(coords) == []


def test_cycle_is_reported_by_validator_with_support_below():
    placements = [
        place("A", 0, 0, 800, 1000, 1000, 800, support=["B"], tier=1),
        place("B", 0, 0, 1600, 1000, 1000, 800, support=["A"], tier=2),
    ]
    result = run(placements, [pkg("A", 1000, 1000, 800), pkg("B", 1000, 1000, 800)])
    assert "SUPPORT_CYCLE" in codes(result)
