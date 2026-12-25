"""Additive idempotency receipt table for atomic draft-batch commits."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.models.entities import utcnow


class DraftBatchReceipt(Base):
    __tablename__ = "draft_batch_receipts"
    __table_args__ = (
        UniqueConstraint("case_key", "operation_id", name="uq_draft_batch_case_op"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    case_key: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    operation_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    request_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    plan_id: Mapped[str] = mapped_column(String(36), nullable=False)
    plan_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
