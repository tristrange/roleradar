"""Vacancy identity and retention for the M07B application workspace (task 04).

`CatalogIdentity` implements the frozen read-only `IdentityPort` (ADR 0010)
over the retained PostgreSQL catalog. It resolves requested retained handles
under the caller's session, retention clock, scope and private exclusions;
issues and revalidates the opaque APPLICATION-creation basis (never the M07A
review token); captures the alias's own lawful anchor; follows ONLY the
captured occurrence across group changes; and projects the current target
identity and role context of existing applications. It makes zero provider
calls, performs no writes, and never guesses a join or performs a live lookup.

Scope (re-derived on every call, one snapshot per call):
- `restricted_sources(session, sources)` — the read-time retention visibility
  constraint (ADR 0004): occurrences of `remove_expired` sources whose
  provider expiry elapsed are hidden even before the physical purge.
- `excluded_vacancy_ids(session, exclusions)` — the M09 private read-boundary
  exclusion (ADR 0009): a vacancy tied to an excluded namespace is withheld
  whole; no association, content or link is exposed for it.

Basis binding: every basis is an HMAC-signed payload (the M07A
`roleradar.catalog.decisions.issue_basis` pattern) with a DEDICATED kind
(`application_create` / `application_target`) — an M07A review token is
rejected as `stale_basis`. The payload binds the exact handle, the resolved
canonical ID, the current member set, the captured anchor and a scope
fingerprint (sha256 over the sorted restricted/excluded sets), so issuance is
bound to the current scope and revalidated under the then-current scope at
write time. The signing key is per-process (a restart invalidates outstanding
bases, which answer typed 409 and are refreshed by a fresh read); task 13 must
construct ONE `CatalogIdentity` and share it between the entry reads and the
write-time revalidation.

Identity states (TargetIdentityState) — modeled explicitly:
- `resolved` — the captured anchor survives and the original handle still
  identifies the same current canonical vacancy; a fresh basis is issued.
- `unlinked` — the anchor was erased (FK ON DELETE SET NULL) or the handle is
  content-free: a private record without retained content or links; never
  re-linked automatically.
- `missing` — the original handle is unknown to the catalog (no vacancy row,
  no alias row) and no anchor survives.
- `stale` — the anchor still resolves, but the original handle no longer
  identifies the same canon (a split/retarget moved one reference): the
  capture-time invariant (anchor's group == handle's resolved canon, guaranteed
  by creation-time resolution) no longer holds, so any previously issued basis
  is stale. Canon and anchor are reported; no fresh basis is issued.
- `ambiguous` — the original handle is an alias in the explicit review-needed
  state (M07A parity: never silently redirect), or an alias without a lawful
  anchor of its own.
- `unavailable` — withheld by the private exclusion, or the group's membership
  currently depends on a retention-hidden occurrence (awaiting purge +
  replan). No canon is exposed.
- `conflict` — several distinct applications now resolve to the same current
  target; records stay independent (never auto-merged) and no basis is issued.

"Closed" is deliberately NOT an identity state: a resolved target projects its
closure through the role context's availability labels (ADR 0005); an
application is never evidence that a posting remains available.

Divergence from M07A decision resolution (deliberate, flagged for 13/15):
M07A `resolve_decision` follows a surviving captured occurrence even when the
original handle moved to another branch. For applications the handle/anchor
disagreement projects `stale` with no basis, because the first submission is
the irreversible external act and the wave-2 decisions require a fresh check
and explicit owner confirmation. Corrections among submitted statuses use the
application revision alone and remain possible in every state.

Batch seam for 05/13: `project_application_rows(session, applications, now)`
projects a bounded list page in a fixed number of queries (no per-row
fetches), with one extra bounded pass for out-of-page conflict candidates.
`validate_target_basis(session, application, basis, now)` is the write-time
revalidation of a first-submission basis under the writer lock (the service
holds the lock; this port stays read-only).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from roleradar.applications.contracts import (
    ApplicationError,
    EntryContextOut,
    OccurrenceAttributionOut,
    RoleContextOut,
    TargetIdentityOut,
    TargetIdentityState,
)
from roleradar.applications.ports import IdentityPort, ResolvedTarget
from roleradar.catalog.availability import occurrence_availability, vacancy_availability
from roleradar.catalog.decisions import (
    ActionTarget,
    ActionTargetError,
    is_retention_hidden,
    issue_basis,
    new_basis_key,
    parse_basis,
    reference_is_withheld,
    resolve_action_target,
)
from roleradar.catalog.policies import restricted_sources
from roleradar.catalog.service import resolve_projection
from roleradar.config import AvailabilitySettings, SourceConfig
from roleradar.exclusion import PrivateExclusions, excluded_vacancy_ids
from roleradar.models import (
    AliasState,
    Application,
    SourceOccurrence,
    Vacancy,
    VacancyAlias,
    VacancyClosureFact,
    VacancyState,
)

# Dedicated basis kinds — never the M07A "vacancy" / "decision" review tokens.
_BASIS_KIND_CREATE = "application_create"
_BASIS_KIND_TARGET = "application_target"

# Static, sanitized reasons (never echo input, provider content or SQL).
_REASON_RESOLVED = ""
_REASON_UNKNOWN_HANDLE = "this handle is unknown to the catalog"
_REASON_AMBIGUOUS_ALIAS = "this handle is an ambiguous alias and needs explicit review"
_REASON_UNRESOLVABLE_ALIAS = "this handle cannot currently be resolved unambiguously"
_REASON_NO_LAWFUL_ANCHOR = "this alias has no lawful anchor of its own"
_REASON_WITHHELD = "this target is withheld by the private read boundary and cannot take a write"
_REASON_RETENTION_CLEANUP = (
    "this target awaits retention cleanup; its membership is not yet settled"
)
_REASON_RETENTION_HIDDEN = "this target's content is currently retention-hidden"
_REASON_CONTENT_FREE = "this handle has no lawful content left"
_REASON_ANCHOR_ERASED = (
    "the captured occurrence was erased; the record is kept without retained content"
)
_REASON_HANDLE_GONE = (
    "the original handle is unknown to the catalog; the record is kept without retained content"
)
_REASON_ANCHOR_MISSING = (
    "the captured occurrence is gone; the record is kept without retained content"
)
_REASON_STALE = "the vacancy identity or membership changed since the basis was issued; refresh"
_REASON_CONFLICT = "several applications now resolve to this target; choose a record explicitly"
_REASON_ENTRY_CONFLICT = (
    "several applications already resolve to this target; choose a record explicitly"
)

# Static, sanitized error messages (ApplicationError never echoes input).
_MSG_STALE_BASIS = "the basis is no longer valid; refresh the entry context and retry"
_MSG_STALE_TARGET = "the target identity changed since the basis was issued; refresh and retry"
_MSG_NOT_FOUND = "the requested handle is unknown to the catalog"
_MSG_AMBIGUOUS = "the handle cannot be resolved unambiguously"
_MSG_UNAVAILABLE = "the target is currently unavailable"
_MSG_CONFLICT = "several records resolve to this target; choose one explicitly"

# States whose projection carries a cleanly resolved current canon.
_LINKED_STATES: frozenset[TargetIdentityState] = frozenset({"resolved", "stale", "conflict"})


@dataclass(frozen=True)
class _Scope:
    """One request snapshot of the retention clock's visibility policy."""

    restricted: frozenset[str]
    excluded: frozenset[int]
    fingerprint: str


@dataclass(frozen=True)
class _HandleResolution:
    """The creation-time resolution of one requested retained handle."""

    state: TargetIdentityState
    reason: str
    target: ActionTarget | None = None  # set only when state == "resolved"


@dataclass(frozen=True)
class _AppProjection:
    """The current identity projection of one application's captured target."""

    state: TargetIdentityState
    reason: str
    canon: int | None  # current canonical vacancy when the anchor resolves cleanly
    anchor: int | None  # the stored captured anchor (null once erased)
    member_ids: tuple[int, ...]  # current members of the canon when cleanly resolved
    vacancy: Vacancy | None  # the canon vacancy when cleanly resolved


@dataclass
class _Ctx:
    """Preloaded catalog data for a batch of application projections.

    One bounded set of queries per load pass; the single-item and batch paths
    share this exactly so list rows and detail reads can never drift apart.
    """

    scope: _Scope
    now: datetime
    occurrences: dict[int, SourceOccurrence] = field(default_factory=dict)
    vacancies: dict[int, Vacancy] = field(default_factory=dict)
    aliases: dict[int, VacancyAlias] = field(default_factory=dict)
    closure_facts: dict[int, list[VacancyClosureFact]] = field(default_factory=dict)
    role_cache: dict[int, RoleContextOut] = field(default_factory=dict)
    title_employer_cache: dict[int, tuple[str | None, str | None]] = field(default_factory=dict)


def _scope_fingerprint(restricted: frozenset[str], excluded: frozenset[int]) -> str:
    """Bind a basis to the exact scope snapshot it was issued under."""
    raw = json.dumps(
        {"restricted": sorted(restricted), "excluded": sorted(excluded)},
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _creation_payload(target: ActionTarget, fingerprint: str) -> dict[str, Any]:
    """The application-creation basis payload: exact handle, resolved canon,
    current member set, captured anchor and scope fingerprint."""
    return {
        "v": 1,
        "kind": _BASIS_KIND_CREATE,
        "handle": target.handle,
        "canon": target.vacancy.id,
        "members": list(target.member_ids),
        "anchor": target.anchor.id,
        "scope": fingerprint,
    }


def _target_payload(app: Application, proj: _AppProjection, fingerprint: str) -> dict[str, Any]:
    """The first-submission basis payload for an existing application: the
    record's own ID and handle, its captured anchor, the current canon and
    member set, and the scope fingerprint."""
    return {
        "v": 1,
        "kind": _BASIS_KIND_TARGET,
        "app": app.id,
        "handle": app.target_handle,
        "anchor": app.anchor_occurrence_id,
        "canon": proj.canon,
        "members": list(proj.member_ids),
        "scope": fingerprint,
    }


def _alias_target_id(alias: VacancyAlias, ctx: _Ctx) -> int | None:
    """The canon an alias currently points at (mirrors the catalog's alias
    resolution: the alias's own anchor when it survives, then the recorded
    current handle), regardless of that vacancy's state."""
    if alias.anchor_occurrence_id is not None:
        anchor = ctx.occurrences.get(alias.anchor_occurrence_id)
        if anchor is not None:
            return anchor.vacancy_id
    return alias.current_vacancy_id


def _withheld_ctx(
    handle_id: int,
    anchor_id: int | None,
    alias: VacancyAlias | None,
    ctx: _Ctx,
) -> bool:
    """Private-exclusion check over preloaded data; mirrors
    `roleradar.catalog.decisions.reference_is_withheld` exactly so the batch
    path and the single-item path apply the same policy."""
    excluded = ctx.scope.excluded
    if not excluded:
        return False
    if handle_id in excluded:
        return True
    if alias is not None:
        if alias.current_vacancy_id in excluded:
            return True
        target_id = _alias_target_id(alias, ctx)
        if target_id is not None and target_id in excluded:
            return True
    if anchor_id is None:
        return False
    anchor = ctx.occurrences.get(anchor_id)
    return anchor is not None and anchor.vacancy_id in excluded


def _handle_current_canon(
    handle_vac: Vacancy | None, alias: VacancyAlias | None, ctx: _Ctx
) -> int | None:
    """The ACTIVE canon the original handle itself currently resolves to, or
    None when it resolves to nothing lawful (gone, content-free, unsettled)."""
    if handle_vac is not None:
        return handle_vac.id if handle_vac.state == VacancyState.ACTIVE else None
    if alias is None:
        return None
    target_id = _alias_target_id(alias, ctx)
    if target_id is None:
        return None
    target = ctx.vacancies.get(target_id)
    if target is None or target.state != VacancyState.ACTIVE:
        return None
    return target.id


def _content_free_ctx(handle_vac: Vacancy | None, alias: VacancyAlias | None, ctx: _Ctx) -> bool:
    """Whether the original handle (directly or through its alias target) is a
    content-free handle — mirrors the no-anchor branch of M07A resolution."""
    if handle_vac is not None:
        return handle_vac.state == VacancyState.CONTENT_FREE
    if alias is not None:
        target_id = _alias_target_id(alias, ctx)
        target = ctx.vacancies.get(target_id) if target_id is not None else None
        if target is not None and target.state == VacancyState.CONTENT_FREE:
            return True
    return False


def _anchor_resolution(app: Application, ctx: _Ctx) -> _AppProjection:
    """Project one application's captured target, following ONLY the captured
    occurrence across group changes. No conflict check here (see
    `_project_with_conflict`); never guesses a join, never re-links."""
    handle_id = app.target_handle
    anchor_id = app.anchor_occurrence_id
    handle_vac = ctx.vacancies.get(handle_id)
    alias = ctx.aliases.get(handle_id)

    # 1. Withheld by the private read boundary: no association is exposed.
    if _withheld_ctx(handle_id, anchor_id, alias, ctx):
        return _AppProjection("unavailable", _REASON_WITHHELD, None, anchor_id, (), None)

    # 2. An explicit ambiguous (review-needed) original alias is respected:
    #    never silently redirect (M07A parity).
    if handle_vac is None and alias is not None and alias.state == AliasState.REVIEW_NEEDED.value:
        return _AppProjection("ambiguous", _REASON_AMBIGUOUS_ALIAS, None, anchor_id, (), None)

    # 3. Follow ONLY the captured occurrence.
    if anchor_id is None:
        # The anchor was erased (ON DELETE SET NULL) or never existed. The
        # record stays a private unlinked entry; a later catalog anchor or
        # alias fallback never repairs it.
        if handle_vac is None and alias is None:
            return _AppProjection("missing", _REASON_HANDLE_GONE, None, None, (), None)
        if _content_free_ctx(handle_vac, alias, ctx):
            return _AppProjection("unlinked", _REASON_CONTENT_FREE, None, None, (), None)
        return _AppProjection("unlinked", _REASON_ANCHOR_ERASED, None, None, (), None)
    anchor = ctx.occurrences.get(anchor_id)
    if anchor is None:
        # Defensive: the FK clears the pointer on delete; never repair silently.
        return _AppProjection("unlinked", _REASON_ANCHOR_MISSING, None, None, (), None)
    group = ctx.vacancies.get(anchor.vacancy_id)
    if group is None:
        return _AppProjection("unlinked", _REASON_ANCHOR_MISSING, None, None, (), None)
    members = list(group.occurrences)
    if any(is_retention_hidden(o, ctx.now, ctx.scope.restricted) for o in members):
        # Persisted membership can still depend on the hidden occurrence:
        # suspend until the existing purge and replan settle it.
        return _AppProjection("unavailable", _REASON_RETENTION_CLEANUP, None, anchor_id, (), None)
    if group.state != VacancyState.ACTIVE or not members:
        return _AppProjection("unlinked", _REASON_CONTENT_FREE, None, anchor_id, (), None)
    canon = group.id
    member_ids = tuple(sorted(o.id for o in members))

    # 4. The capture-time invariant (guaranteed at creation: the captured
    #    anchor belonged to the handle's resolved canon) must still hold.
    #    A split or retarget that moved exactly one reference makes any
    #    previously issued basis stale; the record still follows its anchor.
    if _handle_current_canon(handle_vac, alias, ctx) != canon:
        return _AppProjection("stale", _REASON_STALE, canon, anchor_id, member_ids, group)
    return _AppProjection("resolved", _REASON_RESOLVED, canon, anchor_id, member_ids, group)


class CatalogIdentity:
    """The read-only identity adapter (task 04). Implements `IdentityPort`.

    Constructor (for task 13): `CatalogIdentity(sources, exclusions=None, *,
    basis_key=None)` — `sources` is the configured source map (retention
    policy, availability settings, display names), `exclusions` the M09
    `PrivateExclusions` (None in loopback-local mode), and `basis_key` an
    optional HMAC key (defaults to a fresh per-process key). Construct ONE
    instance and share it between the entry-context reads and the service's
    write-time revalidation so issued bases verify.
    """

    def __init__(
        self,
        sources: dict[str, SourceConfig],
        exclusions: PrivateExclusions | None = None,
        *,
        basis_key: bytes | None = None,
    ) -> None:
        self._sources = sources
        self._exclusions = exclusions
        # Per-process signing key: a restart invalidates outstanding bases,
        # which then answer typed 409 and are refreshed by a fresh read.
        self._key = basis_key if basis_key is not None else new_basis_key()

    # -- scope ---------------------------------------------------------------

    def _scope(self, session: Session) -> _Scope:
        restricted = restricted_sources(session, self._sources)
        excluded = excluded_vacancy_ids(session, self._exclusions)
        return _Scope(
            restricted=restricted,
            excluded=excluded,
            fingerprint=_scope_fingerprint(restricted, excluded),
        )

    def _settings_for(self, source_key: str) -> AvailabilitySettings:
        cfg = self._sources.get(source_key)
        return cfg.availability if cfg is not None else AvailabilitySettings()

    def _source_name(self, source_key: str) -> str:
        cfg = self._sources.get(source_key)
        return cfg.display_name if cfg is not None else source_key

    # -- creation-time handle resolution ------------------------------------

    def _resolve_handle(
        self, session: Session, handle_id: int, now: datetime, scope: _Scope
    ) -> _HandleResolution:
        """Resolve the exact requested handle for creation, reusing the M07A
        eligibility rules (`resolve_action_target`) so review actions and
        application creation can never drift apart on eligibility."""
        if reference_is_withheld(session, handle_id, None, scope.excluded):
            return _HandleResolution("unavailable", _REASON_WITHHELD)
        try:
            target = resolve_action_target(
                session, handle_id, now, scope.restricted, excluded=scope.excluded
            )
        except ActionTargetError as error:
            return self._classify_handle_error(session, handle_id, error)
        return _HandleResolution("resolved", _REASON_RESOLVED, target)

    def _classify_handle_error(
        self, session: Session, handle_id: int, error: ActionTargetError
    ) -> _HandleResolution:
        """Map the eligibility failure to an explicit identity state. Only the
        typed code is used — the catalog error's message (which names IDs) is
        never propagated."""
        code = error.code
        if code == "unknown_target":
            return _HandleResolution("missing", _REASON_UNKNOWN_HANDLE)
        if code == "ambiguous_target":
            alias = session.get(VacancyAlias, handle_id)
            if alias is not None and alias.state == AliasState.REVIEW_NEEDED.value:
                return _HandleResolution("ambiguous", _REASON_AMBIGUOUS_ALIAS)
            return _HandleResolution("ambiguous", _REASON_UNRESOLVABLE_ALIAS)
        if code == "withheld_private_exclusion":
            return _HandleResolution("unavailable", _REASON_WITHHELD)
        if code == "awaiting_retention_cleanup":
            return _HandleResolution("unavailable", _REASON_RETENTION_CLEANUP)
        if code == "no_lawful_anchor":
            return _HandleResolution("ambiguous", _REASON_NO_LAWFUL_ANCHOR)
        if code == "not_retained":
            # Distinguish a content-free handle (unlinked) from a handle whose
            # members are all retention-hidden (unavailable).
            if self._handle_is_content_free(session, handle_id):
                return _HandleResolution("unlinked", _REASON_CONTENT_FREE)
            return _HandleResolution("unavailable", _REASON_RETENTION_HIDDEN)
        return _HandleResolution("unavailable", _REASON_RETENTION_HIDDEN)

    def _handle_is_content_free(self, session: Session, handle_id: int) -> bool:
        vac = session.get(Vacancy, handle_id)
        if vac is not None:
            return vac.state == VacancyState.CONTENT_FREE
        alias = session.get(VacancyAlias, handle_id)
        if alias is None:
            return False
        target_id: int | None = None
        if alias.anchor_occurrence_id is not None:
            anchor = session.get(SourceOccurrence, alias.anchor_occurrence_id)
            if anchor is not None:
                target_id = anchor.vacancy_id
        if target_id is None:
            target_id = alias.current_vacancy_id
        if target_id is None:
            return False
        target = session.get(Vacancy, target_id)
        return target is not None and target.state == VacancyState.CONTENT_FREE

    @staticmethod
    def _creation_error(resolution: _HandleResolution) -> ApplicationError:
        """Map a failed write-time re-resolution to the typed error."""
        if resolution.state == "missing":
            return ApplicationError("not_found", _MSG_NOT_FOUND)
        if resolution.state == "ambiguous":
            return ApplicationError("ambiguous_target", _MSG_AMBIGUOUS)
        if resolution.state == "unavailable":
            return ApplicationError("unavailable", _MSG_UNAVAILABLE)
        # unlinked (content-free): the identity changed since issuance.
        return ApplicationError("stale_target", _MSG_STALE_TARGET)

    # -- IdentityPort: creation basis ----------------------------------------

    def issue_creation_basis(self, session: Session, handle_id: int, now: datetime) -> str | None:
        """Issue a fresh opaque APPLICATION-CREATION basis for an eligible
        retained handle, or None when the handle cannot currently start an
        application. This is NOT the M07A review token."""
        scope = self._scope(session)
        resolution = self._resolve_handle(session, handle_id, now, scope)
        if resolution.target is None:
            return None
        return issue_basis(self._key, _creation_payload(resolution.target, scope.fingerprint))

    def resolve_creation(
        self, session: Session, handle_id: int, basis: str, now: datetime
    ) -> ResolvedTarget:
        """Revalidate a creation basis UNDER the writer lock and return the
        resolved target. The handle is re-resolved under the current scope and
        the payload re-derived; any change since issuance is a typed stale."""
        scope = self._scope(session)
        payload = parse_basis(self._key, basis)
        if payload is None or payload.get("kind") != _BASIS_KIND_CREATE:
            # Malformed, wrongly signed, or a foreign token (e.g. an M07A
            # review basis) — never echoed back.
            raise ApplicationError("stale_basis", _MSG_STALE_BASIS)
        if payload.get("handle") != handle_id:
            raise ApplicationError("stale_basis", _MSG_STALE_BASIS)
        resolution = self._resolve_handle(session, handle_id, now, scope)
        if resolution.target is None:
            raise self._creation_error(resolution)
        target = resolution.target
        if payload.get("scope") != scope.fingerprint:
            raise ApplicationError("stale_basis", _MSG_STALE_BASIS)
        if payload.get("canon") != target.vacancy.id or payload.get("anchor") != target.anchor.id:
            raise ApplicationError("stale_target", _MSG_STALE_TARGET)
        if payload.get("members") != list(target.member_ids):
            raise ApplicationError("stale_basis", _MSG_STALE_BASIS)
        return ResolvedTarget(
            handle=handle_id,
            current_vacancy_id=target.vacancy.id,
            anchor_occurrence_id=target.anchor.id,
            member_ids=target.member_ids,
        )

    # -- IdentityPort: entry context ------------------------------------------

    def entry_context(self, session: Session, handle_id: int, now: datetime) -> EntryContextOut:
        """The read-only creation-context projection for
        GET /applications/entry/{handle}: exact handle, current identity state,
        a fresh creation basis (when eligible), the role context for display
        binding, and create-or-resume / conflict information."""
        scope = self._scope(session)
        resolution = self._resolve_handle(session, handle_id, now, scope)
        if resolution.target is None:
            return EntryContextOut(
                handle=handle_id,
                state=resolution.state,
                basis=None,
                role_context=None,
                reason=resolution.reason,
                resumable_application_id=None,
                conflict=False,
            )
        target = resolution.target
        canon = target.vacancy.id
        resolving = self._applications_resolving_to(session, canon, target.member_ids, now, scope)
        if len(resolving) >= 2:
            # Several distinct records resolve here; the owner chooses
            # explicitly on the board (no auto-merge, no guessed resume).
            return EntryContextOut(
                handle=handle_id,
                state="conflict",
                basis=None,
                role_context=None,
                reason=_REASON_ENTRY_CONFLICT,
                resumable_application_id=None,
                conflict=True,
            )
        basis = issue_basis(self._key, _creation_payload(target, scope.fingerprint))
        role = self._role_context(session, target.vacancy, scope, now)
        return EntryContextOut(
            handle=handle_id,
            state="resolved",
            basis=basis,
            role_context=role,
            reason=_REASON_RESOLVED,
            resumable_application_id=resolving[0].id if resolving else None,
            conflict=False,
        )

    # -- application projection machinery --------------------------------------

    def _load_ctx(
        self,
        session: Session,
        apps: Sequence[Application],
        scope: _Scope,
        now: datetime,
        ctx: _Ctx | None = None,
    ) -> _Ctx:
        """Batch-load everything the projections of `apps` need: aliases for
        the original handles, the captured anchors, the involved vacancies
        with their occurrences, and closure facts. A fixed number of queries
        per pass — never per row."""
        if ctx is None:
            ctx = _Ctx(scope=scope, now=now)
        handle_ids = {a.target_handle for a in apps}
        anchor_ids = {a.anchor_occurrence_id for a in apps if a.anchor_occurrence_id is not None}
        if handle_ids:
            alias_rows = session.execute(
                select(VacancyAlias).where(VacancyAlias.old_vacancy_id.in_(handle_ids))
            ).scalars()
            for alias in alias_rows:
                ctx.aliases[alias.old_vacancy_id] = alias
                if alias.anchor_occurrence_id is not None:
                    anchor_ids.add(alias.anchor_occurrence_id)
        if anchor_ids:
            occ_rows = session.execute(
                select(SourceOccurrence).where(SourceOccurrence.id.in_(anchor_ids))
            ).scalars()
            for occ in occ_rows:
                ctx.occurrences[occ.id] = occ
        vacancy_ids = {o.vacancy_id for o in ctx.occurrences.values()} | set(handle_ids)
        for alias in ctx.aliases.values():
            if alias.current_vacancy_id is not None:
                vacancy_ids.add(alias.current_vacancy_id)
        new_vacancy_ids = vacancy_ids - set(ctx.vacancies.keys())
        if new_vacancy_ids:
            vac_rows = session.execute(
                select(Vacancy)
                .where(Vacancy.id.in_(new_vacancy_ids))
                .options(selectinload(Vacancy.occurrences))
            ).scalars()
            for vac in vac_rows:
                ctx.vacancies[vac.id] = vac
                for occ in vac.occurrences:
                    ctx.occurrences[occ.id] = occ
        new_closure_ids = set(ctx.vacancies.keys()) - set(ctx.closure_facts.keys())
        if new_closure_ids:
            fact_rows = session.execute(
                select(VacancyClosureFact).where(VacancyClosureFact.vacancy_id.in_(new_closure_ids))
            ).scalars()
            for fact in fact_rows:
                ctx.closure_facts.setdefault(fact.vacancy_id, []).append(fact)
        return ctx

    def _project_with_conflict(
        self, session: Session, apps: Sequence[Application], now: datetime, scope: _Scope
    ) -> tuple[dict[int, _AppProjection], _Ctx]:
        """Project a batch of applications, adding the conflict check: one
        extra bounded pass loads out-of-page records whose captured anchor
        sits in a involved group, so a list page sees the same conflict policy
        as a single-item read."""
        page = list(apps)
        ctx = self._load_ctx(session, page, scope, now)
        projs: dict[int, _AppProjection] = {}
        for app in page:
            projs[app.id] = _anchor_resolution(app, ctx)
        member_union: set[int] = set()
        for proj in projs.values():
            if proj.canon is not None:
                member_union.update(proj.member_ids)
        all_apps = list(page)
        if member_union:
            page_ids = {a.id for a in page}
            candidates = (
                session.execute(
                    select(Application)
                    .where(Application.anchor_occurrence_id.in_(member_union))
                    .order_by(Application.id)
                )
                .scalars()
                .all()
            )
            extra = [c for c in candidates if c.id not in page_ids]
            if extra:
                self._load_ctx(session, extra, scope, now, ctx=ctx)
                all_apps.extend(extra)
                for app in extra:
                    projs[app.id] = _anchor_resolution(app, ctx)
        # Count how many distinct records currently resolve to each canon.
        counts: dict[int, int] = {}
        for app in all_apps:
            proj = projs[app.id]
            if proj.canon is not None:
                counts[proj.canon] = counts.get(proj.canon, 0) + 1
        result: dict[int, _AppProjection] = {}
        for app in page:
            proj = projs[app.id]
            if (
                proj.state == "resolved"
                and proj.canon is not None
                and counts.get(proj.canon, 0) >= 2
            ):
                proj = _AppProjection(
                    "conflict",
                    _REASON_CONFLICT,
                    proj.canon,
                    proj.anchor,
                    proj.member_ids,
                    proj.vacancy,
                )
            result[app.id] = proj
        return result, ctx

    def _applications_resolving_to(
        self,
        session: Session,
        canon: int,
        member_ids: tuple[int, ...],
        now: datetime,
        scope: _Scope,
    ) -> list[Application]:
        """The distinct records whose captured anchor currently resolves to
        `canon` under the same policy and exclusions as single-item reads."""
        if not member_ids:
            return []
        candidates = (
            session.execute(
                select(Application)
                .where(Application.anchor_occurrence_id.in_(member_ids))
                .order_by(Application.id)
            )
            .scalars()
            .all()
        )
        if not candidates:
            return []
        ctx = self._load_ctx(session, candidates, scope, now)
        return [c for c in candidates if _anchor_resolution(c, ctx).canon == canon]

    # -- role context (read projection; never persisted) -----------------------

    def _role_context(
        self,
        session: Session,
        vacancy: Vacancy,
        scope: _Scope,
        now: datetime,
        ctx: _Ctx | None = None,
    ) -> RoleContextOut:
        """The current permissible role context for a resolved canon: display
        fields re-resolved from the retention-visible members only, the typed
        availability projection, and per-occurrence attribution with separate
        original listing vs apply links."""
        if ctx is not None and vacancy.id in ctx.role_cache:
            return ctx.role_cache[vacancy.id]
        if ctx is None:
            ctx = _Ctx(scope=scope, now=now)
            ctx.vacancies[vacancy.id] = vacancy
            for occ in vacancy.occurrences:
                ctx.occurrences[occ.id] = occ
            facts = (
                session.execute(
                    select(VacancyClosureFact).where(VacancyClosureFact.vacancy_id == vacancy.id)
                )
                .scalars()
                .all()
            )
            ctx.closure_facts[vacancy.id] = list(facts)
        visible = [
            o for o in vacancy.occurrences if not is_retention_hidden(o, now, scope.restricted)
        ]
        projection = resolve_projection(visible)
        pairs = [
            (o, occurrence_availability(o, now, self._settings_for(o.source_key))) for o in visible
        ]
        avail = vacancy_availability(
            pairs, now=now, closure_facts=ctx.closure_facts.get(vacancy.id, [])
        )
        role = RoleContextOut(
            title=projection.title,
            employer_label=projection.employer_label,
            work_mode=projection.work_mode.value,
            denmark_eligibility=projection.denmark_eligibility.value,
            availability_state=avail.state.value,
            availability_reason=avail.reason,
            occurrences=[
                OccurrenceAttributionOut(
                    source_key=o.source_key,
                    source_name=self._source_name(o.source_key),
                    listing_url=o.listing_url,
                    apply_url=o.apply_url,
                    observed_at=o.last_observed_at,
                )
                for o in sorted(visible, key=lambda o: (o.source_key, o.id))
            ],
        )
        ctx.role_cache[vacancy.id] = role
        return role

    def _title_employer(self, vacancy: Vacancy, ctx: _Ctx) -> tuple[str | None, str | None]:
        """Minimal current display fields for list rows, re-resolved from the
        retention-visible members only (cached per canon within the call)."""
        cached = ctx.title_employer_cache.get(vacancy.id)
        if cached is not None:
            return cached
        visible = [
            o
            for o in vacancy.occurrences
            if not is_retention_hidden(o, ctx.now, ctx.scope.restricted)
        ]
        projection = resolve_projection(visible)
        result = (projection.title, projection.employer_label)
        ctx.title_employer_cache[vacancy.id] = result
        return result

    # -- IdentityPort: existing-application projections -------------------------

    def revalidate_target(
        self, session: Session, application: Application, now: datetime
    ) -> TargetIdentityOut:
        """Project the CURRENT identity of an existing application's captured
        target and issue a fresh basis for the next mutation when the target
        can take one (state `resolved` only)."""
        scope = self._scope(session)
        projs, _ctx = self._project_with_conflict(session, [application], now, scope)
        proj = projs[application.id]
        basis: str | None = None
        if proj.state == "resolved":
            basis = issue_basis(self._key, _target_payload(application, proj, scope.fingerprint))
        return TargetIdentityOut(
            state=proj.state,
            target_handle=application.target_handle,
            current_vacancy_id=proj.canon,
            anchor_occurrence_id=proj.anchor,
            reason=proj.reason,
            basis=basis,
        )

    def find_resumable(
        self, session: Session, target: ResolvedTarget, now: datetime
    ) -> Application | None:
        """The existing application that already resolves to the same
        unambiguous current target (create-or-resume), or None. Raises
        ApplicationError(`conflict`) when several distinct records resolve
        there — applications are never auto-merged."""
        scope = self._scope(session)
        resolving = self._applications_resolving_to(
            session, target.current_vacancy_id, target.member_ids, now, scope
        )
        if len(resolving) >= 2:
            raise ApplicationError("conflict", _MSG_CONFLICT)
        return resolving[0] if resolving else None

    def current_role_context(
        self, session: Session, application: Application, now: datetime
    ) -> RoleContextOut | None:
        """The current permissible role context for a still-resolved target,
        as a read projection. None when the target no longer lawfully
        resolves — an unlinked response lets no job payload escape."""
        scope = self._scope(session)
        projs, ctx = self._project_with_conflict(session, [application], now, scope)
        proj = projs[application.id]
        if proj.vacancy is None or proj.state not in _LINKED_STATES:
            return None
        return self._role_context(session, proj.vacancy, scope, now, ctx=ctx)

    # -- concrete extras for 05/13 (the shared IdentityPort is unchanged) ------

    def validate_target_basis(
        self, session: Session, application: Application, basis: str, now: datetime
    ) -> TargetIdentityOut:
        """Write-time revalidation of a first-submission basis UNDER the
        writer lock (the service holds the lock; this port stays read-only).
        Re-projects the application's current target and re-derives the
        payload; any change since issuance is a typed stale. Returns the fresh
        projection on success."""
        scope = self._scope(session)
        payload = parse_basis(self._key, basis)
        if payload is None or payload.get("kind") != _BASIS_KIND_TARGET:
            raise ApplicationError("stale_basis", _MSG_STALE_BASIS)
        if payload.get("app") != application.id or payload.get("handle") != (
            application.target_handle
        ):
            raise ApplicationError("stale_basis", _MSG_STALE_BASIS)
        projs, _ctx = self._project_with_conflict(session, [application], now, scope)
        proj = projs[application.id]
        if proj.state != "resolved" or proj.vacancy is None:
            if proj.state == "ambiguous":
                raise ApplicationError("ambiguous_target", _MSG_AMBIGUOUS)
            if proj.state == "unavailable":
                raise ApplicationError("unavailable", _MSG_UNAVAILABLE)
            if proj.state == "missing":
                raise ApplicationError("not_found", _MSG_NOT_FOUND)
            # unlinked / stale / conflict: the identity changed since issuance.
            raise ApplicationError("stale_target", _MSG_STALE_TARGET)
        if payload.get("scope") != scope.fingerprint:
            raise ApplicationError("stale_basis", _MSG_STALE_BASIS)
        if payload.get("canon") != proj.canon or payload.get("anchor") != (
            application.anchor_occurrence_id
        ):
            raise ApplicationError("stale_target", _MSG_STALE_TARGET)
        if payload.get("members") != list(proj.member_ids):
            raise ApplicationError("stale_basis", _MSG_STALE_BASIS)
        return TargetIdentityOut(
            state="resolved",
            target_handle=application.target_handle,
            current_vacancy_id=proj.canon,
            anchor_occurrence_id=proj.anchor,
            reason=_REASON_RESOLVED,
            basis=issue_basis(self._key, _target_payload(application, proj, scope.fingerprint)),
        )

    def project_application_rows(
        self, session: Session, applications: Sequence[Application], now: datetime
    ) -> dict[int, tuple[TargetIdentityState, str | None, str | None]]:
        """Batch seam for 05/13: project one bounded list page.

        Returns `{application_id: (state, current_title, current_employer)}`.
        Title/employer are served only for lawfully linked records (resolved /
        stale / conflict) and are null when unlinked, withheld or missing.
        Processing is one bounded page plus one bounded conflict-candidate
        pass — a fixed number of queries, never per-row fetches — under the
        same policy and exclusions as single-item reads.
        """
        page = list(applications)
        if not page:
            return {}
        scope = self._scope(session)
        projs, ctx = self._project_with_conflict(session, page, now, scope)
        out: dict[int, tuple[TargetIdentityState, str | None, str | None]] = {}
        for app in page:
            proj = projs[app.id]
            title: str | None = None
            employer: str | None = None
            if proj.vacancy is not None and proj.state in _LINKED_STATES:
                title, employer = self._title_employer(proj.vacancy, ctx)
            out[app.id] = (proj.state, title, employer)
        return out


__all__ = ["CatalogIdentity", "identity_port_of"]


def identity_port_of(adapter: CatalogIdentity) -> IdentityPort:
    """Typed upcast for integrators (task 13). This assignment is also the
    static conformance check: mypy (strict) verifies here that
    `CatalogIdentity` satisfies every method of the frozen `IdentityPort`."""
    return adapter
