"""Transport-neutral domain types shared by providers, ingestion, catalog, and API.

These types are the provider contract from the architecture: adapters map
provider payloads into observations; persistence and HTTP layers stay on their
own side of this boundary.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal


class WorkMode(enum.StrEnum):
    REMOTE = "remote"
    HYBRID = "hybrid"
    ONSITE = "onsite"
    UNKNOWN = "unknown"


class DenmarkEligibility(enum.StrEnum):
    ELIGIBLE = "eligible"
    INELIGIBLE = "ineligible"
    UNKNOWN = "unknown"


TimestampPrecision = Literal["second", "day"]

PRECISION_SECOND: TimestampPrecision = "second"
PRECISION_DAY: TimestampPrecision = "day"


@dataclass(frozen=True)
class SourceObservation:
    """One provider listing observation, normalized but still provider-claimed."""

    external_id: str
    title: str
    employer_label: str | None = None
    location_text: str | None = None
    work_mode: WorkMode = WorkMode.UNKNOWN
    employment_type: str | None = None
    # Raw source geography evidence, kept separate from work mode and any
    # eligibility decision.
    geography_text: str | None = None
    # Structured candidate-location and timezone restrictions where the
    # provider states them explicitly (e.g. Himalayas locationRestrictions /
    # timezoneRestrictions, Jobicy jobGeo, Remotive candidate_required_location,
    # Remote OK location). These are claims, never inferred from addresses.
    candidate_locations: tuple[str, ...] | None = None
    timezone_restrictions: tuple[str, ...] | None = None
    upstream_source: str | None = None
    upstream_external_id: str | None = None
    listing_url: str | None = None
    apply_url: str | None = None
    published_at: datetime | None = None
    published_at_precision: TimestampPrecision | None = None
    expires_at: datetime | None = None
    expires_at_precision: TimestampPrecision | None = None


@dataclass(frozen=True)
class RejectedRow:
    """A row rejected during parsing, with a safe reason (never row content)."""

    index: int
    reason: str


@dataclass(frozen=True)
class ObservationPage:
    """One validated page: accepted observations, rejected-row counts, continuation."""

    observations: list[SourceObservation] = field(default_factory=list)
    rejected: list[RejectedRow] = field(default_factory=list)
    # Opaque continuation position as supplied by the adapter; None = exhausted.
    next_position: str | None = None
    # M03B: complete-board snapshot declaration. Present only when the adapter
    # fetched the source's whole unfiltered public posting set and validated
    # the envelope (unique usable IDs, every row accounted for as listed /
    # unlisted / rejected). `raw_ids` is the RAW membership including
    # present-but-unlisted IDs; omission negatives are only accepted against
    # this validated coverage. A historical scope parameter such as
    # `snapshot=complete_board` declares intent alone.
    snapshot: BoardSnapshot | None = None


@dataclass(frozen=True)
class BoardSnapshot:
    """Validated whole-board membership of one complete-board source."""

    scope: str  # e.g. "complete_board"
    # All usable row IDs in the raw response (listed + unlisted), sorted.
    raw_ids: tuple[str, ...]
    # IDs positively present but unlisted (direct-link-only; never ingested).
    unlisted_ids: tuple[str, ...]
    # Schema drift observed while validating: e.g. "duplicate_id",
    # "wrong_tenant", "dropped_rows". Non-empty drift quarantines the snapshot
    # downstream.
    drift: tuple[str, ...] = ()
    # Rows present in the raw response but rejected during mapping. They keep
    # the snapshot from being trustworthy (drift "dropped_rows") even though
    # they never become observations.
    rejected_count: int = 0


ListingStatusValue = Literal["active", "closed", "unknown"]


@dataclass(frozen=True)
class StatusResult:
    """One ID's direct listing-status result (listing-level, ADR 0005)."""

    external_id: str
    status: ListingStatusValue
    # Provider-stated response time (e.g. Jobicy `checkedAt`), already
    # validated at the provider boundary.
    response_at: datetime | None
    # Reported HTTP cache age in seconds, when the provider supplies it.
    cache_age_seconds: float | None


@dataclass(frozen=True)
class StatusBatch:
    """A validated batch of direct listing-status results.

    The provider guarantees the exact requested ID set: no missing, extra or
    duplicate rows, valid enum values, and a response time inside the
    configured freshness budget at receipt.
    """

    results: tuple[StatusResult, ...]


@dataclass(frozen=True)
class SearchScope:
    """Query filters for one run. Run data only; never part of identity."""

    source_key: str
    params: dict[str, str] = field(default_factory=dict)


class FetchError(Exception):
    """A failed page fetch. `kind` is safe to log; messages never carry payloads."""

    kind: str = "fetch_error"

    def __init__(self, message: str, *, kind: str | None = None) -> None:
        super().__init__(message)
        if kind is not None:
            self.kind = kind


class TransportError(FetchError):
    """Transient network failure (timeout, connect error, 5xx). Retryable."""

    kind = "transport"


class ThrottledError(TransportError):
    """HTTP 429. Retryable; `retry_after` comes from the Retry-After header."""

    kind = "throttled"

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message, kind="throttled")
        self.retry_after = retry_after


class PermanentRequestError(FetchError):
    """Non-retryable request failure (4xx other than 429). Fails the page."""

    kind = "permanent_request"


class InvalidResponseError(FetchError):
    """The response envelope is invalid. Fails the page; not retried."""

    kind = "invalid_response"


class RunBudgetExceededError(FetchError):
    """The run budget was exhausted before a request could be sent.

    Raised by provider request pacing when the remaining run budget cannot
    cover the source's minimum request interval. Not retried; stops the run.
    """

    kind = "run_budget_exceeded"
