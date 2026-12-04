"""M04F live search service tests (ADR 0007 C, docs/milestones/04f brief).

Synthetic fixtures + a mock MCP transport only; no network. Covers: allowlist
and validation refusals with zero requests, the bounded search action
(query/area/pages handling, region narrowing, exact accounting), distinct
outcomes (empty vs all_rejected vs filtered_empty vs partial), unsafe-link
non-actionability, source attribution, geography false positives and
unknowns, cooldown/busy, the durable restart-safe Retry-After embargo
(including write-failure recovery and resume at expiry), ledger failures
before and after a charge, zero durable provider-content writes, the API
routes, config validation, and the ingest/probe shared boundary.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from roleradar.api.app import create_app
from roleradar.catalog.planner import MatchingConfig
from roleradar.config import HttpBudgets, LiveLookupSettings, RequestGroup, SourceConfig
from roleradar.ingestion.embargo import EmbargoStore
from roleradar.ingestion.lock import IngestionLock
from roleradar.ingestion.service import IngestionService, SourceCadenceError
from roleradar.live.service import (
    LiveLookupService,
    LiveSearchValidationError,
    LiveSourceNotAllowedError,
    UnknownLiveSourceError,
)
from roleradar.models import Base, LiveEmbargo, ProviderRequest
from roleradar.registry import BoardRegistry
from tests.m04f_helpers import ENDPOINT, MockMcpServer, job, page
from tests.test_m04f_transport import DualClock, ledger_count

NOW = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)

CD_GROUPS = (
    RequestGroup(
        name="careersdenmark-mcp",
        hosts=["careersdenmark.example"],
        max_requests_in_window=2000,
        request_window_seconds=86400,
        min_request_interval_seconds=2.0,
    ),
)

AREA = ["Copenhagen", "København", "Frederiksberg", "Lyngby"]


def cd_cfg(base_url: str = ENDPOINT, *, enabled: bool = False) -> SourceConfig:
    return SourceConfig(
        source_key="careersdenmark",
        enabled=enabled,
        base_url=base_url,
        page_size=25,
        display_name="Careers Denmark (MCP)",
        site_url="https://careersdenmark.example",
        kind="careersdenmark",
        min_request_interval_seconds=2.0,
    )


def other_cfg() -> SourceConfig:
    return SourceConfig(
        source_key="lever-veo",
        enabled=False,
        base_url="https://api.lever.example/v0/postings",
        page_size=50,
        display_name="Lever — Veo",
        site_url="https://jobs.lever.example/veo",
        kind="lever",
    )


SOURCES = {"careersdenmark": cd_cfg(), "lever-veo": other_cfg()}


def settings(**overrides) -> LiveLookupSettings:
    base = dict(
        allow=["lever-veo"],
        search_allow=["careersdenmark"],
        dispatch_timeout_seconds=10.0,
        page_limit=100,
        search_page_rows=10,
        search_max_pages=2,
        search_max_rows=20,
    )
    base.update(overrides)
    return LiveLookupSettings(**base)


def make_service(
    engine: Engine,
    clock: DualClock,
    server: MockMcpServer,
    *,
    st: LiveLookupSettings | None = None,
    sources: dict[str, SourceConfig] | None = None,
    marker_dir=None,
) -> LiveLookupService:
    return LiveLookupService(
        engine,
        sources=sources or SOURCES,
        registry=BoardRegistry(employers={}, boards={}, board_index={}),
        matching=MatchingConfig(),
        request_groups=CD_GROUPS,
        http=HttpBudgets(),
        settings=st or settings(),
        area_municipalities=AREA,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=clock.now,
        mcp_inner_transport=server.transport(),
        embargo_marker_dir=marker_dir,
    )


def embargo_rows(engine: Engine) -> list[tuple[str, datetime]]:
    from sqlalchemy.orm import Session

    with Session(engine) as session:
        return [(r.scope_key, r.expires_at) for r in session.execute(select(LiveEmbargo)).scalars()]


def dump_all_tables(engine: Engine) -> dict[str, list[str]]:
    from sqlalchemy.orm import Session

    dump: dict[str, list[str]] = {}
    with Session(engine) as session:
        for table in Base.metadata.sorted_tables:
            rows = session.execute(select(table)).all()
            dump[table.name] = sorted(str(tuple(row)) for row in rows)
    return dump


def scan_for_markers(engine: Engine, markers: tuple[str, ...]) -> list[str]:
    from sqlalchemy.orm import Session

    found: list[str] = []
    with Session(engine) as session:
        for table in Base.metadata.sorted_tables:
            for row in session.execute(select(table)).all():
                blob = str(tuple(row))
                for marker in markers:
                    if marker in blob:
                        found.append(f"{table.name}:{marker}")
    return found


# ---------------------------------------------------------------------------
# Refusals before dispatch (zero requests)
# ---------------------------------------------------------------------------


def test_search_refusals_make_zero_requests(engine: Engine, session_factory) -> None:
    clock = DualClock()
    server = MockMcpServer([page([job(1)])])
    service = make_service(engine, clock, server)
    with pytest.raises(UnknownLiveSourceError):
        service.search("nope", query="x", area="copenhagen", pages=1)
    with pytest.raises(LiveSourceNotAllowedError):
        service.search("lever-veo", query="x", area="copenhagen", pages=1)
    for bad in ("", "   ", "x" * 121, "bad\x00query"):
        with pytest.raises(LiveSearchValidationError):
            service.search("careersdenmark", query=bad, area="copenhagen", pages=1)
    with pytest.raises(LiveSearchValidationError):
        service.search("careersdenmark", query="ok", area="moon", pages=1)
    for bad_pages in (0, 3, -1):
        with pytest.raises(LiveSearchValidationError):
            service.search("careersdenmark", query="ok", area="copenhagen", pages=bad_pages)
    assert server.requests == []
    assert ledger_count(engine) == 0
    assert service.search_sources()[0].key == "careersdenmark"


# ---------------------------------------------------------------------------
# Happy paths and argument mapping
# ---------------------------------------------------------------------------


def test_search_copenhagen_sends_query_and_region_and_accounts_each_http_attempt(
    engine: Engine, session_factory
) -> None:
    clock = DualClock()
    server = MockMcpServer(
        [
            page(
                [
                    job(1, location="Copenhagen K"),
                    job(2, location="Aarhus"),
                    job(3, location="Remote"),
                ]
            )
        ]
    )
    service = make_service(engine, clock, server)
    outcome = service.search(
        "careersdenmark", query="  software engineer  ", area="copenhagen", pages=1
    )
    assert outcome.status == "ok"
    assert outcome.dispatched is True
    assert outcome.accounted_attempts == 3  # initialize + initialized + one search POST
    assert outcome.http_requests == 3
    assert outcome.tool_calls == 1
    assert outcome.pages_fetched == 1
    assert outcome.rows_returned == 1  # only the Copenhagen-area row survives the local filter
    assert outcome.filtered_count == 2
    item = outcome.items[0]
    assert item.area_label == "area"
    assert item.upstream_source == "Synthetic ATS"
    assert item.published_at == datetime(2026, 12, 1, tzinfo=UTC)
    assert item.listing_url == "https://employer.example/jobs/1"
    assert item.apply_url is None  # original_url is listing evidence, not an apply URL
    assert item.work_mode == "unknown"  # no documented evidence -> unknown
    # The trimmed query and the documented region narrowing are the only
    # search arguments sent, and only inside the search POST body.
    args = server.search_arguments()
    assert len(args) == 1
    assert args[0]["query"] == "software engineer"
    assert args[0]["region"] == "Hovedstaden"
    assert args[0]["limit"] == 10
    assert all(
        "software" not in json.dumps(r["params"])
        for r in server.requests
        if r["jsonrpc_method"] != "tools/call"
    )
    # Ledger: one row per physical attempt, charged to the shared group.
    from sqlalchemy.orm import Session

    with Session(engine) as session:
        rows = session.execute(select(ProviderRequest)).scalars().all()
    assert len(rows) == 3
    assert all(
        r.group_key == "careersdenmark-mcp" and r.host == "careersdenmark.example" for r in rows
    )
    assert embargo_rows(engine) == []


def test_search_denmark_area_excludes_only_explicit_mismatches_and_labels_unresolved(
    engine: Engine, session_factory
) -> None:
    clock = DualClock()
    server = MockMcpServer(
        [
            page(
                [
                    job(1, location="Berlin, Germany"),
                    job(2, location="Remote"),
                    job(3, location="Aarhus, Danmark"),
                    job(4, location="København"),
                    job(5, location="Malmö, Sverige"),
                ]
            )
        ]
    )
    service = make_service(engine, clock, server)
    outcome = service.search("careersdenmark", query="data", area="denmark", pages=1)
    assert outcome.status == "ok"
    assert outcome.filtered_count == 2  # Berlin + Malmö excluded as explicit mismatches
    assert outcome.rows_returned == 3
    by_id_loc = {i.location_text: i.area_label for i in outcome.items}
    assert by_id_loc["Remote"] == "unresolved"  # bare Remote: eligibility unknown, kept
    assert by_id_loc["Aarhus, Danmark"] == "denmark"
    assert by_id_loc["København"] == "area"
    # No region narrowing for the broader Danish discovery.
    assert "region" not in server.search_arguments()[0]


def test_geography_false_positives_are_not_mismatches(engine: Engine, session_factory) -> None:
    clock = DualClock()
    server = MockMcpServer(
        [page([job(1, location="Copenhagen South Harbour"), job(2, location="Remote, EU")])]
    )
    service = make_service(engine, clock, server)
    outcome = service.search("careersdenmark", query="x", area="denmark", pages=1)
    assert outcome.filtered_count == 0
    assert outcome.rows_returned == 2  # neither is an explicit non-DK statement


def test_short_geo_tokens_inside_unrelated_words_are_not_mismatches(
    engine: Engine, session_factory
) -> None:
    """Regression: the word-boundary assertions must apply to the WHOLE grouped
    token set — "uk"/"usa"/"oslo" inside "Duke"/"Medusa"/"Osloer" never match."""
    clock = DualClock()
    server = MockMcpServer(
        [
            page(
                [
                    job(1, location="Duke University campus"),
                    job(2, location="Medusa Hotels lobby"),  # "usa" inside "Medusa"
                    job(3, location="Osloer Tea Room"),  # "oslo" inside a longer word
                    job(4, location="The UK office"),  # genuine explicit mismatch
                ]
            )
        ]
    )
    service = make_service(engine, clock, server)
    outcome = service.search("careersdenmark", query="x", area="denmark", pages=1)
    assert outcome.filtered_count == 1  # only the explicit UK row
    kept = {i.location_text for i in outcome.items}
    assert kept == {"Duke University campus", "Medusa Hotels lobby", "Osloer Tea Room"}


def test_multi_location_workplaces_keep_danish_alternatives(
    engine: Engine, session_factory
) -> None:
    """Multiple valid workplace locations are alternatives (OR): an explicit
    foreign alternative never excludes a vacancy that also has verified
    Copenhagen/Danish workplace evidence; exclusively foreign locations and
    unresolved remote geography behave distinctly."""
    clock = DualClock()
    server = MockMcpServer(
        [
            page(
                [
                    job(1, location="Copenhagen / Stockholm"),
                    job(2, location="Copenhagen, London, Berlin"),
                    job(3, location="Stockholm, Göteborg, Malmö"),  # exclusively Swedish
                    job(4, location="Aarhus, Danmark"),  # other Danish workplace
                    job(5, location="Remote, worldwide"),  # unresolved remote geography
                    job(6, location="Berlin, Germany"),
                ]
            )
        ]
    )
    service = make_service(engine, clock, server)
    outcome = service.search("careersdenmark", query="x", area="denmark", pages=1)
    assert outcome.filtered_count == 2  # jobs 3 and 6: genuinely foreign-only
    labels = {i.location_text: i.area_label for i in outcome.items}
    assert labels == {
        "Copenhagen / Stockholm": "area",
        "Copenhagen, London, Berlin": "area",
        "Aarhus, Danmark": "denmark",
        "Remote, worldwide": "unresolved",
    }
    # A Danish workplace is NOT Denmark-eligibility evidence: the label says
    # where the workplace is; remote eligibility stays unknown (work_mode).
    assert all(i.work_mode == "unknown" for i in outcome.items)

    # The Copenhagen-area view keeps multi-location rows with a Danish
    # alternative and drops foreign-only ones.
    clock.advance(3.0)
    service2 = make_service(engine, clock, server)
    out2 = service2.search("careersdenmark", query="x", area="copenhagen", pages=1)
    kept2 = {i.location_text for i in out2.items}
    assert kept2 == {"Copenhagen / Stockholm", "Copenhagen, London, Berlin"}
    assert out2.filtered_count == 4


def test_non_public_hosts_and_generic_career_pages_are_non_actionable(
    engine: Engine, session_factory
) -> None:
    """Link-validation contract: the original listing link must be a safe
    PUBLIC HTTPS URL on a non-aggregator host with a specific (non-generic)
    path. Listing URLs are never fetched to establish liveness."""
    clock = DualClock()
    server = MockMcpServer(
        [
            page(
                [
                    job(1, original_url="https://localhost/jobs/1"),
                    job(2, original_url="https://192.168.1.10/jobs/2"),
                    job(3, original_url="https://169.254.169.254/latest/meta"),
                    job(4, original_url="https://printer.local/jobs/4"),
                    job(5, original_url="https://employer.example/careers"),  # generic career page
                    job(6, original_url="https://employer.example/jobs"),  # generic root
                    job(7, original_url="https://employer.example/en"),  # language root
                    job(8, original_url="https://employer.example/careers/123"),  # specific posting
                    job(9, original_url="https://employer.example/jobs/9"),
                ]
            )
        ]
    )
    service = make_service(engine, clock, server)
    outcome = service.search("careersdenmark", query="x", area="denmark", pages=1)
    links = {item.listing_url for item in outcome.items if item.listing_url is not None}
    assert links == {
        "https://employer.example/careers/123",
        "https://employer.example/jobs/9",
    }
    assert all(item.apply_url is None for item in outcome.items)
    assert sum(1 for i in outcome.items if i.listing_url is None) == 7


def test_valid_first_page_malformed_second_page_is_an_explicit_partial(
    engine: Engine, session_factory
) -> None:
    """Regression: parsing happens inside the tool-call exception boundary, so
    a malformed LATER page keeps the accepted first page as a partial outcome
    with a sanitized reason — and no further pages are requested."""
    clock = DualClock()
    server = MockMcpServer(
        [page([job(1, location="Copenhagen")], next_cursor="c2"), {"jobs": "not-a-list"}]
    )
    service = make_service(engine, clock, server)
    outcome = service.search("careersdenmark", query="x", area="denmark", pages=2)
    assert outcome.status == "partial"
    assert outcome.later_page_failed is True
    assert outcome.stop_reason == "page_failed"
    assert outcome.rows_returned == 1  # the valid first page is preserved
    assert outcome.items[0].title == "Synthetic Role"
    assert outcome.pages_fetched == 1
    assert len(server.search_arguments()) == 2  # no third page after the failure


def test_repeated_page_and_invalid_cursor_stop_after_a_valid_first_page(
    engine: Engine, session_factory
) -> None:
    # repeated page: page 2 repeats page 1's rows
    clock = DualClock()
    server = MockMcpServer([page([job(1)], next_cursor="c2"), page([job(1)], next_cursor="c3")])
    service = make_service(engine, clock, server)
    outcome = service.search("careersdenmark", query="x", area="denmark", pages=2)
    assert outcome.stop_reason == "repeated_page"
    assert outcome.rows_returned == 1 and outcome.duplicate_count == 0  # page-level stop
    assert len(server.search_arguments()) == 2

    # invalid (non-string) cursor: stops distinctly as malformed_cursor
    clock.advance(3.0)
    server2 = MockMcpServer([page([job(2)], next_cursor=12345)])
    service2 = make_service(engine, clock, server2)
    out2 = service2.search("careersdenmark", query="x", area="denmark", pages=2)
    assert out2.stop_reason == "malformed_cursor"
    assert out2.rows_returned == 1
    assert len(server2.search_arguments()) == 1  # no second page sent


def test_unsafe_and_generic_links_are_non_actionable(engine: Engine, session_factory) -> None:
    clock = DualClock()
    server = MockMcpServer(
        [
            page(
                [
                    job(1, original_url="http://insecure.example/j/1"),  # not https
                    job(
                        2, original_url="https://careersdenmark.example/opportunities/2"
                    ),  # aggregator
                    job(3, original_url="https://careersdenmark.example/"),  # generic page
                    job(4, original_url=None),  # missing
                    job(5, original_url="https://user:pw@employer.example/j/5"),  # credentials
                    job(6, original_url="https://employer.example/j/6"),  # valid
                ]
            )
        ]
    )
    service = make_service(engine, clock, server)
    outcome = service.search("careersdenmark", query="x", area="denmark", pages=1)
    links = {item.listing_url for item in outcome.items if item.listing_url is not None}
    assert links == {"https://employer.example/j/6"}  # only the safe public HTTPS link
    # The listing link is never promoted to an apply URL without separate evidence.
    assert all(item.apply_url is None for item in outcome.items)
    # Missing/unsafe/generic links are non-actionable (absent, not offered).
    assert sum(1 for i in outcome.items if i.listing_url is None) == 5


def test_two_page_search_follows_cursor_and_dedupes_in_memory(
    engine: Engine, session_factory
) -> None:
    clock = DualClock()
    server = MockMcpServer(
        [page([job(1), job(2)], next_cursor="ZZCURSOR2"), page([job(2), job(3)], next_cursor=None)]
    )
    service = make_service(engine, clock, server)
    outcome = service.search("careersdenmark", query="x", area="denmark", pages=2)
    assert outcome.status == "ok"
    assert outcome.pages_fetched == 2
    assert outcome.tool_calls == 2
    assert outcome.accounted_attempts == 4 and outcome.http_requests == 4
    assert outcome.duplicate_count == 1
    assert outcome.rows_returned == 3
    assert outcome.capped is False
    args = server.search_arguments()
    assert args[1]["cursor"] == "ZZCURSOR2"
    assert args[1]["query"] == args[0]["query"]  # same arguments on the followed page


# ---------------------------------------------------------------------------
# Distinct outcomes
# ---------------------------------------------------------------------------


def test_empty_all_rejected_filtered_empty_and_partial_are_distinct(
    engine: Engine, session_factory
) -> None:
    clock = DualClock()
    # genuinely empty: validated response with zero raw postings
    server = MockMcpServer([page([])])
    service = make_service(engine, clock, server)
    out = service.search("careersdenmark", query="x", area="denmark", pages=1)
    assert out.status == "empty" and out.raw_rows == 0 and out.rows_returned == 0
    assert out.dispatched is True  # the attempts were accounted

    # all rows rejected
    clock.advance(3.0)
    server2 = MockMcpServer([page([{"title": "no id"}, {"id": 5}])])  # second: missing title
    service2 = make_service(engine, clock, server2)
    out2 = service2.search("careersdenmark", query="x", area="denmark", pages=1)
    assert out2.status == "all_rejected"
    assert out2.raw_rows == 2 and out2.rejected_count == 2 and out2.rows_returned == 0

    # filtered empty: rows accepted but the local area filter displays none
    clock.advance(3.0)
    server3 = MockMcpServer([page([job(1, location="Berlin")])])
    service3 = make_service(engine, clock, server3)
    out3 = service3.search("careersdenmark", query="x", area="copenhagen", pages=1)
    assert out3.status == "filtered_empty"
    assert out3.raw_rows == 1 and out3.filtered_count == 1 and out3.rows_returned == 0

    # partial: accepted + rejected
    clock.advance(3.0)
    server4 = MockMcpServer([page([job(1), {"title": "no id"}])])
    service4 = make_service(engine, clock, server4)
    out4 = service4.search("careersdenmark", query="x", area="denmark", pages=1)
    assert out4.status == "partial"
    assert out4.rows_returned == 1 and out4.rejected_count == 1


# ---------------------------------------------------------------------------
# Cooldown / busy
# ---------------------------------------------------------------------------


def test_second_search_within_spacing_is_cooldown_with_zero_dispatch(
    engine: Engine, session_factory
) -> None:
    clock = DualClock()
    server = MockMcpServer([page([job(1)])])
    service = make_service(engine, clock, server)
    first = service.search("careersdenmark", query="x", area="denmark", pages=1)
    assert first.status == "ok" and first.accounted_attempts == 3
    requests_after_first = len(server.requests)
    second = service.search("careersdenmark", query="y", area="denmark", pages=1)
    assert second.status == "cooldown"
    assert second.dispatched is False and second.accounted_attempts == 0
    assert second.retry_after_seconds is not None and second.retry_after_seconds > 0
    assert len(server.requests) == requests_after_first  # zero dispatch
    clock.advance(2.1)
    third = service.search("careersdenmark", query="z", area="denmark", pages=1)
    assert third.status == "ok"


def test_busy_while_lock_held_makes_zero_requests(engine: Engine, session_factory) -> None:
    clock = DualClock()
    server = MockMcpServer([page([job(1)])])
    service = make_service(engine, clock, server)
    with IngestionLock(engine):
        outcome = service.search("careersdenmark", query="x", area="denmark", pages=1)
    assert outcome.status == "busy" and outcome.dispatched is False
    assert server.requests == [] and ledger_count(engine) == 0


# ---------------------------------------------------------------------------
# Durable, restart-safe embargo
# ---------------------------------------------------------------------------


def _throttled_server() -> MockMcpServer:
    server = MockMcpServer([page([job(1)])])

    def hook(record, body):
        if record["jsonrpc_method"] == "tools/call":
            return httpx2.Response(
                429, json={}, headers={"retry-after": "300", "content-type": "application/json"}
            )
        return None

    server.hooks.append(hook)
    return server


def test_429_records_a_durable_embargo_that_survives_a_fresh_instance_and_resumes_at_expiry(
    engine: Engine, session_factory
) -> None:
    clock = DualClock()
    server = _throttled_server()
    service = make_service(engine, clock, server)
    out = service.search("careersdenmark", query="x", area="denmark", pages=1)
    assert out.status == "error" and out.error_kind == "throttled"
    assert out.retry_after_seconds == 300.0
    assert out.embargo_persistence == "durable"  # landed in live_embargoes
    assert out.dispatched is True  # init+initialized+429 POST were accounted
    rows = embargo_rows(engine)
    assert len(rows) == 1 and rows[0][0] == "careersdenmark-mcp"
    assert rows[0][1] == clock.now() + timedelta(seconds=300)

    # The normal 2 s pacing interval passing does NOT lift the embargo — even
    # for a FRESH service instance (app restart) over the same database.
    clock.advance(5.0)
    fresh = make_service(engine, clock, server)
    again = fresh.search("careersdenmark", query="y", area="denmark", pages=1)
    assert again.status == "cooldown"
    assert again.dispatched is False
    assert again.retry_after_seconds == pytest.approx(295.0, abs=1.0)
    assert len(server.requests) == 3  # still zero new dispatch

    # Attempts resume at the embargo expiry.
    clock.advance(296.0)
    server2 = MockMcpServer([page([job(9)])])  # recovered server
    fresh2 = make_service(engine, clock, server2)
    resumed = fresh2.search("careersdenmark", query="z", area="denmark", pages=1)
    assert resumed.status == "ok"
    assert resumed.accounted_attempts == 3


def test_longer_embargo_is_preserved_over_a_shorter_one(engine: Engine, session_factory) -> None:
    clock = DualClock()
    server = _throttled_server()  # Retry-After: 300
    service = make_service(engine, clock, server)
    service.search("careersdenmark", query="x", area="denmark", pages=1)
    clock.advance(301.0)  # first embargo expired
    server2 = MockMcpServer([page([job(1)])])

    def hook2(record, body):
        if record["jsonrpc_method"] == "tools/call":
            return httpx2.Response(
                429, json={}, headers={"retry-after": "60", "content-type": "application/json"}
            )
        return None

    server2.hooks.append(hook2)
    service2 = make_service(engine, clock, server2)
    service2.search("careersdenmark", query="y", area="denmark", pages=1)
    rows = embargo_rows(engine)
    assert len(rows) == 1
    assert rows[0][1] == clock.now() + timedelta(seconds=60)  # new embargo recorded

    # Now a longer one: write 300s directly, then a 60s throttle must not shrink it.
    store = EmbargoStore(engine, now=clock.now)
    store.record("careersdenmark-mcp", clock.now() + timedelta(seconds=300))
    store.record("careersdenmark-mcp", clock.now() + timedelta(seconds=60))
    assert store.active_expiry("careersdenmark-mcp") == clock.now() + timedelta(seconds=300)


def test_embargo_write_failure_recovers_so_a_restart_cannot_reopen_it(
    engine: Engine, session_factory, monkeypatch, tmp_path
) -> None:
    clock = DualClock()
    server = _throttled_server()
    service = make_service(engine, clock, server, marker_dir=tmp_path)
    # First embargo write fails (accounting store down at that moment).
    original_record = EmbargoStore.record
    calls = {"n": 0}

    def flaky_record(self, scope_key, expires_at):
        calls["n"] += 1
        if calls["n"] == 1:
            raise SQLAlchemyError("embargo write failed")
        return original_record(self, scope_key, expires_at)

    monkeypatch.setattr(EmbargoStore, "record", flaky_record)
    out = service.search("careersdenmark", query="x", area="denmark", pages=1)
    assert out.status == "error" and out.error_kind == "throttled"
    assert out.embargo_persistence == "recovery_marker"  # marker on disk, DB pending
    assert embargo_rows(engine) == []  # the write failed
    # In-memory embargo still holds for this runtime: cooldown, zero dispatch.
    again = service.search("careersdenmark", query="y", area="denmark", pages=1)
    assert again.status == "cooldown" and again.dispatched is False
    # The pending recovery write landed on that later locked path...
    assert len(embargo_rows(engine)) == 1
    # ...so a FRESH instance (restart) still sees the unresolved embargo.
    clock.advance(5.0)
    fresh = make_service(engine, clock, server, marker_dir=tmp_path)
    out2 = fresh.search("careersdenmark", query="z", area="denmark", pages=1)
    assert out2.status == "cooldown"
    assert len(server.requests) == 3  # zero dispatch throughout


def test_embargo_write_failure_marker_survives_an_immediate_restart(
    engine: Engine, session_factory, monkeypatch, tmp_path
) -> None:
    """Review fix: the recovery marker must be persisted BEFORE the boundary is
    released, so a restart IMMEDIATELY after the failed write (no intervening
    lookup) still cannot dispatch during the provider's Retry-After period."""
    clock = DualClock()
    server = _throttled_server()
    service = make_service(engine, clock, server, marker_dir=tmp_path)
    # The embargo's database write fails (accounting store down at that moment).
    original_record = EmbargoStore.record
    calls = {"n": 0}

    def flaky_record(self, scope_key, expires_at):
        calls["n"] += 1
        if calls["n"] == 1:
            raise SQLAlchemyError("embargo write failed")
        return original_record(self, scope_key, expires_at)

    monkeypatch.setattr(EmbargoStore, "record", flaky_record)
    out = service.search("careersdenmark", query="x", area="denmark", pages=1)
    assert out.status == "error" and out.error_kind == "throttled"
    assert out.embargo_persistence == "recovery_marker"
    assert embargo_rows(engine) == []  # the DB write failed...
    assert len(list(tmp_path.glob("embargo-*.json"))) == 1  # ...but the marker is on disk

    # IMMEDIATE restart: a fresh service instance, no intervening lookup.
    clock.advance(5.0)  # ordinary 2 s pacing has long expired
    fresh = make_service(engine, clock, server, marker_dir=tmp_path)
    out2 = fresh.search("careersdenmark", query="y", area="denmark", pages=1)
    assert out2.status == "cooldown" and out2.dispatched is False
    assert out2.retry_after_seconds == pytest.approx(295.0, abs=1.0)
    assert len(server.requests) == 3  # zero new dispatch across the restart
    # The first locked path of the fresh instance flushed the marker into the DB.
    assert len(embargo_rows(engine)) == 1
    assert list(tmp_path.glob("embargo-*.json")) == []  # marker cleared after landing


def test_embargo_store_failure_fails_closed(engine: Engine, session_factory, monkeypatch) -> None:
    clock = DualClock()
    server = MockMcpServer([page([job(1)])])
    service = make_service(engine, clock, server)

    def broken_active(self, scope_key):
        raise SQLAlchemyError("store down")

    monkeypatch.setattr(EmbargoStore, "active_expiry", broken_active)
    out = service.search("careersdenmark", query="x", area="denmark", pages=1)
    assert out.status == "error" and out.error_kind == "accounting_unavailable"
    assert out.dispatched is False
    assert server.requests == [] and ledger_count(engine) == 0


def test_embargo_unresolved_storage_failure_is_surfaced_and_fails_closed_in_process(
    engine: Engine, session_factory, monkeypatch, tmp_path
) -> None:
    """Post-merge review: when BOTH durable mechanisms fail (database write AND
    recovery-marker write), the failure is NOT silently suppressed. The outcome
    reports `embargo_persistence="unresolved"` (an operational failure requiring
    intervention — NOT restart-safe), the in-process embargo still fails closed
    (cooldown, zero dispatch), and nothing durable was written."""
    from roleradar.ingestion.embargo import EmbargoStorageError

    clock = DualClock()
    server = _throttled_server()
    service = make_service(engine, clock, server, marker_dir=tmp_path)

    def broken_record(self, scope_key, expires_at):
        raise SQLAlchemyError("db down")

    def broken_marker(self, scope_key, expires_at):
        raise OSError("disk unwritable")

    monkeypatch.setattr(EmbargoStore, "record", broken_record)
    monkeypatch.setattr(EmbargoStore, "write_recovery_marker", broken_marker)
    assert EmbargoStorageError is not None
    out = service.search("careersdenmark", query="x", area="denmark", pages=1)
    assert out.status == "error" and out.error_kind == "throttled"
    assert out.embargo_persistence == "unresolved"  # surfaced, not claimed durable
    assert out.dispatched is True  # the 429 attempt itself was accounted
    assert embargo_rows(engine) == []  # no DB row
    assert list(tmp_path.glob("embargo-*")) == []  # no marker file
    # The IN-PROCESS embargo still fails closed: cooldown, zero dispatch.
    again = service.search("careersdenmark", query="y", area="denmark", pages=1)
    assert again.status == "cooldown" and again.dispatched is False
    assert again.retry_after_seconds == pytest.approx(300.0, abs=2.0)
    assert len(server.requests) == 3  # zero new dispatch


def test_unreadable_recovery_marker_fails_every_search_closed(
    engine: Engine, session_factory, tmp_path
) -> None:
    """Post-merge review: an unreadable recovery marker is quarantined (never
    discarded as though no embargo existed) and the search fails closed with a
    sanitized operational failure requiring intervention — zero dispatch."""
    clock = DualClock()
    server = MockMcpServer([page([job(1)])])
    service = make_service(engine, clock, server, marker_dir=tmp_path)
    bad = tmp_path / "embargo-0123456789abcdef.json"
    bad.write_text("{corrupt", encoding="utf-8")
    out = service.search("careersdenmark", query="x", area="denmark", pages=1)
    assert out.status == "error" and out.error_kind == "embargo_recovery_unreadable"
    assert out.dispatched is False
    assert server.requests == [] and ledger_count(engine) == 0
    # the corrupt marker was quarantined, not deleted
    assert (tmp_path / "embargo-0123456789abcdef.unreadable").exists()
    assert not bad.exists()


# ---------------------------------------------------------------------------
# Ledger failures before and after a charge
# ---------------------------------------------------------------------------


def test_preflight_ledger_failure_is_a_closed_gate(
    engine: Engine, session_factory, monkeypatch
) -> None:
    from roleradar.ingestion.ledger import RequestLedger

    clock = DualClock()
    server = MockMcpServer([page([job(1)])])
    service = make_service(engine, clock, server)

    def broken(self, source_key):
        raise SQLAlchemyError("ledger down")

    monkeypatch.setattr(RequestLedger, "last_request_at", broken)
    out = service.search("careersdenmark", query="x", area="denmark", pages=1)
    assert out.status == "error" and out.error_kind == "accounting_unavailable"
    assert out.dispatched is False and server.requests == []


def test_charge_failure_during_transport_is_a_closed_gate_with_zero_transmission(
    engine: Engine, session_factory, monkeypatch
) -> None:
    from roleradar.ingestion.ledger import RequestLedger

    clock = DualClock()
    server = MockMcpServer([page([job(1)])])
    service = make_service(engine, clock, server)
    monkeypatch.setattr(
        RequestLedger,
        "record",
        lambda self, *a, **k: (_ for _ in ()).throw(SQLAlchemyError("down")),
    )
    out = service.search("careersdenmark", query="x", area="denmark", pages=1)
    assert out.status == "error" and out.error_kind == "accounting_unavailable"
    assert out.dispatched is False and out.accounted_attempts == 0
    assert server.requests == []  # the charge failed BEFORE transmission


# ---------------------------------------------------------------------------
# Zero durable provider-content writes
# ---------------------------------------------------------------------------


def test_search_writes_only_allowlisted_accounting(engine: Engine, session_factory, caplog) -> None:
    clock = DualClock()
    markers = (
        "ZZSYNTH-TITLE-1",
        "ZZQ-QUERY-MARKER",
        "ZZCURSOR-MARKER",
        "ZZSYNTH-EXCERPT-1",
        "987654321",
    )
    server = MockMcpServer(
        [
            page(
                [
                    job(
                        987654321,
                        title="ZZSYNTH-TITLE-1",
                        original_url="https://employer.example/z/1",
                    )
                ],
                next_cursor="ZZCURSOR-MARKER",
            ),
            page([job(987654322, title="ZZSYNTH-TITLE-2")]),
        ]
    )
    service = make_service(engine, clock, server)
    before = dump_all_tables(engine)
    with caplog.at_level("DEBUG"):
        outcome = service.search(
            "careersdenmark", query="ZZQ-QUERY-MARKER", area="denmark", pages=2
        )
    assert outcome.status == "ok"
    after = dump_all_tables(engine)
    changed = {k for k in after if after[k] != before.get(k)}
    assert changed == {"provider_requests"}  # only allowlisted request accounting
    assert len(after["provider_requests"]) == 4
    assert scan_for_markers(engine, markers) == []
    log_blob = "\n".join(r.getMessage() for r in caplog.records)
    for marker in markers:
        assert marker not in log_blob


# ---------------------------------------------------------------------------
# API surface
# ---------------------------------------------------------------------------


def make_app(
    engine: Engine,
    clock: DualClock,
    server: MockMcpServer,
    session_factory,
    *,
    marker_dir=None,
) -> TestClient:
    service = make_service(engine, clock, server, marker_dir=marker_dir)
    app = create_app(session_factory, dict(SOURCES), now=clock.now, live_service=service)
    return TestClient(app)


def test_api_search_sources_and_search_flow(engine: Engine, session_factory) -> None:
    clock = DualClock()
    server = MockMcpServer([page([job(1, location="Copenhagen")])])
    client = make_app(engine, clock, server, session_factory)

    resp = client.get("/live/search-sources")
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store, max-age=0"
    assert [i["key"] for i in resp.json()["items"]] == ["careersdenmark"]
    assert server.requests == []  # read-only route: zero provider requests

    resp = client.post(
        "/live/search",
        json={"source": "careersdenmark", "query": "software", "area": "copenhagen", "pages": 1},
    )
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store, max-age=0"
    body = resp.json()
    assert body["status"] == "ok"
    assert body["dispatched"] is True
    assert (
        body["accounted_attempts"] == 3 and body["http_requests"] == 3 and body["tool_calls"] == 1
    )
    assert body["rows_returned"] == 1
    item = body["items"][0]
    assert item["upstream_source"] == "Synthetic ATS"
    assert item["listing_url"] == "https://employer.example/jobs/1"
    assert item["area_label"] == "area"
    assert body["source"]["key"] == "careersdenmark"

    # Refusals: non-allowlisted 403, unknown 404, invalid 422 — zero requests.
    n = len(server.requests)
    assert (
        client.post("/live/search", json={"source": "lever-veo", "query": "x"}).status_code == 403
    )
    assert client.post("/live/search", json={"source": "nope", "query": "x"}).status_code == 404
    assert (
        client.post("/live/search", json={"source": "careersdenmark", "query": ""}).status_code
        == 422
    )
    assert (
        client.post(
            "/live/search", json={"source": "careersdenmark", "query": "x" * 121}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/live/search", json={"source": "careersdenmark", "query": "x", "area": "moon"}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/live/search", json={"source": "careersdenmark", "query": "x", "pages": 3}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/live/search", json={"source": "https://evil.example", "query": "x"}
        ).status_code
        == 422
    )
    assert len(server.requests) == n

    # Cross-origin dispatch refused.
    resp = client.post(
        "/live/search",
        json={"source": "careersdenmark", "query": "x"},
        headers={"Origin": "https://evil.example"},
    )
    assert resp.status_code == 403
    assert len(server.requests) == n

    # Catalog reads send zero provider requests.
    client.get("/jobs")
    client.get("/sources")
    assert len(server.requests) == n


# ---------------------------------------------------------------------------
# Post-merge P2: HTTP-level embargo_persistence forwarding on /live/search
# ---------------------------------------------------------------------------


def _search_throttled_post(client: TestClient):
    return client.post(
        "/live/search",
        json={"source": "careersdenmark", "query": "x", "area": "denmark", "pages": 1},
    )


def test_api_search_forwards_embargo_persistence_durable(engine: Engine, session_factory) -> None:
    """HTTP-level regression: POST /live/search forwards
    `outcome.embargo_persistence` — "durable" when the 429 Retry-After embargo
    landed in `live_embargoes`."""
    clock = DualClock()
    server = _throttled_server()
    client = make_app(engine, clock, server, session_factory)
    resp = _search_throttled_post(client)
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store, max-age=0"
    body = resp.json()
    assert body["status"] == "error" and body["error_kind"] == "throttled"
    assert body["retry_after_seconds"] == 300.0
    assert body["embargo_persistence"] == "durable"
    assert embargo_rows(engine)  # the durable row is really there


def test_api_search_forwards_embargo_persistence_recovery_marker(
    engine: Engine, session_factory, monkeypatch, tmp_path
) -> None:
    """... "recovery_marker" when the database write failed but the fail-closed
    marker landed on disk (still restart-safe)."""
    clock = DualClock()
    server = _throttled_server()
    client = make_app(engine, clock, server, session_factory, marker_dir=tmp_path)

    def broken_record(self, scope_key, expires_at):
        raise SQLAlchemyError("db down")

    monkeypatch.setattr(EmbargoStore, "record", broken_record)
    resp = _search_throttled_post(client)
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "error" and body["error_kind"] == "throttled"
    assert body["embargo_persistence"] == "recovery_marker"
    assert embargo_rows(engine) == []  # the DB write failed...
    assert len(list(tmp_path.glob("embargo-*.json"))) == 1  # ...but the marker is on disk


def test_api_search_forwards_embargo_persistence_unresolved(
    engine: Engine, session_factory, monkeypatch, tmp_path
) -> None:
    """... "unresolved" when NEITHER durable mechanism worked — surfaced to
    the frontend as the not-restart-safe operational failure."""
    clock = DualClock()
    server = _throttled_server()
    client = make_app(engine, clock, server, session_factory, marker_dir=tmp_path)

    def broken_record(self, scope_key, expires_at):
        raise SQLAlchemyError("db down")

    def broken_marker(self, scope_key, expires_at):
        raise OSError("disk unwritable")

    monkeypatch.setattr(EmbargoStore, "record", broken_record)
    monkeypatch.setattr(EmbargoStore, "write_recovery_marker", broken_marker)
    resp = _search_throttled_post(client)
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "error" and body["error_kind"] == "throttled"
    assert body["embargo_persistence"] == "unresolved"
    assert body["dispatched"] is True  # the 429 attempt itself was accounted
    assert embargo_rows(engine) == []
    assert list(tmp_path.glob("embargo-*")) == []


def test_api_search_non_embargo_outcomes_carry_null_embargo_persistence(
    engine: Engine, session_factory
) -> None:
    """The field is always present in the response model: null when no embargo
    was recorded (ok and pacing cooldown alike)."""
    clock = DualClock()
    server = MockMcpServer([page([job(1, location="Copenhagen")])])
    client = make_app(engine, clock, server, session_factory)
    resp = client.post(
        "/live/search",
        json={"source": "careersdenmark", "query": "x", "area": "copenhagen", "pages": 1},
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"
    assert resp.json()["embargo_persistence"] is None
    # a second submission within the 2 s shared spacing: cooldown, zero dispatch
    resp2 = client.post(
        "/live/search",
        json={"source": "careersdenmark", "query": "y", "area": "copenhagen", "pages": 1},
    )
    assert resp2.json()["status"] == "cooldown"
    assert resp2.json()["embargo_persistence"] is None
    assert resp2.json()["dispatched"] is False


# ---------------------------------------------------------------------------
# Post-merge P2: MCP row bounds enforced on oversized provider responses
# (service level) and embargo latest-expiry preservation at the service
# entry points.
# ---------------------------------------------------------------------------


def test_search_oversized_page_is_bounded_and_reported_at_service_level(
    engine: Engine, session_factory
) -> None:
    """Service level: a provider page with MORE rows than the requested
    per-page limit (25 > 10) is truncated to the limit; the outcome reports
    the violation accurately (`capped`, `stop_reason="page_bound"`, provider-
    sent `raw_rows`) and keeps `rows_returned` within the bound."""
    clock = DualClock()
    server = MockMcpServer([page([job(i, location="Copenhagen") for i in range(1, 26)])])
    service = make_service(engine, clock, server)
    outcome = service.search("careersdenmark", query="x", area="copenhagen", pages=2)
    assert outcome.status == "ok"
    assert outcome.capped is True
    assert outcome.stop_reason == "page_bound"
    assert outcome.raw_rows == 25  # provider-sent raw rows
    assert outcome.rows_returned == 10  # truncated to the per-page limit
    assert len(outcome.items) == 10
    assert outcome.pages_fetched == 1  # no second page requested after the bound
    assert len(server.search_arguments()) == 1


def test_record_embargo_entry_point_preserves_a_longer_marker_embargo(
    engine: Engine, session_factory, tmp_path
) -> None:
    """Entry point `LiveLookupService._record_embargo`: a pre-existing LONGER
    recovery marker (+600 s) survives a new SHORTER Retry-After (60 s) recorded
    while the database works — the durable row keeps the longer expiry and the
    public search path still cools down for the longer period."""
    clock = DualClock()
    server = MockMcpServer([page([job(1)])])
    service = make_service(engine, clock, server, marker_dir=tmp_path)
    scope = "careersdenmark-mcp"
    long_expiry = clock.now() + timedelta(seconds=600)
    writer = EmbargoStore(engine=None, now=clock.now, marker_dir=tmp_path)  # type: ignore[arg-type]
    writer.write_recovery_marker(scope, long_expiry)
    assert service._record_embargo(scope, 60.0) == "durable"
    assert embargo_rows(engine) == [(scope, long_expiry)]  # not shrunk to now+60
    assert list(tmp_path.glob("embargo-*.json")) == []  # marker flushed (row >= marker)
    out = service.search("careersdenmark", query="x", area="denmark", pages=1)
    assert out.status == "cooldown" and out.dispatched is False
    assert out.retry_after_seconds == pytest.approx(600.0, abs=2.0)  # the LONGER embargo holds
    assert server.requests == []  # zero dispatch


def test_pending_embargo_flush_preserves_a_longer_marker_embargo(
    engine: Engine, session_factory, tmp_path
) -> None:
    """Entry point `LiveLookupService._flush_pending_embargo_locked` (reached
    through the public `search()`): a pending SHORTER embargo write (+60 s)
    must not shrink a LONGER recovery marker (+600 s) already on disk — the
    flush lands the longer expiry in the database, clears the marker, and the
    search cools down for the longer period with zero dispatch."""
    clock = DualClock()
    server = MockMcpServer([page([job(1)])])
    service = make_service(engine, clock, server, marker_dir=tmp_path)
    scope = "careersdenmark-mcp"
    long_expiry = clock.now() + timedelta(seconds=600)
    writer = EmbargoStore(engine=None, now=clock.now, marker_dir=tmp_path)  # type: ignore[arg-type]
    writer.write_recovery_marker(scope, long_expiry)
    # a divergent shorter pending write (e.g. reloaded from an older marker)
    service._pending_embargo[scope] = clock.now() + timedelta(seconds=60)
    out = service.search("careersdenmark", query="x", area="denmark", pages=1)
    assert out.status == "cooldown" and out.dispatched is False
    assert out.retry_after_seconds == pytest.approx(600.0, abs=2.0)  # the LONGER embargo holds
    assert embargo_rows(engine) == [(scope, long_expiry)]
    assert list(tmp_path.glob("embargo-*.json")) == []
    assert server.requests == []  # zero dispatch while embargoed


# ---------------------------------------------------------------------------
# Config validation and the shared ingest/probe boundary
# ---------------------------------------------------------------------------


def test_live_lookup_config_validation_for_search_allow(tmp_path) -> None:
    from pathlib import Path

    from roleradar.config import load_config

    base = Path("config.example.toml").read_text()

    def write_cfg(text: str) -> Path:
        p = tmp_path / "cfg.toml"
        p.write_text(text)
        return p

    # valid example config loads with the careersdenmark search allowlist
    config = load_config(write_cfg(base))
    assert config.live_lookup.search_allow == ["careersdenmark"]
    assert config.sources["careersdenmark"].enabled is False
    # the embargo recovery-marker dir is configured and resolved to an
    # absolute path against the config file's directory
    marker = Path(config.live_lookup.embargo_marker_dir or "")
    assert marker.is_absolute() and marker.name == "embargo-markers"

    # wrong endpoint is rejected
    bad = base.replace(
        'base_url = "https://careersdenmark.dk/api/mcp"',
        'base_url = "https://careersdenmark.dk/api/other"',
    )
    with pytest.raises(ValueError, match="server-approved endpoint"):
        load_config(write_cfg(bad))

    # non-MCP kind in search_allow is rejected
    bad2 = base.replace('search_allow = ["careersdenmark"]', 'search_allow = ["freehire"]')
    with pytest.raises(ValueError, match="careersdenmark"):
        load_config(write_cfg(bad2))

    # out-of-bounds search settings are rejected
    bad3 = base.replace("search_max_pages = 2", "search_max_pages = 5")
    with pytest.raises(ValueError, match="search_max_pages"):
        load_config(write_cfg(bad3))
    bad4 = base.replace("search_page_rows = 10", "search_page_rows = 99")
    with pytest.raises(ValueError, match="search_page_rows"):
        load_config(write_cfg(bad4))


def test_ingest_preflight_honors_the_durable_embargo_with_zero_requests(
    engine: Engine, session_factory
) -> None:
    clock = DualClock()
    store = EmbargoStore(engine, now=clock.now)
    store.record("careersdenmark-mcp", clock.now() + timedelta(seconds=300))

    class NeverProvider:
        source_key = "careersdenmark"

        def fetch_page(self, *a, **k):  # pragma: no cover - must never run
            raise AssertionError("embargoed source must not fetch")

    cfg = cd_cfg(enabled=True)
    service = IngestionService(
        engine,
        HttpBudgets(),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=clock.now,
        request_groups=CD_GROUPS,
    )
    with pytest.raises(SourceCadenceError, match="embargo"):
        service.run(NeverProvider(), cfg, max_pages=1, scope_name="default")
    assert ledger_count(engine) == 0


def test_probe_mcp_shares_the_boundary_and_prints_aggregate_only(
    engine: Engine, session_factory, monkeypatch, capsys, tmp_path
) -> None:
    import roleradar.live.mcp as live_mcp
    from roleradar import cli
    from tests.conftest import TEST_DATABASE_URL

    server = MockMcpServer([page([job(1, title="ZZPROBE-TITLE")], next_cursor="ZZPROBE-CURSOR")])
    monkeypatch.setenv("ROLERADAR_DATABASE_URL", TEST_DATABASE_URL)

    from roleradar.providers.careersdenmark import AccountingMcpTransport

    # Route the probe's SDK client through the mock transport, keeping the
    # shared boundary (charge/pacing) intact.
    def fake_build_http_client(
        self, accounting, *, timeout, remaining_budget=None, inner_transport=None
    ):
        transport = AccountingMcpTransport(
            server.transport(),
            endpoint_url=self._endpoint_url,
            accounting=accounting,
            charge=self.charge,
            pacing_wait=lambda: 0.0,
            sleep=lambda s: None,
            remaining_budget=remaining_budget,
            now=self._now,
        )
        return live_mcp.httpx2.AsyncClient(
            transport=transport, timeout=timeout, follow_redirects=False
        )

    monkeypatch.setattr(live_mcp.McpLiveBoundary, "build_http_client", fake_build_http_client)
    monkeypatch.setattr(live_mcp.McpLiveBoundary, "pacing_wait", lambda self: 0.0)

    from pathlib import Path

    code = cli.main(
        [
            "--config",
            str(Path("config.example.toml")),
            "probe-mcp",
            "--source",
            "careersdenmark",
            "--max-pages",
            "1",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "initialize: protocol=2025-11-25" in out
    assert "search_jobs page 1: jobs=1 next_cursor=yes" in out
    assert "ZZPROBE-TITLE" not in out and "ZZPROBE-CURSOR" not in out and out != "1"
    assert "accounting: accounted_attempts=3 http_requests=3 tool_calls=1" in out
    assert "blocked_side_requests=" in out
    # The probe charged the shared ledger through the same boundary.
    assert ledger_count(engine) >= 3

    # Under an active embargo the probe is refused with zero requests. (The
    # CLI probe uses the real wall clock, so record the embargo against it.)
    real_now = lambda: datetime.now(UTC)  # noqa: E731
    store = EmbargoStore(engine, now=real_now)
    store.record("careersdenmark-mcp", real_now() + timedelta(seconds=300))
    n = len(server.requests)
    code = cli.main(
        [
            "--config",
            str(Path("config.example.toml")),
            "probe-mcp",
            "--source",
            "careersdenmark",
            "--max-pages",
            "1",
        ]
    )
    assert code == 3
    assert "embargo" in capsys.readouterr().out
    assert len(server.requests) == n


def test_probe_mcp_persists_a_429_retry_after_embargo_under_the_lock(
    engine: Engine, session_factory, monkeypatch, capsys, tmp_path
) -> None:
    """Review fix: a Retry-After observed by the probe-mcp diagnostic must ALSO
    create the durable embargo (while the writer lock is held) before the
    sanitized failure returns; a later probe is then refused with zero
    requests, and the provider's embargo survives a restart."""
    from pathlib import Path

    import roleradar.live.mcp as live_mcp
    from roleradar import cli
    from roleradar.providers.careersdenmark import AccountingMcpTransport
    from tests.conftest import TEST_DATABASE_URL

    server = _throttled_server()  # tools/call answers 429 Retry-After: 300
    monkeypatch.setenv("ROLERADAR_DATABASE_URL", TEST_DATABASE_URL)

    def fake_build_http_client(
        self, accounting, *, timeout, remaining_budget=None, inner_transport=None
    ):
        transport = AccountingMcpTransport(
            server.transport(),
            endpoint_url=self._endpoint_url,
            accounting=accounting,
            charge=self.charge,
            pacing_wait=lambda: 0.0,
            sleep=lambda s: None,
            remaining_budget=remaining_budget,
            now=self._now,
        )
        return live_mcp.httpx2.AsyncClient(
            transport=transport, timeout=timeout, follow_redirects=False
        )

    monkeypatch.setattr(live_mcp.McpLiveBoundary, "build_http_client", fake_build_http_client)
    monkeypatch.setattr(live_mcp.McpLiveBoundary, "pacing_wait", lambda self: 0.0)

    # Keep the fail-closed recovery markers in the tmp dir, not the repo.
    cfg_text = (
        Path("config.example.toml")
        .read_text()
        .replace(
            'embargo_marker_dir = ".state/embargo-markers"',
            f'embargo_marker_dir = "{tmp_path}"',
        )
    )
    cfg_path = tmp_path / "cfg.toml"
    cfg_path.write_text(cfg_text)

    code = cli.main(
        ["--config", str(cfg_path), "probe-mcp", "--source", "careersdenmark", "--max-pages", "1"]
    )
    assert code == 1
    captured = capsys.readouterr()
    assert "throttled" in captured.err
    assert "provider embargo recorded durably on scope 'careersdenmark-mcp'" in captured.out
    assert len(server.requests) == 3  # initialize + initialized + the 429 POST
    rows = embargo_rows(engine)
    assert len(rows) == 1 and rows[0][0] == "careersdenmark-mcp"

    # A later probe is refused by the durable embargo with zero new requests.
    n = len(server.requests)
    code = cli.main(
        ["--config", str(cfg_path), "probe-mcp", "--source", "careersdenmark", "--max-pages", "1"]
    )
    assert code == 3
    assert "embargo" in capsys.readouterr().out
    assert len(server.requests) == n
