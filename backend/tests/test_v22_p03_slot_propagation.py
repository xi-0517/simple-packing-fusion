"""P0.3-F: a slot's dimensions reach the output, not just the form.

The editor is the easy part.  What makes per-slot dimensions real is that the
same four numbers appear in the HTML report, the workbook, the plan summary, the
saved scenario and — for a caller using the HTTP API — in the responses of the
import and multi-plan endpoints.

These tests read the artefacts and look for the numbers.  A test that only
asserted "the slot object contains 5850" would pass even if every export kept
printing the preset, which is the failure this file exists to catch.

The negative half matters just as much: 5898 is the RETIRED 20GP preset length,
so the obsolete figure must never appear in a current artefact.  V3.0.1 made
5850 the authoritative preset; a slot with no override reports that value.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from openpyxl import load_workbook

from app.services.loading.container_specs import get_profile
from app.services.loading.manifest import CargoPackage
from app.services.loading.multi_container import plan_multi_container
from app.services.loading.reporting import build_export_xlsx, build_report_html, _container
from app.services.loading.export_service import build_plan_summary

BACKEND = Path(__file__).resolve().parents[1]
PROFILE_PATH = BACKEND / "app/resources/sample_customer_profile.json"
SAMPLE = BACKEND.parent / "samples" / "PL-示例贸易-2026029(2).xlsx"

#: The customer's usable 20GP.  V3.0.1 makes 5850 the authoritative preset, so
#: this override equals the preset on length now; it still pins width/height/
#: corner so an artefact that re-resolves the box by code alone cannot pass.
USABLE_20GP = {
    "internal_length_mm": 5850,
    "internal_width_mm": 2350,
    "internal_height_mm": 2350,
    "corner_height_mm": 2250,
}

#: V3.0.1: 5898 is the retired 20GP preset length (pre 2026-11-09).  It is kept
#: only as a negative guard: no artefact may print the obsolete figure.  A slot
#: with no override must now report the *authoritative* preset, read from the
#: single source of truth rather than hardcoded here.
LEGACY_20GP_LENGTH = 5898
PRESET_20GP_LENGTH = get_profile("20GP").internal_length_mm  # == 5850


def _profile() -> dict:
    return json.loads(PROFILE_PATH.read_text(encoding="utf-8"))


def _package(cargo_id: str, length: int = 1000, width: int = 800,
             height: int = 900, mass: float = 100.0) -> CargoPackage:
    return CargoPackage(
        cargo_id=cargo_id, description=cargo_id, package_type="Carton",
        quantity=1, package_count=1, length_mm=length, width_mm=width,
        height_mm=height, gross_weight_kg=mass, net_weight_kg=None,
        can_rotate_90=True, stackable=False, stackable_known=True,
    )


def _packages(n: int = 4) -> list[CargoPackage]:
    return [_package(f"P{i:02d}", length=900 + i * 10) for i in range(n)]


def _usable_plan() -> dict:
    """One container position that overrides the 20GP to the usable length."""
    result = plan_multi_container(
        _packages(), None, None, _profile(),
        slots=[{"code": "20GP", "source": "template", "template_id": "t1",
                "template_name": "20GP 可用长度", "overrides": USABLE_20GP}],
    )
    assert result["containers"], result
    return result["containers"][0]


# ------------------------------------------------------------------ the exports
def test_the_html_report_prints_the_slot_length():
    html = build_report_html(_usable_plan(), name="尺寸贯穿验收")

    assert "5850×2350×2350" in html
    assert str(LEGACY_20GP_LENGTH) not in html


def test_the_workbook_prints_the_slot_length():
    blob = build_export_xlsx(_usable_plan(), name="尺寸贯穿验收")
    wb = load_workbook(io.BytesIO(blob))

    cells = [
        str(cell.value)
        for ws in wb.worksheets for row in ws.iter_rows() for cell in row
        if cell.value is not None
    ]
    joined = "\n".join(cells)

    assert "5850" in joined
    assert str(LEGACY_20GP_LENGTH) not in joined


def test_the_plan_summary_carries_the_slot_geometry():
    plan = _usable_plan()
    container = _container(plan)
    payload = json.loads(
        build_plan_summary(plan, [], container, name="尺寸贯穿验收").decode("utf-8"))

    assert payload["container"]["internal_length_mm"] == 5850
    assert payload["container"]["internal_height_mm"] == 2350
    # Every artefact comes from the same block, so they cannot disagree.
    assert payload["container"]["internal_length_mm"] == plan["container"]["internal_length_mm"]


def test_the_corner_height_survives_into_the_export():
    """The roof edge is part of the geometry, so it is reported with it."""
    plan = _usable_plan()
    html = build_report_html(plan, name="角高验收")

    assert "2250" in html
    assert plan["container"]["corner_height_mm"] == 2250
    # ...and it is still described as an estimate rather than a hard ceiling.
    assert plan["container"]["corner_height_is_approximate"] is True


# ------------------------------------------------------------------- the APIs
def _create_profile(app_env) -> str:
    created = app_env.post("/api/v1/loading/customer-profiles", json=_profile())
    assert created.status_code == 201, created.text
    return created.json()["data"]["profile_id"]


def _packages_payload(n: int = 6) -> list[dict]:
    return [{
        "cargo_id": f"P{i:02d}", "description": f"P{i:02d}", "package_type": "Carton",
        "quantity": 1, "package_count": 1,
        "length_mm": 900 + i * 10, "width_mm": 800, "height_mm": 900,
        "gross_weight_kg": 100.0, "net_weight_kg": None,
        "can_rotate_90": True, "stackable": False, "stackable_known": True,
    } for i in range(n)]


def test_the_plan_endpoint_solves_in_the_slot_the_caller_sent(app_env):
    profile_id = _create_profile(app_env)
    response = app_env.post(
        f"/api/v1/loading/customer-profiles/{profile_id}/plan",
        json={
            "packages": _packages_payload(),
            "container_codes": ["20GP", "20GP"],
            "slots": [
                {"code": "20GP"},
                {"code": "20GP", "source": "template", "template_name": "可用长度",
                 "overrides": USABLE_20GP},
            ],
        },
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    rows = {row["label"]: row for row in data["container_slots"]}
    assert rows["C1"]["internal_length_mm"] == PRESET_20GP_LENGTH
    assert rows["C2"]["internal_length_mm"] == 5850
    # The receipt is the contract the page renders, so it has to agree with the
    # plan that was actually solved.
    for plan in data["containers"]:
        row = rows[plan["container_label"]]
        assert plan["container"]["internal_length_mm"] == row["internal_length_mm"]


def test_the_plan_endpoint_echoes_the_slot_specs_it_used(app_env):
    profile_id = _create_profile(app_env)
    response = app_env.post(
        f"/api/v1/loading/customer-profiles/{profile_id}/plan",
        json={
            "packages": _packages_payload(),
            "container_codes": ["20GP"],
            "slots": [{"code": "20GP", "source": "template", "template_id": "t-9",
                       "template_name": "可用长度", "overrides": USABLE_20GP}],
        },
    )

    data = response.json()["data"]
    spec = data["slot_specs"][0]
    assert spec["overrides"]["internal_length_mm"] == 5850
    assert spec["template_id"] == "t-9"
    assert spec["template_name"] == "可用长度"


@pytest.mark.skipif(not SAMPLE.is_file(), reason="DEMO2026001 sample not present")
def test_the_import_endpoint_honours_slots_json(app_env):
    profile_id = _create_profile(app_env)
    # Since V2.3 the import endpoint refuses to solve while a P1 is unread, so
    # the helper answers what the parse asks before importing.  The gate itself
    # is covered in the P01 suite; what is under test here is the slots.
    inspect = app_env.post(
        "/api/v1/loading/excel/inspect",
        files={"file": (SAMPLE.name, SAMPLE.read_bytes(),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"business_category": "cargo_list"},
    )
    assert inspect.status_code == 200, inspect.text
    outstanding = inspect.json()["data"]["review"]["state"].get("outstanding") or []
    response = app_env.post(
        "/api/v1/loading/excel/import",
        files={"file": (SAMPLE.name, SAMPLE.read_bytes(),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={
            "customer_profile_id": profile_id,
            "container_codes": ["20GP", "20GP"],
            "acknowledged": json.dumps(outstanding),
            "slots_json": json.dumps([
                {"code": "20GP"},
                {"code": "20GP", "overrides": USABLE_20GP},
            ]),
        },
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    rows = {row["label"]: row for row in data["multi"]["container_slots"]}
    assert rows["C1"]["internal_length_mm"] == PRESET_20GP_LENGTH
    assert rows["C2"]["internal_length_mm"] == 5850
    assert rows["C2"]["corner_height_mm"] == 2250


@pytest.mark.skipif(not SAMPLE.is_file(), reason="DEMO2026001 sample not present")
def test_a_broken_slots_json_is_refused_not_silently_dropped(app_env):
    profile_id = _create_profile(app_env)
    response = app_env.post(
        "/api/v1/loading/excel/import",
        files={"file": (SAMPLE.name, SAMPLE.read_bytes(),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"customer_profile_id": profile_id, "slots_json": "{not json"},
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_SLOTS"


# --------------------------------------------------------------- the scenario
def test_a_saved_plan_keeps_the_dimensions_it_was_solved_in(app_env):
    """A saved scenario is its own record; reopening it must not re-resolve."""
    plan = _usable_plan()
    created = app_env.post("/api/v1/loading/plans", json={
        "name": "P0.3 尺寸快照",
        "container_code": "20GP",
        "plan": plan,
        "input_data": {
            "container_slot": {
                "label": "C1", "source": "template", "template_id": "t1",
                "template_name": "20GP 可用长度", "overrides": USABLE_20GP,
            },
        },
    })
    assert created.status_code in (200, 201), created.text
    plan_id = created.json()["data"]["plan_id"]

    fetched = app_env.get(f"/api/v1/loading/plans/{plan_id}")
    assert fetched.status_code == 200, fetched.text
    stored = fetched.json()["data"]

    assert stored["plan"]["container"]["internal_length_mm"] == 5850
    assert stored["plan"]["container"]["corner_height_mm"] == 2250
    # The provenance travels with the plan so an operator can see where the
    # numbers came from even after the template is edited or deleted.
    assert stored["input_data"]["container_slot"]["template_name"] == "20GP 可用长度"


def test_deleting_the_template_leaves_the_saved_plan_untouched(app_env):
    template = app_env.post("/api/v1/loading/container-templates", json={
        "name": "待删模板", "container_code": "20GP",
        "internal_length_mm": 5850, "internal_width_mm": 2350,
        "internal_height_mm": 2350, "corner_height_mm": 2250,
    })
    assert template.status_code == 201, template.text
    template_id = template.json()["data"]["template_id"]

    result = plan_multi_container(
        _packages(), None, None, _profile(),
        slots=[{"code": "20GP", "source": "template", "template_id": template_id,
                "template_name": "待删模板", "overrides": USABLE_20GP}],
    )
    plan = result["containers"][0]
    created = app_env.post("/api/v1/loading/plans", json={
        "name": "删模板后仍可读", "container_code": "20GP", "plan": plan,
    })
    plan_id = created.json()["data"]["plan_id"]

    removed = app_env.delete(f"/api/v1/loading/container-templates/{template_id}")
    assert removed.status_code == 200, removed.text

    fetched = app_env.get(f"/api/v1/loading/plans/{plan_id}")
    assert fetched.json()["data"]["plan"]["container"]["internal_length_mm"] == 5850
