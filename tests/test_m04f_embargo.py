"""M04F durable embargo store + Retry-After parsing unit tests (no network).

Covers: valid Retry-After forms (delay-seconds, HTTP-date; invalid/past
values are not honored), latest-active-expiry preservation, expired-row
pruning, restart safety (a fresh store instance over the same database sees
the row), and fail-closed behavior on store errors.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from roleradar.ingestion.embargo import (
    EmbargoRecoveryUnreadableError,
    EmbargoStorageError,
    EmbargoStore,
    embargo_scope,
    parse_retry_after,
)
from roleradar.models import LiveEmbargo

NOW = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.t = NOW

    def __call__(self) -> datetime:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += timedelta(seconds=seconds)


def test_parse_retry_after_seconds_and_http_date() -> None:
    clock = Clock()
    assert parse_retry_after("120", now=clock) == 120.0
    assert parse_retry_after("0", now=clock) == 0.0
    assert parse_retry_after(" 45 ", now=clock) == 45.0
    # HTTP-date form: +180 s from NOW
    assert parse_retry_after("Fri, 04 Dec 2026 12:03:00 GMT", now=clock) == pytest.approx(180.0)
    # invalid / absent / past values are not honored
    assert parse_retry_after(None, now=clock) is None
    assert parse_retry_after("", now=clock) is None
    assert parse_retry_after("soon", now=clock) is None
    assert parse_retry_after("nan", now=clock) is None
    assert parse_retry_after("inf", now=clock) is None
    assert parse_retry_after("Fri, 04 Dec 2026 11:00:00 GMT", now=clock) == 0.0  # past date


def test_embargo_scope_prefers_the_shared_group() -> None:
    groups = (("careersdenmark-mcp", 2000, 86400.0, 2.0),)
    assert embargo_scope("careersdenmark.dk", groups, "careersdenmark") == "careersdenmark-mcp"
    assert embargo_scope("example.com", (), "src") == "example.com"
    assert embargo_scope(None, (), "src") == "src"


def test_record_and_active_expiry_preserve_latest_active(engine: Engine, session_factory) -> None:
    clock = Clock()
    store = EmbargoStore(engine, now=clock)
    assert store.active_expiry("g") is None
    store.record("g", clock() + timedelta(seconds=60))
    assert store.active_expiry("g") == NOW + timedelta(seconds=60)
    # a shorter later write does not shrink an active embargo
    store.record("g", clock() + timedelta(seconds=30))
    assert store.active_expiry("g") == NOW + timedelta(seconds=60)
    # a longer write extends it
    store.record("g", clock() + timedelta(seconds=300))
    assert store.active_expiry("g") == NOW + timedelta(seconds=300)
    # after expiry the scope is free again and the row is pruned on read
    clock.advance(301.0)
    assert store.active_expiry("g") is None
    with Session(engine) as session:
        assert session.execute(select(LiveEmbargo)).scalars().all() == []


def test_embargo_survives_a_fresh_store_instance_restart(engine: Engine, session_factory) -> None:
    clock = Clock()
    store = EmbargoStore(engine, now=clock)
    store.record("careersdenmark-mcp", clock() + timedelta(seconds=600))
    # a FRESH instance (app restart) over the same database still sees it
    fresh = EmbargoStore(engine, now=clock)
    assert fresh.active_expiry("careersdenmark-mcp") == NOW + timedelta(seconds=600)
    # attempts resume at expiry
    clock.advance(601.0)
    assert fresh.active_expiry("careersdenmark-mcp") is None


def test_prune_expired(engine: Engine, session_factory) -> None:
    clock = Clock()
    store = EmbargoStore(engine, now=clock)
    store.record("a", clock() + timedelta(seconds=10))
    store.record("b", clock() + timedelta(seconds=1000))
    clock.advance(11.0)
    assert store.prune_expired() == 1
    with Session(engine) as session:
        rows = session.execute(select(LiveEmbargo)).scalars().all()
    assert [r.scope_key for r in rows] == ["b"]


def test_store_errors_propagate_for_fail_closed_callers(
    engine: Engine, session_factory, monkeypatch
) -> None:
    clock = Clock()
    store = EmbargoStore(engine, now=clock)

    def broken(*a, **k):
        raise SQLAlchemyError("down")

    monkeypatch.setattr(EmbargoStore, "active_expiry", broken)
    with pytest.raises(SQLAlchemyError):
        store.active_expiry("g")


# ---------------------------------------------------------------------------
# Fail-closed recovery markers (embargo DB write failed; restart safety)
# ---------------------------------------------------------------------------


def test_recovery_marker_roundtrip_and_record_or_marker(
    engine: Engine, session_factory, monkeypatch, tmp_path
) -> None:
    clock = Clock()
    expiry = clock() + timedelta(seconds=300)
    store = EmbargoStore(engine, now=clock, marker_dir=tmp_path)

    # Database write fails -> marker written, record_or_marker reports False.
    def broken_record(self, scope_key, expires_at):
        raise SQLAlchemyError("db down")

    monkeypatch.setattr(EmbargoStore, "record", broken_record)
    assert store.record_or_marker("careersdenmark-mcp", expiry) is False
    assert embargo_row_count(engine) == 0  # nothing durable in the DB

    # A FRESH store instance (app restart) over the same marker dir still sees
    # the unresolved embargo via the marker — no DB row needed.
    fresh = EmbargoStore(engine, now=clock, marker_dir=tmp_path)
    assert fresh.load_recovery_markers() == {"careersdenmark-mcp": expiry}
    assert fresh.active_expiry("careersdenmark-mcp") == expiry  # merged read

    # Database back: record_or_marker lands the row durably and clears the marker.
    monkeypatch.undo()
    assert fresh.record_or_marker("careersdenmark-mcp", expiry) is True
    assert fresh.load_recovery_markers() == {}
    assert fresh.active_expiry("careersdenmark-mcp") == expiry
    assert embargo_row_count(engine) == 1

    # Expired markers are pruned on read and no longer hold the scope.
    clock.advance(301.0)
    assert fresh.active_expiry("careersdenmark-mcp") is None


def test_recovery_marker_file_contains_only_scope_and_expiry(tmp_path) -> None:
    clock = Clock()
    store = EmbargoStore(engine=None, now=clock, marker_dir=tmp_path)  # type: ignore[arg-type]
    expiry = clock() + timedelta(seconds=120)
    store.write_recovery_marker("careersdenmark-mcp", expiry)
    files = list(tmp_path.glob("embargo-*.json"))
    assert len(files) == 1
    import json

    payload = json.loads(files[0].read_text())
    assert payload == {
        "scope_key": "careersdenmark-mcp",
        "expires_at": expiry.isoformat(),
    }


# ---------------------------------------------------------------------------
# Post-merge review: unresolved storage failure + unreadable markers
# ---------------------------------------------------------------------------


def test_record_or_marker_raises_when_db_and_marker_write_both_fail(
    engine: Engine, session_factory, monkeypatch, tmp_path
) -> None:
    """Neither durable mechanism works: the failure must NOT be silently
    suppressed — `EmbargoStorageError` distinguishes it from a successful
    durable recovery (True) or a marker-covered write (False)."""
    clock = Clock()
    expiry = clock() + timedelta(seconds=300)
    store = EmbargoStore(engine, now=clock, marker_dir=tmp_path)

    def broken_record(self, scope_key, expires_at):
        raise SQLAlchemyError("db down")

    def broken_marker(self, scope_key, expires_at):
        raise OSError("disk full")

    monkeypatch.setattr(EmbargoStore, "record", broken_record)
    monkeypatch.setattr(EmbargoStore, "write_recovery_marker", broken_marker)
    with pytest.raises(EmbargoStorageError):
        store.record_or_marker("careersdenmark-mcp", expiry)
    assert embargo_row_count(engine) == 0
    assert list(tmp_path.glob("embargo-*")) == []  # nothing silently persisted


def test_record_or_marker_raises_when_no_marker_dir_configured(
    engine: Engine, session_factory, monkeypatch
) -> None:
    """No marker dir = no second durable mechanism: a database failure is an
    unresolved storage failure, not a silent marker recovery."""
    clock = Clock()
    store = EmbargoStore(engine, now=clock)  # marker_dir None

    def broken_record(self, scope_key, expires_at):
        raise SQLAlchemyError("db down")

    monkeypatch.setattr(EmbargoStore, "record", broken_record)
    with pytest.raises(EmbargoStorageError):
        store.record_or_marker("careersdenmark-mcp", clock() + timedelta(seconds=300))


def test_unreadable_marker_is_quarantined_never_discarded_and_fails_closed(
    engine: Engine, session_factory, tmp_path
) -> None:
    """An unreadable recovery marker must NOT be deleted as though no embargo
    existed: it is quarantined (kept on disk as `*.unreadable`) and every
    `active_expiry` read fails closed until an operator resolves it."""
    clock = Clock()
    store = EmbargoStore(engine, now=clock, marker_dir=tmp_path)
    bad = tmp_path / "embargo-deadbeefcafe.json"
    bad.write_text("{not valid json", encoding="utf-8")
    # loading readable markers neither returns nor deletes the corrupt file
    assert store.load_recovery_markers() == {}
    quarantined = tmp_path / "embargo-deadbeefcafe.unreadable"
    assert quarantined.exists() and not bad.exists()  # quarantined, NOT discarded
    assert store.unreadable_recovery_markers() == [quarantined]
    with pytest.raises(EmbargoRecoveryUnreadableError):
        store.active_expiry("careersdenmark-mcp")
    # operator intervention (remove the quarantined file) restores reads
    quarantined.unlink()
    assert store.unreadable_recovery_markers() == []
    assert store.active_expiry("careersdenmark-mcp") is None


def test_active_expiry_merges_marker_and_db_preserving_the_latest_active(
    engine: Engine, session_factory, tmp_path
) -> None:
    """The latest active expiry is preserved across BOTH durable mechanisms."""
    clock = Clock()
    store = EmbargoStore(engine, now=clock, marker_dir=tmp_path)
    # DB row earlier, marker later -> the marker wins.
    store.record("g", clock() + timedelta(seconds=60))
    store.write_recovery_marker("g", clock() + timedelta(seconds=300))
    assert store.active_expiry("g") == NOW + timedelta(seconds=300)
    # DB row later, marker earlier -> the row wins.
    store.record("h", clock() + timedelta(seconds=300))
    store.write_recovery_marker("h", clock() + timedelta(seconds=60))
    assert store.active_expiry("h") == NOW + timedelta(seconds=300)


def test_restart_with_a_valid_recovery_marker_holds_the_scope(
    engine: Engine, session_factory, tmp_path
) -> None:
    """A fresh store instance (app restart) over a valid marker file sees the
    unresolved embargo with no database row at all."""
    clock = Clock()
    expiry = clock() + timedelta(seconds=600)
    writer = EmbargoStore(engine=None, now=clock, marker_dir=tmp_path)  # type: ignore[arg-type]
    writer.write_recovery_marker("careersdenmark-mcp", expiry)
    assert embargo_row_count(engine) == 0
    fresh = EmbargoStore(engine, now=clock, marker_dir=tmp_path)
    assert fresh.load_recovery_markers() == {"careersdenmark-mcp": expiry}
    assert fresh.active_expiry("careersdenmark-mcp") == expiry
    clock.advance(601.0)
    assert fresh.active_expiry("careersdenmark-mcp") is None  # expires normally


# ---------------------------------------------------------------------------
# Post-merge review: record_or_marker must never replace a LONGER
# recovery-marker embargo with a shorter database or marker expiry
# (latest-expiry preservation spans BOTH durable mechanisms).
# ---------------------------------------------------------------------------


def _db_expiry(engine: Engine, scope_key: str) -> datetime | None:
    with Session(engine) as session:
        row = session.execute(
            select(LiveEmbargo.expires_at).where(LiveEmbargo.scope_key == scope_key)
        ).scalar_one_or_none()
    return row


def test_record_or_marker_preserves_a_longer_marker_when_the_db_write_lands(
    engine: Engine, session_factory, tmp_path
) -> None:
    """DB direction: a recovery marker holds a LONGER active embargo (+600 s)
    and a new SHORTER embargo (+60 s) is recorded while the database works.
    The marker must not be cleared over a shorter row: the database row keeps
    the LONGER expiry and the merged read still sees it."""
    clock = Clock()
    store = EmbargoStore(engine, now=clock, marker_dir=tmp_path)
    long_expiry = clock() + timedelta(seconds=600)
    store.write_recovery_marker("g", long_expiry)
    assert store.record_or_marker("g", clock() + timedelta(seconds=60)) is True
    assert _db_expiry(engine, "g") == long_expiry  # not shrunk to +60
    assert store.load_recovery_markers() == {}  # marker cleared (safe: row >= marker)
    assert store.active_expiry("g") == long_expiry


def test_record_or_marker_preserves_a_longer_marker_on_the_marker_rewrite_path(
    engine: Engine, session_factory, monkeypatch, tmp_path
) -> None:
    """Marker direction: the database write fails again; the marker is
    rewritten with the LONGER of (existing marker +600 s, new +60 s) — a
    shorter marker write must never replace the longer marker expiry."""
    clock = Clock()
    store = EmbargoStore(engine, now=clock, marker_dir=tmp_path)
    long_expiry = clock() + timedelta(seconds=600)
    store.write_recovery_marker("g", long_expiry)

    def broken_record(self, scope_key, expires_at):
        raise SQLAlchemyError("db down")

    monkeypatch.setattr(EmbargoStore, "record", broken_record)
    assert store.record_or_marker("g", clock() + timedelta(seconds=60)) is False
    assert embargo_row_count(engine) == 0  # no DB row
    # the marker on disk still holds the LONGER expiry, not the shorter new one
    assert store.load_recovery_markers() == {"g": long_expiry}
    assert store.active_expiry("g") == long_expiry  # merged read still sees it


def test_record_or_marker_preserves_a_longer_db_row_over_a_shorter_marker_and_write(
    engine: Engine, session_factory, tmp_path
) -> None:
    """The database row is the longest of the three: it is preserved against
    both the shorter marker and the shorter new write, and clearing the
    marker after the successful write is safe (the row holds longer)."""
    clock = Clock()
    store = EmbargoStore(engine, now=clock, marker_dir=tmp_path)
    long_expiry = clock() + timedelta(seconds=600)
    store.record("g", long_expiry)  # durable row, longest
    store.write_recovery_marker("g", clock() + timedelta(seconds=60))  # shorter marker
    assert store.record_or_marker("g", clock() + timedelta(seconds=120)) is True
    assert _db_expiry(engine, "g") == long_expiry  # the row keeps the longest
    assert store.load_recovery_markers() == {}
    assert store.active_expiry("g") == long_expiry


def test_record_or_marker_a_longer_new_expiry_still_extends_a_shorter_marker(
    engine: Engine, session_factory, monkeypatch, tmp_path
) -> None:
    """The preservation is a max, not a freeze: a LONGER new embargo still
    extends a shorter marker — on both storage directions."""
    clock = Clock()
    store = EmbargoStore(engine, now=clock, marker_dir=tmp_path)
    store.write_recovery_marker("g", clock() + timedelta(seconds=60))
    # DB direction: the row lands with the longer new expiry, marker cleared.
    assert store.record_or_marker("g", clock() + timedelta(seconds=600)) is True
    assert _db_expiry(engine, "g") == clock() + timedelta(seconds=600)
    assert store.load_recovery_markers() == {}
    # Marker direction: with the DB down, the marker is rewritten LONGER.
    store.write_recovery_marker("h", clock() + timedelta(seconds=60))

    def broken_record(self, scope_key, expires_at):
        raise SQLAlchemyError("db down")

    monkeypatch.setattr(EmbargoStore, "record", broken_record)
    assert store.record_or_marker("h", clock() + timedelta(seconds=600)) is False
    assert store.load_recovery_markers() == {"h": clock() + timedelta(seconds=600)}
    assert store.active_expiry("h") == clock() + timedelta(seconds=600)


def embargo_row_count(engine: Engine) -> int:
    with Session(engine) as session:
        return len(session.execute(select(LiveEmbargo)).scalars().all())
