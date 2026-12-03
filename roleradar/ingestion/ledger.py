"""Persistent request ledger with source and shared-group scopes (M02D + M03B).

Every provider request is recorded in `provider_requests`, so source-level
request limits — the minimum interval and the rolling window cap — are
enforced at the SOURCE level across separate ingestion invocations, not only
within one run (the in-memory MinIntervalGate resets between invocations).

M03B adds shared provider/host REQUEST GROUPS (`[[request_groups]]`): a
request to a member host is also charged to the group's rolling window and
minimum interval, so a shared quota (e.g. Jobicy's feed + status endpoints, or
several Ashby tenants on one posting API host) holds across sources, endpoints
and invocations while source run cadence stays independent. The ledger stores
operational metadata only (source, host, group, timestamp); never payloads.
Rows are pruned once older than any configured window plus a margin. Migration
0005 backfills `group_key` by host so pre-upgrade requests are still charged
to their group while inside an active window.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import delete, func, select
from sqlalchemy.engine import CursorResult, Engine
from sqlalchemy.orm import sessionmaker

from roleradar.models import ProviderRequest

# Ledger rows are kept this long beyond the largest plausible window so
# cross-invocation limits and the evaluation report stay meaningful.
LEDGER_RETENTION = timedelta(days=30)


def host_of_url(url: str) -> str | None:
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    return host.lower() if host else None


class RequestLedger:
    def __init__(self, engine: Engine, *, now: Callable[[], datetime]) -> None:
        self._session_factory = sessionmaker(bind=engine, expire_on_commit=False)
        self._now = now

    def last_request_at(self, source_key: str) -> datetime | None:
        """Wall-clock time of the source's most recent recorded request."""
        session = self._session_factory()
        try:
            return session.execute(
                select(func.max(ProviderRequest.requested_at)).where(
                    ProviderRequest.source_key == source_key
                )
            ).scalar_one_or_none()
        finally:
            session.close()

    def last_request_at_group(self, group_key: str) -> datetime | None:
        """Wall-clock time of the group's most recent recorded request."""
        session = self._session_factory()
        try:
            return session.execute(
                select(func.max(ProviderRequest.requested_at)).where(
                    ProviderRequest.group_key == group_key
                )
            ).scalar_one_or_none()
        finally:
            session.close()

    def _window_wait(self, column: Any, key: str, cap: int, window_seconds: float) -> float:
        """Seconds until a request slot frees in the rolling window (0 if available).

        With fewer than `cap` requests inside the last `window_seconds`, the
        wait is 0. Otherwise the window is over-limit and the wait is the
        time until enough of the oldest in-window requests have aged out that
        only `cap - 1` remain — i.e. until the (len - cap + 1)-th oldest
        entry leaves the window — so the next admitted request keeps the
        window at or under the cap. When a cap shrinks or a backfilled group
        starts over-limit, this waits for enough entries to leave the window
        before admitting another attempt.
        """
        if cap <= 0:
            return 0.0
        now = self._now()
        since = now - timedelta(seconds=window_seconds)
        session = self._session_factory()
        try:
            times = (
                session.execute(
                    select(ProviderRequest.requested_at)
                    .where(
                        column == key,
                        ProviderRequest.requested_at >= since,
                    )
                    .order_by(ProviderRequest.requested_at)
                )
                .scalars()
                .all()
            )
        finally:
            session.close()
        if len(times) < cap:
            return 0.0
        needed = len(times) - cap + 1
        target = times[needed - 1]
        return max(0.0, (target + timedelta(seconds=window_seconds) - now).total_seconds())

    def window_wait(self, source_key: str, cap: int, window_seconds: float) -> float:
        """Source-scope rolling window wait."""
        return self._window_wait(ProviderRequest.source_key, source_key, cap, window_seconds)

    def window_wait_group(self, group_key: str, cap: int, window_seconds: float) -> float:
        """Shared-group rolling window wait."""
        return self._window_wait(ProviderRequest.group_key, group_key, cap, window_seconds)

    def record(self, source_key: str, host: str | None, group_key: str | None = None) -> None:
        """Record one request at the current time (called just before sending).

        One row per actual outgoing attempt (retries included); `group_key`
        marks the shared request group the called host belongs to, if any.
        """
        session = self._session_factory()
        try:
            session.add(
                ProviderRequest(
                    source_key=source_key, host=host, group_key=group_key, requested_at=self._now()
                )
            )
            session.commit()
        finally:
            session.close()

    def count_since(self, source_key: str, since: datetime) -> int:
        session = self._session_factory()
        try:
            return session.execute(
                select(func.count(ProviderRequest.id)).where(
                    ProviderRequest.source_key == source_key,
                    ProviderRequest.requested_at >= since,
                )
            ).scalar_one()
        finally:
            session.close()

    def count_group_since(self, group_key: str, since: datetime) -> int:
        """Recorded requests of one shared group since a time (reporting)."""
        session = self._session_factory()
        try:
            return session.execute(
                select(func.count(ProviderRequest.id)).where(
                    ProviderRequest.group_key == group_key,
                    ProviderRequest.requested_at >= since,
                )
            ).scalar_one()
        finally:
            session.close()

    def prune(self, older_than: timedelta = LEDGER_RETENTION) -> int:
        """Delete ledger rows older than the retention margin; returns the count."""
        session = self._session_factory()
        try:
            result = session.execute(
                delete(ProviderRequest).where(
                    ProviderRequest.requested_at < self._now() - older_than
                )
            )
            session.commit()
            if isinstance(result, CursorResult):
                return int(result.rowcount or 0)
            return 0
        finally:
            session.close()
