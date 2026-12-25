"""Phase 5: the signed documents must say what the run was asked to do.

A plan can be solved under a hard stacking rule, a heuristic compactness
objective, and a condition scoped to one container.  If the HTML, the workbook
and the PDF only print geometry, all three look like the same neutral plan.
This file pins the three export surfaces against that, and pins two statements
that used to be wrong: `only` was printed as "allow mixed sizes", and empty
regions were summed into a number that looked like usable space.
"""

from __future__ import annotations

from io import BytesIO

import fitz
from openpyxl import load_workbook

from app.services.loading.condition_library import describe_same_size
from app.services.loading.container_specs import get_profile
from app.services.loading.export_service import build_pdf_report
from app.services.loading.reporting import build_export_xlsx, build_report_html
from app.services.loading.solver import Placement
from app.services.loading.space_analysis import analyze_space

_AREA_NOTE = "不相连的空白区不得相加"


def _placement(cid: str, x: float) -> Placement:
    return Placement(
        cargo_id=cid, x=x, y=0, z=0, length_mm=1000, width_mm=800, height_mm=600,
        rotated=False, tier=0, mass_basis="gross", gross_weight_kg=100.0,
        support_below=[], warnings=[],
    )


def _plan() -> tuple[dict, list[Placement]]:
    container = get_profile("40GP")
    placements = [_placement(f"P{i}", i * 1000) for i in range(1, 4)]
    plan = {
        "status": "FEASIBLE",
        "container": container.to_dict(),
        "summary": {"package_count": 3, "placed_count": 3, "unplaced_count": 0,
                    "total_mass_kg": 300.0, "occupied_length_mm": 3000,
                    "remaining_length_mm": 8800},
        "quality": {"total_gross_weight_kg": 300.0, "package_count": 3},
        "solve": {"placements": [p.to_dict() for p in placements], "unplaced": []},
        "strategy": {"strategy_code": "N_LAYER_CONSTRAINT_AWARE",
                     "same_size_stacking": "only", "target_layers": 3},
        "conditions": [
            {"condition_id": "same_size_stacking", "name": "同尺寸叠放",
             "condition_type": "HARD", "parameters": {"mode": "only"},
             "applies_to": ["C2"], "applies_to_all": False},
            {"condition_id": "dense_arrangement", "name": "密集排列",
             "condition_type": "OBJECTIVE", "parameters": {},
             "applies_to": None, "applies_to_all": True},
        ],
        "same_size": {"mode": "only", "hard": True, "tolerance_mm": 0,
                      "stack_count": 2, "satisfied_stacks": 2, "mixed_stacks": 0},
        "density": {"enabled": True, "method": "HEURISTIC",
                    "method_note": "启发式评分，不声称全局最优。",
                    "unused_inside_envelope_m2": 1.25,
                    "area_note": "二维底面估计；不相连的空白区不得相加当作可用面积。"},
        "conditions_scope": {"label": "C2", "applied": ["same_size_stacking",
                                                       "dense_arrangement"],
                             "run_total": 2},
    }
    return plan, placements


def test_describe_same_size_names_the_strict_mode():
    assert "仅同尺寸" in describe_same_size({"same_size_stacking": "only"})
    assert "允许混尺寸" not in describe_same_size({"same_size_stacking": "only"})


def test_the_html_report_shows_conditions_execution_and_the_floor_caveat():
    plan, _ = _plan()
    html = build_report_html(plan, name="条件验收")
    assert "本次执行条件" in html
    assert "同尺寸叠放" in html and "密集排列" in html
    assert "C2" in html
    assert "HEURISTIC" in html
    assert "二维底面估计" in html
    assert _AREA_NOTE in html
    # The strict mode is no longer described as its own opposite.
    assert "仅同尺寸叠放" in html
    assert "未启用（允许混尺寸）" not in html


def test_the_workbook_carries_the_same_receipt():
    plan, _ = _plan()
    wb = load_workbook(BytesIO(build_export_xlsx(plan, name="条件验收")))
    rows = {str(row[0].value): str(row[1].value or "")
            for row in wb["方案摘要"].iter_rows(min_row=2)}
    assert "同尺寸叠放" in rows["本次启用条件"]
    assert "仅同尺寸" in rows["同尺寸摞放执行"]
    assert "硬约束" in rows["同尺寸摞放执行"]
    assert _AREA_NOTE in rows["剩余空间口径"]
    assert "C2" in rows["本柜实际执行条件"]


def test_the_pdf_signed_page_names_the_conditions_and_the_caveat():
    plan, placements = _plan()
    pdf = build_pdf_report(plan, placements, get_profile("40GP"), name="条件验收")
    text = fitz.open(stream=pdf, filetype="pdf")[0].get_text()
    assert "本次启用条件" in text
    assert "同尺寸叠放" in text
    assert "C2" in text
    assert _AREA_NOTE in text
    assert "仅同尺寸" in text


def test_residual_space_is_marked_as_a_disjoint_2d_estimate():
    plan, _ = _plan()
    result = analyze_space(plan, plan["container"], "C1")
    basis = result["estimate_basis"]
    assert basis["kind"] == "DISJOINT_2D_FLOOR_ESTIMATE"
    assert basis["free_space_total_is_loadable"] is False
    assert "算术和" in basis["note"]
    assert basis["largest_continuous_free_m3"] >= 0
