"""V4 Phase B5 — NO_SPACE no longer means everything.

Nine defensible categories A..I replace the catch-all.  A bare NO_SPACE is F
("search found no position"), NOT a claim that geometry makes it impossible —
that distinction is what lets an operator/engineer route the fix correctly.
"""
from __future__ import annotations

from app.services.simple_packing.unplaced_reasons import (
    A_GEOMETRY, B_FRAGMENT, C_FLOOR_CAVITY, D_CUSTOMER_RULE, E_SUPPORT_LOAD,
    F_SEARCH_MISS, G_BUDGET, H_DATA, I_VALIDATOR,
    annotate, classify,
)


def test_bare_no_space_is_search_miss_not_geometry():
    assert classify("NO_SPACE") == F_SEARCH_MISS
    assert classify(None) == F_SEARCH_MISS


def test_unambiguous_legacy_codes_map_directly():
    assert classify("TOO_TALL") == A_GEOMETRY
    assert classify("TOO_WIDE_FOR_DOOR") == A_GEOMETRY
    assert classify("OVER_PAYLOAD") == E_SUPPORT_LOAD
    assert classify("MISSING_DIMENSION") == H_DATA


def test_context_flags_win_over_legacy_code():
    assert classify("NO_SPACE", fragmentation=True) == B_FRAGMENT
    assert classify("NO_SPACE", floor_or_cavity_mismatch=True) == C_FLOOR_CAVITY
    assert classify("NO_SPACE", customer_rule_blocked=True) == D_CUSTOMER_RULE
    assert classify("NO_SPACE", search_budget_exhausted=True) == G_BUDGET
    assert classify("NO_SPACE", validator_rejected=True) == I_VALIDATOR


def test_precedence_validator_and_data_first():
    assert classify("NO_SPACE", validator_rejected=True, fragmentation=True) == I_VALIDATOR
    assert classify("NO_SPACE", data_incomplete=True, fragmentation=True) == H_DATA


def test_annotate_preserves_legacy_fields():
    entry = {"package_id": "A", "reason": "NO_SPACE", "message": "柜内剩余空间放不下"}
    out = annotate(entry)
    assert out["reason"] == "NO_SPACE"
    assert out["message"] == "柜内剩余空间放不下"
    assert out["reason_category"] == F_SEARCH_MISS
    assert out["retryable"] is True
    assert out["adjustable"] is False


def test_annotate_marks_geometry_as_not_retryable():
    out = annotate({"reason": "NO_SPACE"}, geometry_impossible=True)
    assert out["reason_category"] == A_GEOMETRY
    assert out["retryable"] is False


def test_all_nine_categories_reachable():
    seen = {
        classify("TOO_TALL"),
        classify("NO_SPACE", fragmentation=True),
        classify("NO_SPACE", floor_or_cavity_mismatch=True),
        classify("NO_SPACE", customer_rule_blocked=True),
        classify("OVER_PAYLOAD"),
        classify("NO_SPACE"),
        classify("NO_SPACE", search_budget_exhausted=True),
        classify("MISSING_DIMENSION"),
        classify("NO_SPACE", validator_rejected=True),
    }
    assert seen == {A_GEOMETRY, B_FRAGMENT, C_FLOOR_CAVITY, D_CUSTOMER_RULE,
                    E_SUPPORT_LOAD, F_SEARCH_MISS, G_BUDGET, H_DATA, I_VALIDATOR}
