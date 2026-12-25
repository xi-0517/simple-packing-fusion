"""Stage D simulator: read-only frozen comparison, explicitly PARTIAL."""

from __future__ import annotations

import copy

from app.services.rule_compiler import (
    STATUS_PARTIAL,
    canonical_hash,
    compare_rulesets,
)
from app.services.rule_compiler.compiler import _json_safe, normalize_ruleset


PACKAGE = {"cargo_id": "SIM-1", "length_mm": 500, "width_mm": 400,
           "height_mm": 300, "gross_weight_kg": 12.0}


def old_ruleset():
    return {"ruleset_id": "OLD", "version": "1", "rules": [
        {"rule_id": "A", "rule_name": "old", "constraint_type": "HARD", "priority": 1,
         "conditions": {"field": "case_id", "op": "starts_with", "value": "XY"},
         "actions": [{"action": "set_max_layers", "value": 2}]}]}


def new_ruleset():
    return {"ruleset_id": "NEW", "version": "2", "rules": [
        {"rule_id": "A", "rule_name": "new", "constraint_type": "HARD", "priority": 1,
         "conditions": {"field": "case_id", "op": "starts_with", "value": "XY"},
         "actions": [{"action": "set_max_layers", "value": 3}]}]}


class FakeValidation:
    def to_dict(self):
        return {"status": "CONDITIONAL", "findings": [], "balance": None}


def fake_solve(packages, **kwargs):
    return {
        "stopped": False,
        "result": {"per_bin": [{
            "slot": 0,
            "coords": [{"cargo_id": "SIM-1", "x": 0, "y": 0, "z": 0,
                        "length_mm": 500, "width_mm": 400, "height_mm": 300,
                        "rotated": False, "tier": 0, "support_below": [],
                        "mass_kg": 12.0, "warnings": []}],
            "unplaced_detail": [], "unplaced": []}]},
        "allocation": {"bins": [{"slot": 0, "container_code": "20GP"}]},
    }


def test_simulator_is_read_only_and_labels_partial():
    old, new, packages = old_ruleset(), new_ruleset(), [copy.deepcopy(PACKAGE)]
    before = (canonical_hash(normalize_ruleset(old)),
              canonical_hash(normalize_ruleset(new)),
              canonical_hash(_json_safe(packages)))
    result = compare_rulesets(
        old, new, packages=packages,
        solve_fn=fake_solve,
        validator_fn=lambda *a, **k: FakeValidation(),
        solve_kwargs={"container_codes": ["20GP"]})
    after = (canonical_hash(normalize_ruleset(old)),
             canonical_hash(normalize_ruleset(new)),
             canonical_hash(_json_safe(packages)))
    assert before == after
    assert result.status == STATUS_PARTIAL
    assert "PARTIAL" in " ".join(result.notes)
    assert result.old_output_hash != result.new_output_hash
    assert result.adapter_results["old"]["compiler_claims_pass"] is False
    assert result.adapter_results["new"]["validator_constraints_passed"] != \
        result.adapter_results["old"]["validator_constraints_passed"]


def test_simulator_uses_same_adapter_for_both_sides():
    calls = []

    def adapter(packages, compiled, **kwargs):
        calls.append((copy.deepcopy(packages), compiled.input_hash,
                      compiled.output_hash))
        return {
            "solver_status": "OK", "validation_status": "UNVERIFIED",
            "compiler_claims_pass": False, "solver_raw": {"stopped": False},
        }

    result = compare_rulesets(
        old_ruleset(), new_ruleset(), packages=[copy.deepcopy(PACKAGE)],
        adapter=adapter, validate_result=False)
    assert len(calls) == 2
    assert calls[0][0] == calls[1][0]
    assert calls[0][1] != calls[1][1]
    assert result.adapter_results["old"]["validation_status"] == "UNVERIFIED"
    assert result.to_dict()["status"] == STATUS_PARTIAL
