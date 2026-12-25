"""FINAL-POLISH CLOSEOUT V1.0 / F-03 — real truncation signal, three states.

``truncated`` must come from ``allocation.search_report.truncated_by_budget``,
never from the pre-call ``remaining < per_candidate_seconds`` estimate.  A
candidate skipped for deadline is ``skipped_by_budget``, not truncated; a
missing report is UNKNOWN, not a fabricated False.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from app.services.simple_packing import multi_plan as mp  # noqa: E402
from app.services.simple_packing.full_load import solve_full_load as real_solve  # noqa: E402

MISSING = object()


def _pkgs(n=4):
    return [{"cargo_id": f"F3-{i}", "length_mm": 800, "width_mm": 600,
             "height_mm": 500, "gross_weight_kg": 100.0, "source_row": i}
            for i in range(n)]


def _res(truncated=MISSING, *, stopped=False):
    res = {"result": {"per_bin": [], "placed": 0, "total": 0,
                      "occupy_m3": 0.0, "blocking_error_codes": []},
           "allocation": {}}
    if truncated is not MISSING:
        res["allocation"]["search_report"] = {"truncated_by_budget": truncated}
    if stopped:
        res["stopped"] = True
        res["reason"] = "budget"
    return res


def _constraint(mode="FIXED", *, codes=("20GP",), allowed=("20GP", "40GP")):
    if mode == "FIXED":
        return mp.PlanConstraint(mode="FIXED", fixed_codes=tuple(codes))
    return mp.PlanConstraint(mode="PREFERRED", fixed_codes=tuple(codes),
                             allowed_codes=tuple(allowed),
                             min_count=1, max_count=1)


def _patch(monkeypatch, result):
    calls = []

    def fake_solve(packages, **kwargs):
        calls.append(kwargs.get("container_codes"))
        return result

    monkeypatch.setattr("app.services.simple_packing.full_load.solve_full_load",
                        fake_solve)
    return calls


def test_1_tight_remaining_but_real_search_completed_is_false(monkeypatch):
    # 旧逻辑会因 remaining < per_candidate_seconds 误标 true。
    calls = _patch(monkeypatch, _res(False))
    out = mp.generate_multi_plan(_pkgs(), _constraint(), deadline_seconds=2.0,
                                 per_candidate_seconds=100.0)
    assert len(calls) == 1
    cand = out["candidates"][0]
    assert cand["truncated_by_budget"] is False
    assert cand["budget_status"] == "COMPLETED"
    assert cand["budget_source"] == "search_report"
    assert cand["failures"]["truncated"] is False
    assert cand["failures"]["budget_status"] == "COMPLETED"
    assert "SEARCH_BUDGET" not in {x["category"] for x in cand["failures"]["categories"]}


def test_2_real_truncated_true_is_reported(monkeypatch):
    _patch(monkeypatch, _res(True))
    out = mp.generate_multi_plan(_pkgs(), _constraint(), deadline_seconds=30.0,
                                 per_candidate_seconds=10.0)
    cand = out["candidates"][0]
    assert cand["truncated_by_budget"] is True
    assert cand["budget_status"] == "TRUNCATED"
    assert cand["failures"]["truncated"] is True
    assert "SEARCH_BUDGET" in {x["category"] for x in cand["failures"]["categories"]}
    assert out["search"]["budget_status_counts"]["TRUNCATED"] == 1


def test_3_deadline_skipped_is_not_a_candidate_and_not_truncated(monkeypatch):
    calls = _patch(monkeypatch, _res(False))
    out = mp.generate_multi_plan(_pkgs(), _constraint("PREFERRED"),
                                 deadline_seconds=1.0, per_candidate_seconds=10.0)
    assert calls == [], "deadline 前不得启动求解"
    assert out["candidates"] == []
    assert out["search"]["skipped_by_budget"], "必须留下跳过留痕"
    assert all(x["reason"] == "SEARCH_BUDGET_EXHAUSTED"
               for x in out["search"]["skipped_by_budget"])
    assert out["search"]["truncated_candidate_ids"] == []
    assert out["search"]["budget_status_counts"]["TRUNCATED"] == 0


def test_4_started_but_budget_exhausted_is_true(monkeypatch):
    _patch(monkeypatch, _res(True))
    out = mp.generate_multi_plan(_pkgs(), _constraint("PREFERRED"),
                                 deadline_seconds=30.0, per_candidate_seconds=2.0)
    assert len(out["candidates"]) >= 1
    assert all(c["budget_status"] == "TRUNCATED" for c in out["candidates"])
    assert out["search"]["skipped_by_budget"] == []


def test_5_missing_search_report_is_unknown_not_false(monkeypatch):
    _patch(monkeypatch, _res(MISSING))
    out = mp.generate_multi_plan(_pkgs(), _constraint(), deadline_seconds=30.0,
                                 per_candidate_seconds=10.0)
    cand = out["candidates"][0]
    assert cand["truncated_by_budget"] is False  # legacy bool, safe default
    assert cand["budget_status"] == "UNKNOWN"
    assert cand["failures"]["budget_status"] == "UNKNOWN"
    assert out["search"]["budget_status_counts"]["UNKNOWN"] == 1


def test_6_mixed_completed_and_skipped_are_not_confused(monkeypatch):
    def fake_solve(packages, **kwargs):
        time.sleep(1.2)  # 让后续候选撞上 deadline
        return _res(False)

    monkeypatch.setattr("app.services.simple_packing.full_load.solve_full_load",
                        fake_solve)
    out = mp.generate_multi_plan(_pkgs(), _constraint("PREFERRED"),
                                 deadline_seconds=2.5, per_candidate_seconds=10.0)
    planned = out["search"]["compositions_planned"]
    assert planned >= 2
    assert len(out["candidates"]) >= 1, "至少一个候选真正启动"
    assert out["search"]["skipped_by_budget"], "后续候选应因 deadline 跳过"
    assert len(out["candidates"]) + len(out["search"]["skipped_by_budget"]) == planned
    assert all(c["budget_status"] == "COMPLETED" for c in out["candidates"])
    assert all(c["truncated_by_budget"] is False for c in out["candidates"])
    assert out["search"]["budget_status_counts"]["TRUNCATED"] == 0
    assert out["search"]["truncated_candidate_ids"] == []


def test_budget_status_source_is_unavailable_on_exception(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("solver exploded")

    monkeypatch.setattr("app.services.simple_packing.full_load.solve_full_load",
                        boom)
    out = mp.generate_multi_plan(_pkgs(), _constraint(), deadline_seconds=30.0,
                                 per_candidate_seconds=10.0)
    failed = out["candidates"][0]
    assert failed["budget_status"] == "UNKNOWN"
    assert failed["budget_source"] == "unavailable"
    assert failed["failures"]["truncated"] is False
    assert failed["failures"]["budget_status"] == "UNKNOWN"
    assert real_solve is not None  # keep import meaningful
