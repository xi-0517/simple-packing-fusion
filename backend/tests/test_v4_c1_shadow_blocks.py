"""V4 Phase C1 — Simple Block / Generic Block generation tests.

Verifies that blocks group packages correctly while preserving per-member
identity, dimensions and mass (no package_id is merged away).
"""
from __future__ import annotations

from app.services.loading.manifest import CargoPackage
from experiments.shadow.blocks import (
    simple_blocks, generic_blocks,
)


def _pkg(cid: str, l: float, w: float, h: float, *, gross: float | None = 10.0,
         stackable: bool = True, exact_layers=None) -> CargoPackage:
    return CargoPackage(
        cargo_id=cid, description=cid, package_type="CTN", quantity=1,
        package_count=1, length_mm=l, width_mm=w, height_mm=h,
        gross_weight_kg=gross, net_weight_kg=None,
        stackable=stackable, stackable_known=True,
        exact_stack_layers=exact_layers,
    )


def test_simple_blocks_groups_identical_footprints():
    pkgs = [_pkg(f"A{i}", 1000, 800, 500) for i in range(3)]
    blocks = simple_blocks(pkgs, max_block_layers=4)
    stacked = [b for b in blocks if b.kind == "simple"]
    assert len(stacked) == 1
    assert stacked[0].layer_count == 3
    assert stacked[0].height_mm == 1500
    assert stacked[0].ids() == ["A0", "A1", "A2"]


def test_simple_blocks_respects_max_layers():
    pkgs = [_pkg(f"A{i}", 1000, 800, 500) for i in range(6)]
    blocks = simple_blocks(pkgs, max_block_layers=2)
    stacked = [b for b in blocks if b.kind == "simple"]
    assert len(stacked) == 3
    assert all(b.layer_count == 2 for b in stacked)
    # all 6 identities preserved exactly once
    all_ids = [pid for b in blocks for pid in b.ids()]
    assert sorted(all_ids) == sorted(p.cargo_id for p in pkgs)


def test_simple_blocks_keeps_single_when_below_min():
    pkgs = [_pkg("A", 1000, 800, 500)]
    blocks = simple_blocks(pkgs, min_block_size=2)
    assert len(blocks) == 1
    assert blocks[0].kind == "single"


def test_simple_blocks_90_degree_equivalence():
    pkgs = [_pkg("A", 1000, 800, 500), _pkg("B", 800, 1000, 500)]
    blocks = simple_blocks(pkgs, min_block_size=2)
    stacked = [b for b in blocks if b.kind == "simple"]
    assert len(stacked) == 1 and stacked[0].layer_count == 2


def test_non_stackable_packages_are_not_grouped():
    pkgs = [_pkg("A", 1000, 800, 500, stackable=False),
            _pkg("B", 1000, 800, 500, stackable=False)]
    blocks = simple_blocks(pkgs, min_block_size=2)
    assert all(b.kind == "single" for b in blocks)


def test_layer_declared_package_is_not_merged_in_generic():
    pkgs = [_pkg("A", 1000, 800, 500),
            _pkg("B", 1000, 800, 500, exact_layers=2)]
    blocks = generic_blocks(pkgs, min_block_size=2)
    all_ids = [pid for b in blocks for pid in b.ids()]
    assert sorted(all_ids) == ["A", "B"]
    # B must not become a member of a generic stacked block
    for b in blocks:
        if "B" in b.ids():
            assert b.kind == "single"


def test_generic_blocks_preserve_all_identities():
    pkgs = [_pkg(f"A{i}", 1000, 800, 500) for i in range(4)] + [
        _pkg(f"B{i}", 1000, 850, 500) for i in range(2)]
    blocks = generic_blocks(pkgs, volume_ratio=0.90, min_block_size=2)
    all_ids = [pid for b in blocks for pid in b.ids()]
    assert sorted(all_ids) == sorted(p.cargo_id for p in pkgs)
    assert len(all_ids) == len(set(all_ids)), "no duplicate package_id"


def test_invalid_dimensions_become_flagged_single():
    pkgs = [_pkg("BAD", 0, 0, 0)]
    blocks = simple_blocks(pkgs)
    assert len(blocks) == 1
    assert blocks[0].meta.get("invalid_dimensions") is True
