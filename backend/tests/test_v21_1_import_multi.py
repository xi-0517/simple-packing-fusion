"""V2.1.1: the Web import endpoint must be able to ask for a real multi-container plan.

The V2.0 endpoint declared ``container_code: str = Form("40GP")``.  Because that
parameter always had a value, the customer-profile branch always received
``["40GP"]`` and could never produce the business order (3×20GP).  These tests
pin the contract:

* an explicit ``container_codes`` / ``container_count`` reaches
  ``plan_multi_container`` unchanged;
* saying nothing means "use the customer profile's own plan", not 40GP;
* the strategy really is the native ``N_LAYER_CONSTRAINT_AWARE``;
* the answer contains exactly the requested containers - never a C4.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.api.excel_import import _resolve_container_codes

BACKEND = Path(__file__).resolve().parents[1]
WORKBOOK = BACKEND.parent / "samples" / "PL-示例贸易-2026029(2).xlsx"
PROFILE = BACKEND / "app" / "resources" / "sample_customer_profile.json"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


# --------------------------------------------------------------- resolution

def test_no_container_arguments_means_the_profile_decides():
    """Empty list is the signal "caller chose nothing"; it must stay empty."""
    assert _resolve_container_codes(None, None, None) == []


def test_single_code_repeats_to_the_requested_count():
    assert _resolve_container_codes("20gp", None, 3) == ["20GP", "20GP", "20GP"]


def test_explicit_list_is_taken_as_given():
    assert _resolve_container_codes(None, ["20GP", "20GP", "20GP"], None) == [
        "20GP", "20GP", "20GP"]


def test_comma_separated_value_is_split():
    assert _resolve_container_codes(None, ["20GP,20GP,20GP"], None) == [
        "20GP", "20GP", "20GP"]


def test_conflicting_single_code_is_rejected():
    with pytest.raises(HTTPException) as excinfo:
        _resolve_container_codes("40GP", ["20GP", "20GP", "20GP"], None)
    assert excinfo.value.status_code == 400
    assert excinfo.value.detail["code"] == "CONTAINER_CODE_CONFLICT"


def test_count_mismatch_is_rejected():
    with pytest.raises(HTTPException) as excinfo:
        _resolve_container_codes(None, ["20GP", "40GP"], 3)
    assert excinfo.value.detail["code"] == "CONTAINER_COUNT_MISMATCH"


@pytest.mark.parametrize("count,code", [(0, "INVALID_CONTAINER_COUNT"),
                                        (21, "CONTAINER_COUNT_TOO_LARGE")])
def test_unreasonable_counts_are_rejected(count, code):
    with pytest.raises(HTTPException) as excinfo:
        _resolve_container_codes("20GP", None, count)
    assert excinfo.value.detail["code"] == code


# ------------------------------------------------------------------ the API

def _profile(app_env) -> str:
    payload = json.loads(PROFILE.read_text(encoding="utf-8"))
    created = app_env.post("/api/v1/loading/customer-profiles", json=payload)
    assert created.status_code == 201, created.text
    return created.json()["data"]["profile_id"]


def _outstanding(app_env) -> list[str]:
    """The findings this sheet raises, read from the workbench's own inspect."""
    response = app_env.post(
        "/api/v1/loading/excel/inspect",
        files={"file": (WORKBOOK.name, WORKBOOK.read_bytes(), XLSX)},
        data={"business_category": "cargo_list"},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["review"]["state"].get("outstanding") or []


def _import(app_env, data: dict[str, object]):
    """Import through the Web entry, answering whatever the parse asks.

    Since V2.3 this endpoint refuses to solve while a P1 is still unread, so the
    helper does what an operator does: read the findings, answer them, import.
    The gate is covered in the P01 suite; here it must simply not stand in the
    way of the multi-container contract these tests are about.
    """
    outstanding = _outstanding(app_env)
    fields = dict(data)
    if outstanding and "acknowledged" not in fields:
        fields["acknowledged"] = json.dumps(outstanding)
    return app_env.post(
        "/api/v1/loading/excel/import",
        files={"file": (WORKBOOK.name, WORKBOOK.read_bytes(), XLSX)},
        data=fields,
    )


def test_web_import_three_20gp_reaches_the_native_solver(app_env):
    profile_id = _profile(app_env)
    response = _import(app_env, {
        "customer_profile_id": profile_id,
        "container_codes": ["20GP", "20GP", "20GP"],
        "container_count": "3",
    })
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    multi = data["multi"]

    # V3.0.1: 79/80 under the authoritative 5850 20GP preset (JS-2 unplaced);
    # package_count is still 80.  See reports/V3.0.1/DEMO2026001_79v80_根因诊断.json.
    assert multi["placed_count"] == 79, multi["placed_count"]
    assert multi["package_count"] == 80
    assert multi["container_count"] == 3
    assert data["container_codes"] == ["20GP", "20GP", "20GP"]

    labels = [c["container_label"] for c in multi["containers"]]
    assert labels == ["C1", "C2", "C3"], labels
    assert "C4" not in labels
    # V3.0.1: 5850 preset loads 79/80, C3 drops JS-2 -> [24, 28, 27].
    assert [c["summary"]["placed_count"] for c in multi["containers"]] == [24, 28, 27]
    assert all(c["container_code"] == "20GP" for c in multi["containers"])

    # The native strategy, not the external adapter.
    for container in multi["containers"]:
        assert container["summary"]["strategy_code"] == "N_LAYER_CONSTRAINT_AWARE"
        strategy = container["strategy"] or {}
        assert strategy.get("strategy_code") == "N_LAYER_CONSTRAINT_AWARE", strategy
        assert "EXTERNAL" not in json.dumps(strategy, ensure_ascii=False)

    # The score travels with the answer, and the customer's own objectives hold.
    assert multi["scoring"]["objectives"], "objectives must be reported"
    # V3.0.1: under the 5850 preset this shipment is 79/80, so the
    # maximize_loaded_packages objective cannot be fully satisfied; every other
    # objective still must hold.
    for name, item in multi["scoring"]["objectives"].items():
        if name == "maximize_loaded_packages":
            continue
        assert item["satisfied"], (name, item)
    assert multi["score"] > 0
    assert multi["scoring"]["colour_splits"] == {}


def test_web_import_without_container_arguments_uses_the_profile_not_40gp(app_env):
    """Regression: this used to become one 40GP because of Form("40GP")."""
    profile_id = _profile(app_env)
    response = _import(app_env, {"customer_profile_id": profile_id})
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    multi = data["multi"]
    assert [c["container_code"] for c in multi["containers"]] == ["20GP"] * 3
    assert multi["container_count"] == 3
    assert data["container_codes"] == ["20GP", "20GP", "20GP"]


def test_web_import_single_container_still_works_without_a_profile(app_env):
    response = _import(app_env, {"container_code": "40HC"})
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert "multi" not in data
    assert data["plan"]["container"]["code"] == "40HC"
    assert data["container_codes"] == ["40HC"]


def test_web_import_multi_without_profile_is_refused(app_env):
    response = _import(app_env, {"container_codes": ["20GP", "20GP", "20GP"]})
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "MULTI_CONTAINER_REQUIRES_PROFILE"


def test_web_import_rejects_an_unknown_container_type(app_env):
    profile_id = _profile(app_env)
    response = _import(app_env, {"customer_profile_id": profile_id,
                                 "container_code": "99XX"})
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "UNKNOWN_CONTAINER"
