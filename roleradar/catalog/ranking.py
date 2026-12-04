"""Deterministic personalized relevance (M06A) — read-time only, provider-independent.

This module classifies and orders vacancies from the ALREADY QUALIFYING read
projection (canonical fields resolved from retention-visible, presented
occurrences). It never talks to providers, never writes, and never persists
scores or derived claims: every assessment is recomputed at read time from
lawful catalog metadata, so retention-suppressed occurrences (ADR 0004
read-time visibility) can never contribute to a recommendation.

Design (approved M06A brief):

- Independent dimensions: occupational relevance, seniority evidence,
  employment compatibility, geographic suitability, technical evidence (only
  where literally supported), and an overall suitability label with an
  explicit uncertainty level. Workplace geography, work mode and remote
  eligibility stay independent facts (same separation as catalog.geo).
- A small VERSIONED bilingual (English/Danish) rule set over the title with
  word boundaries and explicit negative cases (technical sales, recruiting,
  data entry, open applications, business operations labelled AI). Explicit
  structured evidence (the ``employment_type`` field) is kept separate from
  title-derived signals; every surfaced reason names the contributing field
  and its source when provenance is available.
- Abstention: missing or conflicting evidence is UNKNOWN, never a confirmed
  incompatibility and never fabricated (no invented years, skills, contract
  types or eligibility). A senior title is a senior signal; a missing senior
  marker is NOT positive junior evidence.
- Ordering is a TRANSPARENT lexicographic key over per-dimension ranks (see
  ``assess_vacancy``) — not an opaque weighted score. No numerical score is
  exposed; nothing here is a probability of employment or interview success.
  The final tie-breaker is the vacancy id descending (the same deterministic
  tie-break as the default newest-first order), so pagination over a frozen
  snapshot at one clock is stable.
- Preferences come from a small private, editable profile file (never
  hardcoded, never committed): ``PreferenceProfile``. Without a profile file
  the neutral default treats every dimension value as equally accepted, so
  ``order=relevance`` degrades to a deterministic family ordering.
"""

from __future__ import annotations

import enum
import re
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from roleradar.catalog.geo import area_match_hit
from roleradar.domain import DenmarkEligibility, WorkMode

RULES_VERSION = "m06a.5-2026-12-04"
PROFILE_VERSION = 1


class RoleFamily(enum.StrEnum):
    """Occupational family of a vacancy title (bilingual rules)."""

    SOFTWARE = "software"
    AI_ML = "ai_ml"
    DATA_ENGINEERING = "data_engineering"
    ADJACENT = "adjacent"  # full-stack, platform/MLOps, graduate programmes, ...
    NOT_ENGINEERING = "not_engineering"  # explicit negative cases (sales, recruiting, ...)
    UNKNOWN = "unknown"  # abstain: no supported signal


class SenioritySignal(enum.StrEnum):
    EARLY = "early"  # explicit junior/graduate/entry/associate marker
    SENIOR = "senior"  # explicit senior/staff/principal/lead/management marker
    UNKNOWN = "unknown"  # no marker (NOT positive junior evidence) or conflicting markers


class EmploymentSignal(enum.StrEnum):
    FULL_TIME = "full_time"
    OTHER_KNOWN = "other_known"  # explicit part-time/student/internship/... evidence
    UNKNOWN = "unknown"  # absent, conflicting or uninterpretable evidence


class GeographySignal(enum.StrEnum):
    LOCAL_AREA = "local_area"  # onsite/hybrid workplace inside the configured area
    LOCAL_AREA_MODE_UNKNOWN = "local_area_mode_unknown"  # in-area workplace, unknown work mode
    LOCAL_OUTSIDE = "local_outside"  # onsite/hybrid workplace outside the area
    LOCAL_UNRESOLVED = "local_unresolved"  # unknown mode and no area evidence
    REMOTE_ELIGIBLE = "remote_eligible"  # remote AND explicitly Denmark-eligible
    REMOTE_UNRESOLVED = "remote_unresolved"  # remote, eligibility unknown (separately inspectable)
    REMOTE_INELIGIBLE = "remote_ineligible"  # remote, explicitly not Denmark-eligible


_ROLE_FAMILY_VALUES = frozenset(f.value for f in RoleFamily)
_SENIORITY_VALUES = frozenset(s.value for s in SenioritySignal)
_EMPLOYMENT_VALUES = frozenset(e.value for e in EmploymentSignal)
_GEOGRAPHY_VALUES = frozenset(g.value for g in GeographySignal)
# Deterministic full value lists (enum order) used as the `accepted` default:
# when a profile does not list `accepted` explicitly, every value not named in
# preferred/discouraged is accepted.
_ALL_SENIORITY = tuple(s.value for s in SenioritySignal)
_ALL_EMPLOYMENT = tuple(e.value for e in EmploymentSignal)
_ALL_GEOGRAPHY = tuple(g.value for g in GeographySignal)

# ---------------------------------------------------------------------------
# Versioned bilingual rule set (English + Danish), all with word boundaries.
# Order matters: explicit negative cases first, then the more specific
# families, then broader software wording, then adjacent, then bare role
# words. The literal matched term is recorded as explanation evidence.
# ---------------------------------------------------------------------------

# Negative cases: a hit here classifies NOT_ENGINEERING even when a positive
# family term is also present ("AI Sales Manager", "Software Sales Consultant",
# "Data Entry Clerk", "Technical Recruiter", "Open Application").
_NEGATIVE = re.compile(
    r"\b("
    r"sales|salg\w*|sælger\w*|account\s+manager|"
    r"business\s+(development|operations|analyst|manager|consultant)|forretning\w*|"
    r"recruit\w*|rekrutter\w*|talent\s+acquisition|"
    r"data\s+entry|dataindtast\w*|marketing|"
    r"open\s+application|åben\s+ansøgning|unsolicited"
    r")\b",
    re.IGNORECASE,
)
# AI/ML tokens: require an engineering word too, so "AI Product Manager"
# abstains (unknown) instead of being labelled an engineering role. Danish
# compounds ("maskinlæringsingeniør") are matched suffix-tolerantly.
_AI_TOKEN = re.compile(
    r"\b(?:ai|ml|llm|genai|gen\s?ai|generative\s+ai|generativ\s+ai|machine\s+learning"
    r"|maskinlæring\w*|kunstig\s+intelligens)\b",
    re.IGNORECASE,
)
# Engineering role words: English with word boundaries, Danish role words as
# word suffixes so compounds like "softwareudvikler" match.
_ENG_WORD = re.compile(
    r"\b(?:engineer|developer|developler|scientist|forsker)\b|\b\w*(?:udvikler|ingeniør|programmør)\b",
    re.IGNORECASE,
)
_DATA_ENGINEERING = re.compile(
    r"\bdata\s+(?:engineer|ingeniør)\b|\b\w*data(?:ingeniør|engineer)\b|\bdata\s+platform\b",
    re.IGNORECASE,
)
_SOFTWARE_PREFIX = re.compile(
    r"\b(?:software|backend|back[\s-]?end|web|app|application|mobile|ios|android|embedded)"
    r"\s+(?:engineer|ingeniør|developer|udvikler|developler)\b"
    r"|\b(?:software|backend|back[\s-]?end)\s+engineering\b",
    re.IGNORECASE,
)
# Qualified non-software engineering titles: abstain (UNKNOWN) instead of
# letting a bare "engineer" word claim the software family — a hardware,
# network, mechanical or similar engineer is not a software role.
_NON_SOFTWARE_ENGINEERING = re.compile(
    r"\b(?:hardware|network|mechanical|civil|electrical|cryogenic|firmware|rf|analog|optical)"
    r"\s+(?:engineer|ingeniør)\b",
    re.IGNORECASE,
)
_ADJACENT = [
    re.compile(r"\bfull[\s-]?stack\b", re.IGNORECASE),
    re.compile(
        r"\b(?:platform|mlops|devops|sre|site\s+reliability|infrastructure|qa|test)"
        r"\s+(?:engineer|ingeniør|udvikler)\b",
        re.IGNORECASE,
    ),
    # Danish compounds: "platformingeniør", "devopsudvikler", ...
    re.compile(
        r"\b(?:platform|mlops|devops|sre)\w*(?:ingeniør|udvikler|engineer)\b", re.IGNORECASE
    ),
    re.compile(r"\b(?:platform|mlops|devops|sre)\b", re.IGNORECASE),
    re.compile(r"\b(?:data\s+scientist|dataforsker|analyst|analytiker)\b", re.IGNORECASE),
]
_SOFTWARE_BARE = re.compile(
    r"\b(?:softwareudvikler|softwareingeniør|backendudvikler|backendingeniør|webudvikler|"
    r"appudvikler|programmør|programmer|developer|engineer)\b|\b\w*(?:udvikler|ingeniør)\b",
    re.IGNORECASE,
)
# Graduate programmes are adjacent ONLY when no role word matched (a
# "Graduate Software Engineer" is a software role with an early marker).
_GRADUATE = re.compile(r"\b(?:graduate|nyuddannet)\b", re.IGNORECASE)

# Seniority markers (title-derived; the catalog has no structured seniority
# field, so structured seniority evidence does not exist yet — recorded as
# title signals only, never as years-of-experience claims). Danish compounds
# ("produktchef", "afdelingsleder") match suffix-tolerantly; "entry" only
# counts as an early marker in the "entry-level" sense, never in "data entry".
_EARLY_MARKER = re.compile(
    r"\b(?:junior|graduate|entry[\s-]*level|associate|trainee|nyuddannet|kandidat|new\s+grad)\b",
    re.IGNORECASE,
)
_SENIOR_MARKER = re.compile(
    r"\b(?:senior|staff|principal|lead|manager|head\s+of|vp|director)\b|\b\w*(?:chef|leder|direktør)\b",
    re.IGNORECASE,
)

# Employment-type evidence. The structured `employment_type` field is the
# explicit evidence; title wording is a fallback signal, labelled as such.
_FULLTIME = re.compile(r"\bfull[\s-]?time\b|\bfuldtid\b|\bfuld\s+tid\b|\bheltid\b", re.IGNORECASE)
_OTHER_TYPE = re.compile(
    r"\b(part[\s-]?time|deltid|halvtid|internship|praktik\w*|student|studerende|"
    r"contract|kontrakt|freelance|vikar\w*|temporary|seasonal)\b",
    re.IGNORECASE,
)
# "Smart contract" is an engineering DOMAIN, not employment wording: mask it
# out of the title before looking for title-derived contract signals.
_SMART_CONTRACT = re.compile(r"\bsmart\s+contracts?\b|\bsmart\s+kontrakt\w*", re.IGNORECASE)


@dataclass(frozen=True)
class PreferenceProfile:
    """The owner's private, editable preference profile (never committed).

    `preferred` lists dimension values in preference order (rank 0..);
    `accepted` values rank next; `discouraged` values rank last but stay
    browsable — nothing is ever excluded by the profile. The neutral default
    accepts every value, so relevance ordering without a profile file only
    applies the fixed rule-set ordering (family tail, then vacancy id).
    """

    version: int = PROFILE_VERSION
    role_families_preferred: tuple[str, ...] = ()
    seniority_preferred: tuple[str, ...] = ()
    seniority_accepted: tuple[str, ...] = _ALL_SENIORITY
    seniority_discouraged: tuple[str, ...] = ()
    employment_preferred: tuple[str, ...] = ()
    employment_accepted: tuple[str, ...] = _ALL_EMPLOYMENT
    employment_discouraged: tuple[str, ...] = ()
    geography_preferred: tuple[str, ...] = ()
    geography_accepted: tuple[str, ...] = _ALL_GEOGRAPHY
    geography_discouraged: tuple[str, ...] = ()
    technical_terms: tuple[str, ...] = ()
    source: str = "default"  # "default" (no profile file) or "file"


def neutral_profile() -> PreferenceProfile:
    """The built-in default used when no private profile file exists."""
    return PreferenceProfile()


def _validate_value_list(
    raw: object, allowed: frozenset[str] | None, what: str, *, max_items: int = 32
) -> tuple[str, ...]:
    """Validate a list of non-empty strings; `allowed=None` accepts any value."""
    if not isinstance(raw, list) or not all(isinstance(v, str) and v for v in raw):
        raise ValueError(f"{what} must be a list of non-empty strings")
    if len(raw) > max_items:
        raise ValueError(f"{what} must list at most {max_items} values")
    values = tuple(v.strip().lower() for v in raw)
    if allowed is not None:
        for v in values:
            if v not in allowed:
                raise ValueError(f"{what} value {v!r} is not one of {sorted(allowed)}")
    if len(set(values)) != len(values):
        raise ValueError(f"{what} lists a value more than once")
    return values


def _section(raw: dict[str, object], key: str) -> dict[str, object]:
    value = raw.get(key, {})
    if not isinstance(value, dict):
        raise ValueError(f"profile [{key}] must be a table")
    return value


@dataclass(frozen=True)
class TieredPreference:
    """One dimension's preferred/accepted/discouraged value lists."""

    preferred: tuple[str, ...] = ()
    accepted: tuple[str, ...] = ()
    discouraged: tuple[str, ...] = ()

    def check_no_overlap(self, what: str) -> None:
        seen: set[str] = set()
        for values in (self.preferred, self.accepted, self.discouraged):
            for v in values:
                if v in seen:
                    raise ValueError(
                        f"profile {what} value {v!r} appears in more than one of "
                        "preferred/accepted/discouraged"
                    )
                seen.add(v)


def _tiered(
    section: dict[str, object], what: str, allowed: frozenset[str], all_values: tuple[str, ...]
) -> TieredPreference:
    preferred = _validate_value_list(section.get("preferred", []), allowed, f"{what}.preferred")
    discouraged = _validate_value_list(
        section.get("discouraged", []), allowed, f"{what}.discouraged"
    )
    accepted_raw = section.get("accepted")
    if accepted_raw is None:
        # Default: every value not named in preferred/discouraged.
        accepted = tuple(v for v in all_values if v not in preferred and v not in discouraged)
    else:
        accepted = _validate_value_list(accepted_raw, allowed, f"{what}.accepted")
    tiered = TieredPreference(preferred=preferred, accepted=accepted, discouraged=discouraged)
    tiered.check_no_overlap(what)
    return tiered


def load_profile(path: Path) -> PreferenceProfile:
    """Load and validate the private preference profile TOML (version 1).

    The profile is preference context only — it never fabricates vacancy
    evidence and never excludes rows; it only orders and labels.
    """
    with path.open("rb") as fh:
        raw = tomllib.load(fh)
    if not isinstance(raw, dict):
        raise ValueError("profile must be a TOML table")
    version = raw.get("version", PROFILE_VERSION)
    if isinstance(version, bool) or not isinstance(version, int) or version != PROFILE_VERSION:
        raise ValueError(f"profile version must be {PROFILE_VERSION}")
    families = _section(raw, "role_families")
    seniority = _section(raw, "seniority")
    employment = _section(raw, "employment")
    geography = _section(raw, "geography")
    technical = _section(raw, "technical")

    role_preferred = _validate_value_list(
        families.get("preferred", []), _ROLE_FAMILY_VALUES, "role_families.preferred"
    )
    seniority_tier = _tiered(seniority, "seniority", _SENIORITY_VALUES, _ALL_SENIORITY)
    employment_tier = _tiered(employment, "employment", _EMPLOYMENT_VALUES, _ALL_EMPLOYMENT)
    geography_tier = _tiered(geography, "geography", _GEOGRAPHY_VALUES, _ALL_GEOGRAPHY)
    terms = _validate_value_list(technical.get("terms", []), None, "technical.terms", max_items=64)
    return PreferenceProfile(
        version=version,
        role_families_preferred=role_preferred,
        seniority_preferred=seniority_tier.preferred,
        seniority_accepted=seniority_tier.accepted,
        seniority_discouraged=seniority_tier.discouraged,
        employment_preferred=employment_tier.preferred,
        employment_accepted=employment_tier.accepted,
        employment_discouraged=employment_tier.discouraged,
        geography_preferred=geography_tier.preferred,
        geography_accepted=geography_tier.accepted,
        geography_discouraged=geography_tier.discouraged,
        technical_terms=terms,
        source="file",
    )


@dataclass(frozen=True)
class RankingInput:
    """The permitted catalog metadata one vacancy is classified from.

    Built from the read projection over the PRESENTED (retention-visible,
    qualifying) occurrences only, so suppressed evidence can never leak in.
    """

    vacancy_id: int
    title: str
    employment_type: str | None
    work_mode: WorkMode
    location_text: str | None
    geography_text: str | None
    denmark_eligibility: DenmarkEligibility
    # Per-field provenance from the shared resolver: {field: {source_key, ...}}.
    field_provenance: dict[str, object] | None


@dataclass(frozen=True)
class Dimension:
    """One classified dimension with its rank and human-readable evidence."""

    name: str
    value: str
    rank: int
    evidence: tuple[str, ...]
    unknown: bool


@dataclass(frozen=True)
class RelevanceAssessment:
    """Read-time relevance of one vacancy. Never persisted."""

    rules_version: str
    profile_version: int
    profile_source: str
    dimensions: tuple[Dimension, ...]
    # Lexicographic ordering key; the last element is -vacancy_id so the
    # tie-break matches the default newest-first order and is deterministic.
    sort_key: tuple[int, ...]
    suitability: str  # "strong" | "plausible" | "uncertain" | "low"
    uncertainty: str  # "low" | "medium" | "high"
    reasons: tuple[str, ...]  # most important contributing evidence
    unknowns: tuple[str, ...]  # dimensions with absent/conflicting evidence


def _provenance_label(field_provenance: dict[str, object] | None, field_name: str) -> str:
    prov = field_provenance.get(field_name) if field_provenance else None
    if isinstance(prov, dict):
        source = prov.get("source_key")
        if isinstance(source, str) and source:
            return f"source {source}"
    return "source unknown"


def classify_occupation(title: str) -> tuple[RoleFamily, tuple[str, ...]]:
    """Classify the occupational family from the title (bilingual rules).

    Returns the family and the literal matched terms (explanation evidence).
    Negative cases win over positive ones; absent signals abstain to UNKNOWN.
    """
    neg = _NEGATIVE.search(title)
    if neg:
        return RoleFamily.NOT_ENGINEERING, (neg.group(0),)
    ai = _AI_TOKEN.search(title)
    eng = _ENG_WORD.search(title)
    if ai and eng:
        return RoleFamily.AI_ML, (ai.group(0), eng.group(0))
    data = _DATA_ENGINEERING.search(title)
    if data:
        return RoleFamily.DATA_ENGINEERING, (data.group(0),)
    sw = _SOFTWARE_PREFIX.search(title)
    if sw:
        return RoleFamily.SOFTWARE, (sw.group(0),)
    for pattern in _ADJACENT:
        m = pattern.search(title)
        if m:
            return RoleFamily.ADJACENT, (m.group(0),)
    non_sw = _NON_SOFTWARE_ENGINEERING.search(title)
    if non_sw:
        return RoleFamily.UNKNOWN, (non_sw.group(0),)
    bare = _SOFTWARE_BARE.search(title)
    if bare:
        return RoleFamily.SOFTWARE, (bare.group(0),)
    grad = _GRADUATE.search(title)
    if grad:
        return RoleFamily.ADJACENT, (grad.group(0),)
    return RoleFamily.UNKNOWN, ()


def classify_seniority(title: str) -> tuple[SenioritySignal, tuple[str, ...]]:
    """Title-derived seniority signal. Missing markers are UNKNOWN (not
    junior evidence); conflicting early+senior markers abstain to UNKNOWN."""
    early = _EARLY_MARKER.search(title)
    senior = _SENIOR_MARKER.search(title)
    if early and senior:
        return SenioritySignal.UNKNOWN, (early.group(0), senior.group(0))
    if senior:
        return SenioritySignal.SENIOR, (senior.group(0),)
    if early:
        return SenioritySignal.EARLY, (early.group(0),)
    return SenioritySignal.UNKNOWN, ()


def classify_employment(
    employment_type: str | None, title: str, provenance: dict[str, object] | None
) -> tuple[EmploymentSignal, tuple[str, ...]]:
    """Classify employment compatibility from explicit structured evidence
    first, title wording second (labelled). Absent/conflicting/uninterpretable
    evidence is UNKNOWN — unknowns stay browsable, never excluded."""
    # Title-derived signals scan the title with smart-contract domain wording
    # masked, so "Smart Contract Developer" is not read as contract employment.
    title_scan = _SMART_CONTRACT.sub(" ", title)
    title_full = _FULLTIME.search(title_scan)
    title_other = _OTHER_TYPE.search(title_scan)
    title_signal: EmploymentSignal | None = None
    title_match: str | None = None
    if title_full and not title_other:
        title_signal, title_match = EmploymentSignal.FULL_TIME, title_full.group(0)
    elif title_other and not title_full:
        title_signal, title_match = EmploymentSignal.OTHER_KNOWN, title_other.group(0)
    elif title_full and title_other:
        title_signal, title_match = (
            EmploymentSignal.UNKNOWN,
            f"{title_full.group(0)} / {title_other.group(0)}",
        )
    if employment_type is not None and employment_type.strip():
        value = employment_type.strip()
        # Normalize separators so provider-verbatim values like "full_time"
        # (Remotive job_type, Arbeitnow job_types) match the same patterns.
        normalized = re.sub(r"[_\-]+", " ", value)
        full = _FULLTIME.search(normalized)
        other = _OTHER_TYPE.search(normalized)
        if full and other:
            return EmploymentSignal.UNKNOWN, (
                f'employment_type "{value}" mixes full-time and other wording (conflict, '
                f"{_provenance_label(provenance, 'employment_type')})",
            )
        if full:
            signal = EmploymentSignal.FULL_TIME
        elif other:
            signal = EmploymentSignal.OTHER_KNOWN
        else:
            # Explicit but uninterpretable value: abstain, but say the
            # evidence exists so it is not mistaken for "missing".
            return EmploymentSignal.UNKNOWN, (
                f'employment_type "{value}" present but not recognized as full-time or a known '
                f"other type ({_provenance_label(provenance, 'employment_type')})",
            )
        if title_signal is not None and title_signal != signal:
            return EmploymentSignal.UNKNOWN, (
                f'conflicting employment evidence: employment_type "{value}" vs title '
                f'"{title_match}"',
            )
        return signal, (
            f'employment_type "{value}" ({_provenance_label(provenance, "employment_type")})',
        )
    if title_signal is not None:
        return title_signal, (f'title "{title_match}" (field title, title-derived)',)
    return EmploymentSignal.UNKNOWN, ()


def classify_geography(
    work_mode: WorkMode,
    location_text: str | None,
    geography_text: str | None,
    denmark_eligibility: DenmarkEligibility,
    municipalities: Sequence[str],
    provenance: dict[str, object] | None,
) -> tuple[GeographySignal, tuple[str, ...]]:
    """Geographic suitability. Work mode, workplace geography and remote
    eligibility stay independent facts; an in-area workplace with unknown
    mode is labelled, and remote eligibility unknown stays separately
    inspectable (never treated as ineligible)."""
    area_hit = area_match_hit(location_text, geography_text, list(municipalities))
    in_area = area_hit is not None
    mode_src = _provenance_label(provenance, "work_mode")
    if work_mode == WorkMode.REMOTE:
        if denmark_eligibility == DenmarkEligibility.ELIGIBLE:
            return GeographySignal.REMOTE_ELIGIBLE, (
                f"work_mode remote + explicit Denmark-eligible restrictions ({mode_src})",
            )
        if denmark_eligibility == DenmarkEligibility.INELIGIBLE:
            return GeographySignal.REMOTE_INELIGIBLE, (
                f"work_mode remote + explicit Denmark-ineligible restrictions ({mode_src})",
            )
        return GeographySignal.REMOTE_UNRESOLVED, (
            "work_mode remote, Denmark eligibility unresolved — "
            f"no explicit restriction evidence ({mode_src})",
        )
    if work_mode in (WorkMode.ONSITE, WorkMode.HYBRID):
        if in_area:
            return GeographySignal.LOCAL_AREA, (
                f'work_mode {work_mode.value} + area match "{area_hit}" '
                f"in location/geography evidence ({mode_src})",
            )
        # No area match. Only claim "outside" when there IS workplace evidence
        # that simply does not match the area; with no location/geography
        # evidence at all the geography stays unresolved (unknown), never
        # asserted as outside.
        if (location_text or "").strip() or (geography_text or "").strip():
            return GeographySignal.LOCAL_OUTSIDE, (
                f"work_mode {work_mode.value} + location/geography evidence present but no "
                f"area match ({mode_src})",
            )
        return GeographySignal.LOCAL_UNRESOLVED, (
            f"work_mode {work_mode.value} but no location/geography evidence at all — "
            f"workplace unresolved ({mode_src})",
        )
    # Unknown work mode: a verified in-area workplace stays useful with an
    # explicit unknown-mode label; without area evidence it is unresolved.
    if in_area:
        return GeographySignal.LOCAL_AREA_MODE_UNKNOWN, (
            f'work_mode unknown + area match "{area_hit}" '
            f"in location/geography evidence ({mode_src})",
        )
    return GeographySignal.LOCAL_UNRESOLVED, (
        f"work_mode unknown and no area match in location/geography evidence ({mode_src})",
    )


def classify_technical(title: str, terms: Sequence[str]) -> tuple[str, ...]:
    """Literal technology signals from the title only, with token-edge
    lookarounds (so "java" does not match "javascript", while
    punctuation-bearing terms like "c++", "c#" or ".net" still match at token
    edges). No tags exist in the catalog, so anything not literally present in
    the title is unknown — never fabricated. Returns the matched literal terms."""
    matched: list[str] = []
    for term in terms:
        if re.search(rf"(?<!\w){re.escape(term)}(?!\w)", title, re.IGNORECASE):
            matched.append(term)
    return tuple(matched)


def _value_rank(
    value: str, preferred: tuple[str, ...], accepted: tuple[str, ...], discouraged: tuple[str, ...]
) -> int:
    """Rank by TIER, not by list position: the preferred list is an explicit
    order, but every accepted value shares one rank and every discouraged
    value shares one rank, so a neutral profile (everything accepted) leaves
    the dimension fully inert instead of imposing the enum's declaration
    order."""
    if value in preferred:
        return preferred.index(value)
    if value in accepted:
        return len(preferred)
    if value in discouraged:
        return len(preferred) + 1
    return len(preferred) + 2


def _occupation_rank(family: RoleFamily, preferred: tuple[str, ...]) -> int:
    # Ordering: the profile's preferred families first, then the remaining
    # core engineering families in canonical order, then adjacent, then
    # unknown (abstention), then demonstrably non-engineering — everything
    # stays browsable, nothing is excluded.
    core = [RoleFamily.SOFTWARE.value, RoleFamily.AI_ML.value, RoleFamily.DATA_ENGINEERING.value]
    tail = [RoleFamily.ADJACENT.value, RoleFamily.UNKNOWN.value, RoleFamily.NOT_ENGINEERING.value]
    order = list(preferred) + [f for f in core + tail if f not in preferred]
    if family.value in order:
        return order.index(family.value)
    return len(order)


def assess_vacancy(
    item: RankingInput, profile: PreferenceProfile, area_municipalities: Sequence[str]
) -> RelevanceAssessment:
    """Classify one vacancy into independent dimensions and build the
    transparent lexicographic sort key.

    Key order: occupation, seniority, employment, geography, technical,
    then -vacancy_id (deterministic tie-break matching the default order).
    No weighted numerical score is produced or exposed.
    """
    provenance = item.field_provenance
    title_src = _provenance_label(provenance, "title")
    family, occ_terms = classify_occupation(item.title)
    seniority, sen_terms = classify_seniority(item.title)
    employment, emp_evidence = classify_employment(item.employment_type, item.title, provenance)
    geography, geo_evidence = classify_geography(
        item.work_mode,
        item.location_text,
        item.geography_text,
        item.denmark_eligibility,
        area_municipalities,
        provenance,
    )
    tech = classify_technical(item.title, profile.technical_terms)
    tech_configured = bool(profile.technical_terms)

    occ_rank = _occupation_rank(family, profile.role_families_preferred)
    sen_rank = _value_rank(
        seniority.value,
        profile.seniority_preferred,
        profile.seniority_accepted,
        profile.seniority_discouraged,
    )
    emp_rank = _value_rank(
        employment.value,
        profile.employment_preferred,
        profile.employment_accepted,
        profile.employment_discouraged,
    )
    geo_rank = _value_rank(
        geography.value,
        profile.geography_preferred,
        profile.geography_accepted,
        profile.geography_discouraged,
    )
    # Technical evidence only where literally supported: with no configured
    # terms the dimension is inert (rank 0, not an unknown); otherwise matched
    # terms rank above no match.
    tech_rank = 0 if not tech_configured else (0 if tech else 1)

    sort_key = (occ_rank, sen_rank, emp_rank, geo_rank, tech_rank, -item.vacancy_id)

    occ_evidence: tuple[str, ...] = ()
    if occ_terms:
        occ_evidence = (f'title "{" / ".join(occ_terms)}" (field title, {title_src})',)
    else:
        occ_evidence = ("no supported occupation signal in title — abstained",)
    sen_evidence = (
        (f'title "{" / ".join(sen_terms)}" (field title, {title_src})',)
        if sen_terms
        else ("no seniority marker in title — unknown, not junior evidence",)
    )

    dimensions = (
        Dimension("occupation", family.value, occ_rank, occ_evidence, family == RoleFamily.UNKNOWN),
        Dimension(
            "seniority",
            seniority.value,
            sen_rank,
            sen_evidence,
            seniority == SenioritySignal.UNKNOWN,
        ),
        Dimension(
            "employment",
            employment.value,
            emp_rank,
            emp_evidence,
            employment == EmploymentSignal.UNKNOWN,
        ),
        Dimension(
            "geography",
            geography.value,
            geo_rank,
            geo_evidence,
            geography in (GeographySignal.LOCAL_UNRESOLVED, GeographySignal.REMOTE_UNRESOLVED),
        ),
        Dimension(
            "technical",
            ",".join(tech) if tech else ("none" if tech_configured else "not_configured"),
            tech_rank,
            (f"title match: {', '.join(tech)} (field title, {title_src})",) if tech else (),
            tech_configured and not tech,
        ),
    )

    # Overall suitability (display label only — a qualitative tier derived
    # from the dimension ranks, never a probability or score). "strong"
    # additionally requires a PREFERRED geography (in-area workplace or
    # confirmed Denmark-eligible remote), so unresolved remote eligibility
    # never reads as a strong recommendation.
    # Acceptance is tier MEMBERSHIP, not a rank threshold: a value is
    # acceptable iff it is in the profile's preferred or accepted list, so an
    # explicitly discouraged value can never satisfy these checks regardless
    # of how many values share a tier.
    sen_ok = (
        seniority.value in profile.seniority_preferred
        or seniority.value in profile.seniority_accepted
    )
    emp_ok = (
        employment.value in profile.employment_preferred
        or employment.value in profile.employment_accepted
    )
    geo_preferred = geography.value in profile.geography_preferred
    occ_preferred = family.value in profile.role_families_preferred
    if family == RoleFamily.NOT_ENGINEERING or geography == GeographySignal.REMOTE_INELIGIBLE:
        suitability = "low"
    elif occ_preferred and sen_ok and emp_ok and geo_preferred:
        suitability = "strong"
    elif (occ_preferred or family == RoleFamily.ADJACENT) and sen_ok and emp_ok:
        suitability = "plausible"
    else:
        suitability = "uncertain"

    unknowns = tuple(d.name for d in dimensions if d.unknown)
    n_unknown = len(unknowns)
    uncertainty = "low" if n_unknown <= 1 else ("medium" if n_unknown <= 3 else "high")

    reasons: list[str] = []
    if occ_terms:
        reasons.append(f'role {family.value} (title "{" / ".join(occ_terms)}")')
    else:
        reasons.append("role unknown (no supported title signal)")
    if sen_terms:
        reasons.append(f'seniority {seniority.value} (title "{" / ".join(sen_terms)}")')
    else:
        reasons.append("seniority unknown")
    if employment == EmploymentSignal.FULL_TIME:
        reasons.append("full-time (explicit or title evidence)")
    elif employment == EmploymentSignal.OTHER_KNOWN:
        reasons.append("employment type other than full-time (explicit evidence)")
    else:
        reasons.append("employment type unknown")
    reasons.append(f"geography {geography.value}")
    if tech:
        reasons.append(f"tech {', '.join(tech)} (title)")

    return RelevanceAssessment(
        rules_version=RULES_VERSION,
        profile_version=profile.version,
        profile_source=profile.source,
        dimensions=dimensions,
        sort_key=sort_key,
        suitability=suitability,
        uncertainty=uncertainty,
        reasons=tuple(reasons),
        unknowns=unknowns,
    )
