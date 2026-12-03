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
the scripted no-model proof (initialize / tools/list / search_jobs) without
persisting anything.

Result mapping: `structuredContent.jobs[]` + `next_cursor`; identity is the
numeric job `id`; `original_url` is the canonical employer posting link (kept
unchanged as listing/apply); `posted_at` is date-only (day precision). The
`excerpt` body is never mapped or persisted (adverts are not redistributable).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any, Protocol

import httpx

from roleradar.config import SourceConfig
from roleradar.domain import (
    FetchError,
    InvalidResponseError,
    ObservationPage,
    RejectedRow,
    SearchScope,
    SourceObservation,
)
from roleradar.providers.parsing import parse_instant, require_str

MAX_TOOL_LIMIT = 25  # provider cap per search_jobs call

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


SessionFactory = Callable[[str], AbstractAsyncContextManager[McpSessionLike]]


def default_mcp_session(url: str) -> AbstractAsyncContextManager[McpSessionLike]:
    """One Streamable-HTTP MCP client session (official `mcp` SDK)."""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    @asynccontextmanager
    async def cm() -> Any:
        async with (
            streamable_http_client(url) as (read_stream, write_stream),
            ClientSession(read_stream, write_stream) as session,
        ):
            yield session

    return cm()


class CareersdenmarkProvider:
    def __init__(
        self,
        config: SourceConfig,
        *,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        session_factory: SessionFactory | None = None,
    ) -> None:
        self.source_key = config.source_key
        self._url = config.base_url
        self._session_factory = session_factory or default_mcp_session
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stack: Any = None
        self._session: McpSessionLike | None = None

    def _ensure_open(self) -> McpSessionLike:
        if self._session is not None:
            return self._session
        assert self._loop is None
        self._loop = asyncio.new_event_loop()

        async def open() -> tuple[Any, McpSessionLike]:
            from contextlib import AsyncExitStack

            stack = AsyncExitStack()
            session = await stack.enter_async_context(self._session_factory(self._url))
            await session.initialize()
            return stack, session

        self._stack, self._session = self._loop.run_until_complete(open())
        return self._session

    def close(self) -> None:
        """Runner hook: release the run-scoped MCP session and its loop."""
        if self._loop is not None and self._stack is not None:
            self._loop.run_until_complete(self._stack.aclose())
        if self._loop is not None:
            self._loop.close()
        self._loop = None
        self._stack = None
        self._session = None

    def fetch_page(
        self,
        client: httpx.Client,
        scope: SearchScope,
        position: str | None,
        page_size: int,
    ) -> ObservationPage:
        # The MCP protocol session owns its transport; the shared httpx client
        # is unused here (adapter-owned bridge, ADR 0001).
        session = self._ensure_open()
        assert self._loop is not None
        arguments: dict[str, Any] = {}
        for key in _SEARCH_ARGS:
            if key in scope.params:
                arguments[key] = scope.params[key]
        arguments["limit"] = min(int(scope.params.get("limit", str(page_size))), MAX_TOOL_LIMIT)
        if position:
            arguments["cursor"] = position
        try:
            result = self._loop.run_until_complete(session.call_tool("search_jobs", arguments))
        except FetchError:
            raise
        except Exception as exc:
            raise FetchError(f"mcp call failed: {type(exc).__name__}", kind="mcp_error") from exc
        return self._parse_result(result)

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
        next_position = require_str(next_cursor) if jobs and next_cursor else None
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
        return SourceObservation(
            external_id=external_id,
            title=title,
            employer_label=require_str(job.get("company")),
            location_text=location,
            geography_text=location,
            # The canonical employer posting link is preserved unchanged as
            # the outbound/apply route (attribution rule).
            listing_url=original_url,
            apply_url=original_url,
            published_at=published[0] if published else None,
            published_at_precision=published[1] if published else None,
        )


def probe_mcp(source_config: SourceConfig, *, max_pages: int = 1) -> list[str]:
    """Scripted no-LLM MCP proof: initialize, tools/list, search_jobs pages.

    Prints sanitized lines only (counts, ids, cursor presence — never job
    bodies) and persists nothing. Used by `roleradar probe-mcp`.
    """
    loop = asyncio.new_event_loop()

    async def run() -> list[str]:
        lines: list[str] = []
        async with default_mcp_session(source_config.base_url) as session:
            init = await session.initialize()
            server = getattr(init, "server_info", None)
            protocol = getattr(init, "protocol_version", None)
            lines.append(
                f"initialize: protocol={protocol} "
                f"server={getattr(server, 'name', '?')} {getattr(server, 'version', '')}".rstrip()
            )
            tools = await session.list_tools()
            lines.append("tools: " + ", ".join(t.name for t in tools.tools))
            arguments: dict[str, Any] = {"query": "software", "region": "Hovedstaden", "limit": 5}
            for page in range(1, max(1, max_pages) + 1):
                result = await session.call_tool("search_jobs", arguments)
                structured = getattr(result, "structured_content", None)
                if structured is None:
                    structured = getattr(result, "structuredContent", None)
                structured = structured or {}
                jobs = structured.get("jobs", []) if isinstance(structured, dict) else []
                ids = [j.get("id") for j in jobs if isinstance(j, dict)]
                has_cursor = (
                    bool(structured.get("next_cursor")) if isinstance(structured, dict) else False
                )
                lines.append(
                    f"search_jobs page {page}: jobs={len(jobs)} ids={ids} "
                    f"next_cursor={'yes' if has_cursor else 'no'}"
                )
                if not jobs or not has_cursor:
                    break
                arguments["cursor"] = structured["next_cursor"]
        return lines

    try:
        return loop.run_until_complete(run())
    finally:
        loop.close()
