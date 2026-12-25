"""Phase D: the optional preferences must actually reach the solver.

Two things are checked here and they are different claims:

* the data layer still refuses to infer anything (no threshold, no guessing);
* the execution layer *moves cargo* when it is allowed to, and says so with
  numbers taken from the finished placements rather than from the input order.

Every "it moved" assertion is a comparison against the same run with the
preference switched off, on the same container and the same manifest.  The
fixture is five full-width cartons, so exactly one fits per metre of length and
the two ends of the box are far apart and unambiguous.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.services.loading import coordinates  # noqa: E402
from app.services.loading import loading_preferences as lprefs  # noqa: E402
from app.services.loading import n_layer  # noqa: E402
from app.services.loading import plan_service  # noqa: E402
from app.services.loading import preference_optimizer as po  # noqa: E402
from app.services.loading import space_analysis  # noqa: E402
from app.services.loading.container_specs import get_profile  # noqa: E402
from app.services.loading.manifest import CargoPackage, expand_packages  # noqa: E402

# target_layers=1 with both merge passes off keeps every carton its own stack:
# the fixture is about *where* a piece lands, not about stacking.
N_LAYER = {"strategy_code": "N_LAYER_CONSTRAINT_AWARE", "target_layers": 1,
           "merge_singles": False, "top_off_singles": False,
           "allow_rotation": True, "trial_mode": True}


# --------------------------------------------------------------------- fixtures
def _pkg(cargo_id, length=1170.0, width=2350.0, height=800.0, mass=200.0,
         case_id=None):
    return CargoPackage(
        cargo_id=cargo_id, description=cargo_id, package_type="CTN",
        quantity=1, package_count=1, length_mm=length, width_mm=width,
        height_mm=height, gross_weight_kg=mass, net_weight_kg=mass * 0.9,
        planning_mass_kg=mass, planning_mass_basis="per_package",
        physical_package_id=case_id or f"{cargo_id}-BOX",
        case_id=case_id or cargo_id, source_line_id=cargo_id,
        # Full-width cartons in one column: rotation would let two share a row
        # and make the expected x positions depend on the packer, not the rule.
        can_rotate_90=False,
    )


def _manifest():
    """Five 1170 mm cartons in a 5850 mm box: the row fills it end to end.

    Filling it exactly is deliberate.  ``balance_choice`` slides the whole load
    along the length when there is slack, which would make "distance to the door"
    depend on the centring step instead of on the preference.  With no slack the
    measured gap is the arrangement's own answer.
    """
    return [_pkg(name) for name in ("A-1", "B-1", "C-1", "D-1", "Z-1")]


def _plan(packages, prefs=None, strategy=None, code="20GP"):
    options = dict(strategy or N_LAYER)
    if prefs is not None:
        options["loading_preferences"] = prefs
    return plan_service.build_plan([], packages, get_profile(code),
                                   allow_stacking=True, strategy_options=options)


def _at(plan, cargo_id):
    for item in plan["cargo_coordinates"]:
        if str(item["cargo_id"]) == cargo_id:
            return item
    return None


def _door_gap(plan, cargo_id):
    piece = _at(plan, cargo_id)
    if piece is None:
        return None
    return round(plan["container"]["internal_length_mm"]
                 - (piece["x"] + piece["length_mm"]), 3)


# --------------------------------------------------------------------- axis
def test_axis_convention_is_declared_once():
    axis = coordinates.describe_axis()
    assert axis["x"].startswith("0=箱头")
    assert "箱门" in axis["door_zone"]
    assert "箱头" in axis["inner_zone"]
    assert coordinates.AXIS_SOURCE in axis["source"]


def test_door_distance_counts_from_the_door_plane():
    # A 5850 mm box with a 1000 mm piece at x=4850 is flush with the doors.
    assert coordinates.door_distance_mm(5850, 4850, 1000) == 0.0
    assert coordinates.door_distance_mm(5850, 0, 1000) == 4850.0
    # Missing geometry is unknown, never "at the door".
    assert coordinates.door_distance_mm(None, 0, 1000) is None
    assert coordinates.inner_distance_mm(None) is None


def test_zone_band_follows_the_corrected_direction():
    assert coordinates.zone_of(internal_length_mm=5850, x=4850,
                               length_mm=1000) == coordinates.DOOR_ZONE
    assert coordinates.zone_of(internal_length_mm=5850, x=0,
                               length_mm=1000) == coordinates.INNER_ZONE
    assert coordinates.zone_of(internal_length_mm=5850, x=2400,
                               length_mm=1000) == coordinates.MIDDLE_ZONE


def test_space_analysis_door_side_is_the_door_end_not_the_front():
    """The reversed ``x < 900 == DOOR_SIDE`` heuristic must be gone.

    Two mirrored loads make the direction unambiguous: cargo at the door leaves
    a free block at the front, cargo at the front leaves one at the door.  The
    old test would have labelled both of them the wrong way round.
    """
    container = {"internal_length_mm": 5850.0, "internal_width_mm": 2350.0,
                 "internal_height_mm": 2350.0}

    at_door = [{"cargo_id": "X", "x": 3000.0, "y": 0.0, "z": 0.0,
                "length_mm": 2850.0, "width_mm": 2350.0, "height_mm": 2000.0}]
    freed_at_front = space_analysis.analyze_space(
        {"solve": {"placements": at_door}}, container, "T1")
    front_block = [s for s in freed_at_front["free_spaces"]
                   if s["x_mm"] == 0.0 and s["width_mm"] == 2350.0
                   and s["z_mm"] == 0.0][0]
    assert front_block["length_mm"] == 3000.0
    assert front_block["accessibility"] == "INNER"

    at_front = [{"cargo_id": "X", "x": 0.0, "y": 0.0, "z": 0.0,
                 "length_mm": 3000.0, "width_mm": 2350.0, "height_mm": 2000.0}]
    freed_at_door = space_analysis.analyze_space(
        {"solve": {"placements": at_front}}, container, "T2")
    door_block = [s for s in freed_at_door["free_spaces"]
                  if s["z_mm"] == 0.0 and s["width_mm"] == 2350.0
                  and s["x_mm"] > 0.0][0]
    assert door_block["x_mm"] + door_block["length_mm"] == 5850.0
    assert door_block["accessibility"] == "DOOR_SIDE"


# --------------------------------------------------------------------- no effect by default
def test_without_a_config_block_the_plan_shape_is_unchanged():
    plan = _plan(_manifest())
    assert "loading_preferences" not in plan


def test_disabled_config_changes_nothing_but_is_recorded():
    packages = _manifest()
    baseline = _plan(packages)
    disabled = _plan(packages, {"version": 1, "enabled": False,
                                "oversized_near_door": {"enabled": True,
                                                        "package_ids": ["A-1"]}})
    assert disabled["loading_preferences"]["enabled"] is False
    assert disabled["loading_preferences"]["solver_executed"] is False
    assert disabled["cargo_coordinates"] == baseline["cargo_coordinates"]
    assert disabled["status"] == baseline["status"]


# --------------------------------------------------------------------- it really moves cargo
def test_oversized_preference_moves_the_piece_to_the_door():
    packages = _manifest()
    baseline = _plan(packages)
    before = _door_gap(baseline, "A-1")
    assert before == 4680.0  # first in the natural order -> against the front

    plan = _plan(packages, {"version": 1, "enabled": True,
                            "oversized_near_door": {"enabled": True,
                                                    "package_ids": ["A-1"]}})
    after = _door_gap(plan, "A-1")
    assert after == 0.0  # the row is packed from the front, so it lands flush with the doors
    assert after < before
    rule = plan["loading_preferences"]["rules"]["oversized_near_door"]
    assert rule["matched_package_count"] == 1
    assert rule["satisfied_count"] == 1
    assert rule["preferences"][0]["actual_zone"] == coordinates.DOOR_ZONE
    # Same cargo, same verdict: a preference is not a licence to drop a carton.
    assert plan["summary"]["placed_count"] == baseline["summary"]["placed_count"]
    assert plan["status"] == baseline["status"]


def test_bulky_preference_moves_the_piece_deep_inside():
    packages = _manifest()
    baseline = _plan(packages)
    assert _door_gap(baseline, "Z-1") == 0.0  # natural order puts it last, at the doors

    plan = _plan(packages, {"version": 1, "enabled": True,
                            "bulky_first_inside": {"enabled": True,
                                                   "package_ids": ["Z-1"]}})
    piece = _at(plan, "Z-1")
    assert piece["x"] == 0.0
    rule = plan["loading_preferences"]["rules"]["bulky_first_inside"]
    assert rule["satisfied_count"] == 1
    entry = rule["preferences"][0]
    assert entry["inner_distance_mm"] == 0.0
    assert entry["loading_order"] == lprefs.LOAD_FIRST
    assert plan["summary"]["placed_count"] == baseline["summary"]["placed_count"]


def test_inspection_preference_lands_at_the_door_and_reports_access():
    packages = _manifest()
    plan = _plan(packages, {"version": 1, "enabled": True,
                            "inspection_reserved_near_door": {
                                "enabled": True, "reserved_package_ids": ["A-1"]}})
    entry = plan["loading_preferences"]["rules"][
        "inspection_reserved_near_door"]["preferences"][0]
    assert entry["actual_zone"] == coordinates.DOOR_ZONE
    assert entry["door_distance_mm"] == 0.0
    assert entry["loading_order"] == lprefs.LOAD_LAST
    assert entry["blocked_by_cargo_ids"] == []
    assert entry["avoid_obstruction_met"] is True
    assert entry["preference_fully_met"] is True


def test_preference_never_trades_a_placement_for_a_score():
    """A prettier layout that carries one carton less must lose."""
    container = get_profile("20GP")
    pref = {"door_ids": ["A-1"], "inner_ids": []}
    preferred_at_door = [_FakeStack((1000, 2350), ["A-1"])]
    no_preference_met = [_FakeStack((1000, 2350), ["B-1"])]

    def rank(stacks, packages):
        score = (packages, -100.0, -1000.0, -2350.0, -2350000.0)
        return n_layer._rank_layout(score, [(s, 4850.0, 0.0, False) for s in stacks],
                                    container, pref)

    assert rank(preferred_at_door, 2) < rank(no_preference_met, 3)


def test_ranker_is_identity_when_no_preference_is_given():
    stack = _FakeStack((1000, 2350), ["A-1"])
    score = (3, -10.0, -1000.0, -2350.0, -2350000.0)
    assert n_layer._rank_layout(score, [(stack, 0.0, 0.0, False)],
                                get_profile("20GP"), None) == score


def test_preference_score_uses_the_emitted_position_not_the_input_order():
    stack = _FakeStack((1000, 2350), ["A-1"])
    container = get_profile("20GP")
    pref = {"door_ids": ["A-1"], "inner_ids": []}
    at_front = n_layer._preference_score([(stack, 0.0, 0.0, False)],
                                         container.internal_length_mm, pref)
    at_door = n_layer._preference_score([(stack, 4850.0, 0.0, False)],
                                        container.internal_length_mm, pref)
    assert at_front < at_door
    assert at_door > 0.99


# --------------------------------------------------------------------- honesty about the strategy
def test_two_layer_strategy_reports_the_preference_was_not_executed():
    packages = _manifest()
    strategy = {"strategy_code": "TWO_LAYER_WEIGHT_AWARE", "target_layers": 2,
                "allow_rotation": True, "trial_mode": True}
    baseline = _plan(packages, strategy=strategy)
    plan = _plan(packages, {"version": 1, "enabled": True,
                            "oversized_near_door": {"enabled": True,
                                                    "package_ids": ["A-1"]}},
                 strategy=strategy)
    block = plan["loading_preferences"]
    assert block["solver_executed"] is False
    assert block["execution_scope"]["solver_position_preference_executed"] is False
    assert po.NOT_EXECUTED_BY_STRATEGY in {f["code"] for f in block["findings"]}
    assert plan["cargo_coordinates"] == baseline["cargo_coordinates"]


# --------------------------------------------------------------------- conflicts
def test_same_package_wanted_at_both_ends_is_flagged_and_left_alone():
    packages = _manifest()
    baseline = _plan(packages)
    plan = _plan(packages, {
        "version": 1, "enabled": True,
        "oversized_near_door": {"enabled": True, "package_ids": ["A-1"]},
        "bulky_first_inside": {"enabled": True, "package_ids": ["A-1"]},
    })
    block = plan["loading_preferences"]
    assert "A-1" in block["conflicted_package_ids"]
    assert "PREFERENCE_CONFLICT" in {f["code"] for f in block["findings"]}
    # The conflicted piece is not biased in either direction, so its position is
    # the solver's own answer -- the same as the run with no preferences.
    assert _at(plan, "A-1") == _at(baseline, "A-1")
    assert block["rules"]["oversized_near_door"]["matched_package_count"] == 0
    assert block["rules"]["bulky_first_inside"]["matched_package_count"] == 0


def test_inspection_with_only_a_count_asks_for_a_selection():
    packages = _manifest()
    baseline = _plan(packages)
    plan = _plan(packages, {"version": 1, "enabled": True,
                            "inspection_reserved_near_door": {
                                "enabled": True, "required_count": 2}})
    block = plan["loading_preferences"]
    codes = {f["code"] for f in block["findings"]}
    assert "INSPECTION_SELECTION_REQUIRED" in codes
    assert block["rules"]["inspection_reserved_near_door"]["matched_package_count"] == 0
    assert block["solver_executed"] is False
    assert plan["cargo_coordinates"] == baseline["cargo_coordinates"]


def test_unresolved_package_id_is_reported_not_guessed():
    packages = _manifest()
    plan = _plan(packages, {"version": 1, "enabled": True,
                            "oversized_near_door": {
                                "enabled": True, "package_ids": ["NO-SUCH-BOX"]}})
    codes = {f["code"] for f in plan["loading_preferences"]["findings"]}
    assert "PREFERENCE_PACKAGE_ID_UNRESOLVED" in codes


# --------------------------------------------------------------------- measurement
def test_obstruction_is_detected_between_the_piece_and_the_door():
    piece = {"cargo_id": "INSPECT", "x": 3000.0, "y": 0.0, "z": 0.0,
             "length_mm": 800.0, "width_mm": 800.0, "height_mm": 600.0}
    blocker = {"cargo_id": "BLOCKER", "x": 3800.0, "y": 0.0, "z": 0.0,
               "length_mm": 800.0, "width_mm": 800.0, "height_mm": 600.0}
    beside = {"cargo_id": "BESIDE", "x": 3800.0, "y": 1200.0, "z": 0.0,
              "length_mm": 800.0, "width_mm": 800.0, "height_mm": 600.0}
    assert po._obstructed_by(piece, [piece, blocker, beside]) == ["BLOCKER"]


def test_top_load_on_inspection_goods_is_reported_not_hidden():
    packs = _manifest()
    plan = _plan(packs, {"version": 1, "enabled": True,
                         "inspection_reserved_near_door": {
                             "enabled": True, "reserved_package_ids": ["A-1"]}})
    # Force the condition the solver may legally produce: something on top.
    plan = dict(plan)
    plan["stacking_relationships"] = [
        {"cargo_id": "B-1", "supported_by": ["A-1"], "tier": 1}]
    bias = po.prepare({"version": 1, "enabled": True,
                       "inspection_reserved_near_door": {
                           "enabled": True, "reserved_package_ids": ["A-1"]}},
                      expand_packages(packs))
    measured = po.evaluate_plan(plan, bias)
    entry = measured["rules"][lprefs.RULE_INSPECTION][0]
    assert entry["topped_by_cargo_ids"] == ["B-1"]
    assert entry["avoid_top_load_met"] is False
    assert entry["preference_fully_met"] is False
    assert entry["reason"] == po.UNSATISFIED_TOP_LOAD


def test_recommended_sequence_marks_batches_without_claiming_a_simulation():
    packages = _manifest()
    plan = _plan(packages, {"version": 1, "enabled": True,
                            "bulky_first_inside": {"enabled": True,
                                                   "package_ids": ["Z-1"]},
                            "inspection_reserved_near_door": {
                                "enabled": True, "reserved_package_ids": ["A-1"]}})
    seq = plan["loading_preferences"]["recommended_loading_sequence"]
    assert seq["dynamic_loading_simulation_executed"] is False
    assert seq["solver_position_preference_executed"] is True
    order = [row["cargo_id"] for row in seq["sequence"]]
    assert order[0] == "Z-1"
    assert order[-1] == "A-1"


def test_band_is_reported_next_to_the_distance():
    packages = _manifest()
    plan = _plan(packages, {"version": 1, "enabled": True,
                            "oversized_near_door": {"enabled": True,
                                                    "package_ids": ["A-1"]}})
    block = plan["loading_preferences"]
    assert block["zone_band_mm"] == coordinates.DEFAULT_ZONE_BAND_MM
    entry = block["rules"]["oversized_near_door"]["preferences"][0]
    assert entry["zone_band_mm"] == block["zone_band_mm"]
    assert entry["door_distance_mm"] == 0.0


# --------------------------------------------------------------------- real workbook
SAMPLE = Path(__file__).resolve().parents[2] / "samples" / "PL-示例贸易-2026036.xlsx"


def _real_packages():
    from app.services.loading import cargo_adapter

    shipment = cargo_adapter.parse_document(SAMPLE.read_bytes(), SAMPLE.name)
    return cargo_adapter.adapt_packages(shipment)


def test_real_workbook_door_preference_moves_the_largest_case_to_the_door():
    """A sample shipment in a 40GP: the same cargo, arranged around the preference."""
    if not SAMPLE.exists():  # pragma: no cover - sample ships with the repo
        pytest.xfail("NOT_COVERED(REQ_SAMPLE): sample workbook not present")
    packages = _real_packages()
    expanded = expand_packages(packages)
    target = sorted(expanded, key=lambda p: -(p.length_mm * p.width_mm))[0].cargo_id
    strategy = {"strategy_code": "N_LAYER_CONSTRAINT_AWARE", "target_layers": 3,
                "allow_rotation": True, "trial_mode": True,
                "merge_singles": True, "top_off_singles": True}

    baseline = plan_service.build_plan([], packages, get_profile("40GP"),
                                       allow_stacking=True, strategy_options=strategy)
    before = _door_gap(baseline, target)
    assert before > 0

    plan = plan_service.build_plan(
        [], packages, get_profile("40GP"), allow_stacking=True,
        strategy_options={
            **strategy,
            "loading_preferences": {
                "version": 1, "enabled": True,
                "oversized_near_door": {"enabled": True, "package_ids": [target]},
            }})
    assert _door_gap(plan, target) == 0.0
    assert _door_gap(plan, target) < before
    # Nothing else changes: same cargo, same verdict.
    assert plan["summary"]["placed_count"] == baseline["summary"]["placed_count"]
    assert plan["status"] == baseline["status"]


def test_unsatisfiable_preference_never_costs_a_placement():
    """A 20GP cannot hold the whole sample shipment; the preference must not make it worse.

    The target is the largest case that *did* fit, so the question is purely
    positional: either it reaches the door, or the plan says by how much it
    missed -- and either way not one carton is lost to the attempt.
    """
    if not SAMPLE.exists():  # pragma: no cover
        pytest.xfail("NOT_COVERED(REQ_SAMPLE): sample workbook not present")
    packages = _real_packages()
    strategy = {"strategy_code": "N_LAYER_CONSTRAINT_AWARE", "target_layers": 3,
                "allow_rotation": True, "trial_mode": True,
                "merge_singles": True, "top_off_singles": True}

    baseline = plan_service.build_plan([], packages, get_profile("20GP"),
                                       allow_stacking=True, strategy_options=strategy)
    placed = {str(item["cargo_id"]) for item in baseline["cargo_coordinates"]}
    by_id = {p.cargo_id: p for p in expand_packages(packages)}
    target = max((cid for cid in placed if cid in by_id),
                 key=lambda cid: by_id[cid].length_mm * by_id[cid].width_mm)

    plan = plan_service.build_plan(
        [], packages, get_profile("20GP"), allow_stacking=True,
        strategy_options={
            **strategy,
            "loading_preferences": {
                "version": 1, "enabled": True,
                "oversized_near_door": {"enabled": True, "package_ids": [target]},
            }})
    assert plan["summary"]["placed_count"] >= baseline["summary"]["placed_count"]
    assert plan["status"] == baseline["status"]
    entry = plan["loading_preferences"]["rules"]["oversized_near_door"]["preferences"][0]
    assert entry["placed"] is True
    if not entry["satisfied"]:
        assert entry["reason"] == po.UNSATISFIED_NOT_AT_DOOR
        assert entry["door_distance_mm"] > coordinates.DEFAULT_ZONE_BAND_MM
        assert "PREFERENCE_NOT_MET_DOOR_SIDE" in {
            f["code"] for f in plan["loading_preferences"]["findings"]}


def test_multi_container_carries_the_preference_into_every_slot():
    """The multi-container path must not drop the block on the way to a slot."""
    from app.services.loading import multi_container as mc

    packages = [_pkg(f"K-{i}") for i in range(1, 11)]
    strategy = {"strategy_code": "N_LAYER_CONSTRAINT_AWARE", "target_layers": 1,
                "merge_singles": False, "top_off_singles": False,
                "allow_rotation": True, "trial_mode": True}
    baseline = mc.plan_multi_container(packages, ["20GP", "20GP"], strategy, {})
    plan = mc.plan_multi_container(
        packages, ["20GP", "20GP"],
        {**strategy, "loading_preferences": {
            "version": 1, "enabled": True,
            "oversized_near_door": {"enabled": True, "package_ids": ["K-5-BOX"]}}},
        {})
    assert plan["placed_count"] == baseline["placed_count"]
    blocks = [c.get("loading_preferences") for c in plan["containers"]]
    assert all(block is not None for block in blocks), "每个柜都要带上偏好回执"
    matched = [b["rules"]["oversized_near_door"]["matched_package_count"] for b in blocks]
    assert sum(matched) == 1  # the piece lives in exactly one container
    assert any(b["solver_executed"] for b in blocks)


# --------------------------------------------------------------------- helpers
class _FakeStack:
    """The two attributes the ranking functions read."""

    def __init__(self, foot, ids):
        self.foot = foot
        self._ids = list(ids)
        self.layers = len(ids)
        self.mass_kg = 100.0 * len(ids)

    def cargo_ids(self):
        return list(self._ids)
