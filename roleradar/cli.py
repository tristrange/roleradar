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
M09A.1 (ADR 0009): with `[api] deployment_mode = "tailscale-serve"` plus the
validated `private_origin` and `tailscale_owner_login`, `serve` enforces the
private startup preflight (bind exactly 127.0.0.1, reviewed loopback
PostgreSQL DSN, built frontend artifacts), runs one worker with
proxy_headers disabled and no access logs, and the app applies the
fail-closed private boundary (loopback peer, one Host, one
Tailscale-User-Login, no Funnel marker; exact Origin + 16 KiB JSON cap on
review writes and live POSTs). Local mode is the default and unchanged.
`reconcile-matches` runs one deterministic partition-planner pass over the whole
catalog under the writer lock (no network; --dry-run previews group and ID
changes consistently). The `matches` commands are the local operator correction
surface, all under the same lock: `matches inspect --vacancy ID`,
`matches reject OCCURRENCE_A OCCURRENCE_B [--dry-run]` (persistent pair
rejection), `matches reverse MATCH_ID` (records the durable rejection and
replans), and `matches split --vacancy ID SIDE_A SIDE_B [--dry-run]` (reviewed
two-way partition, SIDE_* = comma-separated `source:external_id` lists).
`probe-mcp` performs a scripted no-LLM MCP lookup (initialize/tools/list/
search_jobs) and persists nothing. Catalog HTTP reads stay read-only; M07A adds
the loopback-only /review mutation endpoints (personal save/dismiss/restore).

M04A adds `roleradar boards list` (registry + durable binding state, read-only)
and `roleradar boards verify` (under the writer lock, read-only: the reviewed
registry must match the durable `board_bindings`; exit 2 on conflict). Every
writer command (ingest, schedule, retention, reconcile-matches, matches) syncs
the durable board bindings under the lock BEFORE any provider request or
catalog mutation; reassigning a populated namespace to a different board is a
config error (exit 2) with an actionable diagnostic.

Exit codes for ingest: 0 completed, 1 partial/failed, 2 disabled, unknown
source/scope, unregistered provider kind, or other usage/config error, 3
another ingestion run holds the lock, 4 the source's run cadence has not
elapsed yet (no requests were made), 5 an infrastructure failure (database,
migration/schema, ledger or catalog invariant) stopped the run — M03C: such
failures surface distinctly and are never reported as ordinary source
failures. For `ingest --all`, per-source cadence skips are normal operation
and do not affect the exit code; an infrastructure failure stops the whole
pass (exit 5) with the remaining sources not started.

M09A.2 (ADR 0009) operation commands: `serve` also answers `/ready` (a bounded
database check; 503 while unavailable, non-secret release identifier on
success) beside the process-only `/health`. `schedule --approval-file F`
re-verifies the separate scheduler authorization (a local non-secret digest
of the approved config + tick/page budget) before the first pass and before
EVERY pass — a missing, revoked, or mismatched approval fails closed with
exit 2 and zero provider dispatch. `schedule-approval approve|revoke|verify|
status --file F` manages that record. `probe-private-boundary` runs the
temporary synthetic proxy-header matrix against a running private server for
the installed-client verification (status-only output).
"""

from __future__ import annotations

import argparse
import signal
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType

import httpx
from sqlalchemy.engine import Engine

from roleradar.catalog.planner import PlanStats
from roleradar.config import (
    Config,
    embargo_marker_dir,
    load_config,
    matching_config,
    source_tiers,
)
from roleradar.db import make_engine
from roleradar.ingestion.service import (
    NEXT_SCOPE,
    InfrastructureError,
    IngestionService,
    LockBusyError,
    SourceCadenceError,
    SourceDisabledError,
)
from roleradar.models import RunOutcome
from roleradar.providers.base import build_provider
from roleradar.registry import (
    BoardBindingConflictError,
    conflict_message,
    source_binding_conflicts,
    source_conflict_message,
    sync_board_bindings,
    verify_board_bindings,
)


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
    schedule.add_argument(
        "--approval-file",
        type=Path,
        default=None,
        help="M09A.2: scheduler approval record (roleradar.schedule-approval). "
        "When given, the approval digest is re-verified before the first pass "
        "and before EVERY pass; a missing, revoked, or mismatched approval fails "
        "closed (exit 2) with zero provider requests",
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

    serve = sub.add_parser(
        "serve",
        help="Serve the local API on loopback (read-only catalog reads plus the local "
        "M07A review actions; loopback bind enforced)",
    )
    serve.add_argument(
        "--host",
        default=None,
        help="Bind host (default: config api.host); only loopback hosts are accepted "
        "(127.0.0.1, localhost, ::1)",
    )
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
        help="One deterministic partition-planner pass over the whole catalog under "
        "the writer lock (no network requests); previews group and ID changes",
    )
    reconcile.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview group/ID changes, conflicts and unsupported legacy membership "
        "without writing (consistent dry-run under the lock)",
    )

    matches = sub.add_parser(
        "matches",
        help="Local operator correction surface for vacancy identity (ADR 0004); "
        "every command runs under the writer lock; HTTP stays read-only",
    )
    matches_sub = matches.add_subparsers(dest="matches_command", required=True)
    inspect = matches_sub.add_parser(
        "inspect",
        help="Show members, accepted edges, blocked edges and alias/split "
        "outcomes for one vacancy handle",
    )
    inspect.add_argument("--vacancy", type=int, required=True, help="Vacancy handle ID")
    reject = matches_sub.add_parser(
        "reject", help="Persist a durable rejection of one occurrence pair and replan"
    )
    reject.add_argument("occurrence_a", help="OCCURRENCE_A as source:external_id")
    reject.add_argument("occurrence_b", help="OCCURRENCE_B as source:external_id")
    reject.add_argument("--dry-run", action="store_true", help="Preview the effect without writing")
    reverse = matches_sub.add_parser(
        "reverse",
        help="Reverse a current match decision: record the corresponding durable "
        "rejection and replan",
    )
    reverse.add_argument("match_id", type=int, help="match_edges ID to reverse")
    reverse.add_argument(
        "--dry-run", action="store_true", help="Preview the effect without writing"
    )
    split = matches_sub.add_parser(
        "split",
        help="Reviewed two-way partition correction of one group; records every "
        "cross-pair as a durable rejection",
    )
    split.add_argument("--vacancy", type=int, required=True, help="Vacancy handle ID to split")
    split.add_argument("side_a", help="Comma-separated source:external_id list for side A")
    split.add_argument("side_b", help="Comma-separated source:external_id list for side B")
    split.add_argument(
        "--dry-run", action="store_true", help="Preview the partition without writing"
    )

    probe = sub.add_parser(
        "probe-mcp",
        help="Scripted no-LLM MCP lookup for a lookup-only MCP source "
        "(initialize, tools/list, search_jobs); never persists anything",
    )
    probe.add_argument("--source", required=True, help="Source key of an MCP source")
    probe.add_argument("--max-pages", type=int, default=1, help="Search pages to fetch (default 1)")

    boards = sub.add_parser(
        "boards",
        help="M04A employer/board registry (ADR 0006): inspect and verify the "
        "typed registry against the durable bindings",
    )
    boards_sub = boards.add_subparsers(dest="boards_command", required=True)
    boards_sub.add_parser(
        "list", help="Show employers, boards and durable binding state (read-only)"
    )
    boards_sub.add_parser(
        "verify",
        help="Under the writer lock, verify the reviewed registry against the "
        "durable bindings (read-only; exit 2 on conflict)",
    )

    appr = sub.add_parser(
        "schedule-approval",
        help="M09A.2: manage the launchd scheduler's separate explicit "
        "authorization record (a local non-secret digest of the approved "
        "config + tick/page budget; the file lives outside the checkout, mode "
        "0600, and never stores config content or credentials)",
    )
    appr_sub = appr.add_subparsers(dest="approval_command", required=True)
    for name, help_text in (
        ("approve", "Record the current config + tick/page budget as approved (owner action)"),
        ("revoke", "Remove the approval record (the scheduler then fails closed)"),
        ("verify", "Check the record against the current config + budget (exit 0 ok, 1 fail)"),
        ("status", "Print the approval state (digest prefix only, never content)"),
    ):
        p = appr_sub.add_parser(name, help=help_text)
        p.add_argument("--file", type=Path, required=True, help="Approval record path")
        if name in ("approve", "verify"):
            p.add_argument(
                "--tick-seconds", type=float, default=300.0, help="Approved tick (default 300)"
            )
            p.add_argument(
                "--max-pages", type=int, default=2, help="Approved page budget (default 2)"
            )
        if name == "approve":
            p.add_argument("--note", default="", help="Free-text approval note (non-secret)")

    probe_boundary = sub.add_parser(
        "probe-private-boundary",
        help="M09A.2: temporary synthetic proxy-header probe for the installed-client "
        "verification — drives a running private server with synthetic identity/"
        "forwarded/Funnel/Host/Origin cases and reports PASS/FAIL + status only "
        "(never bodies). Use placeholder values on a disposable catalog; retire "
        "before live use",
    )
    probe_boundary.add_argument(
        "--url", default="http://127.0.0.1:8000", help="Local server base URL to probe"
    )
    probe_boundary.add_argument(
        "--origin", required=True, help="SYNTHETIC private origin the server is configured with"
    )
    probe_boundary.add_argument(
        "--login", required=True, help="SYNTHETIC owner login the server is configured with"
    )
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
        source_tiers=source_tiers(config),
        matching=matching_config(config),
        request_groups=config.request_groups,
        embargo_marker_dir=embargo_marker_dir(config),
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
        except BoardBindingConflictError as exc:
            # M04A: actionable failure BEFORE any provider request or catalog
            # mutation (no requests were made).
            print(f"error: {exc}", file=sys.stderr)
            return 2
        except InfrastructureError as exc:
            print(
                f"error: infrastructure failure ({exc.category}); run stopped, "
                "not reported as a source failure",
                file=sys.stderr,
            )
            return 5
    finally:
        engine.dispose()

    print(
        f"run {result.run_id} source={result.source_key} scope={result.scope_name} "
        f"outcome={result.outcome.value} "
        f"stop_reason={result.stop_reason} pages_committed={result.pages_committed} "
        f"rows_seen={result.rows_seen} rows_rejected={result.rows_rejected} "
        f"rows_inserted={result.rows_inserted} rows_updated={result.rows_updated} "
        f"retries={result.retry_count} retention_removed={result.retention_removed} "
        f"status_batches={result.status_batches} status_ids_checked={result.status_ids_checked} "
        f"status_failures={result.status_failures} "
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
                source_tiers=source_tiers(config),
                matching=matching_config(config),
            )
        except LockBusyError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 3
        except BoardBindingConflictError as exc:
            # M04A: raised before any source ran; no requests were made.
            print(f"error: {exc}", file=sys.stderr)
            return 2
        except InfrastructureError as exc:
            print(
                f"error: infrastructure failure ({exc.category}); the pass was stopped "
                "and the remaining sources were not started",
                file=sys.stderr,
            )
            return 5
    finally:
        engine.dispose()
    ran = sum(1 for p in passes if p.status == "ran")
    skipped = sum(1 for p in passes if p.status != "ran" and p.status != "error")
    print(f"ingest --all: {ran} ran, {skipped} skipped, exit {code}")
    return code


def _cmd_schedule(config: Config, args: argparse.Namespace) -> int:
    import time

    from roleradar.config import resolve_config_path
    from roleradar.ingestion.scheduler import run_schedule
    from roleradar.scheduler_approval import approval_digest, verify_approval

    if args.tick_seconds <= 0:
        print("error: --tick-seconds must be > 0", file=sys.stderr)
        return 2
    if args.max_ticks < 0:
        print("error: --max-ticks must be >= 0", file=sys.stderr)
        return 2

    # M09A.2: the launchd deployment requires the separate scheduler approval.
    # The check is bound to the configuration ACTUALLY EXECUTING: the digest
    # captured at process start (what `config` was loaded from). A material
    # on-disk config change after login/restart — even if re-approved on disk
    # before the next tick — fails closed mid-loop, because the running process
    # still executes the old config; a restart is required to apply it.
    approval_check = None
    if args.approval_file is not None:
        approval_file = args.approval_file
        config_path = resolve_config_path(args.config)
        startup_digest = approval_digest(
            config_path=config_path,
            tick_seconds=args.tick_seconds,
            max_pages=args.max_pages,
        )

        def approval_check() -> tuple[bool, str]:
            current = approval_digest(
                config_path=config_path,
                tick_seconds=args.tick_seconds,
                max_pages=args.max_pages,
            )
            if current != startup_digest:
                return False, (
                    "config file changed since scheduler startup (material config "
                    "change); the running process still executes the old config — "
                    "restart required"
                )
            return verify_approval(approval_file, startup_digest)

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
            source_tiers=source_tiers(config),
            matching=matching_config(config),
            sleep=time.sleep,
            approval_check=approval_check,
        )
    finally:
        engine.dispose()
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    return code


def _cmd_schedule_approval(args: argparse.Namespace) -> int:
    """M09A.2: approve / revoke / verify / status of the scheduler's separate
    launchd authorization record (non-secret digest only)."""
    from roleradar.config import resolve_config_path
    from roleradar.scheduler_approval import (
        approval_digest,
        read_approval,
        revoke_approval,
        verify_approval,
        write_approval,
    )

    path = args.file
    cmd = args.approval_command
    if cmd == "approve":
        config_path = resolve_config_path(args.config)
        digest = approval_digest(
            config_path=config_path,
            tick_seconds=args.tick_seconds,
            max_pages=args.max_pages,
        )
        record = write_approval(path, digest, note=args.note)
        print(
            f"approve: recorded scheduler approval at {path} "
            f"(digest {record.digest[:12]}…, created {record.created_at}); "
            "the scheduler re-verifies it before every provider dispatch"
        )
        return 0
    if cmd == "revoke":
        removed = revoke_approval(path)
        print(
            f"revoke: {'removed' if removed else 'no'} approval record at {path}; "
            "the scheduler now fails closed (zero provider dispatch) until re-approved"
        )
        return 0
    if cmd == "verify":
        config_path = resolve_config_path(args.config)
        expected = approval_digest(
            config_path=config_path,
            tick_seconds=args.tick_seconds,
            max_pages=args.max_pages,
        )
        ok, reason = verify_approval(path, expected)
        if ok:
            print(f"verify: OK — approval at {path} matches the current scheduler config")
            return 0
        print(f"verify: FAIL — {reason} (no provider dispatch would be authorized)")
        return 1
    # status
    existing = read_approval(path)
    if existing is None:
        print(f"status: no valid approval record at {path} (scheduler fails closed)")
        return 1
    print(
        f"status: approval present at {path} (digest {existing.digest[:12]}…, "
        f"created {existing.created_at})"
    )
    return 0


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
        mc = matching_config(config)
        with IngestionLock(engine):
            session = factory()
            try:
                now = datetime.now(UTC)
                # M04A: validate durable board bindings before any catalog
                # mutation (a populated-namespace conflict exits 2 here).
                try:
                    sync_board_bindings(session, mc.boards, now, mc.source_vendors)
                except BoardBindingConflictError as exc:
                    session.rollback()
                    print(f"error: {exc}", file=sys.stderr)
                    return 2
                # Persist active policies first so retention stays enforceable
                # for sources removed from configuration (M03B).
                from roleradar.catalog.policies import upsert_source_policies

                upsert_source_policies(session, config.sources, now)
                if args.all:
                    reports = enforce_retention_for_all(session, config.sources, now, matching=mc)
                else:
                    reports = {
                        args.source: enforce_retention(
                            session, config.sources[args.source], now, matching=mc
                        )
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
            # Allowlisted audit print: source, reason and counts only — never
            # identifiers, links or provider timestamps.
            print(
                f"removal source={key} reason={removal['reason']} "
                f"occurrences_removed={removal['occurrences_removed']} "
                f"vacancies_emptied={removal['vacancies_emptied']} "
                f"match_edges_removed={removal['match_edges_removed']} "
                f"rejections_scrubbed={removal['rejections_scrubbed']}"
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


def _loopback_dsn(database_url: str) -> bool:
    """M09A.1: the EFFECTIVE PostgreSQL destination must be loopback.

    The URL authority is not enough: psycopg honors query-string `host` /
    `hostaddr` parameters that override it (e.g.
    `postgresql+psycopg://u:p@127.0.0.1/db?host=10.0.0.9` connects remotely),
    and `make_engine` forwards the DSN unchanged. Check every host candidate
    from the parsed URL (authority plus query overrides).
    """
    from sqlalchemy.engine import make_url

    try:
        parsed = make_url(database_url)
    except Exception:
        return False
    if not parsed.drivername.startswith("postgresql"):
        return False
    candidates: list[str] = []
    if parsed.host:
        candidates.append(parsed.host)
    for key in ("host", "hostaddr"):
        value = parsed.query.get(key)
        values = value if isinstance(value, (list, tuple)) else [value]
        candidates.extend(str(v) for v in values if v is not None and str(v) != "")
    if not candidates:
        return False
    for host in candidates:
        if host.strip().strip("[]").lower() not in ("127.0.0.1", "localhost", "::1"):
            return False
    return True


def _private_serve_preflight(config: Config, normalized_host: str, static_dir: Path) -> str | None:
    """M09A.1 (ADR 0009): startup preflight for `tailscale-serve` mode.

    Returns an error message, or None when the private serve may start:
    bind exactly 127.0.0.1, the reviewed loopback PostgreSQL DSN (effective
    destination, including query-string host overrides), and the built
    frontend artifacts (index.html present). One worker and
    proxy_headers=False are enforced by the caller's uvicorn settings.
    """
    if normalized_host != "127.0.0.1":
        return (
            "deployment_mode 'tailscale-serve' requires binding exactly 127.0.0.1 "
            f"(got {normalized_host!r})"
        )
    if not _loopback_dsn(config.database.url):
        return (
            "deployment_mode 'tailscale-serve' requires the reviewed loopback PostgreSQL "
            "DSN (the effective database destination, including any query-string host "
            "override, must be loopback)"
        )
    if not static_dir.is_dir() or not (static_dir / "index.html").is_file():
        return (
            "deployment_mode 'tailscale-serve' requires the built frontend artifacts "
            f"(no {static_dir}/index.html); build the frontend first (cd frontend && npm run build)"
        )
    return None


def _cmd_serve(config: Config, args: argparse.Namespace) -> int:
    import uvicorn

    from roleradar.api.app import create_app
    from roleradar.db import make_session_factory

    engine = make_engine(config.database.url)
    # M04E/M04F: the reviewed mode-C live surface (board lookups and the
    # Careers Denmark search) is served only when the [live_lookup] allowlists
    # are non-empty; it stays fully independent of per-source `enabled`
    # (ingest/scheduler gating is unchanged).
    live_service = None
    if config.live_lookup.allow or config.live_lookup.search_allow:
        from roleradar.live.service import build_live_lookup_service

        live_service = build_live_lookup_service(config, engine)
    # M09C (ADR 0009 follow-up): the validated private read-boundary exclusions
    # (None in local mode / when unconfigured; config validation guarantees
    # they are known sources, private-mode-only, and disjoint from the live
    # allowlists).
    from roleradar.exclusion import build_private_exclusions

    exclusions = build_private_exclusions(config)
    app = create_app(
        make_session_factory(engine),
        config.sources,
        area_municipalities=config.area.municipalities,
        static_dir=args.static_dir,
        live_service=live_service,
        # M06A: private preference profile for the opt-in order=relevance
        # read path (neutral default when no profile file exists).
        profile=config.ranking.profile,
        # M09A.1 (ADR 0009): the validated private deployment, or None in the
        # default local mode.
        deployment=config.deployment,
        # M09C: enforce the private exclusions on every read/write surface.
        exclusions=exclusions,
    )
    host = args.host or config.api.host
    port = args.port if args.port is not None else config.api.port
    # M07A: the API now also serves review mutations, so the bind host is
    # validated (config default AND command-line override) to stay on loopback.
    normalized_host = host.strip().lower()
    if normalized_host.startswith("[") and normalized_host.endswith("]"):
        normalized_host = normalized_host[1:-1]
    if normalized_host not in ("127.0.0.1", "localhost", "::1"):
        print(
            f"error: refusing to bind non-loopback host {host!r}; the API (including review "
            "mutations) is loopback-only (127.0.0.1, localhost, ::1)",
            file=sys.stderr,
        )
        return 2
    # M09A.1: private-mode startup preflight (exact loopback bind, reviewed
    # loopback DSN, built frontend). Fails closed before binding anything.
    private = config.deployment
    if private is not None:
        preflight_error = _private_serve_preflight(config, normalized_host, args.static_dir)
        if preflight_error is not None:
            print(f"error: {preflight_error}", file=sys.stderr)
            return 2
    serving_ui = args.static_dir.is_dir()
    live_note = ""
    if live_service is not None:
        live_note = f" with live lookup for {len(live_service.boards())} allowlisted board(s)" + (
            f" and search for {len(live_service.search_sources())} allowlisted source(s)"
            if live_service.search_sources()
            else ""
        )
    if private is not None:
        # Never log the actual origin or owner login.
        print(
            f"serving private API on {host}:{port} (tailscale-serve boundary; "
            "origin and owner login come from config and are not logged)"
            + (" with dashboard at /" if serving_ui else "")
            + live_note
        )
        # One worker, proxy headers OFF (forwarded headers carry no authority),
        # and no URL access logs or debug tracebacks in private operation.
        uvicorn.run(
            app,
            host=host,
            port=port,
            workers=1,
            proxy_headers=False,
            access_log=False,
            log_level="warning",
        )
        return 0
    print(
        f"serving local API on http://{host}:{port} (loopback only; review mutations included)"
        + (" with dashboard at /" if serving_ui else "")
        + live_note
    )
    uvicorn.run(app, host=host, port=port, log_level="info")
    return 0


def _print_stats(stats: PlanStats) -> None:
    print(
        f"groups={stats.groups_total} unchanged={stats.unchanged} merges={stats.merges} "
        f"splits={stats.splits} abstains={stats.abstains} aliases_created={stats.aliases_created} "
        f"handles_restored={stats.handles_restored} content_free={stats.handles_content_free} "
        f"moved={stats.occurrences_moved} edges_written={stats.edges_written} "
        f"edges_removed={stats.edges_removed}"
    )


def _cmd_reconcile_matches(config: Config, args: argparse.Namespace) -> int:
    """Deterministic partition-planner pass over the existing catalog.

    No network requests. Runs under the writer lock so the dry-run preview is
    consistent with the apply path; the same planner serves ingestion.
    """
    from datetime import UTC, datetime

    from roleradar.catalog.planner import plan_catalog, reconcile
    from roleradar.db import make_session_factory
    from roleradar.ingestion.lock import IngestionLock

    engine = make_engine(config.database.url)
    try:
        factory = make_session_factory(engine)
        mc = matching_config(config)
        with IngestionLock(engine):
            session = factory()
            try:
                now = datetime.now(UTC)
                try:
                    sync_board_bindings(session, mc.boards, now, mc.source_vendors)
                except BoardBindingConflictError as exc:
                    session.rollback()
                    print(f"error: {exc}", file=sys.stderr)
                    return 2
                plan = plan_catalog(session, mc)
                conflicts = sum(1 for g in plan.groups if g.abstained)
                unsupported = len(plan.blocked)
                stats = reconcile(session, mc, now)
                if args.dry_run:
                    session.rollback()
                else:
                    session.commit()
            finally:
                session.close()
    finally:
        engine.dispose()
    print(
        f"preview: groups={stats.groups_total} conflicts/abstains={conflicts} "
        f"blocked_edges={unsupported}"
    )
    _print_stats(stats)
    status = "(dry-run, not written)" if args.dry_run else "applied"
    print(f"reconcile-matches: pass {status}")
    return 0


def _cmd_matches(config: Config, args: argparse.Namespace) -> int:
    """Operator correction surface: inspect / reject / reverse / split.

    Every command runs under the writer lock in one transaction; --dry-run
    previews the exact effect (same planner) and rolls back.
    """
    from datetime import UTC, datetime

    from roleradar.catalog.planner import (
        inspect_group,
        parse_occ_ref,
        reject_pair,
        reverse_edge,
        split_group,
    )
    from roleradar.db import make_session_factory
    from roleradar.ingestion.lock import IngestionLock, LockBusyError

    engine = make_engine(config.database.url)
    try:
        factory = make_session_factory(engine)
        mc = matching_config(config)
        try:
            with IngestionLock(engine):
                session = factory()
                try:
                    now = datetime.now(UTC)
                    try:
                        sync_board_bindings(session, mc.boards, now, mc.source_vendors)
                    except BoardBindingConflictError as exc:
                        session.rollback()
                        print(f"error: {exc}", file=sys.stderr)
                        return 2
                    cmd = args.matches_command
                    if cmd == "inspect":
                        report = inspect_group(session, args.vacancy, mc)
                        session.rollback()
                        import json

                        print(json.dumps(report, indent=2, default=str))
                        return 0
                    if cmd == "reject":
                        a = parse_occ_ref(args.occurrence_a)
                        b = parse_occ_ref(args.occurrence_b)
                        rejection, stats = reject_pair(session, a, b, mc, now)
                        print(f"rejection {rejection.id}: {a} !~ {b} kind={rejection.kind}")
                        _print_stats(stats)
                    elif cmd == "reverse":
                        rejection, stats = reverse_edge(session, args.match_id, mc, now)
                        print(f"reversed match {args.match_id} via rejection {rejection.id}")
                        _print_stats(stats)
                    elif cmd == "split":
                        side_a = [parse_occ_ref(r) for r in args.side_a.split(",") if r]
                        side_b = [parse_occ_ref(r) for r in args.side_b.split(",") if r]
                        stats = split_group(session, args.vacancy, side_a, side_b, mc, now)
                        print(
                            f"split vacancy {args.vacancy}: {len(side_a)} | {len(side_b)} members"
                        )
                        _print_stats(stats)
                    if args.dry_run:
                        session.rollback()
                    else:
                        session.commit()
                finally:
                    session.close()
        except LockBusyError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 3
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    finally:
        engine.dispose()
    status = "(dry-run, not written)" if getattr(args, "dry_run", False) else "applied"
    print(f"matches {args.matches_command}: {status}")
    return 0


def _cmd_probe_mcp(config: Config, args: argparse.Namespace) -> int:
    """Scripted no-LLM MCP probe: initialize, search_jobs pages.

    Lookup-only by design: nothing is persisted and no run is recorded.
    M04F: the diagnostic may NOT bypass pacing or embargoes — it runs under
    the same writer lock and shares the request boundary (ledger pacing,
    durable Retry-After embargo, per-attempt accounting) with the live
    search, and prints AGGREGATE-ONLY output (counts, never IDs/titles/
    cursors). Refused probes (busy/embargo/cooldown) send zero requests.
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

    import httpx2
    from sqlalchemy.exc import SQLAlchemyError

    from roleradar.ingestion.embargo import (
        EmbargoRecoveryUnreadableError,
        EmbargoStorageError,
        EmbargoStore,
    )
    from roleradar.ingestion.ledger import RequestLedger, host_of_url
    from roleradar.ingestion.lock import InfrastructureError, IngestionLock, LockBusyError
    from roleradar.live.mcp import McpLiveBoundary
    from roleradar.providers.careersdenmark import (
        McpTransportAccounting,
        probe_mcp,
    )

    engine = make_engine(config.database.url)
    try:
        now = lambda: datetime.now(UTC)  # noqa: E731
        ledger = RequestLedger(engine, now=now)
        embargo = EmbargoStore(engine, now=now, marker_dir=embargo_marker_dir(config))
        host = host_of_url(source_config.base_url)
        groups = tuple(
            (
                g.name,
                g.max_requests_in_window,
                g.request_window_seconds,
                g.min_request_interval_seconds,
            )
            for g in config.groups_for_host(host)
        )
        try:
            with IngestionLock(engine):
                boundary = McpLiveBoundary(
                    ledger=ledger,
                    embargo=embargo,
                    source_key=source_config.source_key,
                    host=host,
                    endpoint_url=source_config.base_url,
                    groups=groups,
                    min_interval_seconds=source_config.min_request_interval_seconds,
                    window_cap=source_config.max_requests_in_window,
                    window_seconds=source_config.request_window_seconds,
                    now=now,
                    sleep=time.sleep,
                )
                try:
                    wait = boundary.embargo_wait()
                except EmbargoRecoveryUnreadableError:
                    print(
                        "probe refused: unreadable embargo recovery marker(s) on disk; "
                        "scope unknown — every scope fails closed until resolved "
                        "(intervention required); no requests were made"
                    )
                    return 3
                except SQLAlchemyError:
                    wait = None
                if wait is None:
                    print("probe refused: request accounting unavailable; no requests were made")
                    return 3
                if wait > 0:
                    print(
                        f"probe refused: provider embargo on scope {boundary.scope_key!r} "
                        f"for about {int(wait)}s more; no requests were made"
                    )
                    return 3
                try:
                    pacing = boundary.pacing_wait()
                except SQLAlchemyError:
                    print("probe refused: request accounting unavailable; no requests were made")
                    return 3
                if pacing > 0:
                    print(
                        f"probe refused: shared pacing needs about {int(pacing)}s more; "
                        "no requests were made"
                    )
                    return 3
                accounting = McpTransportAccounting()
                cap = min(config.live_lookup.dispatch_timeout_seconds, 60.0)
                timeout = httpx2.Timeout(
                    min(config.http.read_timeout_seconds, cap),
                    connect=min(config.http.connect_timeout_seconds, cap),
                )
                client = boundary.build_http_client(
                    accounting,
                    timeout=timeout,
                    remaining_budget=lambda: cap,
                )
                try:
                    report = probe_mcp(
                        source_config,
                        max_pages=max(1, args.max_pages),
                        http_client=client,
                        accounting=accounting,
                    )
                except BaseException as exc:
                    # M04F review fix: a 429 Retry-After observed by the
                    # diagnostic must ALSO create the durable embargo (under
                    # this writer lock) before the sanitized failure returns —
                    # otherwise a later search/probe could dispatch during the
                    # provider's still-active embargo after ordinary pacing.
                    # (The SDK may wrap the transport raise in an exception
                    # group, so also consult the accounting boundary flags.)
                    retry_after = getattr(exc, "retry_after", None)
                    if retry_after is None and "throttled" in accounting.transport_errors:
                        retry_after = accounting.throttle_retry_after
                    if retry_after is None:
                        raise
                    scope = boundary.scope_key
                    try:
                        persistence = boundary.record_throttle(float(retry_after))
                    except EmbargoStorageError:
                        print(
                            f"warning: provider embargo on scope {scope!r} could NOT be "
                            f"persisted to ANY durable storage (database and recovery "
                            f"marker both failed) — held in process memory only for about "
                            f"{int(retry_after)}s; NOT restart-safe; intervention required",
                            file=sys.stderr,
                        )
                    else:
                        if persistence == "durable":
                            print(
                                f"provider embargo recorded durably on scope {scope!r} "
                                f"(about {int(retry_after)}s; survives restarts)"
                            )
                        else:
                            print(
                                f"warning: provider embargo on scope {scope!r} could NOT be "
                                f"written to the database; a fail-closed recovery marker was "
                                f"persisted — treat the scope as embargoed for about "
                                f"{int(retry_after)}s",
                                file=sys.stderr,
                            )
                    print(
                        f"error: probe failed: throttled (HTTP 429); retry after about "
                        f"{int(retry_after)}s; no results were kept",
                        file=sys.stderr,
                    )
                    return 1
                for line in report:
                    print(line)
                print(
                    "accounting: "
                    f"accounted_attempts={accounting.attempts_recorded()} "
                    f"http_requests={accounting.http_requests} "
                    f"tool_calls={accounting.tool_calls} "
                    f"blocked_side_requests={accounting.blocked_side_requests}"
                )
                return 0
        except LockBusyError:
            print("probe refused: another writer holds the lock; no requests were made")
            return 3
        except InfrastructureError:
            print("probe refused: request accounting unavailable; no requests were made")
            return 3
        except Exception as exc:  # CLI boundary reports cleanly, never a traceback
            print(f"error: probe failed: {type(exc).__name__}", file=sys.stderr)
            return 1
    finally:
        engine.dispose()


def _cmd_boards(config: Config, args: argparse.Namespace) -> int:
    """M04A registry inspection/verification (ADR 0006)."""
    from roleradar.registry import populated_namespaces

    if args.boards_command == "list":
        engine = make_engine(config.database.url)
        try:
            from sqlalchemy import select

            from roleradar.db import make_session_factory
            from roleradar.models import BoardBinding

            factory = make_session_factory(engine)
            with factory() as session:
                rows = {
                    row.namespace: (
                        row.vendor,
                        row.tenant,
                        row.region,
                        row.populated,
                        row.rule_version,
                    )
                    for row in session.execute(select(BoardBinding)).scalars()
                }
                populated = populated_namespaces(session)
        finally:
            engine.dispose()
        print("employers (registry):")
        for key in sorted(config.registry.employers):
            employer = config.registry.employers[key]
            aliases = f" aliases={list(employer.aliases)}" if employer.aliases else ""
            print(f"  {key} — {employer.display_name}{aliases}")
        print("boards (registry) and durable bindings:")
        for ns in sorted(config.registry.boards):
            board = config.registry.boards[ns]
            row = rows.get(ns)
            if row is None:
                binding = "no durable binding yet"
            else:
                state = "populated" if row[3] or ns in populated else "unpopulated"
                binding = f"durable binding {state}, rule_version={row[4]}"
            src = config.sources.get(ns)
            src_state = (
                "no source entry (acquisition paused)"
                if src is None
                else (f"source enabled={src.enabled}")
            )
            print(
                f"  {ns}: employer={board.employer} vendor={board.vendor} "
                f"family={board.endpoint_family} region={board.region} tenant={board.tenant} "
                f"state={board.state} snapshot_capable={board.snapshot_capable} | {src_state} | "
                f"{binding}"
            )
        unbound = sorted(set(rows) - set(config.registry.boards))
        if unbound:
            print("durable bindings kept for namespaces no longer in config (evidence preserved):")
            for ns in unbound:
                vendor, tenant, region, populated_flag, _version = rows[ns]
                print(
                    f"  {ns}: vendor={vendor} tenant={tenant} region={region} "
                    f"populated={populated_flag}"
                )
        return 0
    # verify: read-only check under the writer lock; exit 2 on conflict.
    engine = make_engine(config.database.url)
    try:
        from sqlalchemy import select

        from roleradar.db import make_session_factory
        from roleradar.ingestion.lock import IngestionLock, LockBusyError
        from roleradar.models import BoardBinding

        factory = make_session_factory(engine)
        mc = matching_config(config)
        try:
            with IngestionLock(engine), factory() as session:
                conflicts = verify_board_bindings(session, mc.boards)
                source_conflicts = source_binding_conflicts(session, mc.source_vendors)
                bound_rows = {
                    row.namespace: (row.populated, row.rule_version)
                    for row in session.execute(select(BoardBinding)).scalars()
                }
                session.rollback()
        except LockBusyError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 3
    finally:
        engine.dispose()
    for ns in sorted(mc.boards):
        board = config.registry.boards[ns]
        bound = bound_rows.get(ns)
        print(
            f"board {ns}: vendor={board.vendor} tenant={board.tenant} region={board.region} "
            f"state={board.state} -> "
            + (
                f"bound (populated={bound[0]}, rule_version={bound[1]})"
                if bound is not None
                else "not yet bound"
            )
        )
    if conflicts:
        print(conflict_message(conflicts), file=sys.stderr)
    if source_conflicts:
        print(source_conflict_message(source_conflicts), file=sys.stderr)
    if conflicts or source_conflicts:
        return 2
    print("boards verify: OK — reviewed registry matches the durable bindings")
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
    if args.command == "matches":
        return _cmd_matches(config, args)
    if args.command == "probe-mcp":
        return _cmd_probe_mcp(config, args)
    if args.command == "boards":
        return _cmd_boards(config, args)
    if args.command == "schedule-approval":
        return _cmd_schedule_approval(args)
    if args.command == "probe-private-boundary":
        from roleradar.private_probe import probe_with_url

        ok, lines = probe_with_url(url=args.url, origin=args.origin, login=args.login)
        for line in lines:
            print(line)
        return 0 if ok else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
