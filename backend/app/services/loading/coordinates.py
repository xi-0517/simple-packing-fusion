"""The one place that says which way the container is pointing.

Every module that talks about "near the door" or "deep inside" must read the
direction from here instead of guessing from a coordinate.  The convention is
the one the solvers already use (``one_side.py``, ``weight.py``,
``analysis_diagrams.py``, ``diagrams.py``)::

    x : 0 at the container front (箱头) --> +x toward the doors (箱门)
    y : left wall --> right wall
    z : floor --> up

So a package is *near the door* when ``x + length`` approaches
``internal_length_mm``, and *deep inside* when ``x`` approaches 0.  The
opposite reading (``x < 900 == door side``) existed only in
``space_analysis.py`` and was corrected in Phase D; it is not repeated here.

Nothing in this module moves cargo.  It only turns coordinates into the three
facts a preference report needs: how far a piece is from the door, how far it
is from the front, and which zone band it falls in.  Zone membership is a
*reporting* convenience with an explicit band, never a silent threshold: the
band used is always written into the result next to the number.
"""

from __future__ import annotations

#: Default band width for "which zone is this piece in", in millimetres.
#: It is a report label only; the measured distance is always emitted too, so a
#: reader can re-judge with a different band.
DEFAULT_ZONE_BAND_MM = 900.0

DOOR_ZONE = "DOOR_ZONE"
INNER_ZONE = "INNER_ZONE"
#: A piece that is in neither band.  Deliberately not folded into either: a
#: middle-of-the-box carton is not "almost at the door".
MIDDLE_ZONE = "MIDDLE_ZONE"
UNKNOWN_ZONE = "UNKNOWN_ZONE"

AXIS_SOURCE = (
    "统一约定：x=0 为箱头，+x 指向箱门；y 为左右；z 为上下。"
    "依据 one_side.py:3、diagrams.py（俯视图「箱头在左，箱门在右」）、"
    "analysis_diagrams.py:124「箱门 / DOORS · x=L」。"
)


def door_distance_mm(internal_length_mm: float | None, x: float | None,
                     length_mm: float | None) -> float | None:
    """Distance from a piece's door-facing face to the door plane.

    0 means the piece touches the door; larger means deeper inside.  Returns
    ``None`` when the geometry is not known -- a missing dimension must never
    read as "already at the door".
    """
    if internal_length_mm is None or x is None or length_mm is None:
        return None
    value = float(internal_length_mm) - (float(x) + float(length_mm))
    # Floating point noise around a flush fit is not a negative distance.
    return round(max(0.0, value), 3)


def inner_distance_mm(x: float | None) -> float | None:
    """Distance from a piece's front-facing face to the container front."""
    if x is None:
        return None
    return round(max(0.0, float(x)), 3)


def zone_of(*, internal_length_mm: float | None, x: float | None,
            length_mm: float | None,
            band_mm: float = DEFAULT_ZONE_BAND_MM) -> str:
    """Which band the piece falls in, using the corrected direction."""
    door = door_distance_mm(internal_length_mm, x, length_mm)
    inner = inner_distance_mm(x)
    if door is None or inner is None:
        return UNKNOWN_ZONE
    band = float(band_mm or 0.0)
    # A container shorter than two bands would make both tests true; the door
    # test wins because that is the end operators care about, and the band is
    # reported so the ambiguity is visible rather than hidden.
    if door <= band:
        return DOOR_ZONE
    if inner <= band:
        return INNER_ZONE
    return MIDDLE_ZONE


def normalised_progress(*, internal_length_mm: float | None, x: float | None,
                        length_mm: float | None) -> float | None:
    """Position along the box as 0.0 (front) .. 1.0 (door).

    Used as the soft score a layout is ranked by: a door-preferring piece scores
    higher the closer its door face is to the door, and an inner-preferring one
    scores higher the closer it sits to the front.  Dividing by the container
    length keeps two container types comparable in one report line.
    """
    if not internal_length_mm or x is None or length_mm is None:
        return None
    length = float(internal_length_mm)
    if length <= 0:
        return None
    return round(min(1.0, max(0.0, (float(x) + float(length_mm)) / length)), 6)


def describe_axis() -> dict:
    """Machine-readable statement of the convention, for plan metadata."""
    return {
        "x": "0=箱头(front) -> internal_length_mm=箱门(door)",
        "y": "0=左壁 -> internal_width_mm=右壁",
        "z": "0=箱底 -> internal_height_mm=箱顶",
        "door_zone": "x+length 接近 internal_length_mm（箱门一侧）",
        "inner_zone": "x 接近 0（箱头一侧的柜内深处）",
        "source": AXIS_SOURCE,
    }
