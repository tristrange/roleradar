"""The ingestion runner: one source, bounded pages, one lock, atomic page commits.

Network calls and retry waits stay outside write transactions. A page and its
counters commit atomically; a failed page rolls back. Partial or failed runs
exit nonzero at the CLI and preserve earlier committed pages.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
from sqlalchemy import func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.catalog.service import PageCounters, apply_page
from roleradar.config import HttpBudgets, SourceConfig
from roleradar.domain import (
    FetchError,
    InvalidResponseError,
    ObservationPage,
    PermanentRequestError,
    RunBudgetExceededError,
    SearchScope,
    ThrottledError,
    TransportError,
)
from roleradar.ingestion.lock import IngestionLock, LockBusyError
from roleradar.models import IngestionRun, RunOutcome, RunStatus
from roleradar.providers.base import Provider

__all__ = [
    "IngestionService",
    "LockBusyError",
    "RunResult",
    "SourceCadenceError",
    "SourceDisabledError",
]


class SourceDisabledError(Exception):
    """The requested source is disabled in configuration. Zero requests are made."""


class SourceCadenceError(Exception):
    """A run for this source started too recently (source-level cadence).

    Cadence is enforced per source across ALL named scopes, so provider rules
    like Jobicy's one automated pass per hour hold no matter which scope runs.
    Zero requests are made.
    """


@dataclass(frozen=True)
class RunResult:
    run_id: int
    source_key: str
    outcome: RunOutcome
    stop_reason: str
    pages_committed: int
    rows_seen: int
    rows_rejected: int
    rows_inserted: int
    rows_updated: int
    retry_count: int
    elapsed_ms: int
    failure_summary: str | None


SleepFn = Callable[[float], None]
MonotonicFn = Callable[[], float]
NowFn = Callable[[], datetime]


class IngestionService:
    def __init__(
        self,
        engine: Engine,
        http: HttpBudgets,
        *,
        sleep: SleepFn = time.sleep,
        monotonic: MonotonicFn = time.monotonic,
        now: NowFn = lambda: datetime.now(UTC),
        client_factory: Callable[..., httpx.Client] = httpx.Client,
        provider_hosts: frozenset[str] = frozenset(),
        source_tiers: dict[str, int] | None = None,
    ) -> None:
        self._engine = engine
        self._http = http
        self._sleep = sleep
        self._monotonic = monotonic
        self._now = now
        self._client_factory = client_factory
        self._provider_hosts = provider_hosts
        self._source_tiers = source_tiers or {}
        self._session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    def run(
        self,
        provider: Provider,
        source_config: SourceConfig,
        max_pages: int,
        page_size: int | None = None,
        *,
        scope_name: str = "default",
    ) -> RunResult:
        if max_pages < 1:
            raise ValueError("max_pages must be >= 1")
        if not source_config.enabled:
            raise SourceDisabledError(
                f"source {source_config.source_key!r} is disabled; no requests were made"
            )
        size = page_size if page_size is not None else source_config.page_size
        if not 1 <= size <= 100:
            raise ValueError("page_size must be between 1 and 100")

        params = source_config.scope_params(scope_name)
        scope = SearchScope(source_key=source_config.source_key, params=params)
        with IngestionLock(self._engine):
            self._check_cadence(source_config)
            run_id = self._create_run(source_config.source_key, scope_name, scope, max_pages, size)
            return self._run_locked(provider, source_config, scope, run_id, max_pages, size)

    def _check_cadence(self, source_config: SourceConfig) -> None:
        """Refuse a run that starts within the source's run cadence (all scopes)."""
        cadence = source_config.min_run_interval_seconds
        if cadence <= 0:
            return
        session = self._session_factory()
        try:
            last_started = session.execute(
                select(func.max(IngestionRun.started_at)).where(
                    IngestionRun.source_key == source_config.source_key
                )
            ).scalar_one()
        finally:
            session.close()
        if last_started is None:
            return
        elapsed = (self._now() - last_started).total_seconds()
        if elapsed < cadence:
            raise SourceCadenceError(
                f"source {source_config.source_key!r}: last run started {elapsed:.0f}s ago; "
                f"minimum run interval is {cadence:.0f}s across all scopes; no requests were made"
            )

    def _create_run(
        self, source_key: str, scope_name: str, scope: SearchScope, max_pages: int, page_size: int
    ) -> int:
        session = self._session_factory()
        try:
            run = IngestionRun(
                source_key=source_key,
                scope={
                    "scope": scope_name,
                    "params": scope.params,
                    "max_pages": max_pages,
                    "page_size": page_size,
                },
                status=RunStatus.RUNNING,
                outcome=None,
                stop_reason=None,
                started_at=self._now(),
                finished_at=None,
                elapsed_ms=None,
                max_pages=max_pages,
                page_size=page_size,
                pages_committed=0,
                rows_seen=0,
                rows_rejected=0,
                rows_inserted=0,
                rows_updated=0,
                retry_count=0,
                failure_summary=None,
            )
            session.add(run)
            session.commit()
            return int(run.id)
        finally:
            session.close()

    def _run_locked(
        self,
        provider: Provider,
        source_config: SourceConfig,
        scope: SearchScope,
        run_id: int,
        max_pages: int,
        page_size: int,
    ) -> RunResult:
        start = self._monotonic()
        budget = self._http.run_budget_seconds
        # Let the provider's request pacing see the remaining run budget, so a
        # source-level minimum interval can never sleep past the budget.
        set_budget = getattr(provider, "set_remaining_budget", None)
        if callable(set_budget):
            set_budget(lambda: budget - (self._monotonic() - start))
        timeout = httpx.Timeout(
            self._http.read_timeout_seconds, connect=self._http.connect_timeout_seconds
        )
        pages_committed = 0
        rows_seen = rows_rejected = rows_inserted = rows_updated = retry_count = 0
        stop_reason = "exhausted"
        failure: str | None = None
        position: str | None = None
        seen_positions: set[str] = set()

        try:
            with self._client_factory(timeout=timeout) as client:
                while True:
                    if pages_committed >= max_pages:
                        stop_reason = "max_pages"
                        break
                    if self._monotonic() - start >= budget:
                        stop_reason = "run_budget_exceeded"
                        failure = failure or "run_budget_exceeded"
                        break
                    if position is not None:
                        if position in seen_positions:
                            stop_reason = "repeated_cursor"
                            failure = "repeated_cursor"
                            break
                        seen_positions.add(position)

                    page, fetch_failure, retries = self._fetch_with_retries(
                        provider, client, scope, position, page_size, start, budget
                    )
                    retry_count += retries
                    if fetch_failure is not None:
                        stop_reason = fetch_failure
                        failure = fetch_failure
                        break
                    assert page is not None

                    try:
                        counters = self._commit_page(source_config.source_key, run_id, page)
                    except Exception:
                        # The page rolled back; earlier committed pages stay usable.
                        # Finalize the run below with the counters already committed.
                        stop_reason = "page_write_failed"
                        failure = "page_write_failed"
                        break
                    pages_committed += 1
                    rows_seen += counters.rows_seen
                    rows_rejected += counters.rows_rejected
                    rows_inserted += counters.rows_inserted
                    rows_updated += counters.rows_updated

                    if not page.observations and not page.rejected:
                        # A well-formed empty response is a valid observation of
                        # zero matches for this scope.
                        stop_reason = "empty_result"
                        break
                    position = page.next_position
                    if position is None:
                        stop_reason = "exhausted"
                        break
        finally:
            # Provider-owned resources (e.g. a run-scoped MCP client session)
            # are released when the run ends, even on failure.
            close = getattr(provider, "close", None)
            if callable(close):
                close()

        elapsed_ms = int((self._monotonic() - start) * 1000)
        if failure is not None:
            outcome = RunOutcome.PARTIAL if pages_committed > 0 else RunOutcome.FAILED
        elif rows_rejected > 0:
            # A mixed valid/rejected page persists the valid observations but
            # makes the run partial: records were dropped.
            outcome = RunOutcome.PARTIAL
            failure = f"rows_rejected:{rows_rejected}"
        else:
            outcome = RunOutcome.COMPLETED
        self._finalize_run(
            run_id,
            outcome,
            stop_reason,
            pages_committed,
            rows_seen,
            rows_rejected,
            rows_inserted,
            rows_updated,
            retry_count,
            elapsed_ms,
            failure,
        )
        return RunResult(
            run_id=run_id,
            source_key=source_config.source_key,
            outcome=outcome,
            stop_reason=stop_reason,
            pages_committed=pages_committed,
            rows_seen=rows_seen,
            rows_rejected=rows_rejected,
            rows_inserted=rows_inserted,
            rows_updated=rows_updated,
            retry_count=retry_count,
            elapsed_ms=elapsed_ms,
            failure_summary=failure,
        )

    def _fetch_with_retries(
        self,
        provider: Provider,
        client: httpx.Client,
        scope: SearchScope,
        position: str | None,
        page_size: int,
        start: float,
        budget: float,
    ) -> tuple[ObservationPage | None, str | None, int]:
        """Returns (page, None, retries) or (None, failure stop reason, retries).

        Retries transient errors and 429s with backoff and jitter, honoring
        Retry-After, and stops when retrying would exceed the run budget.
        """
        retries = 0
        attempts = self._http.attempts_per_page
        for attempt in range(1, attempts + 1):
            remaining = budget - (self._monotonic() - start)
            if remaining <= 0:
                return None, "run_budget_exceeded", retries
            # Bound this request by what is left of the run budget.
            client.timeout = httpx.Timeout(
                min(self._http.read_timeout_seconds, remaining),
                connect=min(self._http.connect_timeout_seconds, remaining),
            )
            try:
                page = provider.fetch_page(client, scope, position, page_size)
                return page, None, retries
            except RunBudgetExceededError:
                # Pacing hit the run budget; no request is sent past it.
                return None, "run_budget_exceeded", retries
            except (ThrottledError, TransportError) as exc:
                retries += 1
                wait = 0.5 * (2 ** (attempt - 1)) + random.uniform(0, 0.25)
                if isinstance(exc, ThrottledError) and exc.retry_after is not None:
                    wait = max(wait, exc.retry_after)
                if self._monotonic() - start + wait > budget:
                    return None, "run_budget_exceeded", retries
                self._sleep(wait)
            except (PermanentRequestError, InvalidResponseError) as exc:
                # Not retryable: the page fails immediately.
                return None, f"page_failed:{exc.kind}", retries
            except FetchError as exc:
                return None, f"page_failed:{exc.kind}", retries
        return None, "retry_exhausted", retries

    def _commit_page(self, source_key: str, run_id: int, page: ObservationPage) -> PageCounters:
        session = self._session_factory()
        try:
            counters = apply_page(
                session,
                source_key,
                page,
                self._now(),
                source_tier=self._source_tiers.get(source_key, 1),
                provider_hosts=self._provider_hosts,
            )
            session.execute(
                text(
                    "UPDATE ingestion_runs SET pages_committed = pages_committed + 1, "
                    "rows_seen = rows_seen + :seen, rows_rejected = rows_rejected + :rej, "
                    "rows_inserted = rows_inserted + :ins, rows_updated = rows_updated + :upd "
                    "WHERE id = :run_id"
                ),
                {
                    "seen": counters.rows_seen,
                    "rej": counters.rows_rejected,
                    "ins": counters.rows_inserted,
                    "upd": counters.rows_updated,
                    "run_id": run_id,
                },
            )
            session.commit()
            return counters
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

    def _finalize_run(
        self,
        run_id: int,
        outcome: RunOutcome,
        stop_reason: str,
        pages_committed: int,
        rows_seen: int,
        rows_rejected: int,
        rows_inserted: int,
        rows_updated: int,
        retry_count: int,
        elapsed_ms: int,
        failure: str | None,
    ) -> None:
        session = self._session_factory()
        try:
            session.execute(
                text(
                    "UPDATE ingestion_runs SET status = :status, outcome = :outcome, "
                    "stop_reason = :reason, finished_at = :now, elapsed_ms = :elapsed, "
                    "retry_count = :retries, failure_summary = :failure "
                    "WHERE id = :run_id"
                ),
                {
                    "status": RunStatus.FINISHED.value,
                    "outcome": outcome.value,
                    "reason": stop_reason,
                    "now": self._now(),
                    "elapsed": elapsed_ms,
                    "retries": retry_count,
                    "failure": failure,
                    "run_id": run_id,
                },
            )
            session.commit()
        finally:
            session.close()
