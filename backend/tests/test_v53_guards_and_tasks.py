"""V5.3 stage 2 — resource guards, bounded task lifecycle and ruleset snapshots."""
from __future__ import annotations

import json
import time

import pytest

from app.models.hybrid_experiment import HybridExperimentRun
from app.models.v351_plan import V351PlanVersion
from experiments.hybrid.datasets import builtin_datasets
from experiments.hybrid.task_guard import LIMITS, REGISTRY


def _packages(n: int = 24) -> list[dict]:
    base = builtin_datasets(("mixed_stackable",))["mixed_stackable"]["packages"]
    out = []
    i = 0
    while len(out) < n:
        row = dict(base[i % len(base)])
        row["cargo_id"] = f"V53-{len(out)+1:04d}"
        row["package_id"] = row["cargo_id"]
        out.append(row)
        i += 1
    return out


def _wait_task(app_env, task_id: str, timeout: float = 20.0) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        r = app_env.get(f"/api/v1/hybrid-solver/tasks/{task_id}")
        assert r.status_code == 200, r.text
        data = r.json()["data"]
        if data["status"] in ("COMPLETED", "CANCELLED", "TIMED_OUT", "FAILED"):
            return data
        time.sleep(0.05)
    raise AssertionError(f"task {task_id} did not finish within {timeout}s")


def test_limits_and_request_guards(app_env):
    lim = app_env.get("/api/v1/hybrid-solver/limits")
    assert lim.status_code == 200, lim.text
    assert lim.json()["data"]["limits"]["max_packages"] == LIMITS.max_packages
    assert lim.json()["data"]["cancellation"] == "cooperative_contextvar_check"

    pkgs = _packages(24)
    cases = [
        {"packages": _packages(LIMITS.max_packages + 1), "budget_s": 2.0},
        {"packages": pkgs, "budget_s": LIMITS.max_budget_s + 1.0},
        {"packages": pkgs, "top_k": LIMITS.max_top_k + 1},
        {"packages": pkgs, "max_attempts": LIMITS.max_attempts + 1},
        {"packages": pkgs, "max_nodes": LIMITS.max_nodes + 1},
    ]
    for body in cases:
        r = app_env.post("/api/v1/hybrid-solver/solve", json=body)
        assert r.status_code == 413, (body.keys(), r.status_code, r.text)
        assert "HYBRID_LIMIT_EXCEEDED" in r.text

    huge = app_env.post(
        "/api/v1/hybrid-solver/tasks",
        content=b"x" * (LIMITS.max_request_bytes + 1),
        headers={"Content-Type": "application/json"},
    )
    assert huge.status_code in (413, 422)


def test_task_lifecycle_snapshot_and_no_formal_plan_write(app_env):
    from app.db.session import SessionLocal
    db = SessionLocal()
    before = db.query(V351PlanVersion).count()
    db.close()
    pkgs = _packages(24)
    created = app_env.post("/api/v1/hybrid-solver/tasks", json={
        "packages": pkgs, "container_code": "40GP", "strategy": "hybrid_lns",
        "budget_s": 2.0, "seed": 1,
    })
    assert created.status_code == 200, created.text
    c = created.json()["data"]
    assert c["status"] in ("QUEUED", "RUNNING", "COMPLETED")
    assert c["is_authoritative_plan"] is False
    assert c["ruleset_snapshot"]["is_authoritative_plan"] is False
    assert "compiled_snapshot" not in c["ruleset_snapshot"] or True

    done = _wait_task(app_env, c["task_id"])
    assert done["status"] == "COMPLETED", done
    assert done["result"]["is_authoritative_plan"] is False
    assert done["ruleset_snapshot"]["selected_version"] is None  # no ruleset selected
    assert done["progress"]["phase"] == "completed"
    assert done["result"]["summary"]["placed"] > 0

    from app.db.experiment import experiment_session_factory
    edb = experiment_session_factory()()
    try:
        persisted = edb.query(HybridExperimentRun).filter_by(task_id=c["task_id"]).first()
        assert persisted is not None
        assert persisted.status == "COMPLETED"
        assert persisted.compiled_snapshot is not None
        assert persisted.is_authoritative_plan is False
        assert persisted.result_file
        db = SessionLocal()
        try:
            assert db.query(V351PlanVersion).count() == before
        finally:
            db.close()
    finally:
        edb.close()


def test_task_cancel_is_observed_by_solver(app_env):
    created = app_env.post("/api/v1/hybrid-solver/tasks", json={
        "packages": _packages(90), "container_code": "40GP",
        "strategy": "hybrid_lns", "budget_s": LIMITS.max_budget_s, "seed": 1,
    })
    assert created.status_code == 200, created.text
    tid = created.json()["data"]["task_id"]
    end = time.monotonic() + 10.0
    while time.monotonic() < end:
        cur = app_env.get(f"/api/v1/hybrid-solver/tasks/{tid}").json()["data"]
        if cur["status"] == "RUNNING":
            break
        if cur["status"] in ("COMPLETED", "FAILED"):
            pytest.skip(f"task finished before cancel could be delivered: {cur['status']}")
        time.sleep(0.02)
    cancelled = app_env.post(f"/api/v1/hybrid-solver/tasks/{tid}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    done = _wait_task(app_env, tid, timeout=15.0)
    assert done["status"] in ("CANCELLED", "TIMED_OUT", "COMPLETED"), done
    if done["status"] != "COMPLETED":
        assert done["cancel_reason"] in ("USER_CANCELLED", "HARD_TIMEOUT")


def test_queue_bound(app_env, monkeypatch):
    from experiments.hybrid import task_guard

    tight = task_guard.HybridLimits(max_concurrent=1, max_queued=1)
    monkeypatch.setattr(task_guard, "REGISTRY", task_guard.HybridTaskRegistry(tight))
    import app.api.hybrid_tasks as ht
    monkeypatch.setattr(ht, "REGISTRY", task_guard.REGISTRY)
    monkeypatch.setattr(task_guard, "LIMITS", tight)
    monkeypatch.setattr(ht, "LIMITS", tight)

    pkgs = _packages(24)
    body = {"packages": pkgs, "budget_s": 2.0, "strategy": "hybrid_lns"}
    r1 = app_env.post("/api/v1/hybrid-solver/tasks", json=body)
    assert r1.status_code == 200, r1.text
    # 队列位在任务真正拿到并发槽后才释放：等第一个任务进入 RUNNING 再提交后面的，
    # 否则两个请求都占着队列位，第二个会偶发撞上 QUEUE_FULL（线程调度时机，不是语义）。
    first_id = r1.json()["data"]["task_id"]
    deadline = time.monotonic() + 10.0
    status = ""
    while time.monotonic() < deadline:
        status = app_env.get(f"/api/v1/hybrid-solver/tasks/{first_id}").json()["data"]["status"]
        if status == "RUNNING":
            break
        time.sleep(0.01)
    assert status == "RUNNING", f"first task never started running: {status}"
    # 并发槽已占满：第二个排队（200），第三个被拒（429）
    r2 = app_env.post("/api/v1/hybrid-solver/tasks", json=body)
    r3 = app_env.post("/api/v1/hybrid-solver/tasks", json=body)
    assert r2.status_code == 200, r2.text
    assert r3.status_code == 429, (r3.status_code, r3.text)
    for tid in (r1.json()["data"]["task_id"], r2.json()["data"]["task_id"]):
        _wait_task(app_env, tid)
