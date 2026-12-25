"""V4 Phase A3 — package_id / count conservation in the authoritative plan path.

The old ``by_id = {p.cargo_id: p for p in packages}`` silently kept the last row
for a duplicate id: one cargo disappeared from the integrity check while its
coordinate/unplaced entry still referenced it.  These tests lock the rule that
duplicate, empty or double-accounted ids are refused with an explicit code,
never deduplicated away.
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from app.services.simple_packing.plan_authority import cargo_master, validate_snapshot


def _row(cid: str, **over):
    base = {
        "cargo_id": cid, "cargo_name": cid, "length_mm": 500,
        "width_mm": 400, "height_mm": 300, "weight_kg": 100,
        "weight_semantics": "gross",
    }
    base.update(over)
    return base


def _error_code(fn, *args, **kwargs) -> str:
    with pytest.raises(HTTPException) as exc:
        fn(*args, **kwargs)
    detail = exc.value.detail
    return str(detail.get("code") if isinstance(detail, dict) else detail)


# -- cargo_master gate ------------------------------------------------------

def test_cargo_master_accepts_unique_ids():
    rows = cargo_master({"cargo_packages": [_row("A"), _row("B")]})
    assert len(rows) == 2


def test_cargo_master_rejects_duplicate_id():
    code = _error_code(cargo_master, {"cargo_packages": [_row("A"), _row("A")]})
    assert code == "PLAN_CARGO_DUPLICATE_ID"


def test_cargo_master_rejects_empty_id():
    code = _error_code(cargo_master, {"cargo_packages": [_row("A"), _row("")]})
    assert code == "PLAN_CARGO_ID_MISSING"


def test_cargo_master_rejects_missing_cargo_list():
    assert _error_code(cargo_master, {}) == "PLAN_CARGO_DATA_MISSING"


def test_cargo_master_rejects_non_dict_row():
    assert _error_code(cargo_master, {"cargo_packages": ["bad"]}) == "PLAN_CARGO_ROW_INVALID"


# -- validate_snapshot conservation ----------------------------------------

def _snapshot(rows, coords=None, unplaced=None):
    return {
        "cargo_packages": rows,
        "container_slots": [{"slot": 0, "code": "20GP"}],
        "per_bin": [{
            "slot": 0, "code": "20GP",
            "coords": coords or [],
            "unplaced": unplaced if unplaced is not None else [r["cargo_id"] for r in rows],
        }],
    }


def test_validate_rejects_duplicate_master_id():
    code = _error_code(validate_snapshot, _snapshot([_row("A"), _row("A")]))
    assert code == "PLAN_CARGO_DUPLICATE_ID"


def test_validate_rejects_placed_and_unplaced_same_cargo():
    coord = {
        "cargo_id": "A", "x": 0, "y": 0, "z": 0,
        "length_mm": 500, "width_mm": 400, "height_mm": 300,
        "rotated": False, "tier": 0, "mass_basis": "gross", "mass_kg": 100,
    }
    code = _error_code(validate_snapshot, _snapshot([_row("A")], coords=[coord], unplaced=["A"]))
    assert code == "PLAN_CARGO_PLACED_AND_UNPLACED"


def test_validate_rejects_cargo_placed_twice():
    coord = {
        "cargo_id": "A", "x": 0, "y": 0, "z": 0,
        "length_mm": 500, "width_mm": 400, "height_mm": 300,
        "rotated": False, "tier": 0, "mass_basis": "gross", "mass_kg": 100,
    }
    code = _error_code(validate_snapshot,
                       _snapshot([_row("A")], coords=[coord, dict(coord, x=600)], unplaced=[]))
    assert code == "PLAN_CARGO_PLACED_TWICE"


def test_validate_rejects_unaccounted_cargo():
    code = _error_code(validate_snapshot, _snapshot([_row("A"), _row("B")], unplaced=["A"]))
    assert code == "PLAN_CARGO_UNACCOUNTED"
