"""Shared parsing helpers: instants, date-only precision, invalid values."""

from __future__ import annotations

from datetime import UTC, datetime

from roleradar.providers.parsing import parse_instant, require_str


def test_instant_with_zulu_suffix() -> None:
    parsed = parse_instant("2026-12-01T10:00:00Z")
    assert parsed is not None
    value, precision = parsed
    assert value == datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    assert precision == "second"


def test_instant_with_offset() -> None:
    parsed = parse_instant("2026-12-01T10:00:00+02:00")
    assert parsed is not None
    assert parsed[0] == datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    assert parsed[1] == "second"


def test_date_only_keeps_day_precision() -> None:
    parsed = parse_instant("2026-12-02")
    assert parsed is not None
    assert parsed[0] == datetime(2026, 12, 2, 0, 0, tzinfo=UTC)
    assert parsed[1] == "day"


def test_invalid_calendar_date_returns_none_instead_of_raising() -> None:
    assert parse_instant("2026-02-30") is None
    assert parse_instant("2026-13-01") is None


def test_garbage_returns_none() -> None:
    assert parse_instant("not a date") is None
    assert parse_instant("") is None
    assert parse_instant(None) is None
    assert parse_instant(12345) is None


def test_require_str() -> None:
    assert require_str("  x ") == "x"
    assert require_str("") is None
    assert require_str(None) is None
    assert require_str(5) is None
