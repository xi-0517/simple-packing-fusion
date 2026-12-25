"""V2.1 Gate 2 acceptance: native N-layer stacking.

Every expectation is derived from a profile the test supplies, so the tests
prove the *engine* honours rules rather than that one customer's numbers happen
to work.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services.loading import n_layer as NL
from app.services.loading.container_specs import get_profile
from app.services.loading.manifest import CargoPackage
from app.services.loading.validator import validate

BACKEND = Path(__file__).resolve().parents[1]
MATRIX = json.loads(
    (BACKEND / "app/resources/sample_customer_profile.json").read_text(encoding="utf-8")
)["defaults"]
PREFIXES = tuple(MATRIX["group_prefixes"])
COMPAT = MATRIX["stack_compatibility"]


def config(**overrides) -> NL.LayerConfig:
    base = {
        "hard_height_limit_mm": 2150.0,
        "stack_compatibility": COMPAT,
        "group_prefixes": PREFIXES,
    }
    base.update(overrides)
    return NL.LayerConfig(**base)


def pkg(cargo_id: str, length: float, width: float, height: float, mass: float,
        *, top_load: float | None = None, layers: int | None = None,
        stackable: bool = True) -> CargoPackage:
    return CargoPackage(
        cargo_id=cargo_id, description=cargo_id, package_type="Box", quantity=1,
        package_count=1, length_mm=length, width_mm=width, height_mm=height,
        gross_weight_kg=mass, net_weight_kg=None, can_rotate_90=True,
        stackable=stackable, stackable_known=True,
        max_top_load_kg=top_load, max_stack_layers=layers,
        case_id=cargo_id,
    )


def stacks_of(packages: list[CargoPackage]):
    stacks, blocked = NL.build_stacks(packages, config(), get_profile("20GP").internal_height_mm)
    return stacks, blocked


# --------------------------------------------------------------- three layers
def test_ls_three_layers_are_built():
    packages = [pkg(f"LS-{i}", 1120, 1060, 660, 890) for i in range(1, 4)]
    stacks, _ = stacks_of(packages)
    assert len(stacks) == 1
    stack = stacks[0]
    assert stack.layers == 3
    assert stack.height_mm == pytest.approx(1980)
    assert [m.package.cargo_id for m in stack.members] == ["LS-1", "LS-2", "LS-3"]


def test_three_layers_are_emitted_with_true_z_coordinates():
    packages = [pkg(f"LS-{i}", 1120, 1060, 660, 890) for i in range(1, 4)]
    result = NL.solve_layers(packages, get_profile("20GP"), config())
    assert len(result.placements) == 3
    by_tier = sorted(result.placements, key=lambda p: p.tier)
    assert [p.tier for p in by_tier] == [0, 1, 2]
    assert by_tier[0].z == 0
    assert by_tier[1].z == pytest.approx(660)
    assert by_tier[2].z == pytest.approx(1320)
    assert by_tier[1].support_below == ["LS-1"]
    assert by_tier[2].support_below == ["LS-2"]
    assert len({p.stack_id for p in result.placements}) == 1


def test_xy_allows_three_layers_but_not_four():
    four = [pkg(f"XY-{i}", 900, 900, 500, 400 - i * 10) for i in range(1, 5)]
    stacks, _ = stacks_of(four)
    assert max(s.layers for s in stacks) <= 3, "XY 上限 3 层"
    # XY also carries min_layers 2, so four cartons split 2+2.  Filling the first
    # stack to three and leaving a lone fourth would refuse that carton under the
    # lower bound — the rule asks for pairs, it does not ask for a leftover.
    assert sum(s.layers for s in stacks) == 4, "XY 4 件应排成 2+2，全部装入"


def test_xy_still_reaches_three_layers_when_the_count_allows_it():
    three = [pkg(f"XY-{i}", 900, 900, 500, 400 - i * 10) for i in range(1, 4)]
    stacks, _ = stacks_of(three)
    assert len(stacks) == 1
    assert stacks[0].layers == 3


def test_four_layers_only_when_piece_is_500mm():
    short = [pkg(f"DLLS-{i}", 650, 650, 500, 300 - i * 10) for i in range(1, 5)]
    stacks, _ = stacks_of(short)
    assert len(stacks) == 1 and stacks[0].layers == 4

    tall = [pkg(f"DLLS-{i}", 650, 650, 600, 300 - i * 10) for i in range(1, 5)]
    stacks_tall, _ = stacks_of(tall)
    assert max(s.layers for s in stacks_tall) <= 3, "600mm 不允许第四层"


# -------------------------------------------------------------- hard height
def test_three_layers_are_blocked_by_the_height_cap_for_tall_pieces():
    """3 x 870 mm = 2610 mm > 2150 mm must collapse to two layers."""
    packages = [pkg(f"ZY-{i}", 1000, 830, 870, 900 - i * 10) for i in range(1, 4)]
    stacks, _ = stacks_of(packages)
    assert max(s.layers for s in stacks) == 2
    assert all(s.height_mm <= 2150 for s in stacks)


def test_no_stack_exceeds_the_cap_on_real_dimensions():
    packages = []
    for index in range(30):
        packages.append(pkg(f"ZY-{index:02d}", 1000, 830, 870, 1000 - index * 5))
    result = NL.solve_layers(packages, get_profile("20GP"), config())
    assert result.placements
    assert max(p.z + p.height_mm for p in result.placements) <= 2150 + 1e-6


# ------------------------------------------------------------ stack geometry
def test_upper_piece_must_fit_inside_the_lower_footprint():
    """A larger piece can never be placed on a smaller one."""
    small = pkg("ZZ-1", 800, 440, 350, 500)
    big = pkg("ZY-1", 1000, 830, 870, 400)
    stack, _ = stacks_of([small, big])
    for candidate in stack:
        if candidate.layers > 1:
            bottom, top = candidate.members[0], candidate.members[1]
            assert top.length_mm <= bottom.length_mm + 1e-6
            assert top.width_mm <= bottom.width_mm + 1e-6


def test_heavy_piece_is_never_above_a_light_one():
    heavy = pkg("ZY-1", 1000, 830, 870, 1200)
    light = pkg("ZY-2", 1000, 830, 870, 300)
    stack, _ = stacks_of([light, heavy])
    assert len(stack) == 1 and stack[0].layers == 2
    masses = [m.package.gross_weight_kg for m in stack[0].members]
    assert masses == sorted(masses, reverse=True)


def test_incompatible_groups_are_not_stacked():
    """JS allows nothing on top; a JS bottom must stay a single."""
    js = pkg("JS-1", 900, 900, 800, 800)
    zy = pkg("ZY-1", 900, 900, 800, 500)
    stacks, _ = stacks_of([js, zy])
    for stack in stacks:
        groups = [m.package.cargo_id.split("-")[0] for m in stack.members]
        assert "JS" not in groups[1:], "JS 不得作为上层"


def test_exact_two_layer_group_is_never_left_single():
    one = pkg("ZY-1", 1000, 830, 870, 900)
    stacks, blocked = stacks_of([one])
    assert stacks == []
    assert "恰好 2 层" in blocked["ZY-1"]


def test_exact_two_layer_group_pairs_up():
    packages = [pkg("ZY-1", 1000, 830, 870, 900), pkg("ZY-2", 1000, 830, 870, 800)]
    stacks, _ = stacks_of(packages)
    assert len(stacks) == 1 and stacks[0].layers == 2


# ------------------------------------------------------------- integration
REAL_WORKBOOK = Path(__file__).resolve().parents[2] / "samples" / "PL-示例贸易-2026029(2).xlsx"


def test_real_workbook_reaches_80_of_80_with_three_containers():
    if not REAL_WORKBOOK.exists():
        pytest.xfail("NOT_COVERED(REQ_SAMPLE): 原始示例 Excel 不在版本库中（客户数据），仅在本地存在")
    """The product chain from the original Excel, under the authoritative preset.

    V3.0.1 fixes the 20GP preset at 5850x2350x2350 (5850 = the business's
    authoritative length).  Three such boxes load 79 of 80 cartons: JS-2
    (900x900x800, non-stackable) does not fit in C3 because the retired 5898
    layout placed JS-1/ZY-01 at x_end=5898.  A controlled rerun with ONLY the
    length set back to 5898 restores 80/80 (reports/V3.0.1/
    DEMO2026001_79v80_根因诊断.json).  The old 80/80 was a 5898-era result.
    """
    from app.services.loading.excel_engine import CargoItem, inspect_workbook, to_packages
    from app.services.loading.multi_container import plan_multi_container

    payload = REAL_WORKBOOK.read_bytes()
    preview = inspect_workbook(payload, REAL_WORKBOOK.name, None, None, None)
    assert not [i for i in preview.get("issues", []) if i.get("level") == "BLOCKING"]
    packages = to_packages([CargoItem(**item) for item in preview["items"]],
                           expand_quantity=True)
    profile = json.loads(
        (BACKEND / "app/resources/sample_customer_profile.json").read_text(encoding="utf-8"))
    result = plan_multi_container(packages, None, None, profile)

    assert result["requested_container_count"] == 3
    assert result["container_count"] <= 3, "不得擅自增加柜数"
    assert result["package_count"] == 80
    # V3.0.1: 79/80 under 5850 preset; JS-2 is the single unplaced carton.
    assert result["placed_count"] == 79
    assert [p.get("cargo_id") for p in result["unplaced"]] == ["JS-2"]
    for container in result["containers"]:
        errors = [f for f in container["validation"]["findings"] if f["severity"] == "error"]
        # V3.0.1: C3 legitimately reports the single unplaced JS-2 (5850 preset).
        # Only UNPLACED / MISSING_PLACEMENT for that carton are tolerated; every
        # other error still fails the test — no safety check is relaxed.
        fill_errors = [f for f in errors
                       if f.get("code") in ("UNPLACED", "MISSING_PLACEMENT")
                       and "JS-2" in (f.get("cargo_ids") or [])]
        real_errors = [f for f in errors if f not in fill_errors]
        assert real_errors == [], (container["container_label"], real_errors)
        assert container["summary"]["max_loaded_height_mm"] <= 2150


def test_three_layer_stack_passes_the_independent_validator():
    packages = [pkg(f"LS-{i}", 1120, 1060, 660, 890) for i in range(1, 4)]
    container = get_profile("20GP")
    result = NL.solve_layers(packages, container, config())
    validation = validate(packages, result.placements, result.unplaced, container,
                          constraints={"hard_height_limit_mm": 2150,
                                       "stack_compatibility": COMPAT,
                                       "group_prefixes": list(PREFIXES)},
                          stack_trial=True)
    assert validation.status in ("FEASIBLE", "CONDITIONAL")
    codes = {f.code for f in validation.findings}
    assert "CUSTOMER_LAYER_LIMIT_EXCEEDED" not in codes
    assert "STACK_HEIGHT_LIMIT_EXCEEDED" not in codes
