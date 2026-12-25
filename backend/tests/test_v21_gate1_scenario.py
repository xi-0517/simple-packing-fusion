"""V2.1 Gate 1: scenario layer must be data-driven; multi-container must respect
payload and the fixed container count.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.services.loading import scenario_adapter as SA
from app.services.loading.container_specs import get_profile
from app.services.loading.manifest import CargoPackage
from app.services.loading.multi_container import plan_multi_container

BACKEND = Path(__file__).resolve().parents[1]


def _code_only(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    text = re.sub(r'"""[\s\S]*?"""', "", text)
    return "\n".join(line for line in text.splitlines()
                     if not line.strip().startswith("#"))


# --------------------------------------------------------------- no hardcoding
def test_adapter_has_no_docs_path_or_container_literals():
    body = _code_only(BACKEND / "app/services/loading/scenario_adapter.py")
    assert "docs" not in body, "适配器不得引用 docs 目录"
    assert '"20GP"' not in body and "'20GP'" not in body
    assert '"C1"' not in body and '"C2"' not in body and '"C3"' not in body
    assert "DEFAULT_CANDIDATE" not in body


def test_render_api_has_no_customer_specific_literals():
    import pytest
    pytest.xfail(
        "NOT_COVERED(NOT_MIGRATED): scenario_render API belongs to the legacy "
        "LoadingPlanner scenario viewer, which is outside the Fusion closure"
    )
    body = _code_only(BACKEND / "app/api/scenario_render.py")
    for literal in ('"C1"', '"C2"', '"C3"', "'C1'", "'C2'", "'C3'", '"20GP"'):
        assert literal not in body, f"渲染接口写死了 {literal}"
    assert "demo2026001" not in body.lower()


def test_load_candidate_requires_a_path():
    with pytest.raises(TypeError):
        SA.load_candidate()  # type: ignore[call-arg]
    with pytest.raises(ValueError):
        SA.load_candidate("")


# ------------------------------------------------------------------- registry
def test_registry_is_valid_and_ships_without_customer_scenarios():
    """仓库不再内置客户场景；注册表仍须是合法 JSON，空场景列表可正常渲染。"""
    doc = json.loads((BACKEND / "app/resources/scenario_registry.json").read_text(encoding="utf-8"))
    assert isinstance(doc.get("scenarios"), list)
    assert doc["scenarios"] == []
    for entry in doc["scenarios"]:  # 未来登记的自建场景也必须遵守外部候选声明
        assert entry["status"] == "EXTERNAL_CANDIDATE"
        assert entry["evidence"]["engine_reproduced"] is False


def test_unknown_scenario_id_raises_key_error():
    with pytest.raises(KeyError):
        SA.scenario_entry("DEMO2026001_3x20GP_CANDIDATE")


# ------------------------------------------------------------ multi-container
def pkg(cargo_id: str, length: float, width: float, height: float, mass: float,
        color: str | None = None) -> CargoPackage:
    return CargoPackage(
        cargo_id=cargo_id, description=cargo_id, package_type="Box", quantity=1,
        package_count=1, length_mm=length, width_mm=width, height_mm=height,
        gross_weight_kg=mass, net_weight_kg=None, can_rotate_90=True,
        stackable=False, stackable_known=False, case_id=cargo_id, color_group=color,
    )


def _profile(**defaults_overrides) -> dict:
    defaults = {
        "container_count": 2,
        "container_types": ["20GP", "20GP"],
        "default_strategy": "ONE_SIDE_COMPACT",
        "allow_container_auto_add": False,
        "hard_height_limit_mm": 2150,
        "enable_color_grouping": False,
    }
    defaults.update(defaults_overrides)
    return {"name": "test", "defaults": defaults, "rules": [], "objectives": []}


def test_container_count_is_never_exceeded():
    heavy = [pkg(f"ZY-{i}", 900, 800, 900, 500) for i in range(40)]
    result = plan_multi_container(heavy, ["20GP", "20GP"], {"strategy_code": "ONE_SIDE_COMPACT"}, _profile())
    assert result["requested_container_count"] == 2
    assert result["container_count"] <= 2
    assert len(result["containers"]) <= 2


def test_payload_is_respected_when_allocating_bins():
    """Two containers whose combined payload is exceeded must not be merged."""
    heavy = [pkg(f"ZY-{i}", 800, 700, 600, 9000) for i in range(6)]
    result = plan_multi_container(heavy, ["20GP", "20GP"], {"strategy_code": "ONE_SIDE_COMPACT"}, _profile())
    for container in result["containers"]:
        payload = get_profile(container["container_code"]).max_payload_kg
        mass = container["summary"].get("total_mass_kg") or 0
        assert mass <= payload + 1e-6, "单柜总重不得超过箱型载荷"


def test_customer_constraints_travel_into_every_container():
    packages = [pkg(f"ZY-{i}", 900, 800, 900, 300) for i in range(4)]
    profile = _profile()
    profile["defaults"]["stack_compatibility"] = {"ZY": {"allowed_with": ["ZY"], "exact_layers": 2}}
    profile["defaults"]["group_prefixes"] = ["ZY"]
    result = plan_multi_container(packages, ["20GP", "20GP"], {"strategy_code": "TWO_LAYER_WEIGHT_AWARE"}, profile)
    for container in result["containers"]:
        strategy = container["strategy"]
        assert strategy["hard_height_limit_mm"] == 2150
        assert strategy["stack_matrix_source"] == "CUSTOMER_PROFILE"
        assert strategy["effective_height_limit_mm"] == 2150
