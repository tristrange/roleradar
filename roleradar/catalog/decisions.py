"""Personal vacancy decisions: resolution, grouping and action bases (ADR 0008, M07A).

One row per personal decision lives in `vacancy_decisions` (migration
`0008_vacancy_decisions`): a unique never-reused ID, a state of `saved` or
`dismissed`, the UTC decision time, the original requested vacancy HANDLE, and
the occurrence anchor captured at decision time. No provider content is ever
stored on a decision (ADR 0008): no title, employer, provider identifier, URL,
description, rank, eligibility or availability.

Resolution (once per request, against one retention clock and scope):

- The captured occurrence is the ONLY basis for automatically following a
  decision to a current canonical group: use its current membership. A later
  catalog anchor or alias fallback never repairs a lost (erased) anchor.
- If the original handle is now an alias, an explicit ambiguous (review-needed)
  alias state is respected: the decision is unresolved, never silently
  redirected.
- A group containing a retention-hidden persisted occurrence is SUSPENDED:
  persisted membership can still depend on the hidden occurrence, so the
  decision is projected without provider content until the existing purge and
  replan settle membership. When a lawful captured anchor survives, it resolves
  against the resulting group.
- A group with no lawful content left (content-free handle) keeps the decision
  as a REFERENCE-ONLY entry ("Details unavailable") carrying only the local
  reference, decision date and explanation — the absence of details records no
  lifecycle fact.
- A missing/ambiguous anchor or ambiguous original alias keeps the prior choice
  visible as "Reference needs review" with no effect on discovery. There is no
  automatic reassignment and no lookalike search.

Grouping folds agreeing decisions by their current canonical ID. A group with
both states is a CONFLICT: one entry with both states and dates and an explicit
"Restore both decisions" action; conflicted and unlinked dismissals leave
discovery visible. Each stored decision retains its own anchor, so a later
identity correction (merge/split) can resolve a conflict on its own.

Action bases are compact, server-issued, opaque values (HMAC-signed payloads)
that the client cannot reinterpret: they bind the exact requested handle or
decision ID, the resolved identity context (canonical ID, member IDs, eligible
action anchor) and the affected decision set with its current association. A
reference action additionally binds the decision's complete captured occurrence
association (handle status plus the anchor's current canonical group and member
set), so an interleaved association change is stale even when the coarse
resolution status and reason are unchanged. On a write, the payload is
re-derived under the writer lock and compared, so a changed membership, alias
resolution, anchor eligibility, association or decision set is a typed stale
(409) response requiring a fresh read.
"""

from __future__ import annotations

import base64
import enum
import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from roleradar.models import (
    AliasState,
    DecisionState,
    SourceOccurrence,
    Vacancy,
    VacancyAlias,
    VacancyDecision,
    VacancyState,
)

# Maximum accepted length of an opaque action basis / undo receipt string.
MAX_BASIS_LENGTH = 8192
MAX_RECEIPT_LENGTH = 256
# Undo receipts live at most ten minutes in the local API process.
UNDO_RECEIPT_MAX_AGE_SECONDS = 600


class DecisionStatus(enum.StrEnum):
    """Resolution status of one decision against the current catalog."""

    RESOLVED = "resolved"  # follows its captured occurrence to a current group
    REFERENCE_ONLY = "reference_only"  # associated group has no lawful content left
    UNRESOLVED = "unresolved"  # association cannot be determined (needs review)
    SUSPENDED = "suspended"  # group awaits retention cleanup (purge + replan)
    # M09 (ADR 0009 follow-up): the resolved group is withheld by the private
    # read-boundary exclusion. Rendered as a content-free, non-actionable
    # reference; never carries provider content and never takes an action.
    EXCLUDED = "excluded"


# Human-readable labels for the reference-only / unresolved review rows.
REFERENCE_LABELS = {
    DecisionStatus.REFERENCE_ONLY: "Details unavailable",
    DecisionStatus.UNRESOLVED: "Reference needs review",
    DecisionStatus.SUSPENDED: "Awaiting retention cleanup",
    DecisionStatus.EXCLUDED: "Withheld in private mode",
}


def is_retention_hidden(occ: SourceOccurrence, now: datetime, restricted: frozenset[str]) -> bool:
    """Read-time retention visibility (ADR 0004): an occurrence of a
    remove_expired source whose provider expiry has elapsed is hidden — even
    before the physical purge runs."""
    return occ.source_key in restricted and occ.expires_at is not None and occ.expires_at < now


@dataclass(frozen=True)
class ResolvedDecision:
    """One decision resolved against the current catalog state."""

    decision: VacancyDecision
    status: DecisionStatus
    # The current canonical group for RESOLVED decisions; None otherwise.
    vacancy: Vacancy | None
    # Machine-readable reason for non-resolved statuses.
    reason: str = ""

    @property
    def state(self) -> str:
        return self.decision.state

    @property
    def decided_at(self) -> datetime:
        return self.decision.decided_at


def _vacancy_with_occurrences(session: Session, vacancy_id: int) -> Vacancy | None:
    return session.get(Vacancy, vacancy_id, options=[selectinload(Vacancy.occurrences)])


def reference_is_withheld(
    session: Session,
    handle_id: int,
    occurrence_id: int | None,
    excluded: frozenset[int] | None,
) -> bool:
    """Check all recorded associations before exposing or changing a reference."""
    if not excluded:
        return False
    if handle_id in excluded:
        return True
    alias = session.get(VacancyAlias, handle_id)
    if alias is not None:
        if alias.current_vacancy_id in excluded:
            return True
        target = _resolve_alias_target(session, alias)
        if target is not None and target.id in excluded:
            return True
    if occurrence_id is None:
        return False
    anchor = session.get(SourceOccurrence, occurrence_id)
    return anchor is not None and anchor.vacancy_id in excluded


def resolve_decision(
    session: Session,
    decision: VacancyDecision,
    now: datetime,
    restricted: frozenset[str],
    excluded: frozenset[int] | None = None,
) -> ResolvedDecision:
    """Resolve one decision once, against the given retention clock and scope.

    M09: `excluded` is the set of vacancy handles withheld by the private
    read-boundary exclusion; a decision whose group (or original handle) is in
    it resolves to EXCLUDED — a content-free, non-actionable reference.
    """
    handle_id = decision.vacancy_id
    if reference_is_withheld(session, handle_id, decision.occurrence_id, excluded):
        return ResolvedDecision(
            decision, DecisionStatus.EXCLUDED, None, "withheld_private_exclusion"
        )
    handle_vac = _vacancy_with_occurrences(session, handle_id)
    alias = None if handle_vac is not None else session.get(VacancyAlias, handle_id)
    ambiguous_alias = alias is not None and alias.state == AliasState.REVIEW_NEEDED.value

    # An explicit ambiguous alias state is respected: never silently redirect.
    if ambiguous_alias:
        return ResolvedDecision(decision, DecisionStatus.UNRESOLVED, None, "ambiguous_alias")

    # The captured occurrence's current membership is the only automatic basis.
    if decision.occurrence_id is not None:
        anchor = session.get(SourceOccurrence, decision.occurrence_id)
        if anchor is None:
            # Should not happen with the FK, but never repair it silently.
            return ResolvedDecision(decision, DecisionStatus.UNRESOLVED, None, "anchor_missing")
        group = _vacancy_with_occurrences(session, anchor.vacancy_id)
        if group is None:
            return ResolvedDecision(decision, DecisionStatus.UNRESOLVED, None, "anchor_orphaned")
        members = list(group.occurrences)
        if any(is_retention_hidden(o, now, restricted) for o in members):
            # Persisted membership can still depend on the hidden occurrence:
            # suspend until the existing purge and replan settle it.
            return ResolvedDecision(
                decision, DecisionStatus.SUSPENDED, None, "awaiting_retention_cleanup"
            )
        if group.state == VacancyState.CONTENT_FREE or not any(
            not is_retention_hidden(o, now, restricted) for o in members
        ):
            return ResolvedDecision(
                decision, DecisionStatus.REFERENCE_ONLY, group, "details_unavailable"
            )
        return ResolvedDecision(decision, DecisionStatus.RESOLVED, group, "ok")

    # No captured anchor: a later catalog anchor or alias fallback never
    # repairs a lost decision anchor. The handle's own state only decides the
    # reference-only label when all associated content is unavailable.
    if handle_vac is not None and handle_vac.state == VacancyState.CONTENT_FREE:
        return ResolvedDecision(
            decision, DecisionStatus.REFERENCE_ONLY, handle_vac, "details_unavailable"
        )
    if alias is not None:
        target = _resolve_alias_target(session, alias)
        if target is not None and target.state == VacancyState.CONTENT_FREE:
            return ResolvedDecision(
                decision, DecisionStatus.REFERENCE_ONLY, target, "details_unavailable"
            )
    if handle_vac is None and alias is None:
        return ResolvedDecision(decision, DecisionStatus.UNRESOLVED, None, "handle_gone")
    return ResolvedDecision(decision, DecisionStatus.UNRESOLVED, None, "anchor_erased")


def _resolve_alias_target(session: Session, alias: VacancyAlias) -> Vacancy | None:
    """Resolve an absorbed handle (ADR 0004): follow the anchor occurrence when
    it survives, then the recorded current handle."""
    if alias.anchor_occurrence_id is not None:
        anchor = session.get(SourceOccurrence, alias.anchor_occurrence_id)
        if anchor is not None:
            return _vacancy_with_occurrences(session, anchor.vacancy_id)
    if alias.current_vacancy_id is not None:
        return _vacancy_with_occurrences(session, alias.current_vacancy_id)
    return None


def resolve_all(
    session: Session,
    now: datetime,
    restricted: frozenset[str],
    excluded: frozenset[int] | None = None,
) -> list[ResolvedDecision]:
    """Resolve every stored decision once per request (one snapshot/clock)."""
    decisions = (
        session.execute(select(VacancyDecision).order_by(VacancyDecision.id)).scalars().all()
    )
    return [resolve_decision(session, d, now, restricted, excluded) for d in decisions]


# ---------------------------------------------------------------------------
# Grouping, conflicts, discovery effect
# ---------------------------------------------------------------------------


@dataclass
class DecisionGroups:
    """Resolved decisions folded by current canonical vacancy ID."""

    by_vacancy: dict[int, list[ResolvedDecision]] = field(default_factory=dict)
    # reference-only / unresolved / suspended decisions (counted once each,
    # in their original tab).
    unlinked: list[ResolvedDecision] = field(default_factory=list)

    @property
    def conflicts(self) -> dict[int, list[ResolvedDecision]]:
        return {
            vid: decs for vid, decs in self.by_vacancy.items() if len({d.state for d in decs}) > 1
        }

    def state_of(self, vacancy_id: int) -> str | None:
        """The effective personal state of one resolved group, or None when
        unreviewed. A mixed group is a conflict."""
        decs = self.by_vacancy.get(vacancy_id)
        if not decs:
            return None
        states = {d.state for d in decs}
        if len(states) > 1:
            return "conflict"
        return next(iter(states))

    def effective_dismissed_ids(self) -> set[int]:
        """Canonical vacancies hidden from discovery: resolved groups whose
        contributing decisions ALL say dismissed. Conflicted and unlinked
        dismissals leave discovery visible."""
        return {
            vid
            for vid, decs in self.by_vacancy.items()
            if decs and all(d.state == DecisionState.DISMISSED.value for d in decs)
        }

    def counts(self) -> dict[str, int]:
        """The three unfiltered Review counts: each resolved canonical vacancy
        once, each unlinked decision once in its original tab, each
        conflicting canonical group once in conflicts (outside the two)."""
        saved = sum(
            1 for vid, decs in self.by_vacancy.items() if self._uniform(vid, DecisionState.SAVED)
        )
        dismissed = sum(
            1
            for vid, decs in self.by_vacancy.items()
            if self._uniform(vid, DecisionState.DISMISSED)
        )
        saved += sum(1 for d in self.unlinked if d.state == DecisionState.SAVED.value)
        dismissed += sum(1 for d in self.unlinked if d.state == DecisionState.DISMISSED.value)
        return {"saved": saved, "dismissed": dismissed, "conflicts": len(self.conflicts)}

    def _uniform(self, vid: int, state: DecisionState) -> bool:
        decs = self.by_vacancy.get(vid, [])
        return bool(decs) and all(d.state == state.value for d in decs)


def group_resolutions(resolutions: list[ResolvedDecision]) -> DecisionGroups:
    groups = DecisionGroups()
    for r in resolutions:
        if r.status == DecisionStatus.RESOLVED and r.vacancy is not None:
            groups.by_vacancy.setdefault(r.vacancy.id, []).append(r)
        else:
            groups.unlinked.append(r)
    return groups


# ---------------------------------------------------------------------------
# Action targets and eligibility (basis issuance + write validation)
# ---------------------------------------------------------------------------


class ActionTargetError(Exception):
    """The requested handle is not an eligible retained target. `code` is a
    typed, sanitized machine code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ActionTarget:
    """An eligible retained target for a vacancy review action."""

    handle: int  # the exact requested handle (may be an alias ID)
    via_alias: bool
    vacancy: Vacancy  # the resolved current canonical group (ACTIVE, retained)
    anchor: SourceOccurrence  # the eligible lawful action anchor
    member_ids: tuple[int, ...]


def resolve_action_target(
    session: Session,
    handle_id: int,
    now: datetime,
    restricted: frozenset[str],
    excluded: frozenset[int] | None = None,
) -> ActionTarget:
    """Resolve the exact requested handle to an eligible retained target.

    Eligibility (ADR 0008): the handle must resolve (directly or through a
    resolvable alias) to an ACTIVE vacancy with at least one retention-visible
    occurrence, whose persisted membership does not currently depend on a
    retention-hidden occurrence (an erased bridging occurrence blocks anchoring
    until the purge and replan settle membership). The action anchor is the
    requested alias's own lawful anchor when acting through an alias; for an
    active handle it is the lawful catalog anchor, or a deterministic lawful
    member when the handle has no (surviving lawful) anchor. A retention-visible
    occurrence can anchor even when stale or no longer active — availability
    aging alone never blocks a review action.

    M09: a handle resolving to a private-exclusion-withheld vacancy is never
    an eligible target — no basis is issued and no review write or Undo can
    act on it.
    """
    vac = _vacancy_with_occurrences(session, handle_id)
    via_alias = False
    alias: VacancyAlias | None = None
    alias_anchor: SourceOccurrence | None = None
    if vac is None:
        alias = session.get(VacancyAlias, handle_id)
        if alias is None:
            raise ActionTargetError("unknown_target", f"unknown vacancy handle: {handle_id}")
        if alias.state == AliasState.REVIEW_NEEDED.value:
            raise ActionTargetError(
                "ambiguous_target",
                f"handle {handle_id} is an ambiguous alias and cannot take a review action",
            )
        target: Vacancy | None = None
        if alias.anchor_occurrence_id is not None:
            anchor = session.get(SourceOccurrence, alias.anchor_occurrence_id)
            if anchor is not None:
                alias_anchor = anchor
                target = _vacancy_with_occurrences(session, anchor.vacancy_id)
        if target is None and alias.current_vacancy_id is not None:
            target = _vacancy_with_occurrences(session, alias.current_vacancy_id)
        if target is None:
            raise ActionTargetError(
                "ambiguous_target", f"alias {handle_id} cannot currently be resolved"
            )
        vac = target
        via_alias = True
    if vac.state != VacancyState.ACTIVE:
        raise ActionTargetError(
            "not_retained",
            f"handle {handle_id} is not a retained vacancy (content-free handles are managed "
            "through Review)",
        )
    if excluded and vac.id in excluded:
        # M09: withheld by the private read boundary — never actionable.
        raise ActionTargetError(
            "withheld_private_exclusion",
            f"handle {handle_id} is withheld by the private read boundary and cannot take a "
            "review action",
        )
    members = list(vac.occurrences)
    visible = [o for o in members if not is_retention_hidden(o, now, restricted)]
    if not visible:
        raise ActionTargetError(
            "not_retained", f"vacancy {handle_id} has no retention-visible occurrence"
        )
    if len(visible) != len(members):
        raise ActionTargetError(
            "awaiting_retention_cleanup",
            f"vacancy {handle_id} awaits retention cleanup; its membership can no longer anchor "
            "an action until the purge and replan settle it",
        )
    if via_alias:
        # Acting through an alias captures the alias's OWN lawful anchor; an
        # alias that depends on a fallback target without a lawful anchor
        # cannot start a decision.
        if (
            alias_anchor is None
            or is_retention_hidden(alias_anchor, now, restricted)
            or alias_anchor.vacancy_id != vac.id
        ):
            raise ActionTargetError(
                "no_lawful_anchor",
                f"alias {handle_id} has no lawful anchor of its own and cannot start a decision",
            )
        anchor = alias_anchor
    else:
        anchor = None
        if vac.anchor_occurrence_id is not None:
            candidate = session.get(SourceOccurrence, vac.anchor_occurrence_id)
            if (
                candidate is not None
                and candidate.vacancy_id == vac.id
                and not is_retention_hidden(candidate, now, restricted)
            ):
                anchor = candidate
        if anchor is None:
            # Deterministic lawful member when the handle has no lawful anchor.
            anchor = min(visible, key=lambda o: (o.first_observed_at, o.id))
    return ActionTarget(
        handle=handle_id,
        via_alias=via_alias,
        vacancy=vac,
        anchor=anchor,
        member_ids=tuple(sorted(o.id for o in members)),
    )


# ---------------------------------------------------------------------------
# Opaque action bases (HMAC-signed, bounded, client-uninterpretable)
# ---------------------------------------------------------------------------


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def issue_basis(key: bytes, payload: dict[str, Any]) -> str:
    """Sign a compact canonical payload into an opaque action basis."""
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    body = _b64e(raw)
    sig = hmac.new(key, body.encode("ascii"), hashlib.sha256).digest()
    return f"v1.{body}.{_b64e(sig)}"


def parse_basis(key: bytes, basis: str) -> dict[str, Any] | None:
    """Verify and decode an action basis. Returns None for any malformed,
    oversized or wrongly signed value (never raises, never echoes input)."""
    if not isinstance(basis, str) or len(basis) > MAX_BASIS_LENGTH or not basis.startswith("v1."):
        return None
    parts = basis.split(".")
    if len(parts) != 3:
        return None
    body, sig_text = parts[1], parts[2]
    try:
        expected = hmac.new(key, body.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _b64d(sig_text)):
            return None
        payload = json.loads(_b64d(body).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict) or payload.get("v") != 1:
        return None
    return payload


def new_basis_key() -> bytes:
    """A fresh per-process signing key (a restart invalidates outstanding
    bases, which then simply answer typed stale 409 and are refreshed)."""
    return secrets.token_bytes(32)


def new_receipt_token() -> str:
    return secrets.token_urlsafe(24)


# ---------------------------------------------------------------------------
# Basis payload builders (re-derived under the writer lock on every write)
# ---------------------------------------------------------------------------


def affected_entries(resolutions: list[ResolvedDecision], vacancy_id: int) -> list[list[Any]]:
    """The affected decision set of one resolved group, with its current
    association: [[decision_id, state, vacancy_id, occurrence_id], ...]."""
    return sorted(
        (
            [r.decision.id, r.decision.state, r.decision.vacancy_id, r.decision.occurrence_id]
            for r in resolutions
            if r.status == DecisionStatus.RESOLVED
            and r.vacancy is not None
            and r.vacancy.id == vacancy_id
        ),
        key=lambda e: e[0],
    )


def vacancy_basis_payload(target: ActionTarget, affected: list[list[Any]]) -> dict[str, Any]:
    """Bind a vacancy action to the exact requested handle, the resolved
    identity context and the affected decision state."""
    return {
        "v": 1,
        "kind": "vacancy",
        "handle": target.handle,
        "canon": target.vacancy.id,
        "members": list(target.member_ids),
        "anchor": target.anchor.id,
        "affected": affected,
    }


def decision_basis_payload(session: Session, resolved: ResolvedDecision) -> dict[str, Any]:
    """Bind a reference-only decision action to the decision ID, its state, its
    current reference resolution AND the complete captured occurrence
    association (reusing `decision_association_context`). The coarse status and
    reason alone can survive an interleaved merge, split or retention replan
    that moves the captured occurrence to another group, so the association is
    bound too: a changed canonical membership makes the basis stale even when
    the coarse resolution fields do not change. The payload stays compact and
    carries only local IDs — never provider-owned content."""
    d = resolved.decision
    return {
        "v": 1,
        "kind": "decision",
        "did": d.id,
        "handle": d.vacancy_id,
        "status": resolved.status.value,
        "reason": resolved.reason,
        "state": d.state,
        "association": decision_association_context(session, d.vacancy_id, d.occurrence_id),
    }


def handle_status(session: Session, handle_id: int) -> str:
    """Compact identity context of a handle for undo validation."""
    vac = session.get(Vacancy, handle_id)
    if vac is not None:
        return f"vacancy:{vac.state.value}"
    alias = session.get(VacancyAlias, handle_id)
    if alias is not None:
        return f"alias:{alias.state}"
    return "gone"


def decision_association_context(
    session: Session, handle_id: int, occurrence_id: int | None
) -> dict[str, Any]:
    """Full identity context of one decision reference for undo validation:
    the coarse handle status plus, when a captured occurrence anchor exists,
    that anchor's current canonical group and member set. A merge, split or
    retention purge + replan that moves the occurrence to another group
    changes this context even when the handle status alone does not."""
    ctx: dict[str, Any] = {"handle_status": handle_status(session, handle_id)}
    if occurrence_id is None:
        ctx["occurrence"] = None
        return ctx
    anchor = session.get(SourceOccurrence, occurrence_id)
    if anchor is None:
        ctx["occurrence"] = {"anchor": occurrence_id, "canon": None, "members": None}
        return ctx
    group = _vacancy_with_occurrences(session, anchor.vacancy_id)
    ctx["occurrence"] = {
        "anchor": occurrence_id,
        "canon": anchor.vacancy_id,
        "members": sorted(o.id for o in group.occurrences) if group is not None else None,
    }
    return ctx


def occurrence_reference_lawful(
    session: Session,
    occurrence_id: int | None,
    now: datetime,
    restricted: frozenset[str],
    occ_withheld: Any = None,
) -> int | None:
    """Whether a captured occurrence reference may be recreated on Undo.
    An erased or now-prohibited (retention-hidden) reference is recreated as
    detached (None) — never reattached. M09: `occ_withheld` is an optional
    predicate marking occurrences tied to a private-excluded namespace; such a
    reference is likewise recreated detached, so Undo can never reattach to
    withheld content."""
    if occurrence_id is None:
        return None
    occ = session.get(SourceOccurrence, occurrence_id)
    if occ is None or is_retention_hidden(occ, now, restricted):
        return None
    if occ_withheld is not None and occ_withheld(occ):
        return None
    return occurrence_id
