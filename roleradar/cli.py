"""RoleRadar CLI entry point.

Commands:
  roleradar ingest (--source KEY | --all) [--scope NAME] [--max-pages N] [--page-size M]
  roleradar schedule [--tick-seconds N] [--max-pages N] [--page-size M] [--max-ticks N]
  roleradar retention (--source KEY | --all) [--dry-run]
  roleradar eval-report [--days N]
  roleradar serve [--host H] [--port P] [--static-dir DIR]
  roleradar reconcile-matches [--dry-run]
  roleradar probe-mcp --source KEY [--max-pages N]

`ingest --all` runs every enabled source once under one lock (one run record
per source), rotating each source's named scopes (`--scope next` is the
default; `--scope NAME` applies where defined). Disabled and lookup-only
sources are skipped with zero requests; a source whose cadence has not elapsed
is skipped with zero requests. `schedule` repeats that pass in-process until
SIGINT/SIGTERM. `retention` enforces per-source retention policies (removal
rules from docs/SOURCES.md). `eval-report` prints the reproducible operational
evaluation metrics (seven-day evaluation recipe in docs/DEVELOPMENT.md).

`serve` also serves the built inspection dashboard at / when --static-dir
(default frontend/dist) exists; the JSON API routes always take precedence.
`reconcile-matches` runs one deterministic, reversible cross-source matching
pass over the whole catalog (no network). `probe-mcp` performs a scripted
no-LLM MCP lookup (initialize/tools/list/search_jobs) and persists nothing.

Exit codes for ingest: 0 completed, 1 partial/failed, 2 disabled, unknown
source/scope, unregistered provider kind, or other usage/config error, 3
another ingestion run holds the lock, 4 the source's run cadence has not
elapsed yet (no requests were made). For `ingest --all`, per-source cadence
skips are normal operation and do not affect the exit code.
"""

from __future__ import annotations

import argparse
import signal
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from types import FrameType

import httpx
from sqlalchemy.engine import Engine

from roleradar.config import (
    Config,
    canonical_url_patterns,
    load_config,
    provider_hosts,
    source_tiers,
)
from roleradar.db import make_engine
from roleradar.ingestion.service import (
    NEXT_SCOPE,
    IngestionService,
    LockBusyError,
    SourceCadenceError,
    SourceDisabledError,
)
from roleradar.models import RunOutcome
from roleradar.providers.base import build_provider


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="roleradar", description="RoleRadar local tooling")
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to config TOML (default: ./config.toml, else config.example.toml)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    ingest = sub.add_parser("ingest", help="Run bounded ingestion for one source or all")
    source_group = ingest.add_mutually_exclusive_group(required=True)
    source_group.add_argument("--source", help="Source key, e.g. freehire or jobicy")
    source_group.add_argument(
        "--all", action="store_true", help="Every enabled source once, one lock, scope rotation"
    )
    ingest.add_argument(
        "--scope",
        default=None,
        help="Named search scope (default: 'default' for --source, rotated 'next' for --all)",
    )
    ingest.add_argument(
        "--max-pages", type=int, default=2, help="Page cap for each run (default 2)"
    )
    ingest.add_argument(
        "--page-size", type=int, default=None, help="Rows per page (default: config)"
    )

    schedule = sub.add_parser(
        "schedule",
        help="In-process scheduling loop: one pass over all enabled sources per tick; "
        "clean shutdown on SIGINT/SIGTERM; no queue, no catch-up backlog",
    )
    schedule.add_argument(
        "--tick-seconds", type=float, default=300.0, help="Seconds between passes (default 300)"
    )
    schedule.add_argument(
        "--max-pages", type=int, default=2, help="Page cap for each run (default 2)"
    )
    schedule.add_argument(
        "--page-size", type=int, default=None, help="Rows per page (default: config)"
    )
    schedule.add_argument(
        "--max-ticks",
        type=int,
        default=0,
        help="Stop after N passes (default 0 = run until interrupted)",
    )

    retention = sub.add_parser(
        "retention",
        help="Enforce per-source retention/removal policies (docs/SOURCES.md) over stored "
        "occurrences; provider-content removal, never canonical closure",
    )
    retention_group = retention.add_mutually_exclusive_group(required=True)
    retention_group.add_argument("--source", help="Source key to enforce retention for")
    retention_group.add_argument("--all", action="store_true", help="All configured sources")
    retention.add_argument(
        "--dry-run", action="store_true", help="Report what would be removed without writing"
    )

    report = sub.add_parser(
        "eval-report",
        help="Operational evaluation metrics over the local database (no network): runs, "
        "outcomes, completion rate, freshness, cadence compliance, scope coverage, "
        "requests, retention actions",
    )
    report.add_argument(
        "--days", type=float, default=7.0, help="Evaluation window in days (default 7)"
    )

    serve = sub.add_parser("serve", help="Serve the read-only inspection API on loopback")
    serve.add_argument("--host", default=None, help="Bind host (default: config api.host)")
    serve.add_argument(
        "--port", type=int, default=None, help="Bind port (default: config api.port)"
    )
    serve.add_argument(
        "--static-dir",
        type=Path,
        default=Path("frontend/dist"),
        help="Built frontend directory to serve at / (default: frontend/dist; "
        "skipped when missing, API only)",
    )

    reconcile = sub.add_parser(
        "reconcile-matches",
        help="One deterministic, reversible cross-source matching pass over the "
        "whole catalog (no network requests)",
    )
    reconcile.add_argument(
        "--dry-run",
        action="store_true",
        help="Report the matches that would be applied without writing",
    )

    probe = sub.add_parser(
        "probe-mcp",
        help="Scripted no-LLM MCP lookup for a lookup-only MCP source "
        "(initialize, tools/list, search_jobs); never persists anything",
    )
    probe.add_argument("--source", required=True, help="Source key of an MCP source")
    probe.add_argument("--max-pages", type=int, default=1, help="Search pages to fetch (default 1)")
    return parser


def _make_service(
    config: Config,
    engine: Engine,
    sleep: Callable[[float], None] | None = None,
    monotonic: Callable[[], float] | None = None,
    client_factory: Callable[..., httpx.Client] | None = None,
) -> IngestionService:
    kwargs: dict[str, object] = {}
    if sleep is not None:
        kwargs["sleep"] = sleep
    if monotonic is not None:
        kwargs["monotonic"] = monotonic
    if client_factory is not None:
        kwargs["client_factory"] = client_factory
    return IngestionService(
        engine,
        config.http,
        provider_hosts=provider_hosts(config),
        source_tiers=source_tiers(config),
        canonical_url_patterns=canonical_url_patterns(config),
        **kwargs,  # type: ignore[arg-type]
    )


def _cmd_ingest(config: Config, args: argparse.Namespace) -> int:
    if args.all:
        return _cmd_ingest_all(config, args)
    try:
        source_config = config.source(args.source)
    except KeyError as exc:
        print(f"error: {exc.args[0]}", file=sys.stderr)
        return 2
    if not source_config.enabled:
        print(
            f"error: source {args.source!r} is disabled in configuration; no requests were made",
            file=sys.stderr,
        )
        return 2
    scope_name = args.scope or "default"
    try:
        if scope_name != NEXT_SCOPE:
            source_config.scope_params(scope_name)
    except KeyError as exc:
        print(f"error: {exc.args[0]}", file=sys.stderr)
        return 2

    engine = make_engine(config.database.url)
    try:
        try:
            provider = build_provider(source_config)
        except ValueError as exc:
            # Unregistered provider kind: a configuration error, not a crash.
            print(f"error: {exc}", file=sys.stderr)
            return 2
        service = _make_service(config, engine)
        try:
            result = service.run(
                provider,
                source_config,
                max_pages=args.max_pages,
                page_size=args.page_size,
                scope_name=scope_name,
            )
        except SourceDisabledError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        except SourceCadenceError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 4
        except LockBusyError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 3
    finally:
        engine.dispose()

    print(
        f"run {result.run_id} source={result.source_key} scope={result.scope_name} "
        f"outcome={result.outcome.value} "
        f"stop_reason={result.stop_reason} pages_committed={result.pages_committed} "
        f"rows_seen={result.rows_seen} rows_rejected={result.rows_rejected} "
        f"rows_inserted={result.rows_inserted} rows_updated={result.rows_updated} "
        f"retries={result.retry_count} retention_removed={result.retention_removed} "
        f"elapsed_ms={result.elapsed_ms}"
    )
    if result.failure_summary:
        print(f"failure_summary={result.failure_summary}")
    if result.outcome is RunOutcome.COMPLETED:
        return 0
    return 1


def _cmd_ingest_all(config: Config, args: argparse.Namespace) -> int:
    from roleradar.ingestion.scheduler import run_all_pass

    engine = make_engine(config.database.url)
    try:
        scope_name = args.scope or NEXT_SCOPE
        try:
            code, passes = run_all_pass(
                engine,
                config.http,
                config,
                max_pages=args.max_pages,
                page_size=args.page_size,
                scope_name=scope_name,
                provider_hosts=provider_hosts(config),
                source_tiers=source_tiers(config),
                canonical_url_patterns=canonical_url_patterns(config),
            )
        except LockBusyError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 3
    finally:
        engine.dispose()
    ran = sum(1 for p in passes if p.status == "ran")
    skipped = sum(1 for p in passes if p.status != "ran" and p.status != "error")
    print(f"ingest --all: {ran} ran, {skipped} skipped, exit {code}")
    return code


def _cmd_schedule(config: Config, args: argparse.Namespace) -> int:
    import time

    from roleradar.ingestion.scheduler import run_schedule

    if args.tick_seconds <= 0:
        print("error: --tick-seconds must be > 0", file=sys.stderr)
        return 2
    if args.max_ticks < 0:
        print("error: --max-ticks must be >= 0", file=sys.stderr)
        return 2
    stop = threading.Event()

    def _handle(signum: int, frame: FrameType | None) -> None:
        stop.set()

    previous = {}
    for sig in (signal.SIGINT, signal.SIGTERM):
        previous[sig] = signal.signal(sig, _handle)
    engine = make_engine(config.database.url)
    try:
        code = run_schedule(
            engine,
            config.http,
            config,
            tick_seconds=args.tick_seconds,
            max_pages=args.max_pages,
            page_size=args.page_size,
            max_ticks=args.max_ticks,
            stop_event=stop,
            provider_hosts=provider_hosts(config),
            source_tiers=source_tiers(config),
            canonical_url_patterns=canonical_url_patterns(config),
            sleep=time.sleep,
        )
    finally:
        engine.dispose()
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    return code


def _cmd_retention(config: Config, args: argparse.Namespace) -> int:
    from datetime import UTC, datetime

    from roleradar.catalog.retention import enforce_retention, enforce_retention_for_all
    from roleradar.db import make_session_factory
    from roleradar.ingestion.lock import IngestionLock

    if args.source is not None and args.source not in config.sources:
        print(f"error: unknown source: {args.source!r}", file=sys.stderr)
        return 2
    engine = make_engine(config.database.url)
    try:
        factory = make_session_factory(engine)
        with IngestionLock(engine):
            session = factory()
            try:
                now = datetime.now(UTC)
                if args.all:
                    reports = enforce_retention_for_all(session, config.sources, now)
                else:
                    reports = {
                        args.source: enforce_retention(session, config.sources[args.source], now)
                    }
                if args.dry_run:
                    session.rollback()
                else:
                    session.commit()
            finally:
                session.close()
    finally:
        engine.dispose()
    total = 0
    for key in sorted(reports):
        report = reports[key]
        total += report.removed
        for removal in report.removals:
            print(
                f"removal {key}:{removal['external_id']} reason={removal['reason']} "
                f"vacancy_deleted={removal.get('vacancy_deleted')} "
                f"remaining_occurrences={removal.get('remaining_occurrences')}"
            )
        if not report.removals:
            print(f"retention {key}: nothing to remove")
    status = "(dry-run, not written)" if args.dry_run else "applied"
    print(f"retention: {total} occurrence(s) removed {status}")
    return 0


def _cmd_eval_report(config: Config, args: argparse.Namespace) -> int:
    from datetime import UTC, datetime

    from roleradar.db import make_session_factory
    from roleradar.ingestion.report import evaluation_report

    if args.days <= 0:
        print("error: --days must be > 0", file=sys.stderr)
        return 2
    engine = make_engine(config.database.url)
    try:
        factory = make_session_factory(engine)
        print(evaluation_report(factory, config, datetime.now(UTC), days=args.days))
    finally:
        engine.dispose()
    return 0


def _cmd_serve(config: Config, args: argparse.Namespace) -> int:
    import uvicorn

    from roleradar.api.app import create_app
    from roleradar.db import make_session_factory

    engine = make_engine(config.database.url)
    app = create_app(
        make_session_factory(engine),
        config.sources,
        area_municipalities=config.area.municipalities,
        static_dir=args.static_dir,
    )
    host = args.host or config.api.host
    port = args.port if args.port is not None else config.api.port
    serving_ui = args.static_dir.is_dir()
    print(
        f"serving read-only API on http://{host}:{port} (loopback only)"
        + (" with dashboard at /" if serving_ui else "")
    )
    uvicorn.run(app, host=host, port=port, log_level="info")
    return 0


def _cmd_reconcile_matches(config: Config, args: argparse.Namespace) -> int:
    """Deterministic cross-source matching pass over the existing catalog.

    No network requests. Matches are recorded with their evidence and stay
    reversible (see roleradar.catalog.matching.reverse_match).
    """
    from datetime import UTC, datetime

    from roleradar.catalog.matching import reconcile_matches
    from roleradar.catalog.service import refresh_vacancy
    from roleradar.db import make_session_factory

    engine = make_engine(config.database.url)
    try:
        factory = make_session_factory(engine)
        with factory() as session:
            matches = reconcile_matches(
                session,
                provider_hosts=provider_hosts(config),
                now=datetime.now(UTC),
                refresh=refresh_vacancy,
                canonical_url_patterns=canonical_url_patterns(config),
            )
            if args.dry_run:
                session.rollback()
            else:
                session.commit()
    finally:
        engine.dispose()
    for match in matches:
        ev = match.evidence
        print(
            f"match {match.id}: occurrence {match.occurrence_id} -> vacancy "
            f"{match.target_vacancy_id} rule={match.evidence_kind} detail={ev.get('rule')}"
        )
    status = "(dry-run, not written)" if args.dry_run else "applied"
    print(f"reconcile-matches: {len(matches)} match(es) {status}")
    return 0


def _cmd_probe_mcp(config: Config, args: argparse.Namespace) -> int:
    """Scripted no-LLM MCP probe: initialize, tools/list, search_jobs pages.

    Lookup-only by design: nothing is persisted and no run is recorded.
    """
    try:
        source_config = config.source(args.source)
    except KeyError as exc:
        print(f"error: {exc.args[0]}", file=sys.stderr)
        return 2
    if source_config.provider_kind != "careersdenmark":
        print(
            f"error: source {args.source!r} is not an MCP source "
            f"(kind {source_config.provider_kind!r})",
            file=sys.stderr,
        )
        return 2
    from roleradar.providers.careersdenmark import probe_mcp

    try:
        report = probe_mcp(source_config, max_pages=max(1, args.max_pages))
    except Exception as exc:  # CLI boundary reports cleanly, never a traceback
        print(f"error: probe failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    for line in report:
        print(line)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    config = load_config(args.config)
    if args.command == "ingest":
        return _cmd_ingest(config, args)
    if args.command == "schedule":
        return _cmd_schedule(config, args)
    if args.command == "retention":
        return _cmd_retention(config, args)
    if args.command == "eval-report":
        return _cmd_eval_report(config, args)
    if args.command == "serve":
        return _cmd_serve(config, args)
    if args.command == "reconcile-matches":
        return _cmd_reconcile_matches(config, args)
    if args.command == "probe-mcp":
        return _cmd_probe_mcp(config, args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
