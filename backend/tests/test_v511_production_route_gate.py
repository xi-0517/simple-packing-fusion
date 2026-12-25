"""V5.1.1 R1 — production server-side gate for experimental solver APIs.

Verifies the real FastAPI route table in fresh subprocesses (no reload side
effects), so production cannot mount experimental solver routes merely because
a frontend button is hidden or an opt-in flag is set.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
PROBE = (
    "import json\n"
    "from app.main import app, _EXPERIMENTAL_SOLVER_API_ENABLED\n"
    "print(json.dumps({\n"
    "  'enabled': _EXPERIMENTAL_SOLVER_API_ENABLED,\n"
    "  'routes': sorted({r.path for r in app.routes}),\n"
    "}))\n"
)


def _routes(env: dict[str, str]) -> dict:
    clean = {
        k: v for k, v in os.environ.items()
        if k not in ("SPF_APP_ENV", "SPF_ENABLE_EXPERIMENTAL_SOLVER_API", "SPF_DATA_DIR")
    }
    clean.update(env)
    proc = subprocess.run(
        [sys.executable, "-c", PROBE],
        cwd=str(BACKEND), env=clean, capture_output=True, text=True, check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("flag", ["false", "true"])
def test_production_never_mounts_experimental_solver_apis(flag: str):
    out = _routes({
        "SPF_APP_ENV": "production",
        "SPF_DATA_DIR": "./.route_probe_data/production",
        "SPF_ENABLE_EXPERIMENTAL_SOLVER_API": flag,
    })
    assert out["enabled"] is False
    routes = out["routes"]
    assert not any("/hybrid-solver/" in r for r in routes)
    assert not any("/loading/simple-packing/solver3d/" in r for r in routes)
    # Formal 2D / Validator / Canonical Plan + Rule Center remain mounted.
    assert "/api/v1/loading/simple-packing/solve" in routes or any(
        r.startswith("/api/v1/loading/simple-packing/") for r in routes
    )
    assert "/api/v1/rule-center/capabilities" in routes


def test_development_requires_explicit_opt_in():
    off = _routes({"SPF_APP_ENV": "development",
                   "SPF_ENABLE_EXPERIMENTAL_SOLVER_API": "false"})
    assert off["enabled"] is False
    assert not any("/hybrid-solver/" in r for r in off["routes"])

    on = _routes({"SPF_APP_ENV": "development",
                  "SPF_ENABLE_EXPERIMENTAL_SOLVER_API": "true"})
    assert on["enabled"] is True
    assert "/api/v1/hybrid-solver/capabilities" in on["routes"]
    assert "/api/v1/hybrid-solver/solve" in on["routes"]
    assert "/api/v1/hybrid-solver/benchmark" in on["routes"]
    assert "/api/v1/loading/simple-packing/solver3d/capabilities" in on["routes"]
    assert "/api/v1/loading/simple-packing/solver3d/solve" in on["routes"]
    assert "/api/v1/rule-center/capabilities" in on["routes"]


def test_test_environment_explicit_opt_in():
    on = _routes({"SPF_APP_ENV": "test",
                  "SPF_ENABLE_EXPERIMENTAL_SOLVER_API": "true"})
    assert on["enabled"] is True
    assert "/api/v1/hybrid-solver/solve" in on["routes"]


def test_simple_packing_product_mode_production_also_gated():
    out = _routes({
        "FORWARDER_PRODUCT_MODE": "simple-packing-v3",
        "SPF_APP_ENV": "production",
        "SPF_DATA_DIR": "./.route_probe_data/production",
        "SPF_ENABLE_EXPERIMENTAL_SOLVER_API": "true",
    })
    assert out["enabled"] is False
    assert not any("/hybrid-solver/" in r for r in out["routes"])
    assert not any("/loading/simple-packing/solver3d/" in r for r in out["routes"])
    assert "/api/v1/rule-center/capabilities" in out["routes"]
