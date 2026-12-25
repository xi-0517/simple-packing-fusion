"""V2.1 Gate 1 acceptance: constraint kernel, hard height, layer rules, matrix.

These tests are deliberately about *rules*, not about a particular customer's
numbers: every expectation comes from a profile that the test itself supplies.
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path

import pytest

from app.services.loading import constraints as C
from app.services.loading.container_specs import get_profile
from app.services.loading.manifest import CargoPackage
from app.services.loading.two_layer import TwoLayerConfig, solve_two_layer
from app.services.loading.validator import validate

BACKEND = Path(__file__).resolve().parents[1]
STRATEGY = {"strategy_code": "TWO_LAYER_WEIGHT_AWARE"}

MATRIX = {
    "ZY": {"allowed_with": ["ZY", "ZZ"], "exact_layers": 2},
    "ZZ": {"allowed_with": ["ZY", "ZZ", "XY"], "max_layers": 3},
    "XY": {"allowed_with": ["XY", "ZZ"], "min_layers": 2, "max_layers": 3},
    "DLLS": {"allowed_with": ["DLLS"], "min_layers": 2, "max_layers": 4,
             "four_layer_only_height_mm": 500},
    "JS": {"allowed_with": [], "max_layers": 1},
    "LS": {"allowed_with": ["LS"], "min_layers": 2, "max_layers": 4,
           "four_layer_only_height_mm": 500},
}


def pkg(cargo_id: str, length: float, width: float, height: float, mass: float,
        *, case_id: str | None = None, stackable: bool = True,
        top_load: float | None = None, layers: int | None = None) -> CargoPackage:
    return CargoPackage(
        cargo_id=cargo_id, description=cargo_id, package_type="Box", quantity=1,
        package_count=1, length_mm=length, width_mm=width, height_mm=height,
        gross_weight_kg=mass, net_weight_kg=None, can_rotate_90=True,
        stackable=stackable, stackable_known=True,
        max_top_load_kg=top_load, max_stack_layers=layers,
        case_id=case_id or cargo_id,
    )


def config(**overrides) -> TwoLayerConfig:
    base = {
        "hard_height_limit_mm": 2150.0,
        "stack_compatibility": MATRIX,
        "group_prefixes": ("DLLS", "LS", "ZZ", "ZY", "XY", "JS"),
        "backtrack_nodes": 20_000,
    }
    base.update(overrides)
    return TwoLayerConfig(**base)


# --------------------------------------------------------------- height cap
def test_stack_above_hard_height_is_never_emitted():
    """2×1100 mm = 2200 mm must not be stacked under a 2150 mm cap."""
    a = pkg("NEW-1", 1000, 1000, 1100, 500, case_id="NEW-1", top_load=600)
    b = pkg("NEW-2", 1000, 1000, 1100, 400, case_id="NEW-2")
    result = solve_two_layer([a, b], get_profile("20GP"), config())
    assert result.placements, "货物至少应能单件落地"
    assert all(p.tier == 0 for p in result.placements), "2200mm 双层不得生成"
    tops = [p.z + p.height_mm for p in result.placements]
    assert max(tops) <= 2150.0 + 1e-6


def test_stack_exactly_at_hard_height_is_allowed():
    """2×1000 mm = 2000 mm ≤ 2150 mm is legal."""
    a = pkg("ZY-1", 1000, 1000, 1000, 500, top_load=600)
    b = pkg("ZY-2", 1000, 1000, 1000, 400)
    result = solve_two_layer([a, b], get_profile("20GP"), config())
    assert sum(1 for p in result.placements if p.tier == 1) == 1


def test_single_piece_taller_than_cap_is_unplaced_with_reason():
    tall = pkg("XY-1", 1000, 1000, 2200, 500)
    result = solve_two_layer([tall], get_profile("20GP"), config())
    assert result.placements == []
    assert result.unplaced
    assert "2150" in result.unplaced[0]["reason"]


def test_validator_rejects_height_cap_independently():
    """The validator must catch a 2200 mm stack the solver was told to ignore."""
    container = get_profile("20GP")
    a = pkg("ZY-1", 1000, 1000, 1100, 500)
    b = pkg("ZY-2", 1000, 1000, 1100, 400)
    solve = solve_two_layer([a, b], container, config(hard_height_limit_mm=None))
    assert sum(1 for p in solve.placements if p.tier == 1) == 1, "无上限时应生成双层"
    result = validate([a, b], solve.placements, solve.unplaced, container,
                      constraints={"hard_height_limit_mm": 2150.0,
                                   "stack_compatibility": MATRIX,
                                   "group_prefixes": ["DLLS", "LS", "ZZ", "ZY", "XY", "JS"]})
    codes = {f.code for f in result.findings}
    assert "STACK_HEIGHT_LIMIT_EXCEEDED" in codes or "HEIGHT_LIMIT_EXCEEDED" in codes
    assert result.status == "INFEASIBLE"


def test_validator_accepts_stack_within_cap():
    container = get_profile("20GP")
    a = pkg("ZY-1", 1000, 1000, 1000, 500)
    b = pkg("ZY-2", 1000, 1000, 1000, 400)
    solve = solve_two_layer([a, b], container, config())
    result = validate([a, b], solve.placements, solve.unplaced, container,
                      constraints={"hard_height_limit_mm": 2150.0,
                                   "stack_compatibility": MATRIX,
                                   "group_prefixes": ["DLLS", "LS", "ZZ", "ZY", "XY", "JS"]})
    assert not [f for f in result.findings
                if f.code in {"STACK_HEIGHT_LIMIT_EXCEEDED", "HEIGHT_LIMIT_EXCEEDED"}]


# ------------------------------------------------------------- layer policy
def test_exact_two_layers_blocks_single_placement():
    """ZY requires exactly 2 layers; an unpaired ZY must not be placed as a single."""
    only = pkg("ZY-1", 1000, 1000, 900, 500)
    result = solve_two_layer([only], get_profile("20GP"), config())
    assert result.placements == []
    assert "恰好 2 层" in result.unplaced[0]["reason"]


def test_exact_two_layers_is_satisfied_by_a_pair():
    a = pkg("ZY-1", 1000, 1000, 900, 500)
    b = pkg("ZY-2", 1000, 1000, 900, 400)
    result = solve_two_layer([a, b], get_profile("20GP"), config())
    assert len(result.placements) == 2
    assert {p.tier for p in result.placements} == {0, 1}


def test_group_with_one_layer_max_cannot_be_stacked():
    a = pkg("JS-1", 1000, 1000, 900, 500)
    b = pkg("JS-2", 1000, 1000, 900, 400)
    result = solve_two_layer([a, b], get_profile("20GP"), config())
    assert all(p.tier == 0 for p in result.placements)


def test_four_layer_only_when_piece_is_short():
    policies = C.policies_from_profile({"defaults": {"stack_compatibility": MATRIX}})
    ls = policies["LS"]
    assert ls.max_layers_for_height(500) == 4
    assert ls.max_layers_for_height(660) == 3, "660mm 不应允许四层"
    assert policies["DLLS"].max_layers_for_height(500) == 4
    assert policies["DLLS"].max_layers_for_height(600) == 3


def test_validator_rejects_customer_layer_limit():
    container = get_profile("20GP")
    members = [pkg("XY-1", 1000, 1000, 500, 500),
               pkg("XY-2", 1000, 1000, 500, 400),
               pkg("XY-3", 1000, 1000, 500, 300),
               pkg("XY-4", 1000, 1000, 500, 200)]
    from app.services.loading.solver import Placement
    forged = []
    for index, member in enumerate(members):
        forged.append(Placement(
            cargo_id=member.cargo_id, x=0, y=0, z=index * 500,
            length_mm=1000, width_mm=1000, height_mm=500, rotated=False,
            tier=index, mass_basis="gross", gross_weight_kg=member.gross_weight_kg,
            support_below=[members[index - 1].cargo_id] if index else []))
    result = validate(members, forged, [], container,
                      constraints={"hard_height_limit_mm": 2150.0,
                                   "stack_compatibility": MATRIX,
                                   "group_prefixes": ["DLLS", "LS", "ZZ", "ZY", "XY", "JS"]})
    assert "CUSTOMER_LAYER_LIMIT_EXCEEDED" in {f.code for f in result.findings}


# ------------------------------------------------------- matrix is data-driven
def test_new_customer_prefix_does_not_inherit_matrix():
    """A prefix the profile never described must not borrow the Demo rules."""
    a = pkg("NEW-1", 1000, 1000, 900, 500, case_id="NEW-1", top_load=600)
    b = pkg("NEW-2", 1000, 1000, 900, 400, case_id="NEW-2")
    policies = C.policies_from_profile({"defaults": {"stack_compatibility": MATRIX}})
    allowed, reason = C.compatible("NEW", "NEW", policies)
    assert allowed and reason == "SAME_UNKNOWN_GROUP"
    # And it must not be treated as ZY.
    allowed_zy, _ = C.compatible("NEW", "ZY", policies)
    assert not allowed_zy
    result = solve_two_layer([a, b], get_profile("20GP"), config())
    assert len(result.placements) == 2


def test_solver_source_has_no_hardcoded_group_matrix():
    """The CASE-prefix matrix must not live in solver code any more."""
    text = (BACKEND / "app/services/loading/two_layer.py").read_text(encoding="utf-8")
    body = re.sub(r'\"\"\"[\s\S]*?\"\"\"', "", text)
    body = "\n".join(line for line in body.splitlines()
                     if not line.strip().startswith("#"))
    assert '"DLLS"' not in body and "'DLLS'" not in body
    assert '"ZY", "ZZ"' not in body
    assert "startswith(prefix)" not in body
    assert '"OTHER"' not in body


def test_empty_matrix_means_no_category_restriction():
    a = pkg("AAA-1", 1000, 1000, 900, 500, top_load=600)
    b = pkg("BBB-2", 1000, 1000, 900, 400, case_id="BBB-2")
    result = solve_two_layer([a, b], get_profile("20GP"),
                             TwoLayerConfig(backtrack_nodes=20_000))
    assert sum(1 for p in result.placements if p.tier == 1) == 1


# ------------------------------------------------------------ profile sanity
def test_sample_profile_declares_the_matrix_and_prefixes():
    import json
    profile = json.loads(
        (BACKEND / "app/resources/sample_customer_profile.json").read_text(encoding="utf-8"))
    defaults = profile["defaults"]
    assert defaults["hard_height_limit_mm"] == 2150
    assert "group_prefixes" in defaults
    for group in ("ZY", "ZZ", "XY", "DLLS", "LS", "JS"):
        assert group in defaults["stack_compatibility"]


def test_effective_height_limit_takes_the_tighter_cap():
    assert C.effective_height_limit_mm(2393, 2150) == 2150
    assert C.effective_height_limit_mm(2000, 2150) == 2000
    assert C.effective_height_limit_mm(2393, None) == 2393
    assert C.effective_height_limit_mm(None, None) is None
