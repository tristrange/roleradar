"""Application + career profile service (task 05, ADR 0010).

Implements `ApplicationServicePort` (roleradar/applications/ports.py) over the
storage helpers in `roleradar/applications/repository.py`.

TRANSACTION / WRITER-LOCK OWNERSHIP: every mutation acquires the existing
nonblocking advisory writer lock (`IngestionLock.acquire(reconcile=False)`)
on a dedicated connection BEFORE the first read of the target, holds it
across the identity revalidation, the mutation and the COMMIT of the caller's
session, and releases it after. A busy writer answers `writer_busy`; reads
keep working without the lock. Each mutation is ONE transaction: any failure
rolls the whole change back. The identity port is injected by the integrator
(task 13); tests use a typed fake. The bounded batch list projection
(`project_application_rows`, exported by task 04 as a bound method on its
concrete identity adapter) is injected the same way, together with the
application-bound first-submission validator (`validate_target_basis`, the
same adapter's bound method) — one CatalogIdentity instance per configured
app serves reads, creation and first-submission revalidation so issued bases
verify. FIRST submission (preparing -> applied) requires the exact
application-bound target basis under the writer lock; a creation basis is
never accepted there (create/resume alone uses `resolve_creation`).

Concurrency model (desired-state idempotence): a mutation whose requested end
state already holds is a no-op success — this protects double clicks, lost
responses and identical retries without extra storage. A mutation that would
change state requires a current strict `revision` token (the APPLICATION
revision for both the outer and the nested draft write); a stale token
answers `stale_revision` and changes nothing. Status repeats of the current
status append no duplicate event. Create-or-resume re-resolves the handle
under the lock and resumes the existing record instead of duplicating it; an
ambiguous resume answers `conflict` and is never auto-merged.

Letter staleness derives deterministically from the durable pair
`selection_revision` / `letter_selection_revision` on the draft (migration
0009, task-05 addition) — never from `updated_at`. Real selection changes
(evidence capture/refresh that alters the snapshot, selected-order changes,
override changes) increment `selection_revision`; unrelated notes or
progress-step writes do not. Saving `letter_text` (deliberate keep with
identical text, regenerate, or edit) records the current selection revision;
omitting `letter_text` never touches it, so an untouched letter goes stale
when the selection moves. Submission of an unresolved stale letter is blocked.

Privacy: no application or profile text, receipt, basis or link is logged;
every error message is a static string that never echoes input. No provider
payload, title, URL or inferred skill is ever written to durable state — the
profile and snapshots hold only owner-authored material.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, TypeVar

from pydantic import ValidationError
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from roleradar.applications import repository as repo
from roleradar.applications.contracts import (
    ApplicationDetail,
    ApplicationError,
    ApplicationListItem,
    ApplicationListOut,
    ApplicationListQuery,
    CareerProfileOut,
    CareerProfilePut,
    CreateApplicationRequest,
    DeleteApplicationRequest,
    DeleteResult,
    DraftPut,
    RoleContextOut,
    StatusTransitionRequest,
    TargetIdentityOut,
    TargetIdentityState,
    UpdateApplicationRequest,
)
from roleradar.applications.ports import ApplicationServicePort, IdentityPort
from roleradar.ingestion.lock import InfrastructureError, IngestionLock, LockBusyError
from roleradar.models import (
    SUBMITTED_STATUSES,
    Application,
    ApplicationDraft,
    ApplicationStatus,
    ApplicationStatusEvent,
    CareerProfile,
    DraftProgress,
)

# The bounded batch list projection exported by task 04 as a bound method on
# its concrete identity adapter: (session, applications, now) -> per
# application ID (state, current title, current employer). Task 13 injects it;
# unit tests inject a fake. It processes one bounded page plus necessary
# conflict/identity checks under the same policy as single-item reads.
type ProjectApplicationRows = Callable[
    [Session, Sequence[Application], datetime],
    Mapping[int, tuple[TargetIdentityState, str | None, str | None]],
]

# The write-time first-submission validator exported by task 04 as a bound
# method on its concrete identity adapter: (session, application, basis, now)
# -> the fresh target projection. It re-projects the application's CURRENT
# target under the service's writer lock and requires the exact
# application-bound target basis (kind, application ID, handle, scope member
# set and captured anchor all re-derived) — a creation basis is NEVER
# accepted here (no creation-token fallback). Task 13 injects the bound
# method of the same CatalogIdentity instance that issues the bases; unit
# tests inject a fake. Create/resume stays on IdentityPort.resolve_creation.
type ValidateTargetBasis = Callable[[Session, Application, str, datetime], TargetIdentityOut]

_PREPARING = ApplicationStatus.PREPARING.value

T = TypeVar("T")

# Default projection when the batch projection omits an application ID: fail
# closed (no display fields escape for a record whose state is unknown).
_UNKNOWN_PROJECTION: tuple[TargetIdentityState, str | None, str | None] = (
    "missing",
    None,
    None,
)


@dataclass
class _DraftPlan:
    """The computed end state of a draft write (before the revision check)."""

    changed: bool
    evidence_snapshot: dict[str, object] | None
    overrides: dict[str, object]
    selected_order: list[str]
    cv_text: str | None
    letter_text: str | None
    letter_template: str | None
    progress: str | None
    selection_revision: int
    letter_selection_revision: int | None


class ApplicationService:
    """The application + profile service. Construct via
    `create_application_service`; see the module docstring for the lock and
    concurrency contract."""

    def __init__(
        self,
        *,
        engine: Engine,
        identity: IdentityPort,
        project_application_rows: ProjectApplicationRows,
        validate_target_basis: ValidateTargetBasis,
        now: Callable[[], datetime],
    ) -> None:
        self._engine = engine
        self._identity = identity
        self._project_rows = project_application_rows
        self._validate_target_basis = validate_target_basis
        self._now = now

    # -- writer lock + transaction wrapper ------------------------------------

    def _acquire(self) -> IngestionLock:
        lock = IngestionLock(self._engine)
        try:
            # Nonblocking attempt, without ingestion run reconciliation (that
            # is the scheduler/ingestion pass's job, as in M07A review writes).
            lock.acquire(reconcile=False)
        except LockBusyError:
            raise ApplicationError(
                "writer_busy", "another catalog writer holds the database lock; retry shortly"
            ) from None
        except InfrastructureError:
            raise ApplicationError(
                "unavailable", "the database writer lock is unavailable; retry shortly"
            ) from None
        return lock

    def _run_mutation(self, session: Session, work: Callable[[], T]) -> T:
        """Hold the writer lock from before the first target read through
        COMMIT of the caller's session; one transaction per mutation."""
        lock = self._acquire()
        try:
            try:
                result = work()
                session.commit()
                return result
            except ApplicationError:
                session.rollback()
                raise
            except SQLAlchemyError:
                session.rollback()
                raise ApplicationError(
                    "unavailable", "a database failure rolled the change back; no state changed"
                ) from None
            except Exception:
                session.rollback()
                raise ApplicationError(
                    "unavailable", "the change was rolled back; no state changed"
                ) from None
        finally:
            lock.release()

    @staticmethod
    def _check_revision(given: int, current: int) -> None:
        if given != current:
            raise ApplicationError(
                "stale_revision", "the record changed since it was read; refresh and retry"
            )

    # -- reads (no lock, caller's session, one clock) ---------------------------

    def get_profile(self, session: Session) -> CareerProfileOut:
        return repo.profile_to_out(repo.get_profile_row(session), self._now())

    def get_application(
        self, session: Session, application_id: int, now: datetime
    ) -> ApplicationDetail:
        app = repo.get_application(session, application_id)
        if app is None:
            raise ApplicationError("not_found", "application not found")
        return self._detail(session, app, now)

    def list_applications(
        self, session: Session, query: ApplicationListQuery, now: datetime
    ) -> ApplicationListOut:
        status_value = query.status.value if query.status is not None else None
        page, total, counts = repo.list_page(session, status_value, query.limit, query.offset)
        drafts = repo.drafts_for(session, [app.id for app in page])
        projected = self._project_rows(session, page, now) if page else {}
        items: list[ApplicationListItem] = []
        for app in page:
            state, title, employer = projected.get(app.id, _UNKNOWN_PROJECTION)
            if state != "resolved":
                # Fail closed: minimal display fields only for lawful linked
                # records — never for unlinked, withheld, missing or conflicted.
                title = None
                employer = None
            draft = drafts.get(app.id)
            items.append(
                ApplicationListItem(
                    id=app.id,
                    revision=app.revision,
                    status=ApplicationStatus(app.status),
                    status_updated_at=app.status_updated_at,
                    identity_state=state,
                    current_title=title,
                    current_employer=employer,
                    has_draft=draft is not None,
                    progress=(
                        DraftProgress(draft.progress)
                        if draft is not None and draft.progress
                        else None
                    ),
                    notes_present=bool(app.notes and app.notes.strip()),
                    reminder_date=app.reminder_date,
                    updated_at=app.updated_at,
                )
            )
        return ApplicationListOut(
            items=items, total=total, limit=query.limit, offset=query.offset, counts=counts
        )

    # -- profile mutations -------------------------------------------------------

    def put_profile(self, session: Session, body: CareerProfilePut) -> CareerProfileOut:
        return self._run_mutation(session, lambda: self._put_profile(session, body))

    def _put_profile(self, session: Session, body: CareerProfilePut) -> CareerProfileOut:
        now = self._now()
        row = repo.get_profile_row(session)
        current_rev = row.revision if row is not None else 1
        current = repo.profile_content(row)

        if body.confirmed_clear:
            # Structural validation already rejects clear combined with content.
            if row is not None and repo.content_is_empty(current) and row.cleared_at is not None:
                # Idempotent repeat of an already-committed clear.
                return repo.profile_to_out(row, now)
            self._check_revision(body.revision, current_rev)
            if row is None:
                row = CareerProfile(
                    id=1,
                    revision=current_rev,
                    education=[],
                    experience=[],
                    skills=[],
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
            row.display_name = None
            row.contact_email = None
            row.contact_phone = None
            row.summary = None
            row.education = []
            row.experience = []
            row.skills = []
            row.cleared_at = now
            row.revision = current_rev + 1
            row.updated_at = now
            session.flush()
            return repo.profile_to_out(row, now)

        requested, has_new = repo.requested_profile_content(body)
        repo.validate_required_text(requested)
        if not has_new and requested == current:
            # Desired state already holds: idempotent retry / double click.
            return repo.profile_to_out(row, now)
        # Codex review fix: detect a stale revision BEFORE validating fact IDs
        # against the current profile. If another tab deleted a fact or cleared
        # the profile, the pending save still carries formerly valid IDs —
        # rejecting them as validation_error would leave the editor on an
        # obsolete revision with no conflict-resolution path (the client only
        # exposes conflict recovery for stale_revision).
        self._check_revision(body.revision, current_rev)
        self._validate_presented_fact_ids(row, requested)
        if repo.content_is_empty(requested) and not repo.content_is_empty(current):
            # Implicit erasure of a populated profile is refused; the owner
            # must clear explicitly with confirmed_clear.
            raise ApplicationError(
                "validation_error",
                "a populated profile cannot be emptied without an explicit confirmed clear",
            )

        taken = repo.all_fact_ids(row)
        for collection in ("education", "experience", "skills"):
            kind = "skill" if collection == "skills" else collection
            for entry in requested[collection]:
                if entry.get("fact_id") is None:
                    entry["fact_id"] = repo.new_fact_id(kind, taken)
                taken.add(entry["fact_id"])

        if row is None:
            row = CareerProfile(
                id=1,
                revision=current_rev,
                education=[],
                experience=[],
                skills=[],
                created_at=now,
                updated_at=now,
            )
            session.add(row)
        row.display_name = requested["display_name"]
        row.contact_email = requested["contact_email"]
        row.contact_phone = requested["contact_phone"]
        row.summary = requested["summary"]
        row.education = requested["education"]
        row.experience = requested["experience"]
        row.skills = requested["skills"]
        row.cleared_at = None  # a content write supersedes any prior clear
        row.revision = current_rev + 1
        row.updated_at = now
        session.flush()
        return repo.profile_to_out(row, now)

    def _validate_presented_fact_ids(
        self, row: CareerProfile | None, requested: Mapping[str, Any]
    ) -> None:
        """Stable IDs are globally unique across all fact kinds and owned by
        this profile: no foreign IDs, no cross-kind presentation, no duplicate
        capture IDs across collections."""
        presented: dict[str, str] = {}
        for collection in ("education", "experience", "skills"):
            kind = "skill" if collection == "skills" else collection
            entries = requested.get(collection) or []
            for entry in entries:
                fid = entry.get("fact_id") if isinstance(entry, Mapping) else None
                if fid is None:
                    continue
                if not isinstance(fid, str):
                    raise ApplicationError(
                        "validation_error",
                        "fact IDs must be unique, non-blank and at most 64 characters",
                    )
                repo.check_id_bounds([fid], "fact IDs")
                prior = presented.get(fid)
                if prior is not None:
                    raise ApplicationError(
                        "validation_error", "fact IDs must be unique across the whole profile"
                    )
                presented[fid] = kind
                kinds = repo.fact_kinds(row, fid)
                if not kinds:
                    raise ApplicationError(
                        "validation_error", "a fact ID is not present in the current profile"
                    )
                if len(kinds) > 1 or kinds[0] != kind:
                    raise ApplicationError(
                        "validation_error", "a fact ID belongs to a different fact kind"
                    )

    # -- application mutations ----------------------------------------------------

    def create_or_resume(
        self, session: Session, body: CreateApplicationRequest, now: datetime
    ) -> ApplicationDetail:
        return self._run_mutation(session, lambda: self._create_or_resume(session, body, now))

    def _create_or_resume(
        self, session: Session, body: CreateApplicationRequest, now: datetime
    ) -> ApplicationDetail:
        # Fresh identity revalidation UNDER the lock: client input is never
        # trusted for vacancy identity, availability or display text.
        target = self._identity.resolve_creation(session, body.target_handle, body.basis, now)
        existing = self._identity.find_resumable(session, target, now)
        if existing is not None:
            # Resume the existing record without altering it (and without
            # touching any saved/dismissed review decision). An ambiguous
            # resume raises `conflict` from the identity port — never merged.
            return self._detail(session, existing, now)
        app = Application(
            revision=1,
            status=_PREPARING,
            status_updated_at=now,
            target_handle=body.target_handle,
            anchor_occurrence_id=target.anchor_occurrence_id,
            identity_captured_at=now,
            notes=None,
            reminder_date=None,
            created_at=now,
            updated_at=now,
        )
        session.add(app)
        session.flush()
        # Auto-create the empty draft atomically so the workspace has a draft
        # to edit from the first open — including from an empty profile.
        session.add(
            ApplicationDraft(
                application_id=app.id,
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
        )
        session.add(
            ApplicationStatusEvent(
                application_id=app.id,
                from_status=None,
                to_status=_PREPARING,
                recorded_at=now,
            )
        )
        session.flush()
        return self._detail(session, app, now)

    def update_application(
        self,
        session: Session,
        application_id: int,
        body: UpdateApplicationRequest,
        now: datetime,
    ) -> ApplicationDetail:
        return self._run_mutation(
            session, lambda: self._update_application(session, application_id, body, now)
        )

    def _update_application(
        self,
        session: Session,
        application_id: int,
        body: UpdateApplicationRequest,
        now: datetime,
    ) -> ApplicationDetail:
        app = repo.get_application(session, application_id)
        if app is None:
            raise ApplicationError("not_found", "application not found")
        if "draft" in body.model_fields_set and body.draft is None:
            raise ApplicationError(
                "validation_error", "the draft cannot be cleared; omit it or edit individual fields"
            )
        if body.draft is not None and app.status != _PREPARING:
            raise ApplicationError(
                "validation_error", "the submitted snapshot is frozen and cannot be edited"
            )

        outer_fields = body.model_fields_set
        notes = repo.blank_to_none(body.notes) if "notes" in outer_fields else app.notes
        reminder = body.reminder_date if "reminder_date" in outer_fields else app.reminder_date

        plan: _DraftPlan | None = None
        draft: ApplicationDraft | None = None
        if body.draft is not None:
            draft = repo.ensure_draft(session, app.id, now)
            plan = self._compute_draft_plan(session, draft, body.draft, now)

        changed = (
            (plan is not None and plan.changed)
            or notes != app.notes
            or reminder != app.reminder_date
        )
        if not changed:
            # Desired state already holds: idempotent retry / double click.
            return self._detail(session, app, now)

        # One token for the whole aggregate: the APPLICATION revision validates
        # both the outer and the nested draft write.
        self._check_revision(body.revision, app.revision)
        if body.draft is not None:
            self._check_revision(body.draft.revision, app.revision)

        if notes != app.notes:
            app.notes = notes
        if reminder != app.reminder_date:
            app.reminder_date = reminder
        if plan is not None and draft is not None:
            self._apply_draft_plan(draft, plan, now)
        app.revision += 1
        app.updated_at = now
        session.flush()
        return self._detail(session, app, now)

    def _compute_draft_plan(
        self, session: Session, draft: ApplicationDraft, put: DraftPut, now: datetime
    ) -> _DraftPlan:
        """Compute the requested draft end state. Validations raise here (before
        the revision check) so malformed writes are rejected honestly; the plan
        is only applied after the revision token validates."""
        fields = put.model_fields_set
        selection_changed = False

        # --- deliberate evidence capture (refresh) ---
        new_snapshot: dict[str, object] | None = None
        if put.capture_profile_revision is not None:
            # Structural validation guarantees capture_fact_ids is present too.
            profile = repo.get_profile_row(session)
            current_profile_rev = profile.revision if profile is not None else 1
            if put.capture_profile_revision != current_profile_rev:
                raise ApplicationError(
                    "stale_revision",
                    "the profile changed since the capture was prepared; refresh and retry",
                )
            ids = list(put.capture_fact_ids or [])
            repo.check_id_bounds(ids, "capture fact IDs")
            facts: list[tuple[str, Mapping[str, object]]] = []
            for fid in ids:
                kinds = repo.fact_kinds(profile, fid)
                if not kinds:
                    raise ApplicationError(
                        "validation_error",
                        "a capture fact ID is not present in the current profile",
                    )
                if len(kinds) > 1:
                    raise ApplicationError(
                        "validation_error", "a capture fact ID collides across fact kinds"
                    )
                entry = repo.get_fact(profile, kinds[0], fid) if profile is not None else None
                if entry is None:
                    raise ApplicationError(
                        "validation_error",
                        "a capture fact ID is not present in the current profile",
                    )
                facts.append((kinds[0], entry))
            candidate = repo.build_snapshot(profile, current_profile_rev, facts, now)
            current_snapshot = draft.evidence_snapshot
            if current_snapshot is None or not repo.snapshot_semantically_equal(
                candidate, current_snapshot
            ):
                new_snapshot = candidate
                selection_changed = True

        # --- selected order (omitted keeps, explicit null clears) ---
        if "selected_order" in fields:
            raw_order = put.selected_order
            order = list(raw_order) if raw_order is not None else []
            repo.check_id_bounds(order, "selected fact IDs")
        else:
            order = list(draft.selected_order or [])
        if order != list(draft.selected_order or []):
            selection_changed = True

        # --- overrides (omitted keeps, explicit null clears) ---
        # Codex review fix: cv_line/evidence preserve empty strings — "" is a
        # deliberate suppression (keep the fact heading, drop the wording),
        # while null means "fall back to the captured wording" (the explicit
        # Use captured wording action). Normalizing "" to null would silently
        # resurrect the removed text on the next read.
        if "overrides" in fields:
            raw_overrides = put.overrides
            overrides: dict[str, object] = {}
            if raw_overrides is not None:
                for key, override in raw_overrides.items():
                    repo.check_id_bounds([key], "override keys")
                    overrides[key] = {
                        "included": override.included,
                        "cv_line": override.cv_line,
                        "evidence": override.evidence,
                    }
        else:
            overrides = dict(draft.overrides or {})
        if overrides != dict(draft.overrides or {}):
            selection_changed = True

        # --- selection must resolve against the effective snapshot ---
        effective_snapshot = new_snapshot if new_snapshot is not None else draft.evidence_snapshot
        snapshot_ids: set[str] = set()
        if effective_snapshot is None:
            if order or overrides:
                raise ApplicationError(
                    "validation_error", "fact selection requires captured profile evidence"
                )
        else:
            raw_facts = effective_snapshot.get("facts")
            for fact in raw_facts if isinstance(raw_facts, list) else []:
                if isinstance(fact, Mapping):
                    fact_id = fact.get("fact_id")
                    if isinstance(fact_id, str):
                        snapshot_ids.add(fact_id)
        for fid in order:
            if fid not in snapshot_ids:
                raise ApplicationError(
                    "validation_error", "a selected fact ID is not in the draft snapshot"
                )
        for key in overrides:
            if key not in snapshot_ids:
                raise ApplicationError(
                    "validation_error", "an override references a fact outside the draft snapshot"
                )

        selection_revision = (
            draft.selection_revision + 1 if selection_changed else draft.selection_revision
        )

        # --- document text (blank means missing; stored as NULL) ---
        cv_text = repo.blank_to_none(put.cv_text) if "cv_text" in fields else draft.cv_text

        if "letter_text" in fields:
            letter_text = repo.blank_to_none(put.letter_text)
            # A deliberate save (keep with identical text, regenerate or edit)
            # records the current selection revision; clearing drops it.
            letter_selection_revision = selection_revision if letter_text is not None else None
        else:
            # Never resubmit untouched letter text automatically: omitting the
            # field leaves both the text and its revision untouched, so a
            # selection change leaves the existing letter stale.
            letter_text = draft.letter_text
            letter_selection_revision = draft.letter_selection_revision

        if "letter_template" in fields:
            letter_template = repo.blank_to_none(put.letter_template)
        else:
            letter_template = draft.letter_template

        if "progress" in fields:
            progress = put.progress.value if put.progress is not None else None
        else:
            progress = draft.progress

        changed = (
            selection_changed
            or new_snapshot is not None
            or cv_text != draft.cv_text
            or letter_text != draft.letter_text
            or letter_selection_revision != draft.letter_selection_revision
            or letter_template != draft.letter_template
            or progress != draft.progress
        )
        return _DraftPlan(
            changed=changed,
            evidence_snapshot=(
                new_snapshot if new_snapshot is not None else draft.evidence_snapshot
            ),
            overrides=overrides,
            selected_order=order,
            cv_text=cv_text,
            letter_text=letter_text,
            letter_template=letter_template,
            progress=progress,
            selection_revision=selection_revision,
            letter_selection_revision=letter_selection_revision,
        )

    @staticmethod
    def _apply_draft_plan(draft: ApplicationDraft, plan: _DraftPlan, now: datetime) -> None:
        draft.evidence_snapshot = plan.evidence_snapshot
        draft.overrides = plan.overrides
        draft.selected_order = plan.selected_order
        draft.cv_text = plan.cv_text
        draft.letter_text = plan.letter_text
        draft.letter_template = plan.letter_template
        draft.progress = plan.progress
        draft.selection_revision = plan.selection_revision
        draft.letter_selection_revision = plan.letter_selection_revision
        draft.revision += 1
        draft.updated_at = now

    def transition_status(
        self,
        session: Session,
        application_id: int,
        body: StatusTransitionRequest,
        now: datetime,
    ) -> ApplicationDetail:
        return self._run_mutation(
            session, lambda: self._transition_status(session, application_id, body, now)
        )

    def _transition_status(
        self,
        session: Session,
        application_id: int,
        body: StatusTransitionRequest,
        now: datetime,
    ) -> ApplicationDetail:
        app = repo.get_application(session, application_id)
        if app is None:
            raise ApplicationError("not_found", "application not found")
        current = ApplicationStatus(app.status)
        to = body.to_status

        if to == current:
            # Idempotent repeat of the current status: no duplicate event, no
            # revision change — protects double clicks and lost responses.
            return self._detail(session, app, now)

        self._check_revision(body.revision, app.revision)

        if to == ApplicationStatus.PREPARING:
            raise ApplicationError(
                "invalid_transition", "a submitted application cannot return to preparing"
            )

        if current == ApplicationStatus.PREPARING:
            # FIRST submission: preparing -> applied only, on explicit owner
            # confirmation with a fresh basis revalidating the exact target.
            if to != ApplicationStatus.APPLIED:
                raise ApplicationError(
                    "invalid_transition", "the first submission must record applied"
                )
            if not body.confirm_submit:
                raise ApplicationError(
                    "invalid_transition", "submission requires explicit owner confirmation"
                )
            if body.basis is None:
                raise ApplicationError(
                    "stale_basis", "first submission requires a fresh target basis"
                )
            # The injected application-bound validator re-projects the current
            # target UNDER this lock and requires the exact target basis
            # (kind, application ID, handle, scope, member set and captured
            # anchor all re-derived). Raises typed stale_basis / stale_target /
            # ambiguous_target / not_found / unavailable on any mismatch. A
            # creation basis is never accepted here (no creation-token
            # fallback); create/resume alone uses resolve_creation.
            self._validate_target_basis(session, app, body.basis, now)
            draft = repo.get_draft(session, app.id)
            cv_present = draft is not None and draft.cv_text is not None
            letter_present = draft is not None and draft.letter_text is not None
            if not cv_present and not body.acknowledge_missing_cv:
                raise ApplicationError(
                    "invalid_transition",
                    "a missing CV requires explicit acknowledgment before submission",
                )
            if not letter_present and not body.acknowledge_missing_letter:
                raise ApplicationError(
                    "invalid_transition",
                    "a missing letter requires explicit acknowledgment before submission",
                )
            if draft is not None and repo.derive_letter_stale(draft):
                raise ApplicationError(
                    "invalid_transition",
                    "the letter is stale; keep, regenerate or edit it before submitting",
                )
        else:
            # Correction among submitted statuses: the application revision
            # alone (basis may be null), possible even after source loss — no
            # identity revalidation, no fake basis, no automatic re-link.
            if current not in SUBMITTED_STATUSES or to not in SUBMITTED_STATUSES:
                raise ApplicationError(
                    "invalid_transition", "the requested status transition is not allowed"
                )

        session.add(
            ApplicationStatusEvent(
                application_id=app.id,
                from_status=app.status,
                to_status=to.value,
                recorded_at=now,
            )
        )
        app.status = to.value
        app.status_updated_at = now
        app.revision += 1
        app.updated_at = now
        session.flush()
        return self._detail(session, app, now)

    def delete_application(
        self, session: Session, application_id: int, body: DeleteApplicationRequest
    ) -> DeleteResult:
        return self._run_mutation(
            session, lambda: self._delete_application(session, application_id, body)
        )

    def _delete_application(
        self, session: Session, application_id: int, body: DeleteApplicationRequest
    ) -> DeleteResult:
        app = repo.get_application(session, application_id)
        if app is None:
            raise ApplicationError("not_found", "application not found")
        if not body.confirm:
            raise ApplicationError("validation_error", "deletion requires explicit confirmation")
        self._check_revision(body.revision, app.revision)
        # Deletes the record, its draft and its history (ORM cascade + DB ON
        # DELETE CASCADE); never touches the catalog or any other record, and
        # stays possible when the target association was lost.
        session.delete(app)
        session.flush()
        return DeleteResult(deleted=True, id=application_id)

    # -- detail assembly -----------------------------------------------------------

    def _detail(self, session: Session, app: Application, now: datetime) -> ApplicationDetail:
        identity_out = self._identity.revalidate_target(session, app, now)
        role_context = self._coerce_role_context(
            self._identity.current_role_context(session, app, now)
        )
        if identity_out.state != "resolved":
            # Fail closed: no role context escapes for unlinked, withheld,
            # missing, stale, ambiguous or conflicted targets.
            role_context = None
        draft = repo.get_draft(session, app.id)
        return ApplicationDetail(
            id=app.id,
            revision=app.revision,
            status=ApplicationStatus(app.status),
            status_updated_at=app.status_updated_at,
            identity=identity_out,
            role_context=role_context,
            notes=app.notes,
            reminder_date=app.reminder_date,
            draft=(
                repo.draft_to_out(draft, frozen=app.status != _PREPARING)
                if draft is not None
                else None
            ),
            history=[repo.event_to_out(e) for e in repo.latest_events(session, app.id)],
            created_at=app.created_at,
            updated_at=app.updated_at,
        )

    @staticmethod
    def _coerce_role_context(value: object | None) -> RoleContextOut | None:
        if value is None:
            return None
        if isinstance(value, RoleContextOut):
            return value
        if isinstance(value, Mapping):
            try:
                return RoleContextOut.model_validate(value)
            except ValidationError:
                raise ApplicationError(
                    "unavailable", "the identity projection is unavailable"
                ) from None
        raise ApplicationError("unavailable", "the identity projection is unavailable")


def _port_conformance(service: ApplicationService) -> ApplicationServicePort:
    """Static (mypy) check that ApplicationService satisfies the frozen port."""
    return service


def create_application_service(
    *,
    engine: Engine,
    identity: IdentityPort,
    project_application_rows: ProjectApplicationRows,
    validate_target_basis: ValidateTargetBasis,
    now: Callable[[], datetime],
) -> ApplicationService:
    """The factory task 13 wires: the shared engine (for the advisory writer
    lock), the task-04 identity adapter, its bound `project_application_rows`
    batch projection, its bound `validate_target_basis` first-submission
    validator (the SAME CatalogIdentity instance across reads and writes, so
    issued bases verify), and the UTC clock. Callers pass their own session
    per call; the service commits it while holding the writer lock."""
    return ApplicationService(
        engine=engine,
        identity=identity,
        project_application_rows=project_application_rows,
        validate_target_basis=validate_target_basis,
        now=now,
    )


__all__ = [
    "ApplicationService",
    "ProjectApplicationRows",
    "ValidateTargetBasis",
    "create_application_service",
]
