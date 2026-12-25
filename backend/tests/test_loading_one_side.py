"""ONE_SIDE_COMPACT strategy acceptance tests (12 scenarios)."""

from __future__ import annotations

import json
from dataclasses import asdict
from io import BytesIO
import zipfile

import pytest

from app.services.loading.container_specs import get_profile
from app.services.loading.diagrams import render_view
from app.services.loading.manifest import CargoPackage
from app.services.loading.one_side import OneSideCompactConfig, validate_placements
from app.services.loading.plan_service import build_plan
from app.services.loading.solver import Placement


def pkg(cargo_id: str, length: float, width: float, height: float = 500,
        mass: float = 100, *, stackable: bool = False,
        top_load: float | None = 1000, layers: int = 3) -> CargoPackage:
    return CargoPackage(
        cargo_id=cargo_id, description="A", package_type="Carton", quantity=1,
        package_count=1, length_mm=length, width_mm=width, height_mm=height,
        gross_weight_kg=mass, net_weight_kg=None, can_rotate_90=True,
        stackable=stackable, stackable_known=True,
        max_top_load_kg=top_load, max_stack_layers=layers,
    )


def plan(packages, *, expansion=False, stacking=False, rows=None):
    return build_plan(
        rows or [], packages, get_profile("40GP"), allow_stacking=stacking,
        strategy_options={
            "strategy_code": "ONE_SIDE_COMPACT", "target_side": "LEFT",
            "allow_expansion": expansion,
        },
    )


def test_ratio_validation_and_dynamic_width():
    config = OneSideCompactConfig()
    bounds = config.bounds(2352)
    assert bounds["target_end_mm"] == pytest.approx(1176)
    assert bounds["buffer_end_mm"] == pytest.approx(1881.6)
    assert bounds["reserve_start_mm"] == pytest.approx(1881.6)
    with pytest.raises(ValueError):
        OneSideCompactConfig(target_width_ratio=0.6).validate()
    with pytest.raises(ValueError):
        OneSideCompactConfig(minimum_reserved_ratio=-0.1).validate()


def test_1_left_50_percent_boundary_and_2_right_20_percent_locked():
    packages = [pkg(f"C{i:02d}", 500, 900) for i in range(20)]
    result = plan(packages)
    assert result["summary"]["placed_count"] == 20
    assert all(p["y"] + p["width_mm"] <= 1176 + 0.01 for p in result["solve"]["placements"])
    assert all(p["y"] + p["width_mm"] < 1881.6 for p in result["solve"]["placements"])
    assert result["strategy"]["actual_expansion_width_mm"] == 0


def test_3_buffer_locked_by_default():
    packages = [pkg(f"C{i:02d}", 500, 900) for i in range(30)]
    result = plan(packages)
    assert result["summary"]["unplaced_count"] > 0
    assert result["status"] == "INFEASIBLE"
    assert all(p["y"] + p["width_mm"] <= 1176 + 0.01 for p in result["solve"]["placements"])


def test_4_expansion_uses_buffer_but_never_reserve():
    packages = [pkg(f"C{i:02d}", 500, 900) for i in range(30)]
    result = plan(packages, expansion=True)
    assert result["summary"]["placed_count"] == 30
    assert result["summary"]["unplaced_count"] == 0
    assert result["strategy"]["allow_expansion"] is True
    assert 0 < result["strategy"]["actual_expansion_width_mm"] <= 705.6
    assert all(p["y"] + p["width_mm"] <= 1881.6 + 0.01 for p in result["solve"]["placements"])
    assert max(p["y"] + p["width_mm"] for p in result["solve"]["placements"]) > 1176


def test_4b_expansion_enabled_does_not_move_cargo_needlessly():
    packages = [pkg("C1", 1000, 800), pkg("C2", 1000, 800)]
    result = plan(packages, expansion=True)
    assert result["summary"]["placed_count"] == 2
    assert result["strategy"]["actual_expansion_width_mm"] == 0
    assert all(p["y"] + p["width_mm"] <= 1176 + 0.01 for p in result["solve"]["placements"])


def test_4c_expansion_preserves_existing_main_band_placements():
    packages = [pkg(f"C{i:02d}", 500, 900) for i in range(30)]
    main = plan(packages)
    expanded = plan(packages, expansion=True)
    main_by_id = {p["cargo_id"]: p for p in main["solve"]["placements"]}
    for p in expanded["solve"]["placements"]:
        if p["cargo_id"] in main_by_id:
            assert p["x"] == main_by_id[p["cargo_id"]]["x"]
            assert p["y"] == main_by_id[p["cargo_id"]]["y"]
            assert p["length_mm"] == main_by_id[p["cargo_id"]]["length_mm"]
            assert p["width_mm"] == main_by_id[p["cargo_id"]]["width_mm"]


def test_5_rotation_rechecks_full_cross_width():
    packages = [pkg("C1", 1500, 900), pkg("C2", 1500, 900)]
    result = plan(packages)
    assert result["summary"]["placed_count"] == 2
    for p in result["solve"]["placements"]:
        assert p["width_mm"] <= 1176 + 0.01
        assert p["y"] + p["width_mm"] <= 1176 + 0.01


def test_6_stacking_respects_band_and_support():
    packages = [pkg(f"C{i}", 3000, 1100, 1000, stackable=True, top_load=500, layers=3)
                for i in range(5)]
    result = plan(packages, stacking=True)
    assert result["summary"]["stacked_count"] >= 1
    for p in result["solve"]["placements"]:
        assert p["y"] + p["width_mm"] <= 1176 + 0.01
    stacked = [p for p in result["solve"]["placements"] if p["tier"] > 0]
    assert stacked and all(p["support_below"] for p in stacked)


def test_7_too_few_packages_does_not_fabricate_cargo():
    packages = [pkg("C1", 1000, 800)]
    result = plan(packages)
    assert result["summary"]["placed_count"] == 1
    assert result["summary"]["unplaced_count"] == 0
    assert len(result["solve"]["placements"]) == 1
    assert result["solve"]["used_volume_m3"] == pytest.approx(0.4)


def test_8_too_many_packages_returns_unplaced_not_buffer_overflow():
    packages = [pkg(f"C{i:02d}", 500, 900) for i in range(30)]
    result = plan(packages)
    placed = result["summary"]["placed_count"]
    # What this pins is the overflow behaviour, not how many fit: the surplus has
    # to come back as unplaced cargo rather than silently vanish or push packs
    # past the one-side boundary.
    assert 0 < placed < 30
    assert result["summary"]["unplaced_count"] == 30 - placed
    assert len(result["solve"]["unplaced"]) == result["summary"]["unplaced_count"]
    half_width = get_profile("40GP").internal_width_mm / 2
    assert all(p["y"] + p["width_mm"] <= half_width + 0.01
               for p in result["solve"]["placements"])


def test_9_weight_and_cg_reflect_single_side_layout():
    packages = [pkg(f"C{i}", 500, 800, mass=100 + i) for i in range(8)]
    result = plan(packages)
    balance = result["validation"]["balance"]
    assert balance["left_mass_kg"] > balance["right_mass_kg"]
    assert balance["left_share"] > 0.8
    assert balance["cg_y_mm"] < 1176
    assert balance["offset_y_from_centre_mm"] < 0


def test_10_top_view_rotates_and_marks_three_regions():
    packages = [pkg("C1", 1000, 800)]
    result = plan(packages)
    svg = render_view("top", [
        Placement(**{k: v for k, v in p.items() if k in Placement.__dataclass_fields__})
        for p in result["solve"]["placements"]
    ], get_profile("40GP"), status=result["status"],
        strategy=result["strategy"])
    assert 'data-one-side="true"' in svg
    assert svg.count('data-region="left_main"') == 1
    assert svg.count('data-region="buffer"') == 1
    assert svg.count('data-region="right_reserved"') == 1
    assert "柜头" in svg and "柜门" in svg and "左壁" in svg


def test_11_plan_round_trip_preserves_strategy_coordinates():
    packages = [pkg("C1", 1000, 800)]
    result = plan(packages)
    restored = json.loads(json.dumps(result))
    assert restored["strategy"] == result["strategy"]
    assert restored["solve"]["placements"] == result["solve"]["placements"]
    assert restored["strategy"]["target_side"] == "LEFT"
    assert restored["cargo_coordinates"][0]["cargo_id"] == "C1"
    assert isinstance(restored["cargo_rotations"][0]["rotated_90"], bool)
    assert restored["stacking_relationships"][0]["supported_by"] == []
    assert restored["center_of_gravity"]["x_mm"] is not None
    assert restored["constraint_validation_results"]["status"] == result["status"]


def test_12_original_strategy_regression_no_strategy_block():
    packages = [pkg("C1", 1000, 800)]
    result = build_plan([], packages, get_profile("40GP"))
    assert result.get("strategy") is None
    assert result["status"] == "FEASIBLE"
    assert result["solve"]["placements"][0]["y"] + result["solve"]["placements"][0]["width_mm"] <= 2352


def test_reserve_violation_is_independently_rejected():
    config = OneSideCompactConfig()
    packages = [pkg("X", 400, 800)]
    bad = [Placement("X", 0, 1900, 0, 400, 300, 300, False, 0, "gross", 100)]
    findings = validate_placements(bad, config, 2352)
    assert {f["code"] for f in findings} >= {"RESERVE_VIOLATION", "ONE_SIDE_BOUNDARY"}


def test_container_profiles_use_their_own_effective_width():
    # Each profile must contribute its own width: the confirmed 40GP is 2350, the
    # open-top boxes are still 2352, the reefer is 2290.  A shared constant would
    # make these four numbers identical.
    for code, expected_width in (("40GP", 2350), ("40OT", 2352), ("40RF", 2290), ("40FR", 2352)):
        result = build_plan(
            [], [pkg("A", 500, 500)], get_profile(code),
            strategy_options={"strategy_code": "ONE_SIDE_COMPACT"},
        )
        assert result["strategy"]["width_mm"] == expected_width
        assert result["strategy"]["target_end_mm"] == pytest.approx(expected_width * 0.5)
        assert result["summary"]["placed_count"] == 1


def test_api_solve_save_restore_and_region_diagram(app_env):
    packages = [asdict(pkg("A", 1000, 800)), asdict(pkg("B", 1000, 800))]
    solved = app_env.post("/api/v1/loading/solve", json={
        "packages": packages, "container_code": "40GP",
        "strategy": {"strategy_code": "ONE_SIDE_COMPACT", "allow_expansion": False},
    })
    assert solved.status_code == 200, solved.text
    plan = solved.json()["data"]
    half_width = get_profile("40GP").internal_width_mm / 2
    assert plan["strategy"]["target_end_mm"] == pytest.approx(half_width)
    assert all(p["y"] + p["width_mm"] <= half_width + 0.01
               for p in plan["solve"]["placements"])

    saved = app_env.post("/api/v1/loading/plans", json={
        "name": "ONE_SIDE_COMPACT 验收", "container_code": "40GP",
        "plan": plan, "input_data": {"packages": packages},
    })
    assert saved.status_code == 201, saved.text
    plan_id = saved.json()["data"]["plan_id"]
    fetched = app_env.get(f"/api/v1/loading/plans/{plan_id}")
    assert fetched.status_code == 200
    restored = fetched.json()["data"]["plan"]
    assert restored["strategy"] == plan["strategy"]
    assert restored["solve"]["placements"] == plan["solve"]["placements"]

    diagram = app_env.get(f"/api/v1/loading/plans/{plan_id}/diagram?view=top")
    assert diagram.status_code == 200
    assert 'data-one-side="true"' in diagram.text
    assert "柜头 / FRONT" in diagram.text
    assert "right_reserved" in diagram.text
    assert "LOCKED" in diagram.text

    report = app_env.get(f"/api/v1/loading/plans/{plan_id}/report")
    assert report.status_code == 200
    assert "ONE_SIDE_COMPACT" in report.text
    assert "右侧 20% 强制预留区不可侵入" in report.text

    pdf = app_env.get(f"/api/v1/loading/plans/{plan_id}/export.pdf")
    assert pdf.status_code == 200
    assert pdf.content.startswith(b"%PDF")
    # The old assertion was `b"ONE_SIDE_COMPACT" in pdf.content or len(...) > 1000`,
    # and the second half is true for any PDF — so a report that lost the
    # strategy name still passed. Read the actual page text instead.
    import fitz
    with fitz.open(stream=pdf.content, filetype="pdf") as doc:
        assert doc.page_count >= 1
        text = "\n".join(page.get_text() for page in doc)
    assert "ONE_SIDE_COMPACT" in text, text[:400]
    assert len(pdf.content) > 1000

    archive = app_env.get(f"/api/v1/loading/plans/{plan_id}/export.zip")
    assert archive.status_code == 200
    with zipfile.ZipFile(BytesIO(archive.content)) as zf:
        names = zf.namelist()
        top_name = next(name for name in names if name.endswith("views/TOP.svg"))
        top = zf.read(top_name).decode("utf-8")
        assert 'data-one-side="true"' in top
        assert 'data-region="right_reserved"' in top
        assert any(name.endswith("report/loading-report.pdf") for name in names)


