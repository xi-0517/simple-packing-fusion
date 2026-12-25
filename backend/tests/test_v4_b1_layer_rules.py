"""V4 Phase B1/B2 — rule capability matrix + layer-rule honesty layer.

Verifies that declared-but-unsupported layer rules are surfaced explicitly and
that the matrix reflects code facts (stored-only layer rules are UNSUPPORTED).
"""
from __future__ import annotations

from types import SimpleNamespace

from app.services.simple_packing.layer_rules import (
    audit_rules, CAPABILITY_MATRIX, UNSUPPORTED, FULLY_SUPPORTED,
)


def _pkg(**kw):
    base = dict(
        min_stack_layers=None, max_stack_layers=None, exact_stack_layers=None,
        min_exact_stack_layers=None, p_sales_exact_two_layers=False,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_no_declared_layer_rule_is_compliant():
    r = audit_rules([_pkg(), _pkg()])
    assert r["compliant"] is True
    assert r["status"] == "NO_DECLARED_LAYER_RULE"
    assert r["unsupported_rules"] == []


def test_min_stack_layers_declared_is_unsupported_and_honest():
    r = audit_rules([_pkg(min_stack_layers=2)])
    assert r["compliant"] is False
    assert r["status"] == "UNSUPPORTED_LAYER_RULE"
    assert any("min_stack_layers" in x for x in r["unsupported_rules"])
    assert "几何试排" in r["message"]


def test_p_sales_exact_two_layers_flag_is_unsupported():
    r = audit_rules([_pkg(p_sales_exact_two_layers=True)])
    assert r["compliant"] is False
    assert "p_sales_exact_two_layers" in r["declared_layer_rules"]


def test_multiple_rules_counted_separately():
    r = audit_rules([
        _pkg(min_stack_layers=2, max_stack_layers=4),
        _pkg(exact_stack_layers=3),
    ])
    assert r["declared_layer_rules"]["min_stack_layers=2"] == 1
    assert r["declared_layer_rules"]["exact_stack_layers=3"] == 1
    assert len(r["unsupported_rules"]) == 3


def test_false_and_zero_values_are_not_treated_as_declared():
    r = audit_rules([
        _pkg(min_stack_layers=0, max_stack_layers=None, p_sales_exact_two_layers=False),
    ])
    assert r["compliant"] is True


def test_capability_matrix_marks_layer_rules_unsupported():
    for field in ("min_stack_layers", "max_stack_layers", "exact_stack_layers",
                  "p_sales_exact_two_layers"):
        assert CAPABILITY_MATRIX[field]["capability"] == UNSUPPORTED
        assert CAPABILITY_MATRIX[field]["stage"] == "stored_only"
    assert CAPABILITY_MATRIX["door_height"]["capability"] == FULLY_SUPPORTED


def test_matrix_version_is_pinned():
    assert audit_rules([])["matrix_version"] == "V4-B1"
