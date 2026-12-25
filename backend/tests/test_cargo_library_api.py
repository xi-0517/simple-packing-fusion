"""P1 API regression for cargo library endpoints."""

from app.services.cargo_library import TemplateStore
import app.api.cargo_library as api


def test_types_endpoint(app_env):
    resp = app_env.get("/api/v1/cargo-library/types")
    assert resp.status_code == 200, resp.text[:300]
    data = resp.json()["data"]
    assert data["schema_version"] == "cargo-lib-1.0"
    assert len(data["types"]) == 6
    assert {t["type_id"] for t in data["types"]} == {
        "box", "drum", "pallet", "casting", "bar", "machine"
    }


def test_type_detail_and_validate(app_env):
    detail = app_env.get("/api/v1/cargo-library/types/drum")
    assert detail.status_code == 200
    assert detail.json()["data"]["capability"] == "CONSERVATIVE_APPROX"
    resp = app_env.post("/api/v1/cargo-library/validate", json={
        "type_id": "box",
        "values": {"length_mm": 1000, "width_mm": 500, "height_mm": 800,
                   "gross_weight_kg": 30, "quantity": 2},
    })
    assert resp.status_code == 200
    assert resp.json()["data"]["valid"] is True


def test_annotate_endpoint(app_env):
    resp = app_env.post("/api/v1/cargo-library/annotate", json={
        "package": {"package_id": "D1", "length_mm": 0, "width_mm": 0, "height_mm": 0},
        "type_id": "drum",
        "values": {"diameter_mm": 200, "height_mm": 900, "quantity": 1},
        "apply": True,
    })
    assert resp.status_code == 200
    pkg = resp.json()["data"]["package"]
    assert pkg["geometry_capability"] == "CONSERVATIVE_APPROX"
    assert pkg["length_mm"] == 200.0


def test_space_query_point_endpoint(app_env):
    resp = app_env.post("/api/v1/cargo-library/space/query-point", json={
        "interior": {"length_mm": 5850, "width_mm": 2350,
                     "height_mm": 2350, "door_height_mm": 2250},
        "point": [500, 500, 500],
        "placements": [{"cargo_id": "A", "x": 0, "y": 0, "z": 0,
                        "length_mm": 1000, "width_mm": 1000, "height_mm": 1000}],
        "has_space_analysis": True,
    })
    assert resp.status_code == 200, resp.text[:300]
    data = resp.json()["data"]
    assert data["status"] == "OCCUPIED"
    assert data["occupying_cargo"]["cargo_id"] == "A"
    assert "dist_door_mm" in data["boundary"]


def test_template_crud_and_isolation(app_env, tmp_path, monkeypatch):
    # point the module-level singleton at an isolated store
    store = TemplateStore(resource_dir=tmp_path / "lib")
    monkeypatch.setattr(api, "get_store", lambda: store)

    r = app_env.put("/api/v1/cargo-library/templates", json={
        "name": "客户A木箱", "customer_id": "A", "type_id": "box",
        "values": {"length_mm": 800, "width_mm": 600, "height_mm": 500,
                   "gross_weight_kg": 20, "quantity": 1},
    })
    assert r.status_code == 200, r.text[:300]
    tid = r.json()["data"]["template"]["template_id"]

    listed = app_env.get("/api/v1/cargo-library/templates", params={"customer_id": "A"})
    assert listed.status_code == 200
    names = [t["name"] for t in listed.json()["data"]["templates"]]
    assert "客户A木箱" in names

    hist = app_env.get(f"/api/v1/cargo-library/templates/{tid}/history")
    assert hist.status_code == 200
    assert isinstance(hist.json()["data"]["versions"], list)
