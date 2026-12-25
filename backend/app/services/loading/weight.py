"""Authoritative mass, centre-of-gravity and load-distribution calculations.

CG is computed from the actual package mass and the centre coordinates of each
placement.  Balance limits are configurable parameters; when no approved limit
is supplied, the numeric offsets are reported without claiming legal or
operational approval.  Cargo CG, floor/local load, road axle load and container
payload are distinct checks and are never conflated.

Missing masses are excluded from the CG and explicitly counted; they are never
silently replaced by an average or a guessed value.

Coordinates follow the solver convention:
    x = 0 at the container front, +x toward the doors (mm)
    y = 0 at the left inner wall, +y toward the right (mm)
    z = 0 at the floor, +z upward (mm)

A package's own CG is the geometric centre of the placed (already rotated)
bounding box unless a future data source supplies a real per-package CG.
That assumption is exposed as ``cg_method`` / ``cg_is_estimated`` and is never
presented as a measured value.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .container_specs import ContainerProfile
from .solver import Placement
from . import weight_semantics as wsem


@dataclass
class WeightBalance:
    total_mass_kg: float
    known_mass_kg: float
    mass_basis: str
    mass_basis_counts: dict[str, int]
    known_mass_count: int
    total_package_count: int
    cg_x_mm: float | None
    cg_y_mm: float | None
    cg_z_mm: float | None
    offset_x_from_mid_mm: float | None
    offset_y_from_centre_mm: float | None
    offset_x_percent: float | None
    offset_y_percent: float | None
    zones: list[dict] = field(default_factory=list)
    left_mass_kg: float = 0.0
    right_mass_kg: float = 0.0
    front_half_mass_kg: float = 0.0
    back_half_mass_kg: float = 0.0
    missing_mass_ids: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    # Reference geometry and normalised shares are all derived here so the
    # frontend never has to re-implement the CG or balance arithmetic.
    container_center_x_mm: float = 0.0
    container_center_y_mm: float = 0.0
    container_center_z_mm: float = 0.0
    left_share: float = 0.0
    right_share: float = 0.0
    front_share: float = 0.0
    back_share: float = 0.0
    left_right_difference_kg: float = 0.0
    front_back_difference_kg: float = 0.0
    left_right_difference_percent: float = 0.0
    front_back_difference_percent: float = 0.0
    cg_method: str = "none"
    cg_is_estimated: bool = True
    zone_method: str = "placement_cg_x"
    #: How many packages fall in each weight class (see ``weight_semantics``).
    mass_basis_detail: dict[str, int] = field(default_factory=dict)
    #: True only when every weighed package is a declared gross weight, i.e. the
    #: mass can back a formal payload conclusion rather than a provisional one.
    formal_payload_verified: bool = False
    #: Human-readable description of ``mass_basis``.
    weight_basis_label: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _zone_of(x_centre: float, length: float, count: int = 4) -> int:
    if length <= 0:
        return 0
    index = int(x_centre / length * count)
    return max(0, min(count - 1, index))


def _share(value: float, total: float) -> float:
    return round(value / total, 6) if total > 0 else 0.0


def compute_balance(placements: list[Placement], container: ContainerProfile,
                    zone_count: int = 4) -> WeightBalance:
    total = 0.0
    sx = sy = sz = 0.0
    missing: list[str] = []
    basis_counts: dict[str, int] = {}
    zone_masses = [0.0] * zone_count
    left = right = 0.0
    front = back = 0.0
    mid_x = container.internal_length_mm / 2
    mid_y = container.internal_width_mm / 2
    mid_z = container.internal_height_mm / 2

    for p in placements:
        m = wsem.mass_of(p)
        if m is None or m <= 0:
            missing.append(p.cargo_id)
            basis_counts["missing"] = basis_counts.get("missing", 0) + 1
            continue
        total += m
        basis_counts[p.mass_basis] = basis_counts.get(p.mass_basis, 0) + 1
        # p.length_mm etc. are the *placed* dimensions after 90-degree rotation.
        cx = p.x + p.length_mm / 2
        cy = p.y + p.width_mm / 2
        cz = p.z + p.height_mm / 2
        sx += cx * m
        sy += cy * m
        sz += cz * m
        zone_masses[_zone_of(cx, container.internal_length_mm, zone_count)] += m
        # A package that straddles the centre line is not on one side of it.
        # Sharing its mass by how much of its width falls either side treats it
        # as uniform, which is the same assumption the CG itself already makes;
        # assigning the whole carton to whichever half contains its centre
        # would report a 2.4 m wide crate as entirely port-side.
        y0, y1 = p.y, p.y + p.width_mm
        left_part = max(0.0, min(y1, mid_y) - max(y0, 0.0))
        span = max(y1 - y0, 1e-9)
        share = min(1.0, max(0.0, left_part / span))
        left += m * share
        right += m * (1.0 - share)
        if cx < mid_x:
            front += m
        else:
            back += m

    if total <= 0:
        return WeightBalance(
            total_mass_kg=0.0, known_mass_kg=0.0, mass_basis="none",
            mass_basis_counts=basis_counts, known_mass_count=0,
            total_package_count=len(placements),
            cg_x_mm=None, cg_y_mm=None, cg_z_mm=None,
            offset_x_from_mid_mm=None, offset_y_from_centre_mm=None,
            offset_x_percent=None, offset_y_percent=None,
            zones=[], missing_mass_ids=missing,
            container_center_x_mm=round(mid_x, 1),
            container_center_y_mm=round(mid_y, 1),
            container_center_z_mm=round(mid_z, 1),
            notes=["没有可用的包装质量，无法计算重心"],
            mass_basis_detail=basis_counts,
            formal_payload_verified=False,
            weight_basis_label=wsem.aggregate_label("none"),
        )

    cg_x = sx / total
    cg_y = sy / total
    cg_z = sz / total

    notes: list[str] = []
    if missing:
        notes.append(f"{len(missing)} 件包装缺少质量，未计入重心：{', '.join(missing)}")
    class_list = [cls for cls, count in basis_counts.items() if cls != "missing"
                  for _ in range(count)]
    bases = set(class_list)
    formal = wsem.formal_payload_ok(class_list)
    if wsem.ESTIMATED in bases:
        notes.append("部分质量为估算值，重心仅为暂定")
    if bases and not formal:
        if bases <= wsem.NET_LIKE:
            notes.append("仅使用净重（或未标明净重/毛重的重量），未计包装自重，"
                         "载荷与重心为暂定")
        else:
            notes.append("质量为混合口径（"
                         + "、".join(wsem.label(b, short=True) for b in sorted(bases))
                         + "），不能作为正式毛重结论，载荷与重心为暂定")
    if wsem.UNLABELLED in bases:
        notes.append(
            f"{basis_counts.get(wsem.UNLABELLED, 0)} 件包装的重量来源未标明净重/毛重，"
            "已按不高于毛重的口径参与排布，不能用于正式载荷校验")
    if len(bases) > 1:
        notes.append("质量基准混合（" + "、".join(sorted(bases)) + "），请核对")
    notes.append("重心按每件货物均匀密度长方体的几何中心估算，不是实测单件重心")

    zone_width = container.internal_length_mm / zone_count
    zones = [
        {
            "index": i + 1,
            "from_mm": round(i * zone_width, 1),
            "to_mm": round((i + 1) * zone_width, 1),
            "length_mm": round(zone_width, 1),
            "mass_kg": round(zone_masses[i], 3),
            "share": _share(zone_masses[i], total),
        }
        for i in range(zone_count)
    ]

    left_right_diff = left - right
    front_back_diff = front - back
    aggregate_basis = wsem.aggregate(class_list)
    return WeightBalance(
        total_mass_kg=round(total, 3),
        known_mass_kg=round(total, 3),
        mass_basis=aggregate_basis,
        mass_basis_counts=basis_counts,
        known_mass_count=len(placements) - len(missing),
        total_package_count=len(placements),
        cg_x_mm=round(cg_x, 1),
        cg_y_mm=round(cg_y, 1),
        cg_z_mm=round(cg_z, 1),
        offset_x_from_mid_mm=round(cg_x - mid_x, 1),
        offset_y_from_centre_mm=round(cg_y - mid_y, 1),
        offset_x_percent=round((cg_x - mid_x) / mid_x * 100, 2) if mid_x else None,
        offset_y_percent=round((cg_y - mid_y) / mid_y * 100, 2) if mid_y else None,
        zones=zones,
        left_mass_kg=round(left, 3),
        right_mass_kg=round(right, 3),
        front_half_mass_kg=round(front, 3),
        back_half_mass_kg=round(back, 3),
        missing_mass_ids=missing,
        notes=notes,
        container_center_x_mm=round(mid_x, 1),
        container_center_y_mm=round(mid_y, 1),
        container_center_z_mm=round(mid_z, 1),
        left_share=_share(left, total),
        right_share=_share(right, total),
        front_share=_share(front, total),
        back_share=_share(back, total),
        left_right_difference_kg=round(left_right_diff, 3),
        front_back_difference_kg=round(front_back_diff, 3),
        left_right_difference_percent=round(left_right_diff / total * 100, 2) if total else 0.0,
        front_back_difference_percent=round(front_back_diff / total * 100, 2) if total else 0.0,
        cg_method="uniform_box_centroid",
        cg_is_estimated=True,
        zone_method="placement_cg_x",
        mass_basis_detail=basis_counts,
        formal_payload_verified=formal,
        weight_basis_label=wsem.aggregate_label(aggregate_basis),
    )
