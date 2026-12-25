"""Stage D review gate: unresolved REVIEW is explicit, never silently skipped.

All assertions use the additive gate module only; production sources are not
edited.  ``compile_ruleset`` is the real compiler and ``evaluate_gate`` is a
pure function over its output.
"""

from __future__ import annotations

import copy
from dataclasses import FrozenInstanceError

import pytest

from app.services.rule_compiler import (
    BLOCKED_BY_REVIEW,
    CLEARED,
    CLEARED_WITH_DEVIATIONS,
    GATE_STATUSES,
    NEEDS_HUMAN_REVIEW,
    UNSUPPORTED_HARD_RULE,
    GateDecision,
    ReviewItem,
    compile_ruleset,
    compiled_solver_options,
    compiled_validator_constraints,
    evaluate_gate,
)
from app.services.rule_compiler.capabilities import CAPABILITY_MATRIX, capability_of


def make_rule(rule_id="R1", constraint_type="HARD", **overrides):
    data = {
        "rule_id": rule_id,
        "rule_name": "测试规则",
        "target_entity": "CargoCase",
        "constraint_type": constraint_type,
        "priority": 10,
        "conditions": {"field": "case_id", "op": "starts_with", "value": "XY"},
        "actions": [{"action": "set_max_layers", "value": 2}],
    }
    data.update(overrides)
    return data


def make_ruleset(*rules):
    return {"ruleset_id": "RS-GATE", "version": "1", "rules": list(rules)}


def decide(rules, resolutions=None):
    ruleset = make_ruleset(*rules)
    compiled = compile_ruleset(ruleset)
    return compiled, evaluate_gate(compiled, resolutions=resolutions, ruleset=ruleset)


# ---------------------------------------------------------------------------
# 1. No silent skip / explicit decisions
# ---------------------------------------------------------------------------

def test_gate_is_pure_deterministic_and_hash_stable():
    rules = [make_rule(evidence_status="unknown")]
    a = decide(rules)[1]
    b = decide(copy.deepcopy(rules))[1]
    assert isinstance(a, GateDecision)
    assert all(isinstance(i, ReviewItem) for i in a.review_items)
    assert a.to_dict() == b.to_dict()
    assert a.decision_hash == b.decision_hash
    assert a.status in GATE_STATUSES
    with pytest.raises(FrozenInstanceError):
        a.status = CLEARED


def test_unresolved_review_never_silently_skipped():
    _, decision = decide([make_rule(evidence_status="unknown")])
    assert decision.status == BLOCKED_BY_REVIEW
    assert decision.execution_allowed is False
    assert decision.full_compliance_allowed is False
    assert any(i.code == "REVIEW_EVIDENCE" and not i.resolved
               for i in decision.review_items)
    assert any("never silently skipped" in note for note in decision.notes)


def test_every_review_diagnostic_becomes_a_carried_item():
    rules = [make_rule(evidence_status="unknown"),
             make_rule("R2", conditions={"field": "unknown_customer_field",
                                         "op": "equals", "value": "A"})]
    compiled, decision = decide(rules)
    codes = {i.code for i in decision.review_items}
    assert {"REVIEW_EVIDENCE", "UNKNOWN_CONDITION_FIELD"} <= codes
    # One item per root cause; consequential EFFECT_WITHHELD is not duplicated.
    assert not any(i.code == "EFFECT_WITHHELD" for i in decision.review_items)
    assert len(decision.review_items) >= 2
    assert compiled.output_hash  # gate never mutates compiler identity


# ---------------------------------------------------------------------------
# 2. Unsupported HARD never marked executed
# ---------------------------------------------------------------------------

def test_unsupported_hard_rule_blocks_and_is_never_executed():
    rules = [make_rule(actions=[{"action": "set_exception_mode", "value": "preview"}])]
    compiled, decision = decide(rules)
    assert decision.status == UNSUPPORTED_HARD_RULE
    assert decision.execution_allowed is False
    assert decision.full_compliance_allowed is False
    assert "R1" in decision.unsupported_hard_rules
    assert "exception_mode" not in compiled_solver_options(compiled)
    assert compiled_validator_constraints(compiled) == {}


def test_unknown_attribute_hard_is_unsupported_hard_rule():
    rules = [make_rule(conditions={"field": "mystery_field", "op": "equals",
                                   "value": "A"})]
    _, decision = decide(rules)
    assert decision.status == UNSUPPORTED_HARD_RULE
    assert "R1" in decision.unsupported_hard_rules
    assert any(i.capability_gap for i in decision.review_items)


def test_no_upside_down_and_heavy_at_bottom_are_not_fabricated():
    # Honest capability verdicts come straight from the closed matrix.
    assert capability_of("no_upside_down")["solver_support"] == "unsupported"
    assert capability_of("no_upside_down")["validator_support"] == "unsupported"
    assert capability_of("heavy_at_bottom")["validator_support"] == "unsupported"
    assert CAPABILITY_MATRIX["no_upside_down"]["solver_support"] == "unsupported"
    # A HARD rule naming such an effect has no production action; it fails
    # closed as an unsupported HARD rule, never as "executed".
    rules = [make_rule(actions=[{"action": "no_upside_down", "value": True}])]
    _, decision = decide(rules)
    assert decision.status == UNSUPPORTED_HARD_RULE
    assert decision.execution_allowed is False


# ---------------------------------------------------------------------------
# 3. Human handling requires evidence + operator
# ---------------------------------------------------------------------------

def test_human_resolution_requires_both_operator_and_evidence():
    rules = [make_rule(evidence_status="unknown")]
    unresolved = decide(rules, None)[1]
    missing_evidence = decide(rules, {"R1": {"operator": "alice"}})[1]
    missing_operator = decide(rules, {"R1": {"evidence": "TKT-1"}})[1]
    complete = decide(
        rules, {"R1": {"operator": "alice", "evidence": "TKT-1"}})[1]
    assert missing_evidence.status == unresolved.status == BLOCKED_BY_REVIEW
    assert missing_operator.decision_hash == unresolved.decision_hash
    assert complete.status == CLEARED_WITH_DEVIATIONS
    item = next(i for i in complete.review_items if i.code == "REVIEW_EVIDENCE")
    assert item.resolved is True
    assert item.resolution_dict()["operator"] == "alice"
    assert item.resolution_dict()["evidence"] == "TKT-1"
    assert item.resolution_dict()["decision"] == "accept"


def test_review_scoped_resolution_key_and_invalid_decision():
    rules = [make_rule(evidence_status="unknown")]
    scoped = decide(
        rules, {"R1:REVIEW_EVIDENCE": {"operator": "bob", "evidence": "E-2"}})[1]
    assert scoped.status == CLEARED_WITH_DEVIATIONS
    invalid = decide(rules, {"R1": {"operator": "bob", "evidence": "E-2",
                                    "decision": "auto-pass"}})[1]
    assert invalid.status == BLOCKED_BY_REVIEW
    assert all(not i.resolved for i in invalid.review_items)


def test_incomplete_review_never_gets_full_compliance_pass():
    rules = [make_rule(evidence_status="unknown")]
    complete = decide(
        rules, {"R1": {"operator": "alice", "evidence": "TKT-1"}})[1]
    assert complete.status == CLEARED_WITH_DEVIATIONS
    assert complete.full_compliance_allowed is False
    assert CLEARED not in (complete.status,)
    assert any("Gate never issues a compliance PASS" in n for n in complete.notes)


# ---------------------------------------------------------------------------
# 4. HARD conflicts block; SOFT unmet is a deviation
# ---------------------------------------------------------------------------

def test_conflicting_hard_rules_block_both_participants():
    rules = [make_rule("A", actions=[{"action": "set_max_layers", "value": 1}],
                       priority=10),
             make_rule("B", actions=[{"action": "set_max_layers", "value": 3}],
                       priority=2)]
    _, decision = decide(rules)
    assert decision.status == BLOCKED_BY_REVIEW
    assert set(decision.blocked_hard_rules) == {"A", "B"}
    assert decision.execution_allowed is False
    conflict = next(i for i in decision.review_items
                    if i.code == "PRIORITY_INVERSION")
    assert set(conflict.rule_ids) == {"A", "B"}
    assert conflict.capability_gap is False  # conflict, not a capability gap


def test_soft_unmet_is_deviation_not_hard_violation():
    rules = [make_rule("S1", constraint_type="SOFT", evidence_status="unknown")]
    _, decision = decide(rules)
    assert decision.status == NEEDS_HUMAN_REVIEW
    assert decision.blocked_hard_rules == ()
    assert decision.unsupported_hard_rules == ()
    assert decision.execution_allowed is True  # supported subset may still run
    assert ("S1", "SOFT_EFFECT_WITHHELD") in decision.deviations
    item = next(i for i in decision.review_items if i.code == "REVIEW_EVIDENCE")
    assert item.severity != "HARD"


def test_cleared_state_never_claims_validator_pass():
    ruleset = make_ruleset()
    compiled = compile_ruleset(ruleset)
    decision = evaluate_gate(compiled, ruleset=ruleset)
    assert decision.status == CLEARED
    assert decision.review_items == ()
    assert decision.deviations == ()
    assert any("independent Validator" in n for n in decision.notes)
    # Even a fully cleared gate carries no validator verdict of its own.
    assert not any("PASS" in n and "never" not in n.lower()
                   for n in decision.notes)
