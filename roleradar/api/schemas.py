"""Pydantic response models for the read API. Operator-facing strings and URIs
are data here, not code."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from roleradar.domain import DenmarkEligibility, WorkMode
from roleradar.ingestion.embargo import EmbargoPersistence

# --- M07A personal vacancy review (ADR 0008) --------------------------------
# Personal decision state is read-only projection here; decisions are written
# only through the /review mutation endpoints with a server-issued basis.


class ProviderCredit(BaseModel):
    """Source attribution shown with every job: name and site link."""

    key: str
    name: str
    url: str


class AvailabilityOut(BaseModel):
    """Availability projection (ADR 0005, M03B).

    `state` distinguishes listing-level facts (provider_closed, provider_expired,
    missing, unlisted, recheck, stale) from confirmed canonical closure of the
    underlying vacancy (canonical_closed) and from fresh discovery states
    (verified_active / observed → vacancy state "active"). `reason` and
    `evidence_at` explain hidden or uncertain entries where retention permits.
    """

    state: str
    reason: str
    evidence_at: datetime | None
    # True when this entry qualifies for the normal discovery feed.
    discoverable: bool = False
    # Occurrence-level only: a direct status recheck is due.
    recheck_due: bool = False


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
    # Local receipt time of the latest direct status check, when one ran.
    last_verified_at: datetime | None
    # M03B occurrence-level availability (listing-level status vs discovery).
    availability: AvailabilityOut | None = None


class WorkplaceVerdictOut(BaseModel):
    """The shared workplace verdict (roleradar.catalog.workplace, M05A) attached
    to every list and detail row, with the contributing municipality, field and
    source when supported: `verdict` is "in_area" | "outside_area" |
    "unresolved". The frontend uses this instead of guessing from raw text."""

    verdict: Literal["in_area", "outside_area", "unresolved"]
    municipality: str | None = None
    field: str | None = None
    source_key: str | None = None
    evidence: str = ""


class RelevanceDimensionOut(BaseModel):
    """One M06A classified dimension (read-time only, never persisted).

    `value` is the classified signal, `rank` its position in the transparent
    ordering for this dimension, `evidence` the contributing field(s) with
    their literal matched term and source when provenance is available, and
    `unknown` marks absent/conflicting evidence (an abstention, never a
    confirmed incompatibility).
    """

    dimension: str  # occupation | seniority | employment | geography | technical
    value: str
    rank: int
    evidence: list[str] = []
    unknown: bool = False


class RelevanceOut(BaseModel):
    """M06A/M06A.1 read-time relevance explanation attached when `order=relevance`
    (catalog) or to transient live rows (M06A.1).

    Deterministic and reproducible at one clock: same projection + same
    rules version + same profile => same assessment. `sort_key` is the
    transparent lexicographic ordering key (per-dimension ranks, then the
    family tie-break, then -identity) — an ordering, NOT a score or a
    probability of employment/interview success. `role_match` is the
    occupational relevance label, presented separately from `suitability`
    (a qualitative tier describing the available signals and their gaps);
    `unknowns` lists the dimensions where evidence was absent or conflicting.
    `scope` says which population was assessed: "discoverable" (the
    qualifying discovery projection), "inspect" (all retention-visible
    occurrences) or "live" (a transient live result set).
    """

    rules_version: str
    profile_version: int
    profile_source: str  # "default" or "file" — which profile was used
    order: str = "relevance"
    scope: str = "discoverable"  # "discoverable" | "inspect" | "live"
    sort_key: list[int]
    role_match: str = "unknown"  # occupational relevance label (separate from suitability)
    suitability: str  # "strong" | "plausible" | "uncertain" | "low"
    uncertainty: str  # "low" | "medium" | "high"
    reasons: list[str] = []  # most important contributing evidence
    unknowns: list[str] = []  # dimensions with absent/conflicting evidence
    dimensions: list[RelevanceDimensionOut] = []


class Job(BaseModel):
    id: int
    # None only on a content-free handle (no lawful content survives, e.g.
    # after required erasure) — never an invented placeholder title.
    title: str | None
    employer_label: str | None
    location_text: str | None
    work_mode: WorkMode
    employment_type: str | None
    # Separate fact from work mode; unknown in M01.
    denmark_eligibility: DenmarkEligibility
    # Evidence behind the eligibility classification (deterministic classifier).
    eligibility_evidence: dict[str, object] | None
    # Which permitted occurrence won each resolved field (ADR 0004 provenance).
    field_provenance: dict[str, object] | None
    # Raw geographic evidence from the source, uninterpreted.
    geography_text: str | None
    # M05A: the typed workplace verdict for the presented projection (None only
    # on a content-free handle). List and detail share this verdict.
    workplace: WorkplaceVerdictOut | None = None
    published_at: datetime | None
    # Precision of the canonical publication stamp: "day" means the source
    # gave a date without a time — it must not read as a precise midnight UTC
    # instant.
    published_at_precision: Literal["second", "day"] | None
    expires_at: datetime | None
    # True when the provider expiry has elapsed. This says nothing about current
    # availability: an observed row has no implied current availability.
    provider_expiry_elapsed: bool | None
    # Handle state (ADR 0004): "active", or "content_free" when no lawful
    # source content survives (explicit unavailable result, no invented title).
    state: str = "active"
    # Canonical first discovery: earliest RoleRadar first observation among
    # members; separate from handle creation time.
    first_discovered_at: datetime | None = None
    # Set when this response was served through a resolvable old handle alias.
    resolved_from: int | None = None
    created_at: datetime
    occurrences: list[OccurrenceOut]
    # M03B canonical availability projection for this vacancy (one clock per
    # response). "active" = discoverable; anything else is out of the normal
    # discovery feed and inspectable with reason + evidence time.
    availability: AvailabilityOut | None = None
    # M06A read-time relevance explanation; present only when the request
    # asked for order=relevance. Computed from the presented (retention-
    # visible, qualifying) occurrences only; never persisted.
    relevance: RelevanceOut | None = None
    # M07A (ADR 0008): the personal review state of this vacancy's resolved
    # group: "unreviewed" | "saved" | "dismissed" | "conflict", or None when the
    # response is a content-free / ambiguous handle that keeps the existing
    # catalog contract (managed through Review).
    personal_state: str | None = None
    # M07A: a bounded opaque server-issued action basis, present only on
    # retained rows that can take a decision. Bound to the exact requested
    # handle, the resolved identity context and the affected decision set.
    action_basis: str | None = None


class JobList(BaseModel):
    items: list[Job]
    limit: int
    offset: int
    total: int
    # The availability mode this list was computed in: "discoverable" (normal
    # discovery feed) or "inspect" (all retained entries, labelled). Independent
    # of the geographic view.
    availability: str = "discoverable"
    # The ordering this list was computed in: "newest" (default, newest-ID-
    # first, the operational recency proxy) or "relevance" (M06A opt-in
    # deterministic relevance order, computed before pagination).
    order: str = "newest"


class SourceCount(BaseModel):
    """Occurrence count for one source, with its attribution as data."""

    key: str
    name: str
    url: str
    occurrences: int


class CatalogSummary(BaseModel):
    """Read-side catalog counts for the dashboard header.

    The `local_*` counts are derived (M06A.1) from the SAME unfiltered
    discoverable population and read clock as the local feed, using the
    shared workplace assessment (roleradar.catalog.workplace), over non-remote
    (onsite/hybrid/unknown-mode) vacancies:

    - `local_discoverable_in_area`: supported workplace matches a configured
      area entry (onsite/hybrid);
    - `local_discoverable_in_area_mode_unknown`: the explicit unknown-mode
      subset of the in-area population;
    - `local_discoverable_outside_area`: supported workplace evidence exists
      but matches no configured area entry (supported outside-area
      workplaces);
    - `local_discoverable_unresolved`: no supported workplace evidence at
      all (candidate restrictions, broad search regions and bare "Remote"
      supply no local workplace).

    `total_vacancies`, `total_occurrences`, `by_work_mode`, `by_eligibility`
    and `by_source` are raw INVENTORY counters (all retained rows, not
    availability-filtered) — labelled by `inventory_scope`.
    """

    total_vacancies: int
    total_occurrences: int
    by_work_mode: dict[str, int]
    by_eligibility: dict[str, int]
    by_source: list[SourceCount]
    area_municipalities: list[str]
    local_discoverable_in_area: int
    local_discoverable_in_area_mode_unknown: int
    local_discoverable_outside_area: int
    local_discoverable_unresolved: int
    inventory_scope: str = "all retained vacancies/occurrences (not availability-filtered)"
    # M03B availability-aware counts (one clock at `availability_now`), clearly
    # labelled: `by_availability` counts ACTIVE handles per projected state and
    # `discoverable_vacancies` is the size of the normal discovery feed.
    by_availability: dict[str, int] = {}
    discoverable_vacancies: int = 0
    availability_now: datetime | None = None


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
    # M03B lifecycle counters, separate from discovery-run denominators.
    status_batches: int = 0
    status_ids_checked: int = 0
    status_failures: int = 0


class IngestionRunList(BaseModel):
    items: list[IngestionRunOut]
    limit: int = Field(ge=1)
    offset: int = Field(ge=0)
    total: int


class SourceRetention(BaseModel):
    """Retention state for one source (removal policies from docs/SOURCES.md)."""

    remove_expired: bool
    removals: int
    last_removal_at: datetime | None


class SourceHealth(BaseModel):
    """Per-source operational health projection (M02D `GET /sources`).

    Distinguishes the latest attempted run from the last successful one, and
    publication/first-discovery/last-observation/verification stay separate
    facts on the occurrences themselves. `failure_summary` values are
    sanitized (error kind and safe reason only). Never-run sources appear with
    nulls and `eligible_now=true`.
    """

    key: str
    kind: str
    display_name: str
    site_url: str
    enabled: bool
    scopes: list[str]
    min_run_interval_seconds: float
    min_request_interval_seconds: float
    max_requests_in_window: int
    request_window_seconds: float
    last_run: IngestionRunOut | None
    last_success: IngestionRunOut | None
    last_scope: str | None
    run_totals: dict[str, int]
    occurrences: int
    vacancies: int
    newest_observed_at: datetime | None
    freshness_seconds: float | None
    next_eligible_at: datetime | None
    eligible_now: bool
    retention: SourceRetention
    # M03B: occurrences of this source currently due for a direct status recheck.
    recheck_due: int = 0


class SourceHealthList(BaseModel):
    items: list[SourceHealth]
    now: datetime


class Health(BaseModel):
    status: str


class Ready(BaseModel):
    """M09A.2 coarse readiness (process + bounded database check).

    `release` is a non-secret release identifier: `<version>+<assets digest>`
    when a built frontend is served (so M09B can detect frontend updates even
    when the package version is unchanged), the plain version or the
    ROLERADAR_RELEASE override otherwise; `assets` is the bare build digest.
    `schema_revision` is the installed Alembic revision. While the database
    check fails the endpoint answers 503 `unavailable`.
    """

    status: str
    release: str | None = None
    assets: str | None = None
    schema_revision: str | None = None


# --- M04E mode-C live lookup (ADR 0007 C) -----------------------------------
# Transient, user-initiated lookup responses. Served with
# `Cache-Control: no-store`; results live only in the client's component
# state and are never persisted by the backend.


class LiveBoardOut(BaseModel):
    """One reviewed, allowlisted live board (server-resolved list config)."""

    key: str
    display_name: str
    site_url: str


class LiveBoardList(BaseModel):
    items: list[LiveBoardOut]


class LiveLookupRequest(BaseModel):
    """The lookup click: only a source KEY — never a URL. The endpoint is
    resolved server-side from the registry-validated configuration."""

    source: str = Field(min_length=1, max_length=50, pattern=r"^[a-z0-9][a-z0-9-]{0,49}$")


class LiveLookupItem(BaseModel):
    """One transient live result row (allowed display fields only; links are
    offered only when validated as original typed posting/apply URLs).

    M06A.1: `ordinal` is the session-local row key assigned from the
    normalized response order (never a canonical vacancy ID), and
    `relevance` is the read-time deterministic assessment of the already
    permitted metadata — transient, never persisted."""

    title: str
    employer_label: str | None
    location_text: str | None
    geography_text: str | None
    work_mode: WorkMode
    employment_type: str | None
    listing_url: str | None
    apply_url: str | None
    ordinal: int = 0
    relevance: RelevanceOut | None = None


class LiveLookupResult(BaseModel):
    """One bounded lookup outcome.

    `status`: "ok" (page fetched with accepted rows), "empty" (a VALIDATED
    response with zero raw postings), "all_rejected" (raw rows returned, every
    row rejected), "error" (sanitized `error_kind` only — never messages,
    payloads, IDs or raw exceptions), "cooldown" (pacing or provider embargo;
    zero dispatch; sanitized `retry_after_seconds`), "busy" (another writer
    holds the shared lock).

    `dispatched` is a COMPATIBILITY flag meaning "at least one physical
    attempt was ACCOUNTED for (charged to the shared request ledger)"; False
    for refusals that sent zero requests (cooldown, busy, and the error kinds
    `accounting_unavailable` / `binding_conflict`). `accounted_attempts`
    (ledger-charged physical attempts), `http_requests` (physical requests
    observed at the transport) and `tool_calls` (logical MCP tool calls) are
    reported separately from it.
    """

    status: Literal["ok", "empty", "all_rejected", "error", "cooldown", "busy"]
    source: ProviderCredit
    looked_up_at: datetime | None
    items: list[LiveLookupItem] = []
    rows_returned: int = 0
    rejected_count: int = 0
    # True when the single page hit the requested row limit (a capped,
    # bounded result — never a certificate of complete traversal).
    bounded: bool = False
    error_kind: str | None = None
    retry_after_seconds: float | None = None
    # True = at least one physical attempt was accounted for (charged);
    # False = refused before dispatch with zero requests.
    dispatched: bool = False
    # Request accounting, reported separately: ledger-charged attempts,
    # observed physical HTTP requests, logical MCP tool calls.
    accounted_attempts: int = 0
    http_requests: int = 0
    tool_calls: int = 0
    # How a recorded provider embargo was persisted: "durable" (database row,
    # restart-safe), "recovery_marker" (fail-closed marker on disk, still
    # restart-safe), "unresolved" (no durable storage worked — in-process
    # fail-closed only, NOT restart-safe, intervention required), or None.
    embargo_persistence: EmbargoPersistence | None = None


# --- M04F Careers Denmark live search (ADR 0007 C, source-specific action) ---
# Same transient rules as the board lookup: no-store, component state only.


class LiveSearchSourceOut(BaseModel):
    """One reviewed, allowlisted live SEARCH source (server-resolved)."""

    key: str
    display_name: str
    site_url: str


class LiveSearchSourceList(BaseModel):
    items: list[LiveSearchSourceOut]


class LiveSearchRequest(BaseModel):
    """One user-initiated search. Only a source KEY (never a URL); the query
    is sent to the provider only when this action is submitted."""

    source: str = Field(min_length=1, max_length=50, pattern=r"^[a-z0-9][a-z0-9-]{0,49}$")
    # Trimmed Danish or English job-keyword term, 1-120 characters.
    query: str = Field(min_length=1, max_length=120)
    area: Literal["copenhagen", "denmark"] = "copenhagen"
    pages: int = Field(default=1, ge=1, le=2)


class LiveSearchItem(BaseModel):
    """One transient live search row: allowed display fields only, upstream
    source credit, upstream posting date (separate from the observation
    time) and only validated actionable original HTTPS listing links
    (`original_url` is listing evidence, not automatically an application URL:
    `apply_url` stays absent without separate supported application-link
    evidence). Work mode / Denmark eligibility / seniority stay unknown when
    the source gives no evidence.

    M06A.1: `ordinal` is the session-local row key assigned from the
    normalized response order across accepted pages (never a canonical
    vacancy ID), and `relevance` is the transient read-time assessment."""

    title: str
    employer_label: str | None
    upstream_source: str | None
    location_text: str | None
    work_mode: WorkMode
    employment_type: str | None
    published_at: datetime | None
    listing_url: str | None
    apply_url: str | None
    # "area" | "denmark" | "unresolved"
    area_label: str
    ordinal: int = 0
    relevance: RelevanceOut | None = None


class LiveSearchResult(BaseModel):
    """One bounded search outcome.

    `status`: "ok", "partial" (accepted rows plus rejected/duplicate/filtered
    rows), "empty" (validated response with ZERO raw postings),
    "all_rejected" (raw rows returned, every row rejected), "filtered_empty"
    (rows accepted but the owner's local area filter displayed none), "error",
    "cooldown", "busy".

    Request accounting is reported separately: `accounted_attempts` (physical
    attempts charged to the shared ledger, including MCP initialization, the
    initialized notification and each tool POST), `http_requests` (physical
    requests observed at the transport) and `tool_calls` (logical
    `search_jobs` invocations). `dispatched` is the compatibility flag
    "at least one attempt was accounted for"."""

    status: Literal[
        "ok", "partial", "empty", "all_rejected", "filtered_empty", "error", "cooldown", "busy"
    ]
    source: ProviderCredit
    looked_up_at: datetime | None
    items: list[LiveSearchItem] = []
    raw_rows: int = 0
    rows_returned: int = 0
    rejected_count: int = 0
    duplicate_count: int = 0
    filtered_count: int = 0
    pages_fetched: int = 0
    capped: bool = False
    later_page_failed: bool = False
    stop_reason: str | None = None
    error_kind: str | None = None
    retry_after_seconds: float | None = None
    accounted_attempts: int = 0
    http_requests: int = 0
    tool_calls: int = 0
    dispatched: bool = False
    # How a recorded provider embargo was persisted — see LiveLookupResult.
    embargo_persistence: EmbargoPersistence | None = None


# --- M07A /review API (ADR 0008) ---------------------------------------------
# Review reads project personal decisions; review writes go through the
# mutation endpoints below with a server-issued opaque basis or undo receipt.
# Review-bearing responses are served `Cache-Control: no-store`.

ReviewTab = Literal["saved", "dismissed", "conflicts"]
ReviewState = Literal["saved", "dismissed", "unreviewed"]


class ReviewCounts(BaseModel):
    """All three unfiltered Review counts at one clock and snapshot, labelled
    as Review counts: each resolved canonical vacancy once, each unresolved
    (reference-only/suspended) decision once in its original tab, and each
    conflicting canonical group once in `conflicts` (outside the other two).
    They cover all personal decisions regardless of Browse filters, geography,
    date and order."""

    saved: int
    dismissed: int
    conflicts: int


class ReviewConflictOut(BaseModel):
    """The two disagreeing states of a conflicted canonical group, with their
    decision times. Neither timestamp nor handle age picks a winner."""

    states: list[str]
    decided_at: list[datetime]


class ReviewPersonalOut(BaseModel):
    """Personal block of one Review row."""

    state: str  # "saved" | "dismissed" | "conflict"
    decision_ids: list[int]
    # Latest contributing decision time (the row's sort key).
    decided_at: datetime
    conflict: ReviewConflictOut | None = None
    # Opaque action basis for the row's Restore / Restore-both action.
    basis: str | None = None


class ReviewReferenceOut(BaseModel):
    """The local reference of an unresolved / reference-only decision: the
    original requested handle plus the resolution label. No catalog fields, no
    evidence, no guessed destination."""

    vacancy_id: int
    resolution: (
        str  # "Details unavailable" | "Reference needs review" | "Awaiting retention cleanup"
    )
    reason: str


class ReviewVacancyRow(BaseModel):
    """One resolved canonical vacancy in Review, presented with the retained
    inspection presentation (lawful occurrences, provenance, link checks)."""

    kind: Literal["vacancy"] = "vacancy"
    job: Job
    personal: ReviewPersonalOut


class ReviewReferenceRow(BaseModel):
    """One reference-only / unresolved decision, kept in the tab of its
    original decision with the action date and a Restore action."""

    kind: Literal["reference"] = "reference"
    decision_id: int
    state: str  # "saved" | "dismissed"
    decided_at: datetime
    reference: ReviewReferenceOut
    basis: str


class ReviewList(BaseModel):
    items: list[Annotated[ReviewVacancyRow | ReviewReferenceRow, Field(discriminator="kind")]]
    tab: ReviewTab = "saved"
    limit: int
    offset: int
    total: int  # total rows of the requested tab (unfiltered counts are in `counts`)
    counts: ReviewCounts
    now: datetime


class VacancyActionRequest(BaseModel):
    """PUT /review/vacancies/{job_id}: a requested state plus the opaque action
    basis issued by a read. `unreviewed` clears the resolved group (including an
    explicit conflict restore); switching between saved and dismissed requires
    a restore first."""

    state: ReviewState
    basis: str = Field(min_length=1, max_length=8192)


class DecisionActionRequest(BaseModel):
    """PUT /review/decisions/{decision_id}: only an unreviewed clear of a
    currently reference-only decision. It cannot change an association or
    clear a newly resolved group."""

    state: Literal["unreviewed"]
    basis: str = Field(min_length=1, max_length=8192)


class UndoRequest(BaseModel):
    """POST /review/undo: one opaque undo receipt issued by the last committed
    review change (kept in the local API process only, ten-minute maximum
    life — never in browser storage, the URL or the database)."""

    receipt: str = Field(min_length=1, max_length=256)


class ReviewActionResult(BaseModel):
    ok: bool = True
    # False for a desired-state repeat / repeated undo (no write happened).
    changed: bool
    target: dict[str, object]  # {"kind": "vacancy"|"decision", "id": int}
    # Resulting personal state of the target ("unreviewed" after a restore).
    state: str
    decision_id: int | None = None  # the created decision, for a create action
    decided_at: datetime | None = None
    # Opaque undo receipt for a committed change (replaced by the next one).
    undo_receipt: str | None = None
