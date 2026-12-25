"""Gate V4.1-A — production Validator differential test set.

Acceptance: every Shadow candidate that the search ACCEPTS must pass the
production Validator with ZERO hard errors.  No Validator relaxation is allowed.
Regression guard for the V4 root cause (ZZ-7 declared supported by ZY-36 with
0% real XY contact; payload never pre-checked).
"""
from __future__ import annotations

import hashlib
import os

from app.services.loading import cargo_adapter
from app.services.loading.container_specs import get_profile
from experiments.shadow.placer import (
    shadow_pack, REJECT_PAYLOAD, REJECT_SUPPORT, REJECT_COM, REJECT_OVERLAP,
    REJECT_GEOMETRY,
)
from experiments.shadow.verify import verify_shadow

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SAMPLES = {
    "DEMO2026001": "samples/PL-示例贸易-2026029(2).xlsx",
    "DEMO2026024": "samples/PL-示例机械-2026024.xlsx",
    "JINZHOU0703": "samples/20260703 CONTRACT,PACKING LIST,COMMERCIAL INVOICE.xlsx",
}
VALID_REJECTS = {
    REJECT_PAYLOAD, REJECT_SUPPORT, REJECT_COM, REJECT_OVERLAP,
    REJECT_GEOMETRY, "candidate_layer_rule_reject", "validator_reject",
    "H", "F",  # legacy codes still emitted for invalid dims / no-position
}


def _load(rel):
    path = os.path.join(ROOT, rel)
    with open(path, "rb") as f:
        buf = f.read()
    ship = cargo_adapter.parse_document(buf, os.path.basename(path))
    cargo = cargo_adapter.adapt_packages(ship)
    geo = [p for p in cargo if getattr(p, "length_mm", None)
           and getattr(p, "width_mm", None) and getattr(p, "height_mm", None)]
    return geo, hashlib.sha256(buf).hexdigest()


def test_accepted_candidates_have_zero_hard_errors_all_samples():
    """Every seed/strategy that the search places must pass production Validator."""
    profile = get_profile("40GP")
    for name, rel in SAMPLES.items():
        geo, _ = _load(rel)
        for strategy in ("simple_corner_down", "generic_corner_down"):
            for seed in (1, 2, 3):
                result = shadow_pack(geo, profile, strategy=strategy, seed=seed)
                if result.placed_count == 0:
                    continue
                rep = verify_shadow(result, geo, profile)
                hard = rep["validator"]["hard_error_codes"]
                assert hard == [], (
                    f"{name}/{strategy}/seed{seed}: production Validator found "
                    f"hard errors in an accepted shadow candidate: {hard}"
                )
                assert rep["accepted"] is True


def test_reject_codes_are_from_the_declared_taxonomy():
    """No candidate is dropped with an unexplained or free-form reason."""
    profile = get_profile("40GP")
    geo, _ = _load(SAMPLES["DEMO2026001"])
    for strategy in ("simple_corner_down", "generic_corner_down"):
        result = shadow_pack(geo, profile, strategy=strategy, seed=1)
        for u in result.unplaced:
            assert u.get("code") in VALID_REJECTS, (
                f"unknown reject code from shadow: {u.get('code')}"
            )


def test_package_id_conserved_after_geometry_fix():
    """Rejecting invalid candidates must not lose or duplicate any package_id."""
    profile = get_profile("40GP")
    for name, rel in SAMPLES.items():
        geo, _ = _load(rel)
        for strategy in ("simple_corner_down", "generic_corner_down"):
            result = shadow_pack(geo, profile, strategy=strategy, seed=1)
            rep = verify_shadow(result, geo, profile)
            integ = rep["package_integrity"]
            assert integ["conserved"] is True, f"{name}/{strategy}: {integ}"


def test_support_never_declared_without_real_xy_contact():
    """No placement may claim a supporter whose XY footprint never touches it."""
    profile = get_profile("40GP")
    geo, _ = _load(SAMPLES["DEMO2026001"])
    result = shadow_pack(geo, profile, strategy="generic_corner_down", seed=1)
    by_id = {p.package_id: p for p in result.placements}
    for pl in result.placements:
        for sid in pl.support_below:
            s = by_id.get(sid)
            assert s is not None, f"{pl.package_id} declares missing supporter {sid}"
            ix0, iy0 = max(pl.x, s.x), max(pl.y, s.y)
            ix1 = min(pl.x + pl.length_mm, s.x + s.length_mm)
            iy1 = min(pl.y + pl.width_mm, s.y + s.width_mm)
            assert (ix1 - ix0) > 0.5 and (iy1 - iy0) > 0.5, (
                f"{pl.package_id} declares {sid} as supporter but XY footprints "
                f"do not intersect (the exact V4 root cause)"
            )
            assert abs((s.z + s.height_mm) - pl.z) <= 1.0, (
                f"{pl.package_id}/{sid}: supporter top not coplanar with base"
            )
