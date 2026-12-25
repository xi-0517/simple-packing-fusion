"""Data model for the simple packing module.

``SimplePackage`` is a *view* over ``CargoPackage`` -- it never replaces it and
never rewrites a weight.  The original value, its unit and its provenance travel
with the package so the report can always say where a number came from.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..loading import weight_semantics as wsem
from .rules import EPS, UPPER_LOAD_TOLERANCE_KG


# ---------------------------------------------------------------------------
# package
# ---------------------------------------------------------------------------
@dataclass
class SimplePackage:
    package_id: str
    cargo_name: str
    quantity: float | None
    length_mm: float | None
    width_mm: float | None
    height_mm: float | None
    weight_kg: float | None
    weight_semantics: str
    weight_source: str | None = None
    weight_unit: str = "kg"
    #: ``None`` = the source never said whether this package can be stacked.
    stackable_declared: bool | None = None
    declared_top_load_kg: float | None = None
    #: Source REMARKS and the production P（双层）flag derived from it.
    #: They must survive the browser round-trip or customer layer rules vanish.
    remarks: str | None = None
    p_sales_exact_two_layers: bool = False
    #: 箱单颜色分组（如 rgb:FFFFFF00），供同色同柜偏好与混色例外识别。
    color_group: str | None = None
    can_rotate_90: bool = True
    #: 箱单自己声明的易碎标记。 它必须活到求解器：CargoPackage 有这一列，
    #: 但过去在 SimplePackage 这一层被丢掉了，于是"易碎"只剩报告里的一句话。
    fragile: bool = False
    #: 箱单自己写的堆层约束。 CargoPackage 上三个字段齐全，SimplePackage 一个都
    #: 没有，所以它们在「箱单 → 简易装箱 → 求解器」这条路上三层全断，
    #: 求解器只能看到客户规则里另写的层数。
    max_stack_layers: int | None = None
    min_stack_layers: int | None = None
    exact_stack_layers: int | None = None
    #: 件数口径：``declared`` = 箱单写了；``implied_single_package`` = 件数未知、
    #: 按一行一件规划。 UNKNOWN 不能在中途变成「已知 1 件」。
    package_count_basis: str = "declared"
    #: Pieces inside this physical package (for piece-level reporting only).
    pieces: float | None = None
    source_refs: list[dict] = field(default_factory=list)
    #: Normalisation findings (MISSING_DIMENSION / MISSING_WEIGHT ...).
    issues: list[dict] = field(default_factory=list)

    # -- derived -----------------------------------------------------------
    @property
    def has_geometry(self) -> bool:
        return bool(
            self.length_mm and self.width_mm and self.height_mm
            and min(self.length_mm, self.width_mm, self.height_mm) > 0
        )

    @property
    def footprint_mm2(self) -> float:
        if not self.has_geometry:
            return 0.0
        return float(self.length_mm) * float(self.width_mm)

    @property
    def volume_m3(self) -> float | None:
        if not self.has_geometry:
            return None
        return round(
            float(self.length_mm) * float(self.width_mm) * float(self.height_mm) / 1e9, 6
        )

    @property
    def weight_known(self) -> bool:
        return self.weight_kg is not None and self.weight_kg > 0

    @property
    def stackable_known(self) -> bool:
        """Whether the source actually said whether this may be stacked."""
        return self.stackable_declared is not None

    def to_dict(self) -> dict:
        return {
            "package_id": self.package_id,
            "cargo_name": self.cargo_name,
            "quantity": self.quantity,
            "pieces": self.pieces,
            "length_mm": self.length_mm,
            "width_mm": self.width_mm,
            "height_mm": self.height_mm,
            "weight_kg": self.weight_kg,
            "weight_semantics": self.weight_semantics,
            "weight_semantics_label": wsem.label(self.weight_semantics, short=True),
            "weight_source": self.weight_source,
            "weight_unit": self.weight_unit,
            "stackable_declared": self.stackable_declared,
            "stackable_known": self.stackable_known,
            "declared_top_load_kg": self.declared_top_load_kg,
            "fragile": self.fragile,
            "max_stack_layers": self.max_stack_layers,
            "min_stack_layers": self.min_stack_layers,
            "exact_stack_layers": self.exact_stack_layers,
            "package_count_basis": self.package_count_basis,
            "remarks": self.remarks,
            "p_sales_exact_two_layers": self.p_sales_exact_two_layers,
            "color_group": self.color_group,
            "can_rotate_90": self.can_rotate_90,
            "volume_m3": self.volume_m3,
            "footprint_mm2": self.footprint_mm2,
            "has_geometry": self.has_geometry,
            "weight_known": self.weight_known,
            "issues": list(self.issues),
            "source_refs": list(self.source_refs),
        }


def from_cargo_package(package) -> SimplePackage:
    """Wrap one ``CargoPackage`` without altering any of its numbers."""
    issues: list[dict] = []
    dims = [package.length_mm, package.width_mm, package.height_mm]
    if any(value is None or float(value) <= 0 for value in dims):
        missing = [name for name, value in
                   (("长", package.length_mm), ("宽", package.width_mm), ("高", package.height_mm))
                   if value is None or float(value) <= 0]
        issues.append({
            "code": "MISSING_DIMENSION",
            "message": f"缺少 {'/'.join(missing)}，无法参与精确三维排布",
            "missing_fields": missing,
        })
    mass = wsem.planning_mass(package)
    semantics = wsem.classify(package)
    if mass is None or mass <= 0:
        issues.append({
            "code": "MISSING_WEIGHT",
            "message": "缺少可用重量（或重量单位不明），不参与配重与承压计算",
            "detail": package.weight_note or None,
        })
    elif not wsem.is_verified_gross(semantics):
        issues.append({
            "code": "UNKNOWN_WEIGHT",
            "message": f"重量口径为「{wsem.label(semantics, short=True)}」，不是已确认毛重",
        })
    return SimplePackage(
        package_id=str(package.physical_package_id or package.cargo_id),
        cargo_name=str(package.description or package.cargo_id),
        quantity=package.quantity,
        length_mm=package.length_mm,
        width_mm=package.width_mm,
        height_mm=package.height_mm,
        weight_kg=float(mass) if mass is not None else None,
        weight_semantics=semantics,
        weight_source=package.weight_source,
        weight_unit=str(package.weight_unit or "kg"),
        stackable_declared=(package.stackable if package.stackable_known else None),
        declared_top_load_kg=package.max_top_load_kg,
        fragile=bool(getattr(package, "fragile", False)),
        max_stack_layers=getattr(package, "max_stack_layers", None),
        min_stack_layers=getattr(package, "min_stack_layers", None),
        exact_stack_layers=getattr(package, "exact_stack_layers", None),
        package_count_basis=str(getattr(package, "package_count_basis", "declared")),
        remarks=getattr(package, "remarks", None),
        p_sales_exact_two_layers=bool(getattr(package, "p_sales_exact_two_layers", False)),
        color_group=getattr(package, "color_group", None),
        can_rotate_90=bool(package.can_rotate_90),
        pieces=package.pieces,
        source_refs=list(package.source_refs or []),
        issues=issues,
    )


def from_payload(data: dict, index: int = 0) -> SimplePackage:
    """Rebuild a package from the JSON the browser sends back.

    A round-tripped package is *data*, not a promise: anything missing stays
    missing so the solver can refuse it instead of guessing.
    """
    def _num(value) -> float | None:
        if value in (None, ""):
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def _bool(value) -> bool | None:
        if value is None or value == "":
            return None
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in ("1", "true", "yes", "y", "是", "可", "允许")

    def _int(value) -> int | None:
        number = _num(value)
        return None if number is None else int(round(number))

    package_id = str(data.get("package_id") or data.get("cargo_id") or f"PKG-{index + 1}")
    semantics = str(data.get("weight_semantics") or wsem.UNLABELLED)
    issues = list(data.get("issues") or [])
    package = SimplePackage(
        package_id=package_id,
        cargo_name=str(data.get("cargo_name") or data.get("description") or package_id),
        quantity=_num(data.get("quantity")),
        length_mm=_num(data.get("length_mm")),
        width_mm=_num(data.get("width_mm")),
        height_mm=_num(data.get("height_mm")),
        weight_kg=_num(data.get("weight_kg")),
        weight_semantics=semantics,
        weight_source=data.get("weight_source"),
        weight_unit=str(data.get("weight_unit") or "kg"),
        stackable_declared=_bool(data.get("stackable_declared")),
        declared_top_load_kg=_num(data.get("declared_top_load_kg")),
        fragile=bool(_bool(data.get("fragile"))),
        max_stack_layers=_int(data.get("max_stack_layers")),
        min_stack_layers=_int(data.get("min_stack_layers")),
        exact_stack_layers=_int(data.get("exact_stack_layers")),
        package_count_basis=str(data.get("package_count_basis") or "declared"),
        remarks=(str(data["remarks"]) if data.get("remarks") is not None else None),
        p_sales_exact_two_layers=bool(_bool(data.get("p_sales_exact_two_layers"))),
        color_group=(str(data["color_group"]) if data.get("color_group") else None),
        can_rotate_90=bool(data.get("can_rotate_90", True)),
        pieces=_num(data.get("pieces")),
        source_refs=list(data.get("source_refs") or []),
        issues=issues,
    )
    codes = {item.get("code") for item in issues if isinstance(item, dict)}
    if not package.has_geometry and "MISSING_DIMENSION" not in codes:
        package.issues.append({
            "code": "MISSING_DIMENSION",
            "message": "缺少长/宽/高，无法参与精确三维排布",
        })
    if not package.weight_known and "MISSING_WEIGHT" not in codes:
        package.issues.append({
            "code": "MISSING_WEIGHT",
            "message": "缺少可用重量（或重量单位不明），不参与配重与承压计算",
        })
    return package


# ---------------------------------------------------------------------------
# stack
# ---------------------------------------------------------------------------
@dataclass
class Node:
    """One physical package inside a stack, positioned relative to the stack."""

    package: SimplePackage
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    rotated: bool = False
    layer: int = 0
    children: list["Node"] = field(default_factory=list)

    @property
    def length_mm(self) -> float:
        value = float(self.package.width_mm if self.rotated else self.package.length_mm)
        return value

    @property
    def width_mm(self) -> float:
        value = float(self.package.length_mm if self.rotated else self.package.width_mm)
        return value

    @property
    def height_mm(self) -> float:
        return float(self.package.height_mm)

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()

    @property
    def subtree_weight_kg(self) -> float:
        """Weight of everything this node carries, excluding itself.

        Every descendant is counted once; a package can only have one parent in
        this model, so double counting is structurally impossible -- and the
        test suite asserts it rather than assuming it.
        """
        total = 0.0
        for child in self.children:
            total += (child.package.weight_kg or 0.0) + child.subtree_weight_kg
        return total

    @property
    def total_above_kg(self) -> float:
        return self.subtree_weight_kg

    def to_dict(self) -> dict:
        package = self.package
        return {
            "package_id": package.package_id,
            "cargo_name": package.cargo_name,
            "layer": self.layer,
            "x_in_stack_mm": round(self.x, 3),
            "y_in_stack_mm": round(self.y, 3),
            "z_mm": round(self.z, 3),
            "length_mm": round(self.length_mm, 3),
            "width_mm": round(self.width_mm, 3),
            "height_mm": round(self.height_mm, 3),
            "rotated": self.rotated,
            "weight_kg": package.weight_kg,
            "weight_semantics": package.weight_semantics,
            "supports": [child.package.package_id for child in self.children],
            "upper_total_weight_kg": round(self.subtree_weight_kg, 3),
            "weight_difference_kg": (
                round(self.subtree_weight_kg - (package.weight_kg or 0.0), 3)
                if package.weight_known else None
            ),
            "weight_limit_kg": (
                round((package.weight_kg or 0.0) + UPPER_LOAD_TOLERANCE_KG, 3)
                if package.weight_known else None
            ),
        }


@dataclass
class Stack:
    stack_id: str
    root: Node
    footprint_l_mm: float
    footprint_w_mm: float
    height_mm: float
    total_weight_kg: float | None
    support_evidence: str
    warnings: list[str] = field(default_factory=list)
    #: Filled in by the packing step.
    container_index: int | None = None
    x: float = 0.0
    y: float = 0.0
    rotated: bool = False

    @property
    def rotatable(self) -> bool:
        return all(node.package.can_rotate_90 for node in self.root.walk())

    @property
    def package_ids(self) -> list[str]:
        return [node.package.package_id for node in self.root.walk()]

    @property
    def package_count(self) -> int:
        return sum(1 for _ in self.root.walk())

    @property
    def footprint_area_mm2(self) -> float:
        return self.footprint_l_mm * self.footprint_w_mm

    @property
    def placed_l_mm(self) -> float:
        return self.footprint_w_mm if self.rotated else self.footprint_l_mm

    @property
    def placed_w_mm(self) -> float:
        return self.footprint_l_mm if self.rotated else self.footprint_w_mm

    @property
    def upper_total_weight_kg(self) -> float:
        return round(self.root.subtree_weight_kg, 3)

    @property
    def weight_difference_kg(self) -> float | None:
        if not self.root.package.weight_known:
            return None
        return round(self.root.subtree_weight_kg - (self.root.package.weight_kg or 0.0), 3)

    @property
    def min_weight_margin_kg(self) -> float | None:
        """Smallest remaining margin against the 25 kg rule, over the whole stack.

        Computed from every node, not only the base: a middle package carries
        only what is above *it*, and that is the comparison the rule states.
        """
        margins: list[float] = []
        for node in self.root.walk():
            if not node.package.weight_known:
                continue
            margins.append(
                (node.package.weight_kg or 0.0) + UPPER_LOAD_TOLERANCE_KG
                - node.subtree_weight_kg
            )
        return round(min(margins), 3) if margins else None

    def to_dict(self) -> dict:
        base = self.root.package
        return {
            "stack_id": self.stack_id,
            "container_index": self.container_index,
            "base_package_id": base.package_id,
            "upper_package_ids": [n.package.package_id for n in self.root.walk()][1:],
            "package_ids": self.package_ids,
            "package_count": self.package_count,
            "layer_count": max(n.layer for n in self.root.walk()) + 1,
            "lower_weight_kg": base.weight_kg,
            "upper_total_weight_kg": self.upper_total_weight_kg,
            "weight_difference_kg": self.weight_difference_kg,
            "weight_limit_kg": (
                round((base.weight_kg or 0.0) + UPPER_LOAD_TOLERANCE_KG, 3)
                if base.weight_known else None
            ),
            "weight_margin_kg": self.min_weight_margin_kg,
            "support_ratio": 1.0 if self.package_count > 1 else None,
            "support_evidence": self.support_evidence,
            "stack_height_mm": round(self.height_mm, 3),
            # Two footprints are reported on purpose.  ``stack_footprint_mm`` is
            # the rectangle actually occupied on the floor (x-aligned, so it is
            # the one to compare against other stacks); ``stack_footprint_local_mm``
            # is the rectangle the stack was built in, which the upper layers use.
            "stack_footprint_mm": [round(self.placed_l_mm, 3), round(self.placed_w_mm, 3)],
            "stack_footprint_local_mm": [round(self.footprint_l_mm, 3),
                                         round(self.footprint_w_mm, 3)],
            "placement": {
                "x": round(self.x, 3),
                "y": round(self.y, 3),
                "z": 0.0,
                "rotated": self.rotated,
            },
            "total_weight_kg": self.total_weight_kg,
            "warnings": list(self.warnings),
            "nodes": [node.to_dict() for node in self.root.walk()],
        }


def stack_bounds(root: Node) -> tuple[float, float, float]:
    """Outer bounding box of a stack: (length, width, height)."""
    length = width = height = 0.0
    for node in root.walk():
        length = max(length, node.x + node.length_mm)
        width = max(width, node.y + node.width_mm)
        height = max(height, node.z + node.height_mm)
    return length, width, height


def stack_weight(root: Node) -> float | None:
    total = 0.0
    for node in root.walk():
        if node.package.weight_kg is None:
            return None
        total += node.package.weight_kg
    return round(total, 3)


__all__ = [
    "SimplePackage", "Node", "Stack", "from_cargo_package", "from_payload",
    "stack_bounds", "stack_weight", "EPS",
]
