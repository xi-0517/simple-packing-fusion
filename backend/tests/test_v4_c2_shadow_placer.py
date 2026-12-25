"""V4 Phase C2 — shadow placer + production Validator gate tests.

Critical invariant: a shadow candidate is only 'accepted' when the PRODUCTION
Validator returns zero hard errors.  The placer's own claims never count.
"""
from __future__ import annotations

from app.services.loading.manifest import CargoPackage
from app.services.loading.container_specs import get_profile
from experiments.shadow import shadow_pack
from experiments.shadow.verify import verify_shadow, shadow_candidate


def _pkg(cid: str, l: float, w: float, h: float, *, gross: float | None = 10.0,
         stackable: bool = False, basis: str = "per_package") -> CargoPackage:
    return CargoPackage(
        cargo_id=cid, description=cid, package_type="CTN", quantity=1,
        package_count=1, length_mm=l, width_mm=w, height_mm=h,
        gross_weight_kg=gross, net_weight_kg=None,
        stackable=stackable, stackable_known=True,
        gross_weight_basis=basis,
    )


def _report(pkgs, *, strategy="simple_corner_down", seed=1, code="40GP"):
    profile = get_profile(code)
    result = shadow_pack(pkgs, profile, strategy=strategy, seed=seed)
    return result, verify_shadow(result, pkgs, profile)


def test_shadow_places_simple_boxes_within_container():
    pkgs = [_pkg(f"A{i}", 1000, 800, 900) for i in range(8)]
    result, rep = _report(pkgs)
    assert result.placed_count == 8, "8 small boxes must fit in 40GP"
    assert rep["placed_count"] == 8


def test_shadow_placement_passes_production_validator():
    pkgs = [_pkg(f"A{i}", 1000, 800, 900) for i in range(6)]
    result, rep = _report(pkgs)
    assert result.placed_count == 6
    assert rep["validator"]["hard_error_codes"] == [], (
        f"production Validator rejected shadow placements: "
        f"{rep['validator']['hard_error_codes']}"
    )
    assert rep["accepted"] is True


def test_package_id_conserved_no_duplicate_no_foreign():
    pkgs = [_pkg(f"A{i}", 1000, 800, 900) for i in range(6)]
    result, rep = _report(pkgs)
    integ = rep["package_integrity"]
    assert integ["conserved"] is True
    assert integ["duplicates"] == []
    assert integ["missing"] == []
    assert integ["foreign"] == []


def test_no_overlap_in_shadow_placements():
    pkgs = [_pkg(f"A{i}", 1000, 800, 900) for i in range(6)]
    result, _ = _report(pkgs)
    pls = result.placements
    for i in range(len(pls)):
        for j in range(i + 1, len(pls)):
            a, b = pls[i], pls[j]
            overlap = (a.x < b.x + b.length_mm - 0.5 and a.x + a.length_mm > b.x + 0.5
                       and a.y < b.y + b.width_mm - 0.5 and a.y + a.width_mm > b.y + 0.5
                       and a.z < b.z + b.height_mm - 0.5 and a.z + a.height_mm > b.z + 0.5)
            assert not overlap, f"{a.package_id} overlaps {b.package_id}"


def test_deterministic_same_seed_same_positions():
    pkgs = [_pkg(f"A{i}", 1000, 800, 900) for i in range(5)]
    r1, _ = _report(pkgs, seed=42)
    r2, _ = _report(pkgs, seed=42)
    p1 = [(p.package_id, p.x, p.y, p.z) for p in r1.placements]
    p2 = [(p.package_id, p.x, p.y, p.z) for p in r2.placements]
    assert p1 == p2


def test_net_only_package_keeps_planning_mass_but_no_gross():
    pkgs = [_pkg("NET", 1000, 800, 900, gross=88.0, basis="net_only")]
    result, _ = _report(pkgs)
    assert result.placed_count == 1
    p = result.placements[0]
    assert p.gross_weight_kg is None, "net-only must not be promoted to verified gross"
    assert p.planning_mass_kg == 88.0, "planning mass still carries the real weight"


def test_oversize_cargo_is_reported_unplaced_not_silently_dropped():
    # single box taller than door but within container: allowed (door height is a
    # conditional warning, not an error). A box longer than the container is a
    # genuine geometry reject.
    pkgs = [_pkg("HUGE", 20000, 800, 900)]
    result, rep = _report(pkgs)
    assert result.placed_count == 0
    assert any(u["cargo_id"] == "HUGE" for u in result.unplaced)
    assert rep["package_integrity"]["conserved"] is True


def test_candidate_construction_uses_production_validator_path():
    pkgs = [_pkg("A", 1000, 800, 900)]
    profile = get_profile("40GP")
    result = shadow_pack(pkgs, profile, seed=1)
    cand = shadow_candidate(result, pkgs, profile)
    assert cand.method == result.strategy
    assert cand.config["shadow"] is True
    assert len(cand.containers[0]["placements"]) == 1
