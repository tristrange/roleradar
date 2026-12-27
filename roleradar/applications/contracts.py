"""Typed wire contracts for the M07B application workspace (task 01, ADR 0010).

Pydantic models defining every payload the HTTP surface (task 06) accepts and
returns, and that the TypeScript mirror
(`frontend/src/applications/contracts.ts`) reproduces field-for-field. Input
models are STRICT and BOUNDED: extra fields are forbidden, booleans and IDs
are strict-typed (no coercion from "yes"/true/0), date-only fields are
validated ISO `YYYY-MM-DD` strings, strings carry explicit max lengths, and
collections carry explicit size caps. Error shapes are redacted — a code and
a static message, never an echo of input.

Field-spelling ownership: this module owns the exact JSON field names for the
whole M07B surface. Downstream tasks must not rename them.

Conventions:
- Instants are UTC ISO-8601 datetimes; `reminder_date` and fact start/end
  dates are date-only (`YYYY-MM-DD`) strings and carry no time or notification.
- `revision` fields are strict positive-int optimistic-concurrency tokens: a
  write whose `revision` does not match the current stored revision fails with
  `stale_revision` and changes nothing.
- `basis` fields are opaque server-issued tokens (the M07A HMAC pattern,
  `roleradar.catalog.decisions.issue_basis`): the client never interprets or
  constructs them, and mutation input is never trusted for vacancy identity,
  availability or display text. A basis is REQUIRED only for the FIRST
  submission (preparing -> applied); corrections among submitted statuses use
  the application revision alone, even after source loss.
- Request byte budget: every mutation body must fit `MAX_REQUEST_BYTES`
  (16 KiB, matching the loopback and private guards in roleradar/api). The
  client preflights the UTF-8 encoded size before sending; the server rejects
  oversized bodies with `validation_error` before parsing. A large profile can
  exceed this budget — see MAX_REQUEST_BYTES for the documented behavior.

Structural validation (this module, Pydantic) is distinct from service checks
(task 05): structural rules reject malformed input with `validation_error`;
service checks (e.g. "a populated profile cannot be emptied without
confirmed_clear", "a submitted snapshot cannot be edited") are documented on
the relevant model and enforced by the service under the writer lock.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    field_validator,
    model_validator,
)

from roleradar.models import ApplicationStatus, DraftProgress

# --- Bounded input limits (owned here; enforced on every input model) -------
MAX_TEXT = 5000  # notes, summary, evidence, cv/letter text
MAX_LINE = 500  # display name, role, organization, contact lines
MAX_FACTS = 100  # education / experience / skill entries per profile
MAX_SKILLS = 200  # skill entries per profile or per experience fact
MAX_SKILL_LEN = 80  # individual skill name length
MAX_SELECTED = 100  # selected fact IDs per draft
MAX_LIST_LIMIT = 50  # bounded list page size
MAX_BASIS = 8192  # opaque basis token length (matches M07A)
MAX_OVERRIDES = 100  # per-fact override entries per draft
MAX_HISTORY = 200  # status history entries served per detail

# Request byte budget (UTF-8 encoded body). Matches MAX_REVIEW_BODY_BYTES in
# roleradar/api/app.py and MAX_PRIVATE_BODY_BYTES in roleradar/api/private.py
# (16 KiB). The client MUST preflight len(body.encode("utf-8")) <= this before
# sending; the server rejects larger bodies with `validation_error` before
# parsing. A maximally populated profile (MAX_FACTS entries with MAX_TEXT
# evidence each) can exceed 16 KiB — such a profile cannot be saved in one
# write under this budget. This is a KNOWN LIMIT flagged for task 13: if the
# profile editor must support maximal profiles, task 13 should negotiate a
# larger dedicated limit for /career-profile with task 02 rather than weakening
# the shared guard. Until then the client surfaces a safe "profile too large to
# save in one write" failure and the owner trims content.
MAX_REQUEST_BYTES = 16 * 1024

# Date-only fields must be exact ISO YYYY-MM-DD strings (no time, no offset).
_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _strict_date_only(v: object) -> date | None:
    """Validate a date-only JSON string. Rejects ints (0 -> 1970-01-01), bool,
    datetimes, and malformed strings — only exact YYYY-MM-DD is accepted."""
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, str):
        raise ValueError("date-only fields must be ISO YYYY-MM-DD strings or null")
    if not _DATE_ONLY_RE.match(v):
        raise ValueError("date-only fields must be ISO YYYY-MM-DD strings or null")
    return date.fromisoformat(v)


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
    "body_too_large",  # 413 — request body exceeds MAX_REQUEST_BYTES
]

# HTTP status per error code (frozen; task 06 maps these directly).
ERROR_STATUS: dict[str, int] = {
    "not_found": 404,
    "stale_revision": 409,
    "stale_target": 409,
    "stale_basis": 409,
    "invalid_transition": 409,
    "conflict": 409,
    "ambiguous_target": 409,
    "writer_busy": 503,
    "unavailable": 503,
    "validation_error": 422,
    "body_too_large": 413,
}


class ApplicationError(Exception):
    """A typed, sanitized application-workspace failure (tasks 04/05/06 raise
    this). `code` is a frozen ErrorCode; `message` is a static string that
    never echoes user input, provider content, documents, notes, tokens or SQL
    details. `status` is the HTTP status from ERROR_STATUS."""

    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.code: ErrorCode = code
        self.message: str = message
        self.status: int = ERROR_STATUS[code]


class ApplicationErrorBody(BaseModel):
    """The sanitized error envelope served to clients. `message` is a static
    string per code; it never contains user input, provider content, document
    text, notes, tokens or database details."""

    model_config = ConfigDict(extra="forbid")

    error: ErrorCode
    message: str = Field(min_length=1, max_length=300)


# --- Career profile (singleton, revisioned) ---------------------------------


class SkillFactInput(BaseModel):
    """A client-sent skill. `fact_id` is null for a NEW skill (the server
    assigns a stable ID); an existing skill presents its current `fact_id`."""

    model_config = ConfigDict(extra="forbid")

    fact_id: str | None = Field(default=None, min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=MAX_SKILL_LEN)


class SkillFact(BaseModel):
    """A stored skill with its server-assigned stable `fact_id`. Skills are
    first-class facts: drafts select them by stable ID and the selection
    round-trips across reloads."""

    model_config = ConfigDict(extra="forbid")

    fact_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=MAX_SKILL_LEN)


class EducationFactInput(BaseModel):
    """A client-sent education entry. `fact_id` is null for a NEW entry (the
    server assigns a stable ID); an existing entry must present its current
    `fact_id` so edits and reorders keep stable identity."""

    model_config = ConfigDict(extra="forbid")

    fact_id: str | None = Field(default=None, min_length=1, max_length=64)
    institution: str = Field(min_length=1, max_length=MAX_LINE)
    credential: str | None = Field(default=None, max_length=MAX_LINE)
    start_date: date | None = None  # date-only YYYY-MM-DD
    end_date: date | None = None  # date-only; null = ongoing
    note: str | None = Field(default=None, max_length=MAX_TEXT)

    @field_validator("start_date", "end_date", mode="before")
    @classmethod
    def _dates(cls, v: object) -> date | None:
        return _strict_date_only(v)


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

    @field_validator("start_date", "end_date", mode="before")
    @classmethod
    def _dates(cls, v: object) -> date | None:
        return _strict_date_only(v)

    @field_validator("skills")
    @classmethod
    def _skill_bounds(cls, v: list[str]) -> list[str]:
        for s in v:
            if not isinstance(s, str) or not (1 <= len(s) <= MAX_SKILL_LEN):
                raise ValueError(f"each skill must be 1-{MAX_SKILL_LEN} characters")
        return v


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
    skills: list[SkillFact] = Field(default_factory=list, max_length=MAX_FACTS)
    updated_at: datetime
    cleared_at: datetime | None = None


class CareerProfilePut(BaseModel):
    """PUT /career-profile body: a full-document revisioned write.

    `revision` must match the current stored revision (optimistic check).
    `confirmed_clear` is the EXPLICIT confirmed clear: when true the server
    nulls every content field and sets `cleared_at` in the same revisioned
    write; drafts keep their independent snapshots (disclosed to the owner).

    Structural rules (validation_error):
    - `confirmed_clear=true` must NOT be combined with any content field
      (ambiguous clear is rejected).
    - Fact `fact_id`s must be unique within each collection.

    Service checks (task 05, documented here):
    - A POPULATED profile cannot be replaced by an empty/blank document
      without `confirmed_clear=true` (accidental empty replacement is refused
      with `validation_error`; the owner must clear explicitly).
    """

    model_config = ConfigDict(extra="forbid")

    revision: StrictInt = Field(ge=1)
    display_name: str | None = Field(default=None, max_length=MAX_LINE)
    contact_email: str | None = Field(default=None, max_length=MAX_LINE)
    contact_phone: str | None = Field(default=None, max_length=MAX_LINE)
    summary: str | None = Field(default=None, max_length=MAX_TEXT)
    education: list[EducationFactInput] = Field(default_factory=list, max_length=MAX_FACTS)
    experience: list[ExperienceFactInput] = Field(default_factory=list, max_length=MAX_FACTS)
    skills: list[SkillFactInput] = Field(default_factory=list, max_length=MAX_FACTS)
    confirmed_clear: StrictBool = False

    @field_validator("education", "experience", "skills")
    @classmethod
    def _unique_fact_ids(cls, v: list[object]) -> list[object]:
        ids = [getattr(item, "fact_id", None) for item in v]
        seen = [i for i in ids if i is not None]
        if len(seen) != len(set(seen)):
            raise ValueError("fact_id values must be unique within a collection")
        return v

    @model_validator(mode="after")
    def _clear_not_combined(self) -> CareerProfilePut:
        # Ambiguous clear: confirmed_clear=true combined with any content is
        # rejected (structural validation_error).
        if self.confirmed_clear:
            has_content = any(
                [
                    self.display_name,
                    self.contact_email,
                    self.contact_phone,
                    self.summary,
                    self.education,
                    self.experience,
                    self.skills,
                ]
            )
            if has_content:
                raise ValueError("confirmed_clear=true cannot be combined with content fields")
        return self


# --- Evidence snapshot (draft-owned independent copy) ------------------------


class ProfileFactSnapshot(BaseModel):
    """One user-authored profile fact COPIED into a draft's evidence snapshot
    at a validated profile revision. Contains ONLY profile fact content —
    never a catalog field (no title, employer, URL, provider ID or inferred
    skill). `kind` discriminates the fact shape. Skills are referenced by
    their stable `fact_id` like any other fact."""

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
    # Skill content (kind="skill"): the skill name, referenced by fact_id.
    skill: str | None = Field(default=None, max_length=MAX_SKILL_LEN)


class SnapshotOut(BaseModel):
    """The draft's evidence snapshot as served: the captured profile IDENTITY
    (display name, contact, summary) plus the captured facts, the profile
    revision validated at capture, and the capture instant.

    The profile identity is captured INTO the snapshot so a submitted document
    remains reconstructable after the master profile is edited or cleared —
    the snapshot is an independent copy. This is what survives source
    disappearance and profile clear: the owner's name, contact, summary and
    selected facts, exactly as captured.
    """

    model_config = ConfigDict(extra="forbid")

    profile_revision: int = Field(ge=1)
    captured_at: datetime
    # Profile identity captured at snapshot time (independent copy):
    display_name: str | None = None
    contact_email: str | None = None
    contact_phone: str | None = None
    summary: str | None = None
    facts: list[ProfileFactSnapshot] = Field(default_factory=list, max_length=MAX_SELECTED)


class FactOverride(BaseModel):
    """One owner override of a snapshotted fact, keyed by stable `fact_id`.
    Only owner-authored presentation fields can be overridden; inclusion is
    explicit. The snapshot itself is never mutated."""

    model_config = ConfigDict(extra="forbid")

    included: StrictBool = True
    cv_line: str | None = Field(default=None, max_length=MAX_TEXT)
    evidence: str | None = Field(default=None, max_length=MAX_TEXT)


# --- Draft (revisioned, editable only while status = preparing) --------------


class DraftOut(BaseModel):
    """The draft as served inside an application detail. When the application
    is submitted this is the FROZEN submitted snapshot (read-only).

    Submitted source of truth: once frozen, the final `cv_text` / `letter_text`
    ARE the submitted documents (the export source of truth). The structured
    `snapshot` is the evidence basis retained for audit and reconstruction;
    precedence on export is the frozen text, never a re-derivation from the
    snapshot or the current profile. No job text is ever copied in.
    """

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
    # True when the letter is stale: the selected facts/order changed after
    # the letter text was last saved, so the owner must explicitly keep or
    # regenerate. Derived deterministically from the draft revision at which
    # the letter was last saved vs the current selection revision.
    letter_stale: bool = False


class DraftPut(BaseModel):
    """The editable draft fields of PUT /applications/{id}.

    Omitted vs null semantics: an OMITTED field keeps its current value; an
    explicit JSON null CLEARS the field (where the field is nullable).
    `revision` is the APPLICATION revision (one token for the whole aggregate).

    `capture_profile_revision` + `capture_fact_ids` perform a deliberate
    evidence capture: the server validates the given profile revision against
    the CURRENT profile and copies exactly those facts (by stable ID) plus the
    profile identity into a fresh snapshot — one snapshot per draft, replacing
    any prior snapshot. Both fields must be present together or both omitted
    (an invalid capture combination is a validation_error). Omitting both
    leaves the existing snapshot untouched. This is the deliberate
    evidence-refresh path.
    """

    model_config = ConfigDict(extra="forbid")

    revision: StrictInt = Field(ge=1)
    overrides: dict[str, FactOverride] | None = None
    selected_order: list[str] | None = Field(default=None, max_length=MAX_SELECTED)
    cv_text: str | None = Field(default=None, max_length=MAX_TEXT)
    letter_text: str | None = Field(default=None, max_length=MAX_TEXT)
    letter_template: str | None = Field(default=None, max_length=50)
    progress: DraftProgress | None = None
    capture_profile_revision: StrictInt | None = Field(default=None, ge=1)
    capture_fact_ids: list[str] | None = Field(default=None, max_length=MAX_SELECTED)

    @field_validator("selected_order")
    @classmethod
    def _no_duplicate_selection(cls, v: list[str] | None) -> list[str] | None:
        if v is not None and len(v) != len(set(v)):
            raise ValueError("selected_order must not contain duplicate fact IDs")
        return v

    @field_validator("overrides")
    @classmethod
    def _bounded_overrides(
        cls, v: dict[str, FactOverride] | None
    ) -> dict[str, FactOverride] | None:
        if v is not None and len(v) > MAX_OVERRIDES:
            raise ValueError(f"overrides limited to {MAX_OVERRIDES} entries")
        if v is not None:
            for k in v:
                if not (1 <= len(k) <= 64):
                    raise ValueError("override keys must be 1-64 characters")
        return v

    @model_validator(mode="after")
    def _valid_capture_combination(self) -> DraftPut:
        # Invalid capture combination: exactly one of the two capture fields.
        if (self.capture_profile_revision is None) != (self.capture_fact_ids is None):
            raise ValueError(
                "capture_profile_revision and capture_fact_ids must be provided together"
            )
        return self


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
    currently take a write (e.g. unlinked, withheld)."""

    model_config = ConfigDict(extra="forbid")

    state: TargetIdentityState
    target_handle: int  # the originally requested handle (opaque local ID)
    current_vacancy_id: int | None = None  # resolved canonical ID when resolved
    anchor_occurrence_id: int | None = None  # captured anchor while it survives
    reason: str = Field(default="", max_length=300)  # static reason per state
    basis: str | None = Field(default=None, max_length=MAX_BASIS)


# --- Role context (read-only detail projection; never persisted) -------------


class OccurrenceAttributionOut(BaseModel):
    """Per-occurrence source attribution for a resolved target — one entry per
    retention-visible occurrence. Carries only lawful display fields and the
    SEPARATE original listing link vs apply link. Never persisted into the
    application record; projected at read time at one clock."""

    model_config = ConfigDict(extra="forbid")

    source_key: str
    source_name: str
    listing_url: str | None = None  # the original public listing (distinct from apply)
    apply_url: str | None = None  # where applications go (distinct from listing)
    observed_at: datetime  # last observation of this occurrence


class RoleContextOut(BaseModel):
    """The current PERMISSIBLE role context for an application whose target
    still resolves — a typed read-only projection (task 04), never persisted.
    Carries sufficient permitted evidence for the fit/handoff surfaces:
    display title/employer, eligibility and availability labels, and per-
    occurrence attribution with separate original vs apply links across
    multiple sources. Null when the target is unlinked, withheld or missing —
    an unlinked response lets no job payload escape."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    employer_label: str | None = None
    work_mode: str | None = None
    denmark_eligibility: str | None = None
    availability_state: str | None = None
    availability_reason: str | None = None
    occurrences: list[OccurrenceAttributionOut] = Field(default_factory=list)


# --- Entry context (read-only creation projection) ---------------------------


class EntryContextOut(BaseModel):
    """GET /applications/entry/{handle} response — the on-demand, no-store,
    read-only creation-context read that makes the FIRST application possible.

    The M07A `Job.action_basis` is a REVIEW token and is NEVER substituted
    here. This endpoint issues a dedicated application-creation basis bound to
    the exact handle, the resolved canonical ID, the member set and the
    captured anchor. It is scope-checked (retention clock + private
    exclusions) and makes zero provider calls.

    Callers bind the returned context to the DISPLAYED identity: the client
    shows the role context from THIS response beside the Prepare action, and
    passes `handle` + `basis` to POST /applications. If the displayed identity
    changes before the fetch completes (an alias re-resolves, a merge/split
    moves the anchor, or the selection changes), the basis is stale and the
    create answers `stale_basis`/`stale_target` — the client re-fetches this
    entry context rather than reusing a stale token. `resumable_application_id`
    is set when a record already resolves to this exact target (create-or-
    resume); `conflict` is true when several records resolve there and the
    owner must choose explicitly (no auto-merge).
    """

    model_config = ConfigDict(extra="forbid")

    handle: int  # the exact requested retained handle
    state: TargetIdentityState
    basis: str | None = Field(default=None, max_length=MAX_BASIS)  # fresh creation basis
    role_context: RoleContextOut | None = None  # for display binding
    reason: str = Field(default="", max_length=300)
    # Create-or-resume: the existing record resolving to this exact target.
    resumable_application_id: int | None = None
    # True when several distinct records resolve here; owner must choose.
    conflict: StrictBool = False


# --- Application aggregate ----------------------------------------------------


class StatusEventOut(BaseModel):
    """One append-only status history entry (UTC, deterministic order)."""

    model_config = ConfigDict(extra="forbid")

    from_status: ApplicationStatus | None = None  # null on the creation event
    to_status: ApplicationStatus
    recorded_at: datetime


class ApplicationListItem(BaseModel):
    """One bounded list row. Includes MINIMAL nullable current title/employer
    for LAWFUL LINKED records only (null when unlinked, withheld or missing) so
    the board is usable without per-card detail queries. NEVER includes the
    full CV/letter text, the evidence snapshot, or notes text."""

    model_config = ConfigDict(extra="forbid")

    id: int  # local ID — distinguishes unlinked records from one another
    revision: int = Field(ge=1)
    status: ApplicationStatus
    status_updated_at: datetime
    identity_state: TargetIdentityState
    # Minimal current display fields, only for lawful linked records:
    current_title: str | None = None
    current_employer: str | None = None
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
    append-only status history, the current target identity projection with a
    fresh basis for the next write, and the read-only role context projection
    (null when unlinked/withheld)."""

    model_config = ConfigDict(extra="forbid")

    id: int
    revision: int = Field(ge=1)
    status: ApplicationStatus
    status_updated_at: datetime
    identity: TargetIdentityOut
    role_context: RoleContextOut | None = None  # read-only; null when unlinked
    notes: str | None = None
    reminder_date: date | None = None
    draft: DraftOut | None = None
    history: list[StatusEventOut] = Field(default_factory=list, max_length=MAX_HISTORY)
    created_at: datetime
    updated_at: datetime


# --- Mutation bodies -----------------------------------------------------------


class CreateApplicationRequest(BaseModel):
    """POST /applications body: create or resume for a requested retained
    handle. `target_handle` is the retained vacancy handle the owner acted
    on; `basis` is the fresh application-creation basis for that exact handle
    from GET /applications/entry/{handle} (NEVER the M07A review token). The
    server re-resolves the handle under the writer lock — client input is
    never trusted for vacancy identity, availability or display text. When an
    application already resolves to the same unambiguous current target, the
    existing record is RESUMED (returned) rather than duplicated; an ambiguous
    resume answers `conflict` and the owner chooses explicitly."""

    model_config = ConfigDict(extra="forbid")

    target_handle: StrictInt = Field(ge=1)
    basis: str = Field(min_length=1, max_length=MAX_BASIS)


class UpdateApplicationRequest(BaseModel):
    """PUT /applications/{id} body: editable fields only. `revision` is the
    strict optimistic token. `notes` and `reminder_date` are editable in EVERY
    status; `draft` is accepted only while status = preparing (a submitted
    snapshot is never regressed). No identity, status or catalog field is
    accepted here."""

    model_config = ConfigDict(extra="forbid")

    revision: StrictInt = Field(ge=1)
    notes: str | None = Field(default=None, max_length=MAX_TEXT)
    reminder_date: date | None = None  # date-only YYYY-MM-DD; no notifications
    draft: DraftPut | None = None

    @field_validator("reminder_date", mode="before")
    @classmethod
    def _reminder_date_only(cls, v: object) -> date | None:
        return _strict_date_only(v)


class StatusTransitionRequest(BaseModel):
    """POST /applications/{id}/status body.

    `to_status` is the requested new status. The FIRST submission
    (preparing -> applied) requires `confirm_submit: true`, a fresh `basis`
    revalidating the exact current target, and explicit acknowledgment of any
    missing document (`acknowledge_missing_cv` / `acknowledge_missing_letter`
    must be true when the respective document text is absent). Corrections
    among SUBMITTED statuses (applied/interview/offer/rejected/withdrawn) use
    the application `revision` alone — `basis` may be null — and remain
    possible even after source loss (unlinked), with no fake basis and no
    automatic re-link. Repeating the current status is an idempotent no-op (no
    duplicate event). Any transition back to `preparing` is refused
    (`invalid_transition`).
    """

    model_config = ConfigDict(extra="forbid")

    revision: StrictInt = Field(ge=1)
    to_status: ApplicationStatus
    # Required (non-null) only for the FIRST submission; null for corrections.
    basis: str | None = Field(default=None, max_length=MAX_BASIS)
    confirm_submit: StrictBool = False
    # Explicit missing-document acknowledgments (checked at first submission):
    acknowledge_missing_cv: StrictBool = False
    acknowledge_missing_letter: StrictBool = False


class DeleteApplicationRequest(BaseModel):
    """POST /applications/{id}/delete body. Deletion of the owner's own record
    is always possible; `confirm` must be the strict JSON boolean true (not
    "yes", 1, or any truthy value) and `revision` a strict positive integer.
    Deleting removes the record, its draft and its history — and never touches
    the catalog or any other record."""

    model_config = ConfigDict(extra="forbid")

    revision: StrictInt = Field(ge=1)
    confirm: StrictBool = False


class DeleteResult(BaseModel):
    """POST /applications/{id}/delete response."""

    model_config = ConfigDict(extra="forbid")

    deleted: StrictBool
    id: int
