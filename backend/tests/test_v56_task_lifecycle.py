"""V5.6 / V5.3.1 — complete Hybrid experiment task lifecycle matrix.

Covers creation, real backend phase progress, success, failure, user cancel,
hard timeout, repeated cancel, repeated polling, refresh/restart fallback and
concurrency/queue limits.  No formal V351 Plan is ever written.
"""
from __future__ import annotations

import time

import pytest

from app.models.hybrid_experiment import HybridExperimentRun
from app.models.v351_plan import V351PlanVersion
from experiments.hybrid.datasets import builtin_datasets
from experiments.hybrid import task_guard


def _packages(n: int = 24) -> list[dict]:
    base = builtin_datasets(("mixed_stackable",))["mixed_stackable"]["packages"]
    out, i = [], 0
    while len(out) < n:
        row = dict(base[i % len(base)])
        row["cargo_id"] = f"V56-{len(out)+1:04d}"
        row["package_id"] = row["cargo_id"]
        out.append(row)
        i += 1
    return out


def _submit(app_env, n: int = 24, budget: float = 2.0, seed: int = 1) -> str:
    r = app_env.post("/api/v1/hybrid-solver/tasks", json={
        "packages": _packages(n), "container_code": "40GP",
        "strategy": "hybrid_lns", "budget_s": budget, "seed": seed,
    })
    assert r.status_code == 200, r.text
    return r.json()["data"]["task_id"]


def _wait(app_env, tid: str, timeout: float = 25.0) -> dict:
    end = time.monotonic() + timeout
    seen: list[str] = []
    while time.monotonic() < end:
        r = app_env.get(f"/api/v1/hybrid-solver/tasks/{tid}")
        assert r.status_code == 200, r.text
        d = r.json()["data"]
        if d.get("progress") and d["progress"].get("phase"):
            seen.append(d["progress"]["phase"])
        if d["status"] in ("COMPLETED", "CANCELLED", "TIMED_OUT", "FAILED"):
            d["_seen_phases"] = seen
            return d
        time.sleep(0.04)
    raise AssertionError(f"task {tid} did not finish within {timeout}s")


def test_create_real_progress_and_success(app_env):
    from app.db.session import SessionLocal
    db = SessionLocal()
    before = db.query(V351PlanVersion).count()
    db.close()

    tid = _submit(app_env, n=24, budget=2.0)
    done = _wait(app_env, tid)
    assert done["status"] == "COMPLETED", done
    phases = done["_seen_phases"]
    assert any(p in ("validate_input", "search_init", "validating_candidates", "ranking", "completed")
               for p in phases), phases
    assert done["progress"]["phase"] == "completed"
    assert done["result"]["is_authoritative_plan"] is False
    assert done["result"]["summary"]["placed"] > 0
    assert done["ruleset_snapshot"]["is_authoritative_plan"] is False

    from app.db.experiment import experiment_session_factory
    edb = experiment_session_factory()()
    try:
        row = edb.query(HybridExperimentRun).filter_by(task_id=tid).first()
        assert row is not None and row.status == "COMPLETED"
        assert row.result_file and row.compiled_snapshot is not None
        db = SessionLocal()
        try:
            assert db.query(V351PlanVersion).count() == before
        finally:
            db.close()
    finally:
        edb.close()


def test_failure_is_persisted(app_env, monkeypatch):
    import app.api.hybrid_tasks as ht

    def boom(*args, **kwargs):
        raise RuntimeError("HYBRID_TEST_FAILURE")

    monkeypatch.setattr(ht, "solve_hybrid", boom)
    tid = _submit(app_env, n=24)
    done = _wait(app_env, tid)
    assert done["status"] == "FAILED", done
    assert "HYBRID_TEST_FAILURE" in done["error"]

    from app.db.experiment import experiment_session_factory
    edb = experiment_session_factory()()
    try:
        row = edb.query(HybridExperimentRun).filter_by(task_id=tid).first()
        assert row is not None and row.status == "FAILED"
        assert "HYBRID_TEST_FAILURE" in row.error
    finally:
        edb.close()


def test_user_cancel_and_repeated_cancel(app_env):
    tid = _submit(app_env, n=90, budget=task_guard.LIMITS.max_budget_s)
    end = time.monotonic() + 10.0
    while time.monotonic() < end:
        cur = app_env.get(f"/api/v1/hybrid-solver/tasks/{tid}").json()["data"]
        if cur["status"] == "RUNNING":
            break
        if cur["status"] in ("COMPLETED", "FAILED"):
            pytest.skip(f"task finished before cancel: {cur['status']}")
        time.sleep(0.02)
    c1 = app_env.post(f"/api/v1/hybrid-solver/tasks/{tid}/cancel")
    c2 = app_env.post(f"/api/v1/hybrid-solver/tasks/{tid}/cancel")
    assert c1.status_code == 200 and c2.status_code == 200
    done = _wait(app_env, tid)
    assert done["status"] in ("CANCELLED", "TIMED_OUT"), done
    assert done["cancel_reason"] in ("USER_CANCELLED", "CANCELLED_BEFORE_START", "HARD_TIMEOUT")


def test_hard_timeout_is_observed(app_env, monkeypatch):
    import app.api.hybrid_tasks as ht
    tight = task_guard.HybridLimits(hard_timeout_s=0.25, max_budget_s=5.0,
                                   max_concurrent=2, max_queued=4)
    monkeypatch.setattr(ht, "LIMITS", tight)
    tid = _submit(app_env, n=90, budget=5.0)
    done = _wait(app_env, tid, timeout=20.0)
    assert done["status"] == "TIMED_OUT", done
    assert done["cancel_reason"] == "HARD_TIMEOUT"


def test_repeated_polling_is_stable(app_env):
    tid = _submit(app_env, n=24)
    done = _wait(app_env, tid)
    for _ in range(10):
        r = app_env.get(f"/api/v1/hybrid-solver/tasks/{tid}")
        assert r.status_code == 200
        d = r.json()["data"]
        assert d["status"] == "COMPLETED"
        assert d["task_id"] == tid
        assert d["is_authoritative_plan"] is False


def test_refresh_or_process_restart_falls_back_to_persisted_audit(app_env):
    """In-memory registry is lost on restart; persisted audit row remains queryable.

    This is explicit invalidation (result payload unavailable), NOT fabricated
    cross-process recovery.
    """
    tid = _submit(app_env, n=24)
    done = _wait(app_env, tid)
    assert done["status"] == "COMPLETED"
    # Simulate a fresh process with an empty in-memory registry.
    task_guard.REGISTRY._tasks.pop(tid, None)
    r = app_env.get(f"/api/v1/hybrid-solver/tasks/{tid}")
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["status"] == "COMPLETED"
    assert d["progress"] is None
    assert d["result"] is None
    assert d["result_file"]
    assert d["is_authoritative_plan"] is False
    assert app_env.get("/api/v1/hybrid-solver/tasks/does-not-exist").status_code == 404


def test_concurrency_limit(app_env, monkeypatch):
    tight = task_guard.HybridLimits(max_concurrent=1, max_queued=1,
                                   max_budget_s=5.0, hard_timeout_s=6.0)
    monkeypatch.setattr(task_guard, "REGISTRY", task_guard.HybridTaskRegistry(tight))
    import app.api.hybrid_tasks as ht
    monkeypatch.setattr(ht, "REGISTRY", task_guard.REGISTRY)
    monkeypatch.setattr(ht, "LIMITS", tight)
    first = app_env.post("/api/v1/hybrid-solver/tasks", json={
        "packages": _packages(24), "budget_s": 2.0})
    assert first.status_code == 200, first.text
    first_id = first.json()["data"]["task_id"]
    # 队列位在任务真正拿到并发槽后才释放。等第一个任务进入 RUNNING 再提交第二个，
    # 否则两个请求都在队列里，第二个会撞上"队列已满"而 429——那只是线程调度时机
    # 的偶发失败，不是并发上限语义。
    deadline = time.monotonic() + 10.0
    status = ""
    while time.monotonic() < deadline:
        status = app_env.get(f"/api/v1/hybrid-solver/tasks/{first_id}").json()["data"]["status"]
        if status == "RUNNING":
            break
        time.sleep(0.01)
    assert status == "RUNNING", f"first task never started running: {status}"
    # 并发槽已占满：第二个进队列（200）
    assert app_env.post("/api/v1/hybrid-solver/tasks", json={
        "packages": _packages(24), "budget_s": 2.0}).status_code == 200
    # 队列也满了：第三个被拒绝（429）
    assert app_env.post("/api/v1/hybrid-solver/tasks", json={
        "packages": _packages(24), "budget_s": 2.0}).status_code == 429
