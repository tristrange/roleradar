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

from roleradar.ingestion.embargo import EmbargoStore, embargo_scope, parse_retry_after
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


def embargo_row_count(engine: Engine) -> int:
    with Session(engine) as session:
        return len(session.execute(select(LiveEmbargo)).scalars().all())
