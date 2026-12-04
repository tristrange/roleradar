"""Durable, sanitized provider-enforced embargoes (M04F, ADR 0007 C).

A provider `Retry-After` (HTTP 429) seen on a live scope is persisted in
`live_embargoes` so it SURVIVES AN APP RESTART: only the configured scope key
(shared request-group name, else host, else source key) and the absolute UTC
expiry are stored — never response strings, posting IDs, query text, cursors
or session IDs. Every path sharing the scope checks it under the same writer
lock (live board lookup, live search, ingestion preflight, the `probe-mcp`
diagnostic). Recording preserves the LATEST ACTIVE expiry. All reads/writes
fail closed: on a database error the caller treats the scope as embargoed
(closed gate, zero dispatch) rather than dispatching unaccounted.

Recovery after an embargo WRITE failure: the caller keeps the embargo in
memory AND registers a pending-recovery write that is retried at the start of
every later locked operation on that scope; while the write is unresolved the
scope fails closed (no dispatch), so restarting the app cannot reopen an
unresolved embargo — either the recovery write lands (the row is durable and a
fresh instance sees it) or the accounting layer is down and every path fails
closed anyway.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

from sqlalchemy import delete, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.models import LiveEmbargo

__all__ = ["EmbargoStore", "embargo_scope", "parse_retry_after"]


def embargo_scope(
    host: str | None, groups: tuple[tuple[str, int, float, float], ...], source_key: str
) -> str:
    """The durable embargo scope for a source: its shared request-group name
    when the called host belongs to one (the group is the provider-wide
    quota), else the host, else the source key."""
    if groups:
        return groups[0][0]
    return (host or source_key).lower()


def parse_retry_after(header: str | None, *, now: Callable[[], datetime]) -> float | None:
    """Parse a valid HTTP `Retry-After` header value into seconds from now.

    Accepts both the delay-seconds and the HTTP-date forms (RFC 9110). An
    absent, malformed or already-past value returns None (no embargo) — only
    a valid positive delay is honored. Pure function of the header + clock.
    """
    if header is None:
        return None
    value = header.strip()
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if when is None:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        return max(0.0, (when - now()).total_seconds())
    if seconds != seconds or seconds == float("inf"):  # NaN / inf are not valid
        return None
    return max(0.0, seconds)


class EmbargoStore:
    """Durable embargo rows keyed by scope. Operational metadata only.

    All methods raise SQLAlchemyError on database failure — callers under the
    writer lock fail closed (treat as embargoed / accounting_unavailable,
    zero dispatch). The store never stores or logs provider content.
    """

    def __init__(self, engine: Engine, *, now: Callable[[], datetime]) -> None:
        self._session_factory = sessionmaker(bind=engine, expire_on_commit=False)
        self._now = now

    def active_expiry(self, scope_key: str) -> datetime | None:
        """The scope's latest still-active embargo expiry, or None.

        Also prunes the scope's expired rows (housekeeping; a prune failure
        still fails closed by raising)."""
        now = self._now()
        session = self._session_factory()
        try:
            row = session.execute(
                select(LiveEmbargo.expires_at)
                .where(LiveEmbargo.scope_key == scope_key, LiveEmbargo.expires_at > now)
                .order_by(LiveEmbargo.expires_at.desc())
                .limit(1)
            ).scalar_one_or_none()
            if row is None:
                session.execute(
                    delete(LiveEmbargo).where(
                        LiveEmbargo.scope_key == scope_key, LiveEmbargo.expires_at <= now
                    )
                )
                session.commit()
            return row
        finally:
            session.close()

    def record(self, scope_key: str, expires_at: datetime) -> None:
        """Persist an embargo for the scope, PRESERVING THE LATEST ACTIVE
        expiry: an existing row that is still active with a later expiry is
        kept; otherwise the row is (re)written with `expires_at`."""
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        now = self._now()
        session = self._session_factory()
        try:
            existing = session.execute(
                select(LiveEmbargo).where(LiveEmbargo.scope_key == scope_key)
            ).scalar_one_or_none()
            if existing is not None and existing.expires_at > now:
                if existing.expires_at >= expires_at:
                    session.rollback()
                    return  # latest active expiry preserved
                existing.expires_at = expires_at
            else:
                if existing is not None:
                    existing.expires_at = expires_at
                else:
                    session.add(LiveEmbargo(scope_key=scope_key, expires_at=expires_at))
            session.commit()
        finally:
            session.close()

    def prune_expired(self) -> int:
        """Delete all expired embargo rows; returns the count (housekeeping)."""
        session = self._session_factory()
        try:
            result = session.execute(
                delete(LiveEmbargo).where(LiveEmbargo.expires_at <= self._now())
            )
            session.commit()
            from sqlalchemy.engine import CursorResult

            if isinstance(result, CursorResult):
                return int(result.rowcount or 0)
            return 0
        finally:
            session.close()
