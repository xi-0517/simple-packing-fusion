"""货物三维几何一致性 · 服务器侧（专项案例 A / B / C / F）。

前端 `tests/geometry-consistency.test.ts` 用同一组数字（高度 800 / 底面 795、
800、805）验了视觉包围盒与几何判定；这里验服务端 Validator 给出**同一个
结论**——否则就会出现"界面看着不重叠、服务端报重叠"（或反过来），操作员
只好像猜谜一样反复试。

另有一条：旋转过的货物，其 `length_mm/width_mm` 已经是当前朝向的占位尺寸，
后端判越界必须直接用它，不能再按 `rotated` 交换一次。
"""

from __future__ import annotations

from app.services.loading.container_specs import get_profile
from app.services.loading.manifest import CargoPackage
from app.services.loading.solver import Placement
from app.services.loading.validator import validate


def _pkg(cargo_id: str, length=1000, width=1000, height=800) -> CargoPackage:
    return CargoPackage(
        cargo_id=cargo_id, description=cargo_id, package_type="Carton", quantity=1,
        package_count=1, length_mm=length, width_mm=width, height_mm=height,
        gross_weight_kg=100.0, net_weight_kg=None, can_rotate_90=False,
        stackable=True, stackable_known=True,
    )


def _place(pkg: CargoPackage, x=0.0, y=0.0, z=0.0, rotated=False) -> Placement:
    return Placement(
        cargo_id=pkg.cargo_id, x=x, y=y, z=z,
        length_mm=pkg.length_mm, width_mm=pkg.width_mm, height_mm=pkg.height_mm,
        rotated=rotated, tier=1, mass_basis="gross",
        gross_weight_kg=pkg.gross_weight_kg, planning_mass_kg=pkg.gross_weight_kg,
    )


def _overlap_pairs(a: Placement, b: Placement) -> list[list[str]]:
    box = get_profile("20GP")
    pa, pb = _pkg(a.cargo_id, a.length_mm, a.width_mm, a.height_mm), _pkg(b.cargo_id, b.length_mm, b.width_mm, b.height_mm)
    result = validate([pa, pb], [a, b], [], box)
    return [f.cargo_ids for f in result.findings if f.code == "OVERLAP"]


def test_a_gap_of_5mm_is_not_an_overlap():
    a = _place(_pkg("A", height=800), z=0)
    b = _place(_pkg("B", height=600), z=805)
    assert _overlap_pairs(a, b) == []


def test_exact_contact_is_not_an_overlap():
    a = _place(_pkg("A", height=800), z=0)
    b = _place(_pkg("B", height=600), z=800)
    assert _overlap_pairs(a, b) == []


def test_penetration_of_5mm_is_an_overlap():
    a = _place(_pkg("A", height=800), z=0)
    b = _place(_pkg("B", height=600), z=795)
    pairs = _overlap_pairs(a, b)
    assert pairs, "795 压进 800 里 5mm，Validator 必须报 OVERLAP"
    assert sorted(pairs[0]) == ["A", "B"]


def test_rotated_placement_uses_its_occupancy_size_for_bounds():
    """旋转后的占位尺寸就是 length/width，判越界不再二次交换。

    占位 800（长）× 1200（宽）的箱子放进 20GP（5850×2350）：
    x=5050 时刚好贴到 5850，合法；再往右就出柜（Validator 的越界容差是 1mm，
    所以拿 5060 试，而不是贴着 5851 这种边界值）。
    """
    box = get_profile("20GP")
    pkg = _pkg("R", length=800, width=1200, height=900)
    ok = _place(pkg, x=5050, y=0, z=0, rotated=True)
    assert [f for f in validate([pkg], [ok], [], box).findings
            if f.code == "LENGTH_OVERFLOW"] == []

    bad = _place(pkg, x=5060, y=0, z=0, rotated=True)
    assert [f for f in validate([pkg], [bad], [], box).findings
            if f.code == "LENGTH_OVERFLOW"]
