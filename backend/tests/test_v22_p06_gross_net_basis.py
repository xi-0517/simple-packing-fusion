"""毛重/净重口径：只读取，不分摊（示例口径）。

第一版：把箱单的 N.W. 表头读成「单件净重 × 数量 = 行净重」，毛重只在
表尾与分柜声明；毛重 − 净重 = 包装重量，属两个口径的固有差额，不分摊。

第二版：示例档案声明该模板的表头虽写 N.W / TOTAL.W，填的却是**毛重**
（示例算式：20.0 KG/PC × 10 PCS = 200 kg/箱），没有逐箱净重。于是改为：
该示例档案把这一列登记为毛重，数值一个字不动，净重留空；表尾/分柜的三个
毛重数字合成一条矛盾上报，仍然不平均、不分摊、不重算逐箱值。

这组测试锁定：

* 示例模板：唯一重量列记毛重、净重为 None，数值与源单元格一致；
* 三个毛重合成一条 finding，不出现"分摊到每一件包装"这种要求；
* 其它客户（SampleShipper 等）一个字节都不受影响 —— 规则是客户级的，不是全局的。
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import Workbook

from app.services.loading.excel_engine import inspect_workbook
from app.services.loading.parse_review import finding_keys, outstanding_findings

ROOT = Path(__file__).resolve().parents[2]
DEMO_036 = ROOT / "samples" / "demo_order_b.xlsx"
requires_036 = pytest.mark.skipif(
    not DEMO_036.exists(), reason="示例样本不在仓库中"
)

HEADER = ["CASE No.", "COMMODITY", "N.W", "", "QTY.PER CASE", "", "", "TOTAL.W", "",
          "MEASUREMENT"]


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


def _parse(rows: list[list]) -> dict:
    return inspect_workbook(_workbook(rows), "synthetic.xlsx", None, None, None)


def _net_only_sheet() -> list[list]:
    """明细只有净重，毛重只在表尾声明一次 —— 示例箱单就是这个形状。"""
    rows = [["PACKING LIST"], HEADER]
    for index in range(1, 5):
        rows.append(_line(f"A-{index}", 2.0, 10))      # 4 行 × 20kg = 80kg 净重
    rows.append([])
    rows.append(["TOTAL:", "", "", "", "", "", "", "", 80.0])
    rows.append([])
    rows.append(["Container", "Case Quantity", "", "N.W.", "", "G.W."])
    rows.append(["20GP", 2, "", 40.0, "", 44.0])
    rows.append(["20GP", 2, "", 40.0, "", 44.0])
    rows.append([])
    rows.append(["", "", "", "", "", "", "", "N.W.(KGS):", 80.0])
    rows.append(["", "", "", "", "", "", "", "G.W.(KGS):", 88.0])
    return rows


# --------------------------------------------------------------------------- 合成工作簿
def test_declared_gross_is_read_not_apportioned():
    """声明 G.W. 与净重合计的差是包装重量：只说明，不分摊，不阻断。"""
    preview = _parse(_net_only_sheet())
    audit = preview["weight_audit"]

    assert audit["detail"]["net_kg"] == pytest.approx(80.0, abs=0.01)
    assert audit["declared"]["gross_kg"] == pytest.approx(88.0, abs=0.01)

    basis = {w["subtype"]: w for w in audit["warnings"]}["GROSS_NOT_IN_DETAIL_LINES"]
    assert basis["severity"] == "info"
    assert basis["affects_formal_payload"] is False
    # 两个数字都保留，但不做成"差额"字段：净重与毛重本来就不同量。
    assert basis["detail_sum_kg"] is None
    assert basis["difference_kg"] is None
    assert basis["declared_kg"] == pytest.approx(88.0, abs=0.01)
    assert "不做任何分摊" in basis["message"]
    assert "无法分摊" not in basis["message"]


def test_no_per_package_gross_is_invented():
    """没有逐箱毛重就不该造一个：每件包装的毛重字段必须保持为空。"""
    preview = _parse(_net_only_sheet())
    assert all(package.get("gross_weight_kg") is None
               for package in preview["packages"]), "包装毛重被推算值占用"
    assert preview["weight_audit"]["payload_basis"] == "DECLARED_GROSS_ONLY"


def test_net_only_sheet_is_not_blocked_by_the_basis_note():
    """口径说明是 P2，不进待核验清单，也不拦确认。"""
    preview = _parse(_net_only_sheet())
    weights = [issue for issue in preview["issues"]
               if issue.get("code") == "DATA_RECONCILIATION_WARNING"]
    assert weights, "两个口径必须留下痕迹"
    assert all(str(issue.get("level")).upper() != "WARNING" for issue in weights), (
        f"标准箱单不应因为毛净重口径产生 P1：{[i.get('message') for i in weights]}")
    assert not [key for key in outstanding_findings(preview)
                if key.startswith("DATA_RECONCILIATION_WARNING")], (
        "毛净重口径不该出现在待核验清单里")


# --------------------------------------------------------------------------- 真实样本
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _inspect(client, path: Path) -> dict:
    """Go through the endpoint the workbench actually calls."""
    response = client.post(
        "/api/v1/loading/excel/inspect",
        files={"file": (path.name, path.read_bytes(), XLSX)},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


@requires_036
def test_sample_036_keeps_every_number_as_written(app_env):
    """036 这票：数字一个不改，只改口径；三处毛重合成一条矛盾。"""
    preview = _inspect(app_env, DEMO_036)
    audit = preview["weight_audit"]

    # 客户档案把唯一重量列（N.W./TOTAL.W）读作毛重：逐箱毛重就是原值，净重未申报。
    assert preview["weight_basis"] == "gross"
    assert audit["detail"]["net_kg"] is None
    assert audit["detail"]["gross_kg"] == pytest.approx(34569.9, abs=0.05)
    assert preview["summary"]["net_weight_kg"] is None
    assert preview["summary"]["gross_weight_kg"] == pytest.approx(34569.9, abs=0.05)
    # 表尾两处声明原样保留，一个都不改写。
    assert audit["declared"]["net_kg"] == pytest.approx(34569.9, abs=0.05)
    assert audit["declared"]["gross_kg"] == pytest.approx(37949.9, abs=0.05)
    assert audit["declared"]["container_gross_total_kg"] == pytest.approx(36489.9, abs=0.05)

    by_subtype = {w["subtype"]: w for w in audit["warnings"]}
    # 三个毛重互不相等 —— 一条 finding 说清，不再拆成两条、不再要求分摊。
    contradiction = by_subtype["GROSS_BASIS_INCONSISTENT"]
    assert contradiction["severity"] == "warning"
    assert "34569.9" in contradiction["message"]
    assert "36489.9" in contradiction["message"]
    assert "37949.9" in contradiction["message"]
    assert "不做分摊" in contradiction["message"]
    # 旧的"逐行净重 vs 声明毛重"口径说明不再出现：该列已是毛重，没有净重可比。
    assert "GROSS_NOT_IN_DETAIL_LINES" not in by_subtype
    assert "CONTAINER_GROSS_VS_DECLARED_GROSS" not in by_subtype

    # 没有任何一条文案再提"分摊到每一件包装"。
    assert not [w for w in audit["warnings"] if "无法分摊" in (w["message"] or "")]


@requires_036
def test_sample_036_has_exactly_one_thing_to_acknowledge(app_env):
    """待核验的只剩源单据那个真矛盾，而且它带着可直接辨认的 key。"""
    preview = _inspect(app_env, DEMO_036)
    state = preview["review"]["state"]
    assert state["outstanding"] == ["DATA_RECONCILIATION_WARNING"], (
        f"待核验清单变成了：{state['outstanding']}")

    actionable = [issue for issue in preview["review"]["issues"]
                  if issue["requires_acknowledgement"]]
    assert len(actionable) == 1
    assert actionable[0]["subtype"] == "GROSS_BASIS_INCONSISTENT"
    assert actionable[0]["finding_key"] == "DATA_RECONCILIATION_WARNING"


# --------------------------------------------------------------------------- 逐条核验
def _two_p1_same_code() -> dict:
    """一个 code 下挂了两条都要人确认的 finding —— 视图 C 曾经的死结。"""
    return {
        "container": {"code": "20GP"},
        "issues": [
            {"code": "DATA_RECONCILIATION_WARNING",
             "subtype": "CONTAINER_GROSS_VS_DECLARED_GROSS",
             "level": "WARNING", "message": "分柜毛重与整票声明不一致"},
            {"code": "DATA_RECONCILIATION_WARNING",
             "subtype": "CONTAINER_NET_VS_DECLARED_NET",
             "level": "WARNING", "message": "分柜净重与整票声明不一致"},
        ],
    }


def test_two_findings_sharing_a_code_get_different_keys():
    preview = _two_p1_same_code()
    keys = finding_keys(preview["issues"])
    assert len(set(keys)) == 2, f"两个 finding 必须能区分：{keys}"
    assert all(key.startswith("DATA_RECONCILIATION_WARNING::") for key in keys)


def test_each_of_them_is_acknowledged_on_its_own():
    preview = _two_p1_same_code()
    keys = finding_keys(preview["issues"])
    assert len(outstanding_findings(preview)) == 2

    after_one = outstanding_findings(preview, acknowledged=[keys[0]])
    assert after_one == [keys[1]], f"核验一条不该把另一条也标记掉：{after_one}"

    assert outstanding_findings(preview, acknowledged=keys) == []


def test_a_legacy_bare_code_still_answers_every_finding_with_it():
    """老会话里记的是 code，不能因为改了 key 就要求重新核验一遍。"""
    preview = _two_p1_same_code()
    assert outstanding_findings(
        preview, acknowledged=["DATA_RECONCILIATION_WARNING"]) == []


def test_a_single_finding_keeps_the_bare_code():
    preview = {"container": {"code": "20GP"}, "issues": [
        {"code": "DATA_RECONCILIATION_WARNING",
         "subtype": "CONTAINER_GROSS_VS_DECLARED_GROSS", "level": "WARNING"},
        {"code": "DATA_RECONCILIATION_WARNING",
         "subtype": "GROSS_NOT_IN_DETAIL_LINES", "level": "INFO"},
    ]}
    assert finding_keys(preview["issues"])[0] == "DATA_RECONCILIATION_WARNING"
    assert outstanding_findings(preview) == ["DATA_RECONCILIATION_WARNING"]


# --------------------------------------------------------------------------- 规则作用域
def test_the_gross_rule_is_scoped_to_the_customer_that_declared_it():
    """别的公司名不触发这条规则 —— 单票经验不能变成全局读法。"""
    from app.services.loading import weight_semantics

    assert weight_semantics.match_basis_rule(
        "示例贸易有限公司 DEMO TRADING CO., LTD.",
        headers=["N.W", "TOTAL.W"]) is not None
    assert weight_semantics.match_basis_rule(
        "示例货主 SAMPLE_SHIPPER 货物信息", headers=["N.W", "TOTAL.W"]) is None
    assert weight_semantics.match_basis_rule("", headers=["N.W"]) is None


def test_rule_declares_its_own_evidence_and_scope():
    """规则里必须写明依据、与原表的冲突、以及只对谁生效。"""
    from app.services.loading import weight_semantics

    rules = weight_semantics.load_basis_rules()
    sample = [rule for rule in rules if rule.get("customer_name") == "示例贸易"]
    assert sample, "示例档案没有挂 weight_semantics"
    rule = sample[0]
    assert rule["labeled_weight_is"] == "gross"
    assert rule["header_markers"] and "N.W" in rule["header_markers"]
    assert rule["_basis"] and rule["_conflict"] and rule["_scope"]
