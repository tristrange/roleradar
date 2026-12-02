"""Shared parsing helpers for provider payloads."""

from __future__ import annotations

import re
from datetime import UTC, datetime

from roleradar.domain import PRECISION_DAY, PRECISION_SECOND, TimestampPrecision

_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_instant(value: object) -> tuple[datetime, TimestampPrecision] | None:
    """Parse an ISO-8601 instant or date-only value.

    Date-only values keep day precision (midnight UTC, flagged 'day') so they
    are never presented as a precise instant.
    """
    if not isinstance(value, str) or not value:
        return None
    if _DATE_ONLY.match(value):
        try:
            parsed = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=UTC)
        except ValueError:
            return None
        return parsed, PRECISION_DAY
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC), PRECISION_SECOND


def require_str(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None
