"""Gate 2B-2: six-orientation enumeration for candidate-space matching.

This module is *additive and stateless*.  It never creates, moves or rotates a
placement, never calls a solver, and never validates bearing.  It only answers:
given a cargo's real L/W/H and its declared handling attributes, which spatial
orientations are allowed, and what world-axis footprint each one occupies.

Geometric honesty
-----------------
Six orientations are the six permutations of the three physical edge lengths
onto world x/y/z.  Flipping a carton "upside down" does NOT create a new
occupied box (the same three lengths still occupy the same volume), so a
"no-invert" declaration cannot be distinguished from its upright twin by
geometry alone.  Therefore fragile / no-side-lay / no-invert / top-load-only
attributes are enforced as "keep the ORIGINAL height axis vertical", i.e.
upright-only.  Which physical face can actually carry load is a bearing
question and stays with the per-system validators (Gate 1B / validator.py).

The legacy boolean ``Placement.rotated`` keeps its exact meaning (0/90 degree
horizontal turn).  This module writes only new, additive fields.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Mapping

MODULE_VERSION = "2B-2.0"

# code positions are world axes x,y,z; letters are ORIGINAL length/width/height
# "LWH" -> world x carries original Length, y carries Width, z carries Height.
_ALL_CODES: tuple[str, ...] = (
    "LWH", "WLH",   # height vertical (upright)
    "LHW", "HLW",   # width vertical
    "WHL", "HWL",   # length vertical
)

_AXIS_LETTER = {"L": "length", "W": "width", "H": "height"}
_LETTER_FIELD = {"L": "length_mm", "W": "width_mm", "H": "height_mm"}
_WORLD_AXES = ("x", "y", "z")


@dataclass(frozen=True)
class Orientation:
    """One allowed spatial orientation with explicit axis provenance."""

    orientation_code: str
    axis_map: dict[str, str]          # world axis -> original axis, e.g. {"x": "length"}
    length_mm: float                  # world-x footprint length
    width_mm: float                   # world-y footprint width
    height_mm: float                  # world-z footprint height
    top_axis: str                     # original axis facing world +z
    upright: bool                     # original height is vertical
    dimension_key: tuple[float, float, float] = ()

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["dimension_key"] = list(self.dimension_key)
        return payload


@dataclass(frozen=True)
class OrientationPolicy:
    """Resolved, auditable decision on which orientations a cargo may try."""

    policy: str                        # six_attempts | upright_only | allowed_axes | no_rotation
    allowed_codes: tuple[str, ...]
    orientation_source: tuple[str, ...]
    turn_policy_basis: tuple[str, ...]
    upright_enforced: bool

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["allowed_codes"] = list(self.allowed_codes)
        payload["orientation_source"] = list(self.orientation_source)
        payload["turn_policy_basis"] = list(self.turn_policy_basis)
        return payload


def _get(cargo: Any, name: str, default: Any = None) -> Any:
    if isinstance(cargo, Mapping):
        return cargo.get(name, default)
    return getattr(cargo, name, default)


def _positive(value: Any) -> bool:
    try:
        return value is not None and float(value) > 0
    except (TypeError, ValueError):
        return False


def _edge(cargo: Any, name: str) -> float | None:
    value = _get(cargo, name)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def dimension_key(length_mm: float, width_mm: float, height_mm: float) -> tuple[float, float, float]:
    """Stable 0.001 mm key used to deduplicate geometrically identical boxes."""
    return (round(length_mm, 3), round(width_mm, 3), round(height_mm, 3))


def resolve_orientation_policy(cargo: Any) -> OrientationPolicy:
    """Resolve the effective orientation policy from *declared* cargo attributes.

    Constraints only ever narrow the allowed set; absence of evidence never
    grants side-lay.  Every narrowing records its source and basis so the
    decision is auditable rather than a silent default.
    """

    sources: list[str] = []
    basis: list[str] = []
    upright = False

    explicit_policy = str(_get(cargo, "orientation_policy", "") or "").strip().lower()
    explicit_codes = _get(cargo, "allowed_orientation_codes", None)
    if explicit_codes:
        codes = {str(c).strip().upper() for c in explicit_codes if str(c).strip()}
        codes = {c for c in codes if c in _ALL_CODES}
        if codes:
            sources.append("explicit_allowed_orientation_codes")
            basis.append("调用方显式给出 allowed_orientation_codes，只允许列出的朝向")
            return OrientationPolicy(
                policy="allowed_axes",
                allowed_codes=tuple(c for c in _ALL_CODES if c in codes),
                orientation_source=tuple(sources),
                turn_policy_basis=tuple(basis),
                upright_enforced=all(c.endswith("H") for c in codes),
            )

    if explicit_policy in ("upright_only", "upright", "no_side_lay", "no_invert"):
        upright = True
        sources.append("explicit_orientation_policy")
        basis.append(f"显式 orientation_policy={explicit_policy}，锁定原始高度轴垂直")

    if _get(cargo, "fragile", False) is True or _get(cargo, "no_side_lay", False) is True \
            or _get(cargo, "no_invert", False) is True:
        upright = True
        sources.append("cargo_handling_attribute")
        basis.append("易碎/禁止侧放/禁止倒置声明：几何只能保证原始高度轴垂直；"
                     "顶底翻转不产生新占位盒，物理承压面由验证器判定")

    if _positive(_get(cargo, "declared_top_load_kg", None)):
        upright = True
        sources.append("declared_top_load_face_specific")
        basis.append("原始包装顶部承压数据只适用于原始顶面，旋转后不可套用；"
                     "因此锁定原始高度轴垂直，承压数值仍须验证器复核")

    if _get(cargo, "can_rotate_90", True) is False:
        sources.append("cargo_no_rotation")
        basis.append("can_rotate_90=false：连水平 90 度旋转都不允许，仅保留原始 LWH")
        return OrientationPolicy(
            policy="no_rotation",
            allowed_codes=("LWH",),
            orientation_source=tuple(sources),
            turn_policy_basis=tuple(basis),
            upright_enforced=True,
        )

    if upright:
        return OrientationPolicy(
            policy="upright_only",
            allowed_codes=tuple(c for c in _ALL_CODES if c.endswith("H")),
            orientation_source=tuple(sources),
            turn_policy_basis=tuple(basis),
            upright_enforced=True,
        )

    sources.append("default_six_attempts")
    basis.append("普通货物无相反声明：允许六种空间朝向（相同边长自动去重）")
    return OrientationPolicy(
        policy="six_attempts",
        allowed_codes=_ALL_CODES,
        orientation_source=tuple(sources),
        turn_policy_basis=tuple(basis),
        upright_enforced=False,
    )


def enumerate_orientations(cargo: Any, policy: OrientationPolicy | None = None) -> list[Orientation]:
    """Enumerate allowed, deduplicated orientations ordered deterministically."""

    length = _edge(cargo, "length_mm")
    width = _edge(cargo, "width_mm")
    height = _edge(cargo, "height_mm")
    if length is None or width is None or height is None:
        return []

    policy = policy or resolve_orientation_policy(cargo)
    allowed = [c for c in _ALL_CODES if c in set(policy.allowed_codes)]

    result: list[Orientation] = []
    seen_keys: set[tuple[float, float, float]] = set()
    source = {"L": length, "W": width, "H": height}
    for code in allowed:
        dims = tuple(source[letter] for letter in code)
        key = dimension_key(*dims)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        result.append(Orientation(
            orientation_code=code,
            axis_map={axis: _AXIS_LETTER[letter] for axis, letter in zip(_WORLD_AXES, code)},
            length_mm=dims[0], width_mm=dims[1], height_mm=dims[2],
            top_axis=_AXIS_LETTER[code[2]],
            upright=code.endswith("H"),
            dimension_key=key,
        ))
    return result


def orientation_report(cargo: Any) -> dict[str, Any]:
    """Convenience: policy + concrete orientations + additive fields, no side effects."""
    policy = resolve_orientation_policy(cargo)
    orientations = enumerate_orientations(cargo, policy)
    cargo_id = str(_get(cargo, "package_id", None) or _get(cargo, "cargo_id", "UNKNOWN"))
    return {
        "cargo_id": cargo_id,
        "module_version": MODULE_VERSION,
        "original_dimensions_mm": {
            "length_mm": _edge(cargo, "length_mm"),
            "width_mm": _edge(cargo, "width_mm"),
            "height_mm": _edge(cargo, "height_mm"),
        },
        "orientation_policy": policy.to_dict(),
        "allowed_orientation_codes": [o.orientation_code for o in orientations],
        "allowed_orientations": [o.to_dict() for o in orientations],
        "deduplicated_count": len(orientations),
        "geometry_only": True,
        "placement_created": False,
    }
