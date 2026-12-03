"""RoleRadar CLI entry point.

Commands:
  roleradar ingest --source KEY [--scope NAME] [--max-pages N] [--page-size M]
  roleradar serve [--host H] [--port P] [--static-dir DIR]
  roleradar reconcile-matches [--dry-run]
  roleradar probe-mcp --source KEY [--max-pages N]

`serve` also serves the built inspection dashboard at / when --static-dir
(default frontend/dist) exists; the JSON API routes always take precedence.
`reconcile-matches` runs one deterministic, reversible cross-source matching
pass over the whole catalog (no network). `probe-mcp` performs a scripted
no-LLM MCP lookup (initialize/tools/list/search_jobs) and persists nothing.

Exit codes for ingest: 0 completed, 1 partial/failed, 2 disabled, unknown
source/scope, unregistered provider kind, or other usage/config error, 3
another ingestion run holds the lock, 4 the source's run cadence has not
elapsed yet (no requests were made).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from roleradar.config import Config, load_config, provider_hosts, source_tiers
from roleradar.db import make_engine
from roleradar.ingestion.service import (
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

    ingest = sub.add_parser("ingest", help="Run one bounded ingestion pass for a source")
    ingest.add_argument("--source", required=True, help="Source key, e.g. freehire or jobicy")
    ingest.add_argument(
        "--scope",
        default="default",
        help="Named search scope from [sources.<key>.scopes.<name>] (default: default)",
    )
    ingest.add_argument(
        "--max-pages", type=int, default=2, help="Page cap for this run (default 2)"
    )
    ingest.add_argument(
        "--page-size", type=int, default=None, help="Rows per page (default: config)"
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


def _cmd_ingest(config: Config, args: argparse.Namespace) -> int:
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
    try:
        source_config.scope_params(args.scope)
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
        service = IngestionService(
            engine,
            config.http,
            provider_hosts=provider_hosts(config),
            source_tiers=source_tiers(config),
        )
        try:
            result = service.run(
                provider,
                source_config,
                max_pages=args.max_pages,
                page_size=args.page_size,
                scope_name=args.scope,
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
        f"run {result.run_id} source={result.source_key} scope={args.scope} "
        f"outcome={result.outcome.value} "
        f"stop_reason={result.stop_reason} pages_committed={result.pages_committed} "
        f"rows_seen={result.rows_seen} rows_rejected={result.rows_rejected} "
        f"rows_inserted={result.rows_inserted} rows_updated={result.rows_updated} "
        f"retries={result.retry_count} elapsed_ms={result.elapsed_ms}"
    )
    if result.failure_summary:
        print(f"failure_summary={result.failure_summary}")
    if result.outcome is RunOutcome.COMPLETED:
        return 0
    return 1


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
    if args.command == "serve":
        return _cmd_serve(config, args)
    if args.command == "reconcile-matches":
        return _cmd_reconcile_matches(config, args)
    if args.command == "probe-mcp":
        return _cmd_probe_mcp(config, args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
