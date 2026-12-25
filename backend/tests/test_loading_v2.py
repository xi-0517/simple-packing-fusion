"""V2 weight/CG analysis, SVG overlays and engineering export tests."""
from __future__ import annotations

import io
import json
import zipfile

import fitz
import pytest

from app.services.loading.analysis_diagrams import ANALYSIS_VIEWS, render_analysis
from app.services.loading.container_specs import get_profile
from app.services.loading.diagrams import render_view
from app.services.loading.export_service import (
    build_export_zip, build_pdf_report, svg_to_png,
)
from app.services.loading.solver import Placement
from app.services.loading.weight import compute_balance


def _placement(cid: str, x: float, y: float, z: float, length: float, width: float,
               height: float, mass: float, tier: int = 0, rotated: bool = False,
               support: list[str] | None = None) -> Placement:
    return Placement(
        cargo_id=cid, x=x, y=y, z=z, length_mm=length, width_mm=width,
        height_mm=height, rotated=rotated, tier=tier, mass_basis="gross",
        gross_weight_kg=mass, support_below=support or [], warnings=[],
    )


def _plan(placements: list[Placement]) -> dict:
    container = get_profile("40GP")
    return {
        "status": "FEASIBLE",
        "container": container.to_dict(),
        "summary": {"package_count": len(placements), "placed_count": len(placements),
                    "unplaced_count": 0},
        "quality": {"total_gross_weight_kg": sum(p.gross_weight_kg or 0 for p in placements)},
        "solve": {
            "placements": [
                {
                    "cargo_id": p.cargo_id, "x": p.x, "y": p.y, "z": p.z,
                    "length_mm": p.length_mm, "width_mm": p.width_mm,
                    "height_mm": p.height_mm, "rotated": p.rotated, "tier": p.tier,
                    "mass_basis": p.mass_basis, "gross_weight_kg": p.gross_weight_kg,
                    "support_below": p.support_below, "warnings": p.warnings,
                }
                for p in placements
            ],
            "unplaced": [],
        },
    }


def test_cg_is_mass_weighted_and_all_splits_reconcile():
    container = get_profile("40GP")
    placements = [
        _placement("A", 0, 0, 0, 1000, 1000, 1000, 100),
        _placement("B", 1000, 0, 0, 1000, 1000, 1000, 300),
        _placement("C", 0, 1000, 1000, 1000, 1000, 500, 50, tier=1),
    ]
    balance = compute_balance(placements, container)
    assert balance.total_mass_kg == 450
    assert balance.cg_x_mm == pytest.approx((500 * 100 + 1500 * 300 + 500 * 50) / 450, abs=0.05)
    assert balance.cg_z_mm == pytest.approx((500 * 100 + 500 * 300 + 1250 * 50) / 450, abs=0.05)
    assert balance.left_mass_kg + balance.right_mass_kg == pytest.approx(450)
    assert balance.front_half_mass_kg + balance.back_half_mass_kg == pytest.approx(450)
    assert sum(z["mass_kg"] for z in balance.zones) == pytest.approx(450)
    assert sum(z["share"] for z in balance.zones) == pytest.approx(1)
    assert balance.left_share + balance.right_share == pytest.approx(1)
    assert balance.front_share + balance.back_share == pytest.approx(1)
    assert balance.cg_is_estimated is True
    assert balance.cg_method == "uniform_box_centroid"


def test_rotated_placement_uses_placed_dimensions_for_cg():
    container = get_profile("40GP")
    # The solver stores the already-rotated footprint; compute_balance must use
    # 800 x 600, not the original 600 x 800.
    placement = _placement("R", 0, 0, 0, 800, 600, 400, 100, rotated=True)
    balance = compute_balance([placement], container)
    assert balance.cg_x_mm == 400
    assert balance.cg_y_mm == 300
    assert balance.cg_z_mm == 200


def test_analysis_and_view_svgs_use_the_same_cg():
    container = get_profile("40GP")
    placements = [
        _placement("A", 0, 0, 0, 3000, 1200, 1000, 1000),
        _placement("B", 6000, 0, 0, 3000, 1200, 1000, 1000),
    ]
    balance = compute_balance(placements, container)
    for view in ("top", "side", "end", "front", "isometric"):
        svg = render_view(view, placements, container, status="FEASIBLE", show_cg=True, draft=False)
        assert 'data-cg="true"' in svg
        assert "DRAFT" not in svg
        off = render_view(view, placements, container, status="FEASIBLE", show_cg=False)
        assert 'data-cg="true"' not in off
    for kind in ANALYSIS_VIEWS:
        svg = render_analysis(kind, placements, container, status="FEASIBLE", draft=False)
        assert f'data-analysis="{kind}"' in svg
        assert "DRAFT" not in svg
    cg_plan = render_analysis("cg_plan", placements, container, status="FEASIBLE", draft=False)
    assert f'data-cg-x="{balance.cg_x_mm:g}"' in cg_plan
    zones = render_analysis("zones", placements, container, status="FEASIBLE", draft=False)
    assert "合计校验" in zones
    assert f"{balance.total_mass_kg:,.1f}" in zones


def test_png_pdf_and_zip_are_real_files_and_reports_are_paginated():
    container = get_profile("40GP")
    placements = [_placement(f"P{i}", i * 1000, 0, 0, 1000, 800, 600, 100)
                  for i in range(8)]
    plan = _plan(placements)
    svg = render_view("top", placements, container, show_cg=True)
    png = svg_to_png(svg, 2)
    assert png.startswith(b"\x89PNG")
    assert len(png) > 10_000

    formal = build_pdf_report(plan, placements, container, name="TEST-FORMAL", draft=False)
    assert formal.startswith(b"%PDF")
    doc = fitz.open(stream=formal, filetype="pdf")
    assert doc.page_count >= 4
    assert "DRAFT" not in doc[0].get_text()
    assert doc[1].get_images()  # four spatial views
    assert doc[2].get_images()  # CG/balance/zones
    draft = build_pdf_report(plan, placements, container, name="TEST-DRAFT", draft=True)
    draft_doc = fitz.open(stream=draft, filetype="pdf")
    assert "DRAFT" in draft_doc[0].get_text()

    archive = build_export_zip(plan, placements, container, name="TEST-ZIP", draft=False)
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        names = set(zf.namelist())
        for required in (
            "loading-plan-export/views/ISO.svg", "loading-plan-export/views/TOP.png",
            "loading-plan-export/views/FRONT.svg", "loading-plan-export/views/SIDE.svg",
            "loading-plan-export/report/loading-report.pdf",
            "loading-plan-export/plan/plan-summary.json",
        ):
            assert required in names
        summary = json.loads(zf.read("loading-plan-export/plan/plan-summary.json"))
        assert summary["status"] == "FEASIBLE"
        assert "placements" in summary and "balance" in summary
        assert zf.read("loading-plan-export/views/TOP.png").startswith(b"\x89PNG")
        assert zf.read("loading-plan-export/views/TOP.svg").startswith(b"<svg")
