"""Rule acceptance tests for the simple packing module.

Every case below maps to one line of the business specification; the docstring
says which.  The fixtures are synthetic on purpose so the arithmetic is visible,
and the last block runs a real packing list off disk so the parser-adapter path
is covered as well.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services.loading.solver import Placement
from app.services.simple_packing.models import SimplePackage, Node, Stack
from app.services.simple_packing.packing import solve_stacks
from app.services.simple_packing.service import (
    SolveOptions,
    _verify_geometry,
    build_packages,
    solve_packing,
)
from app.services.simple_packing.stacking import build_stacks

ROOT = Path(__file__).resolve().parents[2]
REAL_SAMPLE = ROOT / "samples" / "PL-示例贸易-2026036.xlsx"


def make(pid: str, length: float, width: float, height: float,
         weight: float | None, **kwargs) -> SimplePackage:
    return SimplePackage(
        package_id=pid,
        cargo_name=kwargs.pop("name", pid),
        quantity=kwargs.pop("quantity", 1),
        length_mm=length,
        width_mm=width,
        height_mm=height,
        weight_kg=weight,
        weight_semantics=kwargs.pop("weight_semantics", "gross"),
        weight_source=kwargs.pop("weight_source", "synthetic"),
        **kwargs,
    )


def _stack_of(result: dict, base_id: str) -> dict:
    for stack in result["stacks"]:
        if stack["base_package_id"] == base_id:
            return stack
    raise AssertionError(f"no stack with base {base_id}")


def _placement(result: dict, package_id: str) -> dict:
    for item in result["placements"]:
        if item["cargo_id"] == package_id:
            return item
    raise AssertionError(f"{package_id} was not placed")


# ---------------------------------------------------------------------------
# 1-3  one lower carries several uppers
# ---------------------------------------------------------------------------
def test_one_lower_carries_three_uppers():
    """测试要求 1：一件下层货物承托三件上层货物。"""
    packages = [make("BASE", 1000, 1000, 500, 100)]
    packages += [make(f"U{i}", 450, 450, 400, 30) for i in (1, 2, 3)]
    stacks, singles, leftover = build_stacks(packages, height_limit_mm=2250)
    assert len(stacks) == 1 and not singles and not leftover
    stack = stacks[0]
    assert stack.root.package.package_id == "BASE"
    assert [n.package.package_id for n in stack.root.children] == ["U1", "U2", "U3"]
    assert stack.upper_total_weight_kg == 90.0
    assert stack.height_mm == 900.0


def test_upper_packages_side_by_side_do_not_overlap():
    """测试要求 2：上层三件并排且互不重叠。"""
    packages = [make("BASE", 1000, 1000, 500, 100)]
    packages += [make(f"U{i}", 450, 450, 400, 30) for i in (1, 2, 3)]
    result = solve_packing(packages, "40GP")
    uppers = [_placement(result, f"U{i}") for i in (1, 2, 3)]
    for index, first in enumerate(uppers):
        for second in uppers[index + 1:]:
            overlap = (
                first["x"] < second["x"] + second["length_mm"] - 1e-6
                and first["x"] + first["length_mm"] > second["x"] + 1e-6
                and first["y"] < second["y"] + second["width_mm"] - 1e-6
                and first["y"] + first["width_mm"] > second["y"] + 1e-6
            )
            assert not overlap, f"{first['cargo_id']} 与 {second['cargo_id']} 投影重叠"
    assert result["verification"]["geometry_violations"] == []


def test_every_upper_is_fully_supported_by_the_lower():
    """测试要求 3：上层每件货物均在下层有效支撑范围内；完整支撑，不悬空。"""
    packages = [make("BASE", 1200, 900, 400, 180)]
    packages += [make(f"U{i}", 500, 400, 300, 40) for i in (1, 2, 3)]
    result = solve_packing(packages, "40GP")
    base = _placement(result, "BASE")
    for i in (1, 2, 3):
        upper = _placement(result, f"U{i}")
        assert upper["support_below"] == ["BASE"]
        assert upper["z"] == pytest.approx(base["z"] + base["height_mm"])
        assert upper["x"] >= base["x"] - 1e-6
        assert upper["y"] >= base["y"] - 1e-6
        assert upper["x"] + upper["length_mm"] <= base["x"] + base["length_mm"] + 1e-6
        assert upper["y"] + upper["width_mm"] <= base["y"] + base["width_mm"] + 1e-6
    assert _stack_of(result, "BASE")["support_ratio"] == 1.0


# ---------------------------------------------------------------------------
# 4-5  refusals that must not be papered over
# ---------------------------------------------------------------------------
def test_upper_larger_than_lower_is_refused():
    """测试要求 4：上层底面超过下层时拒绝。"""
    packages = [make("BASE", 500, 500, 500, 200), make("BIG", 600, 600, 400, 50)]
    stacks, _, _ = build_stacks(packages, height_limit_mm=2250)
    base_stack = next(s for s in stacks if s.root.package.package_id == "BASE")
    assert base_stack.root.children == []
    assert any(s.root.package.package_id == "BIG" for s in stacks)


def test_smaller_area_but_wrong_side_is_refused():
    """测试要求 5：上层底面积虽小，但长宽放不进时拒绝（不得只看面积）。"""
    # 1900*400 = 760,000 mm2 < 1,000,000 mm2 of the base, yet neither
    # orientation fits a 1000x1000 top.
    packages = [make("BASE", 1000, 1000, 500, 500), make("LONG", 1900, 400, 300, 40)]
    stacks, _, _ = build_stacks(packages, height_limit_mm=2250)
    base_stack = next(s for s in stacks if s.root.package.package_id == "BASE")
    assert base_stack.root.children == []


# ---------------------------------------------------------------------------
# 6-7  the 25 kg rule, exactly
# ---------------------------------------------------------------------------
def test_upper_total_equal_to_lower_is_allowed():
    """测试要求 6：上层总重等于下层重量时允许。"""
    packages = [make("BASE", 1000, 1000, 500, 100), make("U1", 1000, 1000, 400, 100)]
    stacks, _, _ = build_stacks(packages, height_limit_mm=2250)
    assert len(stacks) == 1
    assert stacks[0].weight_difference_kg == 0.0


def test_upper_total_lower_plus_25_is_allowed():
    """测试要求 7：上层总重比下层重 25 kg 时允许（绝对差，不是百分比）。"""
    packages = [make("BASE", 1000, 1000, 500, 100), make("U1", 900, 900, 400, 125)]
    stacks, _, _ = build_stacks(packages, height_limit_mm=2250)
    assert len(stacks) == 1
    assert stacks[0].root.package.package_id == "BASE"
    assert stacks[0].weight_difference_kg == 25.0
    assert stacks[0].min_weight_margin_kg == 0.0


def test_upper_total_lower_plus_25_01_is_refused():
    """测试要求 8：上层总重比下层重 25.01 kg 时拒绝。"""
    packages = [make("BASE", 1000, 1000, 500, 100), make("U1", 900, 900, 400, 125.01)]
    stacks, _, _ = build_stacks(packages, height_limit_mm=2250)
    base_stack = next(s for s in stacks if s.root.package.package_id == "BASE")
    assert base_stack.root.children == []
    assert len(stacks) == 2


def test_weight_refusal_carries_the_numbers():
    """拒绝必须能说明「差多少」——否则用户只看到两件货没叠在一起。"""
    packages = [make("BASE", 1000, 1000, 500, 100), make("U1", 900, 900, 400, 125.01)]
    result = solve_packing(packages, "40GP")
    assert len(result["stacking_rejections"]) == 1
    rejection = result["stacking_rejections"][0]
    assert rejection["code"] == "UPPER_LOAD_EXCEEDED"
    assert rejection["package_id"] == "U1"
    assert rejection["candidate_support"] == "BASE"
    assert rejection["upper_total_weight_kg"] == pytest.approx(125.01)
    assert rejection["limit_kg"] == pytest.approx(125.0)
    assert "STACKING_REJECTED_BY_WEIGHT" in {m["code"] for m in result["status"]["messages"]}


def test_three_upper_packages_accumulate_against_the_limit():
    """测试要求 8 的多件形态：三件合计 126 kg 对 100 kg 必须拒绝。

    A 40 + B 35 + C 45 = 120 kg -> 20 kg difference, allowed.  Adding a fourth
    package that would push the total past 125 kg must be refused instead of
    being accepted on the strength of each individual comparison.
    """
    base = make("BASE", 1000, 1000, 500, 100)
    ok = [base] + [make("A", 500, 500, 300, 40), make("B", 500, 500, 300, 35),
                   make("C", 500, 500, 300, 45)]
    stacks, _, _ = build_stacks(ok, height_limit_mm=2250)
    assert len(stacks) == 1
    assert stacks[0].weight_difference_kg == 20.0

    too_much = [base] + [make("A", 500, 500, 300, 40), make("B", 500, 500, 300, 35),
                         make("C", 500, 500, 300, 51)]
    stacks, _, _ = build_stacks(too_much, height_limit_mm=2250)
    base_stack = next(s for s in stacks if s.root.package.package_id == "BASE")
    assert base_stack.weight_difference_kg is not None
    assert base_stack.weight_difference_kg <= 25.0
    assert len(base_stack.root.children) == 2


# ---------------------------------------------------------------------------
# 8-9  cumulative load through several layers
# ---------------------------------------------------------------------------
def test_multi_layer_stack_accumulates_the_whole_chain():
    """测试要求 9：多层堆叠累计重量正确。

    800 kg 底座承托 400 kg 中层，中层再承托 400 kg 顶层：
    中层承受 400 <= 400+25；底座承受 800 <= 800+25。三层都成立。
    """
    packages = [make("A", 1000, 1000, 400, 800), make("B", 1000, 1000, 400, 400),
                make("C", 1000, 1000, 400, 400)]
    stacks, _, _ = build_stacks(packages, height_limit_mm=2250)
    assert len(stacks) == 1
    stack = stacks[0]
    nodes = {n.package.package_id: n for n in stack.root.walk()}
    assert nodes["A"].subtree_weight_kg == 800.0
    assert nodes["B"].subtree_weight_kg == 400.0
    assert nodes["C"].subtree_weight_kg == 0.0
    assert stack.height_mm == 1200.0
    for node in stack.root.walk():
        assert node.subtree_weight_kg <= (node.package.weight_kg or 0.0) + 25.0 + 1e-9


def test_chain_that_breaks_the_rule_above_is_not_built():
    """底座 300 kg 无法承受上方 600 kg —— 不能只比较最上面一层。"""
    packages = [make("A", 1000, 1000, 400, 300), make("B", 1000, 1000, 400, 300),
                make("C", 1000, 1000, 400, 300)]
    stacks, _, _ = build_stacks(packages, height_limit_mm=2250)
    for stack in stacks:
        for node in stack.root.walk():
            assert node.subtree_weight_kg <= (node.package.weight_kg or 0.0) + 25.0 + 1e-9


def test_upper_weight_is_never_counted_twice():
    """测试要求 10：重复统计上层重量时必须能被发现。"""
    base = make("BASE", 1000, 1000, 500, 300)
    uppers = [make(f"U{i}", 450, 450, 300, 60) for i in (1, 2, 3)]
    result = solve_packing([base] + uppers, "40GP")

    ids = [item["cargo_id"] for item in result["placements"]]
    assert sorted(ids) == sorted(["BASE", "U1", "U2", "U3"])
    stack = _stack_of(result, "BASE")
    assert stack["upper_total_weight_kg"] == pytest.approx(180.0)
    assert stack["weight_difference_kg"] == pytest.approx(-120.0)
    # And the independent check agrees with the builder.
    assert result["verification"]["weight_rule_violations"] == []


# ---------------------------------------------------------------------------
# 10-11  collisions
# ---------------------------------------------------------------------------
def test_overlapping_placements_are_detected_by_the_verifier():
    """测试要求 11：上层货物互相碰撞时拒绝（校验器不依赖求解器的自述）。"""
    from app.services.loading.container_specs import get_profile

    container = get_profile("40GP")
    a = Placement(cargo_id="A", x=0, y=0, z=0, length_mm=1000, width_mm=1000,
                  height_mm=500, rotated=False, tier=0, mass_basis="gross",
                  gross_weight_kg=100.0, planning_mass_kg=100.0)
    b = Placement(cargo_id="B", x=500, y=500, z=0, length_mm=1000, width_mm=1000,
                  height_mm=500, rotated=False, tier=0, mass_basis="gross",
                  gross_weight_kg=100.0, planning_mass_kg=100.0)
    violations = _verify_geometry([a, b], container, height_limit=2250)
    assert any(item["code"] == "OVERLAP" for item in violations)


def test_stack_footprints_never_overlap_each_other():
    """测试要求 12：整垛外包占位与其他垛不重叠。"""
    packages = []
    for index in range(12):
        packages.append(make(f"P{index}", 1100 + index * 20, 900, 600, 300))
    result = solve_packing(packages, "40GP", container_count=2)
    assert result["status"]["flags"]["GEOMETRY_FEASIBLE"] is True
    # Stacks in different containers may share coordinates; only stacks inside
    # the same box have to be disjoint.
    footprints = [
        (s["container_index"], s["placement"]["x"], s["placement"]["y"],
         s["stack_footprint_mm"][0], s["stack_footprint_mm"][1])
        for s in result["stacks"]
    ]
    for index, first in enumerate(footprints):
        for second in footprints[index + 1:]:
            if first[0] != second[0]:
                continue
            overlap = (
                first[1] < second[1] + second[3] - 1e-6
                and first[1] + first[3] > second[1] + 1e-6
                and first[2] < second[2] + second[4] - 1e-6
                and first[2] + first[4] > second[2] + 1e-6
            )
            assert not overlap


# ---------------------------------------------------------------------------
# 12-13  rotation and the box itself
# ---------------------------------------------------------------------------
def test_rotation_is_revalidated_against_the_real_width():
    """测试要求 13：旋转 90° 后重新验证几何尺寸。"""
    # 2000x3000 cannot sit across a 2350 mm box until it is turned.
    packages = [make("TURN", 2000, 3000, 500, 400)]
    result = solve_packing(packages, "20GP")
    assert result["summary"]["placed_packages"] == 1
    item = _placement(result, "TURN")
    assert item["rotated"] is True
    assert item["width_mm"] <= 2350
    assert result["verification"]["geometry_violations"] == []


def test_container_bounds_and_door_limits():
    """测试要求 14：柜体边界和门洞限制。"""
    too_wide = make("WIDE", 2350, 2350, 900, 200)
    too_tall = make("TALL", 1000, 1000, 2300, 200)
    result = solve_packing([too_wide, too_tall], "40GP")
    reasons = {item["package_id"]: item["reason"] for item in result["unplaced"]}
    assert reasons["WIDE"] == "TOO_WIDE_FOR_DOOR"
    assert reasons["TALL"] == "TOO_TALL"
    assert result["summary"]["placed_packages"] == 0
    assert result["status"]["primary"] == "INFEASIBLE"


def test_usable_height_is_the_smaller_of_internal_and_door_height():
    """20GP 门口 2250 < 内高 2350：堆码高度必须按 2250 判。"""
    result = solve_packing([make("A", 1000, 1000, 1000, 100),
                            make("B", 1000, 1000, 1000, 1000),
                            make("C", 1000, 1000, 1000, 1000)], "20GP")
    assert result["container"]["height_limit_mm"] == 2250
    for stack in result["stacks"]:
        assert stack["stack_height_mm"] <= 2250 + 1e-6


# ---------------------------------------------------------------------------
# 15  fill first, balance second
# ---------------------------------------------------------------------------
def test_fill_first_wins_over_a_prettier_balance():
    """测试要求 15：装满优先和重量平衡的候选比较。"""
    from app.services.loading.container_specs import get_profile

    packages = []
    for index in range(10):
        packages.append(make(f"H{index}", 1200, 1100, 700, 900))
    for index in range(6):
        packages.append(make(f"L{index}", 1200, 1100, 700, 120))
    stacks, singles, _ = build_stacks(packages, height_limit_mm=2250)

    best, summary = solve_stacks(stacks + singles, get_profile("20GP"), 2)
    counts = [item["placed_package_count"] for item in summary]
    assert best.placed_package_count == max(counts)
    # Among the variants that load the same number, the chosen one is the
    # best-balanced; that is the whole point of the tie-break.
    best_count = best.placed_package_count
    tied = [item for item in summary if item["placed_package_count"] == best_count]
    chosen = next(item for item in tied if item["selected"])
    assert chosen["balance_key"] == min(item["balance_key"] for item in tied)


def test_balanced_candidates_are_compared_not_thresholded():
    """没有业务重心容差时只报数值，不下「已平衡」结论。"""
    result = solve_packing([make("A", 1000, 1000, 800, 500),
                            make("B", 1000, 1000, 800, 500)], "40GP")
    assert result["status"]["balance"] == "BALANCE_THRESHOLD_UNSET"
    assert result["status"]["flags"]["WEIGHT_BALANCED"] is False
    balance = result["containers"][0]["balance"]
    assert balance["total_mass_kg"] == pytest.approx(1000.0)
    assert balance["left_mass_kg"] + balance["right_mass_kg"] == pytest.approx(1000.0, abs=1e-6)
    assert 0.0 <= balance["left_share"] <= 1.0


# ---------------------------------------------------------------------------
# 16  missing weight / unknown unit
# ---------------------------------------------------------------------------
def test_missing_weight_is_never_papered_over():
    """测试要求 16：缺重量或重量单位未知时不伪造通过结果。"""
    packages = [make("NORMAL", 1000, 1000, 800, 500),
                make("NOWEIGHT", 1000, 1000, 800, None,
                     weight_semantics="missing", weight_source=None)]
    result = solve_packing(packages, "40GP")
    assert result["status"]["flags"]["UNKNOWN_WEIGHT"] is True
    assert result["status"]["flags"]["WEIGHT_BALANCED"] is False
    assert result["status"]["balance"] == "UNKNOWN_WEIGHT"
    assert result["summary"]["unknown_weight_packages"] == 1
    assert result["summary"]["placed_weight_kg"] == pytest.approx(500.0)
    # The package without a weight is placed alone and carries nothing.
    stack = _stack_of(result, "NOWEIGHT")
    assert stack["upper_package_ids"] == []
    assert stack["total_weight_kg"] is None
    codes = {message["code"] for message in result["status"]["messages"]}
    assert "UNKNOWN_WEIGHT" in codes


def test_net_weight_only_is_reported_as_unverified():
    """只有净重时可参与试排，但不得宣称为正式毛重结论。"""
    packages = [make("NETONLY", 1000, 1000, 800, 400, weight_semantics="net")]
    result = solve_packing(packages, "40GP")
    assert result["status"]["flags"]["WEIGHT_BALANCED"] is False
    assert result["summary"]["unverified_weight_semantics_packages"] == 1
    assert "UNKNOWN_WEIGHT_SEMANTICS" in {m["code"] for m in result["status"]["messages"]}


def test_missing_dimension_is_refused_with_a_clear_reason():
    packages = [make("NODIM", 1000, None, 800, 400)]
    result = solve_packing(packages, "40GP")
    assert result["unplaced"][0]["reason"] == "MISSING_DIMENSION"
    assert result["status"]["primary"] == "INFEASIBLE"


# ---------------------------------------------------------------------------
# real workbook and synthetic workbook through the real parser
# ---------------------------------------------------------------------------
def test_real_excel_import_then_solve():
    """真实 Excel 导入测试：样例箱单 → cargo_adapter → 简易装箱。"""
    from app.services.loading import cargo_adapter

    buffer = REAL_SAMPLE.read_bytes()
    shipment = cargo_adapter.parse_document(buffer, REAL_SAMPLE.name)
    packages = build_packages(cargo_adapter.adapt_packages(shipment))
    assert len(packages) > 10

    result = solve_packing(packages, "40GP", container_count=2)
    assert result["summary"]["total_packages"] == len(packages)
    assert result["summary"]["placed_packages"] + result["summary"]["unplaced_packages"] == len(packages)
    assert result["summary"]["unknown_weight_packages"] == 0
    assert result["verification"]["geometry_violations"] == []
    assert result["verification"]["weight_rule_violations"] == []
    assert result["views"]["top"].startswith("<svg")
    # Every physical package appears exactly once.
    ids = [item["cargo_id"] for item in result["placements"]]
    assert len(ids) == len(set(ids))


def test_synthetic_workbook_imports_with_per_package_weights(tmp_path):
    """可复现的合成工作簿：每件毛重明确，导入后能完整装柜。"""
    import openpyxl

    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "装箱清单"
    sheet.append(["序号", "品名", "件数", "长(mm)", "宽(mm)", "高(mm)", "毛重(kg)", "可堆码"])
    rows = [
        (1, "纸箱 A", 1, 1000, 800, 600, 120, "是"),
        (2, "纸箱 B", 1, 1000, 800, 600, 120, "是"),
        (3, "纸箱 C", 1, 1000, 800, 600, 120, "是"),
        (4, "纸箱 D", 1, 1000, 800, 600, 120, "是"),
    ]
    for row in rows:
        sheet.append(list(row))
    path = tmp_path / "simple_synthetic.xlsx"
    workbook.save(path)

    from app.services.loading import cargo_adapter

    buffer = path.read_bytes()
    shipment = cargo_adapter.parse_document(buffer, path.name)
    packages = build_packages(cargo_adapter.adapt_packages(shipment))
    assert len(packages) == 4

    result = solve_packing(packages, "20GP")
    assert result["summary"]["placed_packages"] == 4
    assert result["status"]["fill"] == "FILL_COMPLETE"
    assert result["summary"]["placed_weight_kg"] == pytest.approx(480.0)


# ---------------------------------------------------------------------------
# flat (single-layer) layout option
# ---------------------------------------------------------------------------
def test_flat_layout_places_every_package_on_the_floor():
    """平铺模式不得产生第二层，也不得把一件放进另一件的顶面。"""
    packages = [
        make("A", 1000, 800, 600, 120),
        make("B", 900, 700, 500, 80),
        make("C", 600, 500, 400, 40),
    ]
    result = solve_packing(packages, "40GP", options=SolveOptions(layout_mode="flat"))
    assert result["layout_mode"] == "flat"
    assert result["summary"]["max_layer_count"] == 1
    assert result["summary"]["multi_package_stack_count"] == 0
    assert result["summary"]["placed_packages"] == 3
    assert all(item["z"] == 0 for item in result["placements"])
    assert not result["stacking_rejections"]


def test_flat_layout_reports_the_floor_area_ceiling():
    """底面积装不下时如实说明，不把求解器的选择说成排布失败。"""
    packages = [
        make("BIG1", 5800, 2300, 300, 2000),
        make("BIG2", 5800, 2300, 300, 2000),
    ]
    result = solve_packing(packages, "20GP", options=SolveOptions(layout_mode="flat"))
    floor = result["floor_diagnosis"]
    assert floor["floor_area_exceeded"] is True
    assert floor["required_floor_m2"] == pytest.approx(26.68, abs=0.01)
    assert floor["available_floor_m2"] < floor["required_floor_m2"]
    assert "FLAT_FLOOR_AREA_LIMIT" in {m["code"] for m in result["status"]["messages"]}
    assert result["summary"]["unplaced_packages"] == 1
    assert all(reason["reason"] == "NO_SPACE" for reason in result["unplaced"])
    assert not result["verification"]["geometry_violations"]


def test_flat_layout_does_not_change_the_default_stack_mode():
    """默认值仍是成垛叠放；新选项不能悄悄改动旧行为。"""
    packages = [make("BASE", 1000, 1000, 500, 100),
                make("TOP", 900, 900, 400, 60)]
    stacked = solve_packing(packages, "40GP")
    flat = solve_packing(packages, "40GP", options=SolveOptions(layout_mode="flat"))
    assert stacked["layout_mode"] == "stack"
    assert stacked["summary"]["multi_package_stack_count"] == 1
    assert flat["summary"]["multi_package_stack_count"] == 0
    assert stacked["summary"]["placed_packages"] == flat["summary"]["placed_packages"] == 2


# ---------------------------------------------------------------------------
# layer (floor-first multi-layer) layout option
# ---------------------------------------------------------------------------
def _floor_full_cargo():
    """20GP 地板刚好被 4 个大件铺满，另有 12 件轻小件需要叠放。"""
    packages = [make(f"F{i}", 2800, 1100, 600, 300) for i in range(4)]
    packages += [make(f"T{i}", 500, 450, 300, 30) for i in range(12)]
    return packages


def test_layer_layout_fills_floor_then_builds_upwards():
    """分层满铺：先铺地板，放不下的才逐层叠放，兼顾地板率与多层。"""
    packages = _floor_full_cargo()
    result = solve_packing(packages, "20GP", options=SolveOptions(layout_mode="layer"))
    assert result["layout_mode"] == "layer"
    assert result["summary"]["placed_packages"] == len(packages)
    assert result["summary"]["max_layer_count"] >= 2
    # Exactly the four big pieces occupy the floor; the 12 light ones sit on top.
    ground = [item for item in result["placements"] if item["tier"] == 0]
    assert len(ground) == 4
    stacked = [item for item in result["placements"] if item["support_below"]]
    assert len(stacked) == 12
    assert result["verification"]["geometry_violations"] == []
    assert result["verification"]["weight_rule_violations"] == []
    assert result["status"]["flags"]["LAYER_LAYOUT"] is True


def test_layer_layout_beats_flat_when_floor_area_is_insufficient():
    """地板面积不足时，分层满铺保持同样地板率并把剩余货物全叠上去。"""
    packages = _floor_full_cargo()
    flat = solve_packing(packages, "20GP", options=SolveOptions(layout_mode="flat"))
    layer = solve_packing(packages, "20GP", options=SolveOptions(layout_mode="layer"))
    assert flat["summary"]["placed_packages"] == 4
    assert layer["summary"]["placed_packages"] == len(packages)
    assert layer["summary"]["max_layer_count"] >= 2
    # Same floor coverage: the advantage comes from stacking, not from a
    # different ground footprint.
    assert layer["summary"]["floor_utilization"] == pytest.approx(
        flat["summary"]["floor_utilization"], abs=1e-6)
    assert layer["verification"]["geometry_violations"] == []
    assert layer["verification"]["weight_rule_violations"] == []


def test_layer_layout_obeys_the_25kg_rule_and_full_support():
    """分层叠放不放宽任何规则：完整承托 + 上方累计 ≤ 自重 + 25 kg。"""
    # BASE 300 kg may carry at most 325 kg above it; three 100 kg pieces total
    # 300 kg, so stacking all three is legal under the 25 kg rule.
    packages = [make("BASE", 1200, 1000, 400, 300)]
    packages += [make(f"U{i}", 500, 450, 300, 100) for i in range(3)]
    result = solve_packing(packages, "20GP", options=SolveOptions(layout_mode="layer"))
    # 20GP floor can hold all 4, so layer keeps them on the floor -- still legal.
    # Force stacking by shrinking the floor via container overrides.
    override = {"internal_length_mm": 1400, "internal_width_mm": 1100,
                "door_width_mm": 1100}
    result = solve_packing(packages, "20GP", options=SolveOptions(
        layout_mode="layer", container_overrides=override))
    assert result["summary"]["placed_packages"] == len(packages)
    base = _placement(result, "BASE")
    uppers = []
    for i in range(3):
        upper = _placement(result, f"U{i}")
        uppers.append(upper)
        assert upper["support_below"] == ["BASE"]
        assert upper["z"] == pytest.approx(base["z"] + base["height_mm"])
        assert upper["x"] >= base["x"] - 1e-6
        assert upper["y"] >= base["y"] - 1e-6
        assert upper["x"] + upper["length_mm"] <= base["x"] + base["length_mm"] + 1e-6
        assert upper["y"] + upper["width_mm"] <= base["y"] + base["width_mm"] + 1e-6
    # Three 100 kg pieces = 300 kg above a 300 kg base -> difference 0 <= 25.
    assert _stack_of(result, "BASE")["upper_total_weight_kg"] == pytest.approx(300.0)
    assert result["verification"]["weight_rule_violations"] == []


def test_layer_layout_reports_floor_area_as_info_not_a_failure():
    """分层模式下底面积超过柜底是预期情况，不作为失败警告。"""
    packages = [make(f"P{i}", 3000, 2200, 400, 500) for i in range(3)]
    result = solve_packing(packages, "20GP", options=SolveOptions(layout_mode="layer"))
    assert result["floor_diagnosis"]["mode"] == "layer"
    assert result["floor_diagnosis"]["floor_area_exceeded"] is True
    codes = {m["code"] for m in result["status"]["messages"]}
    assert "LAYER_FLOOR_FIRST" in codes
    entry = next(m for m in result["status"]["messages"] if m["code"] == "LAYER_FLOOR_FIRST")
    assert entry["level"] == "info"


def test_layer_layout_does_not_change_other_modes():
    """新增选项不影响 stack / flat 的既有结果。"""
    packages = [make("BASE", 1000, 1000, 500, 100),
                make("TOP", 900, 900, 400, 60)]
    base = solve_packing(packages, "40GP")
    flat = solve_packing(packages, "40GP", options=SolveOptions(layout_mode="flat"))
    layer = solve_packing(packages, "40GP", options=SolveOptions(layout_mode="layer"))
    assert base["layout_mode"] == "stack" and flat["layout_mode"] == "flat"
    assert layer["layout_mode"] == "layer"
    for result in (base, flat, layer):
        assert result["summary"]["placed_packages"] == 2
        assert result["verification"]["geometry_violations"] == []


# ---------------------------------------------------------------------------
# 共同承压分层满铺 + 件序号命名
# ---------------------------------------------------------------------------
def _shared_overrides() -> dict:
    """A 1000×2200 mm box: two 1000×1100 bases fill the floor exactly."""
    return {
        "internal_length_mm": 1000,
        "internal_width_mm": 2200,
        "internal_height_mm": 2350,
        "door_width_mm": 1000,
        "door_height_mm": 2250,
    }


def _shared_fixture() -> list[SimplePackage]:
    # Four tiny cartons keep the median footprint low so the 2100×1000 upper
    # piece is classified as a "large base" by the solver's own threshold.
    return [
        make("A", 1000, 1100, 500, 1000),
        make("B", 1000, 1100, 500, 1000),
        make("TINY1", 100, 100, 100, 1),
        make("TINY2", 100, 100, 100, 1),
        make("TINY3", 100, 100, 100, 1),
        make("TINY4", 100, 100, 100, 1),
        make("UPPER", 1000, 2100, 400, 200),
    ]


def test_shared_bridge_splits_weight_by_contact_area():
    """共同承压：两件同高顶面并集完整承托，重量按接触面积分摊。"""
    result = solve_packing(
        _shared_fixture(), "20GP", 1,
        options=SolveOptions(layout_mode="shared",
                             container_overrides=_shared_overrides(),
                             include_views=False),
    )
    assert result["layout_mode"] == "shared"
    assert len(result["shared_loads"]) == 1
    bridge = result["shared_loads"][0]
    assert bridge["package_id"] == "UPPER"
    assert bridge["placement"]["z"] == 500
    supports = {item["package_id"]: item for item in bridge["support_split"]}
    assert set(supports) == {"A", "B"}
    # A carries 1100×1000, B carries 1000×1000 of the 2100×1000 underside.
    assert supports["A"]["contact_m2"] == pytest.approx(1.1)
    assert supports["B"]["contact_m2"] == pytest.approx(1.0)
    assert supports["A"]["share_kg"] == pytest.approx(200 * 1.1 / 2.1, abs=0.01)
    assert supports["B"]["share_kg"] == pytest.approx(200 * 1.0 / 2.1, abs=0.01)
    assert supports["A"]["share_kg"] + supports["B"]["share_kg"] == pytest.approx(200)
    assert result["verification"]["geometry_violations"] == []
    assert result["verification"]["weight_rule_violations"] == []
    assert result["status"]["flags"]["SHARED_LOAD"] is True
    assert result["status"]["primary"] == "CONDITIONAL"
    codes = {item["code"] for item in result["status"]["messages"]}
    assert "SHARED_LOAD_NEEDS_CONFIRMATION" in codes


def test_shared_bridge_never_spans_an_empty_gap():
    """共同承压：承托面之间有空隙时不得跨空承托。"""
    from app.services.simple_packing.shared_packing import _union_covers
    from app.services.simple_packing.stacking import Rect

    a = Rect(0, 0, 1000, 1000)
    b = Rect(1200, 0, 1000, 1000)
    covered, contacts = _union_covers([a, b], 0, 0, 2200, 1000)
    assert covered is False
    assert contacts[0] == pytest.approx(1_000_000)
    assert contacts[1] == pytest.approx(1_000_000)

    touching = Rect(1000, 0, 1000, 1000)
    covered, contacts = _union_covers([a, touching], 0, 0, 2000, 1000)
    assert covered is True
    assert contacts == [pytest.approx(1_000_000), pytest.approx(1_000_000)]


def test_shared_mode_does_not_change_other_modes():
    """新增模式不影响 stack / flat / layer 的既有结果。"""
    packages = [make("BASE", 1000, 1000, 500, 100),
                make("TOP", 900, 900, 400, 60)]
    base = solve_packing(packages, "40GP")
    shared = solve_packing(packages, "40GP", options=SolveOptions(layout_mode="shared"))
    assert base["layout_mode"] == "stack"
    assert shared["layout_mode"] == "shared"
    assert shared["shared_loads"] == []
    assert shared["summary"]["placed_packages"] == base["summary"]["placed_packages"] == 2


def test_row_placeholders_are_labelled_by_piece_number():
    """R12/R13 这类行号占位符按件序号显示为第8件/第9件，原行号保留溯源。"""
    raw = []
    for excel_row in range(5, 14):  # 9 boxes on sheet rows 5..13
        raw.append({
            "package_id": f"ROW{excel_row}",
            "cargo_name": f"ROW{excel_row}",
            "length_mm": 800, "width_mm": 600, "height_mm": 400,
            "weight_kg": 100, "weight_semantics": "gross",
            "source_refs": [{"sheet": "Sheet2", "row": excel_row}],
        })
    packages = build_packages(raw)
    assert [p.package_id for p in packages] == [
        f"第{index}件" for index in range(1, 10)
    ]
    eighth = packages[7]
    ninth = packages[8]
    assert eighth.package_id == "第8件"
    assert eighth.source_refs[-1]["relabelled_from"] == "ROW12"
    assert eighth.source_refs[-1]["row"] == 12
    assert ninth.package_id == "第9件"
    assert ninth.source_refs[-1]["relabelled_from"] == "ROW13"


def test_shared_bridge_works_with_only_three_packages():
    """小样本：两底座一件桥接货也应触发共同承压，不能因排序阈值漏掉。"""
    packages = [
        make("BASE1", 1000, 1100, 500, 1000),
        make("BASE2", 1000, 1100, 500, 1000),
        make("DECK", 1000, 2100, 400, 200),
    ]
    result = solve_packing(
        packages, "20GP", 1,
        options=SolveOptions(layout_mode="shared",
                             container_overrides=_shared_overrides(),
                             include_views=False),
    )
    assert result["summary"]["placed_packages"] == 3
    assert len(result["shared_loads"]) == 1
    assert result["shared_loads"][0]["package_id"] == "DECK"
    assert result["verification"]["geometry_violations"] == []
    assert result["verification"]["weight_rule_violations"] == []


# ---------------------------------------------------------------------------
# V3.0 Gate 1A + Gate 1B: independent shared-load verification & safety states
# ---------------------------------------------------------------------------
from app.services.loading.container_specs import get_profile
from app.services.simple_packing.service import (
    recompute_shared_bearing,
    _load_limit,
    _verify_weight_rule,
)
from app.services.simple_packing.shared_packing import SharedLoad, SharedSupport


def _mkplace(cid, x, y, z, length, width, height, mass, parents=None):
    """A final Placement with explicit world coordinates and support links."""
    return Placement(
        cargo_id=cid, x=x, y=y, z=z,
        length_mm=length, width_mm=width, height_mm=height,
        rotated=False, tier=int(z > 0), mass_basis="gross",
        gross_weight_kg=mass, planning_mass_kg=mass,
        support_below=list(parents or []),
    )


def _mkbridge(cid):
    """A solver SharedLoad shell; only its package_id is trusted by Gate 1A."""
    return SharedLoad(package_id=cid, z_mm=0, length_mm=0, width_mm=0,
                      height_mm=0, rotated=False, x=0, y=0,
                      supports=[SharedSupport("__placeholder__", 0, 0)])


def _bearing(placements, bridges, packages=None):
    by_id = {p.cargo_id: p for p in placements}
    return recompute_shared_bearing(
        bridges, by_id, packages or {}, get_profile("20GP"), 2250.0)


def test_gate1a_single_supporter_carries_two_uppers_cumulatively():
    """单一承托件：上方两件累计 30kg ≤ 自重100+25，验证器应放行为无违规。"""
    pl = [
        _mkplace("BASE", 0, 0, 0, 1000, 1000, 500, 100),
        _mkplace("U1", 0, 0, 500, 400, 400, 200, 20, parents=["BASE"]),
        _mkplace("U2", 500, 0, 500, 400, 400, 200, 10, parents=["BASE"]),
    ]
    # ordinary stack load is checked by _verify_weight_rule, not the shared one
    from app.services.simple_packing.models import Node, Stack
    root = Node(package=make("BASE", 1000, 1000, 500, 100))
    root.children = [
        Node(package=make("U1", 400, 400, 200, 20), z=500),
        Node(package=make("U2", 400, 400, 200, 10), z=500),
    ]
    st = Stack("S1", root, 1000, 1000, 700, 130, "declared_stackable")
    assert _verify_weight_rule([type("PS", (), {"stack": st})()]) == []


def test_gate1a_cumulative_existing_load_plus_new_share_is_counted():
    """已有载荷 + 新增分摊叠加：承托件顶上已有 700kg，再分摊 200kg → 超限。"""
    # Two supporters level at z=500; bridge 1000x2000 above, weight 400kg.
    # Supporter A already carries a 700 kg ordinary child, so its ceiling is
    # 100+25=125 and it must fail once the 200 kg share is added.
    pl = [
        _mkplace("A", 0, 0, 0, 1000, 1000, 500, 100),
        _mkplace("B", 1000, 0, 0, 1000, 1000, 500, 100),
        _mkplace("LOAD", 0, 0, 500, 800, 800, 200, 700, parents=["A"]),
        # 2000 along x spans A(x0-1000) and B(x1000-2000); 1000 along y.
        _mkplace("BR", 0, 0, 700, 2000, 1000, 200, 400, parents=["A", "B"]),
    ]
    bridges = [_mkbridge("BR")]
    violations, audit = _bearing(pl, bridges)
    codes = {(v["code"], v.get("package_id")) for v in violations}
    # A: already 700 + share 200 = 900 >> 125 -> breach; B: share 200 > 125 too
    assert ("SHARED_UPPER_LOAD_EXCEEDED", "A") in codes
    a_row = next(r for r in audit if r["support_id"] == "A" and r["bridge_id"] == "BR")
    assert a_row["already_carried_kg"] == pytest.approx(700)
    assert a_row["allocated_share_kg"] == pytest.approx(200)
    assert a_row["total_on_support_kg"] == pytest.approx(900)


def test_gate1a_multi_supporter_area_split_recomputed_from_coordinates():
    """多件共同承托：接触面积与分摊从最终坐标重算，不信任 solver 的 share。"""
    # A 1000x1100, B 1000x1000; bridge 1000x2100 spanning both, weight 210kg.
    pl = [
        _mkplace("A", 0, 0, 0, 1000, 1100, 500, 1000),
        _mkplace("B", 0, 1100, 0, 1000, 1000, 500, 1000),
        _mkplace("BR", 0, 0, 500, 1000, 2100, 200, 210, parents=["A", "B"]),
    ]
    # Deliberately WRONG solver bookkeeping: share 999 for A.
    wrong = SharedLoad("BR", 500, 1000, 2100, 200, False, 0, 0,
                       supports=[SharedSupport("A", 1e6, 999),
                                 SharedSupport("B", 1e6, 999)])
    violations, audit = _bearing(pl, [wrong])
    assert not [v for v in violations if v["code"] == "SHARED_UPPER_LOAD_EXCEEDED"]
    a = next(r for r in audit if r["support_id"] == "A")
    b = next(r for r in audit if r["support_id"] == "B")
    # true areas 1.1 / 1.0 m² -> shares 110 / 100 kg (not 999)
    assert a["allocated_share_kg"] == pytest.approx(110, abs=0.5)
    assert b["allocated_share_kg"] == pytest.approx(100, abs=0.5)
    assert a["allocated_share_kg"] + b["allocated_share_kg"] == pytest.approx(210, abs=0.5)


def test_gate1a_declared_top_load_overload_detected():
    """声明顶载超限：自重1000+25=1025，但声明顶载 400 更严 → 400 超限判违规。"""
    pl = [
        _mkplace("A", 0, 0, 0, 1000, 1000, 500, 1000),
        _mkplace("B", 1000, 0, 0, 1000, 1000, 500, 1000),
        _mkplace("BR", 0, 0, 500, 2000, 1000, 200, 1000, parents=["A", "B"]),
    ]
    packages = {"A": make("A", 1000, 1000, 500, 1000, declared_top_load_kg=400)}
    violations, audit = _bearing(pl, [_mkbridge("BR")], packages)
    v = [x for x in violations if x["code"] == "SHARED_UPPER_LOAD_EXCEEDED"
         and x.get("package_id") == "A"]
    assert len(v) == 1
    assert v[0]["declared_is_binding"] is True
    assert v[0]["limit_kg"] == pytest.approx(400)
    assert v[0]["upper_total_weight_kg"] == pytest.approx(500)  # 1000 split half/half
    a = next(r for r in audit if r["support_id"] == "A")
    assert a["declared_is_binding"] is True
    assert a["limit_kg"] == pytest.approx(400)


def test_gate1a_non_contiguous_support_faces_rejected():
    """支撑区域不连续：两承托面之间有 100mm 缝隙 → 判不连续。"""
    pl = [
        _mkplace("A", 0, 0, 0, 1000, 1000, 500, 1000),
        _mkplace("B", 1100, 0, 0, 1000, 1000, 500, 1000),  # gap 100 mm
        _mkplace("BR", 0, 0, 500, 2100, 1000, 200, 100, parents=["A", "B"]),
    ]
    violations, _ = _bearing(pl, [_mkbridge("BR")])
    assert any(v["code"] == "SHARED_SUPPORT_NOT_CONTIGUOUS" for v in violations)
    assert any(v["code"] in ("SHARED_SUPPORT_INCOMPLETE",) for v in violations)


def test_gate1a_exact_25kg_allowed_and_25_01_refused():
    """25.00kg 允许 / 25.01kg 拒绝（绝对差，边界不四舍五入）。"""
    assert _load_limit(100.0, None)[0] == pytest.approx(125.0)
    # Base weight 10 -> ceiling 35. Upper exactly 35.00 allowed; 35.01 refused.
    def stack_with_upper(upper_w):
        root = Node(package=make("BASE", 1000, 1000, 500, 10))
        root.children = [Node(package=make("U", 400, 400, 200, upper_w), z=500)]
        st = Stack("S1", root, 1000, 1000, 700, 10 + upper_w, "declared_stackable")
        return type("PS", (), {"stack": st})()
    assert _verify_weight_rule([stack_with_upper(35.00)]) == []
    assert any(v["code"] == "UPPER_LOAD_EXCEEDED"
               for v in _verify_weight_rule([stack_with_upper(35.01)]))


def test_gate1a_missing_declared_top_load_keeps_conditional():
    """缺少声明顶载：support_audit 标记 declared_top_load_kg=None，状态保持条件性。"""
    packages = [
        make("A", 1000, 1100, 500, 1000),
        make("B", 1000, 1100, 500, 1000),
        make("BR", 1000, 2100, 400, 200),  # no declared_top_load_kg
    ]
    result = solve_packing(
        packages, "20GP", 1,
        options=SolveOptions(layout_mode="shared",
                             container_overrides=_shared_overrides(),
                             include_views=False),
    )
    assert result["shared_loads"]
    assert result["status"]["safety"]["code"] == "CONDITIONAL"
    assert result["status"]["safety"]["supports_declared_top_load"] is False
    assert "TOP_LOAD_UNVERIFIED" in result["status"]["safety"]["needs_confirmation_codes"]


def test_gate1a_verifier_and_solver_agree_on_clean_plan():
    """求解器与独立验证器口径一致：干净方案两者均无违规，audit 分摊求和=自重。"""
    result = solve_packing(
        _shared_fixture(), "20GP", 1,
        options=SolveOptions(layout_mode="shared",
                             container_overrides=_shared_overrides(),
                             include_views=False),
    )
    assert not result["verification"]["shared_load_violations"]
    assert not result["verification"]["hard_rule_violations"]
    audit = result["verification"]["support_audit"]
    by_bridge = {}
    for row in audit:
        by_bridge.setdefault(row["bridge_id"], []).append(row["allocated_share_kg"])
    for shares in by_bridge.values():
        assert sum(shares) == pytest.approx(200, abs=0.5)  # UPPER weight 200kg


def test_gate1b_four_state_safety_verdicts():
    """四态：几何不合格 / 硬性规则不合格 / 条件性 / 静态规则通过。"""
    from app.services.simple_packing import rules
    assert rules.SAFETY_GEOMETRY_FAILED == "GEOMETRY_FAILED"
    assert rules.SAFETY_HARD_RULE_FAILED == "HARD_RULE_FAILED"
    assert rules.SAFETY_CONDITIONAL == "CONDITIONAL"
    assert rules.SAFETY_STATIC_PASS == "STATIC_RULES_PASS"
    # a plain two-package stack with no shared load and known gross weight,
    # inside the box, no unplaced -> static rules pass
    result = solve_packing(
        [make("BASE", 1000, 1000, 500, 500),
         make("TOP", 800, 800, 300, 20)], "20GP", 1,
        options=SolveOptions(include_views=False))
    assert result["status"]["safety"]["code"] in (
        "STATIC_RULES_PASS", "CONDITIONAL")
    assert "label" in result["status"]["safety"]


def test_gate1b_legacy_history_sample_regression():
    """历史样例回归：真实 Excel 解析后求解，四态字段与原字段并存不冲突。"""
    from app.services.loading import cargo_adapter
    sh = cargo_adapter.parse_document(REAL_SAMPLE.read_bytes(), REAL_SAMPLE.name)
    pk = build_packages(cargo_adapter.adapt_packages(sh))
    result = solve_packing(pk, "40GP", 1, options=SolveOptions(include_views=False))
    assert result["status"]["primary"] in ("GEOMETRY_FEASIBLE", "CONDITIONAL", "INFEASIBLE")
    assert result["status"]["safety"]["code"] in (
        "GEOMETRY_FAILED", "HARD_RULE_FAILED", "CONDITIONAL", "STATIC_RULES_PASS")
    assert "geometry_violations" in result["verification"]  # legacy field intact
