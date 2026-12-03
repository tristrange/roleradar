"""Operational evaluation report (M02D, WS-7; corrected in M03C).

Reproducible, offline metrics over the local database — no network. Per
configured source over the last `days` days: runs actually attempted and their
outcomes (including unfinished/interrupted runs), completion rate with an
explicit denominator, retries, source freshness (newest observation age), the
longest OBSERVED interval between consecutive runs (no cause is attributed
without independent evidence), scope coverage, request-ledger volume, separate
listing-verification counters, retention actions, and the current source
configuration. Delivered with the M03 review; it never gates development.

M03C corrections: expected/missed-run estimates are omitted — historical
enablement, cadence and scheduler coverage are not recorded, so an expected
run count is not measurable; disabled and newly configured sources are
reported as not-applicable instead of being penalized with a 0% rate; gaps are
never attributed to Mac sleep without independent evidence.
"""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from roleradar.config import Config, SourceConfig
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


def _rate_label(scfg: SourceConfig, attempted: int, completed: int) -> str:
    """Completion rate with a clear denominator.

    A disabled source is not scheduled at all and a newly configured source
    may simply have no runs in the window: both are not-applicable, never a
    misleading 0% (M03C).
    """
    if not scfg.enabled:
        return "n/a (disabled)"
    if attempted == 0:
        return "n/a (0 runs)"
    return f"{completed / attempted:.0%} ({completed}/{attempted})"


def evaluation_report(
    session_factory: sessionmaker[Session], config: Config, now: datetime, days: float = 7.0
) -> str:
    window_start = now - timedelta(days=days)
    lines: list[str] = []
    enabled_count = sum(1 for s in config.sources.values() if s.enabled)
    lines.append(
        f"RoleRadar operational evaluation report — window {window_start.isoformat()} .. "
        f"{now.isoformat()} ({days:g}d), generated {now.isoformat()}"
    )
    lines.append(
        f"Configured sources: {len(config.sources)} ({enabled_count} enabled). "
        "Expected/missed-run estimates are omitted: historical enablement, cadence and "
        "scheduler coverage are not recorded, so an expected run count is not measurable. "
        "Observed gaps are reported without an attributed cause unless independently evidenced."
    )
    header = (
        f"{'source':<18} {'runs':>5} {'compl':>5} {'part':>5} {'fail':>5} {'unfin':>5} "
        f"{'rate':>14} {'retries':>7} {'freshness':>10} {'reqs':>5} {'remov':>5} "
        f"{'scopes':>10} last_scope"
    )
    lines.append(header)
    lines.append("-" * len(header))
    totals = {
        "runs": 0,
        "completed": 0,
        "partial": 0,
        "failed": 0,
        "unfinished": 0,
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
            # Unfinished or interrupted runs in the window: still `running`
            # (not yet reconciled) or reconciled with stop_reason=interrupted.
            unfinished = sum(
                1
                for run in runs
                if run.status.value == "running" or run.stop_reason == "interrupted"
            )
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
            # Longest OBSERVED interval between consecutive runs of the source
            # (a measurement, not a cause attribution).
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
        finally:
            session.close()
        freshness = (now - newest_obs).total_seconds() if newest_obs is not None else None
        enabled = "on" if scfg.enabled else "off"
        lines.append(
            f"{key + ' (' + enabled + ')':<18} {attempted:>5} {by_outcome['completed']:>5} "
            f"{by_outcome['partial']:>5} {by_outcome['failed']:>5} {unfinished:>5} "
            f"{_rate_label(scfg, attempted, by_outcome['completed']):>14} "
            f"{retries:>7} {_fmt_age(freshness):>10} {requests:>5} {removals:>5} "
            f"{len(scopes_run)}/{len(configured_scopes):<8} {last_scope or '-'}"
        )
        totals["runs"] += attempted
        totals["completed"] += by_outcome["completed"]
        totals["partial"] += by_outcome["partial"]
        totals["failed"] += by_outcome["failed"]
        totals["unfinished"] += unfinished
        totals["retries"] += retries
        totals["requests"] += requests
        totals["removals"] += removals
        av = scfg.availability
        lines.append(
            f"{'':18} occ={occurrences} vacancies={vacancies} "
            f"last_run={last_run.started_at.isoformat() if last_run else 'never'} "
            f"outcome={last_run.outcome.value if last_run and last_run.outcome else '-'} "
            f"cadence={cadence:.0f}s scopes_run={','.join(scopes_run) or '-'} "
            f"status_batches={int(status_batches)} status_ids={int(status_ids)} "
            f"status_failures={int(status_failures)} longest_gap={_fmt_age(longest_gap)} "
            f"config: enabled={scfg.enabled} min_interval={scfg.min_request_interval_seconds:.1f}s "
            f"window={scfg.max_requests_in_window}/{scfg.request_window_seconds:.0f}s "
            f"status_route={'on' if av.has_status_route else 'off'} "
            f"avoid_minute={scfg.avoid_minute if scfg.avoid_minute is not None else '-'}"
        )
    lines.append("-" * len(header))
    attempted = totals["runs"]
    completed = totals["completed"]
    rate = f"{completed / attempted:.0%} ({completed}/{attempted})" if attempted else "n/a (0 runs)"
    lines.append(
        f"TOTAL runs={attempted} completed={completed} partial={totals['partial']} "
        f"failed={totals['failed']} unfinished={totals['unfinished']} "
        f"completion_rate={rate} retries={totals['retries']} "
        f"requests={totals['requests']} retention_removals={totals['removals']}"
    )
    lines.append(
        "Columns: runs attempted in the window; completed/partial/failed; unfin = "
        "unfinished or interrupted runs (still running, or stop_reason=interrupted); rate = "
        "completion rate with its explicit denominator completed/attempted (n/a for a disabled "
        "source or zero attempts — disabled and newly configured sources are not penalized); "
        "retries = summed run retry counts; freshness = age of the newest source observation; "
        "reqs = recorded ledger requests in the window; remov = retention removals; scopes = "
        "scopes serviced / configured; last_scope = scope of the latest run. Per-source detail "
        "line additionally reports status_batches / status_ids / status_failures (separate "
        "listing-verification counters, never mixed into discovery-run denominators), "
        "longest_gap = longest observed interval between consecutive runs (no cause attributed "
        "without independent evidence), and the current source configuration."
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
