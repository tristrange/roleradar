"""Deterministic geographic eligibility classifier (M02C, ADR 0002 / architecture).

Classifies whether a vacancy can be performed from Denmark using ONLY explicit,
reliable source restrictions stated by the provider:

- candidate location restrictions (e.g. Himalayas ``locationRestrictions``,
  Jobicy ``jobGeo``, Remotive ``candidate_required_location``, Remote OK
  ``location``);
- timezone restrictions (Himalayas ``timezoneRestrictions``, UTC offsets).

It never infers candidate ineligibility from an employer's office address or
from raw location text, and it never equates geographic eligibility with
employment authorization. Conflicting evidence resolves conservatively to
``unknown``. Workplace location, remote work mode, and permitted candidate
locations stay separate facts; this classifier only reads the structured
restriction claims.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from roleradar.domain import DenmarkEligibility

if TYPE_CHECKING:
    from roleradar.models import SourceOccurrence

# Exact country tokens that mean Denmark.
_DK_TOKENS = {"DK", "DENMARK"}
# Phrases that, appearing in an uppercased restriction token, mean the
# restriction covers Denmark (worldwide / Europe-wide models).
_COVER_PHRASES = ("WORLDWIDE", "ANYWHERE", "GLOBAL", "EUROPE", "EMEA", "EEA")
_EU_EXACT = re.compile(r"(?:^|[^A-Z])EU(?:[^A-Z]|$)")

# Denmark works in UTC+1 (CET) / UTC+2 (CEST).
_DK_OFFSETS = (1.0, 2.0)
_UTC_OFFSET = re.compile(r"UTC\s*([+-])\s*(\d{1,2}(?:\.\d+)?)")


def token_covers_denmark(token: str) -> bool:
    """True when one candidate-location token permits Denmark."""
    upper = token.upper()
    if upper in _DK_TOKENS:
        return True
    if any(phrase in upper for phrase in _COVER_PHRASES):
        return True
    return bool(_EU_EXACT.search(f" {upper} "))


def timezone_covers_denmark(token: str) -> bool:
    """True when a UTC-offset restriction token or range includes UTC+1/+2."""
    offsets: list[float] = []
    for sign, hours in _UTC_OFFSET.findall(token.upper()):
        value = float(hours) * (1 if sign == "+" else -1)
        offsets.append(value)
    if not offsets:
        return False
    if any(o in _DK_OFFSETS for o in offsets):
        return True
    # A range "UTC-a to UTC-b" covers Denmark when it overlaps [+1, +2].
    if len(offsets) >= 2:
        lo, hi = min(offsets), max(offsets)
        return lo <= _DK_OFFSETS[1] and hi >= _DK_OFFSETS[0]
    return False


def _vote(values: list[bool]) -> str | None:
    """Combine per-occurrence votes: eligible / ineligible / conflict / None."""
    if not values:
        return None
    if all(values):
        return "eligible"
    if not any(values):
        return "ineligible"
    return "conflict"


def classify_eligibility(
    occurrences: list[SourceOccurrence],
) -> tuple[DenmarkEligibility, dict[str, object]]:
    """Resolve (denmark_eligibility, evidence) from explicit restrictions only.

    Decision rules (conservative): `ineligible` only when at least one explicit
    restriction vote says ineligible and no vote says eligible and there is no
    conflict; `eligible` when at least one vote says eligible and none says
    ineligible; otherwise `unknown`.
    """
    loc_votes: list[bool] = []
    tz_votes: list[bool] = []
    loc_detail: list[dict[str, object]] = []
    tz_detail: list[dict[str, object]] = []
    for occ in occurrences:
        if occ.candidate_locations:
            covers = any(token_covers_denmark(t) for t in occ.candidate_locations)
            loc_votes.append(covers)
            loc_detail.append(
                {
                    "source_key": occ.source_key,
                    "restrictions": list(occ.candidate_locations),
                    "covers_denmark": covers,
                }
            )
        if occ.timezone_restrictions:
            covers = any(timezone_covers_denmark(t) for t in occ.timezone_restrictions)
            tz_votes.append(covers)
            tz_detail.append(
                {
                    "source_key": occ.source_key,
                    "restrictions": list(occ.timezone_restrictions),
                    "covers_denmark": covers,
                }
            )
    loc = _vote(loc_votes)
    tz = _vote(tz_votes)
    votes = [v for v in (loc, tz) if v is not None]
    if "conflict" in votes:
        decision = DenmarkEligibility.UNKNOWN
    elif "ineligible" in votes and "eligible" not in votes:
        decision = DenmarkEligibility.INELIGIBLE
    elif "eligible" in votes and "ineligible" not in votes:
        decision = DenmarkEligibility.ELIGIBLE
    else:
        decision = DenmarkEligibility.UNKNOWN
    evidence: dict[str, object] = {
        "basis": "explicit_source_restrictions",
        "location_votes": loc_detail,
        "timezone_votes": tz_detail,
        "location_decision": loc,
        "timezone_decision": tz,
        "decision": decision.value,
    }
    if not loc_detail and not tz_detail:
        evidence["basis"] = "none"
    return decision, evidence
