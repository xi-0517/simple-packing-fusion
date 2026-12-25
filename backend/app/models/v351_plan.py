"""V3.5.1 Gate 5 — append-only professional plan version table.

This is deliberately a NEW table.  It does not alter the existing
``loading_plans`` schema, its historical rows, or any customer rule/profile
record.  Every manual adjustment creates a new immutable version row.
"""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.models.entities import uid, utcnow


class V351PlanVersion(Base):
    """One immutable professional plan version (AUTO/DRAFT/VALIDATED/CONFIRMED/ARCHIVED)."""

    __tablename__ = "v351_plan_versions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    case_key: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    parent_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    state: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    plan_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    previous_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)

    algorithm: Mapped[str | None] = mapped_column(String(120), nullable=True)
    solver_version: Mapped[str | None] = mapped_column(String(60), nullable=True)
    rule_version: Mapped[str | None] = mapped_column(String(120), nullable=True)
    container_version: Mapped[str | None] = mapped_column(String(120), nullable=True)

    snapshot_json: Mapped[str] = mapped_column(Text, nullable=False)
    validation_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    operator: Mapped[str | None] = mapped_column(String(120), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: The lifecycle operation that produced this row (AUTO/DRAFT/VALIDATE/
    #: CONFIRM/ARCHIVE/UNDO/REDO/RESTORE).  NULL = row written before Gate 1.
    #: Undo/redo is decided from this field, never by parsing free-text notes.
    op: Mapped[str | None] = mapped_column(String(16), nullable=True)
    #: Client-supplied idempotency key for a single manual write.  NULL for
    #: automatic rows.  Not unique: a retried request must return the same row
    #: instead of appending a second one, which the service checks explicitly.
    operation_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    # Never derived from status: only evidence-backed plans may set this to True.
    delivery_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class V351ReportExport(Base):
    """VIS-1 Stage 4 — append-only engineering report export record.

    One row per successful PDF export. ``report_version`` increases per
    (plan_id, plan_hash, report_kind); a unique constraint plus a transactional
    max+1 allocation prevents concurrent exports from sharing a version.
    Rows are never updated or deleted.
    """

    __tablename__ = "v351_report_exports"
    __table_args__ = (
        UniqueConstraint("plan_id", "plan_hash", "report_kind", "report_version",
                         name="uq_v351_report_export_version"),
    )

    report_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    plan_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    plan_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    plan_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    report_version: Mapped[int] = mapped_column(Integer, nullable=False)
    report_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    source_snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    validator_result_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    report_payload_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    export_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    template_version: Mapped[str] = mapped_column(String(64), nullable=False)
    report_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    file_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    scene_capture_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Reserved for future multi-plan comparison; NULL in this stage.
    compare_group_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
