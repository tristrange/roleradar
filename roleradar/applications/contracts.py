"""Typed wire contracts for the M07B application workspace (task 01, ADR 0010).

Pydantic models defining every payload the HTTP surface (task 06) accepts and
returns, and that the TypeScript mirror
(`frontend/src/applications/contracts.ts`) reproduces field-for-field. Input
models are STRICT and BOUNDED: extra fields are forbidden, strings carry
explicit max lengths, and collections carry explicit size caps. Error shapes
are redacted — a code and a static message, never an echo of input.

Field-spelling ownership: this module owns the exact JSON field names for the
whole M07B surface. Downstream tasks must not rename them.

Conventions:
- Instants are UTC ISO-8601 datetimes; `reminder_date` and fact start/end
  dates are date-only (`YYYY-MM-DD`) and carry no time or notification.
- `revision` fields are optimistic-concurrency tokens: a write whose
  `revision` does not match the current stored revision fails with
  `stale_revision` and changes nothing.
- `basis` fields are opaque server-issued tokens (the M07A HMAC pattern,
  `roleradar.catalog.decisions.issue_basis`): the client never interprets or
  constructs them, and mutation input is never trusted for vacancy identity,
  availability or display text.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from roleradar.models import ApplicationStatus, DraftProgress

# --- Bounded input limits (owned here; enforced on every input model) -------
MAX_TEXT = 5000  # notes, summary, evidence, cv/letter text
MAX_LINE = 500  # display name, role, organization, contact lines
MAX_FACTS = 100  # education / experience entries per profile
MAX_SKILLS = 200  # skill entries per profile or per experience fact
MAX_SKILL_LEN = 80
MAX_SELECTED = 100  # selected fact IDs per draft
MAX_LIST_LIMIT = 50  # bounded list page size
MAX_BASIS = 8192  # opaque basis token length (matches M07A)

# --- Typed error codes (redacted; never carry payloads) ----------------------
# HTTP mapping is owned by task 06; the codes are frozen here.
ErrorCode = Literal[
    "not_found",  # 404 — unknown application or profile target
    "stale_revision",  # 409 — optimistic revision mismatch
    "stale_target",  # 409 — captured identity no longer resolves as issued
    "stale_basis",  # 409 — basis invalid, superseded or wrong target
    "invalid_transition",  # 409 — status transition not allowed
    "conflict",  # 409 — create would duplicate; resume the existing record
    "ambiguous_target",  # 409 — handle cannot be resolved unambiguously
    "writer_busy",  # 503 — another catalog writer holds the lock
    "unavailable",  # 503 — infrastructure unavailable
    "validation_error",  # 422 — bounded input validation failed (sanitized)
]


class ApplicationErrorBody(BaseModel):
    """The sanitized error envelope. `message` is a static string per code;
    it never contains user input, provider content, document text, notes,
    tokens or database details."""

    model_config = ConfigDict(extra="forbid")

    error: ErrorCode
    message: str = Field(min_length=1, max_length=300)


# --- Career profile (singleton, revisioned) ---------------------------------


class EducationFactInput(BaseModel):
    """A client-sent education entry. `fact_id` is null for a NEW entry (the
    server assigns a stable ID); an existing entry must present its current
    `fact_id` so edits and reorders keep stable identity."""

    model_config = ConfigDict(extra="forbid")

    fact_id: str | None = Field(default=None, min_length=1, max_length=64)
    institution: str = Field(min_length=1, max_length=MAX_LINE)
    credential: str | None = Field(default=None, max_length=MAX_LINE)
    start_date: date | None = None  # date-only
    end_date: date | None = None  # date-only; null = ongoing
    note: str | None = Field(default=None, max_length=MAX_TEXT)


class EducationFact(BaseModel):
    """A stored education entry with its server-assigned stable `fact_id`."""

    model_config = ConfigDict(extra="forbid")

    fact_id: str = Field(min_length=1, max_length=64)
    institution: str = Field(min_length=1, max_length=MAX_LINE)
    credential: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    note: str | None = None


class ExperienceFactInput(BaseModel):
    """A client-sent experience entry (same stable-ID rule as education)."""

    model_config = ConfigDict(extra="forbid")

    fact_id: str | None = Field(default=None, min_length=1, max_length=64)
    role: str = Field(min_length=1, max_length=MAX_LINE)
    organization: str | None = Field(default=None, max_length=MAX_LINE)
    start_date: date | None = None
    end_date: date | None = None
    skills: list[str] = Field(default_factory=list, max_length=MAX_SKILLS)
    cv_line: str | None = Field(default=None, max_length=MAX_TEXT)
    evidence: str | None = Field(default=None, max_length=MAX_TEXT)


class ExperienceFact(BaseModel):
    """A stored experience entry with its server-assigned stable `fact_id`."""

    model_config = ConfigDict(extra="forbid")

    fact_id: str = Field(min_length=1, max_length=64)
    role: str = Field(min_length=1, max_length=MAX_LINE)
    organization: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    skills: list[str] = Field(default_factory=list, max_length=MAX_SKILLS)
    cv_line: str | None = None
    evidence: str | None = None


class CareerProfileOut(BaseModel):
    """GET /career-profile response. A genuine empty profile is valid: all
    content fields null/empty with a live `revision`."""

    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1)
    display_name: str | None = None
    contact_email: str | None = None
    contact_phone: str | None = None
    summary: str | None = None
    education: list[EducationFact] = Field(default_factory=list, max_length=MAX_FACTS)
    experience: list[ExperienceFact] = Field(default_factory=list, max_length=MAX_FACTS)
    skills: list[str] = Field(default_factory=list, max_length=MAX_SKILLS)
    updated_at: datetime
    cleared_at: datetime | None = None


class CareerProfilePut(BaseModel):
    """PUT /career-profile body: a full-document revisioned write.

    `revision` must match the current stored revision (optimistic check).
    `confirmed_clear` is the EXPLICIT confirmed clear: when true the server
    nulls every content field and sets `cleared_at` in the same revisioned
    write; drafts keep their independent snapshots (disclosed to the owner).
    When true, all other content fields must be absent/empty.
    """

    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1)
    display_name: str | None = Field(default=None, max_length=MAX_LINE)
    contact_email: str | None = Field(default=None, max_length=MAX_LINE)
    contact_phone: str | None = Field(default=None, max_length=MAX_LINE)
    summary: str | None = Field(default=None, max_length=MAX_TEXT)
    education: list[EducationFactInput] = Field(default_factory=list, max_length=MAX_FACTS)
    experience: list[ExperienceFactInput] = Field(default_factory=list, max_length=MAX_FACTS)
    skills: list[str] = Field(default_factory=list, max_length=MAX_SKILLS)
    confirmed_clear: bool = False


# --- Evidence snapshot (draft-owned independent copy) ------------------------


class ProfileFactSnapshot(BaseModel):
    """One user-authored profile fact COPIED into a draft's evidence snapshot
    at a validated profile revision. Contains ONLY profile fact content —
    never a catalog field (no title, employer, URL, provider ID or inferred
    skill). `kind` discriminates the fact shape."""

    model_config = ConfigDict(extra="forbid")

    fact_id: str = Field(min_length=1, max_length=64)
    kind: Literal["experience", "education", "skill"]
    # Experience / education content (owner-authored):
    role: str | None = Field(default=None, max_length=MAX_LINE)
    organization: str | None = Field(default=None, max_length=MAX_LINE)
    institution: str | None = Field(default=None, max_length=MAX_LINE)
    credential: str | None = Field(default=None, max_length=MAX_LINE)
    start_date: date | None = None
    end_date: date | None = None
    skills: list[str] = Field(default_factory=list, max_length=MAX_SKILLS)
    cv_line: str | None = Field(default=None, max_length=MAX_TEXT)
    evidence: str | None = Field(default=None, max_length=MAX_TEXT)
    note: str | None = Field(default=None, max_length=MAX_TEXT)
    # Skill content:
    skill: str | None = Field(default=None, max_length=MAX_SKILL_LEN)


class SnapshotOut(BaseModel):
    """The draft's evidence snapshot as served: the captured facts, the
    profile revision validated at capture, and the capture instant."""

    model_config = ConfigDict(extra="forbid")

    profile_revision: int = Field(ge=1)
    captured_at: datetime
    facts: list[ProfileFactSnapshot] = Field(default_factory=list, max_length=MAX_SELECTED)


class FactOverride(BaseModel):
    """One owner override of a snapshotted fact, keyed by stable `fact_id`.
    Only owner-authored presentation fields can be overridden; inclusion is
    explicit. The snapshot itself is never mutated."""

    model_config = ConfigDict(extra="forbid")

    included: bool = True
    cv_line: str | None = Field(default=None, max_length=MAX_TEXT)
    evidence: str | None = Field(default=None, max_length=MAX_TEXT)


# --- Draft (revisioned, editable only while status = preparing) --------------


class DraftOut(BaseModel):
    """The draft as served inside an application detail. When the application
    is submitted this is the FROZEN submitted snapshot (read-only)."""

    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1)
    snapshot: SnapshotOut | None = None
    overrides: dict[str, FactOverride] = Field(default_factory=dict)
    selected_order: list[str] = Field(default_factory=list, max_length=MAX_SELECTED)
    cv_text: str | None = None
    letter_text: str | None = None
    letter_template: str | None = Field(default=None, max_length=50)
    progress: DraftProgress | None = None
    updated_at: datetime
    # True once the application left `preparing`: the draft is the submitted
    # snapshot and rejects further edits (never regressed to editable).
    frozen: bool = False


class DraftPut(BaseModel):
    """The editable draft fields of PUT /applications/{id}. Every field is
    optional; omitted fields keep their current value. `revision` is the
    APPLICATION revision (one token for the whole aggregate).

    `capture_profile_revision` + `capture_fact_ids` perform a deliberate
    evidence capture: the server validates the given profile revision against
    the CURRENT profile and copies exactly those facts (by stable ID) into a
    fresh snapshot — one snapshot per draft, replacing any prior snapshot.
    Omitting both leaves the existing snapshot untouched.
    """

    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1)
    overrides: dict[str, FactOverride] | None = None
    selected_order: list[str] | None = Field(default=None, max_length=MAX_SELECTED)
    cv_text: str | None = Field(default=None, max_length=MAX_TEXT)
    letter_text: str | None = Field(default=None, max_length=MAX_TEXT)
    letter_template: str | None = Field(default=None, max_length=50)
    progress: DraftProgress | None = None
    capture_profile_revision: int | None = Field(default=None, ge=1)
    capture_fact_ids: list[str] | None = Field(default=None, max_length=MAX_SELECTED)


# --- Target identity (read projection; never client-supplied) ----------------

# The resolution state of an application's captured target, projected at read
# time by the IdentityPort (task 04). Mutation input NEVER sets these.
TargetIdentityState = Literal[
    "resolved",  # anchor survives; resolves to a current canonical vacancy
    "unlinked",  # anchor erased / handle content-free: private record, no content
    "stale",  # issued basis no longer matches the current identity
    "ambiguous",  # handle cannot be resolved unambiguously
    "unavailable",  # withheld (private exclusion / retention-hidden)
    "missing",  # handle unknown to the catalog
    "conflict",  # several applications now resolve to one current target
]


class TargetIdentityOut(BaseModel):
    """The current identity projection of an application's target, served by
    GET /applications/{id} (and used to issue a fresh basis). Contains only
    local IDs and state — never provider content. `basis` is a fresh
    server-issued token for the NEXT mutation; null when the target cannot
    currently take a write."""

    model_config = ConfigDict(extra="forbid")

    state: TargetIdentityState
    target_handle: int  # the originally requested handle (opaque local ID)
    current_vacancy_id: int | None = None  # resolved canonical ID when resolved
    anchor_occurrence_id: int | None = None  # captured anchor while it survives
    reason: str = Field(default="", max_length=300)  # static reason per state
    basis: str | None = Field(default=None, max_length=MAX_BASIS)


# --- Application aggregate ----------------------------------------------------


class StatusEventOut(BaseModel):
    """One append-only status history entry (UTC, deterministic order)."""

    model_config = ConfigDict(extra="forbid")

    from_status: ApplicationStatus | None = None  # null on the creation event
    to_status: ApplicationStatus
    recorded_at: datetime


class ApplicationListItem(BaseModel):
    """One bounded list row. NEVER includes the full CV/letter text or the
    evidence snapshot — list responses stay minimal (draft presence and
    progress only)."""

    model_config = ConfigDict(extra="forbid")

    id: int
    revision: int = Field(ge=1)
    status: ApplicationStatus
    status_updated_at: datetime
    identity_state: TargetIdentityState
    has_draft: bool
    progress: DraftProgress | None = None
    notes_present: bool  # True when notes exist, never the notes text itself
    reminder_date: date | None = None
    updated_at: datetime


class ApplicationListOut(BaseModel):
    """GET /applications response: a bounded, deterministically ordered page
    (newest activity first, stable ID tie-break) plus filtered counts."""

    model_config = ConfigDict(extra="forbid")

    items: list[ApplicationListItem] = Field(max_length=MAX_LIST_LIMIT)
    total: int = Field(ge=0)
    limit: int = Field(ge=1, le=MAX_LIST_LIMIT)
    offset: int = Field(ge=0)
    # Counts per status over the whole filtered set (not just this page).
    counts: dict[str, int] = Field(default_factory=dict)


class ApplicationListQuery(BaseModel):
    """GET /applications query parameters (bounded)."""

    model_config = ConfigDict(extra="forbid")

    status: ApplicationStatus | None = None
    limit: int = Field(default=20, ge=1, le=MAX_LIST_LIMIT)
    offset: int = Field(default=0, ge=0)


class ApplicationDetail(BaseModel):
    """GET /applications/{id} response and the return shape of every
    mutation. Carries the full draft (or frozen submitted snapshot), the
    append-only status history, and the current target identity projection
    with a fresh basis for the next write."""

    model_config = ConfigDict(extra="forbid")

    id: int
    revision: int = Field(ge=1)
    status: ApplicationStatus
    status_updated_at: datetime
    identity: TargetIdentityOut
    notes: str | None = None
    reminder_date: date | None = None
    draft: DraftOut | None = None
    history: list[StatusEventOut] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


# --- Mutation bodies -----------------------------------------------------------


class CreateApplicationRequest(BaseModel):
    """POST /applications body: create or resume for a requested retained
    handle. `target_handle` is the retained vacancy handle the owner acted
    on; `basis` is the fresh server-issued creation basis for that exact
    handle (from the IdentityPort). The server re-resolves the handle under
    the writer lock — client input is never trusted for vacancy identity,
    availability or display text. When an application already resolves to the
    same unambiguous current target, the existing record is RESUMED (returned)
    rather than duplicated; an ambiguous resume answers `conflict`."""

    model_config = ConfigDict(extra="forbid")

    target_handle: int = Field(ge=1)
    basis: str = Field(min_length=1, max_length=MAX_BASIS)


class UpdateApplicationRequest(BaseModel):
    """PUT /applications/{id} body: editable fields only. `revision` is the
    optimistic token. `notes` and `reminder_date` are editable in EVERY
    status; `draft` is accepted only while status = preparing (a submitted
    snapshot is never regressed). No identity, status or catalog field is
    accepted here."""

    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1)
    notes: str | None = Field(default=None, max_length=MAX_TEXT)
    reminder_date: date | None = None  # date-only; no notifications
    draft: DraftPut | None = None


class StatusTransitionRequest(BaseModel):
    """POST /applications/{id}/status body.

    `to_status` is the requested new status. preparing -> applied requires
    `confirm_submit: true` (explicit owner confirmation) and a fresh `basis`
    revalidating the exact current target. Corrections among submitted
    statuses are explicit and append one history event; repeating the current
    status is an idempotent no-op (no duplicate event). Any transition back to
    `preparing` is refused (`invalid_transition`).
    """

    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1)
    to_status: ApplicationStatus
    basis: str = Field(min_length=1, max_length=MAX_BASIS)
    confirm_submit: bool = False


class DeleteApplicationRequest(BaseModel):
    """POST /applications/{id}/delete body. Deletion of the owner's own record
    is always possible; `confirm: true` is the explicit precondition and
    `revision` the optimistic token. Deleting removes the record, its draft
    and its history — and never touches the catalog or any other record."""

    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1)
    confirm: bool = False


class DeleteResult(BaseModel):
    """POST /applications/{id}/delete response."""

    model_config = ConfigDict(extra="forbid")

    deleted: bool
    id: int
