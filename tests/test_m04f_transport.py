"""M04F transport-boundary tests: the pinned `mcp` SDK driven through
`AccountingMcpTransport` against a synthetic JSON-RPC server (no network).

Covers the M04F request boundary: exact physical HTTP attempts per action
(initialize + initialized notification + one POST per search page — no tool
discovery), blocked SDK side requests (GET stream / DELETE / extra attempts)
refused before transmission at zero cost, no redirects, a 429 with Retry-After
surfaced as throttling, per-attempt ledger charging immediately before each
transmission, the 3 MiB aggregate decoded cap, the action deadline, and the
multi-page `search()` guards (cursor/duplicate/repeat/bound stops).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx2
import pytest
from sqlalchemy import select
from sqlalchemy.engine import Engine

from roleradar.config import SourceConfig
from roleradar.domain import (
    InvalidResponseError,
    RunBudgetExceededError,
    ThrottledError,
)
from roleradar.ingestion.embargo import EmbargoStore
from roleradar.ingestion.ledger import RequestLedger
from roleradar.live.mcp import McpLiveBoundary
from roleradar.models import ProviderRequest
from roleradar.providers.careersdenmark import (
    LIVE_MAX_HTTP_ATTEMPTS,
    LIVE_MAX_PAYLOAD_BYTES,
    AccountingMcpTransport,
    BlockedSideRequest,
    CareersdenmarkProvider,
    McpTransportAccounting,
)
from tests.m04f_helpers import ENDPOINT, MockMcpServer, job, page

NOW = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)


class DualClock:
    """sleep advances both the monotonic clock and the wall clock."""

    def __init__(self) -> None:
        self.t = NOW
        self.mono = 1000.0

    def monotonic(self) -> float:
        return self.mono

    def sleep(self, seconds: float) -> None:
        self.mono += seconds
        self.t += timedelta(seconds=seconds)

    def now(self) -> datetime:
        return self.t

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.t += timedelta(seconds=seconds)


def careers_cfg(base_url: str = ENDPOINT) -> SourceConfig:
    return SourceConfig(
        source_key="careersdenmark",
        enabled=False,
        base_url=base_url,
        page_size=25,
        display_name="Careers Denmark (MCP)",
        site_url="https://careersdenmark.example",
        kind="careersdenmark",
        min_request_interval_seconds=0.0,  # transport tests disable pacing sleeps
    )


def make_boundary(
    engine: Engine,
    clock: DualClock,
    *,
    min_interval: float = 0.0,
    groups: tuple[tuple[str, int, float, float], ...] = (),
    endpoint: str = ENDPOINT,
) -> McpLiveBoundary:
    return McpLiveBoundary(
        ledger=RequestLedger(engine, now=clock.now),
        embargo=EmbargoStore(engine, now=clock.now),
        source_key="careersdenmark",
        host="careersdenmark.example",
        endpoint_url=endpoint,
        groups=groups,
        min_interval_seconds=min_interval,
        window_cap=0,
        window_seconds=60.0,
        now=clock.now,
        sleep=clock.sleep,
    )


def make_provider(
    engine: Engine,
    clock: DualClock,
    server: MockMcpServer,
    *,
    boundary: McpLiveBoundary | None = None,
    remaining_budget=None,
) -> tuple[CareersdenmarkProvider, McpTransportAccounting, McpLiveBoundary]:
    boundary = boundary or make_boundary(engine, clock)
    accounting = McpTransportAccounting()
    client = boundary.build_http_client(
        accounting,
        timeout=httpx2.Timeout(10.0, connect=5.0),
        remaining_budget=remaining_budget,
        inner_transport=server.transport(),
    )
    provider = CareersdenmarkProvider(
        careers_cfg(),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        http_client=client,
        accounting=accounting,
        remaining_budget=remaining_budget,
    )
    return provider, accounting, boundary


def ledger_count(engine: Engine) -> int:
    from sqlalchemy.orm import Session

    with Session(engine) as session:
        return len(session.execute(select(ProviderRequest)).scalars().all())


# ---------------------------------------------------------------------------
# Exact HTTP attempts with the real pinned SDK
# ---------------------------------------------------------------------------


def test_one_page_action_sends_exactly_initialize_initialized_and_one_search_post(
    engine: Engine, session_factory
) -> None:
    clock = DualClock()
    server = MockMcpServer([page([job(1), job(2)], next_cursor="cur-2")])
    provider, accounting, _boundary = make_provider(engine, clock, server)
    try:
        result = provider.search({"query": "software"}, max_pages=1, page_rows=10, max_rows=20)
        assert result.pages_fetched == 1
        assert result.stop_reason == "exhausted" or result.capped
        methods = server.post_methods()
        # Exactly: initialize, notifications/initialized, tools/call — and NO
        # tools/list (no tool discovery in the live path).
        assert methods == ["initialize", "notifications/initialized", "tools/call"]
        assert all(r["method"] == "POST" and r["url"] == ENDPOINT for r in server.requests)
        # The SDK's background GET stream was refused before transmission.
        assert accounting.http_requests == 3
        assert accounting.accounted_attempts == 3
        assert accounting.tool_calls == 1
        assert accounting.blocked_side_requests >= 1  # the GET stream
        assert ledger_count(engine) == 3
        # The query is sent only inside the search POST body, never elsewhere.
        search_args = server.search_arguments()
        assert search_args and search_args[0]["query"] == "software"
        assert search_args[0]["limit"] == 10
        init_body = next(r for r in server.requests if r["jsonrpc_method"] == "initialize")
        assert "software" not in json.dumps(init_body["params"])
    finally:
        provider.close()


def test_two_page_action_sends_exactly_four_posts_and_follows_cursor_with_same_arguments(
    engine: Engine, session_factory
) -> None:
    clock = DualClock()
    server = MockMcpServer(
        [
            page([job(1), job(2)], next_cursor="cur-2"),
            page([job(3), job(1)], next_cursor=None),  # job(1) duplicated across pages
        ]
    )
    provider, accounting, _ = make_provider(engine, clock, server)
    try:
        result = provider.search(
            {"query": "backend", "region": "Hovedstaden"}, max_pages=2, page_rows=10, max_rows=20
        )
        assert server.post_methods() == [
            "initialize",
            "notifications/initialized",
            "tools/call",
            "tools/call",
        ]
        assert accounting.http_requests == LIVE_MAX_HTTP_ATTEMPTS == 4
        assert accounting.accounted_attempts == 4
        assert accounting.tool_calls == 2
        assert result.pages_fetched == 2
        assert result.duplicate_count == 1  # deduped by provider namespace + ID
        assert len(result.observations) == 3
        args = server.search_arguments()
        assert args[0].get("cursor") is None or "cursor" not in args[0]
        assert args[1]["cursor"] == "cur-2"
        # Same arguments on the followed page, plus the cursor.
        assert args[1]["query"] == args[0]["query"] == "backend"
        assert args[1]["region"] == args[0]["region"] == "Hovedstaden"
        assert ledger_count(engine) == 4
    finally:
        provider.close()


def test_sdk_get_stream_and_delete_are_blocked_before_transmission_at_zero_cost(
    engine: Engine, session_factory
) -> None:
    clock = DualClock()
    server = MockMcpServer([page([job(1)])])
    provider, accounting, _ = make_provider(engine, clock, server)
    try:
        provider.search({"query": "x"}, max_pages=1, page_rows=10, max_rows=20)
        # Every recorded server request is a POST to the pinned endpoint; the
        # SDK's GET stream never reached the transport, and no DELETE was sent
        # on close (terminate_on_close=False + method allowlist).
        assert all(r["method"] == "POST" for r in server.requests)
        assert accounting.blocked_side_requests >= 1
        assert accounting.http_requests == 3
        assert ledger_count(engine) == 3
    finally:
        provider.close()
    assert all(r["method"] == "POST" for r in server.requests)  # still no DELETE after close


def test_redirect_is_never_followed(engine: Engine, session_factory) -> None:
    clock = DualClock()
    server = MockMcpServer([page([job(1)])])

    def redirect_hook(record, body):
        if record["jsonrpc_method"] == "tools/call":
            return httpx2.Response(
                302,
                headers={
                    "location": "https://evil.example/steal",
                    "content-type": "application/json",
                },
            )
        return None

    server.hooks.append(redirect_hook)
    provider, accounting, _ = make_provider(engine, clock, server)
    try:
        with pytest.raises(InvalidResponseError):
            provider.search({"query": "x"}, max_pages=1, page_rows=10, max_rows=20)
        # The redirect attempt was transmitted (charged), but no follow-up
        # request went to the redirect target.
        assert all(r["url"] == ENDPOINT for r in server.requests)
        assert accounting.accounted_attempts == 3
    finally:
        provider.close()


def test_attempt_cap_blocks_a_fifth_request_before_transmission(engine: Engine) -> None:
    clock = DualClock()
    accounting = McpTransportAccounting()
    seen: list[str] = []

    class Inner(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            seen.append(request.method)
            return httpx2.Response(202, headers={"content-type": "application/json"})

    charged: list[int] = []
    transport = AccountingMcpTransport(
        Inner(),
        endpoint_url=ENDPOINT,
        accounting=accounting,
        charge=lambda: charged.append(1),
        pacing_wait=lambda: 0.0,
        sleep=clock.sleep,
        remaining_budget=None,
        now=clock.now,
        max_attempts=2,
    )

    async def drive() -> None:
        for _ in range(3):
            req = httpx2.Request("POST", ENDPOINT)
            try:
                await transport.handle_async_request(req)
            except BlockedSideRequest:
                return
        raise AssertionError("expected the cap to block")

    import asyncio

    asyncio.new_event_loop().run_until_complete(drive())
    assert len(seen) == 2  # only two physical requests transmitted
    assert len(charged) == 2  # charged immediately before each
    assert accounting.blocked_side_requests == 1  # third refused at zero cost


def test_non_post_and_off_endpoint_requests_are_blocked_at_zero_cost() -> None:
    clock = DualClock()
    accounting = McpTransportAccounting()
    seen: list[str] = []

    class Inner(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            seen.append(request.method)
            return httpx2.Response(200, json={})

    charged: list[int] = []
    transport = AccountingMcpTransport(
        Inner(),
        endpoint_url=ENDPOINT,
        accounting=accounting,
        charge=lambda: charged.append(1),
        pacing_wait=lambda: 0.0,
        sleep=clock.sleep,
        remaining_budget=None,
        now=clock.now,
    )

    import asyncio

    async def drive() -> None:
        for method, url in (
            ("GET", ENDPOINT),
            ("DELETE", ENDPOINT),
            ("POST", "https://careersdenmark.example/api/mcp/other"),
            ("POST", "http://careersdenmark.example/api/mcp"),  # downgrade refused
            ("POST", "https://evil.example/api/mcp"),
        ):
            with pytest.raises(BlockedSideRequest):
                await transport.handle_async_request(httpx2.Request(method, url))

    asyncio.new_event_loop().run_until_complete(drive())
    assert seen == [] and charged == []
    assert accounting.blocked_side_requests == 5


def test_429_with_retry_after_seconds_and_http_date_surface_as_throttled(
    engine: Engine, session_factory
) -> None:
    for header_value, expected in (("120", 120.0), (None, None)):
        before = ledger_count(engine)
        clock = DualClock()
        server = MockMcpServer([page([job(1)])])

        def hook(record, body, hv=header_value):
            if record["jsonrpc_method"] == "tools/call":
                headers = {"content-type": "application/json"}
                if hv is not None:
                    headers["retry-after"] = hv
                return httpx2.Response(429, json={"error": "slow down"}, headers=headers)
            return None

        server.hooks.append(hook)
        provider, accounting, _ = make_provider(engine, clock, server)
        try:
            with pytest.raises(ThrottledError) as exc_info:
                provider.search({"query": "x"}, max_pages=1, page_rows=10, max_rows=20)
            assert exc_info.value.retry_after == expected
            assert accounting.throttle_retry_after == expected
            # init + initialized were transmitted and charged; the 429 POST
            # was transmitted and charged too.
            assert accounting.accounted_attempts == 3
            assert ledger_count(engine) - before == 3
        finally:
            provider.close()

    # HTTP-date form
    before = ledger_count(engine)
    clock = DualClock()
    server = MockMcpServer([page([job(1)])])
    date_value = "Fri, 04 Dec 2026 12:03:00 GMT"  # +180s from NOW

    def hook(record, body):
        if record["jsonrpc_method"] == "tools/call":
            return httpx2.Response(
                429,
                json={},
                headers={"retry-after": date_value, "content-type": "application/json"},
            )
        return None

    server.hooks.append(hook)
    provider, accounting, _ = make_provider(engine, clock, server)
    try:
        with pytest.raises(ThrottledError) as exc_info:
            provider.search({"query": "x"}, max_pages=1, page_rows=10, max_rows=20)
        assert exc_info.value.retry_after == pytest.approx(180.0, abs=1.0)
    finally:
        provider.close()


def test_aggregate_payload_cap_is_enforced_across_responses() -> None:
    clock = DualClock()
    accounting = McpTransportAccounting()

    class Inner(httpx2.AsyncBaseTransport):
        def __init__(self) -> None:
            self.calls = 0

        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            self.calls += 1
            chunk = b"x" * (2 * 1024 * 1024)  # 2 MiB per response
            from tests.m04f_helpers import ChunkStream

            return httpx2.Response(
                200,
                stream=ChunkStream([chunk]),
                headers={"content-type": "application/json"},
                request=request,
            )

    inner = Inner()
    transport = AccountingMcpTransport(
        inner,
        endpoint_url=ENDPOINT,
        accounting=accounting,
        charge=lambda: None,
        pacing_wait=lambda: 0.0,
        sleep=clock.sleep,
        remaining_budget=None,
        now=clock.now,
        max_payload_bytes=LIVE_MAX_PAYLOAD_BYTES,
    )

    import asyncio

    async def drive() -> None:
        req = httpx2.Request("POST", ENDPOINT)
        resp = await transport.handle_async_request(req)
        await resp.aread()  # 2 MiB ok
        assert accounting.payload_bytes == 2 * 1024 * 1024
        resp2 = await transport.handle_async_request(httpx2.Request("POST", ENDPOINT))
        with pytest.raises(InvalidResponseError):
            await resp2.aread()  # would exceed the 3 MiB aggregate

    asyncio.new_event_loop().run_until_complete(drive())
    assert accounting.payload_bytes > LIVE_MAX_PAYLOAD_BYTES


def test_deadline_blocks_before_charge_and_slow_drip_fails_during_read() -> None:
    clock = DualClock()
    accounting = McpTransportAccounting()
    seen: list[str] = []

    class Inner(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            seen.append(request.method)
            return httpx2.Response(200, content=b"{}", request=request)

    charged: list[int] = []
    transport = AccountingMcpTransport(
        Inner(),
        endpoint_url=ENDPOINT,
        accounting=accounting,
        charge=lambda: charged.append(1),
        pacing_wait=lambda: 0.0,
        sleep=clock.sleep,
        remaining_budget=lambda: -1.0,  # deadline already exhausted
        now=clock.now,
    )

    import asyncio

    async def drive() -> None:
        with pytest.raises(RunBudgetExceededError):
            await transport.handle_async_request(httpx2.Request("POST", ENDPOINT))

    asyncio.new_event_loop().run_until_complete(drive())
    assert seen == [] and charged == []  # refusal before charge: zero dispatch
    assert accounting.accounted_attempts == 0


def test_charge_failure_before_transmission_is_a_closed_gate() -> None:
    from sqlalchemy.exc import SQLAlchemyError

    clock = DualClock()
    accounting = McpTransportAccounting()
    seen: list[str] = []

    class Inner(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            seen.append(request.method)
            return httpx2.Response(200, json={})

    def failing_charge() -> None:
        raise SQLAlchemyError("ledger down")

    transport = AccountingMcpTransport(
        Inner(),
        endpoint_url=ENDPOINT,
        accounting=accounting,
        charge=failing_charge,
        pacing_wait=lambda: 0.0,
        sleep=clock.sleep,
        remaining_budget=None,
        now=clock.now,
    )

    import asyncio

    async def drive() -> None:
        with pytest.raises(SQLAlchemyError):
            await transport.handle_async_request(httpx2.Request("POST", ENDPOINT))

    asyncio.new_event_loop().run_until_complete(drive())
    assert seen == []  # nothing transmitted
    assert accounting.accounted_attempts == 0  # and nothing charged


# ---------------------------------------------------------------------------
# search() stop guards
# ---------------------------------------------------------------------------


def _run_search(engine: Engine, server: MockMcpServer, params=None, max_pages=2, max_rows=20):
    clock = DualClock()
    provider, accounting, _ = make_provider(engine, clock, server)
    try:
        return provider.search(
            params or {"query": "x"}, max_pages=max_pages, page_rows=10, max_rows=max_rows
        ), accounting
    finally:
        provider.close()


def test_search_stops_on_empty_page(engine: Engine, session_factory) -> None:
    server = MockMcpServer([page([], next_cursor="cur-x")])
    result, _ = _run_search(engine, server)
    assert result.stop_reason == "empty_page"
    assert result.raw_rows == 0 and not result.capped


def test_search_stops_on_repeated_cursor(engine: Engine, session_factory) -> None:
    server = MockMcpServer([page([job(1)], next_cursor="same"), page([job(2)], next_cursor="same")])
    result, _ = _run_search(engine, server)
    assert result.stop_reason == "repeated_cursor"
    assert result.pages_fetched == 2


def test_search_stops_on_malformed_cursor(engine: Engine, session_factory) -> None:
    server = MockMcpServer([page([job(1)], next_cursor=12345)])  # not a string
    result, _ = _run_search(engine, server)
    assert result.stop_reason == "malformed_cursor"


def test_search_stops_on_repeated_page(engine: Engine, session_factory) -> None:
    server = MockMcpServer(
        [page([job(1), job(2)], next_cursor="c2"), page([job(2), job(1)], next_cursor="c3")]
    )
    result, _ = _run_search(engine, server)
    assert result.stop_reason == "repeated_page"


def test_search_reports_capped_on_a_full_page(engine: Engine, session_factory) -> None:
    jobs = [job(i) for i in range(1, 11)]  # exactly the limit (10) on page 1
    server = MockMcpServer([page(jobs, next_cursor="c2"), page([job(50)], next_cursor=None)])
    result, _ = _run_search(engine, server, max_pages=2)
    assert result.capped  # full page with continuation: more may exist
    assert result.stop_reason == "exhausted"  # page 2 had no continuation
    assert result.pages_fetched == 2
    assert result.raw_rows == 11
    assert len(result.observations) == 11  # nothing truncated: 10 <= limit


def test_search_oversized_page_is_truncated_to_the_per_page_limit(
    engine: Engine, session_factory
) -> None:
    """Row-bound review finding: the requested per-page limit is enforced even
    when the provider returns MORE rows than asked for. The oversized page is
    truncated to the limit, reported as a bound violation (`capped`,
    `stop_reason="page_bound"`), and no further page is requested."""
    jobs = [job(i) for i in range(1, 26)]  # 25 rows on page 1 (limit 10)
    server = MockMcpServer([page(jobs, next_cursor="c2"), page([job(99)], next_cursor=None)])
    result, accounting = _run_search(engine, server, max_pages=2)
    assert result.stop_reason == "page_bound"
    assert result.capped
    assert result.raw_rows == 25  # provider-sent raw rows, reported accurately
    assert len(result.observations) == 10  # truncated to the requested per-page limit
    assert [obs.external_id for obs in result.observations] == [str(i) for i in range(1, 11)]
    assert result.pages_fetched == 1  # the action stops at the violation
    assert accounting.tool_calls == 1  # no second page requested
    assert len(server.search_arguments()) == 1


def test_search_total_row_bound_is_enforced_within_a_later_page_keeping_earlier_pages(
    engine: Engine, session_factory
) -> None:
    """The total action row limit is enforced BEFORE accepting a page: with
    max_rows=15 and two full 10-row pages, only 5 rows of the second page are
    accepted; the valid first page is preserved and the violation is reported
    as `capped` + `stop_reason="row_bound"` (raw 10 <= limit 10, so not an
    oversized page)."""
    jobs1 = [job(i) for i in range(1, 11)]
    jobs2 = [job(i) for i in range(11, 21)]
    server = MockMcpServer([page(jobs1, next_cursor="c2"), page(jobs2, next_cursor="c3")])
    result, _ = _run_search(engine, server, max_pages=2, max_rows=15)
    assert result.stop_reason == "row_bound"
    assert result.capped
    assert result.pages_fetched == 2
    assert result.raw_rows == 20  # provider sent 20 raw rows in total
    assert len(result.observations) == 15  # but at most max_rows are accepted
    assert [obs.external_id for obs in result.observations] == [str(i) for i in range(1, 16)]


def test_search_first_page_oversized_past_the_total_bound_is_truncated(
    engine: Engine, session_factory
) -> None:
    """A single oversized first page is also bounded by the TOTAL action limit
    (here max_rows=5 < limit=10): only 5 rows are accepted, reported as
    `row_bound` (the page was within the per-page request only in count, the
    total bound is what binds)."""
    jobs = [job(i) for i in range(1, 11)]  # 10 rows on page 1, limit 10
    server = MockMcpServer([page(jobs, next_cursor="c2")])
    result, _ = _run_search(engine, server, max_pages=1, max_rows=5)
    assert result.stop_reason == "row_bound"
    assert result.capped
    assert result.raw_rows == 10
    assert len(result.observations) == 5
    assert result.pages_fetched == 1


def test_search_oversized_page_truncation_counts_rejected_rows_toward_the_bound(
    engine: Engine, session_factory
) -> None:
    """Rejected rows count toward the row bounds too: an oversized page of 8
    valid + 5 invalid rows (raw 13 > limit 10) accepts only the first 10 raw
    rows (8 observations + 2 rejected); the 3 excess rejected rows are dropped
    and the violation is reported as `page_bound`."""
    good = [job(i) for i in range(1, 9)]
    bad = [{"title": f"no id {i}"} for i in range(1, 6)]  # missing id -> rejected
    server = MockMcpServer([page(good + bad, next_cursor="c2")])
    result, _ = _run_search(engine, server, max_pages=1)
    assert result.stop_reason == "page_bound"
    assert result.capped
    assert result.raw_rows == 13
    assert len(result.observations) == 8
    assert len(result.rejected) == 2  # only the first 10 raw rows were accepted
    assert result.pages_fetched == 1


def test_search_stops_at_row_bound(engine: Engine, session_factory) -> None:
    jobs1 = [job(i) for i in range(1, 11)]
    jobs2 = [job(i) for i in range(11, 21)]  # 20 rows total = max_rows bound
    server = MockMcpServer([page(jobs1, next_cursor="c2"), page(jobs2, next_cursor="c3")])
    result, _ = _run_search(engine, server, max_pages=2)
    assert result.stop_reason == "row_bound"
    assert result.capped
    assert result.raw_rows == 20
    assert len(result.observations) == 20


def test_search_page_limit_stops_after_max_pages(engine: Engine, session_factory) -> None:
    server = MockMcpServer([page([job(1)], next_cursor="c2"), page([job(2)], next_cursor="c3")])
    result, _ = _run_search(engine, server, max_pages=2)
    assert result.stop_reason == "page_limit"
    assert result.capped
    assert result.pages_fetched == 2


def test_later_page_failure_is_reported_and_earlier_pages_kept(
    engine: Engine, session_factory
) -> None:
    clock = DualClock()
    server = MockMcpServer([page([job(1)], next_cursor="c2"), page([job(2)])])

    def hook(record, body):
        args = (record["params"] or {}).get("arguments") or {}
        if record["jsonrpc_method"] == "tools/call" and "cursor" in args:
            return httpx2.Response(
                500,
                json={
                    "jsonrpc": "2.0",
                    "id": record["id"],
                    "error": {"code": -32000, "message": "boom"},
                },
            )
        return None

    server.hooks.append(hook)
    provider, accounting, _ = make_provider(engine, clock, server)
    try:
        result = provider.search({"query": "x"}, max_pages=2, page_rows=10, max_rows=20)
        assert result.stop_reason == "page_failed"
        assert result.page_failures == ("mcp_error",)  # sanitized kinds only
        assert result.pages_fetched == 1  # the failed page is not "fetched"
        assert accounting.tool_calls == 2  # but the call was made (and charged)
        assert len(result.observations) == 1  # first page kept
        assert all("boom" not in f for f in result.page_failures)
    finally:
        provider.close()


def test_malformed_second_page_keeps_first_page_as_partial_and_stops(
    engine: Engine, session_factory
) -> None:
    """Post-merge review: parsing happens INSIDE the tool-call exception
    boundary, so a malformed LATER result no longer escapes the partial-result
    handling — the valid first page is kept with a sanitized failure kind and
    no further pages are requested."""
    server = MockMcpServer(
        [page([job(1)], next_cursor="c2"), {"jobs": "not-a-list", "next_cursor": "c3"}]
    )
    result, accounting = _run_search(engine, server, max_pages=2)
    assert result.stop_reason == "page_failed"
    assert result.page_failures == ("invalid_response",)  # sanitized kind only
    assert result.pages_fetched == 1
    assert len(result.observations) == 1  # first page preserved
    assert result.observations[0].external_id == "1"
    assert accounting.tool_calls == 2
    assert len(server.search_arguments()) == 2  # never requests a third page


def test_malformed_first_page_fails_the_whole_action(engine: Engine, session_factory) -> None:
    server = MockMcpServer([{"unexpected": True}])
    with pytest.raises(InvalidResponseError):
        _run_search(engine, server, max_pages=2)
    assert len(server.search_arguments()) == 1  # no retry / second page


# ---------------------------------------------------------------------------
# Absolute action deadline and decoded-bytes cap (review fixes)
# ---------------------------------------------------------------------------


def test_stalled_chunk_read_is_cancelled_at_the_absolute_deadline() -> None:
    """A response whose body stalls mid-read must be CANCELLED at the
    remaining action budget, not noticed only after the next chunk arrives."""
    import asyncio

    clock = DualClock()
    accounting = McpTransportAccounting()

    class HangingStream(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"partial":'
            await asyncio.sleep(60)  # the rest of the body never arrives
            yield b"}"  # pragma: no cover

        async def aclose(self) -> None:
            return None

    class Inner(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(
                200,
                stream=HangingStream(),
                headers={"content-type": "application/json"},
                request=request,
            )

    transport = AccountingMcpTransport(
        Inner(),
        endpoint_url=ENDPOINT,
        accounting=accounting,
        charge=lambda: None,
        pacing_wait=lambda: 0.0,
        sleep=clock.sleep,
        remaining_budget=lambda: 0.05,  # real seconds: wait_for uses loop time
        now=clock.now,
    )

    async def drive() -> None:
        resp = await transport.handle_async_request(httpx2.Request("POST", ENDPOINT))
        with pytest.raises(RunBudgetExceededError):
            await resp.aread()

    asyncio.new_event_loop().run_until_complete(drive())
    assert "timeout" in accounting.transport_errors
    assert accounting.payload_bytes == len(b'{"partial":')


def test_stalled_header_wait_is_cancelled_by_the_remaining_budget() -> None:
    """The wait for response HEADERS is wrapped in the remaining action budget
    (not just the fixed client timeout set at action start), so a later request
    after initialization/pacing cannot hold the writer lock past the deadline."""
    import asyncio

    clock = DualClock()
    accounting = McpTransportAccounting()
    charged: list[int] = []

    class Inner(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            await asyncio.sleep(60)  # headers never arrive in the test
            raise AssertionError("unreachable")  # pragma: no cover

    transport = AccountingMcpTransport(
        Inner(),
        endpoint_url=ENDPOINT,
        accounting=accounting,
        charge=lambda: charged.append(1),
        pacing_wait=lambda: 0.0,
        sleep=clock.sleep,
        remaining_budget=lambda: 0.05,
        now=clock.now,
    )

    async def drive() -> None:
        with pytest.raises(RunBudgetExceededError):
            await transport.handle_async_request(httpx2.Request("POST", ENDPOINT))

    asyncio.new_event_loop().run_until_complete(drive())
    assert charged == [1]  # charged immediately before transmission
    assert accounting.accounted_attempts == 1
    assert "timeout" in accounting.transport_errors


def test_compressed_responses_are_refused_and_identity_is_requested() -> None:
    """The aggregate cap is defined on DECODED bytes: the transport requests
    `Accept-Encoding: identity` and refuses any compressed response, so a gzip
    body cannot expand far past the cap after the HTTP client's decoder runs."""
    import asyncio

    clock = DualClock()
    accounting = McpTransportAccounting()
    seen_headers: list[str] = []

    class Inner(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            from tests.m04f_helpers import ChunkStream

            seen_headers.append(request.headers.get("accept-encoding", ""))
            return httpx2.Response(
                200,
                stream=ChunkStream([b"\x1f\x8b compressed-body"]),
                headers={"content-encoding": "gzip", "content-type": "application/json"},
                request=request,
            )

    transport = AccountingMcpTransport(
        Inner(),
        endpoint_url=ENDPOINT,
        accounting=accounting,
        charge=lambda: None,
        pacing_wait=lambda: 0.0,
        sleep=clock.sleep,
        remaining_budget=None,
        now=clock.now,
    )

    async def drive() -> None:
        with pytest.raises(InvalidResponseError):
            await transport.handle_async_request(httpx2.Request("POST", ENDPOINT))

    asyncio.new_event_loop().run_until_complete(drive())
    assert seen_headers == ["identity"]
    assert "invalid_response" in accounting.transport_errors
    assert accounting.accounted_attempts == 1  # the attempt was real and stays charged


def test_search_action_refuses_before_dispatch_when_the_deadline_is_gone(
    engine: Engine, session_factory
) -> None:
    clock = DualClock()
    server = MockMcpServer([page([job(1)])])
    provider, accounting, _ = make_provider(engine, clock, server, remaining_budget=lambda: -1.0)
    try:
        with pytest.raises(RunBudgetExceededError):
            provider.search({"query": "x"}, max_pages=1, page_rows=10, max_rows=20)
        assert server.requests == []  # refused before any dispatch
        assert accounting.accounted_attempts == 0
        assert "timeout" in accounting.transport_errors
    finally:
        provider.close()


def test_search_action_cancels_a_stalled_read_at_the_absolute_deadline(
    engine: Engine, session_factory
) -> None:
    """The COMPLETE action (setup, requests, reads, cleanup) runs under one
    absolute cancellation deadline: a stalled search response is cancelled at
    the budget instead of hanging the caller's writer lock."""
    import asyncio

    clock = DualClock()
    server = MockMcpServer([page([job(1)])])

    class HangingStream(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"jsonrpc": "2.0", "id": 1, "res'
            await asyncio.sleep(60)  # the rest of the response never arrives
            yield b'"}'  # pragma: no cover

        async def aclose(self) -> None:
            return None

    def hook(record, body):
        if record["jsonrpc_method"] == "tools/call":
            return httpx2.Response(
                200,
                stream=HangingStream(),
                headers={"content-type": "application/json"},
            )
        return None

    server.hooks.append(hook)
    provider, accounting, _ = make_provider(engine, clock, server, remaining_budget=lambda: 0.1)
    try:
        with pytest.raises(RunBudgetExceededError):
            provider.search({"query": "x"}, max_pages=1, page_rows=10, max_rows=20)
        # init + initialized + the stalled search POST + the SDK's
        # notifications/cancelled POST on cancellation — every physical
        # attempt charged before sending
        assert [r["jsonrpc_method"] for r in server.requests] == [
            "initialize",
            "notifications/initialized",
            "tools/call",
            "notifications/cancelled",
        ]
        assert accounting.accounted_attempts == len(server.requests)
        assert "timeout" in accounting.transport_errors
    finally:
        provider.close()


# ---------------------------------------------------------------------------
# Entry point: McpLiveBoundary.record_throttle must never replace a LONGER
# recovery-marker embargo with a shorter database or marker expiry.
# ---------------------------------------------------------------------------


def _boundary_with_marker_dir(engine: Engine, clock: DualClock, marker_dir) -> McpLiveBoundary:
    return McpLiveBoundary(
        ledger=RequestLedger(engine, now=clock.now),
        embargo=EmbargoStore(engine, now=clock.now, marker_dir=marker_dir),
        source_key="careersdenmark",
        host="careersdenmark.example",
        endpoint_url=ENDPOINT,
        groups=(),
        min_interval_seconds=0.0,
        window_cap=0,
        window_seconds=60.0,
        now=clock.now,
        sleep=clock.sleep,
    )


def test_record_throttle_preserves_a_longer_marker_when_the_db_write_lands(
    engine: Engine, session_factory, tmp_path
) -> None:
    """DB direction via the probe-mcp entry point: a longer recovery marker
    (+600 s) on disk survives a newly observed SHORTER Retry-After (60 s)
    recorded while the database works — the durable row keeps +600 s."""
    clock = DualClock()
    boundary = _boundary_with_marker_dir(engine, clock, tmp_path)
    scope = boundary.scope_key
    long_expiry = clock.now() + timedelta(seconds=600)
    writer = EmbargoStore(engine=None, now=clock.now, marker_dir=tmp_path)  # type: ignore[arg-type]
    writer.write_recovery_marker(scope, long_expiry)
    assert boundary.record_throttle(60.0) == "durable"
    reader = EmbargoStore(engine, now=clock.now, marker_dir=tmp_path)
    assert reader.active_expiry(scope) == long_expiry  # not shrunk to now+60
    assert reader.load_recovery_markers() == {}  # marker flushed (row >= marker)


def test_record_throttle_preserves_a_longer_marker_on_the_marker_path(
    engine: Engine, session_factory, monkeypatch, tmp_path
) -> None:
    """Marker direction via the probe-mcp entry point: with the database down,
    the marker is rewritten with the LONGER of (existing marker +600 s, new
    +60 s) — never shortened by the newer, shorter write."""
    from sqlalchemy.exc import SQLAlchemyError

    clock = DualClock()
    boundary = _boundary_with_marker_dir(engine, clock, tmp_path)
    scope = boundary.scope_key
    long_expiry = clock.now() + timedelta(seconds=600)
    writer = EmbargoStore(engine=None, now=clock.now, marker_dir=tmp_path)  # type: ignore[arg-type]
    writer.write_recovery_marker(scope, long_expiry)

    def broken_record(self, scope_key, expires_at):
        raise SQLAlchemyError("db down")

    monkeypatch.setattr(EmbargoStore, "record", broken_record)
    assert boundary.record_throttle(60.0) == "recovery_marker"
    reader = EmbargoStore(engine, now=clock.now, marker_dir=tmp_path)
    assert reader.load_recovery_markers() == {scope: long_expiry}
    assert reader.active_expiry(scope) == long_expiry
