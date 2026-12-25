"""V4.7 · Independent Hybrid Solver HTTP surface (no formal Plan writes).

Routes:
  GET  /hybrid-solver/capabilities
  POST /hybrid-solver/solve
  POST /hybrid-solver/benchmark
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.common import envelope
from app.db.session import get_db
from app.services import auth as quote_auth
from experiments.hybrid.datasets import DATASET_SPECS, builtin_datasets
from experiments.hybrid.operators import DESTROY_OPERATORS
from experiments.hybrid.orchestrator import (
    STRATEGIES, load_rules, run_benchmark, solve_hybrid,
)
from app.services.rule_center.preferences import (
    PREFERENCE_RANKING_VERSION, block_catalog,
)
from experiments.hybrid.seed_adapter import HYBRID_VERSION
from experiments.hybrid.task_guard import (
    LIMITS, HybridLimitExceeded, validate_hybrid_request,
)
from app.api.hybrid_tasks import hybrid_tasks_router

hybrid_solver_router = APIRouter(
    prefix="/hybrid-solver",
    dependencies=[Depends(quote_auth.module_guard("simple-packing"))],
)


class HybridSolveIn(BaseModel):
    packages: list[dict[str, Any]] = Field(default_factory=list)
    container_code: str = "40GP"
    strategy: str = "hybrid_destroy_repair"
    ruleset_id: str | None = None
    ruleset_version: int | None = None
    budget_s: float = 2.0
    top_k: int = 5
    seed: int = 1
    max_attempts: int = 8
    max_nodes: int = 4000
    options: dict[str, Any] | None = None


class HybridBenchmarkIn(BaseModel):
    dataset_names: list[str] = Field(default_factory=lambda: list(DATASET_SPECS))
    datasets: dict[str, dict[str, Any]] | None = None
    strategies: list[str] = Field(default_factory=lambda: list(STRATEGIES))
    ruleset_id: str | None = None
    ruleset_version: int | None = None
    budget_s: float = 2.0
    top_k: int = 5
    seed: int = 1
    max_attempts: int = 8


@hybrid_solver_router.get("/capabilities")
def hybrid_capabilities(request: Request):
    return envelope(request, {
        "hybrid_version": HYBRID_VERSION,
        "strategies": list(STRATEGIES),
        "destroy_operators": list(DESTROY_OPERATORS),
        "datasets": list(DATASET_SPECS),
        "dataset_names": list(DATASET_SPECS),
        "objective_layers": ["P0_hard_legality", "P1_placed_and_priority",
                             "P2_floor_volume_weight_stack", "P3_handling_and_time"],
        "candidate_pool": ["dedupe", "top_k", "pareto_non_dominated", "protected_2d_baseline",
                           "illegal_quarantine"],
        "preference_ranking_version": PREFERENCE_RANKING_VERSION,
        "preference_blocks": [b["block_id"] for b in block_catalog()["blocks"]
                              if b["severity"] == "PREFERENCE"],
        "limits": LIMITS.as_dict(),
        "task_lifecycle": ["QUEUED", "RUNNING", "COMPLETED", "TIMED_OUT", "CANCELLED", "FAILED"],
        "authority_note": "Hybrid Solver 只产出候选；正式 V351 Plan 路径未替换；is_authoritative_plan=False。",
    })


@hybrid_solver_router.get("/datasets")
def hybrid_datasets(request: Request):
    """Built-in desensitised synthetic pallets for the experiment UI."""
    return envelope(request, {
        "datasets": builtin_datasets(),
        "authority_note": "内置货盘为脱敏合成夹具，非真实客户资料；顶载/层数声明为合成证据。",
    })


@hybrid_solver_router.post("/solve")
def hybrid_solve(payload: HybridSolveIn, request: Request, db=Depends(get_db)):
    try:
        try:
            body_bytes = int(request.headers.get("content-length") or 0)
        except ValueError:
            body_bytes = 0
        validate_hybrid_request(payload.model_dump(), body_bytes=body_bytes)
        rules = load_rules(db, payload.ruleset_id, payload.ruleset_version)
        out = solve_hybrid(
            payload.packages,
            container_code=payload.container_code,
            strategy=payload.strategy,
            rules=rules,
            budget_s=payload.budget_s,
            top_k=payload.top_k,
            seed=payload.seed,
            max_attempts=payload.max_attempts,
            max_nodes=payload.max_nodes,
            options=payload.options,
        )
        out.pop("_produced", None)
        return envelope(request, out)
    except HybridLimitExceeded as exc:
        raise HTTPException(413, {"code": "HYBRID_LIMIT_EXCEEDED", "message": str(exc)})
    except LookupError as exc:
        raise HTTPException(404, {"code": "RULESET_NOT_FOUND", "message": str(exc)})
    except ValueError as exc:
        raise HTTPException(422, {"code": "HYBRID_INVALID_INPUT", "message": str(exc)})
    finally:
        db.close()


@hybrid_solver_router.post("/benchmark")
def hybrid_benchmark(payload: HybridBenchmarkIn, request: Request, db=Depends(get_db)):
    try:
        limits_payload = {
            "packages": [],
            "budget_s": payload.budget_s,
            "top_k": payload.top_k,
            "max_attempts": payload.max_attempts,
        }
        validate_hybrid_request(limits_payload)
        rules = load_rules(db, payload.ruleset_id, payload.ruleset_version)
        datasets = payload.datasets or builtin_datasets(tuple(payload.dataset_names))
        out = run_benchmark(
            datasets,
            strategies=tuple(payload.strategies),
            rules=rules,
            budget_s=payload.budget_s,
            top_k=payload.top_k,
            seed=payload.seed,
            max_attempts=payload.max_attempts,
        )
        return envelope(request, out)
    except HybridLimitExceeded as exc:
        raise HTTPException(413, {"code": "HYBRID_LIMIT_EXCEEDED", "message": str(exc)})
    except (LookupError, KeyError) as exc:
        raise HTTPException(404, {"code": "DATASET_OR_RULESET_NOT_FOUND", "message": str(exc)})
    except ValueError as exc:
        raise HTTPException(422, {"code": "HYBRID_INVALID_INPUT", "message": str(exc)})
    finally:
        db.close()


hybrid_solver_router.include_router(hybrid_tasks_router)
