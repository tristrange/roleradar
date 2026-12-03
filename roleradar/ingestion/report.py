"""Seven-day operational evaluation report (M02D, WS-7).

Reproducible, offline metrics over the local database — no network. Per
configured source over the last `days` days: runs attempted and their outcomes,
completion rate, retries, source freshness (newest observation age), cadence
compliance (expected vs attempted runs; missed runs are sleep/downtime), scope
coverage, request-ledger volume, and retention actions. Delivered with the M03
review; it never gates unrelated development.
"""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from roleradar.config import Config
from roleradar.models import (
    IngestionRun,
    OccurrenceRemoval,
    ProviderRequest,
    SourceOccurrence,
)


def _fmt_age(seconds: float | None) -> str:
    if seconds is None:
        return "never"
    if seconds < 0:
        seconds = 0.0
    if seconds < 90:
        return f"{seconds:.0f}s"
    if seconds < 5400:
        return f"{seconds / 60:.0f}m"
    if seconds < 129600:
        return f"{seconds / 3600:.1f}h"
    return f"{seconds / 86400:.1f}d"


def evaluation_report(
    session_factory: sessionmaker[Session], config: Config, now: datetime, days: float = 7.0
) -> str:
    window_start = now - timedelta(days=days)
    lines: list[str] = []
    lines.append(
        f"RoleRadar operational evaluation report — window {window_start.isoformat()} .. "
        f"{now.isoformat()} ({days:g}d), generated {now.isoformat()}"
    )
    header = (
        f"{'source':<18} {'runs':>5} {'compl':>5} {'part':>5} {'fail':>5} "
        f"{'rate':>6} {'retries':>7} {'freshness':>10} {'reqs':>5} {'remov':>5} "
        f"{'exp':>4} {'miss':>4} {'scopes':>12} last_scope"
    )
    lines.append(header)
    lines.append("-" * len(header))
    totals = {
        "runs": 0,
        "completed": 0,
        "partial": 0,
        "failed": 0,
        "retries": 0,
        "requests": 0,
        "removals": 0,
    }
    for key in sorted(config.sources):
        scfg = config.sources[key]
        session = session_factory()
        try:
            runs = (
                session.execute(
                    select(IngestionRun)
                    .where(
                        IngestionRun.source_key == key,
                        IngestionRun.started_at >= window_start,
                    )
                    .order_by(IngestionRun.started_at)
                )
                .scalars()
                .all()
            )
            by_outcome = {"completed": 0, "partial": 0, "failed": 0}
            retries = 0
            for run in runs:
                if run.outcome is not None:
                    by_outcome[run.outcome.value] = by_outcome.get(run.outcome.value, 0) + 1
                retries += run.retry_count
            attempted = len(runs)
            rate = (by_outcome["completed"] / attempted) if attempted else 0.0
            last_run = (
                session.execute(
                    select(IngestionRun)
                    .where(IngestionRun.source_key == key)
                    .order_by(IngestionRun.started_at.desc())
                    .limit(1)
                )
                .scalars()
                .first()
            )
            newest_obs = session.execute(
                select(func.max(SourceOccurrence.last_observed_at)).where(
                    SourceOccurrence.source_key == key
                )
            ).scalar_one()
            occurrences = session.execute(
                select(func.count(SourceOccurrence.id)).where(SourceOccurrence.source_key == key)
            ).scalar_one()
            vacancies = session.execute(
                select(func.count(func.distinct(SourceOccurrence.vacancy_id))).where(
                    SourceOccurrence.source_key == key
                )
            ).scalar_one()
            scopes_run = sorted(
                {
                    str(run.scope.get("scope", "default"))
                    for run in runs
                    if isinstance(run.scope, dict)
                }
            )
            configured_scopes = sorted(scfg.all_scopes())
            last_scope = (
                str(last_run.scope.get("scope", "default"))
                if last_run is not None and isinstance(last_run.scope, dict)
                else None
            )
            requests = session.execute(
                select(func.count(ProviderRequest.id)).where(
                    ProviderRequest.source_key == key,
                    ProviderRequest.requested_at >= window_start,
                )
            ).scalar_one()
            # M03B: lifecycle counters are reported SEPARATELY from the
            # discovery-run completion denominators.
            status_batches = session.execute(
                select(func.coalesce(func.sum(IngestionRun.status_batches), 0)).where(
                    IngestionRun.source_key == key,
                    IngestionRun.started_at >= window_start,
                )
            ).scalar_one()
            status_ids = session.execute(
                select(func.coalesce(func.sum(IngestionRun.status_ids_checked), 0)).where(
                    IngestionRun.source_key == key,
                    IngestionRun.started_at >= window_start,
                )
            ).scalar_one()
            status_failures = session.execute(
                select(func.coalesce(func.sum(IngestionRun.status_failures), 0)).where(
                    IngestionRun.source_key == key,
                    IngestionRun.started_at >= window_start,
                )
            ).scalar_one()
            # Longest observed interval between consecutive runs of the source.
            starts = [
                r[0]
                for r in session.execute(
                    select(IngestionRun.started_at)
                    .where(IngestionRun.source_key == key)
                    .order_by(IngestionRun.started_at)
                ).all()
            ]
            longest_gap = (
                max((b - a).total_seconds() for a, b in itertools.pairwise(starts))
                if len(starts) > 1
                else None
            )
            removals = session.execute(
                select(func.count(OccurrenceRemoval.id)).where(
                    OccurrenceRemoval.source_key == key,
                    OccurrenceRemoval.removed_at >= window_start,
                )
            ).scalar_one()
            cadence = scfg.min_run_interval_seconds
            window_seconds = days * 86400.0
            expected = int(window_seconds // cadence) if cadence > 0 else 0
            missed = max(0, expected - attempted) if cadence > 0 else 0
        finally:
            session.close()
        freshness = (now - newest_obs).total_seconds() if newest_obs is not None else None
        enabled = "on" if scfg.enabled else "off"
        lines.append(
            f"{key + ' (' + enabled + ')':<18} {attempted:>5} {by_outcome['completed']:>5} "
            f"{by_outcome['partial']:>5} {by_outcome['failed']:>5} {rate:>6.0%} "
            f"{retries:>7} {_fmt_age(freshness):>10} {requests:>5} {removals:>5} "
            f"{expected:>4} {missed:>4} "
            f"{len(scopes_run)}/{len(configured_scopes):<10} {last_scope or '-'}"
        )
        totals["runs"] += attempted
        totals["completed"] += by_outcome["completed"]
        totals["partial"] += by_outcome["partial"]
        totals["failed"] += by_outcome["failed"]
        totals["retries"] += retries
        totals["requests"] += requests
        totals["removals"] += removals
        lines.append(
            f"{'':18} occ={occurrences} vacancies={vacancies} "
            f"last_run={last_run.started_at.isoformat() if last_run else 'never'} "
            f"outcome={last_run.outcome.value if last_run and last_run.outcome else '-'} "
            f"cadence={cadence:.0f}s scopes_run={','.join(scopes_run) or '-'} "
            f"status_batches={int(status_batches)} status_ids={int(status_ids)} "
            f"status_failures={int(status_failures)} longest_gap={_fmt_age(longest_gap)}"
        )
    lines.append("-" * len(header))
    attempted = totals["runs"]
    rate = (totals["completed"] / attempted) if attempted else 0.0
    lines.append(
        f"TOTAL runs={attempted} completed={totals['completed']} partial={totals['partial']} "
        f"failed={totals['failed']} completion_rate={rate:.0%} retries={totals['retries']} "
        f"requests={totals['requests']} retention_removals={totals['removals']}"
    )
    lines.append(
        "Columns: runs attempted in window; completed/partial/failed; completion rate; "
        "retries; freshness = age of newest source observation; reqs = ledger requests; "
        "remov = retention removals; exp/miss = cadence-expected vs missed runs "
        "(sleep/downtime); scopes = scopes serviced / configured; last_scope = scope of "
        "the latest run. Per-source detail line additionally reports status_batches / "
        "status_ids / status_failures (lifecycle counters, kept separate from discovery-run "
        "completion denominators) and longest_gap = longest observed interval between "
        "consecutive runs."
    )
    # M03B: shared request-group accounting over the window (actual recorded
    # attempts under each group key).
    session = session_factory()
    try:
        for group in config.request_groups:
            count = session.execute(
                select(func.count(ProviderRequest.id)).where(
                    ProviderRequest.group_key == group.name,
                    ProviderRequest.requested_at >= window_start,
                )
            ).scalar_one()
            lines.append(
                f"request_group {group.name}: hosts={','.join(group.hosts)} "
                f"requests_in_window={count} cap={group.max_requests_in_window}/"
                f"{group.request_window_seconds:.0f}s "
                f"min_interval={group.min_request_interval_seconds:.1f}s"
            )
    finally:
        session.close()
    return "\n".join(lines)
