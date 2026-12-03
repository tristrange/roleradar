"""SQLAlchemy entities for the RoleRadar catalog.

Identity follows ADR 0002: a canonical vacancy has an internal ID, and each
source occurrence is unique per (source_key, external_id). One canonical
vacancy is created per new occurrence in milestone 01.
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
    text,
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


# Timestamp precision is kept separately so a provider date without a time is
# never presented as a precise instant (ADR 0002 / architecture).


class Vacancy(Base):
    """Canonical internal identity for a vacancy (ADR 0002)."""

    __tablename__ = "vacancies"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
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
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    occurrences: Mapped[list[SourceOccurrence]] = relationship(
        back_populates="vacancy", cascade="all, delete-orphan"
    )
    matches: Mapped[list[VacancyMatch]] = relationship(
        back_populates="target_vacancy", cascade="all, delete-orphan"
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

    vacancy: Mapped[Vacancy] = relationship(back_populates="occurrences")


class VacancyMatch(Base):
    """One deterministic cross-source match decision (ADR 0002), reversible.

    Records that an occurrence was linked to a canonical vacancy on strong
    identity evidence. `source_vacancy_id` is the occurrence's previous
    vacancy; when that vacancy became empty it was deleted and its claims are
    snapshotted in `evidence` so the match can be reversed exactly. Setting
    `reversed_at` undoes the link without deleting any occurrence.
    """

    __tablename__ = "vacancy_matches"
    __table_args__ = (
        Index("ix_vacancy_match_occurrence", "occurrence_id"),
        Index("ix_vacancy_match_target", "target_vacancy_id"),
        # At most one ACTIVE match per occurrence.
        Index(
            "uq_active_match_per_occurrence",
            "occurrence_id",
            unique=True,
            postgresql_where=text("reversed_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    occurrence_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("source_occurrences.id", ondelete="CASCADE"), nullable=False
    )
    source_vacancy_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    target_vacancy_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("vacancies.id", ondelete="CASCADE"), nullable=False
    )
    evidence_kind: Mapped[str] = mapped_column(String(50), nullable=False)
    evidence: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    target_vacancy: Mapped[Vacancy] = relationship(back_populates="matches")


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
    """Audit record of one provider-content removal (retention enforcement).

    Distinct from canonical vacancy closure (M03): removing an occurrence
    deletes that source's stored row (and its vacancy only when no other
    occurrence remains); the vacancy is never marked closed by this. Match
    evidence that would be cascade-deleted with the occurrence is snapshotted
    into `detail` so the decision stays auditable and reconstructable.
    """

    __tablename__ = "occurrence_removals"
    __table_args__ = (Index("ix_occurrence_removal_source_time", "source_key", "removed_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source_key: Mapped[str] = mapped_column(String(50), nullable=False)
    external_id: Mapped[str] = mapped_column(Text, nullable=False)
    vacancy_id: Mapped[int | None] = mapped_column(BigInteger)
    reason: Mapped[str] = mapped_column(String(50), nullable=False)
    detail: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)
    removed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
