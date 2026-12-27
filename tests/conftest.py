"""Test harness.

Tests run against a disposable PostgreSQL database (same major as local and
CI) pointed to by ROLERADAR_TEST_DATABASE_URL. All provider HTTP is mocked
with synthetic fixtures; no test makes external calls.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from alembic.config import Config as AlembicConfig
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from alembic import command
from roleradar.config import HttpBudgets, SourceConfig
from roleradar.ingestion.service import IngestionService

FIXTURES = Path(__file__).parent / "fixtures"

# --- ops process-scan isolation ---------------------------------------------
# ops/scheduler.sh and ops/host.sh detect RoleRadar scheduler/writer processes
# by scanning `ps` output (token-verified argv matching). Tests must never see
# or signal REAL processes — e.g. a production scheduler running on the
# owner's Mac — so the scan command defaults to this stub for the whole test
# session: it emulates `ps -eo pid=,command=` from an optional table file
# (ROLERADAR_PS_TABLE, one "<pid> <command...>" line per process, filtered to
# live pids) and delegates every other ps invocation to the real ps. Tests
# that exercise detection override ROLERADAR_PS_BIN / ROLERADAR_PS_TABLE.
_PS_STUB_DIR = Path(tempfile.mkdtemp(prefix="roleradar-test-ps-"))
_PS_STUB = _PS_STUB_DIR / "ps"
_PS_STUB.write_text(
    """#!/usr/bin/env bash
if [ "${1:-}" = "-eo" ] && [ "${2:-}" = "pid=,command=" ]; then
  table="${ROLERADAR_PS_TABLE:-}"
  if [ -n "$table" ] && [ -f "$table" ]; then
    while read -r pid cmd; do
      [ -n "$pid" ] || continue
      case "$pid" in *[!0-9]*) continue ;; esac
      kill -0 "$pid" 2>/dev/null && printf '%s %s\\n' "$pid" "$cmd"
    done < "$table"
  fi
  exit 0
fi
exec /bin/ps "$@"
"""
)
_PS_STUB.chmod(0o755)
os.environ.setdefault("ROLERADAR_PS_BIN", str(_PS_STUB))

TEST_DATABASE_URL = os.environ.get(
    "ROLERADAR_TEST_DATABASE_URL",
    "postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_test",
)


def load_fixture(*parts: str) -> str:
    return (FIXTURES.joinpath(*parts)).read_text()


@pytest.fixture(scope="session")
def engine() -> Engine:
    # Apply migrations to the disposable test database (idempotent at head).
    alembic_cfg = AlembicConfig(str(Path(__file__).parent.parent / "alembic.ini"))
    alembic_cfg.set_main_option("sqlalchemy.url", TEST_DATABASE_URL)
    command.upgrade(alembic_cfg, "head")
    # lock_timeout turns a stuck test into an error instead of a hang.
    eng = create_engine(
        TEST_DATABASE_URL,
        pool_pre_ping=True,
        connect_args={"options": "-c lock_timeout=5000"},
    )
    yield eng
    eng.dispose()


@pytest.fixture()
def session_factory(engine: Engine) -> sessionmaker:
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE ingestion_runs, provider_requests, occurrence_removals, "
                "match_edges, match_rejections, vacancy_aliases, board_coverage, "
                "vacancy_closure_facts, source_policies, board_bindings, "
                "vacancy_decisions, source_occurrences, vacancies, live_embargoes, "
                "application_status_events, application_drafts, applications, "
                "career_profile "
                "RESTART IDENTITY CASCADE"
            )
        )
    return sessionmaker(bind=engine, expire_on_commit=False)


@pytest.fixture()
def http_budgets() -> HttpBudgets:
    return HttpBudgets(
        connect_timeout_seconds=5.0,
        read_timeout_seconds=15.0,
        attempts_per_page=3,
        run_budget_seconds=90.0,
    )


def make_source_config(
    source_key: str, *, enabled: bool = True, page_size: int = 3
) -> SourceConfig:
    if source_key == "freehire":
        scope = {
            "cities": "Copenhagen",
            "q": "software",
            "work_mode": "onsite,hybrid",
            "source_type": "ats,company",
            "sort": "posted_at",
            "order": "desc",
        }
        base_url = "https://freehire.test/api/v1/jobs/search"
    else:
        scope = {"geo": "denmark", "industry": "engineering"}
        base_url = "https://jobicy.test/api/jobs"
    return SourceConfig(
        source_key=source_key,
        enabled=enabled,
        base_url=base_url,
        page_size=page_size,
        display_name=source_key.capitalize(),
        site_url=f"https://{source_key}.test",
        scope=scope,
        min_request_interval_seconds=1.0 if source_key == "jobicy" else 0.0,
    )


class FakeClock:
    """Controllable monotonic clock and sleep for budget/retry tests."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make_service(
    engine: Engine,
    http_budgets: HttpBudgets,
    transport: httpx.MockTransport,
    *,
    clock: FakeClock | None = None,
) -> IngestionService:
    clock = clock or FakeClock()
    return IngestionService(
        engine,
        http_budgets,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        client_factory=lambda **kwargs: httpx.Client(transport=transport, **kwargs),
    )


def paged_transport(
    pages: dict[str, str],
    *,
    first_key: str = "0",
    request_log: list[httpx.Request] | None = None,
    scripted: list[Callable[[httpx.Request, int], httpx.Response]] | None = None,
) -> httpx.MockTransport:
    """Mock transport that serves fixture bodies keyed by page position.

    `pages` maps a position value (freehire offset, jobicy cursor) to a JSON
    body. The first page is served for the initial request (no position).
    """
    requests: list[httpx.Request] = request_log if request_log is not None else []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if scripted:
            return scripted[min(len(requests) - 1, len(scripted) - 1)](request, len(requests))
        position = request.url.params.get("offset") or request.url.params.get("cursor") or first_key
        body = pages.get(position)
        if body is None:
            return httpx.Response(404, json={"error": "unknown page"})
        return httpx.Response(200, text=body)

    return httpx.MockTransport(handler)


def json_response(
    body: str, status: int = 200, headers: dict[str, str] | None = None
) -> httpx.Response:
    return httpx.Response(status, text=body, headers=headers or {})


def load_json(*parts: str) -> object:
    return json.loads(load_fixture(*parts))


# ---------------------------------------------------------------------------
# M04A registry helpers: typed board bindings for the planner's MatchingConfig.
# ---------------------------------------------------------------------------

from roleradar.catalog.planner import MatchingConfig  # noqa: E402
from roleradar.registry import BoardRef, ats_host_profiles  # noqa: E402

TETON_BOARD = BoardRef(
    namespace="ashby-teton",
    employer_key="teton-ai",
    vendor="ashby",
    endpoint_family="posting-api",
    region="global",
    tenant="teton",
)
PANDEKTES_BOARD = BoardRef(
    namespace="ashby-pandektes",
    employer_key="pandektes",
    vendor="ashby",
    endpoint_family="posting-api",
    region="global",
    tenant="pandektes",
)


GREENHOUSE_ACME_BOARD = BoardRef(
    namespace="greenhouse-acme",
    employer_key="acme",
    vendor="greenhouse",
    endpoint_family="board-api",
    region="global",
    tenant="acme",
)
LEVER_ACME_BOARD = BoardRef(
    namespace="lever-acme",
    employer_key="acme",
    vendor="lever",
    endpoint_family="postings-api",
    region="global",
    tenant="acme",
)
LEVER_EU_ACME_BOARD = BoardRef(
    namespace="lever-eu-acme",
    employer_key="acme-eu",
    vendor="lever",
    endpoint_family="postings-api",
    region="eu",
    tenant="acme",
)


def registry_boards(*extra: BoardRef) -> tuple[BoardRef, ...]:
    return (TETON_BOARD, PANDEKTES_BOARD, *extra)


def make_board_index(boards) -> dict[tuple[str, str, str], str]:
    return {(b.vendor, b.region, b.tenant): b.namespace for b in boards}


def registry_mc(
    *,
    hosts: frozenset[str] | None = None,
    boards: tuple[BoardRef, ...] | None = None,
    matchable: frozenset[str] | None = None,
    non_matchable: frozenset[str] = frozenset(),
    source_vendors: dict[str, str | None] | None = None,
    canonical=None,
    decoders=("freehire:ashby",),
) -> MatchingConfig:
    """A registry-based MatchingConfig for tests (ADR 0006).

    `decoders` entries are "<aggregator>:<vendor>" upstream-claim decoders.

    Production `matching_config()` derives `matchable` from the configured
    source entries (`auto_match`) and `source_vendors` from each source's
    provider kind; tests that simulate config edits (e.g. a removed source
    entry) should pass explicit `matchable`/`non_matchable`/`source_vendors`
    so the persisted-binding merge is actually exercised. By default
    `source_vendors` is derived from `boards` (one source per board, same
    vendor).
    """
    from roleradar.catalog.planner import MatchingConfig, UpstreamClaimDecoder
    from roleradar.registry import VENDOR_PROFILES

    if boards is None:
        boards = registry_boards()

    host_set = (
        hosts
        if hosts is not None
        else frozenset({"freehire.me", "jobicy.com", "himalayas.app", "jobs.ashbyhq.com"})
    )
    dec = tuple(
        UpstreamClaimDecoder(
            aggregator=entry.split(":", 1)[0],
            vendor=entry.split(":", 1)[1],
            tenant_pattern=VENDOR_PROFILES[entry.split(":", 1)[1]].tenant_pattern,
            id_pattern=VENDOR_PROFILES[entry.split(":", 1)[1]].id_pattern,
        )
        for entry in decoders
    )
    vendors = (
        source_vendors if source_vendors is not None else {b.namespace: b.vendor for b in boards}
    )
    return MatchingConfig(
        provider_hosts=host_set,
        canonical_url_patterns=canonical,
        ats_profiles=ats_host_profiles(),
        boards={b.namespace: b for b in boards},
        board_index=make_board_index(boards),
        upstream_decoders=dec,
        matchable_sources=matchable,
        non_matchable_sources=frozenset(non_matchable),
        source_vendors=vendors,
    )
