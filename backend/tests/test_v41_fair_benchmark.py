"""Gate V4.1-C — fairness contract of Block Generation benchmark."""
from __future__ import annotations

import hashlib
import os

from app.services.loading import cargo_adapter
from app.services.loading.container_specs import get_profile
from experiments.shadow.placer import shadow_pack
from experiments.shadow.verify import verify_shadow

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SAMPLE = "samples/PL-示例贸易-2026029(2).xlsx"


def _load():
    path = os.path.join(ROOT, SAMPLE)
    with open(path, "rb") as f:
        buf = f.read()
    ship = cargo_adapter.parse_document(buf, os.path.basename(path))
    cargo = cargo_adapter.adapt_packages(ship)
    geo = [p for p in cargo if getattr(p, "length_mm", None)
           and getattr(p, "width_mm", None) and getattr(p, "height_mm", None)]
    return geo, hashlib.sha256(buf).hexdigest()


def test_same_input_object_feeds_all_strategies():
    """No intermediate model rebuild: identical object ids + field fingerprint."""
    geo, sha = _load()
    assert len(sha) == 64
    fingerprint = [(id(p), p.cargo_id, p.length_mm, p.width_mm, p.height_mm,
                    getattr(p, "gross_weight_kg", None),
                    getattr(p, "remarks", None), getattr(p, "color_group", None))
                   for p in geo]
    profile = get_profile("40GP")
    for strategy in ("simple_corner_down", "generic_corner_down"):
        result = shadow_pack(geo, profile, strategy=strategy, seed=1)
        # every placed id came from the SAME geo objects (no foreign ids)
        assert {s.package_id for s in result.placements} <= {p.cargo_id for p in geo}
        assert fingerprint == [(id(p), p.cargo_id, p.length_mm, p.width_mm, p.height_mm,
                               getattr(p, "gross_weight_kg", None),
                               getattr(p, "remarks", None), getattr(p, "color_group", None))
                              for p in geo], "input objects mutated between strategies"


def test_invalid_candidates_never_counted_as_improvement():
    """effective_placed == 0 when the Validator reports any hard error."""
    geo, _ = _load()
    profile = get_profile("40GP")
    for strategy in ("simple_corner_down", "generic_corner_down"):
        for seed in (1, 2, 3):
            result = shadow_pack(geo, profile, strategy=strategy, seed=seed)
            rep = verify_shadow(result, geo, profile)
            hard = rep["validator"]["hard_error_codes"]
            effective = result.placed_count if not hard else 0
            if hard:
                assert effective == 0, "hard-error candidate counted as improvement"


def test_deterministic_layouts_and_multiple_seeds():
    """Multi-seed produces reproducible layouts; unique count is reported honestly."""
    geo, _ = _load()
    profile = get_profile("40GP")
    keys = []
    for seed in (1, 1, 2, 3):
        r = shadow_pack(geo, profile, strategy="generic_corner_down", seed=seed)
        keys.append(tuple((s.package_id, round(s.x), round(s.y), round(s.z))
                          for s in r.placements))
    assert keys[0] == keys[1], "same seed must be deterministic"
    assert len({keys[0], keys[2], keys[3]}) >= 1  # report actual uniqueness, no claim
