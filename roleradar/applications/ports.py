"""Typed ports for the M07B application workspace (task 01, ADR 0010).

These Protocol interfaces are the frozen seam between the contract (task 01)
and its implementers:

- `IdentityPort` — implemented by task 04 (`roleradar/applications/identity.py`).
  READ-ONLY resolution over the retained catalog: it resolves requested
  retained handles under the caller's session, retention clock, scope and
  private exclusions; issues and revalidates the opaque application-creation
  basis (NEVER the M07A review token); captures the alias's own lawful anchor;
  and projects the current target identity and role context of an existing
  application. It makes zero provider calls and performs no writes. Mutation
  input is never trusted for vacancy identity, availability or display text —
  the port re-derives everything under the writer lock at write time.

- `ApplicationServicePort` — implemented by task 05
  (`roleradar/applications/service.py` + `repository.py`). Owns every
  mutation. TRANSACTION / WRITER-LOCK OWNERSHIP: the SERVICE holds the
  existing nonblocking advisory writer lock
  (`roleradar.ingestion.lock.IngestionLock`, `reconcile=False`) from before
  the first read of the target through COMMIT — the lock is acquired on a
  dedicated connection, held across the identity revalidation, the mutation
  and the commit, and released after. A busy writer answers `writer_busy`
  while reads keep working. Each mutation is ONE transaction; any failure
  rolls the whole change back. The identity port is injected by the
  integrator (task 13); tests use a typed fake.

- `ApplicationRouterFactory` — the checked Protocol task 06 implements
  (`roleradar/api/applications.py`) and task 13 registers. Declared here so
  the wiring expectations are typed and frozen. No route is reachable on the
  task-01 branch.

Error semantics: tasks 04/05/06 raise `ApplicationError` (contracts.py), a
typed sanitized exception carrying a frozen `code`, a static `message` and
the mapped HTTP `status`. Codes: `not_found` (404), `stale_revision` /
`stale_target` / `stale_basis` / `invalid_transition` / `conflict` /
`ambiguous_target` (409), `writer_busy` / `unavailable` (503),
`validation_error` (422), `body_too_large` (413). Messages never echo input.

Idempotent retry strategy: every mutation carries a strict `revision`
optimistic token; a retry of the latest identical committed request returns
the prior success while the committed state still matches (the M07A
desired-state pattern). Status repeats of the current status append no
duplicate event. One evidence snapshot per draft: a deliberate capture
replaces the prior snapshot atomically after validating the profile revision.

Guard wiring (task 02 owns the guards; task 06 applies them; task 13 wires):
every write route applies the SAME host and Origin guards as the M07A review
mutations — loopback Host, exact same Origin when supplied (or the exact
configured private origin when `deployment` is set), bounded JSON body, and
no-store including error paths. The request byte budget is
`contracts.MAX_REQUEST_BYTES` (16 KiB), matching `MAX_REVIEW_BODY_BYTES` /
`MAX_PRIVATE_BODY_BYTES`; task 02's guard enforces it while streaming and the
client preflights it. No wildcard permissions, no permissive prefix matching.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Protocol

from sqlalchemy.orm import Session, sessionmaker

from roleradar.applications.contracts import (
    ApplicationDetail,
    ApplicationListOut,
    ApplicationListQuery,
    CareerProfileOut,
    CareerProfilePut,
    CreateApplicationRequest,
    DeleteApplicationRequest,
    DeleteResult,
    EntryContextOut,
    StatusTransitionRequest,
    TargetIdentityOut,
    UpdateApplicationRequest,
)
from roleradar.deployment import PrivateDeployment
from roleradar.models import Application

# --- Identity port (task 04 implements; read-only) ---------------------------


class ResolvedTarget:
    """The result of resolving a requested retained handle for creation.

    Carries only local IDs and the captured anchor — never provider content.
    `current_vacancy_id` is the resolved canonical vacancy; `anchor_occurrence_id`
    is the captured lawful anchor (the alias's OWN anchor when acting through
    an alias); `member_ids` is the deterministic current member set bound into
    the basis so a later merge/split makes the basis stale.
    """

    __slots__ = ("anchor_occurrence_id", "current_vacancy_id", "handle", "member_ids")

    def __init__(
        self,
        *,
        handle: int,
        current_vacancy_id: int,
        anchor_occurrence_id: int,
        member_ids: tuple[int, ...],
    ) -> None:
        self.handle = handle
        self.current_vacancy_id = current_vacancy_id
        self.anchor_occurrence_id = anchor_occurrence_id
        self.member_ids = member_ids


class IdentityPort(Protocol):
    """READ-ONLY identity resolution over the retained catalog (task 04).

    All methods take the caller's `session` and a `now` retention clock and
    respect the configured scope and private exclusions. No method writes and
    no method contacts a provider. Failures raise `ApplicationError` with a
    frozen code.
    """

    def issue_creation_basis(self, session: Session, handle_id: int, now: datetime) -> str | None:
        """Issue a fresh opaque APPLICATION-CREATION basis for an eligible
        retained handle, or None when the handle cannot currently start an
        application (unknown, ambiguous, content-free, withheld, awaiting
        retention cleanup). The basis binds the exact handle, resolved
        canonical ID, member set and captured anchor. This is NOT the M07A
        review token — it is a dedicated application-creation basis."""
        ...

    def resolve_creation(
        self, session: Session, handle_id: int, basis: str, now: datetime
    ) -> ResolvedTarget:
        """Revalidate a creation basis UNDER the writer lock and return the
        resolved target, or raise ApplicationError (`stale_basis`,
        `ambiguous_target`, `not_found`, `unavailable`). Captures the alias's
        own lawful anchor when acting through an alias."""
        ...

    def entry_context(self, session: Session, handle_id: int, now: datetime) -> EntryContextOut:
        """The read-only creation-context projection served by
        GET /applications/entry/{handle}: the exact handle, current identity
        state, a fresh creation basis (when eligible), the role context for
        display binding, and create-or-resume / conflict information. No-store,
        scope-checked, zero provider calls."""
        ...

    def revalidate_target(
        self, session: Session, application: Application, now: datetime
    ) -> TargetIdentityOut:
        """Project the CURRENT identity of an existing application's captured
        target (resolved / unlinked / stale / ambiguous / unavailable /
        missing / conflict) and issue a fresh basis for the next mutation when
        the target can take one. Follows ONLY the captured occurrence across
        group changes; never guesses a join. This is the supported way to
        revalidate current target identity without accepting client-supplied
        catalog fields."""
        ...

    def find_resumable(
        self, session: Session, target: ResolvedTarget, now: datetime
    ) -> Application | None:
        """Return the existing application that already resolves to the same
        unambiguous current target (for create-or-resume), or None. Raises
        ApplicationError(`conflict`) when several distinct records resolve
        there and the owner must choose — applications are never auto-merged."""
        ...

    def current_role_context(
        self, session: Session, application: Application, now: datetime
    ) -> object | None:
        """The current permissible role context (RoleContextOut) for a
        still-resolved target, as a read projection. Returns None when the
        target no longer lawfully resolves."""
        ...


# --- Application service port (task 05 implements) ---------------------------


class ApplicationServicePort(Protocol):
    """The application + profile service (task 05).

    WRITER-LOCK OWNERSHIP: the service holds the shared nonblocking advisory
    writer lock from before the first target read through COMMIT on every
    mutation (see module docstring). Reads take the caller's session and one
    retention clock. Implementations raise `ApplicationError` (contracts.py).
    """

    def get_profile(self, session: Session) -> CareerProfileOut:
        """Return the singleton profile (a genuine empty profile is valid)."""
        ...

    def put_profile(self, session: Session, body: CareerProfilePut) -> CareerProfileOut:
        """Full-document revisioned write. Validates `revision`; assigns
        stable fact IDs to new entries (including skills); honors
        `confirmed_clear` (nulls all content and sets cleared_at in the same
        write). Refuses to empty a POPULATED profile without confirmed_clear.
        Draft snapshots are independent copies and are never altered by a
        profile write or clear."""
        ...

    def list_applications(
        self, session: Session, query: ApplicationListQuery, now: datetime
    ) -> ApplicationListOut:
        """Bounded, deterministically ordered page (newest activity first,
        stable ID tie-break) with per-status counts and minimal nullable
        current title/employer for lawful linked records. Never includes full
        CV/letter text or snapshots; no per-card detail queries."""
        ...

    def create_or_resume(
        self, session: Session, body: CreateApplicationRequest, now: datetime
    ) -> ApplicationDetail:
        """Create — or resume the existing record for — the requested retained
        handle, under the writer lock, with a fresh identity revalidation.
        Auto-creates an empty draft row (revision 1, no snapshot, progress
        null) so the workspace has a draft to edit from the first open —
        including from an empty profile. Records the initial `preparing`
        status event atomically. Two previously separate applications that
        later resolve together stay independent."""
        ...

    def get_application(
        self, session: Session, application_id: int, now: datetime
    ) -> ApplicationDetail:
        """Full detail: draft (or frozen submitted snapshot), append-only
        history, the current target identity projection with a fresh basis,
        and the read-only role context (null when unlinked). Raises
        `not_found` for an unknown ID."""
        ...

    def update_application(
        self,
        session: Session,
        application_id: int,
        body: UpdateApplicationRequest,
        now: datetime,
    ) -> ApplicationDetail:
        """Edit notes / reminder_date (any status) and the draft (preparing
        only). Validates `revision`; a stale token answers `stale_revision`
        and changes nothing. Omitted draft fields keep their value; explicit
        null clears. A submitted snapshot is never regressed."""
        ...

    def transition_status(
        self,
        session: Session,
        application_id: int,
        body: StatusTransitionRequest,
        now: datetime,
    ) -> ApplicationDetail:
        """Append one UTC history event and update the current status
        atomically, under the writer lock. FIRST submission (preparing->
        applied) requires confirm_submit, a fresh basis revalidating the exact
        current target, and explicit missing-document acknowledgments.
        Corrections among submitted statuses use the revision alone (basis may
        be null) and remain possible after source loss. Repeating the current
        status is a no-op; any return to `preparing` is `invalid_transition`."""
        ...

    def delete_application(
        self, session: Session, application_id: int, body: DeleteApplicationRequest
    ) -> DeleteResult:
        """Delete the owner's own record (with draft and history) after the
        strict `confirm: true` precondition and revision check. Never touches
        the catalog or any other record; deletion stays possible even when the
        target association was lost."""
        ...


# --- HTTP composition (task 06 implements; task 13 registers) -----------------


class ApplicationRouterFactory(Protocol):
    """The checked router-factory signature task 06 implements in
    `roleradar/api/applications.py` and task 13 registers on the FastAPI app.

    Every write route applies the SAME host and Origin guards as the M07A
    review mutations (loopback Host, exact same Origin when supplied, or the
    exact configured private origin when `deployment` is set; bounded JSON body
    at `contracts.MAX_REQUEST_BYTES`; no-store including error paths). Task 02
    owns the guard helpers; task 06 applies them; task 13 wires. No wildcard
    permissions. The factory constructs no engine and reads no global config —
    everything is injected.

    Routes (all relative; none reachable on the task-01 branch):
      GET  /career-profile                     -> CareerProfileOut
      PUT  /career-profile                     -> CareerProfileOut
      GET  /applications/entry/{handle}        -> EntryContextOut   (no-store)
      GET  /applications                       -> ApplicationListOut
      POST /applications                       -> ApplicationDetail
      GET  /applications/{id}                  -> ApplicationDetail
      PUT  /applications/{id}                  -> ApplicationDetail
      POST /applications/{id}/status           -> ApplicationDetail
      POST /applications/{id}/delete           -> DeleteResult
    """

    def __call__(
        self,
        *,
        service: ApplicationServicePort,
        identity: IdentityPort,
        session_factory: sessionmaker[Session],
        now: Callable[[], datetime],
        deployment: PrivateDeployment | None,
    ) -> object:
        """Build and return the APIRouter. `deployment` is the actual
        PrivateDeployment (roleradar.deployment) when running in private mode,
        else None for loopback-local mode."""
        ...


__all__ = [
    "ApplicationRouterFactory",
    "ApplicationServicePort",
    "IdentityPort",
    "ResolvedTarget",
]
