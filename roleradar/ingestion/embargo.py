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

Recovery after an embargo WRITE failure: the database row cannot be written,
so a fail-closed RECOVERY MARKER (scope key + absolute UTC expiry only, in a
small JSON file under `marker_dir`) is persisted BEFORE the caller releases
the writer lock. A fresh process loads the markers at startup (and every
`active_expiry` read merges them), so an immediate restart cannot reopen an
unresolved embargo either: the marker is flushed into the database at the
start of the first later locked operation on that scope, and while it is
unresolved the scope fails closed (no dispatch).

ACTUAL DURABILITY GUARANTEES AND THEIR LIMITATIONS (do not over-claim):

- Best case: the embargo row is durable in `live_embargoes` — restart-safe.
- If that database write fails but the marker file is writable: the marker is
  durable on disk — still restart-safe; the first later locked path flushes
  it into the database (latest active expiry preserved).
- If BOTH durable mechanisms fail (database down AND marker write failed, or
  no marker dir configured): `record_or_marker` raises
  `EmbargoStorageError`. The caller keeps the embargo in PROCESS MEMORY only
  (fail closed for this runtime) and retries the durable write on later locked
  paths; the outcome is surfaced as `embargo_persistence="unresolved"`. This
  case is NOT restart-safe — an app restart during it can reopen the scope
  until the write lands — so it is reported as an operational failure
  requiring intervention, never as restart-safe persistence.
- An UNREADABLE recovery marker (corrupt/partial file) is never discarded as
  though no embargo existed: it is QUARANTINED (renamed to `*.unreadable`,
  kept on disk) and `active_expiry` raises `EmbargoRecoveryUnreadableError`,
  failing every scope closed until an operator resolves the file. The marker
  content is only ever a scope key + expiry, so quarantine loses no provider
  data; intervention means inspecting/removing the quarantined file.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Literal

from sqlalchemy import delete, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from roleradar.models import LiveEmbargo

__all__ = [
    "EmbargoPersistence",
    "EmbargoRecoveryUnreadableError",
    "EmbargoStorageError",
    "EmbargoStore",
    "embargo_scope",
    "parse_retry_after",
]

# How a recorded provider embargo was persisted: "durable" (database row,
# restart-safe), "recovery_marker" (fail-closed marker on disk, still
# restart-safe, flushed into the DB on later locked paths), or "unresolved"
# (no durable storage worked — in-process fail-closed only, NOT restart-safe,
# intervention required).
EmbargoPersistence = Literal["durable", "recovery_marker", "unresolved"]


class EmbargoStorageError(Exception):
    """Neither durable storage mechanism could persist an embargo (database
    write AND recovery-marker write both failed, or no marker dir configured).
    Sanitized operational failure requiring intervention; the embargo is held
    in process memory only and is NOT restart-safe until a write lands."""


class EmbargoRecoveryUnreadableError(Exception):
    """A recovery marker exists but cannot be parsed. The affected scope is
    unknown, so every read fails closed (raised by `active_expiry`) until an
    operator resolves the quarantined marker file."""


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

    def __init__(
        self, engine: Engine, *, now: Callable[[], datetime], marker_dir: Path | None = None
    ) -> None:
        self._session_factory = sessionmaker(bind=engine, expire_on_commit=False)
        self._now = now
        self._marker_dir = marker_dir

    # ------------------------------------------------------------------
    # Fail-closed recovery markers (survive an app restart when the
    # database write of an embargo failed). Scope key + absolute UTC
    # expiry only — never provider content.
    # ------------------------------------------------------------------

    def _marker_path(self, scope_key: str) -> Path:
        digest = hashlib.sha256(scope_key.encode("utf-8")).hexdigest()[:32]
        assert self._marker_dir is not None
        return self._marker_dir / f"embargo-{digest}.json"

    def write_recovery_marker(self, scope_key: str, expires_at: datetime) -> None:
        """Persist a recovery marker for `scope_key` (atomic replace). Raises
        OSError on failure (including when no marker dir is configured) — the
        caller must NOT silently suppress that when the database write has
        also failed."""
        if self._marker_dir is None:
            raise OSError("embargo recovery marker dir is not configured")
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        self._marker_dir.mkdir(parents=True, exist_ok=True)
        path = self._marker_path(scope_key)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"scope_key": scope_key, "expires_at": expires_at.isoformat()}),
            encoding="utf-8",
        )
        os.replace(tmp, path)

    @staticmethod
    def _parse_marker(path: Path) -> tuple[str, datetime] | None:
        """(scope_key, expiry) of a well-formed marker file, else None."""
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            scope = payload["scope_key"]
            expiry = datetime.fromisoformat(payload["expires_at"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if not isinstance(scope, str) or not scope:
            return None
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=UTC)
        return scope, expiry

    def load_recovery_markers(self) -> dict[str, datetime]:
        """All unexpired readable recovery markers as {scope_key: expiry}.

        Expired markers are deleted (housekeeping — the embargo is over).
        UNREADABLE markers are NEVER deleted or treated as though no embargo
        existed: they are quarantined (renamed to `*.unreadable`, kept on
        disk) and surfaced via `unreadable_recovery_markers()` so every read
        can fail closed until an operator resolves them."""
        if self._marker_dir is None or not self._marker_dir.is_dir():
            return {}
        now = self._now()
        markers: dict[str, datetime] = {}
        for path in sorted(self._marker_dir.glob("embargo-*.json")):
            parsed = self._parse_marker(path)
            if parsed is None:
                # Quarantine, never discard: an unreadable marker may still
                # hold an unresolved embargo (fail closed, see
                # `unreadable_recovery_markers` / `active_expiry`).
                with suppress(OSError):
                    path.rename(path.with_suffix(".unreadable"))
                continue
            scope, expiry = parsed
            if expiry <= now:
                with suppress(OSError):
                    path.unlink()
                continue
            if scope not in markers or expiry > markers[scope]:
                markers[scope] = expiry
        return markers

    def unreadable_recovery_markers(self) -> list[Path]:
        """All quarantined/unreadable recovery marker files. Their presence
        means an unresolved embargo may exist whose scope cannot be read —
        callers fail closed (`EmbargoRecoveryUnreadableError`) until an
        operator resolves the files. Never empty when a marker is corrupt."""
        if self._marker_dir is None or not self._marker_dir.is_dir():
            return []
        bad: list[Path] = []
        for path in sorted(self._marker_dir.glob("embargo-*")):
            if path.suffix == ".tmp":
                continue  # an in-flight atomic write, not a marker yet
            if path.suffix == ".unreadable" or self._parse_marker(path) is None:
                bad.append(path)
        return bad

    def clear_recovery_marker(self, scope_key: str) -> None:
        if self._marker_dir is None:
            return
        with suppress(OSError):
            self._marker_path(scope_key).unlink()

    def _read_marker_expiry(self, scope_key: str) -> datetime | None:
        """The expiry of THIS scope's existing recovery marker file, if any.

        Direct read of just this scope's marker — no housekeeping side
        effects (unlike `load_recovery_markers`, which quarantines unreadable
        files and deletes expired ones). An unreadable marker parses to None
        and is handled by the fail-closed `unreadable_recovery_markers` path."""
        if self._marker_dir is None:
            return None
        parsed = self._parse_marker(self._marker_path(scope_key))
        return parsed[1] if parsed is not None else None

    def record_or_marker(self, scope_key: str, expires_at: datetime) -> bool:
        """`record()` the embargo; on a database failure write the fail-closed
        recovery marker instead and return False; on success clear any marker
        and return True.

        The LATEST expiry is preserved across BOTH durable mechanisms: an
        existing recovery marker for the scope may hold a longer embargo than
        the new `expires_at` (or than the current database row), and a shorter
        database or marker write must never replace it. The effective expiry
        written to whichever mechanism lands is therefore
        `max(expires_at, existing marker expiry)`, so clearing the marker
        after a successful database write is always safe (the row holds at
        least as long), and a marker rewrite on the database-failure path
        keeps the longer marker expiry.

        When BOTH durable mechanisms fail (database write failed AND the
        marker write failed / no marker dir), raises `EmbargoStorageError` —
        the failure is never silently suppressed: the caller keeps the
        in-process fail-closed embargo and surfaces the unresolved storage
        failure (requiring intervention) instead of claiming durability."""
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        marker_expiry = self._read_marker_expiry(scope_key)
        if marker_expiry is not None and marker_expiry > expires_at:
            expires_at = marker_expiry  # never shrink a longer marker embargo
        try:
            self.record(scope_key, expires_at)
        except SQLAlchemyError:
            try:
                self.write_recovery_marker(scope_key, expires_at)
            except OSError as exc:
                raise EmbargoStorageError(
                    "embargo could not be persisted to any durable storage "
                    "(database write and recovery-marker write both failed); "
                    "held in process memory only — intervention required"
                ) from exc
            return False
        self.clear_recovery_marker(scope_key)
        return True

    def active_expiry(self, scope_key: str) -> datetime | None:
        """The scope's latest still-active embargo expiry, or None.

        Merges durable rows with unexpired recovery markers (a marker means a
        database write failed; the embargo still holds) and preserves the
        latest active expiry across both. Also prunes the scope's expired rows
        (housekeeping; a prune failure still fails closed by raising).

        Raises `EmbargoRecoveryUnreadableError` when an unreadable recovery
        marker exists: the affected scope is unknown, so this read fails closed
        for every scope until an operator resolves the quarantined file."""
        # Loading first also QUARANTINES unreadable marker files (rename to
        # `*.unreadable`, never delete) before the fail-closed check below.
        markers = self.load_recovery_markers()
        if self.unreadable_recovery_markers():
            raise EmbargoRecoveryUnreadableError(
                "unreadable embargo recovery marker(s) present; scope unknown — "
                "failing closed for every scope until resolved (intervention required)"
            )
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
        finally:
            session.close()
        marker = markers.get(scope_key)
        if marker is not None and (row is None or marker > row):
            return marker
        return row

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
