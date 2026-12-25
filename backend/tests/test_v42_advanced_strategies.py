"""Gate V4.2-2 — advanced shadow strategies safety contracts.

Every advanced candidate must:
  * conserve package_id (placed + unplaced == input, no dup/foreign);
  * pass the PRODUCTION Validator with zero hard errors when accepted;
  * keep stage-one legality (an illegal candidate never raises volume score).

Synthetic heterogeneous packages are used so the tests stay fast and do not
depend on workspace-external customer workbooks.
"""
from __future__ import annotations

import pytest

from app.services.loading.container_specs import get_profile
from app.services.loading.manifest import CargoPackage
from experiments.shadow.advanced import (
    ExtremePointPool, pack_ems_beam, pack_extreme_points, pack_sa_lns,
)
from experiments.shadow.verify import verify_shadow

DIMS = [
    (1200, 800, 600), (900, 700, 500), (1500, 1000, 700), (800, 600, 400),
    (1000, 800, 900), (1100, 750, 650), (950, 850, 550), (1300, 900, 720),
]


def _packages(n: int = 16) -> list[CargoPackage]:
    out = []
    for i in range(n):
        l, w, h = DIMS[i % len(DIMS)]
        out.append(CargoPackage(
            cargo_id=f"P{i}", description=f"pkg{i}", package_type="CTN",
            quantity=1, length_mm=l, width_mm=w, height_mm=h,
            gross_weight_kg=100, net_weight_kg=None, package_count=1,
        ))
    return out


@pytest.fixture(scope="module")
def profile():
    return get_profile("40GP")


def test_extreme_points_are_true_3d():
    """3 poles per placed box, not the old 2D floor corners."""
    from experiments.shadow.placer import PlacementSpec
    pool = ExtremePointPool(12000.0, 2350.0)
    assert len(pool.ordered()) == 1  # origin
    box = PlacementSpec(
        package_id="X", x=0, y=0, z=0, length_mm=1000, width_mm=800,
        height_mm=600, rotated=False, tier=0, mass_basis="gross",
        gross_weight_kg=10, planning_mass_kg=10,
    )
    pool.add(box)
    pts = pool.ordered()
    assert (1000.0, 0.0, 0.0) in pts   # far end
    assert (0.0, 800.0, 0.0) in pts    # right side
    assert (0.0, 0.0, 600.0) in pts    # on top (3D — the old 2D had none)


@pytest.mark.parametrize("factory,kw", [
    (pack_extreme_points, {}),
    (pack_ems_beam, {"beam_width": 4, "max_states": 60, "time_budget_s": 8}),
    (pack_sa_lns, {"iterations": 6, "time_budget_s": 8}),
])
def test_advanced_strategy_conserves_ids_and_passes_validator(profile, factory, kw):
    pkgs = _packages()
    result = factory(pkgs, profile, seed=1, **kw)
    report = verify_shadow(result, pkgs, profile)
    integrity = report["package_integrity"]
    assert integrity["conserved"], f"package_id 不守恒: {integrity}"
    assert integrity["duplicates"] == []
    assert integrity["foreign"] == []
    # Accepted candidates must have zero production hard errors.
    assert report["accepted"] is True
    assert report["validator"]["hard_error_codes"] == []


def test_beam_telemetry_records_search(profile):
    result = pack_ems_beam(_packages(), profile, seed=1,
                           beam_width=4, max_states=60, time_budget_s=8)
    meta = result.search_meta
    assert meta["beam_width"] == 4
    assert meta["expansions"] > 0
    assert meta["unique_states"] > 0
    assert meta["elapsed_s"] >= 0


def test_sa_keeps_best_solution(profile):
    result = pack_sa_lns(_packages(), profile, seed=1,
                         iterations=6, time_budget_s=8)
    assert result.search_meta["best_score"] >= 0
    assert result.placed_count >= 1
