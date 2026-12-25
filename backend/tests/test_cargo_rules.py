"""P3 regression: isolation matrix, support ratios, bearing chains, UNKNOWN honesty."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.cargo_library.rules import (
    CONFIRMED, HARD, UNKNOWN, IsolationMatrix, Item,
    summarize, validate_support_chain,
)


def _item(cid, tid, z=0, g=100, support=None, top=None, top_status=CONFIRMED,
          ratio=1.0, color=None, group=None):
    return Item(
        cargo_id=cid, cargo_type_id=tid, x=0, y=0, z=z,
        length_mm=1000, width_mm=1000, height_mm=500,
        gross_weight_kg=g, gross_weight_status=CONFIRMED,
        top_load_kg=top, top_load_status=top_status,
        support_below=list(support or []), support_ratio=ratio,
        color_group=color, group_id=group,
    )


def test_valid_stack_with_confirmed_top_load():
    lower = _item("LOW", "box", g=200, top=500, top_status=CONFIRMED)
    upper = _item("UP", "box", z=500, g=100, support=["LOW"])
    f = validate_support_chain([lower, upper])
    s = summarize(f)
    # Pinned: this stack is fully evidenced (CONFIRMED top load 500 >= 100 carried
    # on a supported upper carton), so the verdict must be FEASIBLE. Accepting
    # "FEASIBLE or CONDITIONAL" made a downgrade to CONDITIONAL invisible.
    assert s["status"] == "FEASIBLE"
    assert not any(x["code"] == "TOP_LOAD_EXCEEDED" for x in s["findings"])


def test_top_load_exceeded_is_hard():
    lower = _item("LOW", "box", g=200, top=50, top_status=CONFIRMED)
    upper = _item("UP", "box", z=500, g=100, support=["LOW"])
    s = summarize(validate_support_chain([lower, upper]))
    assert s["status"] == "INFEASIBLE"
    assert any(x["code"] == "TOP_LOAD_EXCEEDED" and x["severity"] == HARD
               for x in s["findings"])


def test_unknown_top_load_never_passes():
    lower = _item("LOW", "box", g=200, top=None, top_status=UNKNOWN)
    upper = _item("UP", "box", z=500, g=100, support=["LOW"])
    s = summarize(validate_support_chain([lower, upper]))
    codes = [x["code"] for x in s["findings"]]
    assert "TOP_LOAD_UNVERIFIED" in codes
    assert s["unknown_count"] >= 1
    assert s["status"] == "CONDITIONAL"  # not FEASIBLE, not PASS


def test_cumulative_chain_counts_ancestors():
    base = _item("BASE", "box", g=200, top=1000, top_status=CONFIRMED)
    mid = _item("MID", "box", z=500, g=300, support=["BASE"], top=1000, top_status=CONFIRMED)
    top = _item("TOP", "box", z=1000, g=400, support=["MID"])
    f = validate_support_chain([base, mid, top])
    # base carries 300+400=700 < 1000 -> ok; nothing exceeds
    assert not any(x.code == "TOP_LOAD_EXCEEDED" for x in f)
    # now base declared 600 -> 700 exceeds
    base.top_load_kg = 600
    f = validate_support_chain([base, mid, top])
    assert any(x.code == "TOP_LOAD_EXCEEDED" and "BASE" in x.cargo_ids for x in f)


def test_isolation_matrix_deny_and_allow():
    m = IsolationMatrix(deny_pairs=[("casting", "box")],
                        allow_types={"drum": {"pallet"}})
    up_c = _item("C", "casting", support=["B"])
    lo_b = _item("B", "box")
    assert m.can_stack(up_c, lo_b).code == "ISOLATION_DENIED"
    up_d = _item("D", "drum", support=["B"])
    assert m.can_stack(up_d, lo_b).code == "ISOLATION_NOT_ALLOWED"
    lo_p = _item("P", "pallet")
    assert m.can_stack(up_d, lo_p) is None


def test_color_separation_hard():
    m = IsolationMatrix(separate_colors=True)
    a = _item("A", "box", color="RED")
    b = _item("B", "box", color="BLUE")
    assert m.can_stack(a, b).code == "COLOR_SEPARATION"
    assert m.container_conflict(a, b).code == "COLOR_SPLIT_CONTAINER"


def test_missing_support_and_ratio_unknown():
    up = _item("UP", "box", support=["GHOST"], ratio=None)
    s = summarize(validate_support_chain([up]))
    codes = [x["code"] for x in s["findings"]]
    assert "SUPPORT_MISSING" in codes and "SUPPORT_RATIO_UNKNOWN" in codes
    assert s["status"] in ("INFEASIBLE", "CONDITIONAL")


def test_support_ratio_below_min_is_hard():
    lower = _item("LOW", "box", g=200, top=500)
    upper = _item("UP", "box", z=500, g=100, support=["LOW"], ratio=0.4)
    s = summarize(validate_support_chain([upper, lower], min_support_ratio=0.6))
    assert any(x["code"] == "INSUFFICIENT_SUPPORT" and x["severity"] == HARD
               for x in s["findings"])
