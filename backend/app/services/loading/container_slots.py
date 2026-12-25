"""Per-slot container dimensions.

A multi-container plan is not "three 20GP".  It is three slots, and a slot can
carry its own dimensions: the first box may be a 40HC while the second is a 20GP
used with the customer's usable length, and the third something the operator
typed in by hand.  Allocation, solving, utilisation, the 3D views, the surplus
report and every export must therefore read the *slot*, never the global preset a
code happens to point at.

This module owns that resolution and nothing else:

* ``SlotSpec`` is the wire/UI shape (what a caller sends);
* ``resolve_slots`` turns specs into the ``ContainerProfile`` objects the solver
  already understands, by applying each slot's overrides to its base preset;
* a bare list of codes still works, so every existing caller keeps behaving
  exactly as before.

The base preset is never mutated: ``apply_overrides`` returns a copy, which is
what keeps a historical scenario reproducible after the presets are revised.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .container_specs import ContainerProfile, apply_overrides, get_profile

#: The dimension fields a slot is allowed to carry.  Deliberately limited to what
#: describes the box itself: letting a slot rewrite ``provenance`` or ``name``
#: would sever the link back to the preset it came from.
DIMENSION_KEYS: tuple[str, ...] = (
    "internal_length_mm",
    "internal_width_mm",
    "internal_height_mm",
    "corner_height_mm",
    "corner_height_is_approximate",
    "door_width_mm",
    "door_height_mm",
    "max_payload_kg",
    "floor_load_kg_per_m2",
    "container_type",
)

#: Where a slot's dimensions came from.  Reported verbatim so the UI can say
#: "this one is a template" without inferring it from the numbers.
SOURCE_PRESET = "preset"
SOURCE_TEMPLATE = "template"
SOURCE_CUSTOM = "custom"


@dataclass
class SlotSpec:
    """One container slot: a base box plus whatever the operator changed."""

    slot_index: int
    code: str
    #: Only the keys the user actually edited.  An empty dict means "the preset".
    overrides: dict = field(default_factory=dict)
    #: preset | template | custom — provenance for the UI, not for the solver.
    source: str = SOURCE_PRESET
    template_id: str | None = None
    template_name: str | None = None

    @property
    def label(self) -> str:
        return f"C{self.slot_index + 1}"

    def to_dict(self) -> dict:
        return {
            "slot_index": self.slot_index,
            "label": self.label,
            "code": self.code,
            "overrides": dict(self.overrides),
            "source": self.source,
            "template_id": self.template_id,
            "template_name": self.template_name,
        }


def _clean_overrides(raw: dict | None) -> dict:
    """Keep only dimension keys with a usable value.

    Anything else is dropped rather than raising: a slot payload arrives from a
    browser form, and an unknown key is far more likely to be a stale client than
    an attack worth failing the whole import over.  Values that are present but
    wrong are still rejected later by ``apply_overrides``.
    """
    if not isinstance(raw, dict):
        return {}
    out: dict = {}
    for key in DIMENSION_KEYS:
        if key not in raw:
            continue
        value = raw[key]
        if value is None or value == "":
            continue
        out[key] = value
    return out


def normalise_slots(raw_slots, container_codes: list[str] | None = None) -> list[SlotSpec]:
    """Accept whatever the caller sent and return a uniform slot list.

    Supported shapes, in order of preference:

    * ``[{"code": "40HC", "overrides": {...}}, ...]`` — the real thing;
    * ``[{"container_code": "20GP", ...}, ...]`` — the import endpoint's spelling;
    * ``["20GP", "20GP"]`` — a plain code list, kept for every older caller.

    A dict without ``code`` falls back to the matching entry in
    ``container_codes`` rather than guessing a box.
    """
    codes = [str(c).strip() for c in (container_codes or []) if str(c or "").strip()]
    specs: list[SlotSpec] = []
    for index, item in enumerate(raw_slots or []):
        fallback = codes[index] if index < len(codes) else (codes[-1] if codes else "40GP")
        if isinstance(item, str):
            specs.append(SlotSpec(slot_index=index, code=item.strip() or fallback))
            continue
        if not isinstance(item, dict):
            specs.append(SlotSpec(slot_index=index, code=fallback))
            continue
        code = str(item.get("code") or item.get("container_code") or fallback).strip()
        # A slot may spell its dimensions at the top level or nest them under
        # "overrides"; both mean the same thing to the solver.
        nested = item.get("overrides") if isinstance(item.get("overrides"), dict) else {}
        merged = {**_flat_dimensions(item), **nested}
        source = str(item.get("source") or (SOURCE_CUSTOM if merged else SOURCE_PRESET))
        specs.append(SlotSpec(
            slot_index=index,
            code=code or fallback,
            overrides=_clean_overrides(merged),
            source=source,
            template_id=item.get("template_id"),
            template_name=item.get("template_name"),
        ))
    if not specs and codes:
        specs = [SlotSpec(slot_index=i, code=code) for i, code in enumerate(codes)]
    return specs


def _flat_dimensions(item: dict) -> dict:
    return {key: item[key] for key in DIMENSION_KEYS if key in item}


def resolve_slot(spec: SlotSpec) -> ContainerProfile:
    """Resolve one slot to the profile the solver will actually use."""
    base = get_profile(spec.code)
    if not spec.overrides:
        return base
    return apply_overrides(base, spec.overrides)


def resolve_slots(raw_slots=None, container_codes: list[str] | None = None
                  ) -> tuple[list[SlotSpec], list[ContainerProfile]]:
    """Return the normalised specs and the profiles they resolve to."""
    specs = normalise_slots(raw_slots, container_codes)
    return specs, [resolve_slot(spec) for spec in specs]


def slot_summary(spec: SlotSpec, profile: ContainerProfile) -> dict:
    """One slot as the UI and the receipt row need to see it."""
    geometry = profile.corner_height_geometry()
    return {
        "label": spec.label,
        "slot_index": spec.slot_index,
        "code": profile.code,
        "container_type": profile.container_type,
        "internal_length_mm": profile.internal_length_mm,
        "internal_width_mm": profile.internal_width_mm,
        "internal_height_mm": profile.internal_height_mm,
        "corner_height_mm": profile.corner_height_mm,
        "corner_height_is_approximate": profile.corner_height_is_approximate,
        "corner_height_geometry": geometry,
        "max_payload_kg": profile.max_payload_kg,
        "capacity_m3": round(
            (profile.internal_length_mm * profile.internal_width_mm
             * profile.internal_height_mm) / 1e9, 3),
        "source": spec.source,
        "template_id": spec.template_id,
        "template_name": spec.template_name,
        "overrides": dict(spec.overrides),
        "is_preset": not spec.overrides,
        "spec_version": profile.spec_version,
    }
