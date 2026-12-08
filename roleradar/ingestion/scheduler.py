"""Local scheduling and `ingest --all` (M02D, WS-7).

One in-process loop, one ingestion lock per pass, one run record per source —
no queue, no distributed workers. `run_all_pass` services every ENABLED source
once (skipping disabled/lookup-only sources with zero requests, and skipping
sources whose source-level cadence has not elapsed). `run_schedule` repeats
that pass every `tick_seconds` until stopped; SIGINT/SIGTERM shut it down
cleanly after the current source finishes.

Missed runs while the Mac sleeps never accumulate: eligibility derives from the
latest run's start time (see `source_eligibility`), so downtime produces at most
one run per source on wake, never a backlog of catch-up requests.

M03C failure isolation: unexpected source-local adapter failures are contained
inside the run (sanitized category, committed counters, provider resources
closed) and the pass continues with the next enabled source; infrastructure
failures (InfrastructureError) stop the whole pass and are surfaced distinctly
(exit code 5), never as ordinary source failures.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Event

import httpx
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from roleradar.catalog.planner import MatchingConfig
from roleradar.catalog.retention import enforce_retention_for_all
from roleradar.config import Config, HttpBudgets, embargo_marker_dir
from roleradar.ingestion.lock import InfrastructureError, IngestionLock, LockBusyError
from roleradar.ingestion.service import (
    NEXT_SCOPE,
    IngestionService,
    SourceCadenceError,
    SourceDisabledError,
    source_eligibility,
)
from roleradar.models import RunOutcome
from roleradar.providers.base import build_provider
from roleradar.registry import BoardBindingConflictError, sync_board_bindings

LogFn = Callable[[str], None]


@dataclass(frozen=True)
class SourcePass:
    """One source's outcome in an `ingest --all` / schedule pass."""

    source_key: str
    status: str  # "ran" | "cadence-skip" | "scope-skip" | "error"
    detail: str
    outcome: RunOutcome | None = None
    run_id: int | None = None
    scope_name: str | None = None
    retention_removed: int = 0


def run_all_pass(
    engine: Engine,
    http: HttpBudgets,
    config: Config,
    *,
    max_pages: int,
    page_size: int | None = None,
    scope_name: str = NEXT_SCOPE,
    stop_event: Event | None = None,
    source_tiers: dict[str, int],
    matching: MatchingConfig,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    client_factory: Callable[..., httpx.Client] = httpx.Client,
    log: LogFn = print,
) -> tuple[int, list[SourcePass]]:
    """Run every enabled source once under ONE lock. Returns (exit_code, passes).

    Disabled and lookup-only sources are skipped with zero requests. A source
    whose cadence has not elapsed is skipped (no run record, zero requests) —
    normal operation, not an error. If `stop_event` is set (SIGINT/SIGTERM),
    the pass stops after the current source instead of starting the remaining
    ones. Exit codes follow the single-source ingest: 0 all attempted runs
    completed, 1 any partial/failed, 2 config error (unregistered kind),
    3 lock busy (raised as LockBusyError). M03C: an infrastructure failure
    (database/migration/ledger/catalog invariant) is raised as
    InfrastructureError and STOPS the pass — remaining sources are not
    started and nothing is claimed as source success.
    """
    service = IngestionService(
        engine,
        http,
        sleep=sleep,
        monotonic=monotonic,
        now=now,
        client_factory=client_factory,
        source_tiers=source_tiers,
        matching=matching,
        request_groups=config.request_groups,
        embargo_marker_dir=embargo_marker_dir(config),
    )
    session_factory: sessionmaker[Session] = service._session_factory
    passes: list[SourcePass] = []
    with IngestionLock(engine):
        # M04A (ADR 0006): sync/validate the durable board bindings FIRST — a
        # config edit that reassigns a populated namespace raises
        # BoardBindingConflictError before any provider request or catalog
        # mutation (and before the policies upsert below).
        session = session_factory()
        try:
            sync_board_bindings(session, matching.boards, now(), matching.source_vendors)
            session.commit()
        except BoardBindingConflictError:
            session.rollback()
            raise
        except SQLAlchemyError as exc:
            session.rollback()
            raise InfrastructureError(
                "db", f"database failure syncing board bindings: {type(exc).__name__}"
            ) from exc
        finally:
            session.close()
        # Persist the active per-source policies so retention obligations stay
        # enforceable even if a source is later removed from configuration
        # (M03B source_policies store).
        session = session_factory()
        try:
            from roleradar.catalog.policies import upsert_source_policies

            upsert_source_policies(session, config.sources, now())
            session.commit()
        except SQLAlchemyError as exc:
            raise InfrastructureError(
                "db", f"database failure persisting source policies: {type(exc).__name__}"
            ) from exc
        finally:
            session.close()
        enabled = sorted(k for k, s in config.sources.items() if s.enabled)
        for key in enabled:
            if stop_event is not None and stop_event.is_set():
                # Shutdown requested during an earlier source's run: stop
                # after the current source; do not start the remaining ones.
                log(f"schedule: stop requested; skipping remaining sources ({key} and later)")
                break
            source_config = config.sources[key]
            if scope_name != NEXT_SCOPE and scope_name not in source_config.all_scopes():
                passes.append(SourcePass(key, "scope-skip", f"source has no scope {scope_name!r}"))
                log(f"skip {key}: no scope {scope_name!r}")
                continue
            try:
                provider = build_provider(source_config, sleep=sleep, monotonic=monotonic)
            except ValueError as exc:
                passes.append(SourcePass(key, "error", str(exc)))
                log(f"error {key}: {exc}")
                continue
            try:
                result = service.run_under_lock(
                    provider,
                    source_config,
                    max_pages,
                    page_size if page_size is not None else source_config.page_size,
                    scope_name=scope_name,
                )
            except SourceCadenceError as exc:
                passes.append(SourcePass(key, "cadence-skip", str(exc)))
                log(f"skip {key}: {exc}")
                continue
            except SourceDisabledError as exc:
                passes.append(SourcePass(key, "cadence-skip", str(exc)))
                log(f"skip {key}: {exc}")
                continue
            except InfrastructureError as exc:
                # Infrastructure failure (database/migration/ledger/catalog
                # invariant): surface it distinctly and STOP the pass — do not
                # start the remaining sources or claim source success.
                passes.append(SourcePass(key, "error", f"infrastructure_error:{exc.category}"))
                log(
                    f"infrastructure_error {key}: category={exc.category}; "
                    "stopping the pass — remaining sources not started"
                )
                raise
            passes.append(
                SourcePass(
                    key,
                    "ran",
                    f"outcome={result.outcome.value} stop_reason={result.stop_reason} "
                    f"pages={result.pages_committed} seen={result.rows_seen} "
                    f"inserted={result.rows_inserted} updated={result.rows_updated} "
                    f"retries={result.retry_count} retention_removed={result.retention_removed} "
                    f"status_batches={result.status_batches} "
                    f"status_ids={result.status_ids_checked} "
                    f"status_failures={result.status_failures}",
                    outcome=result.outcome,
                    run_id=result.run_id,
                    scope_name=result.scope_name,
                    retention_removed=result.retention_removed,
                )
            )
            log(
                f"run {result.run_id} source={key} scope={result.scope_name} "
                f"outcome={result.outcome.value} stop_reason={result.stop_reason} "
                f"pages_committed={result.pages_committed} rows_seen={result.rows_seen} "
                f"rows_rejected={result.rows_rejected} rows_inserted={result.rows_inserted} "
                f"rows_updated={result.rows_updated} retries={result.retry_count} "
                f"retention_removed={result.retention_removed} elapsed_ms={result.elapsed_ms} "
                f"status_batches={result.status_batches} "
                f"status_ids_checked={result.status_ids_checked} "
                f"status_failures={result.status_failures}"
            )
            if result.failure_summary:
                log(f"failure_summary={result.failure_summary}")
        # Retention for ALL configured sources with a policy — including
        # disabled ones: disabling acquisition does not remove a previously
        # ingested source's retention obligations (PR #6 finding), so expiry
        # removal must not depend on the source being enabled.
        session = session_factory()
        try:
            enforce_retention_for_all(session, config.sources, now(), matching=matching)
            session.commit()
        except SQLAlchemyError as exc:
            raise InfrastructureError(
                "db", f"database failure during pass-wide retention: {type(exc).__name__}"
            ) from exc
        finally:
            session.close()
    if any(p.status == "error" for p in passes):
        return 2, passes
    if any(p.outcome is not None and p.outcome is not RunOutcome.COMPLETED for p in passes):
        return 1, passes
    return 0, passes


def run_schedule(
    engine: Engine,
    http: HttpBudgets,
    config: Config,
    *,
    tick_seconds: float,
    max_pages: int,
    page_size: int | None = None,
    max_ticks: int = 0,
    stop_event: Event | None = None,
    source_tiers: dict[str, int],
    matching: MatchingConfig,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    client_factory: Callable[..., httpx.Client] = httpx.Client,
    log: LogFn = print,
    approval_check: Callable[[], tuple[bool, str]] | None = None,
) -> int:
    """In-process scheduling loop: one `run_all_pass` per tick until stopped.

    Clean shutdown: when `stop_event` is set (SIGINT/SIGTERM), the current
    source's run finishes (bounded by the run budget) and the loop exits with
    code 0. `max_ticks` > 0 bounds the loop (0 = run until stopped).

    M09A.2: when `approval_check` is given (the launchd deployment passes the
    scheduler-approval verifier), it is re-checked before the first pass AND
    before EVERY pass — after login, restart, or a material config change a
    missing, revoked, or mismatched approval fails closed (exit 2) with zero
    provider dispatch.
    """
    stop = stop_event or Event()
    ticks = 0

    def _approval_gate() -> bool:
        if approval_check is None:
            return True
        ok, reason = approval_check()
        if not ok:
            log(
                f"schedule: REFUSING provider dispatch — scheduler approval {reason}; "
                "fail closed (re-approve the scheduler explicitly to resume); "
                "no requests were made"
            )
            return False
        return True

    log(
        f"schedule: tick={tick_seconds:.0f}s max_pages={max_pages} "
        f"enabled={sorted(k for k, s in config.sources.items() if s.enabled)}"
    )
    if not _approval_gate():
        return 2
    while not stop.is_set():
        if max_ticks > 0 and ticks >= max_ticks:
            break
        if not _approval_gate():
            return 2
        ticks += 1
        log(f"schedule: tick {ticks} at {now().isoformat()}")
        try:
            code, _passes = run_all_pass(
                engine,
                http,
                config,
                max_pages=max_pages,
                page_size=page_size,
                scope_name=NEXT_SCOPE,
                stop_event=stop,
                source_tiers=source_tiers,
                matching=matching,
                sleep=sleep,
                monotonic=monotonic,
                now=now,
                client_factory=client_factory,
                log=log,
            )
        except LockBusyError as exc:
            log(f"schedule: tick {ticks} skipped: {exc}")
            code = 3
        except BoardBindingConflictError as exc:
            # A populated namespace's binding conflicts with the reviewed
            # registry: a config error, not a source failure — no requests
            # were made; surface it distinctly (exit 2).
            log(f"schedule: tick {ticks} refused: board binding conflict (config error, exit 2)")
            log(str(exc))
            code = 2
        except InfrastructureError as exc:
            # The pass stopped on an infrastructure failure; surface it
            # distinctly. The loop itself continues (the next tick re-acquires
            # the lock and re-checks), it never continues blindly in-pass.
            log(f"schedule: tick {ticks} stopped on infrastructure error ({exc.category})")
            code = 5
        log(f"schedule: tick {ticks} finished (exit {code})")
        if stop.is_set() or (max_ticks > 0 and ticks >= max_ticks):
            break
        # Interruptible tick sleep.
        deadline = monotonic() + tick_seconds
        while not stop.is_set():
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            sleep(min(0.25, remaining))
    log(f"schedule: stopped after {ticks} tick(s)")
    return 0


def next_runs(
    session_factory: sessionmaker[Session], config: Config, now: datetime
) -> dict[str, tuple[bool, datetime | None]]:
    """Eligibility of every configured source at `now` (for health/reporting)."""
    return {
        key: source_eligibility(session_factory, source_config, now)
        for key, source_config in config.sources.items()
    }
