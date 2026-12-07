"""Retention enforcement and source erasure (M03A, ADR 0004).

Retention rules come from the source register (docs/SOURCES.md) and are encoded
per source in configuration (`[sources.<key>.retention] remove_expired = true`).
Himalayas' terms require REMOVING expired jobs, so stored occurrences are
deleted once their provider-stated `expires_at` has elapsed — at the end of
every run, on schedule passes, and via the CLI. The same erasure applies when a
legitimate provider closure signal is received (e.g. a documented 410 on the
single-posting check; kept as a policy path, no unattended per-listing calls).

Removal semantics (distinct from canonical closure, which is M03B):

- Removing an occurrence deletes that source's stored row together with its
  identity evidence, under the writer lock and in ONE transaction: match edges
  referencing the removed endpoint (on either side) are deleted, durable
  rejections carrying URL-shaped restricted endpoints are scrubbed, remaining
  groups are rebuilt by the shared partition planner, and canonical fields,
  field provenance, eligibility and first discovery are recomputed from the
  surviving independently sourced claims. No claim is copied to keep a vacant
  projection alive.
- A vacancy whose last occurrence is removed is NOT deleted: it remains as a
  content-free handle (state content_free, no content fields) so old detail
  IDs resolve to an explicit unavailable result instead of an invented title.
  Removal alone carries no information about vacancy closure.
- The audit row is allowlisted operational metadata only: source namespace,
  operation time, reason code and counts. Never identifiers, links, provider
  timestamps, evidence JSON or snapshots — including URL-shaped external IDs
  from required-erasure sources. No hash of restricted data is kept either.
- Approved expiry is also a READ-TIME visibility constraint (see the API): a
  delayed cleanup must never show expired restricted content.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from roleradar.catalog.planner import MatchingConfig, reconcile
from roleradar.catalog.service import refresh_vacancy
from roleradar.config import RetentionPolicy, SourceConfig
from roleradar.models import (
    MatchEdge,
    MatchRejection,
    OccurrenceRemoval,
    SourceOccurrence,
    Vacancy,
    VacancyState,
)

REASON_PROVIDER_EXPIRED = "provider_expired"
REASON_PROVIDER_CLOSED = "provider_closed"


@dataclass(frozen=True)
class RetentionReport:
    """Counts only — the audit allowlist never carries identifiers."""

    removed: int = 0
    vacancies_emptied: int = 0
    edges_removed: int = 0
    rejections_scrubbed: int = 0
    removals: list[dict[str, object]] = field(default_factory=list)


def _is_url_shaped(external_id: str) -> bool:
    return external_id.startswith("http://") or external_id.startswith("https://")


def purge_occurrences(
    session: Session,
    source_key: str,
    reason: str,
    now: datetime,
    *,
    occurrence_ids: list[int] | None = None,
    matching: MatchingConfig | None = None,
) -> RetentionReport:
    """Erase stored occurrences of one source and rebuild everything derived.

    Deletes source-required content and identity evidence together, rebuilds
    remaining groups / canonical fields / provenance / eligibility / first
    discovery in the SAME transaction, and writes one allowlisted audit row.
    The caller owns the transaction and must hold the writer lock. Idempotent:
    already-removed occurrences are gone, so re-running removes nothing.
    """
    stmt = select(SourceOccurrence).where(SourceOccurrence.source_key == source_key)
    if occurrence_ids is not None:
        stmt = stmt.where(SourceOccurrence.id.in_(occurrence_ids))
    occurrences = session.execute(stmt.order_by(SourceOccurrence.id)).scalars().all()
    if not occurrences:
        return RetentionReport()

    external_ids = [o.external_id for o in occurrences]
    affected_vacancy_ids = {o.vacancy_id for o in occurrences}

    # Identity evidence referencing a removed endpoint on EITHER side
    # (including rows where the removed occurrence was only the foreign endpoint).
    edges = (
        session.execute(
            select(MatchEdge).where(
                ((MatchEdge.a_source == source_key) & MatchEdge.a_external_id.in_(external_ids))
                | ((MatchEdge.b_source == source_key) & MatchEdge.b_external_id.in_(external_ids))
            )
        )
        .scalars()
        .all()
    )
    edges_removed = len(edges)
    for edge in edges:
        session.delete(edge)

    # Durable rejections: permitted opaque endpoints may persist, but a
    # required-erasure source has no permitted durable key, so URL-shaped
    # endpoints (e.g. Himalayas job URLs) are scrubbed, never hashed.
    rejections_scrubbed = 0
    for rejection in session.execute(select(MatchRejection)).scalars().all():
        endpoints = [
            (rejection.a_source, rejection.a_external_id),
            (rejection.b_source, rejection.b_external_id),
        ]
        if any(src == source_key and _is_url_shaped(ext) for src, ext in endpoints):
            session.delete(rejection)
            rejections_scrubbed += 1

    # M07A (ADR 0008): erasure clears the personal-decision occurrence pointer
    # in the SAME transaction as the purge and replan (the FK's ON DELETE SET
    # NULL also fires at the database level; this makes it explicit). The
    # decision itself survives as a detached reference — never provider content.
    if occurrences:
        from roleradar.models import VacancyDecision

        session.execute(
            update(VacancyDecision)
            .where(VacancyDecision.occurrence_id.in_([o.id for o in occurrences]))
            .values(occurrence_id=None)
        )
    for occurrence in occurrences:
        session.delete(occurrence)
    session.flush()

    # Rebuild remaining groups and projections from lawful surviving evidence.
    mc = matching or MatchingConfig()
    reconcile(session, mc, now)

    vacancies_emptied = 0
    for vacancy_id in sorted(affected_vacancy_ids):
        vacancy = session.get(Vacancy, vacancy_id)
        if vacancy is None:
            continue
        session.refresh(vacancy, attribute_names=["occurrences"])
        if not vacancy.occurrences:
            # Empty group: leave only a permitted content-free handle.
            vacancy.state = VacancyState.CONTENT_FREE
            vacancies_emptied += 1
        refresh_vacancy(vacancy)
    session.flush()

    session.add(
        OccurrenceRemoval(
            source_key=source_key,
            reason=reason,
            occurrences_removed=len(occurrences),
            vacancies_emptied=vacancies_emptied,
            match_edges_removed=edges_removed,
            rejections_scrubbed=rejections_scrubbed,
            removed_at=now,
        )
    )
    session.flush()
    return RetentionReport(
        removed=len(occurrences),
        vacancies_emptied=vacancies_emptied,
        edges_removed=edges_removed,
        rejections_scrubbed=rejections_scrubbed,
        removals=[
            {
                "source_key": source_key,
                "reason": reason,
                "occurrences_removed": len(occurrences),
                "vacancies_emptied": vacancies_emptied,
                "match_edges_removed": edges_removed,
                "rejections_scrubbed": rejections_scrubbed,
            }
        ],
    )


def enforce_retention(
    session: Session,
    source_config: SourceConfig,
    now: datetime,
    *,
    matching: MatchingConfig | None = None,
) -> RetentionReport:
    """Apply the source's retention policy to its stored occurrences.

    Commits nothing by itself; the caller owns the transaction. Idempotent.
    Policy stays available for already-stored occurrences even when the source
    is disabled or removed from current config (the caller passes the policy).
    """
    return enforce_retention_policy(
        session, source_config.source_key, source_config.retention, now, matching=matching
    )


def enforce_retention_policy(
    session: Session,
    source_key: str,
    policy: RetentionPolicy,
    now: datetime,
    *,
    matching: MatchingConfig | None = None,
) -> RetentionReport:
    """Apply one retention policy to one source's stored occurrences.

    Used for sources that survive only in the durable policy store (removed
    from configuration): the obligation stays enforceable either way.
    """
    if not policy.remove_expired:
        return RetentionReport()
    expired = (
        session.execute(
            select(SourceOccurrence.id)
            .where(
                SourceOccurrence.source_key == source_key,
                SourceOccurrence.expires_at.is_not(None),
                SourceOccurrence.expires_at < now,
            )
            .order_by(SourceOccurrence.id)
        )
        .scalars()
        .all()
    )
    if not expired:
        return RetentionReport()
    return purge_occurrences(
        session,
        source_key,
        REASON_PROVIDER_EXPIRED,
        now,
        occurrence_ids=list(expired),
        matching=matching,
    )


def enforce_retention_for_all(
    session: Session,
    sources: dict[str, SourceConfig],
    now: datetime,
    *,
    matching: MatchingConfig | None = None,
) -> dict[str, RetentionReport]:
    """Run retention for every source with a policy — configured OR persisted.

    The effective policy set is the union of the current configuration and the
    durable `source_policies` store, so a source removed from configuration
    still has its stored occurrences enforced (M03B follow-up). Sources with
    stored occurrences but no policy anywhere are reported for review by the
    caller (unknown legacy mapping) and are not touched here.
    """
    from roleradar.catalog.policies import effective_policies

    reports: dict[str, RetentionReport] = {}
    for key, policy in effective_policies(session, sources).items():
        reports[key] = enforce_retention_policy(session, key, policy, now, matching=matching)
    session.flush()
    return reports
