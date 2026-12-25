from datetime import datetime, timezone
from uuid import uuid4
from sqlalchemy import String, Integer, BigInteger, DateTime, ForeignKey, Text, Boolean, Float
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.db.session import Base


def uid() -> str:
    return str(uuid4())


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Customer(Base):
    """A customer workspace, keyed by a unique *normalized* company name.

    The stable identity is the UUID ``id``; the company name may be edited (the
    unique constraint is enforced on ``normalized_name``) without ever breaking
    the links to that customer's files, templates and jobs. Files on disk are
    never organised by company name, so a rename cannot move or orphan them.
    """

    __tablename__ = "customers"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    #: Display name exactly as the user typed it (trimmed).
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    #: Whitespace/case-normalised name; the actual uniqueness key.
    normalized_name: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)
    short_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    aliases_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    contact: Mapped[str | None] = mapped_column(String(255), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    #: Soft delete. NULL = active.
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)


class FileRecord(Base):
    __tablename__ = "files"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    original_name: Mapped[str] = mapped_column(String(255), nullable=False)
    stored_path: Mapped[str] = mapped_column(Text, nullable=False)
    extension: Mapped[str] = mapped_column(String(16), nullable=False)
    detected_type: Mapped[str] = mapped_column(String(32), nullable=False)
    purpose: Mapped[str] = mapped_column(String(16), default="source", nullable=False)
    mime_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="uploaded", nullable=False)
    #: Owning customer. NULL = a legacy/unscoped file uploaded before customer
    #: management existed. Customer isolation is enforced on this column.
    customer_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    #: Free-form business classification (invoice/packing/contract/other/...).
    business_category: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(80), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(36), nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    details_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class LoadingPlan(Base):
    """A saved container-loading proposal, scoped to a customer.

    Stores the source file, container code, the corrected manifest input and the
    canonical plan (placements, validation, balance). A new revision on the same
    business case is a new row rather than overwriting, so prior versions stay
    auditable.
    """

    __tablename__ = "loading_plans"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    customer_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    source_file_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    container_code: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="NOT_ENOUGH_DATA", nullable=False)
    input_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    plan_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    #: V3.0 P2 stable fingerprint of the verified final plan content stored in
    #: ``plan_json``. NULL means a legacy plan saved before the hash existed;
    #: it is reported as MISSING and is never back-filled by rewriting history.
    plan_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    customer_profile_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    customer_profile_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    customer_profile_snapshot_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    #: The conditions this plan was solved with, frozen at save time.  Nullable
    #: so a plan saved before the condition library existed loads under the old
    #: rules instead of being retro-fitted with today's defaults.
    conditions_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: The container positions as solved, frozen at save time.  ``plan_json``
    #: already holds them for a multi-container plan, but keeping the list here
    #: makes "which boxes, with which overrides" answerable without interpreting
    #: a whole plan -- and lets a single-container plan record the slot too.
    #: NULL means the plan was saved before per-slot records existed.
    slots_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class CargoExcelTemplate(Base):
    """Reusable field-mapping profile for a cargo Excel layout.

    A new profile version is inserted instead of overwriting history, so the
    mapping used by an earlier import can always be reproduced.

    ``structure_json`` holds what the layout *is* -- the sheet, the header row,
    the normalised header text above each mapped field and the unit that was
    read there.  Matching against a new workbook is done on those features, not
    on column letters, because a customer who inserts one column shifts every
    letter without changing the report.
    """

    __tablename__ = "cargo_excel_templates"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    customer_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    structure_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    #: Structural features (sheet / header row / per-field header text / units).
    #: Nullable so an older database can be topped up without a rewrite.
    structure_json: Mapped[str | None] = mapped_column(Text, nullable=True, default="{}")
    #: The parse session this version was learned from, when it was learned
    #: rather than typed.  NULL means it was created by hand.
    source_session_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    sheet_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    header_row: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mapping_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    options_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CustomerRuleProfile(Base):
    """Versioned, data-only customer packing profile.

    Every save creates a new version row; old versions stay readable and a
    canonical plan stores the exact profile id/version/snapshot it used.
    """

    __tablename__ = "customer_rule_profiles"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    customer_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    aliases_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    rules_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    defaults_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    objectives_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    validation_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class ContainerDimensionTemplate(Base):
    """A named set of container dimensions an operator reuses.

    A real row, not a browser preference: the same template has to be visible
    from another machine, survive a cleared cache, and be citable from a saved
    scenario.  The base ``container_code`` says which preset the numbers started
    from; the four dimensions say what they became.  The preset itself is never
    touched — a template is a separate object that a slot may choose to wear.
    """

    __tablename__ = "container_dimension_templates"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    customer_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    #: Human label, unique per customer so two templates cannot look identical.
    name: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    #: The preset this template was derived from (20GP/40HC/...), for context.
    container_code: Mapped[str] = mapped_column(String(16), nullable=False)
    #: dry | open_top | reefer | flat_rack
    container_type: Mapped[str] = mapped_column(String(24), default="dry", nullable=False)
    internal_length_mm: Mapped[int] = mapped_column(Integer, nullable=False)
    internal_width_mm: Mapped[int] = mapped_column(Integer, nullable=False)
    internal_height_mm: Mapped[int] = mapped_column(Integer, nullable=False)
    corner_height_mm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    corner_height_is_approximate: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False)
    #: None means "whatever the preset says": a template that only tightens the
    #: dimensions must not silently inherit a different payload rating.
    max_payload_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    floor_load_kg_per_m2: Mapped[float | None] = mapped_column(Float, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class CargoParseSession(Base):
    """One reading of one cargo workbook, and what the operator did with it.

    A parse is not a plan: it is the evidence that a plan was built from.  This
    row keeps that evidence -- the three counts, both volume bases, the weight
    audit, every field the operator changed and every warning they accepted --
    so a later question ("why is this carton 890 kg?") can be answered without
    the workbook and without guessing.

    ``status`` is the confirmation state, not the parser's:
    ``DRAFT`` while the operator is still looking, ``CONFIRMED`` once they
    accepted it and loading was allowed to start.
    """

    __tablename__ = "cargo_parse_sessions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    file_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    file_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    customer_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)

    parser_version: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    #: READY | NEEDS_MAPPING | NEEDS_REVIEW | FAILED -- the parser's own verdict.
    parse_status: Mapped[str] = mapped_column(String(32), nullable=False, default="READY")
    #: UPLOADED | NEEDS_MAPPING | NEEDS_REVIEW | READY | FAILED -- the workbench's
    #: state, decided by the server at the moment the row was written.
    review_state: Mapped[str | None] = mapped_column(String(24), nullable=True)
    #: DRAFT | CONFIRMED -- what the operator has done with it.
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="DRAFT")

    sheet_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    header_row: Mapped[int | None] = mapped_column(Integer, nullable=True)
    structure_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)

    cargo_item_line_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    package_group_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    physical_package_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    item_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)

    net_weight_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    gross_weight_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    planning_mass_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    planning_mass_basis: Mapped[str | None] = mapped_column(String(48), nullable=True)
    source_row_volume_total_m3: Mapped[float | None] = mapped_column(Float, nullable=True)
    physical_package_volume_total_m3: Mapped[float | None] = mapped_column(Float, nullable=True)

    #: The container exactly as the sheet wrote it, and what the operator chose.
    container_raw: Mapped[str | None] = mapped_column(String(120), nullable=True)
    container_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    container_source: Mapped[str] = mapped_column(String(24), nullable=False, default="NOT_FOUND")

    mapping_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    edits_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    acknowledged_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    blocking_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    #: The preview as the workbook produced it.  Kept next to ``preview_json``
    #: (the preview after corrections) so "what the file said" and "what we
    #: agreed to use" stay separately readable after any number of edits.
    base_preview_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    preview_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")

    #: V3.7 P0-6 — the digest a later solve must reproduce, and the exact
    #: packages it was computed over.  Both nullable: rows written before this
    #: existed simply cannot anchor a solve, which is the honest answer rather
    #: than a digest invented after the fact.
    package_digest: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    packages_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    #: V3.7 R2 — the digest that is *currently* valid, and how many recorded
    #: corrections produced it.  The original ``package_digest`` above is never
    #: rewritten: it is what the file said.  These two columns say what we
    #: agreed to use after corrections, so a solve can be checked against the
    #: living value without erasing the evidence that it changed.
    current_digest: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    amendment_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CargoParseAmendment(Base):
    """One operator correction to a parse, recorded append-only.

    Why a table and not a boolean
    -----------------------------
    ``edited_after_parse=true`` on the solve request let the browser *assert*
    that a change was legitimate.  An assertion is not an authorisation.  A
    correction is now a server-side write naming the package, the field, the
    old value, the new value, the reason and the operator, and it recomputes
    the digest — so a plan can cite exactly which corrections produced it.

    The original parse stays untouched in ``cargo_parse_sessions``: history is
    what the file said, not what we decided afterwards.  ``sequence`` orders
    the corrections within one session; ``before_digest``/``resulting_digest``
    make the chain verifiable without replaying every row.
    """

    __tablename__ = "cargo_parse_amendments"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    session_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    package_id: Mapped[str] = mapped_column(String(120), nullable=False)
    #: ``[{"field": "length_mm", "before": 2050, "after": 2000}, ...]``
    changes_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    operator: Mapped[str | None] = mapped_column(String(120), nullable=True)
    before_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resulting_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    #: The full package list after this correction, so the chain can be replayed
    #: and diffed without reconstructing it from a dozen older rows.
    resulting_packages_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class LoadingConditionSet(Base):
    """A named, versioned combination of loading conditions.

    Versioning is append-only, the same rule ``CustomerRuleProfile`` follows and
    for the same reason: a saved scenario cites a condition set by id *and*
    version, so editing "客户 A 紧凑型" must not rewrite what last month's plan
    was built with.  A save therefore inserts the next version instead of
    updating the row in place, and archiving flips ``active`` on every version of
    that name rather than deleting history.

    ``conditions_json`` is a frozen snapshot of the compiled list (id, version,
    type, parameters, scope).  Resolving to the live library at load time would
    let an edited parameter change an old plan silently.
    """

    __tablename__ = "loading_condition_sets"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    #: A label, not an owner: the same set is meant to be reused across
    #: customers who happen to ask for the same packing habits.
    customer_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    conditions_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    #: What the library said about the set when it was saved: conflicts and the
    #: version of each condition.  Kept so a reader can tell whether the silence
    #: was "no conflict found" or "this was never checked".
    validation_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class LabDraft(Base):
    """V4 Phase D7 — persistent 3D-workbench draft, strictly separate from the
    Canonical Plan.

    A lab draft is a *working copy*: it stores every cargo pose, staged state
    and manual-edit history against the Plan it was opened from.  It is NOT a
    formal plan and can never be confirmed into one.  On restore, the recorded
    ``plan_hash``/``revision`` are compared with the live plan; a mismatch is a
    conflict that must be surfaced, never silently applied.

    New table (nullable-only columns) is created by ``Base.metadata.create_all``
    without touching any existing table — no destructive migration, and no
    production-DB migration executed by this change.
    """

    __tablename__ = "lab_drafts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    #: The formal Plan this draft was opened from.  No FK: drafts may outlive a
    #: plan row, and they are never promoted into it.
    plan_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    #: Identity of the plan version the draft was based on.  Conflict check key.
    plan_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    plan_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: Full lab session state (cargo poses, staged, pool, edit history).
    snapshot_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    #: Compact, human-readable label shown in the draft list.
    label: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
