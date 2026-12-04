"""The ingestion runner: one source, bounded pages, one lock, atomic page commits.

Network calls and retry waits stay outside write transactions. A page and its
counters commit atomically; a failed page rolls back. Partial or failed runs
exit nonzero at the CLI and preserve earlier committed pages.

M02D operational additions:
- Source-level request limits are enforced across invocations via the
  persistent request ledger (roleradar.ingestion.ledger) wired into the
  provider's pacing gate.
- `scope_name="next"` resolves to the source's least-recently-run named scope
  (deterministic rotation; never-run scopes first, ties by name), so multiple
  scopes are serviced over time without extra provider passes.
- Retention enforcement (roleradar.catalog.retention) runs at the end of every
  run for the source's configured policy and is counted on the run record.

M03B availability/lifecycle additions (ADR 0005):
- A complete-board page (`snapshot=complete_board`) is validated against the
  trusted coverage baseline inside the page's transaction: a validated
  snapshot commits its listed observations, its coverage baseline and its
  omission/unlisting negatives atomically; a suspicious snapshot (empty for a
  formerly populated board, losing more than half of the trusted raw count,
  schema drift, wrong-tenant evidence) is quarantined — counts recorded for
  review, nothing ingested, no negatives applied.
- A source with a status route (Jobicy) runs bounded status batches INSIDE its
  own eligible pass — same lock, cadence, request groups, retry budget and
  pacing, never a parallel poller. Batch failures preserve committed feed
  pages and update attempt health alone; counters stay separate from the
  discovery-run denominators.
- A source with `avoid_minute` set is skipped (zero requests) when the run
  starts in that wall-clock minute (Jobicy asks for passes away from minute 00).

M03C failure isolation (M03 brief, operations):
- Unexpected source-local adapter errors are contained at the provider
  boundary: the run is finalized with a sanitized category
  (`adapter_error:<ExceptionType>`, never messages/payloads) and its already
  committed counters, provider resources are closed (a cleanup failure is
  recorded sanitized as `cleanup_error:<ExceptionType>`), and the pass
  CONTINUES with the next enabled source.
- Database connection, migration/schema, ledger and catalog-invariant
  failures are infrastructure (`InfrastructureError`): the affected write
  rolls back, the run is finalized with `infrastructure_error:<category>`
  (never as source success), and the whole pass STOPS — remaining sources are
  not started. Process-control exceptions (KeyboardInterrupt/SystemExit) are
  never caught or reclassified; the writer lock reconciles the interrupted
  run on its next acquisition.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from sqlalchemy import func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from roleradar.catalog.lifecycle import (
    apply_status_batch,
    commit_snapshot,
    decide_snapshot,
    record_status_attempt_failure,
    select_recheck_due_ids,
)
from roleradar.catalog.planner import MatchingConfig
from roleradar.catalog.retention import enforce_retention
from roleradar.catalog.service import PageCounters, apply_page
from roleradar.config import HttpBudgets, RequestGroup, SourceConfig
from roleradar.domain import (
    FetchError,
    InvalidResponseError,
    ObservationPage,
    PermanentRequestError,
    RunBudgetExceededError,
    SearchScope,
    StatusBatch,
    ThrottledError,
    TransportError,
)
from roleradar.ingestion.embargo import (
    EmbargoRecoveryUnreadableError,
    EmbargoStore,
    embargo_scope,
)
from roleradar.ingestion.ledger import RequestLedger, host_of_url
from roleradar.ingestion.lock import InfrastructureError, IngestionLock, LockBusyError
from roleradar.models import IngestionRun, RunOutcome, RunStatus
from roleradar.providers.base import Provider, install_pacing_hooks
from roleradar.registry import BoardBindingConflictError, sync_board_bindings

__all__ = [
    "BoardBindingConflictError",
    "InfrastructureError",
    "IngestionService",
    "LockBusyError",
    "RunResult",
    "SourceCadenceError",
    "SourceDisabledError",
]


def _infrastructure(exc: BaseException) -> InfrastructureError:
    """Classify a non-provider failure as an infrastructure error.

    Database connection, migration/schema, ledger and catalog-invariant
    failures are infrastructure: they roll back, surface distinctly and stop
    the pass. The category is a short sanitized label with the exception type
    name only — never messages, SQL or payloads.
    """
    if isinstance(exc, InfrastructureError):
        return exc
    if isinstance(exc, SQLAlchemyError):
        return InfrastructureError("db", f"database failure: {type(exc).__name__}")
    return InfrastructureError("catalog", f"catalog/ledger failure: {type(exc).__name__}")


class SourceDisabledError(Exception):
    """The requested source is disabled in configuration. Zero requests are made."""


class SourceCadenceError(Exception):
    """A run for this source started too recently (source-level cadence).

    Cadence is enforced per source across ALL named scopes, so provider rules
    like Jobicy's one automated pass per hour hold no matter which scope runs.
    Zero requests are made.
    """


def source_eligibility(
    session_factory: sessionmaker[Session], source_config: SourceConfig, now: datetime
) -> tuple[bool, datetime | None]:
    """(eligible_now, next_eligible_at) for one source under its run cadence.

    Eligibility derives from the LATEST RUN's start time only — never from a
    count of missed ticks — so a Mac that slept through several cadence windows
    becomes eligible exactly once and never generates a catch-up backlog.
    `next_eligible_at` is None when the source has no cadence or has never run.
    """
    cadence = source_config.min_run_interval_seconds
    sess = session_factory()
    try:
        last_started = sess.execute(
            select(func.max(IngestionRun.started_at)).where(
                IngestionRun.source_key == source_config.source_key
            )
        ).scalar_one()
    finally:
        sess.close()
    if cadence <= 0 or last_started is None:
        return True, None
    next_at = last_started + timedelta(seconds=cadence)
    return now >= next_at, next_at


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
    retention_removed: int = 0
    scope_name: str = "default"
    # M03B lifecycle counters, separate from discovery-run denominators.
    status_batches: int = 0
    status_ids_checked: int = 0
    status_failures: int = 0


SleepFn = Callable[[float], None]
MonotonicFn = Callable[[], float]
NowFn = Callable[[], datetime]

# Sentinel scope name selecting the source's next scope by rotation.
NEXT_SCOPE = "next"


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
        source_tiers: dict[str, int] | None = None,
        matching: MatchingConfig | None = None,
        request_groups: tuple[RequestGroup, ...] = (),
        embargo_marker_dir: Path | None = None,
    ) -> None:
        self._engine = engine
        self._http = http
        self._sleep = sleep
        self._monotonic = monotonic
        self._now = now
        self._client_factory = client_factory
        self._source_tiers = source_tiers or {}
        self._matching = matching or MatchingConfig()
        self._request_groups = request_groups
        self._session_factory = sessionmaker(bind=engine, expire_on_commit=False)
        self._ledger = RequestLedger(engine, now=now)
        self._embargo_store = EmbargoStore(engine, now=now, marker_dir=embargo_marker_dir)

    def _embargo_wait(
        self, host: str | None, groups: tuple[tuple[str, int, float, float], ...], source_key: str
    ) -> float | None:
        """M04F: seconds until the scope's durable provider embargo expires
        (0 when none), or None when the store is unreadable (fail closed).
        Raises nothing itself; SQLAlchemyError is caught by the caller."""
        scope = embargo_scope(host, groups, source_key)
        expiry = self._embargo_store.active_expiry(scope)
        if expiry is None:
            return 0.0
        return max(0.0, (expiry - self._now()).total_seconds())

    def _groups_for_host(self, host: str | None) -> tuple[tuple[str, int, float, float], ...]:
        """Configured shared request groups containing `host`, as gate tuples."""
        if not host:
            return ()
        wanted = host.lower()
        return tuple(
            (
                g.name,
                g.max_requests_in_window,
                g.request_window_seconds,
                g.min_request_interval_seconds,
            )
            for g in self._request_groups
            if wanted in {h.lower() for h in g.hosts}
        )

    def _sync_bindings(self) -> None:
        """M04A: persist/validate durable board bindings under the writer lock.

        Raises BoardBindingConflictError (before any request or mutation) when
        a populated namespace's durable binding conflicts with the reviewed
        registry; database failures are infrastructure.
        """
        session = self._session_factory()
        try:
            sync_board_bindings(
                session, self._matching.boards, self._now(), self._matching.source_vendors
            )
            session.commit()
        except BoardBindingConflictError:
            session.rollback()
            raise
        except SQLAlchemyError as exc:
            session.rollback()
            raise _infrastructure(exc) from exc
        finally:
            session.close()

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
        with IngestionLock(self._engine):
            return self.run_under_lock(
                provider, source_config, max_pages, size, scope_name=scope_name
            )

    def run_under_lock(
        self,
        provider: Provider,
        source_config: SourceConfig,
        max_pages: int,
        page_size: int,
        *,
        scope_name: str = "default",
    ) -> RunResult:
        """Run one source while the caller already holds the ingestion lock.

        Used by `ingest --all` and the scheduler, which hold ONE lock for a
        whole pass over all enabled sources (one run record per source).
        """
        if max_pages < 1:
            raise ValueError("max_pages must be >= 1")
        if not source_config.enabled:
            raise SourceDisabledError(
                f"source {source_config.source_key!r} is disabled; no requests were made"
            )
        if not 1 <= page_size <= 100:
            raise ValueError("page_size must be between 1 and 100")
        # M04A (ADR 0006): sync/validate the durable board bindings BEFORE the
        # run record is created — a config edit that reassigns a populated
        # namespace fails here, before any provider request or catalog
        # mutation, with an actionable diagnostic.
        self._sync_bindings()
        requested_scope = scope_name
        if scope_name == NEXT_SCOPE:
            scope_name = self._next_scope_name(source_config)
        params = source_config.scope_params(scope_name)
        scope = SearchScope(source_key=source_config.source_key, params=params)
        # M03B: where a wall-clock schedule is configured, skip runs starting in
        # the source's avoid minute (e.g. Jobicy asks for passes away from
        # minute 00) with zero requests.
        if (
            source_config.avoid_minute is not None
            and self._now().minute == source_config.avoid_minute
        ):
            raise SourceCadenceError(
                f"source {source_config.source_key!r}: wall-clock minute "
                f"{source_config.avoid_minute:02d} is avoided for this source; "
                f"no requests were made"
            )
        try:
            self._check_cadence(source_config)
            run_id = self._create_run(
                source_config.source_key, scope_name, scope, max_pages, page_size, requested_scope
            )
        except SQLAlchemyError as exc:
            # Run-record/cadence database failure: infrastructure, not a
            # source failure — stop the pass.
            raise _infrastructure(exc) from exc
        # Cross-invocation request limits: wire the provider's pacing gate to
        # the persistent ledger for this run, plus any shared provider/host
        # request groups the called host belongs to (zero effect on refused
        # runs).
        host = host_of_url(source_config.base_url)
        groups = self._groups_for_host(host)
        install_pacing_hooks(
            provider,
            ledger=self._ledger,
            source_key=source_config.source_key,
            window_cap=source_config.max_requests_in_window,
            window_seconds=source_config.request_window_seconds,
            host=host,
            now=self._now,
            groups=groups,
        )
        # M04F: a durable provider-enforced embargo (Retry-After) on the
        # scope (shared request group, else host, else source) is checked
        # here under the same writer lock on every ingestion path, exactly
        # like on the live lookup/search paths and the probe diagnostic: an
        # active embargo refuses the run with zero requests (sanitized).
        # A store failure fails closed the same way.
        try:
            embargo_wait = self._embargo_wait(host, groups, source_config.source_key)
        except EmbargoRecoveryUnreadableError:
            raise SourceCadenceError(
                f"source {source_config.source_key!r}: unreadable embargo recovery marker(s) "
                "on disk — every scope fails closed until resolved (intervention required); "
                "no requests were made"
            ) from None
        except SQLAlchemyError:
            embargo_wait = None
        if embargo_wait is None:
            raise SourceCadenceError(
                f"source {source_config.source_key!r}: request accounting is unavailable "
                "(embargo store); no requests were made"
            )
        if embargo_wait > 0:
            raise SourceCadenceError(
                f"source {source_config.source_key!r}: provider embargo active for about "
                f"{int(embargo_wait)}s more; no requests were made"
            )
        set_matching = getattr(provider, "set_matching", None)
        if callable(set_matching):
            set_matching(self._matching)
        result = self._run_locked(provider, source_config, scope, run_id, max_pages, page_size)
        # Retention enforcement for this source's policy, counted on the run.
        try:
            session = self._session_factory()
            try:
                report = enforce_retention(
                    session, source_config, self._now(), matching=self._matching
                )
                session.commit()
            finally:
                session.close()
            if report.removed:
                session = self._session_factory()
                try:
                    session.execute(
                        text("UPDATE ingestion_runs SET retention_removed = :n WHERE id = :run_id"),
                        {"n": report.removed, "run_id": run_id},
                    )
                    session.commit()
                finally:
                    session.close()
            # Keep the operational ledger bounded.
            self._ledger.prune()
        except Exception as exc:
            # Retention/ledger failures are catalog-invariant or database
            # failures: infrastructure — roll back, surface distinctly, stop
            # the pass instead of claiming source success.
            raise _infrastructure(exc) from exc
        return replace(result, retention_removed=report.removed, scope_name=scope_name)

    def _next_scope_name(self, source_config: SourceConfig) -> str:
        """Deterministic scope rotation: least-recently-run scope of the source.

        Never-run scopes come first (sorted by name); ties break by scope name.
        The chosen scope is recorded on the run record, so rotation is
        observable. Rotation never triggers extra provider passes: the
        source-level run cadence still gates how often the source runs at all.
        """
        session = self._session_factory()
        try:
            rows = session.execute(
                select(IngestionRun.scope, IngestionRun.started_at).where(
                    IngestionRun.source_key == source_config.source_key
                )
            ).all()
        finally:
            session.close()
        last_run: dict[str, datetime] = {}
        for scope_json, started in rows:
            name = (
                str(scope_json.get("scope", "default"))
                if isinstance(scope_json, dict)
                else "default"
            )
            if name not in last_run or started > last_run[name]:
                last_run[name] = started
        scopes = source_config.all_scopes()
        never_run = sorted(name for name in scopes if name not in last_run)
        if never_run:
            return never_run[0]
        return min(scopes, key=lambda name: (last_run[name], name))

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
        self,
        source_key: str,
        scope_name: str,
        scope: SearchScope,
        max_pages: int,
        page_size: int,
        requested_scope: str | None = None,
    ) -> int:
        session = self._session_factory()
        try:
            run_scope: dict[str, object] = {
                "scope": scope_name,
                "params": scope.params,
                "max_pages": max_pages,
                "page_size": page_size,
            }
            if requested_scope is not None and requested_scope != scope_name:
                # Observable rotation: "next" resolved to a concrete scope.
                run_scope["requested_scope"] = requested_scope
            run = IngestionRun(
                source_key=source_key,
                scope=run_scope,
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
        status_batches = status_ids = status_failures = 0
        infra: InfrastructureError | None = None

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
                        counters, snapshot_outcome, snapshot_ingested = self._commit_page(
                            source_config.source_key, run_id, page
                        )
                    except Exception as exc:
                        # The page rolled back; earlier committed pages stay
                        # usable. The write path is catalog + database only
                        # (no provider code), so ANY failure here is
                        # infrastructure — connection, migration/schema,
                        # ledger, invariant — never an ordinary source
                        # failure: surface it distinctly and stop the pass.
                        raise _infrastructure(exc) from exc
                    pages_committed += 1
                    rows_seen += counters.rows_seen
                    rows_rejected += counters.rows_rejected
                    rows_inserted += counters.rows_inserted
                    rows_updated += counters.rows_updated
                    if page.snapshot is not None:
                        # Present-but-unlisted rows are accounted coverage rows,
                        # not feed observations and not rejections.
                        rows_seen += len(page.snapshot.unlisted_ids)
                    if (
                        snapshot_outcome is not None
                        and snapshot_outcome != "validated"
                        and not snapshot_ingested
                    ):
                        # Suspicious snapshot: quarantined (counts recorded for
                        # review; nothing ingested, no negatives applied).
                        stop_reason = f"snapshot_{snapshot_outcome}"
                        failure = stop_reason
                        break

                    if not page.observations and not page.rejected:
                        # A well-formed empty response is a valid observation of
                        # zero matches for this scope.
                        stop_reason = "empty_result"
                        break
                    position = page.next_position
                    if position is None:
                        stop_reason = "exhausted"
                        break
                # M03B status phase: runs INSIDE this source's eligible pass,
                # after the feed pages, through the same client/pacing gate
                # (source limits + shared request groups), bounded by its own
                # batch budget and the remaining run budget. A status failure
                # preserves the committed feed pages and reports its own
                # outcome via the run's lifecycle counters.
                if infra is None and (
                    failure is None or stop_reason in ("exhausted", "max_pages", "empty_result")
                ):
                    status_batches, status_ids, status_failures = self._run_status_phase(
                        provider, source_config, client, run_id, start, budget
                    )
        except InfrastructureError as exc:
            # Infrastructure failure (database/migration/ledger/catalog
            # invariant): finalize the run distinctly with the already
            # committed counters, then re-raise so the pass stops.
            infra = exc
            stop_reason = "infrastructure_error"
            failure = f"infrastructure_error:{exc.category}"
        finally:
            # Provider-owned resources (e.g. a run-scoped MCP client session)
            # are released when the run ends, even on failure. A cleanup
            # failure is source-local: record it sanitized and continue; a
            # database failure during cleanup is infrastructure.
            close = getattr(provider, "close", None)
            if callable(close):
                try:
                    close()
                except SQLAlchemyError as exc:
                    if infra is None:
                        infra = _infrastructure(exc)
                        stop_reason = "infrastructure_error"
                        failure = f"infrastructure_error:{infra.category}"
                except Exception as exc:
                    cleanup = f"cleanup_error:{type(exc).__name__}"[:50]
                    failure = f"{failure}+{cleanup}" if failure else cleanup

        elapsed_ms = int((self._monotonic() - start) * 1000)
        if infra is not None:
            # Recover the durable status counters already committed by earlier
            # successful batches: _finalize_run writes them absolutely, so the
            # in-memory values (still zero when the status phase raised) must
            # not overwrite them — the stored verification facts survive and
            # eval-report must keep counting them (PR #9 review).
            with suppress(Exception):
                with self._session_factory() as session:
                    row = session.execute(
                        select(
                            IngestionRun.status_batches,
                            IngestionRun.status_ids_checked,
                            IngestionRun.status_failures,
                        ).where(IngestionRun.id == run_id)
                    ).one_or_none()
                if row is not None:
                    status_batches = max(status_batches, row[0] or 0)
                    status_ids = max(status_ids, row[1] or 0)
                    status_failures = max(status_failures, row[2] or 0)
            # Finalize distinctly (never as source success), best effort: a
            # broken database also breaks finalization, and the writer lock's
            # next acquisition reconciles the stale running run to
            # failed/interrupted.
            with suppress(Exception):
                self._finalize_run(
                    run_id,
                    RunOutcome.FAILED,
                    "infrastructure_error",
                    pages_committed,
                    rows_seen,
                    rows_rejected,
                    rows_inserted,
                    rows_updated,
                    retry_count,
                    elapsed_ms,
                    failure,
                    status_batches,
                    status_ids,
                    status_failures,
                )
            raise infra
        if failure is not None:
            outcome = RunOutcome.PARTIAL if pages_committed > 0 else RunOutcome.FAILED
        elif rows_rejected > 0:
            # A mixed valid/rejected page persists the valid observations but
            # makes the run partial: records were dropped.
            outcome = RunOutcome.PARTIAL
            failure = f"rows_rejected:{rows_rejected}"
        else:
            outcome = RunOutcome.COMPLETED
        try:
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
                status_batches,
                status_ids,
                status_failures,
            )
        except Exception as exc:
            raise _infrastructure(exc) from exc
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
            status_batches=status_batches,
            status_ids_checked=status_ids,
            status_failures=status_failures,
        )

    def _run_status_phase(
        self,
        provider: Provider,
        source_config: SourceConfig,
        client: httpx.Client,
        run_id: int,
        start: float,
        budget: float,
    ) -> tuple[int, int, int]:
        """Bounded direct-status batches inside the source's own pass (M03B).

        Only sources with a configured status route participate (Jobicy).
        IDs are selected oldest-attempt-first with stable ties so capped
        budgets cannot starve the same IDs; each batch goes through the same
        pacing gate, request groups and retry budget as feed pages.
        """
        fetch_status = getattr(provider, "fetch_status_batch", None)
        availability = source_config.availability
        if not callable(fetch_status) or not availability.has_status_route:
            return 0, 0, 0
        max_batches = availability.status_max_batches_per_run
        if max_batches <= 0:
            return 0, 0, 0
        batch_size = max(1, min(availability.status_batch_size, 100))
        batches = ids_checked = failures = 0
        while batches < max_batches:
            if self._monotonic() - start >= budget:
                break
            session = self._session_factory()
            try:
                due = select_recheck_due_ids(
                    session, source_config.source_key, batch_size, self._now(), availability
                )
            finally:
                session.close()
            if not due:
                break
            batch, failure_kind, _status_retries = self._fetch_status_with_retries(
                provider, client, due, start, budget
            )
            if batch is None:
                # Failed request: attempt health alone, feed pages preserved.
                failures += 1
                self._record_status_failure(source_config.source_key, due, failure_kind or "failed")
                break
            receipt = self._now()
            session = self._session_factory()
            try:
                apply_status_batch(session, source_config.source_key, batch, receipt, self._now())
                session.execute(
                    text(
                        "UPDATE ingestion_runs SET status_batches = status_batches + 1, "
                        "status_ids_checked = status_ids_checked + :n "
                        "WHERE id = :run_id"
                    ),
                    {"n": len(batch.results), "run_id": run_id},
                )
                session.commit()
            except Exception as exc:
                # A database/catalog write failure here is infrastructure, not
                # an ordinary status failure: roll back, surface distinctly and
                # stop the pass (the committed feed pages stay committed).
                # Process-control exceptions (KeyboardInterrupt/SystemExit)
                # are BaseException and are never caught here.
                session.rollback()
                raise _infrastructure(exc) from exc
            finally:
                session.close()
            batches += 1
            ids_checked += len(batch.results)
        # Update the run's failure counter for the status phase.
        if failures:
            session = self._session_factory()
            try:
                session.execute(
                    text(
                        "UPDATE ingestion_runs SET status_failures = status_failures + :n "
                        "WHERE id = :run_id"
                    ),
                    {"n": failures, "run_id": run_id},
                )
                session.commit()
            except SQLAlchemyError as exc:
                # The counter write itself failed: a database failure must not
                # be silently swallowed.
                session.rollback()
                raise _infrastructure(exc) from exc
            finally:
                session.close()
        return batches, ids_checked, failures

    def _record_status_failure(
        self, source_key: str, external_ids: list[str], outcome: str
    ) -> None:
        """Record attempt health for a failed status batch (never the status)."""
        session = self._session_factory()
        try:
            record_status_attempt_failure(session, source_key, external_ids, outcome, self._now())
            session.commit()
        except SQLAlchemyError as exc:
            # A failed attempt-health WRITE is a database failure: it must not
            # be silently treated as an ordinary status failure.
            session.rollback()
            raise _infrastructure(exc) from exc
        except Exception:
            # Attempt health is best-effort metadata; never mask the original
            # failure. Process-control exceptions (BaseException) propagate.
            session.rollback()
        finally:
            session.close()

    def _fetch_status_with_retries(
        self,
        provider: Provider,
        client: httpx.Client,
        ids: list[str],
        start: float,
        budget: float,
    ) -> tuple[StatusBatch | None, str | None, int]:
        """Same retry budget/pacing as feed pages; returns (batch, failure, retries)."""
        retries = 0
        attempts = self._http.attempts_per_page
        for attempt in range(1, attempts + 1):
            remaining = budget - (self._monotonic() - start)
            if remaining <= 0:
                return None, "run_budget_exceeded", retries
            client.timeout = httpx.Timeout(
                min(self._http.read_timeout_seconds, remaining),
                connect=min(self._http.connect_timeout_seconds, remaining),
            )
            try:
                batch = provider.fetch_status_batch(client, ids, now=self._now())  # type: ignore[attr-defined]
                return batch, None, retries
            except RunBudgetExceededError:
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
                return None, f"status_failed:{exc.kind}", retries
            except FetchError as exc:
                return None, f"status_failed:{exc.kind}", retries
            except SQLAlchemyError as exc:
                # A ledger/pacing database failure inside the provider call is
                # infrastructure, not a provider failure.
                raise _infrastructure(exc) from exc
            except Exception as exc:
                # Unexpected adapter error, contained at the provider boundary:
                # sanitized category (exception type name only, never the
                # message or payload).
                return None, f"adapter_error:{type(exc).__name__}"[:50], retries
        return None, "retry_exhausted", retries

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
            except SQLAlchemyError as exc:
                # A ledger/pacing database failure inside the provider call is
                # infrastructure, not a provider failure.
                raise _infrastructure(exc) from exc
            except Exception as exc:
                # Unexpected adapter error, contained at the provider boundary:
                # sanitized category (exception type name only, never the
                # message or payload).
                return None, f"adapter_error:{type(exc).__name__}"[:50], retries
        return None, "retry_exhausted", retries

    def _commit_page(
        self, source_key: str, run_id: int, page: ObservationPage
    ) -> tuple[PageCounters, str | None, bool]:
        """Commit one page atomically; returns (counters, snapshot outcome, ingested).

        M03B: when the page carries a complete-board snapshot, the coverage
        decision is made inside this transaction. A VALIDATED snapshot
        commits observations + baseline + omission/unlisting negatives
        together. A quarantined snapshot commits only its review counts on
        board_coverage — unless the drift is solely dropped (unmappable)
        rows, in which case the per-row validated listed observations are
        still ingested while the baseline and all negatives stay quarantined.
        """
        session = self._session_factory()
        try:
            snapshot_outcome: str | None = None
            ingested = True
            if page.snapshot is not None:
                decision = decide_snapshot(session, source_key, page.snapshot, self._now())
                snapshot_outcome = decision.outcome
                ingested = decision.ingest_positives
                if ingested:
                    counters = apply_page(
                        session,
                        source_key,
                        page,
                        self._now(),
                        source_tier=self._source_tiers.get(source_key, 1),
                        matching=self._matching,
                    )
                    # Coverage and its negative transition commit atomically
                    # with the page write that proved them.
                    commit_snapshot(
                        session, source_key, page.snapshot, run_id, self._now(), decision
                    )
                else:
                    # Quarantined: record counts + reason for review only.
                    commit_snapshot(
                        session, source_key, page.snapshot, run_id, self._now(), decision
                    )
                    counters = PageCounters(
                        rows_seen=len(page.snapshot.raw_ids),
                        rows_rejected=len(page.rejected),
                        rows_inserted=0,
                        rows_updated=0,
                    )
            else:
                counters = apply_page(
                    session,
                    source_key,
                    page,
                    self._now(),
                    source_tier=self._source_tiers.get(source_key, 1),
                    matching=self._matching,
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
            return counters, snapshot_outcome, ingested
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
        status_batches: int = 0,
        status_ids_checked: int = 0,
        status_failures: int = 0,
    ) -> None:
        session = self._session_factory()
        try:
            session.execute(
                text(
                    "UPDATE ingestion_runs SET status = :status, outcome = :outcome, "
                    "stop_reason = :reason, finished_at = :now, elapsed_ms = :elapsed, "
                    "retry_count = :retries, failure_summary = :failure, "
                    "status_batches = :sb, status_ids_checked = :si, "
                    "status_failures = :sf "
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
                    "sb": status_batches,
                    "si": status_ids_checked,
                    "sf": status_failures,
                    "run_id": run_id,
                },
            )
            session.commit()
        finally:
            session.close()
