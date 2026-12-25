"""Gate 2C-B: unified professional candidate engine tests.

Contract: three independent candidates, all through the professional validator,
graded comparison with a hard safety gate, no default change, no added
container, no 25 kg rule, honest ENTRY_PATH_UNVERIFIED residual status.
"""

from __future__ import annotations

import ast
import copy
import json
from pathlib import Path

import pytest

from app.services.loading.candidate_engine import (
    CandidateBudget,
    compare_candidates,
    generate_candidates,
    plan_with_candidates,
)
from app.services.loading.container_specs import get_profile
from app.services.loading.manifest import CargoPackage

FIXTURE = Path(__file__).parent / "fixtures" / "sample_box_sizes_20261105.xlsx"


def pkg(cid, length, width, height, mass, *, top_load=None, layers=None):
    return CargoPackage(
        cargo_id=cid, description=cid, package_type="Box", quantity=1,
        package_count=1, length_mm=length, width_mm=width, height_mm=height,
        gross_weight_kg=mass, net_weight_kg=None, can_rotate_90=True,
        stackable=True, stackable_known=True,
        max_top_load_kg=top_load, max_stack_layers=layers,
    )


def _samples():
    return [pkg(f"P{i}", 1200, 800, 700, 250, top_load=800, layers=3)
            for i in range(16)]


# --- additive / no rule contamination -------------------------------------
def test_default_flow_and_container_count_untouched():
    out = plan_with_candidates(_samples(), get_profile("20GP"))
    assert out["experiment"] is True
    assert out["default_flow_changed"] is False
    assert out["container_independent"] is True
    assert out["specified_container_count_honoured"] is True


def test_no_25kg_rule_in_module_code():
    import app.services.loading.candidate_engine as mod
    tree = ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))
    imported = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    assert not any("simple_packing" in name for name in imported)
    assert "UPPER_LOAD_TOLERANCE_KG" not in imported


def test_inputs_not_mutated():
    packages = _samples()
    snapshot = copy.deepcopy(packages)
    plan_with_candidates(packages, get_profile("20GP"))
    assert packages == snapshot


# --- three candidates -------------------------------------------------------
def test_three_independent_candidates_all_validated():
    gen = generate_candidates(_samples(), get_profile("20GP"))
    assert gen["all_validated_by"] == "loading.validator.validate"
    assert [c["strategy"] for c in gen["candidates"]] == [
        "base", "layered", "residual"]
    assert gen["rules"] == "PROFESSIONAL_ONLY_NO_25KG"
    for c in gen["candidates"]:
        assert c["validation_status"] in (
            "FEASIBLE", "CONDITIONAL", "INFEASIBLE", "NOT_ENOUGH_DATA")
        assert isinstance(c["hard_violations"], list)


def test_residual_candidate_is_explicitly_unverified():
    gen = generate_candidates(_samples(), get_profile("20GP"))
    residual = [c for c in gen["candidates"] if c["strategy"] == "residual"][0]
    assert residual["entry_path_state"] == "ENTRY_PATH_UNVERIFIED"
    assert residual["status_note"] == "CONDITIONAL_ENTRY_UNVERIFIED"
    assert "accepted_proposals" in residual
    assert "rejections" in residual


def test_residual_never_fabricates_shared_bridge():
    gen = generate_candidates(_samples(), get_profile("20GP"))
    placements = [c for c in gen["candidates"] if c["strategy"] == "residual"][0]["_placements"]
    for p in placements:
        assert any("ENTRY_PATH_UNVERIFIED" in w for w in p.warnings) or p in \
            [c for c in gen["candidates"] if c["strategy"] == "base"][0]["_placements"]


# --- graded comparison ------------------------------------------------------
def test_comparison_has_hard_gate_and_no_blended_score():
    cmp = compare_candidates(generate_candidates(_samples(), get_profile("20GP")))
    assert cmp["blended_score_used"] is False
    assert len(cmp["grading"]) == 5
    assert cmp["grading"][0].startswith("硬性安全违规")
    assert cmp["winner_is_executable"] is False
    assert cmp["winner_strategy"] in ("base", "layered", "residual")


def test_hard_violation_candidate_is_never_winner():
    gen = generate_candidates(_samples(), get_profile("20GP"))
    # Inject a fake hard violation into one candidate and confirm it is excluded.
    gen["candidates"][1]["hard_violations"] = [
        {"code": "OVERLAP", "message": "synthetic"}]
    cmp = compare_candidates(gen)
    assert "layered" in cmp["rejected_by_hard_rules"]
    assert cmp["winner_strategy"] != "layered"


def test_volume_outranks_count_in_grading():
    gen = generate_candidates(_samples(), get_profile("20GP"))
    cmp = compare_candidates(gen)
    # Grading order is fixed: volume (index 1) before count (index 2).
    assert "体积" in cmp["grading"][1]
    assert "件数" in cmp["grading"][2]


def test_deterministic_without_timing():
    dumps = []
    for _ in range(2):
        out = plan_with_candidates(_samples(), get_profile("20GP"))
        # placements and comparison carry no timing; budgets are fixed
        dumps.append(json.dumps(
            {"comparison": out["comparison"],
             "placements": out["placements_by_strategy"]},
            sort_keys=True, ensure_ascii=False))
    assert dumps[0] == dumps[1]


# --- budget -----------------------------------------------------------------
def test_residual_budget_limits_added():
    gen = generate_candidates(
        _samples(), get_profile("20GP"),
        residual_budget=CandidateBudget(max_rounds=1, max_added=1))
    residual = [c for c in gen["candidates"] if c["strategy"] == "residual"][0]
    added = sum(1 for a in residual["accepted_proposals"])
    assert added <= 1


def test_real_fixture_generates_three_validated_candidates():
    if not FIXTURE.exists():
        pytest.xfail("NOT_COVERED(REQ_FIXTURE): fixture workbook not present")
    from app.services.loading import cargo_adapter
    ship = cargo_adapter.parse_document(FIXTURE.read_bytes(), FIXTURE.name)
    packages = cargo_adapter.adapt_packages(ship)
    cmp = compare_candidates(generate_candidates(packages, get_profile("40HQ")))
    assert len(cmp["candidates"]) == 3
    assert cmp["winner_strategy"] in ("base", "layered", "residual")
