"""P1 regression: cargo type library, capability honesty, template snapshots."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.cargo_library import (
    SCHEMA_VERSION, TemplateStore, capability_of, get_type, list_types,
    validate_instance,
)
from app.services.cargo_library.adapter import (
    annotate_package, apply_envelope, capability_summary, to_envelope,
)
from app.services.cargo_library.schema import (
    CONSERVATIVE_APPROX, EXACT, UNSUPPORTED, GEOMETRY_CAPABILITIES,
)


def test_six_types_exposed_as_data():
    types = list_types()
    assert len(types) == 6
    ids = {t["type_id"] for t in types}
    assert ids == {"box", "drum", "pallet", "casting", "bar", "machine"}
    for t in types:
        assert {"geometry", "capability", "parameters", "default_constraints"} <= set(t)
        # four-layer separation must be explicit
        assert {"display_model", "collision_model", "support_model", "handling_model"} <= set(t["geometry"])
        assert isinstance(t["parameters"], list)


def test_capability_honesty_no_nonbox_claimed_exact():
    assert capability_of("box") == EXACT
    for tid in ("drum", "pallet", "casting", "bar", "machine"):
        assert capability_of(tid) == CONSERVATIVE_APPROX
    assert capability_of("mesh") == UNSUPPORTED
    assert capability_of("nonexistent") == UNSUPPORTED
    assert all(v in (EXACT, CONSERVATIVE_APPROX, UNSUPPORTED)
               for v in GEOMETRY_CAPABILITIES.values())


def test_box_validation_and_envelope():
    r = validate_instance("box", {
        "length_mm": 1200, "width_mm": 800, "height_mm": 900,
        "gross_weight_kg": 40, "quantity": 2,
    })
    assert r["valid"] is True
    assert r["envelope"]["exact"] is True
    assert r["envelope"]["volume_m3"] == pytest.approx(0.864)


def test_missing_and_invalid_fields_surfaced():
    r = validate_instance("drum", {"diameter_mm": -5, "height_mm": "abc"})
    assert r["valid"] is False
    codes = {e["code"] for e in r["errors"]}
    assert "BELOW_MINIMUM" in codes and "INVALID_NUMBER" in codes


def test_unknown_top_load_warns_and_never_becomes_infinite():
    r = validate_instance("box", {
        "length_mm": 100, "width_mm": 100, "height_mm": 100,
        "quantity": 1, "stackable": True,
    })
    assert any(w["code"] == "TOP_LOAD_UNVERIFIED" for w in r["warnings"])


def test_pallet_envelope_combines_base_and_load():
    env = to_envelope({
        "pallet_length_mm": 1200, "pallet_width_mm": 1000,
        "pallet_height_mm": 150, "load_height_mm": 900,
        "pallet_weight_kg": 25, "load_weight_kg": 300, "quantity": 1,
    }, "pallet")
    assert env["length_mm"] == 1200 and env["width_mm"] == 1000
    assert env["height_mm"] == 1050
    assert env["exact"] is False


def test_annotate_never_changes_dimensions_unless_apply():
    pkg = {"package_id": "D1", "length_mm": 0, "width_mm": 0, "height_mm": 0}
    out = annotate_package(pkg, type_id="drum",
                           values={"diameter_mm": 200, "height_mm": 900, "quantity": 1})
    assert (out["length_mm"], out["width_mm"], out["height_mm"]) == (0, 0, 0)
    assert out["geometry_capability"] == CONSERVATIVE_APPROX
    assert any(w["code"] == "CONSERVATIVE_APPROX" for w in out["geometry_warnings"])
    applied = apply_envelope(out)
    assert (applied["length_mm"], applied["width_mm"], applied["height_mm"]) == (200.0, 200.0, 900.0)
    assert applied["envelope_applied"] is True


def test_capability_summary():
    rows = [
        {"geometry_capability": EXACT},
        {"geometry_capability": CONSERVATIVE_APPROX},
        {"geometry_capability": CONSERVATIVE_APPROX},
        {},
    ]
    s = capability_summary(rows)
    assert s[EXACT] == 1 and s[CONSERVATIVE_APPROX] == 2 and s["unknown"] == 1


def test_customer_templates_isolated_and_versioned(tmp_path):
    store = TemplateStore(resource_dir=tmp_path)
    # system tier seeded read-only
    assert len(store.list(tier="system")) == 7
    # customer A upsert
    a = store.upsert(template_id=None, name="A铁桶", customer_id="A", type_id="drum",
                     values={"diameter_mm": 200, "height_mm": 900,
                             "gross_weight_kg": 50, "quantity": 1})
    assert a["version"] == 1 and a["tier"] == "customer"
    # system templates are public to every customer; customer tier is isolated
    assert [t["name"] for t in store.list(customer_id="A", tier="customer")] == ["A铁桶"]
    assert store.list(customer_id="B", tier="customer") == []
    assert len(store.list(customer_id="A", tier="system")) == 7
    # edit -> version 2 + frozen history
    a2 = store.upsert(template_id=a["template_id"], name="A铁桶v2", customer_id="A",
                      type_id="drum", values={"diameter_mm": 220, "height_mm": 900,
                                              "gross_weight_kg": 55, "quantity": 1})
    assert a2["version"] == 2
    hist = store.history(a["template_id"])
    assert len(hist) == 1 and hist[0]["version"] == 1
    # snapshot frozen at point in time
    snap = store.snapshot(hist[0])
    assert snap["values"]["diameter_mm"] == 200
    assert snap["schema_version"] == SCHEMA_VERSION
    # disable keeps history
    store.set_enabled(a["template_id"], False)
    assert store.list(customer_id="A", tier="customer") == []
    assert len(store.list(customer_id="A", tier="customer", include_disabled=True)) == 1


def test_invalid_template_rejected():
    store = TemplateStore(resource_dir="/tmp/cargo-lib-invalid")
    with pytest.raises(ValueError) as e:
        store.upsert(template_id=None, name="bad", customer_id="A", type_id="drum",
                     values={"diameter_mm": -1})
    assert "INVALID_TEMPLATE" in str(e.value)
