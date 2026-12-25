"""V5.1.1 TD1 — isolated 2D Local Repair adapter contract regression."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.services.loading.container_specs import get_profile
from app.services.loading.n_layer import _placement_score, _prune, _split_free
from experiments.hybrid import two_d_repair_adapter as adapter
from experiments.hybrid.datasets import build_dataset
from experiments.hybrid.seed_adapter import (
    normalize_rows, seed_from_2d, to_production_packages,
)
from experiments.hybrid.shared_validation import (
    build_search_config, build_shared_constraints,
)
from experiments.solver3d.constraints import box_from_package

HYBRID_DIR = Path(__file__).resolve().parents[2] / "experiments" / "hybrid"
PRIVATE = {"_split_free", "_prune", "_placement_score"}


def test_private_n_layer_imports_concentrated_in_single_adapter():
    importers = {}
    for p in sorted(HYBRID_DIR.glob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        hits = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and "n_layer" in node.module:
                hits |= {a.name for a in node.names}
            elif isinstance(node, ast.Import):
                for a in node.names:
                    if "n_layer" in a.name:
                        hits.add("module_import")
        if hits & PRIVATE or "module_import" in hits:
            importers[p.name] = sorted(hits)
    assert importers == {"two_d_repair_adapter.py": sorted(PRIVATE)}
    assert adapter.adapter_contract()["dependency_status"] == "MITIGATED_PARTIAL"
    assert adapter.adapter_contract()["eliminated"] is False


def test_split_prune_and_score_match_protected_production_helpers():
    L, W = 11800.0, 2350.0
    free = [(0.0, 0.0, L, W)]
    rect = (0.0, 0.0, 1200.0, 800.0)
    assert adapter.split_and_prune(free, rect, length_mm=L, width_mm=W) == _prune(_split_free(free, rect))
    assert adapter.score_placement("bssf", 5000, 2000, 1200, 800, 0, 0) == \
        _placement_score("bssf", 5000, 2000, 1200, 800, 0, 0)
    with pytest.raises(ValueError):
        adapter.split_and_prune(free, (0.0, 0.0, 12000.0, 800.0), length_mm=L, width_mm=W)
    with pytest.raises(ValueError):
        adapter.score_placement("unknown", 100, 100, 10, 10, 0, 0)


def test_original_2d_layout_proposal_contract():
    ds = build_dataset("mixed_stackable")
    rows = normalize_rows(ds["packages"])
    cons = build_shared_constraints(None, {})
    profile = get_profile("40GP")
    # Use the real 2D solver output as the layout source.
    from experiments.hybrid.orchestrator import _seed_2d, seed_options
    from experiments.hybrid.shared_validation import make_shared_validator
    seed = _seed_2d(rows, profile, "40GP", cons, make_shared_validator(cons),
                    options=seed_options(0.5))
    cfg = build_search_config(cons)
    boxes = list(seed.boxes.values())
    free = adapter.free_floor_rects(seed.placements, profile)
    proposals = adapter.floor_proposals(boxes, free, profile, cfg)
    assert proposals
    for prop in proposals:
        adapter.validate_proposal(prop, seed.boxes, profile, cfg)
        assert len({b.cargo_id for b, *_ in prop}) == len(prop)
        assert {b.cargo_id for b, *_ in prop} <= {b.cargo_id for b in boxes}
