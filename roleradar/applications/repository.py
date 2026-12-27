"""Storage layer for the M07B application workspace (task 05, ADR 0010).

Pure persistence helpers over the migration-`0009_applications` tables: row
access, bounded queries, and the JSONB document shapes for the career
profile facts, the draft evidence snapshot and the per-fact overrides. No
writer lock, no identity resolution and no aggregate rules live here — those
belong to `roleradar.applications.service`, which holds the advisory writer
lock through commit and calls these helpers inside one transaction per
mutation.

Document shapes (stored in JSONB, round-tripped through the frozen contracts):

- Profile facts: lists of entries shaped exactly like `EducationFact` /
  `ExperienceFact` / `SkillFact` (dates as ISO `YYYY-MM-DD` strings), each
  carrying a server-assigned stable `fact_id` that is globally unique across
  all three kinds.
- Evidence snapshot: `{profile_revision, captured_at, display_name,
  contact_email, contact_phone, summary, facts}` where each fact is shaped
  exactly like `ProfileFactSnapshot` — only owner-authored profile content,
  never a catalog field.
- Overrides: `{fact_id: {included, cv_line, evidence}}` shaped like
  `FactOverride`.

Blank hygiene: nullable owner text that is empty or whitespace-only is
normalized to NULL on every write ("blank means missing"); required text
(institution, role, skill name) must be non-blank and is rejected otherwise.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from roleradar.applications.contracts import (
    MAX_HISTORY,
    ApplicationError,
    CareerProfileOut,
    CareerProfilePut,
    DraftOut,
    EducationFact,
    ExperienceFact,
    FactOverride,
    SkillFact,
    SnapshotOut,
    StatusEventOut,
)
from roleradar.models import (
    Application,
    ApplicationDraft,
    ApplicationStatus,
    ApplicationStatusEvent,
    CareerProfile,
    DraftProgress,
)

# --- Blank hygiene ------------------------------------------------------------


def blank_to_none(value: str | None) -> str | None:
    """Normalize nullable owner text: empty/whitespace-only means missing."""
    if value is None:
        return None
    return None if value.strip() == "" else value


def _require_non_blank(value: object, what: str) -> str:
    """Required owner text must be present and non-blank (service check beyond
    the structural length bounds, which accept whitespace-only strings)."""
    if not isinstance(value, str) or value.strip() == "":
        raise ApplicationError("validation_error", f"{what} must not be blank")
    return value


# --- Career profile ------------------------------------------------------------

# (kind, ORM collection attribute) — skills are first-class facts like the
# other two kinds; their stable IDs share one global namespace.
_KIND_COLLECTIONS = ("education", "experience", "skill")

_FACT_PREFIX = {"education": "edu", "experience": "exp", "skill": "skl"}

_EMPTY_CONTENT: dict[str, Any] = {
    "display_name": None,
    "contact_email": None,
    "contact_phone": None,
    "summary": None,
    "education": [],
    "experience": [],
    "skills": [],
}


def get_profile_row(session: Session) -> CareerProfile | None:
    return session.get(CareerProfile, 1)


def _collections(row: CareerProfile) -> tuple[tuple[str, list[dict[str, object]]], ...]:
    return (
        ("education", row.education),
        ("experience", row.experience),
        ("skill", row.skills),
    )


def all_fact_ids(row: CareerProfile | None) -> set[str]:
    """Every stable fact ID in the profile, across all kinds (global namespace)."""
    ids: set[str] = set()
    if row is None:
        return ids
    for _kind, entries in _collections(row):
        for entry in entries:
            fid = entry.get("fact_id")
            if isinstance(fid, str):
                ids.add(fid)
    return ids


def fact_kinds(row: CareerProfile | None, fact_id: str) -> list[str]:
    """All fact kinds containing this ID: [] = foreign ID, >1 = cross-kind
    collision (rejected even though profile writes enforce global uniqueness)."""
    if row is None:
        return []
    kinds: list[str] = []
    for kind, entries in _collections(row):
        if any(entry.get("fact_id") == fact_id for entry in entries):
            kinds.append(kind)
    return kinds


def get_fact(row: CareerProfile, kind: str, fact_id: str) -> dict[str, object] | None:
    for k, entries in _collections(row):
        if k != kind:
            continue
        for entry in entries:
            if entry.get("fact_id") == fact_id:
                return entry
    return None


def new_fact_id(kind: str, taken: set[str]) -> str:
    """Assign a server-side stable fact ID, globally unique across all kinds."""
    prefix = _FACT_PREFIX[kind]
    while True:
        candidate = f"{prefix}-{uuid.uuid4().hex[:16]}"
        if candidate not in taken:
            taken.add(candidate)
            return candidate


def normalize_education(entry: Mapping[str, object]) -> dict[str, Any]:
    return {
        "fact_id": entry.get("fact_id"),
        "institution": entry.get("institution"),
        "credential": blank_to_none(_as_str_or_none(entry.get("credential"))),
        "start_date": entry.get("start_date"),
        "end_date": entry.get("end_date"),
        "note": blank_to_none(_as_str_or_none(entry.get("note"))),
    }


def normalize_experience(entry: Mapping[str, object]) -> dict[str, Any]:
    raw_skills = entry.get("skills")
    skills = [s for s in raw_skills if isinstance(s, str)] if isinstance(raw_skills, list) else []
    return {
        "fact_id": entry.get("fact_id"),
        "role": entry.get("role"),
        "organization": blank_to_none(_as_str_or_none(entry.get("organization"))),
        "start_date": entry.get("start_date"),
        "end_date": entry.get("end_date"),
        "skills": skills,
        "cv_line": blank_to_none(_as_str_or_none(entry.get("cv_line"))),
        "evidence": blank_to_none(_as_str_or_none(entry.get("evidence"))),
    }


def normalize_skill(entry: Mapping[str, object]) -> dict[str, Any]:
    return {"fact_id": entry.get("fact_id"), "name": entry.get("name")}


def _as_str_or_none(value: object) -> str | None:
    return value if isinstance(value, str) else None


def profile_content(row: CareerProfile | None) -> dict[str, Any]:
    """The normalized stored content of the profile (EMPTY when no row exists).

    Used for desired-state comparison, so an identical retry of a committed
    write is a no-op instead of a spurious new revision.
    """
    if row is None:
        return dict(_EMPTY_CONTENT)
    return {
        "display_name": blank_to_none(row.display_name),
        "contact_email": blank_to_none(row.contact_email),
        "contact_phone": blank_to_none(row.contact_phone),
        "summary": blank_to_none(row.summary),
        "education": [normalize_education(e) for e in row.education],
        "experience": [normalize_experience(e) for e in row.experience],
        "skills": [normalize_skill(s) for s in row.skills],
    }


def requested_profile_content(body: CareerProfilePut) -> tuple[dict[str, Any], bool]:
    """Normalize a PUT document into the stored shape.

    Returns `(content, has_new_facts)`; entries for new facts carry
    `fact_id=None` until the service assigns stable IDs on the write path.
    """
    has_new = False
    education: list[dict[str, Any]] = []
    for edu_in in body.education:
        dumped = edu_in.model_dump(mode="json")
        if dumped["fact_id"] is None:
            has_new = True
        education.append(normalize_education(dumped))
    experience: list[dict[str, Any]] = []
    for exp_in in body.experience:
        dumped = exp_in.model_dump(mode="json")
        if dumped["fact_id"] is None:
            has_new = True
        experience.append(normalize_experience(dumped))
    skills: list[dict[str, Any]] = []
    for skill_in in body.skills:
        dumped = skill_in.model_dump(mode="json")
        if dumped["fact_id"] is None:
            has_new = True
        skills.append(normalize_skill(dumped))
    content = {
        "display_name": blank_to_none(body.display_name),
        "contact_email": blank_to_none(body.contact_email),
        "contact_phone": blank_to_none(body.contact_phone),
        "summary": blank_to_none(body.summary),
        "education": education,
        "experience": experience,
        "skills": skills,
    }
    return content, has_new


def content_is_empty(content: Mapping[str, Any]) -> bool:
    return not any(
        (
            content.get("display_name"),
            content.get("contact_email"),
            content.get("contact_phone"),
            content.get("summary"),
            content.get("education"),
            content.get("experience"),
            content.get("skills"),
        )
    )


def validate_required_text(content: Mapping[str, Any]) -> None:
    """Required owner text must be non-blank (structural bounds allow
    whitespace-only strings; the service rejects them)."""
    for entry in content.get("education") or []:
        _require_non_blank(entry.get("institution"), "institution")
    for entry in content.get("experience") or []:
        _require_non_blank(entry.get("role"), "role")
        for skill in entry.get("skills") or []:
            _require_non_blank(skill, "skill name")
    for entry in content.get("skills") or []:
        _require_non_blank(entry.get("name"), "skill name")


def profile_to_out(row: CareerProfile | None, now: datetime) -> CareerProfileOut:
    """Serve the singleton profile. A missing row is a genuine empty profile,
    usable without any GET write: the row is created lazily by the first PUT,
    never by a read. The virtual profile presents revision 1; `updated_at` is
    the read clock (the profile has never been written)."""
    if row is None:
        return CareerProfileOut(
            revision=1,
            display_name=None,
            contact_email=None,
            contact_phone=None,
            summary=None,
            education=[],
            experience=[],
            skills=[],
            updated_at=now,
            cleared_at=None,
        )
    return CareerProfileOut(
        revision=row.revision,
        display_name=row.display_name,
        contact_email=row.contact_email,
        contact_phone=row.contact_phone,
        summary=row.summary,
        education=[EducationFact.model_validate(e) for e in row.education],
        experience=[ExperienceFact.model_validate(e) for e in row.experience],
        skills=[SkillFact.model_validate(s) for s in row.skills],
        updated_at=row.updated_at,
        cleared_at=row.cleared_at,
    )


# --- Evidence snapshot -----------------------------------------------------------


def _snapshot_fact(kind: str, entry: Mapping[str, object]) -> dict[str, Any]:
    """One owner-authored profile fact copied into a draft snapshot. Contains
    ONLY profile fact content — never a catalog field."""
    fact: dict[str, Any] = {
        "fact_id": entry.get("fact_id"),
        "kind": kind,
        "role": None,
        "organization": None,
        "institution": None,
        "credential": None,
        "start_date": None,
        "end_date": None,
        "skills": [],
        "cv_line": None,
        "evidence": None,
        "note": None,
        "skill": None,
    }
    if kind == "experience":
        raw_skills = entry.get("skills")
        fact.update(
            {
                "role": entry.get("role"),
                "organization": entry.get("organization"),
                "start_date": entry.get("start_date"),
                "end_date": entry.get("end_date"),
                "skills": (
                    [s for s in raw_skills if isinstance(s, str)]
                    if isinstance(raw_skills, list)
                    else []
                ),
                "cv_line": entry.get("cv_line"),
                "evidence": entry.get("evidence"),
            }
        )
    elif kind == "education":
        fact.update(
            {
                "institution": entry.get("institution"),
                "credential": entry.get("credential"),
                "start_date": entry.get("start_date"),
                "end_date": entry.get("end_date"),
                "note": entry.get("note"),
            }
        )
    else:  # skill
        fact["skill"] = entry.get("name")
    return fact


def build_snapshot(
    row: CareerProfile | None,
    profile_revision: int,
    facts: Sequence[tuple[str, Mapping[str, object]]],
    captured_at: datetime,
) -> dict[str, Any]:
    """Build the stored snapshot document: the captured profile IDENTITY plus
    exactly the requested facts, in the requested order. An independent copy —
    later profile edits or a clear never alter it."""
    return {
        "profile_revision": profile_revision,
        "captured_at": captured_at.isoformat(),
        "display_name": blank_to_none(row.display_name) if row is not None else None,
        "contact_email": blank_to_none(row.contact_email) if row is not None else None,
        "contact_phone": blank_to_none(row.contact_phone) if row is not None else None,
        "summary": blank_to_none(row.summary) if row is not None else None,
        "facts": [_snapshot_fact(kind, entry) for kind, entry in facts],
    }


_SNAPSHOT_SEMANTIC_KEYS = (
    "profile_revision",
    "display_name",
    "contact_email",
    "contact_phone",
    "summary",
    "facts",
)


def snapshot_semantically_equal(a: Mapping[str, object], b: Mapping[str, object]) -> bool:
    """Whether two snapshots carry the same real content (everything except
    `captured_at`). An identical re-capture is not a real selection change."""
    return all(a.get(k) == b.get(k) for k in _SNAPSHOT_SEMANTIC_KEYS)


def check_id_bounds(ids: Sequence[object], what: str) -> None:
    """Bounded ID lists are checked BEFORE any lookup: no duplicates, no blank
    IDs, 1-64 characters each — enforced even when structural validation
    accepted the request."""
    seen: set[str] = set()
    for raw in ids:
        if not isinstance(raw, str) or raw.strip() == "" or len(raw) > 64:
            raise ApplicationError(
                "validation_error", f"{what} must be unique, non-blank and at most 64 characters"
            )
        if raw in seen:
            raise ApplicationError(
                "validation_error", f"{what} must be unique, non-blank and at most 64 characters"
            )
        seen.add(raw)


# --- Application aggregate ---------------------------------------------------------


def get_application(session: Session, application_id: int) -> Application | None:
    return session.get(Application, application_id)


def get_draft(session: Session, application_id: int) -> ApplicationDraft | None:
    return session.get(ApplicationDraft, application_id)


def ensure_draft(session: Session, application_id: int, now: datetime) -> ApplicationDraft:
    """Return the draft row, creating the invariant empty draft when missing
    (self-heal on the write path only; reads never write)."""
    draft = get_draft(session, application_id)
    if draft is not None:
        return draft
    draft = ApplicationDraft(
        application_id=application_id,
        revision=1,
        selection_revision=1,
        letter_selection_revision=None,
        profile_revision=None,
        evidence_snapshot=None,
        overrides={},
        selected_order=[],
        cv_text=None,
        letter_text=None,
        letter_template=None,
        progress=None,
        updated_at=now,
    )
    session.add(draft)
    session.flush()
    return draft


def drafts_for(session: Session, application_ids: Sequence[int]) -> dict[int, ApplicationDraft]:
    if not application_ids:
        return {}
    rows = session.execute(
        select(ApplicationDraft).where(ApplicationDraft.application_id.in_(application_ids))
    ).scalars()
    return {row.application_id: row for row in rows}


def list_page(
    session: Session, status: str | None, limit: int, offset: int
) -> tuple[list[Application], int, dict[str, int]]:
    """One bounded page (newest activity first, stable ID tie-break) plus the
    total and the per-status counts over the whole filtered set (not just the
    page), per the frozen contract."""
    stmt = select(Application)
    if status is not None:
        stmt = stmt.where(Application.status == status)
    sub = stmt.subquery()
    total = int(session.execute(select(func.count()).select_from(sub)).scalar_one())
    counts = {
        str(row[0]): int(row[1])
        for row in session.execute(select(sub.c.status, func.count()).group_by(sub.c.status)).all()
    }
    page = list(
        session.execute(
            stmt.order_by(Application.updated_at.desc(), Application.id.desc())
            .limit(limit)
            .offset(offset)
        ).scalars()
    )
    return page, total, counts


def latest_events(
    session: Session, application_id: int, cap: int = MAX_HISTORY
) -> list[ApplicationStatusEvent]:
    """The LATEST bounded page of history in deterministic chronological order;
    older events are retained in the table, never deleted by reads."""
    rows = list(
        session.execute(
            select(ApplicationStatusEvent)
            .where(ApplicationStatusEvent.application_id == application_id)
            .order_by(ApplicationStatusEvent.recorded_at.desc(), ApplicationStatusEvent.id.desc())
            .limit(cap)
        ).scalars()
    )
    rows.reverse()
    return rows


def event_to_out(event: ApplicationStatusEvent) -> StatusEventOut:
    return StatusEventOut(
        from_status=ApplicationStatus(event.from_status) if event.from_status else None,
        to_status=ApplicationStatus(event.to_status),
        recorded_at=event.recorded_at,
    )


# --- Draft projection -----------------------------------------------------------


def derive_letter_stale(draft: ApplicationDraft) -> bool:
    """Deterministic letter staleness from the durable revision pair — never
    from `updated_at`. A stored letter whose letter_selection_revision is
    behind selection_revision is stale; a letter stored without any recorded
    revision fails closed (stale) so the owner re-confirms it."""
    if draft.letter_text is None:
        return False
    letter_rev = draft.letter_selection_revision
    if letter_rev is None:
        return True
    return letter_rev < draft.selection_revision


def draft_to_out(draft: ApplicationDraft, *, frozen: bool) -> DraftOut:
    snapshot = (
        SnapshotOut.model_validate(draft.evidence_snapshot)
        if draft.evidence_snapshot is not None
        else None
    )
    overrides = {
        key: FactOverride.model_validate(value) for key, value in (draft.overrides or {}).items()
    }
    return DraftOut(
        revision=draft.revision,
        snapshot=snapshot,
        overrides=overrides,
        selected_order=list(draft.selected_order or []),
        cv_text=draft.cv_text,
        letter_text=draft.letter_text,
        letter_template=draft.letter_template,
        progress=DraftProgress(draft.progress) if draft.progress else None,
        updated_at=draft.updated_at,
        frozen=frozen,
        letter_stale=derive_letter_stale(draft),
    )


__all__ = [
    "all_fact_ids",
    "blank_to_none",
    "build_snapshot",
    "check_id_bounds",
    "content_is_empty",
    "derive_letter_stale",
    "draft_to_out",
    "drafts_for",
    "ensure_draft",
    "event_to_out",
    "fact_kinds",
    "get_application",
    "get_draft",
    "get_fact",
    "get_profile_row",
    "latest_events",
    "list_page",
    "new_fact_id",
    "profile_content",
    "profile_to_out",
    "requested_profile_content",
    "snapshot_semantically_equal",
    "validate_required_text",
]
