"""V5.3 — bounded Hybrid experiment task lifecycle + ruleset snapshots.

Never writes a formal V351 Plan. Every run stores its compiled ruleset snapshot
and its audit row in the dedicated experiment database only; the formal
database and storage are never touched.

Concurrency contract (repaired in Fusion):
  * a slot is acquired at most once per task and released exactly once, and
    only if it was actually acquired — no over-release is possible;
  * a queued task cancelled before it starts never enters the solver, and its
    queue reservation is returned immediately;
  * waiting for a slot is bounded by the hard timeout, so an abandoned task
    cannot hold a queue reservation forever.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.common import envelope
from app.core.config import settings
from app.db import experiment as exp_db
from app.db.session import get_db
from app.models.hybrid_experiment import HybridExperimentRun
from app.services import auth as quote_auth
from experiments.hybrid.orchestrator import load_rules, solve_hybrid
from experiments.hybrid.task_guard import (
    CANCEL_CHECK,
    LIMITS,
    HybridCancelled,
    HybridLimitExceeded,
    HybridQueueFull,
    REGISTRY,
    make_cancel_check,
    validate_hybrid_request,
)

hybrid_tasks_router = APIRouter(
    dependencies=[Depends(quote_auth.module_guard("simple-packing"))],
)


class HybridTaskIn(BaseModel):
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


def _ruleset_snapshot(db: Any, ruleset_id: str | None, version: int | None) -> dict[str, Any]:
    rules = load_rules(db, ruleset_id, version) or {}
    comp = rules.get("compile") or {}
    return {
        "ruleset_id": rules.get("ruleset_id"),
        "name": rules.get("name"),
        "customer_name": rules.get("customer_name"),
        "enabled": rules.get("enabled"),
        "current_version": rules.get("current_version"),
        "selected_version": rules.get("selected_version"),
        "content_hash": rules.get("content_hash"),
        "active_rule_ids": list(comp.get("active_rule_ids") or []),
        "review_rule_ids": list(comp.get("review_rule_ids") or []),
        "unsupported_rule_ids": list(comp.get("unsupported_rule_ids") or []),
        "solver_options": dict(comp.get("solver_options") or {}),
        "validator_constraints": dict(comp.get("validator_constraints") or {}),
        "rule_statuses": list(comp.get("rule_statuses") or []),
        "execution_evidence": dict(comp.get("execution_evidence") or {}),
        "is_authoritative_plan": False,
        "_rules": rules,
    }


def _public_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in snapshot.items() if k != "_rules"}


def _experiment_runs_dir() -> Path:
    folder = Path(settings.storage_dir) / "hybrid_runs"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _run_task(task: Any, payload: dict[str, Any], snapshot: dict[str, Any]) -> None:
    rules = snapshot.get("_rules")
    acquired = False
    exp_db.init_experiment_db()
    run_db = exp_db.experiment_session_factory()()
    try:
        deadline = time.monotonic() + min(LIMITS.hard_timeout_s, float(payload["budget_s"]) + 1.0)

        def _update_row(**fields: Any) -> None:
            run_db.query(HybridExperimentRun).filter_by(task_id=task.task_id).update(
                fields, synchronize_session=False)
            run_db.commit()

        # Wait for a slot while staying cancellable; never hold a reservation
        # for a task the user already cancelled.
        while not REGISTRY.try_acquire(task, timeout=0.05):
            if task.cancel_event.is_set():
                REGISTRY.mark_cancelled_before_start(task, "CANCELLED_BEFORE_START")
                _update_row(status=task.status, phase=task.phase,
                            cancel_reason=task.cancel_reason, finished_at=task.finished_at)
                return
            if time.monotonic() > deadline:
                REGISTRY.mark_cancelled_before_start(task, "HARD_TIMEOUT")
                _update_row(status="TIMED_OUT", phase="timed_out",
                            cancel_reason="HARD_TIMEOUT", finished_at=task.finished_at)
                return
        acquired = True
        _update_row(status="RUNNING", phase="starting")

        token = CANCEL_CHECK.set(make_cancel_check(task, deadline))
        try:
            out = solve_hybrid(
                payload["packages"],
                container_code=payload["container_code"],
                strategy=payload["strategy"],
                rules=rules,
                budget_s=payload["budget_s"],
                top_k=payload["top_k"],
                seed=payload["seed"],
                max_attempts=payload["max_attempts"],
                max_nodes=payload["max_nodes"],
                options=payload.get("options"),
                progress_cb=lambda phase, details: REGISTRY.update_progress(task, phase, details),
            )
            out.pop("_produced", None)
            out["task_id"] = task.task_id
            out["is_authoritative_plan"] = False
            out["ruleset_snapshot"] = _public_snapshot(snapshot)
            if time.monotonic() > deadline:
                task.cancel_reason = "HARD_TIMEOUT"
                raise HybridCancelled("HARD_TIMEOUT")

            result_file = _experiment_runs_dir() / f"{task.task_id}.json"
            result_file.write_text(json.dumps(out, ensure_ascii=False, default=str), encoding="utf-8")

            task.status = "COMPLETED"
            task.phase = "completed"
            task.result = out
            task.finished_at = time.monotonic()
            REGISTRY.update_progress(task, "completed", {
                "candidate_count": len(out.get("candidate_pool", {}).get("top_k", [])),
            })
            _update_row(
                status=task.status, phase=task.phase, finished_at=task.finished_at,
                summary=out.get("summary"), result_file=str(result_file),
                input_rows_fingerprint=out.get("validator_identity", {}).get("cargo_rows_fingerprint"),
                constraints_fingerprint=out.get("validator_identity", {}).get("constraints_fingerprint"),
            )
        except HybridCancelled:
            reason = task.cancel_reason or "USER_CANCELLED"
            task.status = "TIMED_OUT" if reason == "HARD_TIMEOUT" else "CANCELLED"
            task.phase = task.status.lower()
            task.cancel_reason = reason
            task.finished_at = time.monotonic()
            _update_row(status=task.status, phase=task.phase, cancel_reason=reason,
                        finished_at=task.finished_at)
        except Exception as exc:  # noqa: BLE001 - task failure must be recorded
            task.status = "FAILED"
            task.phase = "failed"
            task.error = f"{type(exc).__name__}: {exc}"
            task.finished_at = time.monotonic()
            _update_row(status=task.status, phase=task.phase, error=task.error,
                        finished_at=task.finished_at)
        finally:
            CANCEL_CHECK.reset(token)
    finally:
        if acquired:
            REGISTRY.release(task.task_id)
        run_db.close()


@hybrid_tasks_router.get("/limits")
def hybrid_limits(request: Request):
    return envelope(request, {
        "limits": LIMITS.as_dict(),
        "task_lifecycle": ["QUEUED", "RUNNING", "COMPLETED", "TIMED_OUT", "CANCELLED", "FAILED"],
        "cancellation": "cooperative_contextvar_check",
        "is_authoritative_plan": False,
    })


@hybrid_tasks_router.post("/tasks")
async def hybrid_create_task(request: Request, db=Depends(get_db)):
    raw = await request.body()
    try:
        payload = HybridTaskIn.model_validate_json(raw)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(422, {"code": "HYBRID_INVALID_INPUT", "message": str(exc)}) from exc
    task = None
    try:
        validate_hybrid_request(payload.model_dump(), body_bytes=len(raw))
        snapshot = _ruleset_snapshot(db, payload.ruleset_id, payload.ruleset_version)
        task = REGISTRY.create(ruleset_snapshot=_public_snapshot(snapshot))
        exp_db.init_experiment_db()
        run_db = exp_db.experiment_session_factory()()
        try:
            run_db.add(HybridExperimentRun(
                task_id=task.task_id,
                created_at=task.created_at,
                status=task.status,
                phase=task.phase,
                ruleset_id=snapshot.get("ruleset_id"),
                ruleset_version=snapshot.get("selected_version"),
                content_hash=snapshot.get("content_hash"),
                compiled_snapshot=_public_snapshot(snapshot),
                is_authoritative_plan=False,
            ))
            run_db.commit()
        finally:
            run_db.close()
    except HybridLimitExceeded as exc:
        if task is not None:
            REGISTRY.abort_queued(task)
        raise HTTPException(413, {"code": "HYBRID_LIMIT_EXCEEDED", "message": str(exc)}) from exc
    except HybridQueueFull as exc:
        raise HTTPException(429, {"code": "HYBRID_QUEUE_FULL", "message": str(exc)}) from exc
    except LookupError as exc:
        if task is not None:
            REGISTRY.abort_queued(task)
        raise HTTPException(404, {"code": "RULESET_NOT_FOUND", "message": str(exc)}) from exc
    except ValueError as exc:
        if task is not None:
            REGISTRY.abort_queued(task)
        raise HTTPException(422, {"code": "HYBRID_INVALID_INPUT", "message": str(exc)}) from exc
    finally:
        db.close()

    threading.Thread(target=_run_task, args=(task, payload.model_dump(), snapshot),
                     daemon=True, name=f"hybrid-task-{task.task_id}").start()
    return envelope(request, {
        "task_id": task.task_id,
        "status": task.status,
        "ruleset_snapshot": _public_snapshot(snapshot),
        "is_authoritative_plan": False,
    })


@hybrid_tasks_router.get("/tasks")
def hybrid_list_tasks(request: Request):
    exp_db.init_experiment_db()
    run_db = exp_db.experiment_session_factory()()
    try:
        rows = (run_db.query(HybridExperimentRun)
                .order_by(HybridExperimentRun.created_at.desc()).limit(50).all())
        persisted = [
            {"task_id": r.task_id, "status": r.status, "ruleset_id": r.ruleset_id,
             "ruleset_version": r.ruleset_version, "content_hash": r.content_hash,
             "created_at": r.created_at, "finished_at": r.finished_at,
             "is_authoritative_plan": r.is_authoritative_plan}
            for r in rows
        ]
    finally:
        run_db.close()
    return envelope(request, {"tasks": REGISTRY.list(), "persisted": persisted})


@hybrid_tasks_router.get("/tasks/{task_id}")
def hybrid_get_task(task_id: str, request: Request):
    task = REGISTRY.get(task_id)
    if task is not None:
        return envelope(request, task.to_dict())
    exp_db.init_experiment_db()
    run_db = exp_db.experiment_session_factory()()
    try:
        row = run_db.query(HybridExperimentRun).filter_by(task_id=task_id).first()
        if row is None:
            raise HTTPException(404, {"code": "TASK_NOT_FOUND", "message": "unknown task_id"})
        return envelope(request, {
            "task_id": row.task_id, "status": row.status, "phase": row.phase,
            "progress": None, "error": row.error, "cancel_reason": row.cancel_reason,
            "ruleset_snapshot": row.compiled_snapshot, "summary": row.summary,
            "result_file": row.result_file, "created_at": row.created_at,
            "finished_at": row.finished_at, "result": None,
            "is_authoritative_plan": False,
        })
    finally:
        run_db.close()


@hybrid_tasks_router.post("/tasks/{task_id}/cancel")
def hybrid_cancel_task(task_id: str, request: Request):
    task = REGISTRY.cancel(task_id)
    if task is None:
        raise HTTPException(404, {"code": "TASK_NOT_FOUND", "message": "unknown task_id"})
    return envelope(request, task.to_dict(include_result=False))
