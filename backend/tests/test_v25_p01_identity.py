"""Phase 1 P0-1：每个物理包装件一个唯一身份。

任务要求：示例订单的 98 行必须得到 98 个物理包装件、98 个唯一身份；
``XY-7`` 行 97 / 105 与 ``ZY-64`` 行 92 / 93 各自保留；P 条件与颜色不得串号。

这一组测试锁定的是**身份契约**，不是装载率：

* ``physical_package_id`` 只由来源位置（文件#表#行#件序）决定，与列表顺序无关；
* ``cargo_id`` 是展示名，必须唯一，否则求解器会把两件当成一件；
* 同 CASE 但无合并单元格 → 两个包装件（行 92/93 就是这样丢的）；
* 同 CASE 且数量格被合并 → 一个外包装（示例订单的 ZZ-3 依赖这个）。
"""

from __future__ import annotations

import collections
import json
from pathlib import Path

import pytest

from app.services.loading.excel_engine import CargoItem, inspect_workbook, to_packages
from app.services.loading.manifest import CargoPackage, expand_packages
from app.services.loading.multi_container import _apply_constraints

ROOT = Path(__file__).resolve().parents[2]
WORKBOOK = ROOT / "samples" / "demo_order_c.xlsx"
PROFILE_PATH = Path(__file__).resolve().parents[1] / "app" / "resources" / "sample_customer_profile.json"
requires_sample = pytest.mark.skipif(
    not WORKBOOK.exists(), reason="示例样本不在仓库中"
)


def _profile() -> dict:
    return json.loads(PROFILE_PATH.read_text(encoding="utf-8"))


def _packages() -> list[CargoPackage]:
    preview = inspect_workbook(WORKBOOK.read_bytes(), WORKBOOK.name, None, None, None)
    return to_packages([CargoItem(**item) for item in preview["items"]], expand_quantity=True)


@requires_sample
def test_real_workbook_yields_98_packages_with_98_identities():
    preview = inspect_workbook(WORKBOOK.read_bytes(), WORKBOOK.name, None, None, None)
    assert preview["summary"]["item_count"] == 98, "98 行数据必须是 98 条货物记录"
    packages = _packages()
    assert len(packages) == 98
    assert len({p.physical_package_id for p in packages}) == 98
    assert len({p.cargo_id for p in packages}) == 98
    # 每个身份都能回到唯一的原始行
    rows = [int(p.physical_package_id.split("#")[2]) for p in packages]
    assert sorted(rows) == list(range(8, 106))


@requires_sample
def test_xy7_two_rows_keep_their_own_dimensions_weight_and_colour():
    packages = _packages()
    pair = [p for p in packages if p.case_id == "XY-7"]
    assert len(pair) == 2
    first, second = pair
    assert {int(p.physical_package_id.split("#")[2]) for p in pair} == {97, 105}
    # 行 97：1000x830x870 / 360 kg / 带 P / theme:7:0.8
    assert (first.length_mm, first.width_mm, first.height_mm) == (1000.0, 830.0, 870.0)
    assert first.planning_mass_kg == 360.0
    assert "双层" in (first.remarks or "")
    assert first.color_group == "theme:7:0.8"
    # 行 105：1030x960x920 / 825 kg / 无 P / 无底色
    assert (second.length_mm, second.width_mm, second.height_mm) == (1030.0, 960.0, 920.0)
    assert second.planning_mass_kg == 825.0
    assert not (second.remarks or "").strip()
    assert second.color_group is None


@requires_sample
def test_zy64_two_rows_are_two_packages():
    packages = _packages()
    pair = [p for p in packages if p.case_id == "ZY-64"]
    assert len(pair) == 2
    assert {int(p.physical_package_id.split("#")[2]) for p in pair} == {92, 93}
    assert len({p.physical_package_id for p in pair}) == 2
    assert sum(p.planning_mass_kg or 0 for p in pair) == 798.0


@requires_sample
def test_rules_and_colour_do_not_cross_talk_between_duplicate_ids():
    profile = _profile()
    packages = expand_packages(_packages())
    constrained, explanations, conflicts = _apply_constraints(packages, profile)
    assert not conflicts
    assert len(explanations) == len(constrained) == 98
    # 每条规则结果都挂在自己的物理身份上，没有两件共用一个条目
    assert len({e["entity_id"] for e in explanations}) == 98
    colours = collections.Counter(p.color_group for p in constrained)
    assert colours["theme:7:0.8"] == 28, "未登记色必须保持 28 件，不能被归进 WHITE"
    assert colours["WHITE"] == 42
    assert colours["PEACH"] == 28


@requires_sample
def test_p_sales_flag_lands_only_on_the_rows_that_declare_it():
    packages = _packages()
    with_p = [p for p in packages if "双层" in (p.remarks or "")]
    # 56 = ZY 51 + ZZ 3 + XY 2，全部为 1000x830x870。行 93 恢复后比 97 件口径多一件。
    assert len(with_p) == 56
    assert {(p.length_mm, p.width_mm, p.height_mm) for p in with_p} == {(1000.0, 830.0, 870.0)}
    # 行 97 带 P，行 105 不带：串号时这条会同时命中或同时落空
    by_row = {int(p.physical_package_id.split("#")[2]): p for p in packages}
    assert "双层" in (by_row[97].remarks or "")
    assert "双层" not in (by_row[105].remarks or "")


@requires_sample
def test_expansion_preserves_identity_and_never_reuses_an_id():
    packages = _packages()
    expanded = expand_packages(packages)
    assert len(expanded) == 98
    assert [p.physical_package_id for p in expanded] == [p.physical_package_id for p in packages]
    assert [p.cargo_id for p in expanded] == [p.cargo_id for p in packages]


def test_line_level_packages_expand_into_distinct_physical_ids():
    line = CargoPackage(
        cargo_id="A1", description="Box", package_type="Box", quantity=3, package_count=3,
        length_mm=1000, width_mm=800, height_mm=600,
        gross_weight_kg=100, net_weight_kg=90,
        physical_package_id="cargo.xlsx#Cargo#2#1",
    )
    expanded = expand_packages([line])
    assert len(expanded) == 3
    assert [p.cargo_id for p in expanded] == ["A1-1", "A1-2", "A1-3"]
    ids = [p.physical_package_id for p in expanded]
    assert len(set(ids)) == 3
    assert ids[0] == "cargo.xlsx#Cargo#2#1#1"
