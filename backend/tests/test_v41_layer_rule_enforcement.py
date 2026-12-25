"""Gate V4.1-B — layer rules ACTUALLY change solving, not just capability field."""
from __future__ import annotations

from app.services.simple_packing.service import solve_packing, SolveOptions
from app.services.simple_packing.layer_rule_enforcer import (
    derive_requirement, enforce_on_stacks, verdict_for_stack, stack_layer_count,
    BLOCK_P_SALES, BLOCK_MIN, BLOCK_EXACT, RULE_VERSION,
)


def _cargo(cid, *, exact=None, min_layers=None, max_layers=None, p_sales=False,
           l=1000, w=800, h=500, gross=10.0):
    d = {
        "cargo_id": cid, "description": cid, "package_type": "CTN",
        "quantity": 1, "package_count": 1,
        "length_mm": l, "width_mm": w, "height_mm": h,
        "gross_weight_kg": gross, "net_weight_kg": None,
        "stackable": True, "stackable_known": True,
        "gross_weight_basis": "per_package", "can_rotate_90": True,
    }
    if exact is not None:
        d["exact_stack_layers"] = exact
    if min_layers is not None:
        d["min_stack_layers"] = min_layers
    if max_layers is not None:
        d["max_layers"] = None  # unknown field not set
        d["max_stack_layers"] = max_layers
    if p_sales:
        d["p_sales_exact_two_layers"] = True
    return d


def test_derive_requirement_traces_source_fields():
    p = _cargo("A", exact=2, min_layers=1, p_sales=True)
    req = derive_requirement(type("P", (), p)())
    assert req.exact_layers == 2
    assert req.min_layers == 1
    assert req.p_sales_exact_two is True
    assert "exact_stack_layers" in req.sources
    assert "p_sales_exact_two_layers" in req.sources


def test_p_sales_single_layer_stack_is_blocked():
    """A P（双层）carton that ends up alone must be BLOCKED, not accepted."""
    p = _cargo("P1", p_sales=True)
    out = solve_packing([p], container_code="40GP", container_count=1,
                        options=SolveOptions(layout_mode="stack",
                                             enforce_layer_rules=True,
                                             include_views=False))
    assert out["layer_enforcement"]["version"] == RULE_VERSION
    assert out["summary"]["placed_packages"] == 0, (
        "P（双层）alone (1 layer) must be BLOCKED, not silently placed"
    )
    unplaced_ids = {u["package_id"] for u in out["unplaced"]}
    assert "P1" in unplaced_ids
    assert out["summary"]["unplaced_packages"] >= 1


def test_enforcement_changes_result_vs_default():
    """Same input: default off historically places; enforced on blocks the rule."""
    pkgs = [_cargo(f"P{i}", p_sales=True) for i in range(3)]
    off = solve_packing(pkgs, container_code="40GP", container_count=1,
                        options=SolveOptions(layout_mode="stack",
                                             enforce_layer_rules=False,
                                             include_views=False))
    on = solve_packing(pkgs, container_code="40GP", container_count=1,
                       options=SolveOptions(layout_mode="stack",
                                            enforce_layer_rules=True,
                                            include_views=False))
    off_placed = off["summary"]["placed_packages"]
    on_placed = on["summary"]["placed_packages"]
    assert off["layer_enforcement"]["enabled"] is False
    assert on["layer_enforcement"]["changed"] is True
    assert on_placed < off_placed, (
        f"layer enforcement must change the result: off={off_placed} on={on_placed}"
    )


def test_exact_two_layers_paired_stack_passes():
    """Two P（双层）cartons stacked exactly two layers satisfies the rule."""
    from app.services.simple_packing.models import Node, stack_bounds, stack_weight
    from app.services.simple_packing.stacking import Stack
    from app.services.simple_packing.service import build_packages
    p1 = build_packages([_cargo("P1", p_sales=True)])[0]
    p2 = build_packages([_cargo("P2", p_sales=True)])[0]
    root = Node(package=p1, x=0, y=0, z=0, layer=0)
    child = Node(package=p2, x=0, y=0, z=p1.height_mm, layer=1)
    root.children = [child]
    l, w, h = stack_bounds(root)
    st = Stack(stack_id="S1", root=root, footprint_l_mm=l, footprint_w_mm=w,
               height_mm=h, total_weight_kg=stack_weight(root), support_evidence="DIMENSION")
    assert stack_layer_count(st) == 2
    reqs = {derive_requirement(p1).package_id: derive_requirement(p1),
            derive_requirement(p2).package_id: derive_requirement(p2)}
    ok, codes = verdict_for_stack(st, reqs)
    assert ok is True and codes == []


def test_min_layers_violation_code_present():
    """A min>1 package left alone is blocked with a min-layer code."""
    from app.services.simple_packing.models import Node, stack_bounds, stack_weight
    from app.services.simple_packing.stacking import Stack
    from app.services.simple_packing.service import build_packages
    p = build_packages([_cargo("M1", min_layers=2)])[0]
    root = Node(package=p, x=0, y=0, z=0, layer=0)
    l, w, h = stack_bounds(root)
    st = Stack(stack_id="S1", root=root, footprint_l_mm=l, footprint_w_mm=w,
               height_mm=h, total_weight_kg=stack_weight(root), support_evidence="DIMENSION")
    req = derive_requirement(p)
    ok, codes = verdict_for_stack(st, {p.package_id: req})
    assert ok is False
    assert BLOCK_MIN in codes
