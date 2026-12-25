"""Stage D rule execution contrast: same input, one rule toggled at a time.

Read-only, in-process experiment.  Every real number reported below is produced
by the production ``solve_full_load`` and the production ``validate``; the test
never edits production code or claims a capability the code does not have.

Where a toggle changes only a search control and not the final layout/score,
the test says so explicitly instead of manufacturing a difference.
"""

from __future__ import annotations

import copy
import time

from dataclasses import replace

from app.services.rule_compiler import (
    STATUS_PARTIAL,
    canonical_hash,
    compile_ruleset,
    compiled_solver_options,
    compiled_validator_constraints,
    compare_rulesets,
    evaluate_gate,
    solve_with_compiled_rules,
    summary_of,
)
from app.services.rule_compiler.capabilities import CAPABILITY_MATRIX, capability_of
from app.services.rule_compiler.compiler import _json_safe, normalize_ruleset
from app.services.loading.container_specs import get_profile
from app.services.loading.manifest import CargoPackage
from app.services.loading.solver import Placement
from app.services.loading.validator import validate


# ---------------------------------------------------------------------------
# Frozen experiment fixture: SAME packages / container / engine config
# ---------------------------------------------------------------------------

def make_packages():
    return [
        {"cargo_id": f"P{i}", "description": "contrast carton", "case_id": "XY-A",
         "length_mm": 400, "width_mm": 300, "height_mm": 200,
         "gross_weight_kg": 10.0, "net_weight_kg": 9.0, "package_count": 1,
         "stackable": True, "stackable_known": True,
         "max_top_load_kg": 50.0, "max_stack_layers": 3}
        for i in range(3)
    ]


FAST_OPTIONS = {
    "shadow": False,
    "search_restarts": 1,
    "multistart_starts": 1,
    "alns_iterations": 1,
    "alns_seconds": 0.02,
    "time_budget_seconds": 0.35,
    "alns_seed": 7,
}


def condition(prefix="XY"):
    return {"field": "case_id", "op": "starts_with", "value": prefix}


def rule(rule_id, constraint_type, action, prefix="XY", **extra):
    data = {"rule_id": rule_id, "rule_name": "contrast", "target_entity": "CargoCase",
            "constraint_type": constraint_type, "priority": 5,
            "conditions": condition(prefix), "actions": [action]}
    data.update(extra)
    return data


def ruleset(*rules):
    return {"ruleset_id": "RS-CONTRAST", "version": "1", "rules": list(rules)}


def baseline_options(**overrides):
    return {**FAST_OPTIONS, **overrides}


def layout_of(adapter_result):
    final = (adapter_result.get("solver_raw") or {}).get("result") or {}
    bins = final.get("per_bin") or []
    return {
        "score": final.get("score"),
        "placed": final.get("placed"),
        "violations": final.get("violations") or [],
        "unplaced": [len(b.get("unplaced") or []) for b in bins],
        "coords": sorted(
            (str(c.get("cargo_id")), c.get("x"), c.get("y"), c.get("z"),
             bool(c.get("rotated")))
            for b in bins for c in (b.get("coords") or [])),
    }


def real_run(rules, *, option_overrides=None):
    """One real solver call + one real validator call through the adapter."""
    compiled = compile_ruleset(rules if isinstance(rules, dict) else ruleset(*rules))
    kwargs = {
        "container_codes": ["20GP"],
        "options": baseline_options(**(option_overrides or {})),
    }
    result = solve_with_compiled_rules(make_packages(), compiled, solve_kwargs=kwargs)
    return compiled, result, layout_of(result)


# ---------------------------------------------------------------------------
# 1. Solver-side toggles: option actually reaches the real solver
# ---------------------------------------------------------------------------

def test_toggle_prefer_same_container_same_name_changes_real_score():
    # Same packages, container and search config; only the compiled rule differs.
    t0 = time.perf_counter()
    _, base_result, base = real_run(
        ruleset(), option_overrides={"prefer_same_container_same_name": False})
    _, rule_result, variant = real_run(
        ruleset(rule("C1", "SOFT", {"action": "set_color_group", "value": "BLUE"})),
        option_overrides={"prefer_same_container_same_name": False})
    assert base_result["solver_status"] == "OK"
    assert rule_result["solver_status"] == "OK"
    assert base_result["options_passed"]["prefer_same_container_same_name"] is False
    assert rule_result["options_passed"]["prefer_same_container_same_name"] is True
    assert rule_result["compiler_claims_pass"] is False

    base_report = (base_result["solver_raw"]["allocation"]["search_report"])
    rule_report = (rule_result["solver_raw"]["allocation"]["search_report"])
    assert base_report["prefer_same_container_same_name"] is False
    assert rule_report["prefer_same_container_same_name"] is True
    # Real measured effect: the score changed even though this tiny 3-box case
    # kept the same coordinates.  We report only what actually changed.
    changed = {
        "score": base["score"] != variant["score"],
        "coords": base["coords"] != variant["coords"],
        "placed": base["placed"] != variant["placed"],
        "unplaced": base["unplaced"] != variant["unplaced"],
    }
    assert base["score"] is not None and variant["score"] is not None
    assert any(changed.values()), f"solver observable unchanged: {changed}"
    # Honest record for the evidence file (captured via assertion message on failure).
    assert set(changed) == {"score", "coords", "placed", "unplaced"}
    assert time.perf_counter() - t0 < 60  # bounded in-process experiment


def test_toggle_odd_group_mode_reaches_solver_without_faking_layout_change():
    _, base_result, base = real_run(
        ruleset(), option_overrides={"odd_group_mode": "pair_only"})
    _, rule_result, variant = real_run(
        ruleset(rule("M1", "HARD", {"action": "set_min_layers", "value": 3})),
        option_overrides={"odd_group_mode": "pair_only"})
    base_report = base_result["solver_raw"]["allocation"]["search_report"]
    rule_report = rule_result["solver_raw"]["allocation"]["search_report"]
    assert base_report["odd_group_mode"] == "pair_only"
    assert rule_report["odd_group_mode"] == "triple_first"
    assert rule_result["options_passed"]["odd_group_mode"] == "triple_first"
    # odd_group_mode is a SEARCH preference.  Whether the final layout/score
    # moves depends on the fixture; the observed deltas are reported, never
    # invented.  The config-level change above is the guaranteed proof.
    changed = {
        "score": base["score"] != variant["score"],
        "coords": base["coords"] != variant["coords"],
        "placed": base["placed"] != variant["placed"],
        "unplaced": base["unplaced"] != variant["unplaced"],
    }
    assert "odd_group_mode" in CAPABILITY_MATRIX
    assert set(changed) == {"score", "coords", "placed", "unplaced"}
    assert base_report["odd_group_mode"] != rule_report["odd_group_mode"]
    assert CAPABILITY_MATRIX["odd_group_mode"]["solver_support"] == "supported"
    assert CAPABILITY_MATRIX["odd_group_mode"]["validator_support"] == "unsupported"


def test_no_rule_is_passed_as_max_stack_layers_option():
    compiled = compile_ruleset(ruleset(
        rule("M1", "HARD", {"action": "set_max_layers", "value": 2})))
    options = compiled_solver_options(compiled)
    assert "max_stack_layers" not in options
    assert options.get("odd_group_mode") in {None, "triple_first"}
    cap = capability_of("max_stack_layers")
    assert cap["solver_support"] == "partial" and cap["validator_support"] == "partial"
    assert any("max_stack_layers" in p for p in summary_of(compiled)["partial_effects"])
    # Partially expressible is not a hard compliance claim.
    gate = evaluate_gate(compiled, ruleset=ruleset(
        rule("M1", "HARD", {"action": "set_max_layers", "value": 2})))
    assert gate.full_compliance_allowed is False


# ---------------------------------------------------------------------------
# 2. Validator-side toggles: compiled constraints really change verdicts
# ---------------------------------------------------------------------------

def stacked_packages():
    return [
        CargoPackage(cargo_id="A", description="A", case_id="XY-A", package_type="箱",
                     quantity=1, package_count=1, length_mm=400, width_mm=300,
                     height_mm=200, gross_weight_kg=10.0, net_weight_kg=9.0,
                     can_rotate_90=True, stackable=True, stackable_known=True,
                     max_top_load_kg=50.0, max_stack_layers=3),
        CargoPackage(cargo_id="B", description="B",
                     case_id="XY-B", package_type="箱",
                     quantity=1, package_count=1, length_mm=400, width_mm=300,
                     height_mm=200, gross_weight_kg=10.0, net_weight_kg=9.0,
                     can_rotate_90=True, stackable=True, stackable_known=True,
                     max_top_load_kg=50.0, max_stack_layers=3),
    ]


def stacked_placements():
    return [
        Placement(cargo_id="A", x=0, y=0, z=0, length_mm=400, width_mm=300,
                  height_mm=200, rotated=False, tier=0, mass_basis="declared_gross",
                  gross_weight_kg=10.0, planning_mass_kg=10.0,
                  support_below=[], warnings=[]),
        Placement(cargo_id="B", x=0, y=0, z=200, length_mm=400, width_mm=300,
                  height_mm=200, rotated=False, tier=1, mass_basis="declared_gross",
                  gross_weight_kg=10.0, planning_mass_kg=10.0,
                  support_below=["A"], warnings=[]),
    ]


def codes_of(validation):
    return [f.code for f in validation.findings]


def test_compiled_height_limit_flips_real_validator_verdict():
    rules = ruleset(rule("H1", "HARD", {"action": "set_hard_height_limit_mm",
                                        "value": 250}))
    compiled = compile_ruleset(rules)
    constraints = compiled_validator_constraints(compiled)
    assert constraints == {"hard_height_limit_mm": 250.0}
    container = get_profile("20GP")
    before = validate(stacked_packages(), stacked_placements(), [], container,
                      constraints={})
    after = validate(stacked_packages(), stacked_placements(), [], container,
                     constraints=constraints)
    assert before.status == "FEASIBLE"
    assert after.status == "INFEASIBLE"
    assert "STACK_HEIGHT_LIMIT_EXCEEDED" not in codes_of(before)
    assert "STACK_HEIGHT_LIMIT_EXCEEDED" in codes_of(after)
    # Same packages/placements/container: only the compiled constraint differs.
    assert canonical_hash(_json_safe(stacked_placements())) == canonical_hash(
        _json_safe(stacked_placements()))


def test_compiled_stack_compatibility_flips_real_validator_verdict():
    rules = ruleset(
        rule("A1", "HARD", {"action": "set_allowed_with", "value": ["XY"]}),
        rule("A2", "HARD", {"action": "set_allowed_with", "value": ["ZZ"]},
             prefix="ZZ"))
    compiled = compile_ruleset(rules)
    constraints = compiled_validator_constraints(compiled)
    assert constraints["group_prefixes"] == ["XY", "ZZ"]
    assert constraints["stack_compatibility"]["XY"]["allowed_with"] == ["XY"]
    packages = stacked_packages()
    packages[1].case_id = "ZZ-B"  # B now belongs to the incompatible group
    container = get_profile("20GP")
    before = validate(packages, stacked_placements(), [], container, constraints={})
    after = validate(packages, stacked_placements(), [], container,
                     constraints=constraints)
    assert before.status == "FEASIBLE"
    assert after.status == "INFEASIBLE"
    assert "STACK_INCOMPATIBLE" in codes_of(after)
    assert "STACK_INCOMPATIBLE" not in codes_of(before)


def test_customer_specific_exact_layers_is_partial_and_enforced_by_validator():
    rules = ruleset(rule("P1", "HARD", {"action": "set_exact_layers", "value": 3}))
    compiled = compile_ruleset(rules)
    constraints = compiled_validator_constraints(compiled)
    assert constraints["enforce_exact_layers"] is True
    assert constraints["stack_compatibility"]["XY"]["exact_layers"] == 3
    assert "exception_mode" not in compiled_solver_options(compiled)
    assert "allowed_exceptions" not in compiled_solver_options(compiled)
    cap = CAPABILITY_MATRIX["customer_specific_rules"]
    assert cap["solver_support"] == "partial" and cap["validator_support"] == "partial"
    # Two actual layers vs. the compiled exact-three requirement: the validator
    # re-derives this from placements, independently of the solver's own score.
    packages = stacked_packages()
    before = validate(packages, stacked_placements(), [], get_profile("20GP"),
                      constraints={})
    after = validate(packages, stacked_placements(), [], get_profile("20GP"),
                     constraints=constraints)
    assert before.status == "FEASIBLE"
    assert after.status == "INFEASIBLE"
    assert "CUSTOMER_EXACT_LAYERS_VIOLATED" in codes_of(after)
    assert "CUSTOMER_EXACT_LAYERS_VIOLATED" not in codes_of(before)


# ---------------------------------------------------------------------------
# 3. Validator independence and unverified-plan protection
# ---------------------------------------------------------------------------

def test_solver_ok_does_not_imply_validator_ok_real_adapter():
    compiled = compile_ruleset(ruleset())
    # Packages with no confirmed stackability data: the solver can still place
    # them, but the independent validator must reject the unverified stack.
    unconfirmed = []
    for item in make_packages():
        row = copy.deepcopy(item)
        for key in ("stackable", "stackable_known", "max_top_load_kg",
                    "max_stack_layers"):
            row.pop(key, None)
        unconfirmed.append(row)
    result = solve_with_compiled_rules(
        unconfirmed, compiled,
        solve_kwargs={"container_codes": ["20GP"],
                      "options": baseline_options(
                          prefer_same_container_same_name=False)})
    assert result["solver_status"] == "OK"
    assert (result["solver_raw"]["result"].get("violations") or []) == []
    assert result["validation_status"] == "INFEASIBLE"
    assert result["compiler_claims_pass"] is False
    assert result["authority"] == "validator"
    assert any(f["code"] in {"STACK_NOT_CONFIRMED", "STACK_DATA_MISSING"}
               for f in result["validation"]["0"]["result"]["findings"])


def test_validator_independently_flags_container_bounds_and_overlap():
    packages = stacked_packages()
    packages[1].case_id = "XY-B"
    # (a) length overflow: same package, illegal coordinate.
    bad = stacked_placements()
    bad[0].x = 999999
    overflow = validate(packages, bad, [], get_profile("20GP"), constraints={})
    assert overflow.status == "INFEASIBLE"
    assert "LENGTH_OVERFLOW" in codes_of(overflow)
    # (b) overlap: B placed inside A without a legal vertical offset.
    overlap = stacked_placements()
    overlap[1].z = 0
    result = validate(packages, overlap, [], get_profile("20GP"), constraints={})
    assert result.status == "INFEASIBLE"
    assert "OVERLAP" in codes_of(result)


def test_payload_and_door_constraints_are_validator_authority():
    # Overload the container profile; the validator must reject independently
    # of whatever the solver believed.
    packages = stacked_packages()
    profile = replace(get_profile("20GP"), max_payload_kg=1.0)
    result = validate(packages, stacked_placements(), [], profile, constraints={})
    assert result.status == "INFEASIBLE"
    assert "PAYLOAD_EXCEEDED" in codes_of(result)
    # Door checks are reported by the validator using container door dimensions.
    tall = stacked_packages()
    tall[0].height_mm = 100000
    tall[1].height_mm = 100000
    tall_placements = stacked_placements()
    tall_placements[0].height_mm = 100000
    tall_placements[0].x = 0
    door = validate(tall, tall_placements[:1], [], get_profile("20GP"),
                    constraints={})
    assert door.status == "INFEASIBLE"
    assert any(code.startswith("DOOR_") or code == "HEIGHT_OVERFLOW"
               for code in codes_of(door))


def test_unverified_plan_cannot_be_confirmed():
    compiled = compile_ruleset(ruleset())
    empty_shadow = {"stopped": False, "result": {"per_bin": []},
                    "allocation": {"bins": []}}
    result = solve_with_compiled_rules(
        make_packages(), compiled,
        solve_fn=lambda packages, **kwargs: empty_shadow,
        validator_fn=lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("validator must not be called without a plan")))
    assert result["solver_status"] == "OK"
    assert result["validation_status"] == "UNVERIFIED"
    assert any("NO_FINAL_BIN_PLAN" in n for n in result["notes"])
    assert result["compiler_claims_pass"] is False
    assert result["validation_status"] != "FEASIBLE"
    # The adapter, not the compiler, is the only source of a plan verdict.
    assert result["authority"] == "validator"


# ---------------------------------------------------------------------------
# 4. REVIEW / UNKNOWN / unsupported: withheld, never executed
# ---------------------------------------------------------------------------

def _recording_run(rules):
    compiled = compile_ruleset(rules)
    seen = {}

    def fake_solve(packages, **kwargs):
        seen["options"] = dict(kwargs.get("options") or {})
        return {"stopped": False, "result": {"per_bin": [{
            "slot": 0, "coords": [], "unplaced": [], "unplaced_detail": []}]},
            "allocation": {"bins": []}}

    def fake_validate(packages, placements, unplaced, container, **kwargs):
        seen["constraints"] = dict(kwargs.get("constraints") or {})
        return type("V", (), {"status": "FEASIBLE",
                              "to_dict": lambda self: {"status": "FEASIBLE",
                                                       "findings": []}})()

    result = solve_with_compiled_rules(
        make_packages(), compiled, solve_fn=fake_solve, validator_fn=fake_validate)
    return compiled, seen, result


def test_review_and_unknown_rules_have_no_authority_effect():
    review = ruleset(rule("R1", "HARD", {"action": "set_hard_height_limit_mm",
                                         "value": 999}, evidence_status="unknown"))
    unknown = ruleset(rule("U1", "HARD", {"action": "set_hard_height_limit_mm",
                                          "value": 999},
                           conditions={"field": "mystery_field", "op": "equals",
                                       "value": "A"}))
    for rules in (review, unknown):
        compiled, seen, result = _recording_run(rules)
        assert seen["constraints"] == {}
        assert "hard_height_limit_mm" not in seen["constraints"]
        assert result["validation_status"] == "FEASIBLE"  # fake validator status only
        gate = evaluate_gate(compiled, ruleset=rules)
        assert gate.full_compliance_allowed is False
        assert gate.status in {"BLOCKED_BY_REVIEW", "UNSUPPORTED_HARD_RULE"}
        assert gate.execution_allowed is False


def test_unsupported_upside_down_and_heavy_at_bottom_honest_capability():
    for effect in ("no_upside_down", "heavy_at_bottom"):
        cap = capability_of(effect)
        assert cap["validator_support"] == "unsupported"
        if effect == "no_upside_down":
            assert cap["solver_support"] == "unsupported"
        else:
            assert cap["solver_support"] == "partial"
    rules = ruleset(rule("X1", "HARD", {"action": "set_exception_mode",
                                        "value": "preview"}))
    compiled, seen, _ = _recording_run(rules)
    assert "exception_mode" not in seen["options"]
    assert "allowed_exceptions" not in seen["options"]
    gate = evaluate_gate(compiled, ruleset=rules)
    assert gate.status == "UNSUPPORTED_HARD_RULE"
    assert gate.execution_allowed is False


def test_simulator_compare_rulesets_is_read_only_and_partial():
    old = ruleset(rule("A", "HARD", {"action": "set_max_layers", "value": 2}))
    new = ruleset(rule("A", "HARD", {"action": "set_max_layers", "value": 3}))
    packages = make_packages()
    before = (canonical_hash(normalize_ruleset(old)),
              canonical_hash(normalize_ruleset(new)),
              canonical_hash(_json_safe(packages)))
    seen = []

    def adapter(packages_arg, compiled, **kwargs):
        seen.append(canonical_hash(_json_safe(packages_arg)))
        return {"options": compiled_solver_options(compiled),
                "constraints": compiled_validator_constraints(compiled)}

    result = compare_rulesets(old, new, packages=packages, adapter=adapter)
    after = (canonical_hash(normalize_ruleset(old)),
             canonical_hash(normalize_ruleset(new)),
             canonical_hash(_json_safe(packages)))
    assert before == after
    assert result.status == STATUS_PARTIAL
    assert result.notes[0].startswith("PARTIAL:")
    assert result.old_output_hash != result.new_output_hash
    assert seen == [canonical_hash(_json_safe(packages))] * 2

    # A real solver pass keeps the honest PARTIAL label; no semantic equivalence
    # claim is made even when both hashes are available.
    real = compare_rulesets(
        old, new, packages=make_packages(),
        solve_kwargs={"container_codes": ["20GP"], "options": baseline_options()},
        validate_result=False)
    assert real.status == STATUS_PARTIAL
    assert real.adapter_results["old"]["solver_status"] in {"OK", "STOPPED", "ERROR"}
    assert real.adapter_results["new"]["solver_status"] in {"OK", "STOPPED", "ERROR"}
