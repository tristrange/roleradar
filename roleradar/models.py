"""SQLAlchemy entities for the RoleRadar catalog.

Identity follows ADR 0002/0004: a canonical vacancy is a STABLE HANDLE with an
internal ID, and each source occurrence is unique per (source_key,
external_id). Grouping is computed by the shared partition planner
(roleradar.catalog.planner) from supported posting-level evidence plus durable
operator rejections (match_rejections); match_edges store the typed minimal
evidence behind current groups. Absorbed handles stay resolvable through
vacancy_aliases; a group whose lawful content is fully erased leaves a
content-free handle.
"""

from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import Enum as SAEnum

from roleradar.domain import DenmarkEligibility, WorkMode


class Base(DeclarativeBase):
    pass


def str_enum(enum_cls: type[enum.Enum], name: str) -> SAEnum:
    """Store the lowercase values (not the member names) in a VARCHAR column."""
    return SAEnum(
        enum_cls,
        name=name,
        native_enum=False,
        create_constraint=False,
        values_callable=lambda members: [member.value for member in members],
    )


class RunStatus(enum.StrEnum):
    RUNNING = "running"
    FINISHED = "finished"


class RunOutcome(enum.StrEnum):
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"


class VacancyState(enum.StrEnum):
    """Handle state (ADR 0004). ACTIVE groups carry resolved content; a
    CONTENT_FREE handle remains when no lawful source content survives (e.g.
    after required erasure) and resolves as an explicit unavailable result."""

    ACTIVE = "active"
    CONTENT_FREE = "content_free"


class AliasState(enum.StrEnum):
    """Resolution state of an absorbed handle (vacancy_aliases)."""

    RESOLVABLE = "resolvable"
    REVIEW_NEEDED = "review_needed"
    CONTENT_FREE = "content_free"


# Timestamp precision is kept separately so a provider date without a time is
# never presented as a precise instant (ADR 0002 / architecture).


class Vacancy(Base):
    """Stable canonical handle + current catalog projection (ADR 0002/0004).

    The handle ID is never reused and never reassigned: merges keep the
    earliest-created surviving handle, splits restore eligible absorbed
    handles, and absorbed IDs stay resolvable via `vacancy_aliases`. When all
    lawful content is erased the row remains as a CONTENT_FREE handle with
    NULL content fields rather than being deleted.
    """

    __tablename__ = "vacancies"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # NULL only on a content-free handle (no lawful content survives); never
    # an invented placeholder title.
    title: Mapped[str | None] = mapped_column(Text)
    employer_label: Mapped[str | None] = mapped_column(Text)
    location_text: Mapped[str | None] = mapped_column(Text)
    work_mode: Mapped[WorkMode] = mapped_column(
        str_enum(WorkMode, "work_mode"), nullable=False, default=WorkMode.UNKNOWN
    )
    employment_type: Mapped[str | None] = mapped_column(Text)
    # Raw source geography evidence, kept separate from work mode and from any
    # eligibility decision.
    geography_text: Mapped[str | None] = mapped_column(Text)
    denmark_eligibility: Mapped[DenmarkEligibility] = mapped_column(
        str_enum(DenmarkEligibility, "denmark_eligibility"),
        nullable=False,
        default=DenmarkEligibility.UNKNOWN,
    )
    # Deterministic classifier output evidence (roleradar.catalog.geo):
    # which explicit restriction evidence drove the eligibility decision.
    eligibility_evidence: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    # Which occurrence won each resolved field (provenance from the shared
    # resolver): {field: {source_key, external_id, authority_tier, last_observed_at}}.
    field_provenance: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    state: Mapped[VacancyState] = mapped_column(
        str_enum(VacancyState, "vacancy_state"), nullable=False, default=VacancyState.ACTIVE
    )
    # The occurrence that anchors this handle for alias resolution and splits.
    anchor_occurrence_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("source_occurrences.id", ondelete="SET NULL")
    )
    # Canonical first discovery: earliest RoleRadar first observation among
    # members whose evidence may still be retained. Separate from handle
    # creation time (ADR 0004).
    first_discovered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    occurrences: Mapped[list[SourceOccurrence]] = relationship(
        back_populates="vacancy",
        cascade="all, delete-orphan",
        # anchor_occurrence_id is a second FK path to source_occurrences; the
        # membership relationship is explicitly the vacancy_id one.
        foreign_keys="SourceOccurrence.vacancy_id",
    )
    edges: Mapped[list[MatchEdge]] = relationship(
        back_populates="vacancy", cascade="all, delete-orphan"
    )


class SourceOccurrence(Base):
    """One listing in one provider namespace. Unique per (source_key, external_id)."""

    __tablename__ = "source_occurrences"
    __table_args__ = (
        UniqueConstraint("source_key", "external_id", name="uq_source_occurrence"),
        Index("ix_source_occurrence_vacancy", "vacancy_id"),
        # Lookup indexes for deterministic cross-source matching.
        Index("ix_source_occurrence_listing_url", "listing_url"),
        Index("ix_source_occurrence_upstream", "upstream_source", "upstream_external_id"),
        CheckConstraint(
            "published_at_precision IN ('second', 'day') OR published_at_precision IS NULL",
            name="ck_occurrence_published_precision",
        ),
        CheckConstraint(
            "expires_at_precision IN ('second', 'day') OR expires_at_precision IS NULL",
            name="ck_occurrence_expires_precision",
        ),
        CheckConstraint(
            "published_at IS NOT NULL OR published_at_precision IS NULL",
            name="ck_occurrence_published_pair",
        ),
        CheckConstraint(
            "expires_at IS NOT NULL OR expires_at_precision IS NULL",
            name="ck_occurrence_expires_pair",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source_key: Mapped[str] = mapped_column(String(50), nullable=False)
    external_id: Mapped[str] = mapped_column(Text, nullable=False)
    vacancy_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("vacancies.id", ondelete="CASCADE"), nullable=False
    )

    # Provider claims as observed.
    title: Mapped[str] = mapped_column(Text, nullable=False)
    employer_label: Mapped[str | None] = mapped_column(Text)
    location_text: Mapped[str | None] = mapped_column(Text)
    work_mode: Mapped[WorkMode] = mapped_column(
        str_enum(WorkMode, "work_mode"), nullable=False, default=WorkMode.UNKNOWN
    )
    employment_type: Mapped[str | None] = mapped_column(Text)
    geography_text: Mapped[str | None] = mapped_column(Text)
    # Structured geography evidence stated explicitly by the provider (claims,
    # not inferred): permitted candidate locations and timezone restrictions.
    candidate_locations: Mapped[list[str] | None] = mapped_column(JSONB)
    timezone_restrictions: Mapped[list[str] | None] = mapped_column(JSONB)
    # Field-resolution authority of this source (config per source; lower wins).
    authority_tier: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    # Upstream provenance where the provider exposes it (e.g. Freehire `source`
    # and `external_id`). These are claims, not identity.
    upstream_source: Mapped[str | None] = mapped_column(Text)
    upstream_external_id: Mapped[str | None] = mapped_column(Text)

    # Provider links with their original meanings. Listing URL is the public
    # listing; apply URL is where applications go. Redirects stay opaque.
    listing_url: Mapped[str | None] = mapped_column(Text)
    apply_url: Mapped[str | None] = mapped_column(Text)

    # Provider publication / expiry data, distinct from RoleRadar observations.
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_at_precision: Mapped[str | None] = mapped_column(String(10))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at_precision: Mapped[str | None] = mapped_column(String(10))

    # RoleRadar observation times. First observation is immutable; verification
    # is not performed in M01 and stays NULL.
    first_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    vacancy: Mapped[Vacancy] = relationship(back_populates="occurrences", foreign_keys=[vacancy_id])


def canonical_pair(
    a_source: str, a_external_id: str, b_source: str, b_external_id: str
) -> tuple[tuple[str, str], tuple[str, str]]:
    """Order an unordered occurrence endpoint pair canonically (stable keys)."""
    first = (a_source, a_external_id)
    second = (b_source, b_external_id)
    return (first, second) if first <= second else (second, first)


class MatchEdge(Base):
    """Typed minimal evidence behind one accepted identity link (ADR 0004).

    Endpoints are explicit occurrence keys (source_key, external_id) on BOTH
    sides, stored canonically ordered, so evidence survives even when only one
    endpoint still has a row (e.g. after removal) and can be reviewed or
    scrubbed precisely. `rule`/`rule_version` name the evidence rule that
    produced the link; `evidence` holds only the minimal typed payload (never
    snapshots, never restricted content, never URL-shaped IDs from
    required-erasure sources).
    """

    __tablename__ = "match_edges"
    __table_args__ = (
        UniqueConstraint(
            "vacancy_id",
            "a_source",
            "a_external_id",
            "b_source",
            "b_external_id",
            "rule",
            name="uq_match_edge",
        ),
        Index("ix_match_edge_vacancy", "vacancy_id"),
        Index("ix_match_edge_a", "a_source", "a_external_id"),
        Index("ix_match_edge_b", "b_source", "b_external_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    vacancy_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("vacancies.id", ondelete="CASCADE"), nullable=False
    )
    a_source: Mapped[str] = mapped_column(String(50), nullable=False)
    a_external_id: Mapped[str] = mapped_column(Text, nullable=False)
    b_source: Mapped[str] = mapped_column(String(50), nullable=False)
    b_external_id: Mapped[str] = mapped_column(Text, nullable=False)
    rule: Mapped[str] = mapped_column(String(50), nullable=False)
    rule_version: Mapped[str] = mapped_column(String(20), nullable=False)
    evidence: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    vacancy: Mapped[Vacancy] = relationship(back_populates="edges")


class MatchRejection(Base):
    """A durable operator rejection of one unordered occurrence pair (ADR 0004).

    Blocks future automated reconciliation, page replay, and links through
    newly ingested members, including transitive bridges: a component that
    still connects both ends of a rejection abstains. `kind` distinguishes a
    single pair rejection from the cross-pairs recorded by a reviewed two-way
    partition correction. Endpoints are opaque local references; required-
    erasure sources have no permitted durable key, so their automatic matching
    is disabled instead (config `auto_match = false`) and any URL-shaped
    endpoint rows are scrubbed on removal.
    """

    __tablename__ = "match_rejections"
    __table_args__ = (
        UniqueConstraint(
            "a_source", "a_external_id", "b_source", "b_external_id", name="uq_match_rejection_pair"
        ),
        Index("ix_match_rejection_a", "a_source", "a_external_id"),
        Index("ix_match_rejection_b", "b_source", "b_external_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    a_source: Mapped[str] = mapped_column(String(50), nullable=False)
    a_external_id: Mapped[str] = mapped_column(Text, nullable=False)
    b_source: Mapped[str] = mapped_column(String(50), nullable=False)
    b_external_id: Mapped[str] = mapped_column(Text, nullable=False)
    # "pair" = single rejected relationship; "partition" = one cross-pair of a
    # reviewed two-way split.
    kind: Mapped[str] = mapped_column(String(20), nullable=False, default="pair")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class VacancyAlias(Base):
    """An absorbed vacancy handle that stays resolvable (ADR 0004).

    `old_vacancy_id` is never reused. Resolution follows the anchor occurrence
    when it survives; when the anchor was erased the handle resolves to its
    current vacancy if that is content-free, otherwise it is review-needed.
    """

    __tablename__ = "vacancy_aliases"

    old_vacancy_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    current_vacancy_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("vacancies.id", ondelete="SET NULL")
    )
    anchor_occurrence_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("source_occurrences.id", ondelete="SET NULL")
    )
    state: Mapped[str] = mapped_column(
        String(20), nullable=False, default=AliasState.RESOLVABLE.value
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class IngestionRun(Base):
    """One ingestion invocation: scope, outcome, counters, and a safe failure summary."""

    __tablename__ = "ingestion_runs"
    __table_args__ = (Index("ix_ingestion_run_source_started", "source_key", "started_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source_key: Mapped[str] = mapped_column(String(50), nullable=False)
    # Search filters and pagination bounds are run data, not occurrence identity.
    scope: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    status: Mapped[RunStatus] = mapped_column(
        str_enum(RunStatus, "run_status"), nullable=False, default=RunStatus.RUNNING
    )
    outcome: Mapped[RunOutcome | None] = mapped_column(str_enum(RunOutcome, "run_outcome"))
    stop_reason: Mapped[str | None] = mapped_column(String(50))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    elapsed_ms: Mapped[int | None] = mapped_column(Integer)
    max_pages: Mapped[int] = mapped_column(Integer, nullable=False)
    page_size: Mapped[int] = mapped_column(Integer, nullable=False)
    pages_committed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rows_seen: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rows_rejected: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rows_inserted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rows_updated: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Provider-content removals performed by retention enforcement at the end
    # of this run (see roleradar.catalog.retention).
    retention_removed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Sanitized failure summary: error kind and safe reason only, never payloads.
    failure_summary: Mapped[str | None] = mapped_column(Text)


class ProviderRequest(Base):
    """One provider request in the persistent request ledger (M02D).

    Every request a source makes is recorded here, so source-level request
    limits (minimum interval and rolling window caps) are enforced across
    separate ingestion invocations, not only within one run. Rows are
    operational metadata only — no payloads — and are pruned once older than
    any configured window plus a margin.
    """

    __tablename__ = "provider_requests"
    __table_args__ = (Index("ix_provider_request_source_time", "source_key", "requested_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source_key: Mapped[str] = mapped_column(String(50), nullable=False)
    host: Mapped[str | None] = mapped_column(Text)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class OccurrenceRemoval(Base):
    """Allowlisted audit record of one provider-content removal (ADR 0004).

    Carries ONLY the permitted operational metadata: source namespace,
    operation time, reason code, and counts. Never identifiers, links, URLs,
    provider timestamps, evidence JSON, or snapshots — required-erasure
    content (e.g. Himalayas URL-shaped external IDs) must not survive here.
    Removal is provider-content removal, never canonical closure.
    """

    __tablename__ = "occurrence_removals"
    __table_args__ = (Index("ix_occurrence_removal_source_time", "source_key", "removed_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source_key: Mapped[str] = mapped_column(String(50), nullable=False)
    reason: Mapped[str] = mapped_column(String(50), nullable=False)
    occurrences_removed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Vacancies that lost their last occurrence and became content-free handles.
    vacancies_emptied: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    match_edges_removed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rejections_scrubbed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    removed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
