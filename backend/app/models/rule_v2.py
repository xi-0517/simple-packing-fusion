"""CR-01 — Rule Center V2 and Composite Loading Unit persistence.

The tables here are additive: existing V3.5.1 plan rows, rule-centre (V4.4)
rows and customer profiles are never altered.  All version history tables are
append-only.

Design references
-----------------
* Rule Center V2: six rule domains, four severities (HARD / CONDITIONAL / SOFT /
  ADVISORY), five lifecycle states, full provenance metadata, expert knowledge
  library with explicit review, and case feedback that can only raise
  suggestions (never mutate active rules).
* Composite Loading Unit: CargoType (SKU) -> CargoInstance (each physical piece)
  -> CompositeUnit (VIRTUAL_GROUP | UNITIZED_LOAD); SKU_BATCH is an input-layer
  grouping recorded in CompositeBatch and never pretends the pieces are one
  physical unit.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean, DateTime, Float, Integer, String, Text, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.models.entities import utcnow, uid


# ---------------------------------------------------------------------------
# Rule Center V2
# ---------------------------------------------------------------------------

class Rc2Rule(Base):
    """Append-only rule versions.  (rule_id, rule_version) is unique."""

    __tablename__ = "rc2_rules"
    __table_args__ = (UniqueConstraint("rule_id", "rule_version", name="uq_rc2_rule_version"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    rule_id: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    rule_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    rule_name: Mapped[str] = mapped_column(String(255), nullable=False)
    rule_domain: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="DRAFT")
    applicability_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    preconditions_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    parameters_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    definition_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    source_type: Mapped[str] = mapped_column(String(40), nullable=False, default="UNSPECIFIED")
    source_reference: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    evidence_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    jurisdiction: Mapped[str | None] = mapped_column(String(120), nullable=True)
    customer_scope: Mapped[str | None] = mapped_column(String(120), nullable=True)
    effective_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    effective_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approval_status: Mapped[str] = mapped_column(String(24), nullable=False, default="UNAPPROVED")
    override_policy_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    implementation_status: Mapped[str] = mapped_column(String(24), nullable=False, default="IMPLEMENTED")
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Rc2RuleSnapshot(Base):
    """Immutable evaluated snapshot (selected rules, outputs, conflicts, unknowns)."""

    __tablename__ = "rc2_rule_snapshots"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="OK")
    container_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    customer_scope: Mapped[str | None] = mapped_column(String(120), nullable=True)
    packages_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    rule_refs_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    outputs_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    conflicts_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    unknowns_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Rc2ExpertEntry(Base):
    """Expert-knowledge entry.  Never auto-promoted to a HARD rule."""

    __tablename__ = "rc2_expert_entries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    cargo_types_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    scenario: Mapped[str] = mapped_column(Text, nullable=False, default="")
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    recommended_action: Mapped[str] = mapped_column(Text, nullable=False, default="")
    success_cases_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    failure_cases_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    evidence_refs_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="DRAFT")
    severity_hint: Mapped[str] = mapped_column(String(16), nullable=False, default="ADVISORY")
    confirmed_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class Rc2CaseRecord(Base):
    """Historical packing case feedback (original vs final, edits, verdicts)."""

    __tablename__ = "rc2_case_records"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    case_key: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    source: Mapped[str] = mapped_column(String(80), nullable=False, default="MANUAL")
    original_plan_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    final_plan_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    manual_changes_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    unplaced_reasons_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    triggered_rules_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    validator_result_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    user_feedback: Mapped[str | None] = mapped_column(Text, nullable=True)
    verification_status: Mapped[str] = mapped_column(String(24), nullable=False, default="UNVERIFIED")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Rc2ExpertSuggestion(Base):
    """Pending review suggestion derived from a case (never an active rule)."""

    __tablename__ = "rc2_expert_suggestions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    case_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    evidence_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING_REVIEW")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


# ---------------------------------------------------------------------------
# Composite Loading Unit
# ---------------------------------------------------------------------------

class CargoType(Base):
    """SKU-level shared attributes of identical cargo."""

    __tablename__ = "cargo_types"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    sku_code: Mapped[str] = mapped_column(String(120), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    length_mm: Mapped[float] = mapped_column(Float, nullable=False)
    width_mm: Mapped[float] = mapped_column(Float, nullable=False)
    height_mm: Mapped[float] = mapped_column(Float, nullable=False)
    unit_weight_kg: Mapped[float] = mapped_column(Float, nullable=False)
    packaging_type: Mapped[str | None] = mapped_column(String(80), nullable=True)
    can_rotate_90: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    orientation_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    stackable: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    stackable_known: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    max_stack_layers: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_top_load_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    top_load_bearing_known: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    fragile: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    moisture_sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    attributes_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class CompositeBatch(Base):
    """SKU_BATCH — input-layer grouping of same-SKU quantity (not physical)."""

    __tablename__ = "composite_batches"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    cargo_type_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    batch_code: Mapped[str] = mapped_column(String(120), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    total_weight_kg: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CargoInstance(Base):
    """One physical piece; keeps its own id, coordinates and status forever."""

    __tablename__ = "cargo_instances"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    cargo_type_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    batch_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    cargo_id: Mapped[str] = mapped_column(String(120), nullable=False, unique=True, index=True)
    instance_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    length_mm: Mapped[float] = mapped_column(Float, nullable=False)
    width_mm: Mapped[float] = mapped_column(Float, nullable=False)
    height_mm: Mapped[float] = mapped_column(Float, nullable=False)
    weight_kg: Mapped[float] = mapped_column(Float, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="ACTIVE")
    composite_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CompositeUnit(Base):
    """Virtual group or unitized load; current pointer + append-only versions."""

    __tablename__ = "composite_units"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    composite_kind: Mapped[str] = mapped_column(String(24), nullable=False)  # VIRTUAL_GROUP | UNITIZED_LOAD
    batch_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    layout_spec_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    members_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    envelope_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    total_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_weight_kg: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    unitized_spec_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    plan_ref: Mapped[str | None] = mapped_column(String(80), nullable=True)
    current_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    current_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="ACTIVE")
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class CompositeUnitVersion(Base):
    """Append-only immutable content of a composite (one row per version)."""

    __tablename__ = "composite_unit_versions"
    __table_args__ = (
        UniqueConstraint("composite_id", "version", name="uq_composite_version"),
        UniqueConstraint("composite_id", "operation_id", name="uq_composite_operation"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    composite_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    content_json: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    operation_id: Mapped[str] = mapped_column(String(120), nullable=False)
    operator: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CompositeOperation(Base):
    """Idempotent record of applied composite operations (failed ops write nothing)."""

    __tablename__ = "composite_operations"
    __table_args__ = (
        UniqueConstraint("composite_id", "operation_id", name="uq_composite_op_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    composite_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    operation_id: Mapped[str] = mapped_column(String(120), nullable=False)
    op_type: Mapped[str] = mapped_column(String(32), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expected_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="APPLIED")
    result_version: Mapped[int] = mapped_column(Integer, nullable=False)
    result_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
