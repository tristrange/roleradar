"""Availability projection — read side (ADR 0005, M03B).

Availability is DERIVED from compact typed latest facts plus the current time,
never stored as one mutable enum: positive observation (feed sighting / public
board presence), direct listing verification, validated complete-board
coverage (omission / unlisting) and applicable expiry are independent facts
with separate timestamps, scope and evidence basis.

Precedence per occurrence (evaluated at read time against ONE clock):

1. An explicit listing-level ``closed`` status is provider-confirmed closed.
   An ordinary feed reappearance cannot reopen it; only a newer explicit
   active result can supersede an older status (the stored `last_status` is
   already the newest by effective evidence time, so a stored `closed` stands).
2. An elapsed provider-stated expiry is provider-expired, unless superseded
   by applicable newer explicit active evidence (or a known updated expiry,
   which rewrites `expires_at` on sighting). A date-only application deadline
   does not prove closure.
3. A fresh direct active result (within the verification age limit) is
   verified active. An older active fact falls back to observed ONLY when an
   ordinary sighting at least as new as the verification evidence (evidence
   ordering) remains fresh within the observation age limit; otherwise it is
   stale and due for recheck.
4. A validated complete-board omission is missing with recheck due; a
   positively present but unlisted posting is direct-link-only. A newer
   authoritative board presence clears these facts at write time.
5. An explicit unknown status (or an equally-current conflict, recorded as
   unknown) is recheck when an applicable route exists, otherwise stale/unknown.
6. Otherwise the occurrence is observed: fresh within the observation age
   limit, else stale. Clock ageing alone can make availability stale; it can
   never turn unknown into closed.

Canonical (vacancy-level) projection: an explicit authoritative closure about
the UNDERLYING vacancy confirms canonical closure with no conflicting fresh
active evidence applicable to that vacancy. A confirmed closure does NOT age
out (M03C, ADR 0005): it stands until newer applicable authority — fresh
active evidence NEWER than the closure fact — supplies reopening or an
explicit conflict, which projects recheck. Board omission or unlisting
suppresses discovery when the only alternative is mirror/aggregator
availability; fresh independently sourced employer evidence (authority tier
0) keeps it discoverable. Provider-scoped closed or expired listings alone
never confirm canonical closure or suppress a still-eligible independent
occurrence. Normal discovery surfaces only vacancies with a fresh observed or
verified-active occurrence that has an ELIGIBLE SOURCE LINK (M03C decision:
the normal feed stays actionable; linkless vacancies remain inspectable via
`availability=inspect` and detail, labelled `no_link`). Listing-level
closed/expired/missing/unlisted/stale occurrences never supply the advertised
apply link, a qualifying source filter, or their only qualifying presentation
fields.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from datetime import datetime

from roleradar.config import AvailabilitySettings
from roleradar.models import ListingStatus, SourceOccurrence, VacancyClosureFact


class OccurrenceAvailabilityState(enum.StrEnum):
    VERIFIED_ACTIVE = "verified_active"
    OBSERVED = "observed"
    MISSING = "missing"
    UNLISTED = "unlisted"
    RECHECK = "recheck"
    STALE = "stale"
    PROVIDER_CLOSED = "provider_closed"
    PROVIDER_EXPIRED = "provider_expired"
    UNKNOWN = "unknown"


class VacancyAvailabilityState(enum.StrEnum):
    ACTIVE = "active"
    RECHECK = "recheck"
    MISSING = "missing"
    PROVIDER_CLOSED = "provider_closed"  # listing-level only — never canonical closure
    PROVIDER_EXPIRED = "provider_expired"
    UNLISTED = "unlisted"
    STALE = "stale"
    CANONICAL_CLOSED = "canonical_closed"
    NO_LINK = "no_link"  # fresh but linkless: inspect-only, never in normal discovery
    UNKNOWN = "unknown"


def _is_absolute_http_url(value: str | None) -> bool:
    return isinstance(value, str) and value.startswith(("http://", "https://"))


def has_eligible_link(occ: SourceOccurrence) -> bool:
    """Whether an occurrence carries an eligible source link for normal
    discovery: an absolute HTTP(S) listing or apply URL (ADR 0005)."""
    return _is_absolute_http_url(occ.listing_url) or _is_absolute_http_url(occ.apply_url)


# Only these occurrence states qualify for normal discovery.
_DISCOVERABLE_STATES = frozenset(
    {OccurrenceAvailabilityState.VERIFIED_ACTIVE, OccurrenceAvailabilityState.OBSERVED}
)


@dataclass(frozen=True)
class OccurrenceAvailability:
    state: OccurrenceAvailabilityState
    reason: str
    evidence_at: datetime | None
    recheck_due: bool = False
    discoverable: bool = False


def occurrence_availability(
    occ: SourceOccurrence, now: datetime, settings: AvailabilitySettings
) -> OccurrenceAvailability:
    """Project one occurrence's availability from its typed latest facts."""
    status_evidence = occ.status_evidence_at or occ.last_status_at

    # 1. Listing-level closed stands until a newer explicit status (already
    #    folded into last_status on write); feed sightings cannot reopen it.
    if occ.last_status == ListingStatus.CLOSED:
        return OccurrenceAvailability(
            state=OccurrenceAvailabilityState.PROVIDER_CLOSED,
            reason="listing_closed",
            evidence_at=status_evidence,
            recheck_due=False,
            discoverable=False,
        )

    # 2. Elapsed provider-stated expiry, unless superseded by applicable newer
    #    explicit active evidence.
    if occ.expires_at is not None and occ.expires_at < now:
        superseded = (
            occ.last_status == ListingStatus.ACTIVE
            and status_evidence is not None
            and status_evidence > occ.expires_at
        )
        if not superseded:
            return OccurrenceAvailability(
                state=OccurrenceAvailabilityState.PROVIDER_EXPIRED,
                reason="provider_expiry_elapsed",
                evidence_at=occ.expires_at,
                recheck_due=False,
                discoverable=False,
            )

    # 3. Direct active status, fresh within the verification age limit.
    if occ.last_status == ListingStatus.ACTIVE and status_evidence is not None:
        age = (now - status_evidence).total_seconds()
        if age <= settings.verification_max_age_seconds:
            return OccurrenceAvailability(
                state=OccurrenceAvailabilityState.VERIFIED_ACTIVE,
                reason="direct_status_active",
                evidence_at=status_evidence,
                recheck_due=False,
                discoverable=True,
            )
        observed_age = (now - occ.last_observed_at).total_seconds()
        if (
            observed_age <= settings.observation_max_age_seconds
            and occ.last_observed_at >= status_evidence
        ):
            # Active fact older than the verification limit falls back to
            # observed ONLY when the applicable ordinary sighting is at least
            # as new as the verification evidence (evidence ordering) and
            # still fresh.
            return OccurrenceAvailability(
                state=OccurrenceAvailabilityState.OBSERVED,
                reason="active_status_aged_fallback_observed",
                evidence_at=occ.last_observed_at,
                recheck_due=False,
                discoverable=True,
            )
        return OccurrenceAvailability(
            state=OccurrenceAvailabilityState.STALE,
            reason="verification_age_elapsed",
            evidence_at=status_evidence,
            recheck_due=True,
            discoverable=False,
        )

    # 4. Validated complete-board omission / present-but-unlisted facts.
    if occ.missing_since is not None:
        return OccurrenceAvailability(
            state=OccurrenceAvailabilityState.MISSING,
            reason="board_omission",
            evidence_at=occ.missing_since,
            recheck_due=True,
            discoverable=False,
        )
    if occ.unlisted_since is not None:
        return OccurrenceAvailability(
            state=OccurrenceAvailabilityState.UNLISTED,
            reason="unlisted_direct_link_only",
            evidence_at=occ.unlisted_since,
            recheck_due=False,
            discoverable=False,
        )

    # 5. Explicit unknown / equally-current conflict.
    if occ.last_status == ListingStatus.UNKNOWN:
        if settings.has_status_route:
            return OccurrenceAvailability(
                state=OccurrenceAvailabilityState.RECHECK,
                reason="status_unknown",
                evidence_at=status_evidence,
                recheck_due=True,
                discoverable=False,
            )
        return OccurrenceAvailability(
            state=OccurrenceAvailabilityState.UNKNOWN,
            reason="status_unknown_no_recheck_route",
            evidence_at=status_evidence,
            recheck_due=False,
            discoverable=False,
        )

    # 6. Ordinary observed sighting.
    observed_age = (now - occ.last_observed_at).total_seconds()
    if observed_age <= settings.observation_max_age_seconds:
        return OccurrenceAvailability(
            state=OccurrenceAvailabilityState.OBSERVED,
            reason="feed_sighting",
            evidence_at=occ.last_observed_at,
            recheck_due=False,
            discoverable=True,
        )
    return OccurrenceAvailability(
        state=OccurrenceAvailabilityState.STALE,
        reason="observation_age_elapsed",
        evidence_at=occ.last_observed_at,
        recheck_due=settings.has_status_route,
        discoverable=False,
    )


@dataclass(frozen=True)
class VacancyAvailability:
    state: VacancyAvailabilityState
    reason: str
    evidence_at: datetime | None
    discoverable: bool


# Priority for the projected vacancy state when nothing is discoverable: the
# most actionable reason wins.
_REASON_PRIORITY = (
    OccurrenceAvailabilityState.RECHECK,
    OccurrenceAvailabilityState.MISSING,
    OccurrenceAvailabilityState.PROVIDER_CLOSED,
    OccurrenceAvailabilityState.PROVIDER_EXPIRED,
    OccurrenceAvailabilityState.UNLISTED,
    OccurrenceAvailabilityState.STALE,
    OccurrenceAvailabilityState.UNKNOWN,
)


def vacancy_availability(
    pairs: list[tuple[SourceOccurrence, OccurrenceAvailability]],
    *,
    now: datetime,
    closure_facts: list[VacancyClosureFact],
) -> VacancyAvailability:
    """Canonical availability projection for one vacancy.

    `pairs` are the vacancy's retention-visible occurrences with their
    projected availability. Canonical confirmed closure requires an explicit
    authoritative closure fact about the underlying vacancy with no
    conflicting fresh active evidence; a conflict projects recheck. A
    CONFIRMED closure does not age out (ADR 0005 / M03C): it stands until
    newer applicable authority — fresh active evidence newer than the closure
    fact — supplies reopening or an explicit conflict.
    """
    qualifying = [p for p in pairs if p[1].discoverable]
    # Board omission/unlisting suppresses discovery when the only alternative
    # is mirror/aggregator availability: employer-board (tier 0) omissions
    # knock out aggregator-only freshness.
    board_suppressed = any(
        p[1].state in (OccurrenceAvailabilityState.MISSING, OccurrenceAvailabilityState.UNLISTED)
        and p[0].authority_tier == 0
        for p in pairs
    )
    if board_suppressed:
        qualifying = [p for p in qualifying if p[0].authority_tier == 0]

    if closure_facts:
        closure_evidence = max(f.received_at for f in closure_facts)
        # Conflict requires fresh active evidence NEWER than the closure fact;
        # older active evidence is superseded by the newer closure authority.
        conflicting = [
            p
            for p in qualifying
            if p[1].evidence_at is not None and p[1].evidence_at > closure_evidence
        ]
        if conflicting:
            active_evidence = [
                p[1].evidence_at for p in conflicting if p[1].evidence_at is not None
            ]
            return VacancyAvailability(
                state=VacancyAvailabilityState.RECHECK,
                reason="closure_conflicts_with_fresh_active",
                evidence_at=max([closure_evidence, *active_evidence]),
                discoverable=False,
            )
        # Confirmed canonical closure stands regardless of its age.
        return VacancyAvailability(
            state=VacancyAvailabilityState.CANONICAL_CLOSED,
            reason="authoritative_vacancy_closure",
            evidence_at=closure_evidence,
            discoverable=False,
        )

    # Normal discovery requires an eligible source link on a qualifying
    # occurrence (M03C decision: the feed stays actionable; linkless vacancies
    # stay inspectable via availability=inspect and detail).
    actionable = [p for p in qualifying if has_eligible_link(p[0])]
    if actionable:
        evidence_values = [p[1].evidence_at for p in actionable if p[1].evidence_at is not None]
        return VacancyAvailability(
            state=VacancyAvailabilityState.ACTIVE,
            reason="discoverable_occurrence",
            evidence_at=max(evidence_values) if evidence_values else None,
            discoverable=True,
        )
    if qualifying:
        evidence_values = [p[1].evidence_at for p in qualifying if p[1].evidence_at is not None]
        return VacancyAvailability(
            state=VacancyAvailabilityState.NO_LINK,
            reason="no_eligible_link",
            evidence_at=max(evidence_values) if evidence_values else None,
            discoverable=False,
        )

    # Nothing discoverable: project the most actionable underlying reason.
    by_state: dict[
        OccurrenceAvailabilityState, list[tuple[SourceOccurrence, OccurrenceAvailability]]
    ] = {}
    for pair in pairs:
        by_state.setdefault(pair[1].state, []).append(pair)
    for state in _REASON_PRIORITY:
        if state in by_state:
            group = by_state[state]
            reasons = sorted({p[1].reason for p in group})
            evidence = max(
                (p[1].evidence_at for p in group if p[1].evidence_at is not None),
                default=None,
            )
            return VacancyAvailability(
                state=VacancyAvailabilityState(state.value),
                reason="+".join(reasons),
                evidence_at=evidence,
                discoverable=False,
            )
    return VacancyAvailability(
        state=VacancyAvailabilityState.UNKNOWN,
        reason="no_availability_evidence",
        evidence_at=None,
        discoverable=False,
    )
