"""Editable container profiles.

Container dimensions are data, not constants scattered through the solver.
Each profile records the internal dimensions, the door opening, the maximum
payload and floor-load limits, plus a provenance tag that says whether the
numbers are confirmed or a default estimate. Users can override any value per
request (the override is carried in the plan, not written back over a
confirmed profile).

Units: millimetres for geometry, kilograms for mass.

Balance limits are optional and deliberately ``None`` by default: without an
approved operating threshold the system reports the numeric CG offsets and does
not claim that the load is balanced or road-legal.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class ContainerProfile:
    code: str
    name: str
    #: Internal usable length (mm), front wall to door frame.
    internal_length_mm: int
    #: Internal width (mm).
    internal_width_mm: int
    #: Internal height (mm), measured at the highest point.
    internal_height_mm: int
    #: Door clear opening (mm).
    door_width_mm: int
    door_height_mm: int
    #: Maximum payload / permitted cargo mass (kg).
    max_payload_kg: float
    #: Floor load limit (kg per m^2), None when not specified.
    floor_load_kg_per_m2: float | None = None
    #: Lower corner/edge height if the roof drops at the sides (mm), else None.
    #:
    #: This is NOT the usable internal height.  A container's roof is arched:
    #: the centre reaches ``internal_height_mm`` while the roof meets the side
    #: walls lower down.  ``corner_height_mm`` describes that side drop, it does
    #: not describe a ceiling, and it must never be substituted for
    #: ``internal_height_mm`` or applied as one uniform hard height limit across
    #: the whole floor — a pallet in the middle of the box may legitimately
    #: reach the full internal height.  It is only ever used to *warn* about
    #: cargo standing against a side wall whose top approaches the roof edge.
    corner_height_mm: int | None = None
    #: True when ``corner_height_mm`` is a rounded/approximate figure rather than
    #: a surveyed one.  Approximate values may only produce advisory findings.
    corner_height_is_approximate: bool = False
    #: Where ``corner_height_mm`` came from, so an approximate figure is never
    #: mistaken for a measurement.
    corner_height_source: str | None = None
    #: Optional approved balance thresholds.  None means "not configured":
    #: report the offset, do not label it safe/unsafe.
    max_cg_offset_x_mm: float | None = None
    max_cg_offset_y_mm: float | None = None
    max_cg_height_mm: float | None = None
    #: "confirmed", "user_override" or "default_estimate".
    provenance: str = "default_estimate"
    source: str | None = None
    #: dry | open_top | reefer | flat_rack.  Used by the strategy layer only
    #: for reporting; geometry still comes from the dimensions above.
    container_type: str = "dry"
    top_opening: bool = False
    #: Which revision of the built-in specification produced these numbers.
    #: Recorded inside every plan snapshot so a scenario can always be traced to
    #: the geometry it was solved with, even after the presets are revised.
    spec_version: str = "v2.3-p01"

    def to_dict(self) -> dict:
        return asdict(self)

    def corner_height_geometry(self) -> dict:
        """Describe how the corner height is allowed to influence the solver.

        Returned instead of a bare number so a caller cannot silently treat the
        roof drop as a height limit.  ``is_uniform_height_limit`` is always
        ``False``: the corner height is a conditional, side-wall-only clearance,
        never a ceiling for the whole floor.
        """
        participates = self.corner_height_mm is not None
        return {
            "corner_height_mm": self.corner_height_mm,
            "is_approximate": self.corner_height_is_approximate,
            "source": self.corner_height_source,
            # A figure we have cannot be checked geometrically -> it must be
            # reported as not participating rather than guessed.
            "participates_in_collision_check": participates,
            "applies_to": "side_wall_roof_drop" if participates else "none",
            "is_uniform_height_limit": False,
            "internal_height_mm": self.internal_height_mm,
            "note": (
                "边角高度是箱顶向两侧下压的高度，仅用于靠侧壁货物的顶部净高提醒；"
                "不覆盖内部高度，不作为全箱统一限高"
                if participates else
                "未录入边角高度，该几何特征未参与碰撞校验"
            ),
        }


# Default profiles. These are common industry figures, always tagged as a
# default estimate until the shipping line's specification confirms them.
#
# The three presets 40HC / 40GP / 20GP carry the dimensions the business
# re-confirmed on 2026-11-09 and are reproduced exactly, not rounded for tidiness:
#
#   40GP  11800 x 2350 x 2350   door height 2250   corner/roof-edge ~2250
#   40HC  11800 x 2350 x 2650   door height 2550   corner/roof-edge ~2500
#   20GP   5850 x 2350 x 2350   door height 2250   corner/roof-edge ~2250
#
# 20GP moved from 5898x2352x2393 to 5850x2350x2350 on that date: the business
# stated 5850 outright as the figure to plan against, and a preset that is 48 mm
# longer than the box the operator writes on the order is a preset that promises
# a row that may not exist.  Door heights are now carried explicitly (2250 and
# 2550) instead of the earlier 2280/2585, because the door is what limits a tall
# package at the moment of loading, and a 2280 door on a 2250 opening is an
# overstatement of 30 mm.
#
# Consequence to keep in mind: historical 3x20GP acceptance numbers were derived
# when this preset carried 5898 mm.  See tests/test_v21_gate2_n_layer.py for what
# the shorter box does to that shipment.
#
# The corner figures are approximate by nature (the roof is arched, so the drop
# depends on where you measure).  They are stored separately from the internal
# height and never shorten it: see ``ContainerProfile.corner_height_mm``.
# ``max_payload_kg`` is NOT derived from the dimensions — it is a separate
# rating and is left at the value that was already in use for each box.
_PROFILES: dict[str, ContainerProfile] = {
    "40GP": ContainerProfile(
        code="40GP",
        name="40 英尺通用干货箱",
        internal_length_mm=11800,
        internal_width_mm=2350,
        internal_height_mm=2350,
        door_width_mm=2340,
        door_height_mm=2250,
        max_payload_kg=26700,
        floor_load_kg_per_m2=None,
        corner_height_mm=2250,
        corner_height_is_approximate=True,
        corner_height_source="箱顶弧顶收边高度估算（V2.2 P0.2 预设），实测值需以箱体铭牌/实测为准",
        provenance="user_override",
        source="V2.3 业务确认（2026-11-09）：11800×2350×2350，门口高 2250；载重沿用既有 26,700 kg",
    ),
    "20GP": ContainerProfile(
        code="20GP",
        name="20 英尺通用干货箱",
        # Business-confirmed 2026-11-09 as 5850x2350x2350 with a 2250 door.  The
        # earlier revision of this preset carried 5898x2352x2393 (a measured
        # internal box); the operator plans against the number the business
        # writes on the order, so the preset follows the order, not the survey.
        internal_length_mm=5850,
        internal_width_mm=2350,
        internal_height_mm=2350,
        door_width_mm=2340,
        door_height_mm=2250,
        max_payload_kg=28200,
        corner_height_mm=2250,
        corner_height_is_approximate=True,
        corner_height_source="箱顶弧顶收边高度估算（V2.2 P0.2 预设），实测值需以箱体铭牌/实测为准",
        provenance="user_override",
        source="V2.3 业务确认（2026-11-09）：5850×2350×2350，门口高 2250；载重沿用既有 28,200 kg",
    ),
    "40HQ": ContainerProfile(
        code="40HQ",
        name="40 英尺高箱",
        internal_length_mm=12032,
        internal_width_mm=2352,
        internal_height_mm=2698,
        door_width_mm=2340,
        door_height_mm=2585,
        max_payload_kg=26500,
        provenance="default_estimate",
        source="common industry figures; confirm against the shipping line spec",
    ),
    "40HC": ContainerProfile(
        code="40HC",
        name="40 英尺高柜（HC）",
        internal_length_mm=11800,
        internal_width_mm=2350,
        internal_height_mm=2650,
        door_width_mm=2340,
        door_height_mm=2550,
        max_payload_kg=28600,
        corner_height_mm=2500,
        corner_height_is_approximate=True,
        corner_height_source="箱顶弧顶收边高度估算（V2.2 P0.2 预设），实测值需以箱体铭牌/实测为准",
        provenance="user_override",
        source="V2.3 业务确认（2026-11-09）：11800×2350×2650，门口高 2550；载重沿用 28,600 kg",
    ),
    "45HQ": ContainerProfile(
        code="45HQ",
        name="45 英尺高箱",
        internal_length_mm=13556,
        internal_width_mm=2352,
        internal_height_mm=2698,
        door_width_mm=2340,
        door_height_mm=2585,
        max_payload_kg=27600,
        provenance="default_estimate",
        source="common industry figures; confirm against the shipping line spec",
    ),
    "20OT": ContainerProfile(
        code="20OT", name="20 英尺开顶箱",
        internal_length_mm=5898, internal_width_mm=2352, internal_height_mm=2340,
        door_width_mm=2340, door_height_mm=2280, max_payload_kg=28000,
        container_type="open_top", top_opening=True,
        provenance="default_estimate",
        source="common open-top figures; confirm door/roof opening with the line",
    ),
    "40OT": ContainerProfile(
        code="40OT", name="40 英尺开顶箱",
        internal_length_mm=12032, internal_width_mm=2352, internal_height_mm=2340,
        door_width_mm=2340, door_height_mm=2280, max_payload_kg=26500,
        container_type="open_top", top_opening=True,
        provenance="default_estimate",
        source="common open-top figures; confirm door/roof opening with the line",
    ),
    "40RF": ContainerProfile(
        code="40RF", name="40 英尺冷藏箱",
        internal_length_mm=11590, internal_width_mm=2290, internal_height_mm=2550,
        door_width_mm=2290, door_height_mm=2500, max_payload_kg=26000,
        container_type="reefer",
        provenance="default_estimate",
        source="common reefer figures; confirm ventilation/unit reserve with the line",
    ),
    "40FR": ContainerProfile(
        code="40FR", name="40 英尺框架箱",
        internal_length_mm=12032, internal_width_mm=2352, internal_height_mm=2393,
        door_width_mm=2352, door_height_mm=2393, max_payload_kg=30000,
        container_type="flat_rack", top_opening=True,
        provenance="default_estimate",
        source="common flat-rack platform figures; no enclosed side walls assumed",
    ),
}


def list_profiles() -> list[ContainerProfile]:
    return list(_PROFILES.values())


def get_profile(code: str) -> ContainerProfile:
    key = (code or "").strip().upper()
    if key not in _PROFILES:
        raise KeyError(f"unknown container profile: {code!r}")
    return _PROFILES[key]


_INT_FIELDS = {
    "internal_length_mm", "internal_width_mm", "internal_height_mm",
    "door_width_mm", "door_height_mm", "corner_height_mm",
}
_FLOAT_FIELDS = {
    "max_payload_kg", "floor_load_kg_per_m2", "max_cg_offset_x_mm",
    "max_cg_offset_y_mm", "max_cg_height_mm",
}
_BOOL_FIELDS = {"corner_height_is_approximate"}
#: Descriptive strings a slot may re-declare.  A closed set, because a typo here
#: would silently disable every code path that branches on the box kind.
_STR_FIELDS = {"container_type"}
_CONTAINER_TYPES = {"dry", "open_top", "reefer", "flat_rack"}
_IMMUTABLE_FIELDS = {"code", "name", "provenance", "source", "spec_version",
                     "corner_height_source"}


def apply_overrides(profile: ContainerProfile, overrides: dict | None) -> ContainerProfile:
    """Return a copy of the profile with per-request overrides applied.

    Values are coerced to the field's numeric type and validated for sane
    positivity.  Unknown or immutable keys are ignored rather than silently
    written into the canonical profile — the built-in preset is never mutated,
    which is what keeps a historical scenario reproducible after the presets are
    revised.

    Overriding ``corner_height_mm`` never touches ``internal_height_mm``: the two
    describe different geometry and are validated independently.
    """
    if not overrides:
        return profile
    data = asdict(profile)
    for key, value in overrides.items():
        if key in _IMMUTABLE_FIELDS or key not in data or value is None or value == "":
            continue
        if key in _STR_FIELDS:
            # Checked before the coercion block on purpose: a bad box kind must
            # fail loudly, whereas a bad number is dropped by the caller's choice.
            text = str(value).strip().lower()
            if text not in _CONTAINER_TYPES:
                raise ValueError(
                    f"container_type must be one of {sorted(_CONTAINER_TYPES)}")
            data[key] = text
            continue
        try:
            if key in _INT_FIELDS:
                data[key] = int(round(float(value)))
            elif key in _FLOAT_FIELDS:
                data[key] = float(value)
            elif key in _BOOL_FIELDS:
                data[key] = _as_bool(value)
            else:
                continue
        except (TypeError, ValueError):
            continue
        if key in ("internal_length_mm", "internal_width_mm", "internal_height_mm",
                   "door_width_mm", "door_height_mm") and data[key] <= 0:
            raise ValueError(f"{key} must be positive")
        if key in ("max_payload_kg", "floor_load_kg_per_m2") and data[key] is not None and data[key] <= 0:
            raise ValueError(f"{key} must be positive")
        if key == "corner_height_mm" and data[key] is not None:
            if data[key] <= 0:
                raise ValueError("corner_height_mm must be positive")
            # A roof-edge height above the internal height would describe a box
            # taller at the wall than at the centre, which does not exist.  It is
            # refused rather than clamped, because clamping would silently turn a
            # typo into a plausible-looking limit.
            if data[key] > data["internal_height_mm"]:
                raise ValueError(
                    "corner_height_mm cannot exceed internal_height_mm"
                )
            # An edited corner height is no longer the preset's figure, so the
            # preset's provenance note no longer describes it.  Unless the caller
            # claimed otherwise, treat the new value as an estimate: we have no
            # measurement for a number somebody just typed.
            data["corner_height_source"] = "用户自定义边角高度"
            if "corner_height_is_approximate" not in overrides:
                data["corner_height_is_approximate"] = True
    data["provenance"] = "user_override"
    return ContainerProfile(**data)


def _as_bool(value) -> bool:
    """Read a boolean the way a form/query string would spell it."""
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on", "是"):
        return True
    if text in ("0", "false", "no", "off", "否"):
        return False
    raise ValueError(f"not a boolean: {value!r}")
