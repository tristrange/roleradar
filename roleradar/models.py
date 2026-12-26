"""SQLAlchemy entities for the RoleRadar catalog.

Identity follows ADR 0002/0004: a canonical vacancy is a STABLE HANDLE with an
internal ID, and each source occurrence is unique per (source_key,
external_id). Grouping is computed by the shared partition planner
(roleradar.catalog.planner) from supported posting-level evidence plus durable
operator rejections (match_rejections); match_edges store the typed minimal
evidence behind current groups. Absorbed handles stay resolvable through
vacancy_aliases; a group whose lawful content is fully erased leaves a
content-free handle.

Availability (ADR 0005, M03B) keeps typed LATEST facts per occurrence (direct
listing status with separate local receipt / provider response / effective
evidence times, attempt health, validated complete-board omission and
unlisting facts with their proving run) plus a trusted board coverage
baseline, explicit vacancy-level closure facts, and a durable per-source
policy store so retention survives configuration changes. Listing-level
status is never canonical closure of the underlying vacancy.
"""

from __future__ import annotations

import enum
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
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


class ListingStatus(enum.StrEnum):
    """Latest direct listing-status result (ADR 0005, M03B).

    This is a LISTING-level fact about one provider listing (e.g. Jobicy's
    batch status), never a confirmed closure of the underlying vacancy.
    """

    ACTIVE = "active"
    CLOSED = "closed"
    UNKNOWN = "unknown"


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
        # M03B: oldest-attempt-first status recheck selection per source.
        Index("ix_source_occurrence_status_attempt", "source_key", "last_status_attempt_at"),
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

    # --- M03B occurrence-level availability evidence (ADR 0005) ---
    # Latest direct listing-status result for THIS occurrence, kept separate
    # from ordinary feed sightings. `last_status_at` is the local receipt time;
    # `status_response_at` is the provider-stated response time (e.g. Jobicy
    # `checkedAt`); `status_evidence_at` is the effective evidence time (the
    # earlier of a valid provider response time and local receipt minus the
    # reported HTTP cache age). Older facts for the same ID are ignored on
    # write; equally current conflicting statuses become `unknown` (recheck).
    last_status: Mapped[ListingStatus | None] = mapped_column(
        str_enum(ListingStatus, "listing_status")
    )
    last_status_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status_response_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status_evidence_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Attempt health only: a failed request never changes `last_status`.
    last_status_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_status_attempt_outcome: Mapped[str | None] = mapped_column(String(50))
    # Validated complete-board omission (with the run that proved it) and
    # present-but-unlisted facts. A newer authoritative board presence clears
    # them at write time. Neither is canonical closure.
    missing_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    missing_run_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("ingestion_runs.id", ondelete="SET NULL")
    )
    unlisted_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    unlisted_run_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("ingestion_runs.id", ondelete="SET NULL")
    )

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
    # M03B lifecycle counters, kept SEPARATE from discovery-run denominators:
    # status verification batches committed in this run, IDs checked, and
    # failed batch attempts (a status failure never fails the feed pages).
    status_batches: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status_ids_checked: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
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
    __table_args__ = (
        Index("ix_provider_request_source_time", "source_key", "requested_at"),
        # M03B: shared provider/host request-limit groups share one rolling
        # window across every member source and endpoint (e.g. Jobicy feed +
        # status, or multiple Ashby tenants on one posting API host).
        Index("ix_provider_request_group_time", "group_key", "requested_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source_key: Mapped[str] = mapped_column(String(50), nullable=False)
    host: Mapped[str | None] = mapped_column(Text)
    # Configured request-group scope of this request, when the called host
    # belongs to a `[[request_groups]]` entry. NULL keeps the source-level
    # scope only. Migration 0005 backfills pre-upgrade rows by host so they
    # are charged to their group while still inside an active window.
    group_key: Mapped[str | None] = mapped_column(String(50))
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


class BoardCoverage(Base):
    """Trusted coverage baseline for one complete-board source (ADR 0005, M03B).

    A snapshot negative (a previously known posting absent from a validated
    complete board) is only accepted against the LAST TRUSTED raw membership
    (listed + present-but-unlisted IDs). Suspicious snapshots — an empty
    response for a formerly populated board, a nonempty snapshot losing more
    than half of the trusted raw count, schema drift or wrong-tenant evidence —
    are QUARANTINED: they update no baseline, apply no omission/unlisting
    facts and ingest no rows; their counts stay visible here for review.
    Coverage updates and their negative transitions commit atomically with the
    page write that proved them.
    """

    __tablename__ = "board_coverage"

    source_key: Mapped[str] = mapped_column(String(50), primary_key=True)
    # Last trusted raw membership (sorted usable IDs, listed + unlisted).
    trusted_raw_ids: Mapped[list[str] | None] = mapped_column(JSONB)
    trusted_raw_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    trusted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    trusted_run_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("ingestion_runs.id", ondelete="SET NULL")
    )
    # Latest snapshot attempt, validated or quarantined (counts stay visible).
    last_snapshot_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_snapshot_run_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("ingestion_runs.id", ondelete="SET NULL")
    )
    last_snapshot_raw_count: Mapped[int | None] = mapped_column(Integer)
    last_snapshot_listed_count: Mapped[int | None] = mapped_column(Integer)
    last_snapshot_unlisted_count: Mapped[int | None] = mapped_column(Integer)
    last_snapshot_rejected_count: Mapped[int | None] = mapped_column(Integer)
    # "validated" | "quarantined_empty" | "quarantined_shrink" | "quarantined_drift"
    last_snapshot_outcome: Mapped[str | None] = mapped_column(String(50))
    quarantine_reason: Mapped[str | None] = mapped_column(String(100))
    quarantined_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class VacancyClosureFact(Base):
    """Typed explicit closure signal about the UNDERLYING vacancy (ADR 0005).

    Reserved for authoritative vacancy-level closure: a fresh fact with no
    conflicting fresh active evidence confirms canonical closure; a conflict
    projects recheck. The M03 production adapters supply no such signal, so
    this path is exercised with synthetic verified evidence only. Listing-
    level closed/expired statuses never write here.
    """

    __tablename__ = "vacancy_closure_facts"
    __table_args__ = (Index("ix_vacancy_closure_fact_vacancy", "vacancy_id", "received_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    vacancy_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("vacancies.id", ondelete="CASCADE"), nullable=False
    )
    # Attesting source namespace and evidence rule (typed, minimal).
    source_key: Mapped[str] = mapped_column(String(50), nullable=False)
    rule: Mapped[str] = mapped_column(String(50), nullable=False)
    # Provider-stated time of the closure signal and the local receipt time,
    # kept separate (ADR 0005).
    attested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SourcePolicy(Base):
    """Durable per-source policy store (M03B follow-up, ADR 0004).

    Retention obligations must remain enforceable for already-stored
    occurrences even when a source is DISABLED or REMOVED from the current
    configuration, so the active policy is persisted here on every writer pass
    and read back by retention enforcement and the read-time visibility
    constraint. Never carries provider content — policy flags only.
    """

    __tablename__ = "source_policies"

    source_key: Mapped[str] = mapped_column(String(50), primary_key=True)
    # Allowlisted policy payload, e.g. {"remove_expired": true}.
    policy: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BoardBinding(Base):
    """Durable immutable board binding of one populated namespace (ADR 0006, M04A).

    The typed config registry ([[employers]] / [[boards]]) resolves adapter
    endpoints, catalog identity and policy references; this table persists the
    binding of every namespace that has collected data so a future config edit
    cannot attach existing occurrences or ledger history to another board.
    `populated` is set once the namespace has occurrences, runs or coverage;
    from then on the (vendor, endpoint_family, region, tenant, site_selector)
    tuple is immutable — a conflicting config raises before any provider
    request or catalog mutation. `binding` carries only public, non-secret
    board metadata: never vacancy URLs, posting IDs or raw provider content.
    """

    __tablename__ = "board_bindings"
    __table_args__ = (
        UniqueConstraint(
            "vendor",
            "endpoint_family",
            "region",
            "tenant",
            "site_selector",
            name="uq_board_identity",
        ),
    )

    namespace: Mapped[str] = mapped_column(String(50), primary_key=True)
    employer_key: Mapped[str] = mapped_column(String(50), nullable=False)
    vendor: Mapped[str] = mapped_column(String(20), nullable=False)
    endpoint_family: Mapped[str] = mapped_column(String(30), nullable=False)
    region: Mapped[str] = mapped_column(String(20), nullable=False)
    tenant: Mapped[str] = mapped_column(String(100), nullable=False)
    site_selector: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    binding: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    rule_version: Mapped[str] = mapped_column(String(20), nullable=False)
    populated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    bound_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DecisionState(enum.StrEnum):
    """Personal decision state (ADR 0008, M07A). An absent decision row means
    unreviewed; there is no persisted "unreviewed" state."""

    SAVED = "saved"
    DISMISSED = "dismissed"


class VacancyDecision(Base):
    """One personal decision on a retained vacancy (ADR 0008, M07A).

    One row per decision: a unique never-reused ID, a state of `saved` or
    `dismissed` (database constraint), the UTC decision time, the original
    RoleRadar vacancy HANDLE as requested, and the internal occurrence ID
    captured at decision time. The handle is a polymorphic reference (active,
    content-free or aliased handle), so it deliberately has NO foreign key to
    `vacancies` — a merge deletes the absorbed handle row and leaves an alias,
    which would break such a key. It is validated when the decision is created.

    The captured occurrence is the only basis for automatically following the
    decision to a current group; its pointer is cleared (ON DELETE SET NULL)
    in the same transaction as the retention purge that erases the occurrence.
    No title, employer, provider identifier, URL, description, rank,
    eligibility or availability is ever stored here — user-owned decision
    data stays separate from provider-owned content.
    """

    __tablename__ = "vacancy_decisions"
    __table_args__ = (
        CheckConstraint("state IN ('saved', 'dismissed')", name="ck_vacancy_decision_state"),
        Index("ix_vacancy_decision_vacancy", "vacancy_id"),
        Index("ix_vacancy_decision_occurrence", "occurrence_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    state: Mapped[str] = mapped_column(String(20), nullable=False)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Original requested handle (polymorphic: active / content-free / alias).
    vacancy_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Captured occurrence anchor; NULL after the anchoring occurrence was
    # erased (the decision then stays as a detached reference).
    occurrence_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("source_occurrences.id", ondelete="SET NULL")
    )


class LiveEmbargo(Base):
    """Durable, sanitized provider-enforced embargo (M04F, ADR 0007 C).

    A provider `Retry-After` (HTTP 429) on a live lookup scope is persisted so
    it survives an app restart: only the configured scope key (shared request
    group name, host, or source key) and the ABSOLUTE UTC expiry are stored —
    never response strings, posting IDs, query text or cursors. One row per
    scope; `record` keeps the LATEST ACTIVE expiry. Checked under the same
    writer lock on every path sharing the scope (live lookup, live search,
    ingestion preflight, the `probe-mcp` diagnostic); rows are pruned once
    expired. Read/write failures fail closed (the scope is treated as
    embargoed and no dispatch happens unaccounted).
    """

    __tablename__ = "live_embargoes"

    scope_key: Mapped[str] = mapped_column(String(100), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


# ---------------------------------------------------------------------------
# M07B application workspace (ADR 0010, migration 0009)
# ---------------------------------------------------------------------------


class ApplicationStatus(enum.StrEnum):
    """Current application status (ADR 0010).

    `preparing` is the only status with an editable draft. `applied` is
    reached ONLY on explicit owner confirmation; the submitted statuses
    (`applied`, `interview`, `offer`, `rejected`, `withdrawn`) accept explicit
    correction among themselves but never regress to `preparing`.
    """

    PREPARING = "preparing"
    APPLIED = "applied"
    INTERVIEW = "interview"
    OFFER = "offer"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"


SUBMITTED_STATUSES: frozenset[ApplicationStatus] = frozenset(
    {
        ApplicationStatus.APPLIED,
        ApplicationStatus.INTERVIEW,
        ApplicationStatus.OFFER,
        ApplicationStatus.REJECTED,
        ApplicationStatus.WITHDRAWN,
    }
)


class DraftProgress(enum.StrEnum):
    """The four workspace steps (task 12 layout). Profile setup is a SEPARATE
    workspace root, not a draft step — progress tracks only the application
    steps: fit, cv, letter, apply. NULL means not started."""

    FIT = "fit"
    CV = "cv"
    LETTER = "letter"
    APPLY = "apply"


class CareerProfile(Base):
    """The SINGLETON editable master profile (ADR 0010, migration 0009).

    One row (CHECK id = 1) holds only the owner's independently authored
    material: display name, contact lines, summary, and the ordered
    education / experience / skill facts as JSONB documents whose entries
    carry server-assigned stable `fact_id` values. `revision` is the
    optimistic concurrency token incremented on every write; `cleared_at`
    records an explicit confirmed clear (content nulled in the same
    revisioned write). Drafts capture INDEPENDENT snapshots of selected
    facts, so later profile edits or a clear never alter submitted documents.
    No catalog field (title, employer, URL, provider ID, inferred skill) is
    ever stored here.
    """

    __tablename__ = "career_profile"
    __table_args__ = (CheckConstraint("id = 1", name="ck_career_profile_singleton"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    display_name: Mapped[str | None] = mapped_column(Text)
    contact_email: Mapped[str | None] = mapped_column(Text)
    contact_phone: Mapped[str | None] = mapped_column(Text)
    summary: Mapped[str | None] = mapped_column(Text)
    # Ordered fact documents: lists of entries each with a stable `fact_id`.
    education: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False, default=list)
    experience: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False, default=list)
    # Skills are first-class facts with stable server-assigned `fact_id`s, like
    # education/experience: a list of {"fact_id": str, "name": str} objects, so
    # drafts select skills by stable ID and the selection round-trips.
    skills: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    cleared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Application(Base):
    """The independent application aggregate (ADR 0010, migration 0009).

    Keyed by its own stable private ID — never by a catalog identity.
    `target_handle` is the originally requested retained vacancy HANDLE: a
    polymorphic reference (active, content-free or aliased) with deliberately
    NO foreign key to `vacancies`, exactly like `vacancy_decisions`
    (ADR 0008) — a merge deletes the absorbed handle row and leaves a
    `vacancy_aliases` row. `anchor_occurrence_id` is the captured occurrence
    anchor, the ONLY basis for automatically following this record to a
    current group; it is an indexed nullable FK with ON DELETE SET NULL, so a
    retention purge or required erasure clears the pointer in the same
    transaction WITHOUT cascading loss of the owner's personal record
    (ADR 0004/0007). When the anchor is gone the record stays as a private
    unlinked entry: notes, reminder date, status history and the draft
    snapshot survive; no catalog content or link is retained or shown.

    One application per unambiguous resolved target is enforced at CREATION
    time under the writer lock (transaction-level uniqueness), never by a
    database constraint: a later merge can legitimately make two records
    resolve to the same current vacancy, and both stay independently visible.
    `notes` and `reminder_date` (date-only, no notifications) remain editable
    in every status.
    """

    __tablename__ = "applications"
    __table_args__ = (
        CheckConstraint(
            "status IN ('preparing', 'applied', 'interview', 'offer', 'rejected', 'withdrawn')",
            name="ck_application_status",
        ),
        Index("ix_applications_anchor", "anchor_occurrence_id"),
        Index("ix_applications_status", "status"),
        Index("ix_applications_updated", "updated_at", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    status_updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Originally requested handle (polymorphic: active / content-free / alias).
    target_handle: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Captured occurrence anchor; NULL after the anchoring occurrence was
    # erased (the record then stays as a detached private entry).
    anchor_occurrence_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("source_occurrences.id", ondelete="SET NULL")
    )
    identity_captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    reminder_date: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    draft: Mapped[ApplicationDraft | None] = relationship(
        back_populates="application", cascade="all, delete-orphan", uselist=False
    )
    status_events: Mapped[list[ApplicationStatusEvent]] = relationship(
        back_populates="application",
        cascade="all, delete-orphan",
        order_by="ApplicationStatusEvent.recorded_at, ApplicationStatusEvent.id",
    )


class ApplicationDraft(Base):
    """The revisioned draft, one row per application (ADR 0010).

    Holds the profile evidence SNAPSHOT — an independent copy of selected
    user-authored profile facts with their stable fact IDs, captured at a
    validated profile revision — plus per-fact overrides, the owner's selected
    order, CV text, letter text/template, and draft progress. NEVER catalog
    fields. Once the application leaves `preparing` the service freezes this
    row as the submitted snapshot; it is never regressed into an editable
    draft. The row cascades only with the owner's explicit application delete.
    """

    __tablename__ = "application_drafts"
    __table_args__ = (
        CheckConstraint(
            "progress IN ('fit', 'cv', 'letter', 'apply') OR progress IS NULL",
            name="ck_application_draft_progress",
        ),
    )

    application_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("applications.id", ondelete="CASCADE"), primary_key=True
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # Durable letter-staleness state (task 05). `selection_revision` increments
    # on every REAL selection change — an evidence capture/refresh that alters
    # the snapshot, a selected-order change, or an override change — never on
    # unrelated notes or progress-step writes, and never derived from
    # `updated_at`. `letter_selection_revision` is the selection revision at
    # which `letter_text` was last deliberately saved (keep / regenerate /
    # edit); NULL while no letter text is stored. The served `letter_stale`
    # flag derives deterministically from this pair: a stored letter whose
    # letter_selection_revision is behind selection_revision is stale.
    selection_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    letter_selection_revision: Mapped[int | None] = mapped_column(Integer)
    # Profile revision validated at capture; NULL when nothing was captured.
    profile_revision: Mapped[int | None] = mapped_column(Integer)
    # Independent snapshot of selected profile facts (stable fact IDs + content).
    evidence_snapshot: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    # Per-fact owner overrides keyed by stable fact ID.
    overrides: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)
    # Owner-chosen presentation order of selected fact IDs.
    selected_order: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    cv_text: Mapped[str | None] = mapped_column(Text)
    letter_text: Mapped[str | None] = mapped_column(Text)
    letter_template: Mapped[str | None] = mapped_column(String(50))
    progress: Mapped[str | None] = mapped_column(String(20))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    application: Mapped[Application] = relationship(back_populates="draft")


class ApplicationStatusEvent(Base):
    """One append-only status transition (ADR 0010).

    `from_status` is NULL only on the initial creation event. Corrections
    among submitted statuses append a new event; an idempotent retry of the
    current status appends nothing (no duplicate events). Rows cascade only
    with the owner's explicit application delete — never with a catalog
    change. Recorded in UTC, atomically with the status change.
    """

    __tablename__ = "application_status_events"
    __table_args__ = (
        CheckConstraint(
            "from_status IN ('preparing', 'applied', 'interview', 'offer', 'rejected', "
            "'withdrawn') OR from_status IS NULL",
            name="ck_application_event_from_status",
        ),
        CheckConstraint(
            "to_status IN ('preparing', 'applied', 'interview', 'offer', 'rejected', 'withdrawn')",
            name="ck_application_event_to_status",
        ),
        Index("ix_application_status_events_application", "application_id", "recorded_at", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    application_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("applications.id", ondelete="CASCADE"), nullable=False
    )
    from_status: Mapped[str | None] = mapped_column(String(20))
    to_status: Mapped[str] = mapped_column(String(20), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    application: Mapped[Application] = relationship(back_populates="status_events")
