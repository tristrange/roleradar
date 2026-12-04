"""Shared request boundary for the Careers Denmark MCP live path (M04F).

One boundary object is shared by every path that can dispatch to the pinned
MCP endpoint — the dashboard live search (`POST /live/search`) and the
`probe-mcp` diagnostic — so neither can bypass pacing, the host quota, the
durable embargo or per-attempt accounting:

- **Embargo**: the durable `EmbargoStore` scope (shared request-group name,
  else host, else source key) is checked under the writer lock on every path;
  a valid `Retry-After` is recorded as an absolute UTC expiry so a restart
  cannot reopen it — and when that database write fails, a fail-closed
  recovery marker (scope key + expiry only) is persisted before the lock is
  released, so even an immediate restart cannot reopen it. Reads/writes fail
  closed on database errors.
- **Pacing**: the source's minimum interval plus every shared request group's
  interval and rolling window (ledger-backed, cross-invocation), e.g. the
  host quota of at most 2,000 attempts per rolling 24 h for careersdenmark.dk
  (charging every physical HTTP attempt also keeps RoleRadar below the
  provider's 60 tool calls/minute).
- **Accounting**: `charge()` records one allowlisted ledger row (source,
  host, group, time) immediately before each physical outbound attempt —
  including MCP initialization, the initialized notification and each tool
  POST. The `AccountingMcpTransport` calls it from the transport boundary.

Nothing here stores or logs provider content: no queries, cursors, results,
posting IDs or session IDs — only sanitized operational metadata.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta

import httpx2

from roleradar.ingestion.embargo import EmbargoPersistence, EmbargoStore, embargo_scope
from roleradar.ingestion.ledger import RequestLedger
from roleradar.providers.careersdenmark import (
    AccountingMcpTransport,
    McpTransportAccounting,
)

__all__ = ["McpLiveBoundary"]

# Group tuple shape shared with the rest of the live/ingestion boundary:
# (name, max_requests_in_window, request_window_seconds, min_interval_seconds)
GroupTuple = tuple[str, int, float, float]


class McpLiveBoundary:
    """The shared ledger/embargo/pacing boundary for one MCP live source."""

    def __init__(
        self,
        *,
        ledger: RequestLedger,
        embargo: EmbargoStore,
        source_key: str,
        host: str | None,
        endpoint_url: str,
        groups: tuple[GroupTuple, ...],
        min_interval_seconds: float,
        window_cap: int,
        window_seconds: float,
        now: Callable[[], datetime],
        sleep: Callable[[float], None],
    ) -> None:
        self._ledger = ledger
        self._embargo = embargo
        self._source_key = source_key
        self._host = host
        self._endpoint_url = endpoint_url
        self._groups = groups
        self._min_interval = max(0.0, min_interval_seconds)
        self._window_cap = window_cap
        self._window_seconds = window_seconds
        self._now = now
        self._sleep = sleep
        self.scope_key = embargo_scope(host, groups, source_key)

    # ------------------------------------------------------------------
    # Embargo (durable; fail closed on database errors — callers catch
    # SQLAlchemyError and treat the scope as embargoed / accounting down)
    # ------------------------------------------------------------------

    def embargo_wait(self) -> float:
        """Seconds until the scope's active embargo expires (0 when none).

        Raises SQLAlchemyError on a store failure and
        EmbargoRecoveryUnreadableError when an unreadable recovery marker
        exists: the caller fails closed (zero dispatch)."""
        expiry = self._embargo.active_expiry(self.scope_key)
        if expiry is None:
            return 0.0
        return max(0.0, (expiry - self._now()).total_seconds())

    def record_throttle(self, retry_after_seconds: float) -> EmbargoPersistence:
        """Persist a provider Retry-After embargo (absolute UTC expiry, latest
        active expiry preserved). Returns "durable" when the row landed in the
        database, "recovery_marker" when a database failure was covered by a
        fail-closed recovery marker on disk (still restart-safe; retried into
        the database on later locked paths). Raises EmbargoStorageError when
        BOTH durable mechanisms failed — the caller then reports the
        unresolved, not-restart-safe storage failure (intervention required)
        instead of claiming durability."""
        durable = self._embargo.record_or_marker(
            self.scope_key, self._now() + timedelta(seconds=max(0.0, retry_after_seconds))
        )
        return "durable" if durable else "recovery_marker"

    # ------------------------------------------------------------------
    # Pacing (ledger-backed, cross-invocation; pure read, no side effects)
    # ------------------------------------------------------------------

    def pacing_wait(self) -> float:
        """Seconds of pacing wait required before the next physical attempt:
        the source interval/window plus every shared group's interval/window.

        Pure read: no sleep, no ledger write. Raises SQLAlchemyError on a
        ledger failure (closed gate for the caller)."""
        now = self._now()
        wait = 0.0
        last = self._ledger.last_request_at(self._source_key)
        if last is not None and self._min_interval > 0:
            wait = max(wait, self._min_interval - (now - last).total_seconds())
        if self._window_cap > 0:
            wait = max(
                wait,
                self._ledger.window_wait(self._source_key, self._window_cap, self._window_seconds),
            )
        for name, cap, seconds, min_interval in self._groups:
            last_group = self._ledger.last_request_at_group(name)
            if last_group is not None and min_interval > 0:
                wait = max(wait, min_interval - (now - last_group).total_seconds())
            if cap > 0:
                wait = max(wait, self._ledger.window_wait_group(name, cap, seconds))
        return max(0.0, wait)

    def respect_pacing(self) -> float:
        """Sleep out the required pacing wait; returns the wait (the live
        surface uses `pacing_wait` alone to answer cooldowns with zero
        dispatch; the transport wrapper paces each attempt itself)."""
        wait = self.pacing_wait()
        if wait > 0:
            self._sleep(wait)
        return wait

    # ------------------------------------------------------------------
    # Accounting
    # ------------------------------------------------------------------

    def charge(self) -> None:
        """Record one physical outbound attempt in the persistent ledger
        (called by the transport immediately BEFORE sending)."""
        group_key = self._groups[0][0] if self._groups else None
        self._ledger.record(self._source_key, self._host, group_key=group_key)

    # ------------------------------------------------------------------
    # Transport wiring
    # ------------------------------------------------------------------

    def build_http_client(
        self,
        accounting: McpTransportAccounting,
        *,
        timeout: httpx2.Timeout,
        remaining_budget: Callable[[], float] | None = None,
        inner_transport: httpx2.AsyncBaseTransport | None = None,
    ) -> httpx2.AsyncClient:
        """One SDK http client whose transport is the accounting wrapper.

        `inner_transport` defaults to the real network transport; tests inject
        a mock. The client never follows redirects itself (the wrapper already
        refuses any 3xx)."""
        inner = inner_transport or httpx2.AsyncHTTPTransport()
        transport = AccountingMcpTransport(
            inner,
            endpoint_url=self._endpoint_url,
            accounting=accounting,
            charge=self.charge,
            pacing_wait=self.pacing_wait,
            sleep=self._sleep,
            remaining_budget=remaining_budget,
            now=self._now,
        )
        return httpx2.AsyncClient(transport=transport, timeout=timeout, follow_redirects=False)
