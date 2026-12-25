"""回归：一行一件 + 件数在 group 列的箱单，货名不能被丢掉。

真实案例 sample.xlsx（示例客户「装箱清单」）：表头为
「包装名称 / 尺寸 / 每箱毛重 / 件数」，每行一件、件数恒为 1。
件数被识别为 group 级 package_count、重量为 group gross，因此每条 CargoLine
既无 item_quantity 也无 line_net_weight。旧代码据此把整行 continue 掉，
只留下 cargo_name=None 的占位行 —— 货名 "1#" 丢失，退化成 ROWn → "第N件"。

本测试用合成 workbook 复现该形状，不依赖仓库外的客户原始文件。
"""
from __future__ import annotations

from io import BytesIO

from openpyxl import Workbook

from app.services.loading.cargo_adapter import adapt_packages, parse_document
from app.services.loading.cargo_parser import parse_workbook


def _sheet() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "装箱清单"
    ws.append(["包装名称", "尺寸", "每箱毛重", "件数"])
    for i in range(1, 4):
        ws.append([f"{i}#", f"{1000 + i * 100}*800*600", 400 + i, 1])
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_cargo_name_survives_when_count_and_weight_are_group_level():
    ship = parse_workbook(_sheet(), "sample-shape.xlsx", None, None, None)
    lines = ship.cargo_lines()
    assert len(lines) == 3
    # 关键断言：每行真实货名都被保留，而不是 None / ROWn
    assert [line["cargo_name"] for line in lines] == ["1#", "2#", "3#"]


def test_cargo_packages_carry_real_names():
    data = _sheet()
    ship = parse_document(data, "sample-shape.xlsx")
    pkgs = adapt_packages(ship)
    assert len(pkgs) == 3
    assert [p.description for p in pkgs] == ["1#", "2#", "3#"]


def test_count_size_weight_unchanged_by_keeping_named_lines():
    """保留有货名的行只恢复身份，不得改变件数/尺寸/重量。"""
    pkgs = adapt_packages(parse_document(_sheet(), "sample-shape.xlsx"))
    first = pkgs[0]
    assert (first.length_mm, first.width_mm, first.height_mm) == (1100.0, 800.0, 600.0)
    assert first.gross_weight_kg == 401.0
    assert first.package_count == 1
