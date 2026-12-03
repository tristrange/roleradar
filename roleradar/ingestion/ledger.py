"""Persistent per-source request ledger (M02D).

Every provider request is recorded in `provider_requests`, so source-level
request limits — the minimum interval and the rolling window cap — are
enforced at the SOURCE level across separate ingestion invocations, not only
within one run (the in-memory MinIntervalGate resets between invocations).
The ledger stores operational metadata only (source, host, timestamp); never
payloads. Rows are pruned once older than any configured window plus a margin.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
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

    def window_wait(self, source_key: str, cap: int, window_seconds: float) -> float:
        """Seconds until a request slot frees in the rolling window (0 if available).

        With fewer than `cap` requests inside the last `window_seconds`, the
        wait is 0; otherwise it is the time until the oldest in-window request
        leaves the window.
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
                        ProviderRequest.source_key == source_key,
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
        oldest = times[0]
        return max(0.0, (oldest + timedelta(seconds=window_seconds) - now).total_seconds())

    def record(self, source_key: str, host: str | None) -> None:
        """Record one request at the current time (called just before sending)."""
        session = self._session_factory()
        try:
            session.add(ProviderRequest(source_key=source_key, host=host, requested_at=self._now()))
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
