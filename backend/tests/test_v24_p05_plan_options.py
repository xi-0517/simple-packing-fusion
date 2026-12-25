"""Several plans may be offered; every one of them must actually carry the cargo.

The distinction this file protects: "装得下" is a set of placements the solver
produced and the validator re-judged, not a volume comparison.  So the tests ask
the hard question -- does every offered option place every package? -- rather
than checking that the numbers look plausible.
"""

from __future__ import annotations

from app.services.loading.manifest import CargoPackage
from app.services.loading.multi_container import plan_multi_container
from app.services.loading.option_generator import (
    candidate_compositions, generate_options, measure,
)

STRATEGY = {"strategy_code": "N_LAYER_CONSTRAINT_AWARE"}


def _carton(index: int, *, length: float = 1200, width: float = 800,
            height: float = 700, mass: float = 200.0,
            stackable: bool = True, layers: int | None = 2) -> CargoPackage:
    return CargoPackage(
        cargo_id=f"P{index}", description=f"Carton {index}", package_type="纸箱",
        quantity=1, package_count=1, length_mm=length, width_mm=width,
        height_mm=height, gross_weight_kg=mass, net_weight_kg=None,
        can_rotate_90=True, stackable=stackable, stackable_known=True,
        max_stack_layers=layers,
    )


def _payload(package: CargoPackage) -> dict:
    return package.to_dict()


def _options(packages, **kwargs):
    settings = {"strategy": STRATEGY, "allow_stacking": True,
                "max_containers": 3, "max_options": 4, "time_budget_s": 60}
    settings.update(kwargs)
    return generate_options(packages, **settings)


# ------------------------------------------------------------------ the promise
def test_every_offered_option_places_every_package():
    packages = [_carton(i) for i in range(1, 7)]
    result = _options(packages)
    assert result["ok"] is True
    assert result["options"], "no option was offered for cargo that clearly fits"
    for option in result["options"]:
        placed = sum(c["placed_count"] for c in option["containers"])
        assert placed == len(packages), (
            f"{option['label']} was offered while placing only {placed}/{len(packages)}")
        assert option["all_placed"] is True
        assert option["summary"]["placed_count"] == len(packages)


def test_an_option_never_reports_a_clean_status_while_the_validator_complains():
    packages = [_carton(i) for i in range(1, 7)]
    for option in _options(packages)["options"]:
        if option["blocking"]:
            assert option["status"] == "INVALID"
        else:
            assert option["status"] in ("FEASIBLE", "CONDITIONAL")


def test_requirements_state_what_the_manifest_needs():
    packages = [_carton(1, length=2000, width=1000, height=800, mass=300),
                _carton(2, length=2000, width=1000, height=800, mass=300)]
    need = measure(packages).to_dict()
    assert need["package_count"] == 2
    assert need["volume_m3"] == 3.2
    assert need["floor_area_m2"] == 4.0
    assert need["mass_kg"] == 600.0
    assert need["max_height_mm"] == 800.0


# ------------------------------------------------------------------ the refusals
def test_a_composition_that_cannot_hold_the_volume_is_refused_with_the_number():
    need = measure([_carton(i, length=2000, width=1000, height=2000)
                    for i in range(1, 31)])
    _codes, refused = candidate_compositions(need, max_containers=1, limit=5)
    codes = {item["reason_code"] for item in refused}
    assert "VOLUME_EXCEEDS_CAPACITY" in codes
    detail = next(item for item in refused
                  if item["reason_code"] == "VOLUME_EXCEEDS_CAPACITY")
    # The message must carry the arithmetic, not just a verdict.
    assert f"{need.volume_m3:.2f}" in detail["reason"]


def test_floor_area_is_a_hard_bound_only_when_nothing_can_stack():
    packages = [_carton(i, length=2000, width=2000, height=900, stackable=False,
                        layers=None) for i in range(1, 7)]
    need = measure(packages)
    assert need.stackable is False
    _codes, refused = candidate_compositions(need, max_containers=1, limit=5)
    assert any(item["reason_code"] == "FLOOR_EXCEEDS_WHEN_NOT_STACKABLE"
               for item in refused)


def test_a_stackable_manifest_is_not_refused_by_floor_area():
    packages = [_carton(i, length=2000, width=2000, height=900, stackable=True,
                        layers=3) for i in range(1, 7)]
    need = measure(packages)
    assert need.stackable is True
    codes, refused = candidate_compositions(need, max_containers=1, limit=5)
    assert codes, "a stackable manifest was refused before the solver saw it"
    assert not any(item["reason_code"] == "FLOOR_EXCEEDS_WHEN_NOT_STACKABLE"
                   for item in refused)


# ------------------------------------------------------------------ stacking flag
def test_forbidding_stacking_pins_the_search_to_one_layer():
    packages = [_carton(i, height=1200) for i in range(1, 7)]
    result = _options(packages, allow_stacking=False)
    assert result["settings"]["stacking"] == "NONE"
    assert result["settings"]["effective_strategy"]["target_layers"] == 1
    for option in result["options"]:
        assert all(c["stacked_count"] == 0 for c in option["containers"])


def test_allowing_stacking_does_not_pin_the_layer_count():
    packages = [_carton(i) for i in range(1, 7)]
    settings = _options(packages, allow_stacking=True)["settings"]
    assert settings["stacking"] == "TRIAL_OR_VERIFIED"
    assert "target_layers" not in settings["effective_strategy"]


# ------------------------------------------------------------------ adopt path
def test_the_adopted_plan_is_the_plan_that_was_offered():
    packages = [_carton(i) for i in range(1, 7)]
    option = _options(packages)["options"][0]
    result = plan_multi_container(
        packages, option["container_codes"], STRATEGY, None,
        assignment=option["assignment"])
    assert result["placed_count"] == len(packages)
    assert not result["unplaced"]
    offered = [c["placed_count"] for c in option["containers"]]
    adopted = [c["summary"]["placed_count"] for c in result["containers"]]
    assert adopted == offered


def test_an_assignment_with_the_wrong_number_of_slots_is_refused():
    packages = [_carton(i) for i in range(1, 4)]
    result = plan_multi_container(packages, ["40GP", "40GP"], STRATEGY, None,
                                  assignment=[["P1", "P2", "P3"]])
    assert result["ok"] is False
    assert result["conflicts"][0]["code"] == "ASSIGNMENT_SLOT_MISMATCH"


# ------------------------------------------------------------------ HTTP layer
def test_the_endpoint_returns_the_option_set(app_env):
    packages = [_payload(_carton(i)) for i in range(1, 7)]
    response = app_env.post("/api/v1/loading/plan-options", json={
        "packages": packages, "max_containers": 2, "time_budget_s": 30,
    })
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["ok"] is True
    assert data["options"][0]["recommended"] is True
    assert data["requirements"]["package_count"] == 6


def test_the_endpoint_refuses_a_manifest_it_cannot_read(app_env):
    response = app_env.post("/api/v1/loading/plan-options", json={
        "packages": [{"cargo_id": "X", "unknown_field": 1}],
    })
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_MANIFEST"


def test_a_plan_that_leaves_a_container_empty_is_not_offered():
    """Two containers with one of them empty is a one-container plan at twice the price."""
    packages = [_carton(i) for i in range(1, 4)]
    result = generate_options(packages, strategy=STRATEGY, allow_stacking=True,
                              max_containers=2, max_options=6, time_budget_s=60)
    for option in result["options"]:
        assert all(c["placed_count"] > 0 for c in option["containers"]), (
            f"{option['label']} was offered with an empty container")
    assert any(item["reason_code"] == "EMPTY_CONTAINER" for item in result["rejected"])
