"""Availability lifecycle writers (ADR 0005, M03B).

All writers run under the shared writer lock, in the caller's transaction, so a
snapshot's coverage update and its negative (omission/unlisting) transitions
commit atomically with the page write that proved them, and a status batch
applies only as a whole (an incomplete batch applies nothing).

- Board snapshots: only a VALIDATED whole-board snapshot of the registered
  tenant (unique usable IDs, zero unaccounted rows, proven committed
  completion, no drift) updates the trusted baseline and applies omission /
  unlisting facts. Suspicious snapshots (empty for a formerly populated
  board, losing more than half of the trusted raw count, schema drift or
  wrong-tenant evidence) are quarantined: counts recorded for review, no
  baseline update, no negatives, no ingested rows.
- Jobicy batch status: only known positive numeric IDs of its own namespace,
  at most 100 per request; the exact requested ID set must come back with
  valid enums and a response time inside the freshness budget. Older facts
  for the same ID are ignored; equally current conflicting statuses become
  unknown (recheck); a newer explicit active supersedes an older status. A
  failed request updates attempt health alone and never clears a previous
  explicit closure.
- Vacancy closure facts: typed explicit signals about the UNDERLYING vacancy
  (synthetic verified evidence only in M03; no production adapter writes them).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from roleradar.config import AvailabilitySettings
from roleradar.domain import BoardSnapshot, StatusBatch, StatusResult
from roleradar.models import (
    BoardCoverage,
    ListingStatus,
    SourceOccurrence,
    VacancyClosureFact,
)

# Snapshot outcomes recorded on board_coverage.
OUTCOME_VALIDATED = "validated"
OUTCOME_QUARANTINED_EMPTY = "quarantined_empty"
OUTCOME_QUARANTINED_SHRINK = "quarantined_shrink"
OUTCOME_QUARANTINED_DRIFT = "quarantined_drift"

# Drift marker for rows present in the raw response but rejected during
# mapping. Alone, it quarantines coverage but still allows the per-row
# validated listed observations to be ingested.
DRIFT_DROPPED_ROWS = "dropped_rows"


@dataclass(frozen=True)
class SnapshotDecision:
    outcome: str
    reason: str | None
    # Whether the page's validated listed observations may still be ingested
    # even when the snapshot itself is quarantined. True for VALIDATED and
    # for a drift quarantine caused solely by dropped (unmappable) rows on an
    # otherwise plausible board; False for every other quarantine.
    ingest_positives: bool = False

    @property
    def validated(self) -> bool:
        return self.outcome == OUTCOME_VALIDATED


def decide_snapshot(
    session: Session, source_key: str, snapshot: BoardSnapshot, now: datetime
) -> SnapshotDecision:
    """Decide whether a fetched whole-board snapshot may be trusted.

    Read-only: compares the raw membership (including present-but-unlisted
    IDs) against the last trusted baseline. An empty response for a formerly
    populated board and a nonempty snapshot losing more than half of the
    trusted raw count are quarantined, as is any schema drift. A drift of
    solely "dropped_rows" (present-but-unmappable rows) still quarantines the
    coverage baseline — the board may be incomplete — but, unless the
    plausible-board checks above also fail, the validated listed rows may be
    ingested on their own per-row merits.
    """
    coverage = session.get(BoardCoverage, source_key)
    previous = coverage.trusted_raw_count if coverage is not None else 0
    raw_count = len(set(snapshot.raw_ids))
    drift = sorted(set(snapshot.drift))
    if drift:
        only_dropped = drift == [DRIFT_DROPPED_ROWS]
        if only_dropped and previous > 0 and raw_count == 0:
            return SnapshotDecision(
                OUTCOME_QUARANTINED_EMPTY, "empty snapshot for a formerly populated board"
            )
        if only_dropped and previous > 0 and raw_count * 2 < previous:
            return SnapshotDecision(
                OUTCOME_QUARANTINED_SHRINK,
                f"raw count {raw_count} lost more than half of trusted {previous}",
            )
        if not only_dropped:
            return SnapshotDecision(OUTCOME_QUARANTINED_DRIFT, ",".join(drift))
        return SnapshotDecision(
            OUTCOME_QUARANTINED_DRIFT, DRIFT_DROPPED_ROWS, ingest_positives=True
        )
    if previous > 0 and raw_count == 0:
        return SnapshotDecision(
            OUTCOME_QUARANTINED_EMPTY, "empty snapshot for a formerly populated board"
        )
    if previous > 0 and raw_count * 2 < previous:
        return SnapshotDecision(
            OUTCOME_QUARANTINED_SHRINK,
            f"raw count {raw_count} lost more than half of trusted {previous}",
        )
    return SnapshotDecision(OUTCOME_VALIDATED, None, ingest_positives=True)


def commit_snapshot(
    session: Session,
    source_key: str,
    snapshot: BoardSnapshot,
    run_id: int,
    now: datetime,
    decision: SnapshotDecision,
) -> None:
    """Record the snapshot attempt on board_coverage; apply effects if valid.

    Must run in the same transaction as the page write. For a VALIDATED
    snapshot: update the trusted baseline and apply the negative transition
    atomically — previously known postings absent from the raw membership
    become missing (recheck due, with the proving run), present-but-unlisted
    IDs become unlisted (direct-link-only), and present listed IDs clear
    their own missing/unlisted facts. Quarantined snapshots only record their
    counts and reason, keeping them visible for review.
    """
    coverage = session.get(BoardCoverage, source_key)
    if coverage is None:
        coverage = BoardCoverage(source_key=source_key, trusted_raw_count=0)
        session.add(coverage)
        session.flush()
    raw_ids = sorted(set(snapshot.raw_ids))
    unlisted = set(snapshot.unlisted_ids)
    listed = [rid for rid in raw_ids if rid not in unlisted]
    coverage.last_snapshot_at = now
    coverage.last_snapshot_run_id = run_id
    coverage.last_snapshot_raw_count = len(raw_ids)
    coverage.last_snapshot_listed_count = len(listed)
    coverage.last_snapshot_unlisted_count = len(unlisted)
    coverage.last_snapshot_rejected_count = snapshot.rejected_count
    coverage.last_snapshot_outcome = decision.outcome
    if not decision.validated:
        coverage.quarantine_reason = decision.reason
        coverage.quarantined_at = now
        session.flush()
        return
    # Validated: coverage and its negative transition commit atomically.
    coverage.trusted_raw_ids = raw_ids
    coverage.trusted_raw_count = len(raw_ids)
    coverage.trusted_at = now
    coverage.trusted_run_id = run_id
    coverage.quarantine_reason = None
    coverage.quarantined_at = None
    raw_set = set(raw_ids)
    occurrences = (
        session.execute(select(SourceOccurrence).where(SourceOccurrence.source_key == source_key))
        .scalars()
        .all()
    )
    for occ in occurrences:
        if occ.external_id in raw_set:
            if occ.external_id in unlisted:
                # Positively present but unlisted: direct-link-only, never
                # ingested as new content; kept out of discovery.
                occ.unlisted_since = now
                occ.unlisted_run_id = run_id
                occ.missing_since = None
                occ.missing_run_id = None
            else:
                # Newer authoritative board presence clears its own
                # missing/unlisted facts.
                occ.missing_since = None
                occ.missing_run_id = None
                occ.unlisted_since = None
                occ.unlisted_run_id = None
        else:
            # Validated complete-board omission of a previously known posting:
            # missing with recheck due. Never canonical closure.
            if occ.missing_since is None:
                occ.missing_since = now
                occ.missing_run_id = run_id
    session.flush()


def effective_evidence_time(result: StatusResult, receipt_at: datetime) -> datetime:
    """Effective evidence time of one status result.

    The earlier of a valid provider-stated response time and the local receipt
    minus the reported HTTP cache age, if supplied (never later than receipt).
    Neither timestamp proves when the provider last refreshed the listing.
    """
    eff = min(result.response_at, receipt_at) if result.response_at is not None else receipt_at
    if result.cache_age_seconds is not None:
        eff = min(eff, receipt_at - timedelta(seconds=result.cache_age_seconds))
    return eff


def apply_status_batch(
    session: Session,
    source_key: str,
    batch: StatusBatch,
    receipt_at: datetime,
    now: datetime,
) -> dict[str, int]:
    """Apply one validated status batch; returns counters.

    The batch is applied as a whole: every result's effective evidence time is
    compared with the stored one per ID — older facts are ignored, equally
    current conflicting statuses become unknown (recheck), and a newer result
    supersedes (including a fresh active superseding an older status). Attempt
    health is updated for every ID in the batch.
    """
    applied = 0
    ignored_older = 0
    conflicts = 0
    occurrences = {
        o.external_id: o
        for o in session.execute(
            select(SourceOccurrence).where(SourceOccurrence.source_key == source_key)
        )
        .scalars()
        .all()
    }
    for result in batch.results:
        occ = occurrences.get(result.external_id)
        if occ is None:
            # The listing is no longer stored (e.g. retention removal); the
            # status fact has nowhere lawful to land.
            continue
        eff = effective_evidence_time(result, receipt_at)
        occ.last_status_attempt_at = now
        occ.last_status_attempt_outcome = "success"
        existing = occ.status_evidence_at
        if existing is not None and existing > eff:
            ignored_older += 1
            continue
        if (
            existing is not None
            and existing == eff
            and occ.last_status is not None
            and occ.last_status.value != result.status
        ):
            # Equally current conflicting statuses require recheck.
            occ.last_status = ListingStatus.UNKNOWN
            occ.last_status_at = receipt_at
            occ.status_response_at = result.response_at
            occ.status_evidence_at = eff
            occ.last_verified_at = receipt_at
            conflicts += 1
            continue
        occ.last_status = ListingStatus(result.status)
        occ.last_status_at = receipt_at
        occ.status_response_at = result.response_at
        occ.status_evidence_at = eff
        occ.last_verified_at = receipt_at
        applied += 1
    session.flush()
    return {"applied": applied, "ignored_older": ignored_older, "conflicts": conflicts}


def record_status_attempt_failure(
    session: Session,
    source_key: str,
    external_ids: list[str],
    outcome: str,
    now: datetime,
) -> None:
    """A failed status request updates attempt health alone — never the status."""
    if not external_ids:
        return
    occurrences = (
        session.execute(
            select(SourceOccurrence).where(
                SourceOccurrence.source_key == source_key,
                SourceOccurrence.external_id.in_(external_ids),
            )
        )
        .scalars()
        .all()
    )
    for occ in occurrences:
        occ.last_status_attempt_at = now
        occ.last_status_attempt_outcome = outcome
    session.flush()


def recheck_due_conditions(
    source_key: str, now: datetime, settings: AvailabilitySettings
) -> tuple[ColumnElement[bool], ...]:
    """Shared predicate: which of a source's stored occurrences are due for a
    direct status recheck (M03C-corrected policy).

    Only known positive numeric IDs of the source's own namespace qualify, and
    the recheck always stays inside the source's own eligible pass with the
    same bounded batch shape (≤100 IDs per request, batch budget per run) —
    provider-compliant for Jobicy's documented batch status route.

    - No usable status result yet (never attempted, or the attempt failed):
      due — oldest attempt first so failing batches and capped budgets cannot
      starve the same IDs.
    - Explicit unknown / equally-current conflict: due (recheck).
    - Aged ACTIVE verification: due UNLESS an ordinary sighting at least as
      new as the verification evidence (evidence ordering) remains fresh
      within the observation age limit — that is the only case where the
      projection falls back to observed.
    - Reopening candidate (M03C): a CLOSED listing whose discovery sighting is
      NEWER than its closure evidence, i.e. a previously closed listing that
      reappeared in discovery. The feed sighting alone never reopens it; the
      explicit status check decides (a fresh explicit active result reopens).
    """
    verification_cutoff = now - timedelta(seconds=settings.verification_max_age_seconds)
    observation_cutoff = now - timedelta(seconds=settings.observation_max_age_seconds)
    evidence = func.coalesce(SourceOccurrence.status_evidence_at, SourceOccurrence.last_status_at)
    return (
        SourceOccurrence.source_key == source_key,
        SourceOccurrence.external_id.op("~")(r"^[0-9]+$"),
        or_(
            # No usable status result yet (never attempted, or the attempt
            # failed): due, oldest attempt first so failing batches and
            # capped budgets cannot starve the same IDs.
            SourceOccurrence.last_status.is_(None),
            # Explicit unknown / equally-current conflict means recheck.
            SourceOccurrence.last_status == ListingStatus.UNKNOWN,
            # Aged active verification: due unless a sighting at least as new
            # as the verification evidence remains fresh (the only supported
            # fallback to observed).
            and_(
                SourceOccurrence.last_status == ListingStatus.ACTIVE,
                or_(
                    evidence.is_(None),
                    and_(
                        evidence < verification_cutoff,
                        or_(
                            SourceOccurrence.last_observed_at < observation_cutoff,
                            SourceOccurrence.last_observed_at < evidence,
                        ),
                    ),
                ),
            ),
            # Reopening candidate: previously closed listing that reappeared
            # in discovery (sighting newer than the closure evidence).
            and_(
                SourceOccurrence.last_status == ListingStatus.CLOSED,
                evidence.is_not(None),
                SourceOccurrence.last_observed_at > evidence,
            ),
        ),
    )


def select_recheck_due_ids(
    session: Session,
    source_key: str,
    limit: int,
    now: datetime,
    settings: AvailabilitySettings,
) -> list[str]:
    """IDs due for a direct status recheck, oldest attempt first, stable ties.

    Only known positive numeric IDs of the source's own namespace qualify.
    Ordering by oldest attempt (never-attempted first) with stable key ties
    means failing batches, capped budgets and rotating discovery scopes cannot
    starve the same IDs.
    """
    stmt = (
        select(SourceOccurrence.external_id)
        .where(*recheck_due_conditions(source_key, now, settings))
        .order_by(
            SourceOccurrence.last_status_attempt_at.asc().nulls_first(),
            SourceOccurrence.external_id.asc(),
        )
        .limit(limit)
    )
    return list(session.execute(stmt).scalars().all())


def count_recheck_due(
    session: Session,
    source_key: str,
    now: datetime,
    settings: AvailabilitySettings,
    *,
    excluded_vacancies: frozenset[int] = frozenset(),
) -> int:
    """Count due status rechecks in the applicable read population."""
    stmt = select(func.count(SourceOccurrence.id)).where(
        *recheck_due_conditions(source_key, now, settings)
    )
    if excluded_vacancies:
        stmt = stmt.where(SourceOccurrence.vacancy_id.not_in(excluded_vacancies))
    return int(session.execute(stmt).scalar_one())


def record_vacancy_closure_fact(
    session: Session,
    vacancy_id: int,
    source_key: str,
    rule: str,
    attested_at: datetime,
    received_at: datetime,
    now: datetime,
) -> VacancyClosureFact:
    """Record one typed explicit closure signal about the underlying vacancy.

    M03 production adapters supply no such signal; this path exists so the
    canonical closure rule is covered with synthetic verified evidence.
    """
    fact = VacancyClosureFact(
        vacancy_id=vacancy_id,
        source_key=source_key,
        rule=rule,
        attested_at=attested_at,
        received_at=received_at,
        created_at=now,
    )
    session.add(fact)
    session.flush()
    return fact
