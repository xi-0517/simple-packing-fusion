"""V2.1 满载寻优专项测试（Shadow）。

覆盖：规则档案快照、客户不一致门禁、P（双层）标记恢复、规则驱动配垛、
承托关系追踪、基础模块隔离不被破坏。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from app.services.simple_packing.full_load import (  # noqa: E402
    MODULE_ID, list_rule_profiles, solve_full_load,
)
from app.services.simple_packing.full_load.rules import (  # noqa: E402
    is_p_sales, merge_layer_rules, ParsedCargo,
)


def _pkgs():
    return [
        {"cargo_id": "ZY-1", "length_mm": 1000, "width_mm": 1000, "height_mm": 800,
         "gross_weight_kg": 400, "source_row": 8},
        {"cargo_id": "ZY-2", "length_mm": 1000, "width_mm": 1000, "height_mm": 800,
         "gross_weight_kg": 400, "source_row": 9},
        {"cargo_id": "XY-1", "length_mm": 800, "width_mm": 800, "height_mm": 600,
         "gross_weight_kg": 200, "remarks": "P（双层）", "source_row": 10},
        {"cargo_id": "XY-2", "length_mm": 800, "width_mm": 800, "height_mm": 600,
         "gross_weight_kg": 200, "remarks": "P（双层）", "source_row": 11},
    ]


def test_profiles_include_generic_and_sample():
    ids = [p["profile_id"] for p in list_rule_profiles()]
    assert "generic" in ids and "sample" in ids
    sample = next(p for p in list_rule_profiles() if p["profile_id"] == "sample")
    assert sample["sha256"] and len(sample["sha256"]) == 64
    assert "DEMO-REMARKS-SALES" in sample["rule_ids"]


def test_customer_mismatch_requires_confirmation():
    r = solve_full_load(_pkgs(), profile_id="sample",
                        container_codes=["20GP"],
                        detected_company="示例机械有限公司",
                        profile_confirmed=False)
    assert r["stopped"] is True
    assert r["reason"] == "CUSTOMER_PROFILE_MISMATCH_UNCONFIRMED"
    assert any(w["code"] == "CUSTOMER_PROFILE_MISMATCH" for w in r["warnings"])


def test_confirmed_mismatch_allows_solve():
    r = solve_full_load(_pkgs(), profile_id="sample",
                        container_codes=["20GP"],
                        detected_company="示例机械有限公司",
                        profile_confirmed=True,
                        options={"multistart_starts": 2, "alns_iterations": 4,
                                 "alns_seconds": 3})
    assert r["stopped"] is False
    assert r["profile"]["profile_id"] == "sample"
    assert r["rule_snapshot"]["sha256"]


def test_p_sales_flag_restored_from_remarks():
    r = solve_full_load(_pkgs(), profile_id="sample",
                        container_codes=["20GP"],
                        detected_company="示例贸易有限公司",
                        options={"multistart_starts": 2, "alns_iterations": 2,
                                 "alns_seconds": 2})
    codes = [w["code"] for w in r["warnings"]]
    assert codes.count("P_SALES_FLAG_RESTORED") == 2
    xy1 = r["combos"]["constraints"]["XY-1"]
    assert xy1["exact_layers"] == 2


def test_rule_driven_groups_have_traceability():
    r = solve_full_load(_pkgs(), profile_id="sample",
                        container_codes=["20GP"],
                        detected_company="示例贸易有限公司",
                        options={"multistart_starts": 2, "alns_iterations": 2,
                                 "alns_seconds": 2})
    groups = r["combos"]["groups"]
    assert groups
    for g in groups:
        assert g["stack_group_id"].startswith("SG-")
        for m in g["members"]:
            assert "support_below" in m and "supports_above" in m
            assert "accumulated_load_kg" in m and "contact_area_mm2" in m
            assert "rule_ids" in m and "source_ref" in m


def test_is_p_sales_normalises_brackets():
    assert is_p_sales("P（双层）")
    assert is_p_sales("P(双层)")
    assert is_p_sales("P ( 双层 )")
    assert not is_p_sales("P")
    assert not is_p_sales("双层")


def test_generic_profile_has_no_customer_rules():
    r = solve_full_load(_pkgs(), profile_id="generic",
                        container_codes=["20GP"],
                        options={"multistart_starts": 2, "alns_iterations": 2,
                                 "alns_seconds": 2})
    assert r["stopped"] is False
    assert r["rule_snapshot"]["sha256"] is None
    assert all(not g["rule_ids"] for g in r["combos"]["groups"])


def test_all_customer_profiles_are_selectable():
    """所有有真实来源的客户档案都在下拉清单里。"""
    ids = [p["profile_id"] for p in list_rule_profiles()]
    # 仓库仅内置一个合成示例档案（sample_customer_profile.json）与通用规则。
    profiles = {p["profile_id"]: p for p in list_rule_profiles()}
    for wanted in ("generic", "sample"):
        assert wanted in ids
    assert isinstance(profiles["sample"]["rule_ids"], list)


def test_db_profile_loaded_with_full_payload():
    """数据库档案必须带 rules/defaults 才能求解，不能静默退化为无规则。"""
    db_row = {
        "profile_id": "unit-test-sample_shipper",
        "name": "示例货主",
        "customer_id": "unit-test", "version": 1, "enabled": True,
        "aliases": ["示例货主"],
        "rules": [{"rule_id": "SZM-TEST", "rule_name": "木箱最多两层",
                   "priority": 80, "target_entity": "CargoCase",
                   "constraint_type": "HARD", "conditions": {},
                   "actions": [{"action": "set_max_layers", "value": 2}]}],
        "defaults": {"container_types": ["40HC"], "same_size_stacking": "preferred"},
        "objectives": [], "validation": {},
    }
    profiles = list_rule_profiles([db_row])
    listed = next(p for p in profiles if p["profile_id"] == "db:unit-test-sample_shipper")
    assert "SZM-TEST" in listed["rule_ids"]
    r = solve_full_load(_pkgs(), profile_id="db:unit-test-sample_shipper",
                        container_codes=["40HC"], db_profiles=[db_row],
                        options={"multistart_starts": 1, "alns_iterations": 1,
                                 "alns_seconds": 1})
    assert r["stopped"] is False
    assert r["profile"]["name"] == "示例货主"
    assert r["rule_snapshot"]["sha256"]
    assert json.loads(json.dumps(r["rule_snapshot"]["profile"]))["rules"][0]["rule_id"] == "SZM-TEST"


def test_simple_package_round_trip_keeps_p_sales_remarks():
    """浏览器回传不能把 REMARKS/P 标记洗掉。"""
    from app.services.simple_packing.service import build_packages

    src = {
        "package_id": "XY-9", "length_mm": 900, "width_mm": 800,
        "height_mm": 700, "weight_kg": 250, "weight_semantics": "gross",
        "remarks": "P（双层）", "p_sales_exact_two_layers": True,
    }
    rebuilt = build_packages([src])[0]
    assert rebuilt.remarks == "P（双层）"
    assert rebuilt.p_sales_exact_two_layers is True
    assert rebuilt.to_dict()["remarks"] == "P（双层）"


def test_search_budget_and_cache_are_reported():
    """搜索控制有预算且结果可复用；规则与柜型不受影响。"""
    r = solve_full_load(_pkgs(), profile_id="generic",
                        container_codes=["20GP", "20GP"])
    report = r["allocation"]["search_report"]
    assert report["time_budget_seconds"] <= 35.0
    assert 0 <= report["search_restarts"] <= 800
    assert "truncated_by_budget" in report
    assert report["evaluated_allocations"] >= 1
    assert report["evaluated_allocations"] <= (
        len(report["multistart"]) + int(report["alns"]["tried"]))


def test_result_includes_real_placements_and_bin_errors():
    r = solve_full_load(_pkgs(), profile_id="generic",
                        container_codes=["20GP"],
                        options={"multistart_starts": 1, "alns_iterations": 1,
                                 "alns_seconds": 1})
    assert r["stopped"] is False
    per_bin = r["result"]["per_bin"]
    assert per_bin and "coords" in per_bin[0]
    assert "hard_errors" in per_bin[0] and "customer_errors" in per_bin[0]
    placed = [c for b in per_bin for c in b["coords"]]
    assert len(placed) == r["result"]["placed"]
    for c in placed:
        assert all(k in c for k in ("x", "y", "z", "length_mm", "width_mm", "height_mm"))


def test_arrangement_and_space_are_recomputed_from_final_placements():
    r = solve_full_load(_pkgs(), profile_id="generic",
                        container_codes=["20GP"],
                        options={"multistart_starts": 1, "alns_iterations": 1,
                                 "alns_seconds": 1})
    arrangement = r["arrangement"]
    assert len(arrangement["items"]) == r["result"]["placed"]
    for item in arrangement["items"]:
        assert item["stack_layers"] >= 1 and item["position_in_stack"] >= 1
        assert item["stack_id"].startswith("STACK-")
        assert isinstance(item["exception_codes"], list)
    space = r["space"]
    assert 0 <= space["totals"]["volume_utilization"] <= 1
    assert space["totals"]["container_volume_m3"] > 0
    for entry in space["per_bin"]:
        assert entry["metrics"]["container_volume_m3"] > 0
        for box in entry["continuous_empty_boxes"]:
            assert min(box["length_mm"], box["width_mm"], box["height_mm"]) > 0
            assert box["volume_m3"] > 0
        assert entry["completeness"]["recomputed_from_final_placements"] is True


def test_same_name_preference_and_color_group_survive_solve():
    packages = [
        {"cargo_id": f"ZY-{i}", "cargo_name": "SAME-ARTICLE",
         "color_group": "rgb:FFFFFF00", "length_mm": 900, "width_mm": 900,
         "height_mm": 700, "gross_weight_kg": 300}
        for i in range(1, 5)
    ]
    r = solve_full_load(packages, profile_id="sample",
                        container_codes=["20GP", "20GP"],
                        detected_company="示例贸易有限公司",
                        options={"multistart_starts": 1, "alns_iterations": 1,
                                 "alns_seconds": 1})
    assert r["stopped"] is False
    assert r["result"]["cohesion"]["same_bin_name_pairs"] > 0
    assert all(i["cargo_name"] == "SAME-ARTICLE" for i in r["arrangement"]["items"])
    assert any(i["color_group"] == "rgb:FFFFFF00" for i in r["arrangement"]["items"])


def test_exception_preview_keeps_original_rule_snapshot():
    r = solve_full_load(_pkgs(), profile_id="sample",
                        container_codes=["20GP"],
                        detected_company="示例贸易有限公司",
                        options={"multistart_starts": 1, "alns_iterations": 1,
                                 "alns_seconds": 1,
                                 "exception_mode": "preview",
                                 "allowed_exceptions": ["STACK_LAYER"]})
    meta = r["exception_preview"]
    assert meta["enabled"] is True and meta["relaxed_rule_ids"]
    assert r["rule_snapshot"]["sha256"] == next(
        p["sha256"] for p in list_rule_profiles() if p["profile_id"] == "sample")
    assert any(w["code"] == "RULE_EXCEPTION_PREVIEW" for w in r["warnings"])
    assert r["delivery_eligible"] is False


def test_pdf_report_renders_arrangement_exceptions_and_space():
    import fitz

    from app.services.simple_packing.full_load.report_pdf import build_full_load_pdf

    r = solve_full_load(_pkgs(), profile_id="generic",
                        container_codes=["20GP"],
                        options={"multistart_starts": 1, "alns_iterations": 1,
                                 "alns_seconds": 1})
    content = build_full_load_pdf(r, "专项测试箱单.xlsx")
    assert content[:4] == b"%PDF"
    doc = fitz.open(stream=content, filetype="pdf")
    assert len(doc) >= 4
    text = "\n".join(page.get_text() for page in doc)
    assert "逐件搭配" in text and "连续剩余空间" in text
    assert "\ufffd" not in text
    doc.close()
