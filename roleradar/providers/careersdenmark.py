"""Careers Denmark MCP adapter — lookup-only, ships DISABLED.

`https://careersdenmark.dk/api/mcp` is a keyless Streamable-HTTP MCP endpoint
with read-only tools (`search_jobs`, `get_job`, `list_filters`,
`list_partner_jobs`). Per ADR 0001 the synchronous `Provider` contract is
preserved via an adapter-owned bridge: the provider owns one run-scoped MCP
client session on a private event loop; each `fetch_page` runs one
`search_jobs` call on that loop. The runner releases the session through the
provider's `close()` hook at the end of the run. No LLM takes part anywhere:
the session is a scripted JSON-RPC protocol exchange.

State stays `lookup-only` (register): persistent/scheduled ingestion is
enabled only after written permission for unattended acquisition and
retention is recorded in docs/SOURCES.md. The `probe_mcp` function performs
the scripted no-model proof through the SAME client path as the live search;
the CLI wires it through the shared request boundary (writer lock, ledger
pacing, durable embargo, per-attempt accounting) and it prints aggregate
counts only — never job IDs, titles, cursors or bodies.

Result mapping: `structuredContent.jobs[]` + `next_cursor`; identity is the
numeric job `id`; `original_url` is the canonical employer LISTING link (kept
unchanged as `listing_url`; it is not automatically an apply URL, so
`apply_url` stays absent without separate supported application-link
evidence); `posted_at` is date-only (day precision). The
`excerpt` body is never mapped or persisted (adverts are not redistributable),
and neither are contact fields or raw payloads.

M04F live-search path (ADR 0007 C, docs/milestones/04f brief): one user action
initializes the SDK session ONCE and calls `search_jobs` directly (no tool
discovery, details, filter refresh, prefetch or retry). The physical HTTP
traffic is bounded at the transport by `AccountingMcpTransport`: only POSTs to
the exact configured endpoint are transmitted, every transmitted attempt is
charged to the shared request ledger immediately before sending, redirects are
never followed, the SDK's background GET stream / DELETE session termination
are refused before transmission (zero cost), and the action is capped at
`LIVE_MAX_HTTP_ATTEMPTS` physical attempts and `LIVE_MAX_PAYLOAD_BYTES`
aggregate DECODED bytes (compression is refused: `Accept-Encoding: identity`
and any compressed response rejected) under an ABSOLUTE action deadline that
cancels the complete action — every request, every response-chunk read and
the cleanup — rather than only being checked between operations. `search()`
follows a valid
opaque `next_cursor` only within the one action, with the same arguments, and
stops at exhaustion, an empty page, a malformed/repeated cursor, a repeated
page or a row bound; a later page that fails (call or parsing) keeps the
previously accepted pages as a partial result with a sanitized failure kind
and never requests further pages; rows are deduplicated in memory by provider
namespace + ID. The requested per-page limit (`limit`) and the total action
row bound (`max_rows`) are enforced BEFORE a page is accepted, so an
oversized provider response is truncated to the remaining budget (earlier
pages preserved) and reported with `capped=True` and `stop_reason`
`"page_bound"` (one page over the per-page limit) or `"row_bound"` (the
total action bound) — never silently accepted in full.
"""

from __future__ import annotations

import asyncio
import logging
import time
import typing
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx
import httpx2
from sqlalchemy.exc import SQLAlchemyError

from roleradar.config import SourceConfig
from roleradar.domain import (
    FetchError,
    InvalidResponseError,
    ObservationPage,
    RejectedRow,
    RunBudgetExceededError,
    SearchScope,
    SourceObservation,
    ThrottledError,
)
from roleradar.ingestion.embargo import parse_retry_after
from roleradar.providers.parsing import parse_instant, require_str

# The one server-approved endpoint for the live search source (M04F): config
# validation pins an allowlisted search source's base_url to exactly this.
CAREERSDENMARK_MCP_URL = "https://careersdenmark.dk/api/mcp"

MAX_TOOL_LIMIT = 25  # provider cap per search_jobs call

# M04F live (mode-C) bounds for ONE user-initiated action: at most two logical
# pages of at most 10 rows (20 rows per action) and at most four physical HTTP
# attempts (initialize + initialized notification + up to two search POSTs),
# with a 3 MiB aggregate decoded-response cap under the action deadline.
LIVE_PAGE_ROWS = 10
LIVE_MAX_PAGES = 2
LIVE_MAX_ROWS = 20
LIVE_MAX_HTTP_ATTEMPTS = 4
LIVE_MAX_PAYLOAD_BYTES = 3 * 1024 * 1024
# Upper bound for releasing the SDK session/streams at action close, so
# teardown cannot mask the outcome or run unbounded under the action deadline.
_CLEANUP_TIMEOUT_SECONDS = 2.0

# A documented upstream `region` that covers a selected dashboard area can
# narrow retrieval (M04F brief); Hovedstaden covers the Copenhagen area.
AREA_REGION = {"copenhagen": "Hovedstaden"}

# search_jobs argument names RoleRadar forwards from scope params.
_SEARCH_ARGS = (
    "query",
    "include_equivalents",
    "region",
    "municipality",
    "city",
    "industry",
    "company",
    "posted_within_days",
)


class McpSessionLike(Protocol):
    """The subset of the MCP ClientSession this adapter uses (fakeable)."""

    async def initialize(self) -> Any: ...

    async def list_tools(self) -> Any: ...

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any: ...

    async def send_request(self, request: Any, result_type: Any) -> Any: ...


SessionFactory = Callable[..., AbstractAsyncContextManager[McpSessionLike]]


async def call_search_tool(session: McpSessionLike, arguments: dict[str, Any]) -> Any:
    """One `search_jobs` call WITHOUT tool discovery.

    The pinned SDK's `call_tool` validates results against the tool list and
    would issue a `tools/list` POST on first use; the live dashboard path
    allows only the expected initialization and search POSTs, so the call
    goes through the lower-level `send_request("tools/call", ...)` (public
    SDK API). Sessions without `send_request` (fakes) fall back to
    `call_tool`."""
    send_request = getattr(session, "send_request", None)
    if callable(send_request):
        from mcp import types

        request = types.CallToolRequest(
            method="tools/call",
            params=types.CallToolRequestParams(name="search_jobs", arguments=arguments),
        )
        return await send_request(request, types.CallToolResult)
    return await session.call_tool("search_jobs", arguments)


def default_mcp_session(
    url: str,
    *,
    http_client: httpx2.AsyncClient | None = None,
    terminate_on_close: bool = False,
) -> AbstractAsyncContextManager[McpSessionLike]:
    """One Streamable-HTTP MCP client session (official `mcp` SDK).

    `terminate_on_close` stays False in the RoleRadar paths: the pilot allows
    only the expected initialization and search POSTs — the SDK's default
    DELETE session-termination on close is background traffic and is refused
    at the transport boundary anyway."""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    @asynccontextmanager
    async def cm() -> Any:
        async with (
            streamable_http_client(
                url, http_client=http_client, terminate_on_close=terminate_on_close
            ) as (read_stream, write_stream),
            ClientSession(read_stream, write_stream) as session,
        ):
            yield session

    return cm()


# ---------------------------------------------------------------------------
# M04F live transport boundary
# ---------------------------------------------------------------------------


class BlockedSideRequest(Exception):
    """A physical request the live pilot refuses BEFORE transmission and
    before any charge (SDK GET stream, DELETE termination, extra POSTs past
    the attempt cap, or a non-endpoint URL). Costs zero."""


class McpThrottled(Exception):
    """The endpoint answered HTTP 429 with a valid Retry-After."""

    def __init__(self, retry_after: float | None) -> None:
        super().__init__("HTTP 429 from the MCP endpoint")
        self.retry_after = retry_after


class McpTransportAccounting:
    """Per-action accounting state shared by the transport wrapper and the
    provider. Implements the public `ProviderAccounting` contract: an ACCOUNTED
    attempt is one charged to the shared request ledger immediately BEFORE the
    physical request was transmitted (it can still fail before transmission;
    failures before the charge cost zero). `http_requests` counts requests
    actually observed at the transport; `tool_calls` counts logical
    `search_jobs` invocations; the three are reported separately."""

    def __init__(self) -> None:
        self.accounted_attempts = 0
        self.http_requests = 0
        self.tool_calls = 0
        self.blocked_side_requests = 0
        self._last_recorded = False
        self.throttle_retry_after: float | None = None
        self.payload_bytes = 0
        # Sanitized transport-boundary outcomes the SDK's task machinery
        # otherwise swallows into a cancellation: "throttled" (429),
        # "invalid_response" (redirect refused / payload cap), "timeout",
        # "accounting_unavailable" (charge failed before transmission).
        self.transport_errors: list[str] = []

    def mark_recorded(self) -> None:
        """Called by the transport immediately after a successful charge."""
        self._last_recorded = True

    # ProviderAccounting protocol -------------------------------------
    def attempts_recorded(self) -> int:
        return self.accounted_attempts

    def last_attempt_recorded(self) -> bool:
        return self._last_recorded


class _CappedAsyncStream(httpx2.AsyncByteStream):
    """Response stream wrapper enforcing the aggregate decoded-size cap and
    the ABSOLUTE action deadline while the response is being consumed: each
    outstanding chunk read is wrapped in the remaining action budget, so a
    stalled read (no chunk arriving) is cancelled at the deadline instead of
    being noticed only after the next chunk. With compression refused at the
    transport (Accept-Encoding: identity), the counted bytes ARE the decoded
    bytes the SDK parses."""

    def __init__(
        self,
        inner: httpx2.AsyncByteStream,
        accounting: McpTransportAccounting,
        remaining_budget: Callable[[], float] | None,
        *,
        max_payload_bytes: int,
    ) -> None:
        self._inner = inner
        self._accounting = accounting
        self._remaining = remaining_budget
        self._max = max_payload_bytes

    async def __aiter__(self) -> Any:
        iterator = self._inner.__aiter__()
        while True:
            remaining = self._remaining() if self._remaining is not None else None
            if remaining is not None and remaining <= 0:
                self._accounting.transport_errors.append("timeout")
                raise RunBudgetExceededError("action deadline exceeded while reading the response")
            try:
                chunk = await asyncio.wait_for(anext(iterator), timeout=remaining)
            except StopAsyncIteration:
                return
            except TimeoutError:
                self._accounting.transport_errors.append("timeout")
                raise RunBudgetExceededError(
                    "action deadline exceeded while awaiting a response chunk"
                ) from None
            self._accounting.payload_bytes += len(chunk)
            if self._accounting.payload_bytes > self._max:
                self._accounting.transport_errors.append("invalid_response")
                raise InvalidResponseError("aggregate decoded response exceeds the cap")
            yield chunk

    async def aclose(self) -> None:
        await self._inner.aclose()


class AccountingMcpTransport(httpx2.AsyncBaseTransport):
    """Transport wrapper bounding the pinned SDK's physical HTTP traffic for
    one live action (M04F request boundary 2).

    - Only POSTs to the EXACT configured endpoint URL are transmitted; the
      SDK's background GET stream, DELETE session termination, reconnects and
      any other side request are refused before transmission and before any
      charge (blocked, zero cost).
    - Redirects are never followed: a 3xx response is turned into an error
      after transmission (the attempt was real and stays charged).
    - Every transmitted attempt is CHARGED (ledger record) immediately before
      sending; a charge failure raises before transmission (closed gate).
    - The per-action attempt cap and the aggregate DECODED-payload cap and the
      ABSOLUTE wall-clock action deadline are enforced around each request
      (including the wait for response headers) and around every chunk read,
      so a stalled or slow-drip response cannot hold the shared writer lock
      past the deadline. Compression is refused (Accept-Encoding: identity and
      any compressed response rejected), so the payload cap counts decoded
      bytes — the bytes the SDK actually parses.
    """

    def __init__(
        self,
        inner: httpx2.AsyncBaseTransport,
        *,
        endpoint_url: str,
        accounting: McpTransportAccounting,
        charge: Callable[[], None],
        pacing_wait: Callable[[], float],
        sleep: Callable[[float], None],
        remaining_budget: Callable[[], float] | None,
        now: Callable[[], datetime],
        max_attempts: int = LIVE_MAX_HTTP_ATTEMPTS,
        max_payload_bytes: int = LIVE_MAX_PAYLOAD_BYTES,
    ) -> None:
        self._inner = inner
        self._endpoint = endpoint_url
        self._accounting = accounting
        self._charge = charge
        self._pacing_wait = pacing_wait
        self._sleep = sleep
        self._remaining = remaining_budget
        self._now = now
        self._max_attempts = max_attempts
        self._max_payload = max_payload_bytes

    def _is_exact_endpoint(self, url: httpx2.URL) -> bool:
        try:
            parts = urlsplit(str(url))
            endpoint = urlsplit(self._endpoint)
        except ValueError:
            return False
        return (
            parts.scheme == endpoint.scheme == "https"
            and (parts.hostname or "").lower() == (endpoint.hostname or "").lower()
            and parts.port == endpoint.port
            and parts.path == endpoint.path
        )

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        if request.method != "POST" or not self._is_exact_endpoint(request.url):
            # Blocked SDK side request (GET stream, DELETE, off-endpoint):
            # refused BEFORE transmission and BEFORE any charge — zero cost.
            self._accounting.blocked_side_requests += 1
            raise BlockedSideRequest("only POST to the pinned MCP endpoint is transmitted")
        if self._accounting.http_requests >= self._max_attempts:
            self._accounting.blocked_side_requests += 1
            raise BlockedSideRequest("per-action HTTP attempt cap reached")
        if self._remaining is not None and self._remaining() <= 0:
            # Deadline already exhausted: refusal before charge, zero dispatch.
            raise RunBudgetExceededError("action deadline exhausted before the attempt")
        wait = self._pacing_wait()
        if self._remaining is not None:
            wait = min(wait, max(0.0, self._remaining()))
        if wait > 0:
            self._sleep(wait)
        if self._remaining is not None and self._remaining() <= 0:
            raise RunBudgetExceededError("action deadline exhausted during request pacing")
        # Ask for an UNCOMPRESSED body so the aggregate cap below counts the
        # DECODED bytes the SDK parses (a gzip body could expand far past the
        # cap after the HTTP client's content decoder runs).
        request.headers["Accept-Encoding"] = "identity"
        # Charge immediately BEFORE the physical outbound attempt. A charge
        # failure (ledger down) raises before anything is transmitted: closed
        # gate, zero dispatch — recorded so the SDK's cancellation cannot
        # swallow it.
        try:
            self._charge()
        except SQLAlchemyError:
            self._accounting.transport_errors.append("accounting_unavailable")
            raise
        self._accounting.accounted_attempts += 1
        self._accounting.mark_recorded()
        self._accounting.http_requests += 1
        # The wait for response headers is bounded by the REMAINING action
        # budget (not just the fixed client timeout set at action start), so a
        # later request after initialization/pacing cannot run past the
        # promised absolute deadline.
        remaining = self._remaining() if self._remaining is not None else None
        try:
            response = await asyncio.wait_for(
                self._inner.handle_async_request(request),
                timeout=remaining if remaining is not None else None,
            )
        except TimeoutError:
            self._accounting.transport_errors.append("timeout")
            raise RunBudgetExceededError(
                "action deadline exceeded while awaiting the response headers"
            ) from None
        if 300 <= response.status_code < 400:
            # Never follow a redirect: the attempt was transmitted (charged),
            # but the redirect itself fails the request.
            self._accounting.transport_errors.append("invalid_response")
            raise InvalidResponseError("redirects are not followed")
        if response.status_code == 429:
            retry_after = parse_retry_after(response.headers.get("retry-after"), now=self._now)
            self._accounting.throttle_retry_after = retry_after
            self._accounting.transport_errors.append("throttled")
            raise McpThrottled(retry_after)
        encoding = (response.headers.get("content-encoding") or "identity").strip().lower()
        if encoding not in ("", "identity"):
            # Refuse compressed responses: the advertised cap is defined on
            # DECODED bytes, which the wrapper below can only count when the
            # body arrives uncompressed.
            self._accounting.transport_errors.append("invalid_response")
            raise InvalidResponseError(
                "compressed responses are refused (cap counts decoded bytes)"
            )
        # Enforce the aggregate decoded cap + absolute deadline while reading
        # (each outstanding chunk read is wrapped in the remaining budget).
        response.stream = _CappedAsyncStream(
            typing.cast(httpx2.AsyncByteStream, response.stream),
            self._accounting,
            self._remaining,
            max_payload_bytes=self._max_payload,
        )
        return response


# ---------------------------------------------------------------------------
# Multi-page live search result (in-memory only)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class McpSearchResult:
    """One bounded multi-page `search_jobs` action, normalized in memory.

    Counts and sanitized stop reasons only — page identities, cursors and IDs
    stay in the caller's memory and are never persisted or logged.
    `stop_reason` is one of "exhausted", "empty_page", "malformed_cursor",
    "repeated_cursor", "repeated_page", "page_failed", "page_limit",
    "page_bound" (a single page exceeded the requested per-page limit) or
    "row_bound" (the total action row limit). `raw_rows` counts the raw rows
    the provider SENT (before any bound truncation); `observations` +
    `rejected` hold at most `max_rows` accepted rows, at most `limit` per
    page."""

    pages_fetched: int
    tool_calls: int
    observations: tuple[SourceObservation, ...] = field(default_factory=tuple)
    rejected: tuple[RejectedRow, ...] = field(default_factory=tuple)
    raw_rows: int = 0
    duplicate_count: int = 0
    stop_reason: str = "exhausted"
    capped: bool = False
    page_failures: tuple[str, ...] = field(default_factory=tuple)


class CareersdenmarkProvider:
    def __init__(
        self,
        config: SourceConfig,
        *,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        session_factory: SessionFactory | None = None,
        http_client: httpx2.AsyncClient | None = None,
        accounting: McpTransportAccounting | None = None,
        owns_http_client: bool = True,
        remaining_budget: Callable[[], float] | None = None,
    ) -> None:
        self.source_key = config.source_key
        self._url = config.base_url
        self._session_factory = session_factory or default_mcp_session
        self._http_client = http_client
        self._owns_http_client = owns_http_client and http_client is not None
        self._accounting = accounting or McpTransportAccounting()
        # Remaining wall-clock budget of the whole action (monotonic seconds);
        # used to wrap the complete action — reads included — in an absolute
        # cancellation deadline.
        self._remaining_budget = remaining_budget
        # Keep SDK logs free of queries, cursors, results and session IDs:
        # the `mcp` logger would otherwise DEBUG-log every JSON-RPC message.
        logging.getLogger("mcp").setLevel(logging.CRITICAL)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stack: Any = None
        self._session: McpSessionLike | None = None

    @property
    def accounting(self) -> McpTransportAccounting:
        """Public accounting contract (M04F): per-action accounted attempts /
        observed HTTP requests. Never assumes a charge — an adapter without
        accounting returns zero here."""
        return self._accounting

    def _ensure_open(self) -> McpSessionLike:
        if self._session is not None:
            return self._session
        assert self._loop is None
        self._loop = asyncio.new_event_loop()

        async def open() -> tuple[Any, McpSessionLike]:
            from contextlib import AsyncExitStack

            stack = AsyncExitStack()
            session = await stack.enter_async_context(
                self._session_factory(self._url, http_client=self._http_client)
            )
            await session.initialize()
            return stack, session

        self._stack, self._session = self._loop.run_until_complete(open())
        return self._session

    def close(self) -> None:
        """Runner hook: release the run/action-scoped MCP session, its http
        client (when owned) and its loop — on success, timeout or cancel."""
        if self._loop is not None and self._stack is not None:
            self._loop.run_until_complete(self._stack.aclose())
        if self._loop is not None and self._owns_http_client and self._http_client is not None:
            self._loop.run_until_complete(self._http_client.aclose())
        if self._loop is not None:
            self._loop.close()
        self._loop = None
        self._stack = None
        self._session = None

    # ------------------------------------------------------------------
    # Argument mapping (shared by the single-page and live multi-page paths)
    # ------------------------------------------------------------------

    def _build_arguments(
        self, params: dict[str, str], position: str | None, limit: int
    ) -> dict[str, Any]:
        arguments: dict[str, Any] = {}
        for key in _SEARCH_ARGS:
            if key in params:
                arguments[key] = params[key]
        arguments["limit"] = max(1, min(int(limit), MAX_TOOL_LIMIT))
        if position:
            arguments["cursor"] = position
        return arguments

    def _call_search(self, arguments: dict[str, Any]) -> Any:
        """One `search_jobs` tool call on the action-scoped session, mapped onto
        the fetch-error taxonomy. Charges happen at the transport boundary."""
        session = self._ensure_open()
        assert self._loop is not None
        self._accounting.tool_calls += 1
        try:
            return self._loop.run_until_complete(call_search_tool(session, arguments))
        except BaseException as exc:
            cause = self._unwrap(exc)
            if isinstance(cause, McpThrottled):
                raise ThrottledError(
                    "HTTP 429 from provider", retry_after=cause.retry_after
                ) from cause
            if isinstance(cause, (FetchError, SQLAlchemyError, BlockedSideRequest)):
                # SQLAlchemyError = the ledger charge failed before
                # transmission: closed gate, surfaces as accounting_unavailable.
                raise cause from None
            if "throttled" in self._accounting.transport_errors:
                raise ThrottledError(
                    "HTTP 429 from provider",
                    retry_after=self._accounting.throttle_retry_after,
                ) from cause
            if "accounting_unavailable" in self._accounting.transport_errors:
                raise SQLAlchemyError("ledger charge failed before transmission") from cause
            if "invalid_response" in self._accounting.transport_errors:
                raise InvalidResponseError("transport boundary refused the response") from cause
            if "timeout" in self._accounting.transport_errors:
                raise RunBudgetExceededError("action deadline exceeded") from cause
            raise FetchError(
                f"mcp call failed: {type(cause).__name__}", kind="mcp_error"
            ) from cause

    def fetch_page(
        self,
        client: httpx.Client,
        scope: SearchScope,
        position: str | None,
        page_size: int,
    ) -> ObservationPage:
        # The MCP protocol session owns its transport; the shared httpx client
        # is unused here (adapter-owned bridge, ADR 0001).
        arguments = self._build_arguments(
            scope.params, position, int(scope.params.get("limit", str(page_size)))
        )
        result = self._call_search(arguments)
        return self._parse_result(result)

    # ------------------------------------------------------------------
    # M04F live multi-page search: initialize once per action, follow a valid
    # opaque next_cursor only within this action with the same arguments.
    # The whole action (open session, all pages, close) runs inside ONE
    # run_until_complete: anyio cancel scopes are task-bound, so the SDK
    # session must not span separate run_until_complete calls on one loop.
    # ------------------------------------------------------------------

    def search(
        self,
        params: dict[str, str],
        *,
        max_pages: int = LIVE_MAX_PAGES,
        page_rows: int = LIVE_PAGE_ROWS,
        max_rows: int = LIVE_MAX_ROWS,
    ) -> McpSearchResult:
        limit = max(1, min(int(page_rows), MAX_TOOL_LIMIT))
        max_pages = max(1, min(int(max_pages), LIVE_MAX_PAGES))
        max_rows = max(1, min(int(max_rows), LIVE_MAX_ROWS))
        if self._loop is not None:
            # Session already open on this provider's loop (fetch_page path).
            return self._search_paged(params, limit, max_pages, max_rows)
        loop = asyncio.new_event_loop()
        try:
            coro = self._search_action(params, limit, max_pages, max_rows)
            # ABSOLUTE cancellation deadline around the COMPLETE action —
            # session setup, every request/read and cleanup — so a stalled
            # response cannot hold the caller's writer lock past the promised
            # action cap. The transport already bounds each individual
            # request/read by the remaining budget; this is the backstop.
            budget = self._remaining_budget() if self._remaining_budget is not None else None
            if budget is not None:
                if budget <= 0:
                    self._accounting.transport_errors.append("timeout")
                    raise RunBudgetExceededError("action deadline exhausted before the action")
                try:
                    return loop.run_until_complete(asyncio.wait_for(coro, timeout=budget))
                except TimeoutError:
                    self._accounting.transport_errors.append("timeout")
                    raise RunBudgetExceededError(
                        "absolute action deadline exceeded (action, reads and cleanup)"
                    ) from None
            return loop.run_until_complete(coro)
        finally:
            loop.close()

    async def _search_action(
        self, params: dict[str, str], limit: int, max_pages: int, max_rows: int
    ) -> McpSearchResult:
        from contextlib import AsyncExitStack

        stack = AsyncExitStack()
        try:
            session = await stack.enter_async_context(
                self._session_factory(self._url, http_client=self._http_client)
            )
            await session.initialize()
            return await self._search_paged_async(session, params, limit, max_pages, max_rows)
        except BaseException as exc:
            cause = self._unwrap(exc)
            translated = (
                cause
                if isinstance(cause, (ThrottledError, FetchError, SQLAlchemyError))
                else self._translate_transport_errors(cause)
            )
            raise translated from exc
        finally:
            # A transport-level refusal (blocked side request) can surface
            # inside the SDK task group at close; never let teardown mask the
            # action's real outcome — and bound the teardown itself by the
            # remaining action budget so cleanup cannot run unbounded.
            remaining = self._remaining_budget() if self._remaining_budget is not None else None
            cleanup = (
                _CLEANUP_TIMEOUT_SECONDS
                if remaining is None
                else max(0.0, min(_CLEANUP_TIMEOUT_SECONDS, remaining))
            )
            with suppress(BaseException):
                await asyncio.wait_for(stack.aclose(), timeout=cleanup)

    def _search_paged(
        self, params: dict[str, str], limit: int, max_pages: int, max_rows: int
    ) -> McpSearchResult:
        """Paging loop on an already-open session (single run_until_complete
        per call — used by fake sessions in tests)."""
        session = self._ensure_open()
        assert self._loop is not None

        async def run() -> McpSearchResult:
            return await self._search_paged_async(session, params, limit, max_pages, max_rows)

        return self._loop.run_until_complete(run())

    @staticmethod
    def _is_cancellation(exc: BaseException) -> bool:
        """Whether the exception (or any exception inside its groups) is a
        CancelledError — i.e. the action was cancelled (absolute deadline)."""
        seen: list[BaseException] = [exc]
        while seen:
            current = seen.pop(0)
            if isinstance(current, asyncio.CancelledError):
                return True
            if isinstance(current, BaseExceptionGroup):
                seen.extend(current.exceptions)
        return False

    @staticmethod
    def _unwrap(exc: BaseException) -> BaseException:
        """Unwrap anyio/ExceptionGroup wrappers to the first meaningful cause
        (throttling, fetch errors, SQLAlchemy closed-gate, budget), so the
        live caller sees the sanitized taxonomy, not the group."""
        seen: list[BaseException] = [exc]
        while seen:
            current = seen.pop(0)
            if isinstance(current, BaseExceptionGroup):
                seen.extend(current.exceptions)
                continue
            if isinstance(
                current,
                (ThrottledError, FetchError, SQLAlchemyError, McpThrottled, BlockedSideRequest),
            ):
                return current
        return exc

    def _translate_transport_errors(self, cause: BaseException) -> BaseException:
        """Re-raise the sanitized transport-boundary outcome the SDK's task
        machinery swallowed into a cancellation (recorded on the accounting
        object at the boundary)."""
        errors = self._accounting.transport_errors
        if "throttled" in errors:
            return ThrottledError(
                "HTTP 429 from provider", retry_after=self._accounting.throttle_retry_after
            )
        if "accounting_unavailable" in errors:
            return SQLAlchemyError("ledger charge failed before transmission")
        if "invalid_response" in errors:
            return InvalidResponseError("transport boundary refused the response")
        if "timeout" in errors:
            return RunBudgetExceededError("action deadline exceeded")
        return cause

    async def _search_paged_async(
        self,
        session: McpSessionLike,
        params: dict[str, str],
        limit: int,
        max_pages: int,
        max_rows: int,
    ) -> McpSearchResult:
        observations: list[SourceObservation] = []
        rejected: list[RejectedRow] = []
        seen_ids: set[str] = set()
        seen_cursors: set[str] = set()
        seen_pages: set[frozenset[str]] = set()
        duplicate_count = raw_rows = pages = 0
        page_failures: list[str] = []
        capped = False
        stop_reason = "exhausted"
        position: str | None = None
        while pages < max_pages:
            arguments = self._build_arguments(params, position, limit)
            self._accounting.tool_calls += 1
            try:
                result = await call_search_tool(session, arguments)
            except BaseException as exc:
                cause = self._unwrap(exc)
                if isinstance(cause, ThrottledError):
                    raise  # embargo handling belongs to the caller
                if isinstance(cause, McpThrottled):
                    raise ThrottledError(
                        "HTTP 429 from provider", retry_after=cause.retry_after
                    ) from cause
                if isinstance(cause, (FetchError, SQLAlchemyError, BlockedSideRequest)):
                    raise cause from None
                # The SDK's task machinery can swallow a transport-boundary
                # raise into a cancellation; the accounting state carries the
                # sanitized outcome recorded at the boundary.
                translated = self._translate_transport_errors(cause)
                if translated is not cause:
                    raise translated from cause
                if self._is_cancellation(cause):
                    # Cancelled by the ABSOLUTE action deadline (or another
                    # external cancellation): propagate the cancellation so
                    # the action-level wait_for converts it to the budget
                    # error — never mask it as a page failure.
                    raise cause from None
                failure = FetchError(f"mcp call failed: {type(cause).__name__}", kind="mcp_error")
                if pages == 0:
                    raise failure from cause  # the first page failing fails the action
                # A later page fails: keep the earlier pages and report it.
                page_failures.append(failure.kind[:50])
                stop_reason = "page_failed"
                break
            else:
                # Parsing sits INSIDE the tool-call exception boundary: a
                # malformed later result must not escape the partial-result
                # handling (previously accepted pages are kept).
                try:
                    page = self._parse_result(result)
                except BaseException as exc:
                    cause = self._unwrap(exc)
                    if pages == 0:
                        # The first page failing (call OR parse) fails the action.
                        raise cause from exc
                    kind = (
                        cause.kind[:50]
                        if isinstance(cause, FetchError)
                        else f"parse_error:{type(cause).__name__}"[:50]
                    )
                    page_failures.append(kind)  # sanitized kind only
                    stop_reason = "page_failed"
                    break
            pages += 1
            raw = len(page.observations) + len(page.rejected)
            raw_rows += raw  # provider-sent raw rows, even when truncated below
            if raw == 0:
                stop_reason = "empty_page"
                break
            page_ids = frozenset(obs.external_id for obs in page.observations)
            if page_ids and page_ids in seen_pages:
                stop_reason = "repeated_page"
                break
            if page_ids:
                seen_pages.add(page_ids)
            # Row bounds are enforced BEFORE accepting the page: the requested
            # per-page limit and the total action row limit hold even when the
            # provider returns an oversized response. At most `page_budget`
            # raw rows of this page are accepted (observations first, then
            # rejected rows); earlier valid pages are preserved and the bound
            # violation is reported accurately via `capped` + `stop_reason`
            # ("page_bound" when a single page exceeds the per-page limit,
            # "row_bound" when the total action bound is hit within the page).
            remaining_total = max_rows - (len(observations) + len(rejected))
            page_budget = max(0, min(limit, remaining_total))
            truncated = raw > page_budget
            if truncated:
                page_observations = page.observations[:page_budget]
                page_rejected = page.rejected[: max(0, page_budget - len(page_observations))]
            else:
                page_observations = page.observations
                page_rejected = page.rejected
            for obs in page_observations:
                if obs.external_id in seen_ids:
                    duplicate_count += 1  # dedupe by provider namespace + ID, in memory
                    continue
                seen_ids.add(obs.external_id)
                observations.append(obs)
            rejected.extend(page_rejected)
            if truncated:
                # A bound violation ends the action: never request further pages.
                capped = True
                stop_reason = "page_bound" if raw > limit else "row_bound"
                break
            next_position = page.next_position
            if next_position is None:
                stop_reason = "exhausted"
                break
            if not isinstance(next_position, str) or not next_position.strip():
                stop_reason = "malformed_cursor"
                break
            if next_position in seen_cursors:
                stop_reason = "repeated_cursor"
                break
            if raw >= limit:
                capped = True  # a full page with a continuation: more may exist
            if len(observations) + len(rejected) >= max_rows:
                stop_reason = "row_bound"
                capped = True
                break
            seen_cursors.add(next_position)
            position = next_position
        else:
            stop_reason = "page_limit"
            capped = True
        return McpSearchResult(
            pages_fetched=pages,
            tool_calls=self._accounting.tool_calls,
            observations=tuple(observations),
            rejected=tuple(rejected),
            raw_rows=raw_rows,
            duplicate_count=duplicate_count,
            stop_reason=stop_reason,
            capped=capped,
            page_failures=tuple(page_failures),
        )

    # ------------------------------------------------------------------
    # Result mapping
    # ------------------------------------------------------------------

    def _parse_result(self, result: Any) -> ObservationPage:
        # The SDK models expose snake_case fields (structured_content); accept
        # the camelCase wire name as a fallback for duck-typed results.
        if getattr(result, "is_error", getattr(result, "isError", False)):
            raise InvalidResponseError("search_jobs returned an error result")
        structured = getattr(result, "structured_content", None)
        if structured is None:
            structured = getattr(result, "structuredContent", None)
        if not isinstance(structured, dict) or not isinstance(structured.get("jobs"), list):
            raise InvalidResponseError("search_jobs result lacks structuredContent.jobs")
        jobs: list[Any] = structured["jobs"]
        observations: list[SourceObservation] = []
        rejected: list[RejectedRow] = []
        for index, job in enumerate(jobs):
            observation = self._map_job(job, index)
            if isinstance(observation, SourceObservation):
                observations.append(observation)
            else:
                rejected.append(RejectedRow(index=index, reason=observation))
        next_cursor = structured.get("next_cursor")
        if jobs and next_cursor is not None:
            next_position = require_str(next_cursor)
            if next_position is None:
                # Present-but-malformed cursor: surfaced as the empty-string
                # sentinel so the live search loop can stop on
                # "malformed_cursor" distinctly from exhaustion.
                next_position = ""
        else:
            next_position = None
        return ObservationPage(
            observations=observations, rejected=rejected, next_position=next_position
        )

    def _map_job(self, job: Any, index: int) -> SourceObservation | str:
        if not isinstance(job, dict):
            return "row is not an object"
        raw_id = job.get("id")
        if isinstance(raw_id, bool) or not isinstance(raw_id, (int, str)):
            return "missing id"
        external_id = str(raw_id).strip()
        if not external_id:
            return "missing id"
        title = require_str(job.get("title"))
        if title is None:
            return "missing title"
        original_url = require_str(job.get("original_url"))
        if original_url is not None and not original_url.startswith(("http://", "https://")):
            return "invalid original url"
        published = parse_instant(job.get("posted_at"))
        location = require_str(job.get("location"))
        # Excerpts, contact fields and any raw payload are dropped here at the
        # mapping boundary — never mapped, never persisted.
        return SourceObservation(
            external_id=external_id,
            title=title,
            employer_label=require_str(job.get("company")),
            location_text=location,
            geography_text=location,
            # The row's upstream source attribution is preserved when supplied.
            upstream_source=require_str(job.get("source")),
            # `original_url` is evidence of the ORIGINAL LISTING link and is
            # preserved unchanged as listing_url — it is NOT automatically a
            # direct application URL: apply_url stays absent unless separate
            # supported application-link evidence exists (none is documented
            # for search results).
            listing_url=original_url,
            apply_url=None,
            published_at=published[0] if published else None,
            published_at_precision=published[1] if published else None,
            # No documented search-result fields state work mode, employment
            # type or seniority unless present; missing stays unknown.
            employment_type=require_str(job.get("employment_type")),
        )


def probe_mcp(
    source_config: SourceConfig,
    *,
    max_pages: int = 1,
    http_client: httpx2.AsyncClient | None = None,
    accounting: McpTransportAccounting | None = None,
) -> list[str]:
    """Scripted no-LLM MCP probe through the SAME client path as the live
    search (one session, initialize, `search_jobs` pages — no tool discovery).

    AGGREGATE-ONLY output: protocol facts and counts, never job IDs, titles,
    cursors or bodies. Nothing is persisted by this function; the CLI wires the
    shared request boundary (writer lock, ledger pacing, durable embargo,
    per-attempt accounting via `http_client`/`accounting`)."""
    loop = asyncio.new_event_loop()
    own_client = http_client is None

    async def run() -> list[str]:
        lines: list[str] = []
        client = http_client if http_client is not None else httpx2.AsyncClient()
        try:
            async with default_mcp_session(source_config.base_url, http_client=client) as session:
                init = await session.initialize()
                server = getattr(init, "server_info", None)
                protocol = getattr(init, "protocol_version", None)
                server_name = getattr(server, "name", "?")
                server_version = getattr(server, "version", "")
                lines.append(
                    f"initialize: protocol={protocol} "
                    f"server={server_name} {server_version}".rstrip()
                )
                arguments: dict[str, Any] = {
                    "query": "software",
                    "region": "Hovedstaden",
                    "limit": min(5, MAX_TOOL_LIMIT),
                }
                position: str | None = None
                for page in range(1, max(1, max_pages) + 1):
                    if position:
                        arguments["cursor"] = position
                    if accounting is not None:
                        accounting.tool_calls += 1
                    result = await call_search_tool(session, arguments)
                    structured = getattr(result, "structured_content", None)
                    if structured is None:
                        structured = getattr(result, "structuredContent", None)
                    structured = structured or {}
                    jobs = structured.get("jobs", []) if isinstance(structured, dict) else []
                    has_cursor = (
                        bool(structured.get("next_cursor"))
                        if isinstance(structured, dict)
                        else False
                    )
                    # Aggregate only: counts and cursor presence — no IDs.
                    lines.append(
                        f"search_jobs page {page}: jobs={len(jobs)} "
                        f"next_cursor={'yes' if has_cursor else 'no'}"
                    )
                    position = structured.get("next_cursor") if has_cursor else None
                    if not jobs or not position:
                        break
        finally:
            if own_client:
                await client.aclose()
        return lines

    try:
        return loop.run_until_complete(run())
    finally:
        loop.close()
