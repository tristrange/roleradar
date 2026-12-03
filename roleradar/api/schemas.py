"""Pydantic response models for the read API. Operator-facing strings and URIs
are data here, not code."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from roleradar.domain import DenmarkEligibility, WorkMode


class ProviderCredit(BaseModel):
    """Source attribution shown with every job: name and site link."""

    key: str
    name: str
    url: str


class OccurrenceOut(BaseModel):
    source: ProviderCredit
    external_id: str
    title: str
    employer_label: str | None
    location_text: str | None
    work_mode: WorkMode
    employment_type: str | None
    geography_text: str | None
    # Structured geography evidence stated explicitly by the provider.
    candidate_locations: list[str] | None
    timezone_restrictions: list[str] | None
    upstream_source: str | None
    upstream_external_id: str | None
    listing_url: str | None
    apply_url: str | None
    published_at: datetime | None
    published_at_precision: Literal["second", "day"] | None
    expires_at: datetime | None
    first_observed_at: datetime
    last_observed_at: datetime
    # M01 performs no explicit per-listing verification: always null.
    last_verified_at: datetime | None


class Job(BaseModel):
    id: int
    title: str
    employer_label: str | None
    location_text: str | None
    work_mode: WorkMode
    employment_type: str | None
    # Separate fact from work mode; unknown in M01.
    denmark_eligibility: DenmarkEligibility
    # Evidence behind the eligibility classification (deterministic classifier).
    eligibility_evidence: dict[str, object] | None
    # Raw geographic evidence from the source, uninterpreted.
    geography_text: str | None
    published_at: datetime | None
    expires_at: datetime | None
    # True when the provider expiry has elapsed. This says nothing about current
    # availability: an observed row has no implied current availability.
    provider_expiry_elapsed: bool | None
    created_at: datetime
    occurrences: list[OccurrenceOut]


class JobList(BaseModel):
    items: list[Job]
    limit: int
    offset: int
    total: int


class SourceCount(BaseModel):
    """Occurrence count for one source, with its attribution as data."""

    key: str
    name: str
    url: str
    occurrences: int


class CatalogSummary(BaseModel):
    """Read-side catalog counts for the dashboard header.

    `local_unresolved_area` counts onsite/hybrid vacancies whose raw location
    evidence does not match the configured area list: they are excluded from
    the local view but stay inspectable in the all view. `local_outside_area`
    is the subset of those that DO carry location/geography evidence (i.e.
    genuinely outside the area); the remainder have no location evidence at
    all and are labeled "unresolved" in the UI.
    """

    total_vacancies: int
    total_occurrences: int
    by_work_mode: dict[str, int]
    by_eligibility: dict[str, int]
    by_source: list[SourceCount]
    area_municipalities: list[str]
    local_unresolved_area: int
    local_outside_area: int


class IngestionRunOut(BaseModel):
    id: int
    source_key: str
    scope: dict[str, object]
    status: str
    outcome: str | None
    stop_reason: str | None
    started_at: datetime
    finished_at: datetime | None
    elapsed_ms: int | None
    max_pages: int
    page_size: int
    pages_committed: int
    rows_seen: int
    rows_rejected: int
    rows_inserted: int
    rows_updated: int
    retry_count: int
    failure_summary: str | None


class IngestionRunList(BaseModel):
    items: list[IngestionRunOut]
    limit: int = Field(ge=1)
    offset: int = Field(ge=0)
    total: int


class Health(BaseModel):
    status: str
