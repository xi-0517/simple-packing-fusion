"""V5.3 stage 2 — server-side resource limits and task lifecycle for Hybrid experiments.

All limits are enforced on the server.  Default values are calibrated from the
existing 125-run benchmark (12-30 packages, 3.0 s budget, P95 2.65 s) and may
be tightened through environment variables, never loosened by the client.
"""
from __future__ import annotations

import contextvars
import os
import threading
import time
import uuid
from dataclasses import dataclass, asdict
from typing import Any, Callable

#: Thread/task-local cooperative cancellation predicate.  Set by the task
#: runner around ``solve_hybrid`` and read from hot solver loops without
#: threading extra parameters through every internal helper.
CANCEL_CHECK: contextvars.ContextVar[Callable[[], bool] | None] = contextvars.ContextVar(
    "hybrid_cancel_check", default=None)


def check_cancelled() -> None:
    """Raise HybridCancelled when the active task was cancelled or timed out."""
    fn = CANCEL_CHECK.get()
    if fn is not None and fn():
        raise HybridCancelled("HYBRID_TASK_CANCELLED_OR_TIMED_OUT")


class HybridCancelled(Exception):
    """Raised when a cooperative cancellation flag is observed by the solver."""


class HybridLimitExceeded(Exception):
    """Raised when a request exceeds a declared resource guard."""


class HybridQueueFull(Exception):
    """Raised when the number of queued experiment tasks is at capacity."""


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, default)))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return max(0.2, float(os.environ.get(name, default)))
    except ValueError:
        return default


@dataclass(frozen=True)
class HybridLimits:
    # Calibrated by limits_calibration_clean.py: 24/30/60/90 packages stay
    # within a 5.0 s budget; 120 packages overran even a 5.0 s budget.
    max_packages: int = _env_int("HYBRID_MAX_PACKAGES", 90)
    max_budget_s: float = _env_float("HYBRID_MAX_BUDGET_S", 5.0)
    hard_timeout_s: float = _env_float("HYBRID_HARD_TIMEOUT_S", 6.0)
    max_top_k: int = _env_int("HYBRID_MAX_TOP_K", 10)
    max_attempts: int = _env_int("HYBRID_MAX_ATTEMPTS", 20)
    max_nodes: int = _env_int("HYBRID_MAX_NODES", 8000)
    max_request_bytes: int = _env_int("HYBRID_MAX_REQUEST_BYTES", 2 * 1024 * 1024)
    max_concurrent: int = _env_int("HYBRID_MAX_CONCURRENT", 2)
    max_queued: int = _env_int("HYBRID_MAX_QUEUED", 4)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


LIMITS = HybridLimits()


def validate_hybrid_request(payload: dict[str, Any], *, body_bytes: int = 0,
                            limits: HybridLimits = LIMITS) -> None:
    """Fail closed on oversized inputs, budgets and search controls."""
    if body_bytes > limits.max_request_bytes:
        raise HybridLimitExceeded(
            f"REQUEST_TOO_LARGE: {body_bytes} > {limits.max_request_bytes} bytes")
    pkgs = payload.get("packages") or []
    if not isinstance(pkgs, list):
        raise HybridLimitExceeded("INVALID_PACKAGES: expected list")
    if len(pkgs) > limits.max_packages:
        raise HybridLimitExceeded(
            f"TOO_MANY_PACKAGES: {len(pkgs)} > {limits.max_packages}")
    budget = float(payload.get("budget_s", 2.0))
    if budget <= 0 or budget > limits.max_budget_s:
        raise HybridLimitExceeded(
            f"BUDGET_OUT_OF_RANGE: {budget} not in (0, {limits.max_budget_s}]")
    for key, cap in (("top_k", limits.max_top_k),
                     ("max_attempts", limits.max_attempts),
                     ("max_nodes", limits.max_nodes)):
        value = payload.get(key)
        if value is not None:
            if not isinstance(value, int) or value < 1 or value > cap:
                raise HybridLimitExceeded(
                    f"{key.upper()}_OUT_OF_RANGE: {value} not in [1, {cap}]")


@dataclass
class HybridTask:
    task_id: str
    created_at: float
    status: str = "QUEUED"          # QUEUED / RUNNING / COMPLETED / TIMED_OUT / CANCELLED / FAILED
    phase: str = "queued"
    progress: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
    cancel_reason: str | None = None
    ruleset_snapshot: dict[str, Any] | None = None
    started_at: float | None = None
    finished_at: float | None = None
    cancel_event: threading.Event = None  # type: ignore[assignment]

    def to_dict(self, *, include_result: bool = True) -> dict[str, Any]:
        d = {
            "task_id": self.task_id,
            "status": self.status,
            "phase": self.phase,
            "progress": self.progress,
            "error": self.error,
            "cancel_reason": self.cancel_reason,
            "ruleset_snapshot": self.ruleset_snapshot,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed_s": round((self.finished_at or time.monotonic()) - self.created_at, 4),
            "is_authoritative_plan": False,
        }
        if include_result:
            d["result"] = self.result
        return d


class HybridTaskRegistry:
    """Bounded concurrency + queue + cooperative cancellation registry.

    Slot accounting rules (fixes the historical ``Semaphore released too many
    times`` defect):

    * ``create()`` reserves one queue position; that reservation is released
      exactly once — either when a slot is acquired, when a queued task is
      cancelled/timed out before starting, or when the submission aborts;
    * a task holds at most one concurrency slot, and ``release()`` is only
      called for a slot that was actually acquired (never for a failure inside
      ``try_acquire``).
    """

    def __init__(self, limits: HybridLimits = LIMITS) -> None:
        self.limits = limits
        self._sem = threading.BoundedSemaphore(limits.max_concurrent)
        self._lock = threading.Lock()
        self._tasks: dict[str, HybridTask] = {}
        self._queue_depth = 0
        self._reservations: set[str] = set()
        self._held_slots: set[str] = set()

    def create(self, *, ruleset_snapshot: dict[str, Any] | None = None) -> HybridTask:
        with self._lock:
            if self._queue_depth >= self.limits.max_queued:
                raise HybridQueueFull(
                    f"QUEUE_FULL: {self._queue_depth} >= {self.limits.max_queued}")
            self._queue_depth += 1
            task = HybridTask(
                task_id=uuid.uuid4().hex[:16],
                created_at=time.monotonic(),
                ruleset_snapshot=ruleset_snapshot,
                cancel_event=threading.Event(),
            )
            self._reservations.add(task.task_id)
            self._tasks[task.task_id] = task
            return task

    def _release_reservation_locked(self, task_id: str) -> None:
        if task_id in self._reservations:
            self._reservations.discard(task_id)
            self._queue_depth = max(0, self._queue_depth - 1)

    def abort_queued(self, task: HybridTask) -> None:
        """Drop a task whose submission failed before its worker thread started."""
        with self._lock:
            self._release_reservation_locked(task.task_id)
            task.status = "FAILED"
            task.phase = "failed"
            task.finished_at = time.monotonic()

    def try_acquire(self, task: HybridTask, *, timeout: float) -> bool:
        """Wait up to ``timeout`` for a slot; on success the task owns one slot."""
        acquired = self._sem.acquire(timeout=timeout)
        if not acquired:
            return False
        with self._lock:
            self._release_reservation_locked(task.task_id)
            self._held_slots.add(task.task_id)
            task.status = "RUNNING"
            task.phase = "starting"
            task.started_at = time.monotonic()
        return True

    def acquire(self, task: HybridTask) -> None:
        """Blocking acquire (kept for tests and synchronous callers)."""
        self._sem.acquire()
        with self._lock:
            self._release_reservation_locked(task.task_id)
            self._held_slots.add(task.task_id)
            task.status = "RUNNING"
            task.phase = "starting"
            task.started_at = time.monotonic()

    def release(self, task_id: str | None = None) -> None:
        """Release a slot exactly once for a task that actually holds one.

        Without ``task_id`` (legacy callers) one held slot is released if any.
        A release for a task that holds no slot is a no-op — never an
        over-release of the bounded semaphore.
        """
        with self._lock:
            if task_id is None:
                if not self._held_slots:
                    return
                task_id = self._held_slots.pop()
            elif task_id in self._held_slots:
                self._held_slots.discard(task_id)
            else:
                return
        self._sem.release()

    def mark_cancelled_before_start(self, task: HybridTask, reason: str) -> None:
        with self._lock:
            self._release_reservation_locked(task.task_id)
            if not task.cancel_event.is_set() and reason == "CANCELLED_BEFORE_START":
                task.cancel_event.set()
            task.status = "TIMED_OUT" if reason == "HARD_TIMEOUT" else "CANCELLED"
            task.phase = task.status.lower()
            task.cancel_reason = reason
            task.finished_at = time.monotonic()

    @property
    def available_slots(self) -> int:
        """Current free slot count (diagnostics / tests only)."""
        return self._sem._value  # noqa: SLF001 - stdlib semaphore has no public probe

    @property
    def queue_depth(self) -> int:
        with self._lock:
            return self._queue_depth

    @property
    def held_slots(self) -> int:
        with self._lock:
            return len(self._held_slots)

    def get(self, task_id: str) -> HybridTask | None:
        with self._lock:
            return self._tasks.get(task_id)

    def list(self, *, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            items = sorted(self._tasks.values(), key=lambda t: t.created_at, reverse=True)[:limit]
            return [t.to_dict(include_result=False) for t in items]

    def cancel(self, task_id: str) -> HybridTask | None:
        task = self.get(task_id)
        if task is None:
            return None
        task.cancel_event.set()
        with self._lock:
            if task.status == "QUEUED" and task_id in self._reservations:
                # The worker loop (if running) observes the flag and finalises
                # the row; the reservation itself is released there or on abort.
                task.cancel_reason = "USER_CANCELLED"
        return task

    def update_progress(self, task: HybridTask, phase: str,
                        details: dict[str, Any] | None = None) -> None:
        with self._lock:
            task.phase = phase
            task.progress = {
                "phase": phase,
                "elapsed_s": round(time.monotonic() - (task.created_at), 4),
                **(details or {}),
            }


REGISTRY = HybridTaskRegistry()


def make_cancel_check(task: HybridTask, deadline: float) -> Callable[[], bool]:
    """Return a predicate that fires on explicit cancel OR hard timeout."""
    def _check() -> bool:
        if task.cancel_event.is_set():
            task.cancel_reason = "USER_CANCELLED"
            return True
        if time.monotonic() > deadline:
            task.cancel_reason = "HARD_TIMEOUT"
            return True
        return False
    return _check
