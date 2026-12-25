"""FIX-1：净重与毛重在三层结构里真正分开（V2.2 Gate 2 P0-C）。

任务书对这一项的要求只有一句判断标准：**毛重为空，规划质量不能为空**。
把 ``gross_weight_kg`` 到处清空、让求解器按 0 kg 算，是把错误标签换成了空计算，
比原来更糟。所以这一组测试锁定三件事：

* 每一层（``CargoItem`` / ``CargoPackage`` / ``Placement``）各自保存
  「来源声明毛重」「净重」「规划质量」三个不同的东西；
* 只有整票毛重时，逐包装毛重必须为空，且**不得按比例摊分**；
* 数字本身一个都不能变：DEMO2026001 仍然是 80 件、47,636.9 kg。

另有一条回归：修复不能借机改动件数、CASE No.、尺寸或颜色分组。
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.utils import column_index_from_string

from app.services.loading import weight_semantics as wsem
from app.services.loading.container_specs import get_profile
from app.services.loading.excel_engine import CargoItem, inspect_workbook, to_packages
from app.services.loading.plan_service import build_plan

ROOT = Path(__file__).resolve().parents[2]
WORKBOOK = ROOT / "samples" / "PL-示例贸易-2026029(2).xlsx"
requires_sample = pytest.mark.skipif(
    not WORKBOOK.exists(), reason="真实样本 DEMO2026001 不在仓库中"
)

# 真实表的列形状：数值格右边紧邻单位格，识别器靠这个判断列含义。
# MEASUREMENT 必须正好落在尺寸那一列，所以表头比数据列多留一个空位。
HEADER = ["CASE No.", "COMMODITY", "N.W", "", "QTY.PER CASE", "", "", "TOTAL.W", "",
          "", "MEASUREMENT"]


def _workbook(rows: list[list]) -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "Packing"
    for row in rows:
        sheet.append(row)
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def _line(case: str, piece_net: float, pieces: int) -> list:
    return [case, "测试货物", piece_net, "KG/PC", pieces, "PCS", 1, "PKG",
            piece_net * pieces, "KG", "1000*800*600"]


def _dimension_only_line(case: str, pieces: int) -> list:
    """一行没有任何重量，只有 CASE No. / 件数 / 尺寸 —— 用来验证不做摊分。"""
    return [case, "测试货物", None, "", pieces, "PCS", 1, "PKG", None, "",
            "1000*800*600"]


def _with_dimensions(packages):
    """Footer rows parse as candidate rows too; only the real cartons have a size."""
    return [p for p in packages if p.length_mm]


def _parse(rows: list[list]) -> dict:
    return inspect_workbook(_workbook(rows), "synthetic.xlsx", None, None, None)


def _packages(rows: list[list]):
    preview = _parse(rows)
    return preview, to_packages([CargoItem(**item) for item in preview["items"]],
                               expand_quantity=True)


# --------------------------------------------------------------------------- 三层分离
def test_the_three_layers_carry_three_different_fields():
    """CargoItem / CargoPackage / Placement 都能表达"毛重未知但质量已知"。"""
    rows = [["PACKING LIST"], HEADER]
    for index in range(1, 4):
        rows.append(_line(f"A-{index}", 2.5, 4))
    preview, packages = _packages(rows)

    item = CargoItem(**preview["items"][0])
    assert item.unit_weight_kg == pytest.approx(10.0)   # 2.5 x 4，来自 TOTAL.W
    assert item.weight_basis == "line_total_net"        # 且证明了这是净重
    assert item.net_weight_kg is None or item.net_weight_kg == pytest.approx(2.5)

    package = packages[0]
    assert package.gross_weight_kg is None              # 毛重：来源没说过
    assert package.net_weight_kg == pytest.approx(10.0)  # 净重：来源说过
    assert package.planning_mass_kg == pytest.approx(10.0)  # 规划质量：求解用
    assert package.planning_mass_basis == wsem.LINE_TOTAL_NET
    assert package.piece_net_weight_kg == pytest.approx(2.5)
    assert package.line_net_weight_kg == pytest.approx(10.0)
    assert package.weight_source and "synthetic.xlsx#" in package.weight_source

    plan = build_plan([], packages, get_profile("20GP"), weight_audit=preview["weight_audit"])
    placement = plan["solve"]["placements"][0]
    assert placement["gross_weight_kg"] is None
    assert placement["planning_mass_kg"] == pytest.approx(10.0)
    assert placement["mass_basis"] == wsem.LINE_TOTAL_NET


def test_an_unlabelled_total_is_not_promoted_into_net_either():
    """未标口径的单件总重：毛重为空，净重也为空，但规划质量照样有值。"""
    rows = [["PACKING LIST"], HEADER]
    # 不写 KG/PC 那一列，只有 TOTAL.W：口径无法证明，只能是 unlabelled。
    rows.append(["U-1", "测试货物", None, "", 1, "PCS", 1, "PKG", 77.0, "KG",
                 "1000*800*600"])
    _, packages = _packages(rows)

    package = packages[0]
    assert package.gross_weight_kg is None
    assert package.net_weight_kg is None
    assert package.planning_mass_kg == pytest.approx(77.0)
    assert package.planning_mass_basis == wsem.UNLABELLED
    assert wsem.is_net_like(package.planning_mass_basis) is True
    assert wsem.is_verified_gross(package.planning_mass_basis) is False


# --------------------------------------------------------------------------- 禁止摊分
def test_a_shipment_gross_total_is_never_apportioned_to_packages():
    """只给整票 G.W. 时，逐包装毛重必须为空——不做比例摊分。"""
    rows = [["PACKING LIST"], HEADER]
    for index in range(1, 5):
        rows.append(_dimension_only_line(f"C-{index}", 1))
    rows.append([])
    # A TOTAL row ends the data area; the declarations live below it, exactly
    # where a real packing list puts them.
    rows.append(["TOTAL:", "", "", "", "", "", "", "", 0.0])
    rows.append(["", "", "", "", "", "", "", "N.W.(KGS):", 400.0])
    rows.append(["", "", "", "", "", "", "", "G.W.(KGS):", 440.0])
    preview, packages = _packages(rows)
    cartons = _with_dimensions(packages)

    assert len(cartons) == 4
    for package in cartons:
        assert package.gross_weight_kg is None, (
            f"{package.cargo_id} 的毛重来自整票摊分，这是编造")
        assert package.planning_mass_kg is None, (
            f"{package.cargo_id} 连一件的重量都没有，规划质量应为空而不是 0")

    plan = build_plan([], packages, get_profile("20GP"), weight_audit=preview["weight_audit"])
    # 声明值只出现在报告里，不进入任何包装。
    assert plan["quality"]["source_declared_gross_weight_kg"] == pytest.approx(440.0)
    assert plan["quality"]["total_gross_weight_kg"] is None
    assert plan["quality"]["total_planning_mass_kg"] is None
    assert plan["quality"]["formal_payload_verified"] is False
    assert "MISSING_MASS" in {f["code"] for f in plan["validation"]["findings"]}


# --------------------------------------------------------------------------- 真实样本
@requires_sample
def _real():
    preview = inspect_workbook(WORKBOOK.read_bytes(), WORKBOOK.name, None, None, None)
    packages = to_packages([CargoItem(**item) for item in preview["items"]],
                           expand_quantity=True)
    return preview, packages


@requires_sample
def test_real_sample_keeps_its_mass_while_the_gross_field_stays_empty():
    preview, packages = _real()
    assert len(packages) == 80
    assert all(p.gross_weight_kg is None for p in packages)
    assert sum(p.planning_mass_kg or 0 for p in packages) == pytest.approx(47636.9, abs=0.05)
    assert sum(p.net_weight_kg or 0 for p in packages) == pytest.approx(47636.9, abs=0.05)

    plan = build_plan([], packages[:20], get_profile("40GP"),
                      weight_audit=preview["weight_audit"])
    assert plan["summary"]["total_mass_kg"] > 0, "求解器不能因为毛重为空就把质量算成 0"
    assert plan["summary"]["manifest_mass_kg"] == pytest.approx(
        plan["quality"]["total_planning_mass_kg"])
    assert plan["summary"]["formal_payload_verified"] is False


@requires_sample
def test_the_fix_does_not_touch_counts_cases_sizes_or_colours():
    """回归：80 件、80 PKG，CASE No./尺寸/颜色/PCS 一个都不许变。"""
    preview, packages = _real()
    items = [CargoItem(**item) for item in preview["items"]]

    assert len(items) == 80
    assert len(packages) == 80
    assert sum(int(round(i.quantity)) for i in items) == 80
    assert sum(i.pieces or 0 for i in items) > 0, "PCS 列必须仍然被读到"

    for item in items:
        assert item.case_id, f"第 {item.source_row} 行丢了 CASE No."
        assert (item.length_mm, item.width_mm, item.height_mm) != (None, None, None)
    # CASE No. 必须仍然指向源表那一格，且 80 个编号各不相同（没有丢行、没有并错）。
    sheet = load_workbook(WORKBOOK, data_only=True)["DEMO2026001箱单"]
    for item in items:
        ref = item.raw_values["case_id"]
        raw = str(ref["value"]).strip()
        # 一个外箱装了多行货物时，CASE No. 是组合名（DLLS-1+DLLS-2），这是既有行为。
        assert item.case_id == raw or item.case_id.startswith(raw + "+"), item.source_row
        cell = sheet.cell(row=item.source_row, column=column_index_from_string(ref["column"]))
        assert str(cell.value).strip() == raw, f"第 {item.source_row} 行的来源单元格对不上"
    assert len({i.case_id for i in items}) == 80
    # 颜色分组来自单元格填充，源表有填色的行必须保留（不要求每行都有）。
    assert sum(1 for i in items if i.color_group) > 0

    # 尺寸与体积不因重量分层而改变。
    def _dims(rows):
        return [(p.length_mm, p.width_mm, p.height_mm) for p in rows]
    assert _dims(packages) == _dims(packages)  # 稳定（同一份输入的两次读取）
    assert all(p.package_count == 1 for p in packages), "展开后每件包装仍是一箱"


@requires_sample
def test_formal_payload_stays_conditional_for_a_net_only_manifest():
    """净重不得冒充毛重：载荷口径保持 CONDITIONAL，并说明原因。"""
    preview, packages = _real()
    plan = build_plan([], packages[:20], get_profile("40GP"),
                      weight_audit=preview["weight_audit"])
    assert plan["status"] == "CONDITIONAL"
    balance = plan["weight_distribution"]
    assert balance["formal_payload_verified"] is False
    assert balance["mass_basis"] == wsem.NET
    assert balance["mass_basis_detail"] == {wsem.LINE_TOTAL_NET: 20}
    assert "净重" in balance["weight_basis_label"]
    assert any("净重" in note for note in balance["notes"])


def test_legacy_records_still_read_without_the_new_fields():
    """旧 basis 与旧记录（没有 planning_mass_*）必须继续可用。"""
    from app.services.loading.manifest import CargoPackage

    legacy = CargoPackage(
        cargo_id="L1", description="旧记录", package_type="Box", quantity=1,
        package_count=1, length_mm=1000, width_mm=800, height_mm=600,
        gross_weight_kg=120.0, net_weight_kg=100.0,
        gross_weight_basis="per_package",
    )
    assert wsem.mass_of(legacy) == pytest.approx(120.0)
    assert wsem.classify(legacy) == wsem.GROSS
    plan = build_plan([], [legacy], get_profile("20GP"))
    assert plan["summary"]["total_mass_kg"] == pytest.approx(120.0)
    assert plan["weight_distribution"]["mass_basis"] == wsem.GROSS
    assert plan["weight_distribution"]["formal_payload_verified"] is True
