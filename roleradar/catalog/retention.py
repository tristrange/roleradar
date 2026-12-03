"""Retention enforcement: provider-content removal per source policy (M02D).

Retention rules come from the source register (docs/SOURCES.md) and are encoded
per source in configuration (`[sources.<key>.retention] remove_expired = true`).
The only removal rule that can be satisfied today is Himalayas', whose terms
require expired listings to be REMOVED — so already-stored occurrences are
deleted once their provider-stated `expires_at` has elapsed, not only rejected
when first fetched.

Removal semantics (distinct from canonical closure, which is M03):

- Removing an occurrence deletes that source's stored row. It is
  provider-content removal, never a canonical vacancy closure signal.
- When the occurrence's vacancy still has other permitted source occurrences,
  the vacancy is PRESERVED and its canonical fields and eligibility are
  recomputed from the remaining occurrences. The vacancy is deleted only when
  no occurrence remains.
- Match records that would be cascade-deleted with the occurrence (or with a
  deleted vacancy) are snapshotted into the `occurrence_removals` audit row's
  `detail`, so the reversible match evidence stays auditable.
- Derived fields (canonical claims, eligibility evidence) are recomputed via
  `refresh_vacancy`; no description bodies are ever stored, so nothing else
  needs scrubbing.

Sources whose retention requirement is removal only on confirmed closure
(e.g. Jobicy's status endpoint, M03) keep their rows; they ship no
`remove_expired` rule. Unattended acquisition stays enabled only for sources
whose retention requirements are satisfied here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from roleradar.catalog.service import refresh_vacancy
from roleradar.config import SourceConfig
from roleradar.models import OccurrenceRemoval, SourceOccurrence, Vacancy, VacancyMatch

REASON_PROVIDER_EXPIRED = "provider_expired"


@dataclass(frozen=True)
class RetentionReport:
    removed: int = 0
    vacancies_deleted: int = 0
    removals: list[dict[str, object]] = field(default_factory=list)


def enforce_retention(
    session: Session, source_config: SourceConfig, now: datetime
) -> RetentionReport:
    """Apply the source's retention policy to its stored occurrences.

    Commits nothing by itself; the caller owns the transaction. Idempotent:
    already-removed occurrences are gone, so re-running removes nothing.
    """
    report = RetentionReport()
    if not source_config.retention.remove_expired:
        return report
    expired = (
        session.execute(
            select(SourceOccurrence)
            .where(
                SourceOccurrence.source_key == source_config.source_key,
                SourceOccurrence.expires_at.is_not(None),
                SourceOccurrence.expires_at < now,
            )
            .order_by(SourceOccurrence.id)
        )
        .scalars()
        .all()
    )
    removals: list[dict[str, object]] = []
    for occurrence in expired:
        removals.append(_remove_occurrence(session, occurrence, REASON_PROVIDER_EXPIRED, now))
    if removals:
        session.flush()
        return RetentionReport(
            removed=len(removals),
            vacancies_deleted=sum(1 for r in removals if r.get("vacancy_deleted")),
            removals=removals,
        )
    return report


def enforce_retention_for_all(
    session: Session, sources: dict[str, SourceConfig], now: datetime
) -> dict[str, RetentionReport]:
    """Run retention for every configured source that has a policy."""
    reports: dict[str, RetentionReport] = {}
    for key, source_config in sources.items():
        reports[key] = enforce_retention(session, source_config, now)
    session.flush()
    return reports


def _match_snapshot(match: VacancyMatch) -> dict[str, object]:
    return {
        "id": match.id,
        "occurrence_id": match.occurrence_id,
        "source_vacancy_id": match.source_vacancy_id,
        "target_vacancy_id": match.target_vacancy_id,
        "evidence_kind": match.evidence_kind,
        "evidence": match.evidence,
        "created_at": match.created_at.isoformat(),
        "reversed_at": match.reversed_at.isoformat() if match.reversed_at else None,
    }


def _remove_occurrence(
    session: Session, occurrence: SourceOccurrence, reason: str, now: datetime
) -> dict[str, object]:
    """Remove one occurrence with full evidence preservation. Returns the audit detail."""
    vacancy_id = occurrence.vacancy_id
    # Snapshot every match record that references this occurrence or its
    # vacancy: deleting the occurrence cascades its own match rows, and
    # deleting an emptied vacancy cascades the matches targeting it.
    own_matches = (
        session.execute(
            select(VacancyMatch)
            .where(VacancyMatch.occurrence_id == occurrence.id)
            .order_by(VacancyMatch.id)
        )
        .scalars()
        .all()
    )
    target_matches = (
        session.execute(
            select(VacancyMatch)
            .where(VacancyMatch.target_vacancy_id == vacancy_id)
            .order_by(VacancyMatch.id)
        )
        .scalars()
        .all()
    )
    detail: dict[str, object] = {
        "source_key": occurrence.source_key,
        "external_id": occurrence.external_id,
        "vacancy_id": vacancy_id,
        "reason": reason,
        "expires_at": occurrence.expires_at.isoformat() if occurrence.expires_at else None,
        "listing_url": occurrence.listing_url,
        "matches": [_match_snapshot(m) for m in own_matches]
        + [_match_snapshot(m) for m in target_matches],
    }
    session.delete(occurrence)
    session.flush()
    remaining = session.execute(
        select(func.count(SourceOccurrence.id)).where(SourceOccurrence.vacancy_id == vacancy_id)
    ).scalar_one()
    vacancy_deleted = False
    if remaining == 0:
        # No permitted occurrence remains: the canonical vacancy goes too.
        # This is row cleanup, not a closure signal — no closure state exists.
        vacancy = session.get(Vacancy, vacancy_id)
        if vacancy is not None:
            session.delete(vacancy)
            session.flush()
            vacancy_deleted = True
    else:
        # Other source occurrences remain: preserve the vacancy and recompute
        # canonical fields + eligibility from what is left.
        vacancy = session.get(Vacancy, vacancy_id)
        if vacancy is not None:
            session.refresh(vacancy, attribute_names=["occurrences"])
            refresh_vacancy(vacancy)
    detail["vacancy_deleted"] = vacancy_deleted
    detail["remaining_occurrences"] = remaining
    session.add(
        OccurrenceRemoval(
            source_key=occurrence.source_key,
            external_id=occurrence.external_id,
            vacancy_id=vacancy_id,
            reason=reason,
            detail=detail,
            removed_at=now,
        )
    )
    session.flush()
    return detail
