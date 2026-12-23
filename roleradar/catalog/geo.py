"""Deterministic geographic eligibility classifier (M02C, corrected in M02D).

Classifies whether a vacancy can be performed from Denmark using ONLY explicit,
reliable source restrictions stated by the provider:

- candidate location restrictions (e.g. Himalayas ``locationRestrictions``,
  Jobicy ``jobGeo``, Remotive ``candidate_required_location``, Remote OK
  ``location``);
- timezone restrictions (Himalayas ``timezoneRestrictions``, UTC offsets).

It never infers candidate ineligibility from an employer's office address or
from raw location text, and it never equates geographic eligibility with
employment authorization. M02D corrections: the mere presence of the word
Denmark is not proof that Denmark is permitted ("Worldwide except Denmark",
"Denmark not supported" are exclusions); unrecognized alternatives never
silently become confirmed exclusions; alternatives within one restriction are
OR, while separate mandatory restriction kinds (locations vs timezones) are
AND. Contradictory evidence about the same axis resolves conservatively to
``unknown``. Workplace location, remote work mode, and permitted candidate
locations stay separate facts; this classifier only reads the structured
restriction claims.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from roleradar.catalog.workplace import place_verdict
from roleradar.domain import DenmarkEligibility

if TYPE_CHECKING:
    from roleradar.models import SourceOccurrence

# Restriction strings are parsed into items (comma/semicolon/slash separated
# alternatives) before evaluation, so "Denmark, Sweden" is not misread as one
# opaque token.
_ITEM_SPLIT = re.compile(r"[,;]|\s*/\s*")
# An item naming Denmark permits work from Denmark — UNLESS the negation
# directly targets Denmark ("Worldwide except Denmark", "Denmark not
# supported", "Not Denmark"): the mere presence of the word Denmark is not
# proof that Denmark is permitted. The exclusion word must be ADJACENT to the
# DK/DENMARK token, so a negation about another place ("Denmark (not
# Copenhagen)", "Denmark or Sweden (excluding Norway)") does not exclude
# Denmark.
_DK_ITEM = re.compile(r"\b(DK|DENMARK)\b")
_DK_EXCLUDED = re.compile(
    r"\b(?:EXCEPT|EXCLUDING|EXCLUDED|EXCLUSION|NOT|NO|UNSUPPORTED|UNAVAILABLE|EXCEPTED)"
    r"\s+(?:DK|DENMARK)\b"
    r"|\b(?:DK|DENMARK)\s+(?:NOT|NO|UNSUPPORTED|UNAVAILABLE|EXCLUDED|EXCEPTED)\b"
)
# Word-boundary phrases whose presence means the restriction covers Denmark
# (worldwide / Europe-wide models).
_COVER_PHRASE = re.compile(r"\b(WORLDWIDE|ANYWHERE|GLOBAL|EUROPE|EMEA|EEA|EU)\b")
# Qualifiers that narrow a cover phrase to a subset ("Anywhere in the US").
_QUALIFIER = re.compile(r"\b(ONLY|EXCEPT|EXCLUDING|WITHIN|LIMITED\s+TO)\b")
# Recognized non-Danish geographies: an item matching one of these (without
# naming Denmark or a cover phrase) is an explicit exclusion of Denmark.
# Anything else is UNRECOGNIZED and must not be treated as exclusion.
_EXCLUSION_ITEM = re.compile(
    r"\b(USA|U\.S\.|US|UNITED\s+STATES|UK|GB|UNITED\s+KINGDOM|GREAT\s+BRITAIN|ENGLAND|SCOTLAND|WALES|CANADA|"
    r"AUSTRALIA|NEW\s+ZEALAND|JAPAN|CHINA|INDIA|SINGAPORE|"
    r"BRAZIL|AMERICAS|LATAM|APAC|ASIA|AFRICA|MIDDLE\s+EAST|MEA|UAE|ISRAEL|SWITZERLAND|"
    r"NORWAY|ICELAND|TURKEY)\b"
)

# Denmark works in UTC+1 (CET) / UTC+2 (CEST).
_DK_OFFSETS = (1.0, 2.0)
_UTC_OFFSET = re.compile(r"UTC\s*([+-])\s*(\d{1,2}(?:\.\d+)?)")


def parse_restriction_items(text: str) -> list[str]:
    """Split a raw restriction string into alternative items."""
    return [part.strip() for part in _ITEM_SPLIT.split(text) if part.strip()]


def area_match_hit(
    location_text: str | None,
    geography_text: str | None,
    municipalities: list[str] | tuple[str, ...],
) -> str | None:
    """The configured area entry that matches the location/geography evidence,
    or None. Delegates to the shared conservative place matcher in
    `roleradar.catalog.workplace.place_verdict` (M05A) so the local-view
    filter, the M06A geography classification and the live read-side check
    all agree on what counts as "in area" and on which entry matched.
    """
    for text in (location_text, geography_text):
        if not text:
            continue
        verdict = place_verdict(text, municipalities)
        if verdict.verdict == "in_area":
            return verdict.municipality
    return None


def matches_area(
    location_text: str | None,
    geography_text: str | None,
    municipalities: list[str] | tuple[str, ...],
) -> bool:
    """Read-side local-area match (see `area_match_hit`)."""
    return area_match_hit(location_text, geography_text, municipalities) is not None


def item_covers_denmark(item: str) -> bool | None:
    """Classify ONE restriction item.

    True: the item permits work from Denmark. False: the item is a recognized
    restriction that explicitly excludes Denmark (including Denmark named
    together with a negation/exclusion: "Worldwide except Denmark", "Denmark not
    supported"). None: the item cannot be interpreted reliably and must not
    count as evidence either way.
    """
    upper = item.upper()
    if _DK_ITEM.search(upper):
        # Denmark excluded only when the negation is adjacent to the DK token;
        # a negation about another place leaves Denmark permitted.
        return not bool(_DK_EXCLUDED.search(upper))
    cover = bool(_COVER_PHRASE.search(upper))
    exclusion = bool(_EXCLUSION_ITEM.search(upper))
    if cover and exclusion:
        # A cover phrase narrowed to a recognized non-DK geography
        # ("Anywhere in the US"): unreliable.
        return None
    if cover:
        if _QUALIFIER.search(upper):
            return None
        return True
    if exclusion:
        return False
    return None


def location_vote(restrictions: list[str]) -> tuple[str, list[dict[str, object]]]:
    """Vote from candidate-location restrictions: eligible/ineligible/unknown.

    Items are alternatives (OR) within a restriction: any item permitting
    Denmark makes the vote eligible. An unrecognized alternative must not let a
    recognized excluding sibling become a confirmed exclusion (prefer unknown),
    so: any True -> eligible; else any None -> unknown; else any False ->
    ineligible; else unknown.
    """
    details: list[dict[str, object]] = []
    decisions: list[bool | None] = []
    for raw in restrictions:
        for item in parse_restriction_items(raw):
            decision = item_covers_denmark(item)
            decisions.append(decision)
            details.append({"item": item, "covers_denmark": decision})
    if any(d is True for d in decisions):
        vote = "eligible"
    elif any(d is None for d in decisions):
        vote = "unknown"
    elif any(d is False for d in decisions):
        vote = "ineligible"
    else:
        vote = "unknown"
    return vote, details


def timezone_covers_denmark(token: str) -> bool | None:
    """True/False when a UTC-offset restriction includes/excludes UTC+1/+2;
    None when the string carries no parseable offset (unreliable)."""
    offsets: list[float] = []
    for sign, hours in _UTC_OFFSET.findall(token.upper()):
        value = float(hours) * (1 if sign == "+" else -1)
        offsets.append(value)
    if not offsets:
        return None
    if any(o in _DK_OFFSETS for o in offsets):
        return True
    # A range "UTC-a to UTC-b" covers Denmark when it overlaps [+1, +2].
    if len(offsets) >= 2:
        lo, hi = min(offsets), max(offsets)
        return lo <= _DK_OFFSETS[1] and hi >= _DK_OFFSETS[0]
    return False


def _vote(values: list[str]) -> str | None:
    """Combine interpretable votes: eligible / ineligible / conflict / None.

    `unknown` votes carry no evidence and are ignored here; if nothing
    interpretable remains, there is no vote (None).
    """
    interpretable = [v for v in values if v != "unknown"]
    if not interpretable:
        return None
    if all(v == "eligible" for v in interpretable):
        return "eligible"
    if all(v == "ineligible" for v in interpretable):
        return "ineligible"
    return "conflict"


def classify_eligibility(
    occurrences: list[SourceOccurrence],
) -> tuple[DenmarkEligibility, dict[str, object]]:
    """Resolve (denmark_eligibility, evidence) from explicit restrictions only.

    Alternatives WITHIN one restriction are OR (see `location_vote`); separate
    mandatory restriction kinds (candidate locations vs timezone restrictions)
    are AND: every mandatory restriction must permit Denmark, so one
    ineligible axis decides ineligible even when the other axis is broad
    (e.g. "Worldwide" locations + "UTC-8 to UTC-2" timezone cannot be performed
    from Denmark). Contradictory evidence about the SAME axis (different
    occurrences voting eligible and ineligible) is a conflict and resolves
    conservatively to `unknown`, as does any uninterpretable evidence.
    """
    loc_votes: list[str] = []
    tz_votes: list[str] = []
    loc_detail: list[dict[str, object]] = []
    tz_detail: list[dict[str, object]] = []
    for occ in occurrences:
        if occ.candidate_locations:
            vote, items = location_vote(list(occ.candidate_locations))
            loc_votes.append(vote)
            loc_detail.append(
                {
                    "source_key": occ.source_key,
                    "restrictions": list(occ.candidate_locations),
                    "vote": vote,
                    "items": items,
                }
            )
        if occ.timezone_restrictions:
            tz_results = [timezone_covers_denmark(t) for t in occ.timezone_restrictions]
            if any(r is True for r in tz_results):
                vote = "eligible"
            elif any(r is False for r in tz_results):
                vote = "ineligible"
            else:
                vote = "unknown"
            tz_votes.append(vote)
            tz_detail.append(
                {
                    "source_key": occ.source_key,
                    "restrictions": list(occ.timezone_restrictions),
                    "vote": vote,
                }
            )
    loc = _vote(loc_votes)
    tz = _vote(tz_votes)
    axes = [v for v in (loc, tz) if v is not None]
    if "conflict" in axes:
        # Contradictory evidence about the same restriction kind: unknown.
        decision = DenmarkEligibility.UNKNOWN
    elif "ineligible" in axes:
        # Independent mandatory restrictions combine conjunctively (AND):
        # one axis explicitly excluding Denmark decides ineligible.
        decision = DenmarkEligibility.INELIGIBLE
    elif axes and all(v == "eligible" for v in axes):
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
