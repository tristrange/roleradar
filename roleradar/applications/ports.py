"""Typed ports for the M07B application workspace (task 01, ADR 0010).

These Protocol interfaces are the frozen seam between the contract (task 01)
and its implementers:

- `IdentityPort` — implemented by task 04 (`roleradar/applications/identity.py`).
  READ-ONLY resolution over the retained catalog: it resolves requested
  retained handles under the caller's session, retention clock, scope and
  private exclusions; issues and revalidates the opaque creation basis;
  captures the alias's own lawful anchor; and projects the current target
  identity of an existing application. It makes zero provider calls and
  performs no writes. Mutation input is never trusted for vacancy identity,
  availability or display text — the port re-derives everything under the
  writer lock at write time.

- `ApplicationServicePort` — implemented by task 05
  (`roleradar/applications/service.py` + `repository.py`). Owns every
  mutation, each in ONE transaction under the existing nonblocking advisory
  writer lock (`roleradar.ingestion.lock.IngestionLock`, `reconcile=False`),
  with fresh identity checks through the injected `IdentityPort`. The
  identity port is injected by the integrator (task 13); tests use a typed
  fake.

- `create_applications_router` — the router factory SIGNATURE task 06
  implements (`roleradar/api/applications.py`) and task 13 registers. It is
  declared here so the wiring expectations are typed and frozen. No route is
  reachable on the task-01 branch.

Error semantics (typed, sanitized — see contracts.ApplicationErrorBody):
`not_found` (404), `stale_revision` / `stale_target` / `stale_basis` /
`invalid_transition` / `conflict` / `ambiguous_target` (409), `writer_busy` /
`unavailable` (503), `validation_error` (422). Messages never echo input.

Idempotent retry strategy: every mutation carries a `revision` optimistic
token; a retry of the latest identical committed request returns the prior
success while the committed state still matches (the M07A desired-state
pattern). Status repeats of the current status append no duplicate event.
One evidence snapshot per draft: a deliberate capture replaces the prior
snapshot atomically after validating the profile revision.
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from sqlalchemy.orm import Session

from roleradar.applications.contracts import (
    ApplicationDetail,
    ApplicationListOut,
    ApplicationListQuery,
    CareerProfileOut,
    CareerProfilePut,
    CreateApplicationRequest,
    DeleteApplicationRequest,
    DeleteResult,
    StatusTransitionRequest,
    TargetIdentityOut,
    UpdateApplicationRequest,
)
from roleradar.models import Application, ApplicationStatus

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


class RoleContext:
    """The current PERMISSIBLE role context for an application whose target
    still resolves — a read projection only (task 04). Carries display text
    and links solely from retention-visible occurrences at one clock; never
    persisted into the application record. Null when the target is unlinked,
    withheld or missing — an unlinked response must let no job payload escape.
    """

    __slots__ = ("apply_url", "employer_label", "source_keys", "title")

    def __init__(
        self,
        *,
        title: str | None,
        employer_label: str | None,
        apply_url: str | None,
        source_keys: tuple[str, ...],
    ) -> None:
        self.title = title
        self.employer_label = employer_label
        self.apply_url = apply_url
        self.source_keys = source_keys


class IdentityError(Exception):
    """A typed, sanitized identity-resolution failure. `code` is one of the
    frozen error codes; the message never carries provider content."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class IdentityPort(Protocol):
    """READ-ONLY identity resolution over the retained catalog (task 04).

    All methods take the caller's `session` and a `now` retention clock and
    respect the configured scope and private exclusions. No method writes and
    no method contacts a provider.
    """

    def issue_creation_basis(self, session: Session, handle_id: int, now: datetime) -> str | None:
        """Issue a fresh opaque creation basis for an eligible retained
        handle, or None when the handle cannot currently start an application
        (unknown, ambiguous, content-free, withheld, awaiting retention
        cleanup). The basis binds the exact handle, resolved canonical ID,
        member set and captured anchor."""
        ...

    def resolve_creation(
        self, session: Session, handle_id: int, basis: str, now: datetime
    ) -> ResolvedTarget:
        """Revalidate a creation basis UNDER the writer lock and return the
        resolved target, or raise IdentityError (`stale_basis`,
        `ambiguous_target`, `not_found`, `unavailable`). Captures the alias's
        own lawful anchor when acting through an alias."""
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
        IdentityError(`conflict`) when several distinct records resolve there
        and the owner must choose — applications are never auto-merged."""
        ...

    def current_role_context(
        self, session: Session, application: Application, now: datetime
    ) -> RoleContext | None:
        """The current permissible role context (display text + apply link +
        source attribution) for a still-resolved target, as a read projection.
        Returns None when the target no longer lawfully resolves."""
        ...


# --- Application service port (task 05 implements) ---------------------------


class ApplicationServicePort(Protocol):
    """The application + profile service (task 05).

    Every mutation runs in ONE transaction under the shared nonblocking
    advisory writer lock with fresh identity checks through the injected
    `IdentityPort`; a busy writer answers `writer_busy` while reads keep
    working. Reads take the caller's session and one retention clock.
    Implementations raise a typed sanitized error carrying a frozen
    `ErrorCode` (task 06 maps codes to HTTP statuses).
    """

    def get_profile(self, session: Session) -> CareerProfileOut:
        """Return the singleton profile (a genuine empty profile is valid)."""
        ...

    def put_profile(self, session: Session, body: CareerProfilePut) -> CareerProfileOut:
        """Full-document revisioned write. Validates `revision`; assigns
        stable fact IDs to new entries; honors `confirmed_clear` (nulls all
        content and sets cleared_at in the same write). Draft snapshots are
        independent copies and are never altered by a profile write."""
        ...

    def list_applications(
        self, session: Session, query: ApplicationListQuery
    ) -> ApplicationListOut:
        """Bounded, deterministically ordered page (newest activity first,
        stable ID tie-break) with per-status counts. Never includes full
        CV/letter text or snapshots."""
        ...

    def create_or_resume(
        self, session: Session, body: CreateApplicationRequest, now: datetime
    ) -> ApplicationDetail:
        """Create — or resume the existing record for — the requested retained
        handle, under the writer lock, with a fresh identity revalidation.
        Records the initial `preparing` status event atomically. Two previously
        separate applications that later resolve together stay independent."""
        ...

    def get_application(
        self, session: Session, application_id: int, now: datetime
    ) -> ApplicationDetail:
        """Full detail: draft (or frozen submitted snapshot), append-only
        history, and the current target identity projection with a fresh
        basis. Raises `not_found` for an unknown ID."""
        ...

    def update_application(
        self, session: Session, application_id: int, body: UpdateApplicationRequest, now: datetime
    ) -> ApplicationDetail:
        """Edit notes / reminder_date (any status) and the draft (preparing
        only). Validates `revision`; a stale token answers `stale_revision`
        and changes nothing. A submitted snapshot is never regressed."""
        ...

    def transition_status(
        self, session: Session, application_id: int, body: StatusTransitionRequest, now: datetime
    ) -> ApplicationDetail:
        """Append one UTC history event and update the current status
        atomically, under the writer lock, with a fresh basis revalidation.
        preparing -> applied requires `confirm_submit`; corrections among
        submitted statuses are explicit; repeating the current status is a
        no-op; any return to `preparing` is `invalid_transition`."""
        ...

    def delete_application(
        self, session: Session, application_id: int, body: DeleteApplicationRequest
    ) -> DeleteResult:
        """Delete the owner's own record (with draft and history) after the
        explicit `confirm` precondition and revision check. Never touches the
        catalog or any other record; deletion stays possible even when the
        target association was lost."""
        ...


# --- HTTP composition (task 06 implements the factory; task 13 registers) ----

# The router factory signature is frozen here. Task 06 implements it in
# roleradar/api/applications.py; task 13 registers the returned router on the
# FastAPI app. Every write route applies the SAME host and Origin guards as
# the M07A review mutations (loopback Host, exact same Origin when supplied,
# bounded JSON body, no-store including error paths) — no wildcard permissions.
#
#   def create_applications_router(
#       *,
#       service: ApplicationServicePort,
#       identity: IdentityPort,
#       session_factory: sessionmaker[Session],
#       now: Callable[[], datetime],
#       deployment: DeploymentConfig,   # roleradar.deployment (origin guards)
#   ) -> APIRouter: ...
#
# Routes (all relative; none reachable on the task-01 branch):
#   GET  /career-profile                     -> CareerProfileOut
#   PUT  /career-profile                     -> CareerProfileOut
#   GET  /applications                       -> ApplicationListOut
#   POST /applications                       -> ApplicationDetail
#   GET  /applications/{id}                  -> ApplicationDetail
#   PUT  /applications/{id}                  -> ApplicationDetail
#   POST /applications/{id}/status           -> ApplicationDetail
#   POST /applications/{id}/delete           -> DeleteResult
#
# Session/config dependencies: the factory receives the session factory, the
# clock, and the deployment/origin configuration by injection (same
# conventions as rolaradar/api/review.py); it constructs no engine and reads
# no global config itself.


def create_applications_router(*args: object, **kwargs: object) -> object:
    """PLACEHOLDER SIGNATURE ONLY — implemented by task 06, registered by
    task 13. Present on the task-01 branch so the wiring expectation is
    importable and typed; it builds no routes and serves no requests."""
    raise NotImplementedError(
        "create_applications_router is implemented by task 06 (roleradar/api/applications.py) "
        "and registered by task 13; no endpoint is reachable on the task-01 branch"
    )


# Re-exported for convenience of implementers.
__all__ = [
    "ApplicationServicePort",
    "ApplicationStatus",
    "IdentityError",
    "IdentityPort",
    "ResolvedTarget",
    "RoleContext",
    "create_applications_router",
]
