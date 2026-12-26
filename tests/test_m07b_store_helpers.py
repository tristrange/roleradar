"""Shared helpers for the M07B task-05 storage tests (typed doubles only).

Provides the typed fake `IdentityPort` (the task-04 double — the real adapter
is injected by task 13), its bound `project_application_rows` batch projection
(the 04/05 batch seam), a mutable UTC clock, and synthetic catalog seed
helpers. All data is synthetic; no provider transport is involved.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from roleradar.applications.contracts import (
    ApplicationError,
    EntryContextOut,
    RoleContextOut,
    TargetIdentityOut,
    TargetIdentityState,
)
from roleradar.applications.ports import IdentityPort, ResolvedTarget
from roleradar.applications.service import ApplicationService, create_application_service
from roleradar.models import Application, SourceOccurrence, Vacancy, VacancyState

NOW = datetime(2026, 12, 23, 12, 0, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 23, 14, 0, 0, tzinfo=UTC)
MUCH_LATER = datetime(2026, 12, 24, 9, 0, 0, tzinfo=UTC)


class Clock:
    """A mutable UTC clock for the service's injected `now` callable."""

    def __init__(self, now: datetime = NOW) -> None:
        self._now = now

    def __call__(self) -> datetime:
        return self._now

    def set(self, now: datetime) -> None:
        self._now = now


@dataclass
class FakeResolution:
    """Scripted current identity projection of one application's target."""

    state: TargetIdentityState = "resolved"
    canon_id: int = 100
    anchor_id: int | None = None
    title: str | None = "Synthetic Role"
    employer: str | None = "Example ApS"
    reason: str = ""


@dataclass
class FakeCreation:
    """Scripted resolution of one retained handle for creation."""

    canon_id: int = 100
    anchor_id: int = 0
    member_ids: tuple[int, ...] = (1,)


@dataclass
class FakeBasis:
    """One issued fake basis token: bound to a handle, a kind ("create" for
    creation/entry bases, "target" for application-bound first-submission
    bases) and — for target bases — the application ID, mirroring the real
    CatalogIdentity payload binding so wrong-kind and other-application
    bases are rejected exactly like the real validator rejects them."""

    handle_id: int
    kind: str
    app_id: int | None
    valid: bool = True


@dataclass
class FakeIdentity:
    """Typed fake of the task-04 `IdentityPort` plus its bound batch
    projection `project_application_rows` and bound first-submission
    validator `validate_target_basis` (the 04/05 seam task 13 wires).

    Scripting model:
    - `creation[handle]` — how a handle resolves for creation; bases are
      issued per handle and can be invalidated to simulate staleness.
    - `resolutions[app_id]` — per-application current projection override;
      when absent, the projection falls back to the scripted creation target
      matching the captured handle + anchor (realistic post-create state).
    - `role_contexts[app_id]` — scripted role context (None = none served).
    - `projection_calls` — recorded batch-projection calls (app ID lists).
    """

    creation: dict[int, FakeCreation] = field(default_factory=dict)
    resolutions: dict[int, FakeResolution] = field(default_factory=dict)
    role_contexts: dict[int, RoleContextOut | None] = field(default_factory=dict)
    projection_calls: list[list[int]] = field(default_factory=list)
    _basis_seq: int = 0
    _basises: dict[str, FakeBasis] = field(default_factory=dict)

    # -- basis issuance -----------------------------------------------------

    def _issue(self, handle_id: int, *, kind: str, app_id: int | None = None) -> str:
        self._basis_seq += 1
        token = f"fake-basis-{kind}-{handle_id}-{self._basis_seq}"
        self._basises[token] = FakeBasis(handle_id=handle_id, kind=kind, app_id=app_id)
        return token

    def invalidate(self, basis: str) -> None:
        entry = self._basises.get(basis)
        if entry is not None:
            self._basises[basis] = FakeBasis(
                handle_id=entry.handle_id, kind=entry.kind, app_id=entry.app_id, valid=False
            )

    # -- IdentityPort --------------------------------------------------------

    def issue_creation_basis(self, session: Session, handle_id: int, now: datetime) -> str | None:
        if handle_id not in self.creation:
            return None
        return self._issue(handle_id, kind="create")

    def resolve_creation(
        self, session: Session, handle_id: int, basis: str, now: datetime
    ) -> ResolvedTarget:
        entry = self._basises.get(basis)
        creation = self.creation.get(handle_id)
        if (
            entry is None
            or not entry.valid
            or entry.kind != "create"
            or entry.handle_id != handle_id
            or creation is None
        ):
            raise ApplicationError(
                "stale_basis",
                "the basis is invalid, superseded or for a different target; refresh and retry",
            )
        return ResolvedTarget(
            handle=handle_id,
            current_vacancy_id=creation.canon_id,
            anchor_occurrence_id=creation.anchor_id,
            member_ids=creation.member_ids,
        )

    def entry_context(self, session: Session, handle_id: int, now: datetime) -> EntryContextOut:
        creation = self.creation.get(handle_id)
        if creation is None:
            return EntryContextOut(
                handle=handle_id, state="missing", basis=None, reason="unknown handle"
            )
        resumable = self._find_resumable_by_canon(session, creation.canon_id)
        return EntryContextOut(
            handle=handle_id,
            state="resolved",
            basis=self._issue(handle_id, kind="create"),
            role_context=RoleContextOut(title="Synthetic Role", employer_label="Example ApS"),
            reason="",
            resumable_application_id=resumable[0].id if len(resumable) == 1 else None,
            conflict=len(resumable) > 1,
        )

    def _resolution_for(self, application: Application) -> FakeResolution:
        override = self.resolutions.get(application.id)
        if override is not None:
            return override
        creation = self.creation.get(application.target_handle)
        if creation is not None and creation.anchor_id == application.anchor_occurrence_id:
            return FakeResolution(
                state="resolved", canon_id=creation.canon_id, anchor_id=creation.anchor_id
            )
        return FakeResolution(state="missing", canon_id=0, title=None, employer=None)

    def revalidate_target(
        self, session: Session, application: Application, now: datetime
    ) -> TargetIdentityOut:
        res = self._resolution_for(application)
        basis = (
            self._issue(application.target_handle, kind="target", app_id=application.id)
            if res.state == "resolved"
            else None
        )
        return TargetIdentityOut(
            state=res.state,
            target_handle=application.target_handle,
            current_vacancy_id=res.canon_id if res.state == "resolved" else None,
            anchor_occurrence_id=res.anchor_id,
            reason=res.reason,
            basis=basis,
        )

    # -- bound first-submission validator (the 04/05/13 seam) ------------------

    def validate_target_basis(
        self, session: Session, application: Application, basis: str, now: datetime
    ) -> TargetIdentityOut:
        """Fake of CatalogIdentity.validate_target_basis, mirroring its check
        order: token binding first (unknown, invalidated, wrong kind, wrong
        handle or wrong application -> stale_basis), then the current
        projection state (ambiguous/unavailable/missing mapped like the real
        validator, anything else non-resolved -> stale_target)."""
        entry = self._basises.get(basis)
        if (
            entry is None
            or not entry.valid
            or entry.kind != "target"
            or entry.handle_id != application.target_handle
            or entry.app_id != application.id
        ):
            raise ApplicationError(
                "stale_basis",
                "the basis is invalid, superseded or for a different target; refresh and retry",
            )
        res = self._resolution_for(application)
        if res.state != "resolved":
            if res.state == "ambiguous":
                raise ApplicationError(
                    "ambiguous_target", "the target is ambiguous; choose explicitly"
                )
            if res.state == "unavailable":
                raise ApplicationError(
                    "unavailable", "the target is temporarily unavailable; retry shortly"
                )
            if res.state == "missing":
                raise ApplicationError("not_found", "application not found")
            raise ApplicationError(
                "stale_target",
                "the captured target no longer resolves as issued; refresh the application",
            )
        return TargetIdentityOut(
            state="resolved",
            target_handle=application.target_handle,
            current_vacancy_id=res.canon_id,
            anchor_occurrence_id=res.anchor_id,
            reason=res.reason,
            basis=self._issue(application.target_handle, kind="target", app_id=application.id),
        )

    def _find_resumable_by_canon(self, session: Session, canon_id: int) -> list[Application]:
        matches: list[Application] = []
        for app in session.execute(select(Application)).scalars():
            res = self._resolution_for(app)
            if res.state == "resolved" and res.canon_id == canon_id:
                matches.append(app)
        return matches

    def find_resumable(
        self, session: Session, target: ResolvedTarget, now: datetime
    ) -> Application | None:
        matches = self._find_resumable_by_canon(session, target.current_vacancy_id)
        if len(matches) > 1:
            raise ApplicationError(
                "conflict", "several applications resolve to this target; choose one explicitly"
            )
        return matches[0] if matches else None

    def current_role_context(
        self, session: Session, application: Application, now: datetime
    ) -> object | None:
        return self.role_contexts.get(application.id)

    # -- batch projection (the 04/05 seam, as a bound method) -------------------

    def project_application_rows(
        self, session: Session, applications: Sequence[Application], now: datetime
    ) -> dict[int, tuple[TargetIdentityState, str | None, str | None]]:
        self.projection_calls.append([app.id for app in applications])
        out: dict[int, tuple[TargetIdentityState, str | None, str | None]] = {}
        for app in applications:
            res = self._resolution_for(app)
            if res.state == "resolved":
                out[app.id] = (res.state, res.title, res.employer)
            else:
                out[app.id] = (res.state, None, None)
        return out


# Structural conformance with the frozen port (checked by mypy in CI on the
# roleradar package; kept here as documentation of the seam).
_fake_port_check: IdentityPort = FakeIdentity()


def make_service(
    engine: Engine, identity: FakeIdentity | None = None, clock: Clock | None = None
) -> tuple[ApplicationService, FakeIdentity, Clock]:
    """Wire the service exactly like task 13 does: engine, identity adapter,
    its bound batch projection, its bound first-submission validator, and the
    clock — one fake identity instance across reads and writes."""
    identity = identity or FakeIdentity()
    clock = clock or Clock()
    service = create_application_service(
        engine=engine,
        identity=identity,
        project_application_rows=identity.project_application_rows,
        validate_target_basis=identity.validate_target_basis,
        now=clock,
    )
    return service, identity, clock


def seed_occurrence(
    session_factory: sessionmaker, external_id: str = "synth-1", title: str = "Synthetic Role"
) -> tuple[int, int]:
    """Seed one synthetic vacancy + occurrence; return (occurrence_id, handle).

    Real rows are required because applications.anchor_occurrence_id is a real
    foreign key (ON DELETE SET NULL) — the erasure tests delete the occurrence.
    """
    with session_factory() as session:
        vacancy = Vacancy(
            title=title,
            employer_label="Example ApS",
            state=VacancyState.ACTIVE,
            created_at=NOW,
            updated_at=NOW,
        )
        session.add(vacancy)
        session.flush()
        occurrence = SourceOccurrence(
            source_key="freehire",
            external_id=external_id,
            vacancy_id=vacancy.id,
            title=title,
            first_observed_at=NOW,
            last_observed_at=NOW,
        )
        session.add(occurrence)
        session.flush()
        session.commit()
        return int(occurrence.id), int(vacancy.id)


def script_creation(
    session: Session, identity: FakeIdentity, handle: int, occurrence_id: int, canon_id: int
) -> str:
    """Script a handle resolution and return a fresh creation basis for it."""
    identity.creation[handle] = FakeCreation(
        canon_id=canon_id, anchor_id=occurrence_id, member_ids=(occurrence_id,)
    )
    basis = identity.issue_creation_basis(session, handle, NOW)
    assert basis is not None
    return basis
