"""V5.3 — append-only experiment run records (never a formal V351 Plan).

Registered on ``ExperimentBase`` so the table is created only in the dedicated
experiment database, never in the formal one.
"""
from __future__ import annotations

from sqlalchemy import Boolean, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import JSON

from app.db.experiment import ExperimentBase


class HybridExperimentRun(ExperimentBase):
    """Immutable audit record of one Hybrid 3D experiment execution.

    Stores the exact compiled ruleset snapshot used at run time so later rule
    edits cannot change the meaning of historical experiment results.
    """
    __tablename__ = "hybrid_experiment_runs"

    task_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    finished_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="QUEUED")
    phase: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    cancel_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    ruleset_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ruleset_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    compiled_snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    input_rows_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    constraints_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    summary: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    result_file: Mapped[str | None] = mapped_column(String(255), nullable=True)

    is_authoritative_plan: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
