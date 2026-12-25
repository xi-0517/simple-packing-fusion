"""Stage D adapter: real Solver call, real Validator call, honest UNVERIFIED."""

from __future__ import annotations

import copy

from app.services.rule_compiler import (
    compile_ruleset,
    compiled_solver_options,
    compiled_validator_constraints,
    solve_with_compiled_rules,
)


PACKAGE = {
    "cargo_id": "PKG-1",
    "description": "benign test carton",
    "length_mm": 400,
    "width_mm": 300,
    "height_mm": 200,
    "gross_weight_kg": 10.0,
    "package_count": 1,
}


def shadow():
    return {
        "stopped": False,
        "result": {
            "per_bin": [{
                "slot": 0,
                "coords": [{
                    "cargo_id": "PKG-1", "x": 0, "y": 0, "z": 0,
                    "length_mm": 400, "width_mm": 300, "height_mm": 200,
                    "rotated": False, "tier": 0, "support_below": [],
                    "mass_kg": 10.0, "warnings": [],
                }],
                "unplaced_detail": [], "unplaced": [],
            }],
        },
        "allocation": {"bins": [{"slot": 0, "container_code": "20GP"}]},
    }


class FakeValidation:
    def __init__(self, status):
        self.status = status

    def to_dict(self):
        return {"status": self.status, "findings": [], "balance": None}


def test_adapter_passes_compiled_options_to_injected_solver():
    compiled = compile_ruleset({
        "ruleset_id": "RS-A", "version": "1",
        "rules": [{"rule_id": "P1", "rule_name": "preference", "constraint_type": "SOFT",
                   "priority": 1, "actions": [{"action": "set_color_group", "value": "BLUE"}]},
                  {"rule_id": "H1", "rule_name": "height", "constraint_type": "HARD",
                   "priority": 9, "conditions": {"field": "case_id", "op": "starts_with", "value": "XY"},
                   "actions": [{"action": "set_hard_height_limit_mm", "value": 2100}]}],
    })
    seen = {}

    def fake_solve(packages, **kwargs):
        seen["options"] = dict(kwargs.get("options") or {})
        seen["packages"] = copy.deepcopy(packages)
        return shadow()

    def fake_validate(packages, placements, unplaced, container, **kwargs):
        seen["constraints"] = dict(kwargs.get("constraints") or {})
        seen["placements"] = placements
        return FakeValidation("FEASIBLE")

    result = solve_with_compiled_rules(
        [PACKAGE], compiled, solve_fn=fake_solve, validator_fn=fake_validate,
        solve_kwargs={"options": {"search_restarts_probe": 7}})
    assert seen["options"]["search_restarts_probe"] == 7
    for key, value in compiled_solver_options(compiled).items():
        assert seen["options"][key] == value
    assert seen["constraints"] == compiled_validator_constraints(compiled)
    assert seen["constraints"]["hard_height_limit_mm"] == 2100
    assert len(seen["placements"]) == 1
    assert result["validation_status"] == "FEASIBLE"
    assert result["compiler_claims_pass"] is False
    assert result["authority"] == "validator"


def test_adapter_reports_validator_verdict_not_its_own_pass():
    compiled = compile_ruleset({"ruleset_id": "RS-B", "version": "1", "rules": []})
    result = solve_with_compiled_rules(
        [PACKAGE], compiled,
        solve_fn=lambda packages, **kwargs: shadow(),
        validator_fn=lambda *args, **kwargs: FakeValidation("INFEASIBLE"))
    assert result["validation_status"] == "INFEASIBLE"
    assert result["compiler_claims_pass"] is False


def test_adapter_is_unverified_when_validator_cannot_be_invoked():
    compiled = compile_ruleset({"ruleset_id": "RS-C", "version": "1", "rules": []})

    def broken_validator(*args, **kwargs):
        raise TypeError("validator shape mismatch")

    result = solve_with_compiled_rules(
        [PACKAGE], compiled,
        solve_fn=lambda packages, **kwargs: shadow(),
        validator_fn=broken_validator)
    assert result["validation_status"] == "UNVERIFIED"
    assert any("VALIDATOR" in note or "UNKNOWN" in note for note in result["notes"])


def test_adapter_never_forwards_exception_preview_options():
    compiled = compile_ruleset({
        "ruleset_id": "RS-D", "version": "1",
        "rules": [{"rule_id": "X1", "rule_name": "bad exception", "constraint_type": "HARD",
                   "actions": [{"action": "set_exception_mode", "value": "preview"}]}],
    })
    seen = {}

    def fake_solve(packages, **kwargs):
        seen["options"] = dict(kwargs.get("options") or {})
        return shadow()

    result = solve_with_compiled_rules(
        [PACKAGE], compiled, solve_fn=fake_solve,
        validator_fn=lambda *a, **k: FakeValidation("CONDITIONAL"))
    assert "exception_mode" not in seen["options"]
    assert "allowed_exceptions" not in seen["options"]
    assert result["validation_status"] == "CONDITIONAL"


def test_adapter_invokes_real_solve_full_load_with_benign_package():
    """One real call attempt.  Status is reported verbatim; no PASS is faked."""
    compiled = compile_ruleset({"ruleset_id": "RS-REAL", "version": "1", "rules": []})
    options = {
        "shadow": False,
        "search_restarts": 1,
        "multistart_starts": 1,
        "alns_iterations": 1,
        "alns_seconds": 0.05,
        "time_budget_seconds": 0.5,
    }
    result = solve_with_compiled_rules(
        [copy.deepcopy(PACKAGE)], compiled,
        solve_kwargs={"container_codes": ["20GP"], "options": options})
    assert result["solver_status"] in {"OK", "STOPPED", "ERROR"}
    assert isinstance(result["solver_raw"], dict)
    assert result["validation_status"] in {
        "FEASIBLE", "CONDITIONAL", "INFEASIBLE", "NOT_ENOUGH_DATA", "UNVERIFIED", "NOT_RUN"}
    assert result["compiler_claims_pass"] is False
