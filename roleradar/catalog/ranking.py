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
  data entry, open applications, business operations labelled AI). m06a.8:
  a PREFERRED family (software, ai_ml, data_engineering) is only assigned on
  meaningful POSITIVE occupational evidence — a bare or ambiguously qualified
  "engineer/developer/udvikler/ingeniør" word abstains (UNKNOWN, still
  browsable) unless the title also carries supported technical context
  (software-specific wording, a programming language/stack, or a
  platform/security/QA context that makes the role adjacent). Explicit
  structured evidence (the ``employment_type`` field) is kept separate from
  title-derived signals; every surfaced reason names the contributing field
  and its source when provenance is available.
- Abstention: missing or conflicting evidence is UNKNOWN, never a confirmed
  incompatibility and never fabricated (no invented years, skills, contract
  types or eligibility). A senior title is a senior signal; a missing senior
  marker is NOT positive junior evidence.
- Ordering is a TRANSPARENT lexicographic key over per-dimension ranks (see
  ``assess_vacancy``) — not an opaque weighted score. M06A.1: all PREFERRED
  core role families share one occupational relevance tier (0), so
  suitability differences are decided by the seniority/employment/
  geography/technical dimensions inside that tier; the preferred-list
  position survives only as the final substantive tie-break. The final
  tie-breaker is -identity (vacancy id on the catalog, the same
  deterministic tie-break as the default newest-first order; live result
  sets pass a session-local ordinal), so pagination over a frozen snapshot
  at one clock is stable.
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
from typing import Literal

from roleradar.catalog.workplace import WorkplaceAssessment, assess_workplace
from roleradar.domain import DenmarkEligibility, WorkMode

RULES_VERSION = "m06a.8-2026-12-06"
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
    # M05A: outside-area workplace with the work mode still explicitly unknown.
    LOCAL_OUTSIDE_MODE_UNKNOWN = "local_outside_mode_unknown"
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
# words GATED on supported technical context (m06a.8), then graduate
# programmes, then abstention. The literal matched term is recorded as
# explanation evidence.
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
# compounds ("maskinlæringsingeniør") are matched suffix-tolerantly. m06a.8
# adds the recognizable ML specializations deep learning / computer vision /
# reinforcement learning (EN + DA).
_AI_TOKEN = re.compile(
    r"\b(?:ai|ml|llm|genai|gen\s?ai|generative\s+ai|generativ\s+ai|machine\s+learning"
    r"|maskinlæring\w*|kunstig\s+intelligens"
    r"|deep\s+learning|dyb\s+læring|computer\s+vision|reinforcement\s+learning)\b",
    re.IGNORECASE,
)
# Engineering role words: English with word boundaries, Danish role words as
# word suffixes so compounds like "softwareudvikler" match.
_ENG_WORD = re.compile(
    r"\b(?:engineer|developer|developler|scientist|forsker)\b|\b\w*(?:udvikler|ingeniør|programmør)\b",
    re.IGNORECASE,
)
# Data engineering: the "data engineer" / "data platform" specializations,
# plus the analytics-engineer specialization (m06a.8, a recognized data
# engineering title previously claimed by the bare "engineer" word).
_DATA_ENGINEERING = re.compile(
    r"\bdata\s+(?:engineer|ingeniør)\b|\b\w*data(?:ingeniør|engineer)\b|\bdata\s+platform\b"
    r"|\banalytics\s+(?:engineer|ingeniør)\b",
    re.IGNORECASE,
)
_SOFTWARE_PREFIX = re.compile(
    r"\b(?:software|backend|back[\s-]?end|web|app|application|mobile|ios|android|embedded)"
    r"\s+(?:engineer|ingeniør|developer|udvikler|developler)\b"
    r"|\b(?:software|backend|back[\s-]?end)\s+engineering\b",
    re.IGNORECASE,
)
# Customer-facing / support wording (m06a.8): an engineer title carried only
# by this wording is NOT positive engineering evidence — solutions, forward
# deployed, support, field-application, customer-success, presales, helpdesk
# and service-desk "engineers" abstain instead of claiming a preferred family
# ("AI Solution Engineer" must not become ai_ml, "PNT Solutions Engineer"
# must not become software).
_CUSTOMER_FACING = re.compile(
    r"\b(?:solutions?\s+engineer|forward\s+deployed|"
    r"support\s+engineer|technical\s+support|field\s+(?:application\s+)?engineer|"
    r"customer\s+success\s+engineer|presales|pre[\s-]?sales|help\s?desk|service\s+desk|"
    r"anvendelsesingeniør|løsningsingeniør|supportingeniør)\b",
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
    re.compile(r"\b(?:data\s+scientist|dataforsker)\b", re.IGNORECASE),
    # Analyst wording is adjacent ONLY when narrowly qualified with "data"
    # (M06A.1): "Data Analyst" stays adjacent, a bare "Financial Analyst" /
    # "Business Analyst" / "Analytiker" abstains (UNKNOWN).
    re.compile(r"\bdata\s+analyst\b|\bdataanalytiker\b", re.IGNORECASE),
]
# Qualified non-software engineering titles: abstain (UNKNOWN) instead of
# letting a bare "engineer" word claim the software family — a hardware,
# network, mechanical or similar engineer is not a software role. Up to two
# qualifier words may sit between the discipline and the role word, so
# "Mechanical Design Engineer" abstains too (M06A.1 reviewed trade-off).
# m06a.8 adds electronics and firewall engineering.
_NON_SOFTWARE_ENGINEERING = re.compile(
    r"\b(?:hardware|network|mechanical|civil|electrical|cryogenic|firmware|rf|analog|optical"
    r"|electronics|firewall)"
    r"\s+(?:\w+\s+){0,2}?(?:engineer|ingeniør)\b",
    re.IGNORECASE,
)
# Danish non-software engineering compounds ("kvalitetsingeniør" = quality
# engineer, ...) abstain instead of being claimed by the bare
# udvikler/ingeniør suffix rule.
_NON_SOFTWARE_ENGINEERING_DK = re.compile(
    r"\b\w*(?:kvalitetsingeniør|maskiningeniør|bygningsingeniør|elektroingeniør|"
    r"produktionsingeniør|anlægsingeniør|kemiingeniør|miljøingeniør|elektronikingeniør)\b",
    re.IGNORECASE,
)
# m06a.8 positive-evidence gate for BARE role words. A bare
# "engineer/developer/udvikler/ingeniør" only claims a family when the title
# also carries supported technical context:
# - _SOFTWARE_CONTEXT: software-specific evidence (software/web/app/mobile
#   wording, a programming language or stack, low-code, a Danish
#   qualifier+role compound like "softwareudvikler") -> SOFTWARE.
# - _ADJACENT_CONTEXT: platform/cloud/infrastructure/security/QA/storage
#   context -> ADJACENT (technical adjacent role, browsable, not preferred).
# Punctuation-bearing terms (c++, c#, .net) use token-edge lookarounds like
# classify_technical, because \b does not fire next to "." or "#".
_SOFTWARE_CONTEXT = re.compile(
    r"\b(?:software|websites?|apps?|applications?|mobile|mobil|ios|android|frontend|front[\s-]?end|"
    r"backend|back[\s-]?end|"
    r"saas|games?|spil|"
    r"blockchain|smart\s+contracts?|programming|low[\s-]?code|it[\s-]?(?:udvikler|ingeniør)|"
    r"programmering|udvikling|java|javascript|typescript|python|golang|rust|ruby|php|kotlin|"
    r"swift|scala|perl|haskell|elixir|clojure|react|angular|vue|node\.?js|django|flask|"
    r"html|css|sql|wordpress|salesforce|abap|flutter|dart)\b"
    r"|(?<!\w)(?:c\+\+|c#|\.net)(?!\w)"
    r"|\b(?:software|backend|frontend|web|app|mobil)"
    r"\w*(?:udvikler|ingeniør|programmør|engineer|developer)\b",
    re.IGNORECASE,
)
_ADJACENT_CONTEXT = re.compile(
    r"\b(?:cloud|sky|platform|infrastruktur|infrastructure|devops|devsecops|sre|"
    r"site\s+reliability|qa|test|testing|security|sikkerhed|cyber|storage|lagring|"
    r"container|virtualis\w*|kubernetes|k8s|docker|openshift|ui|ux|database|mysql|"
    r"postgresql|postgres|mongodb|redis|elasticsearch)\b"
    r"|\b(?:cloud|sky|platform|sikkerhed|infrastruktur)\w*(?:udvikler|ingeniør|engineer)\b",
    re.IGNORECASE,
)
# Self-qualifying Danish compounds: the qualifier is part of the role word
# itself ("softwareudvikler", "backendingeniør", "programmør"), so they claim
# SOFTWARE directly. A BARE role word ("engineer", "developer", "udvikler",
# "ingeniør" suffix with no qualifier) no longer does (m06a.8) — that is what
# let "Finance Systems Engineer" claim the software family.
_SOFTWARE_SELF_QUALIFIED = re.compile(
    r"\b(?:softwareudvikler|softwareingeniør|backendudvikler|backendingeniør|webudvikler|"
    r"appudvikler|programmør|programmer)\b",
    re.IGNORECASE,
)
_SOFTWARE_BARE = re.compile(
    r"\b(?:developer|developler|engineer)\b|\b\w*(?:udvikler|ingeniør)\b",
    re.IGNORECASE,
)
# Graduate programmes are adjacent ONLY when no positive role evidence claimed
# a family (a "Graduate Software Engineer" is a software role with an early
# marker; a "Graduate Geotechnical Engineer" abstains on the bare word and
# falls through to the graduate marker -> adjacent, never preferred).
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
    `identity` is the caller-owned row identity used as the final sort
    tie-break (-identity, descending — the catalog's newest-first analog);
    live result sets pass identity=-ordinal so ties keep the returned order.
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
    identity: int | None = None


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
    # Lexicographic ordering key; the last element is -identity so the
    # tie-break matches the default newest-first order and is deterministic.
    sort_key: tuple[int, ...]
    # Occupational relevance label, presented SEPARATELY from suitability
    # evidence: "preferred_family" | "core_family" | "adjacent" |
    # "not_engineering" | "unknown".
    role_match: str
    suitability: str  # "strong" | "plausible" | "uncertain" | "low"
    uncertainty: str  # "low" | "medium" | "high"
    reasons: tuple[str, ...]  # most important contributing evidence
    unknowns: tuple[str, ...]  # dimensions with absent/conflicting evidence


def _provenance_label(field_provenance: dict[str, object] | None, field_name: str) -> str:
    prov = field_provenance.get(field_name) if field_provenance else None
    if isinstance(prov, dict):
        source = prov.get("source_key")
        field = prov.get("field")
        if isinstance(source, str) and source:
            if isinstance(field, str) and field:
                return f"source {source}, field {field}"
            return f"source {source}"
    return "source unknown"


def classify_occupation(title: str) -> tuple[RoleFamily, tuple[str, ...]]:
    """Classify the occupational family from the title (bilingual rules).

    Returns the family and the literal matched terms (explanation evidence).
    Negative cases win over positive ones; absent signals abstain to UNKNOWN.
    m06a.8: a preferred family (software / ai_ml / data_engineering) requires
    meaningful POSITIVE occupational evidence — a bare or ambiguously
    qualified engineer/developer word only claims a family when supported
    technical context is also present (software-specific wording or a
    language/stack -> SOFTWARE; platform/security/QA context -> ADJACENT);
    otherwise it abstains to UNKNOWN and stays browsable. Customer-facing
    wording (solutions/forward-deployed/support/field-application engineer)
    blocks the positive claims entirely.
    """
    neg = _NEGATIVE.search(title)
    if neg:
        return RoleFamily.NOT_ENGINEERING, (neg.group(0),)
    weak = _CUSTOMER_FACING.search(title)
    ai = _AI_TOKEN.search(title)
    eng = _ENG_WORD.search(title)
    if ai and eng and not weak:
        return RoleFamily.AI_ML, (ai.group(0), eng.group(0))
    data = _DATA_ENGINEERING.search(title)
    if data:
        return RoleFamily.DATA_ENGINEERING, (data.group(0),)
    sw = _SOFTWARE_PREFIX.search(title)
    # Customer-facing wording demotes an "Application Engineer" prefix match
    # ("Field Application Engineer"), while an explicit "Software Engineer" /
    # "Backend Developer" literal still claims software.
    if sw and not (weak and re.match(r"applications?\s", sw.group(0), re.IGNORECASE)):
        return RoleFamily.SOFTWARE, (sw.group(0),)
    for pattern in _ADJACENT:
        m = pattern.search(title)
        if m:
            return RoleFamily.ADJACENT, (m.group(0),)
    non_sw = _NON_SOFTWARE_ENGINEERING.search(title) or _NON_SOFTWARE_ENGINEERING_DK.search(title)
    if non_sw:
        return RoleFamily.UNKNOWN, (non_sw.group(0),)
    selfq = _SOFTWARE_SELF_QUALIFIED.search(title)
    if selfq and not weak:
        return RoleFamily.SOFTWARE, (selfq.group(0),)
    bare = _SOFTWARE_BARE.search(title)
    if bare and not weak:
        ctx = _SOFTWARE_CONTEXT.search(title)
        if ctx:
            return RoleFamily.SOFTWARE, (bare.group(0), ctx.group(0))
        adj = _ADJACENT_CONTEXT.search(title)
        if adj:
            return RoleFamily.ADJACENT, (bare.group(0), adj.group(0))
    refused = weak or bare
    if refused is not None:
        # A bare role word (or customer-facing wording) without supported
        # technical context abstains; the matched term is still recorded so
        # the explanation shows WHICH word was insufficient.
        grad = _GRADUATE.search(title)
        if grad:
            return RoleFamily.ADJACENT, (grad.group(0),)
        return RoleFamily.UNKNOWN, (refused.group(0),)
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


# Where an employment signal came from: an explicit provider claim on the
# structured `employment_type` field, or a title-only wording signal.
EmploymentBasis = Literal["claim", "title", "unknown"]


def classify_employment(
    employment_type: str | None, title: str, provenance: dict[str, object] | None
) -> tuple[EmploymentSignal, tuple[str, ...], EmploymentBasis]:
    """Classify employment compatibility from explicit structured evidence
    first, title wording second (labelled). Absent/conflicting/uninterpretable
    evidence is UNKNOWN — unknowns stay browsable, never excluded. The third
    return value is the structured evidence basis ("claim" | "title" |
    "unknown"), so callers never parse the human-readable evidence strings."""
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
            return (
                EmploymentSignal.UNKNOWN,
                (
                    f'employment_type "{value}" mixes full-time and other wording (conflict, '
                    f"provider claim, {_provenance_label(provenance, 'employment_type')})",
                ),
                "claim",
            )
        if full:
            signal = EmploymentSignal.FULL_TIME
        elif other:
            signal = EmploymentSignal.OTHER_KNOWN
        else:
            # Explicit but uninterpretable value: abstain, but say the
            # evidence exists so it is not mistaken for "missing".
            note = (
                f'employment_type "{value}" present but not recognized as full-time or a '
                "known other type (provider claim, "
                f"{_provenance_label(provenance, 'employment_type')})"
            )
            return EmploymentSignal.UNKNOWN, (note,), "claim"
        if title_signal is not None and title_signal != signal:
            return (
                EmploymentSignal.UNKNOWN,
                (
                    f'conflicting employment evidence: employment_type "{value}" (provider claim, '
                    f'{_provenance_label(provenance, "employment_type")}) vs title "{title_match}" '
                    "(title signal)",
                ),
                "claim",
            )
        return (
            signal,
            (
                f'employment_type "{value}" (provider claim, '
                f"{_provenance_label(provenance, 'employment_type')})",
            ),
            "claim",
        )
    if title_signal is not None:
        return title_signal, (f'title "{title_match}" (title signal — field title)',), "title"
    return EmploymentSignal.UNKNOWN, (), "unknown"


def classify_geography(
    work_mode: WorkMode,
    denmark_eligibility: DenmarkEligibility,
    workplace: WorkplaceAssessment,
    provenance: dict[str, object] | None,
) -> tuple[GeographySignal, tuple[str, ...]]:
    """Geographic suitability from the SHARED workplace assessment (see
    roleradar.catalog.workplace — the same verdict the local feed and the
    discovery summary use). Work mode, workplace geography and remote
    eligibility stay independent facts; an in-area workplace with unknown
    mode is labelled, and remote eligibility unknown stays separately
    inspectable (never treated as ineligible)."""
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
        if workplace.verdict == "in_area":
            return GeographySignal.LOCAL_AREA, (
                f"work_mode {work_mode.value} + {workplace.evidence} ({mode_src})",
            )
        if workplace.verdict == "outside_area":
            return GeographySignal.LOCAL_OUTSIDE, (
                f"work_mode {work_mode.value} + {workplace.evidence} ({mode_src})",
            )
        return GeographySignal.LOCAL_UNRESOLVED, (
            f"work_mode {work_mode.value} but {workplace.evidence} ({mode_src})",
        )
    # Unknown work mode: a verified in-area workplace stays useful with an
    # explicit unknown-mode label; a definite outside-area workplace keeps
    # that verdict with the mode still explicitly unknown (M05A); without
    # supported workplace evidence the workplace is unresolved.
    if workplace.verdict == "in_area":
        return GeographySignal.LOCAL_AREA_MODE_UNKNOWN, (
            f"work_mode unknown + {workplace.evidence} ({mode_src})",
        )
    if workplace.verdict == "outside_area":
        return GeographySignal.LOCAL_OUTSIDE_MODE_UNKNOWN, (
            f"work_mode unknown + {workplace.evidence} ({mode_src})",
        )
    return GeographySignal.LOCAL_UNRESOLVED, (
        f"work_mode unknown and {workplace.evidence} ({mode_src})",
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


def _occupation_tier(family: RoleFamily, preferred: tuple[str, ...]) -> int:
    """The shared occupational relevance TIER (M06A.1): every preferred core
    role family shares tier 0, so substantial differences in suitability
    (seniority, employment, geography, technical evidence) are no longer
    overridden solely by role-family ordering. Unlisted families keep the
    existing fallback order after the preferred tier: the remaining core
    engineering families in canonical order, then adjacent, then unknown
    (abstention), then demonstrably non-engineering — everything stays
    browsable, nothing is excluded."""
    core = [RoleFamily.SOFTWARE.value, RoleFamily.AI_ML.value, RoleFamily.DATA_ENGINEERING.value]
    tail = [RoleFamily.ADJACENT.value, RoleFamily.UNKNOWN.value, RoleFamily.NOT_ENGINEERING.value]
    if family.value in preferred:
        return 0
    order = [f for f in core + tail if f not in preferred]
    if family.value in order:
        return 1 + order.index(family.value)
    return 1 + len(order)


def _family_tiebreak(family: RoleFamily, preferred: tuple[str, ...]) -> int:
    """The finer role preference kept as a SECONDARY distinction: the
    preferred-list position, applied only as the final substantive tie-break
    (after every other dimension), never as the primary occupation order."""
    if family.value in preferred:
        return preferred.index(family.value)
    return len(preferred)


def _role_match(family: RoleFamily, preferred: tuple[str, ...]) -> str:
    """The occupational relevance label, separate from suitability evidence."""
    if family.value in preferred:
        return "preferred_family"
    if family in (RoleFamily.SOFTWARE, RoleFamily.AI_ML, RoleFamily.DATA_ENGINEERING):
        return "core_family"
    return family.value  # "adjacent" | "not_engineering" | "unknown"


def assess_vacancy(
    item: RankingInput,
    profile: PreferenceProfile,
    area_municipalities: Sequence[str],
    *,
    location_workplace_sources: frozenset[str] | set[str] = frozenset(),
    geography_workplace_sources: frozenset[str] | set[str] = frozenset(),
) -> RelevanceAssessment:
    """Classify one vacancy into independent dimensions and build the
    transparent lexicographic sort key.

    Key order (M06A.1): occupation TIER (all preferred families share tier
    0), seniority, employment, geography, technical, then the preferred-list
    family position as the final substantive tie-break, then -identity
    (deterministic tie-break matching the default newest-first order; live
    result sets pass identity=-ordinal to keep the returned order). No
    weighted numerical score is produced or exposed.
    """
    provenance = item.field_provenance
    title_src = _provenance_label(provenance, "title")
    family, occ_terms = classify_occupation(item.title)
    seniority, sen_terms = classify_seniority(item.title)
    employment, emp_evidence, emp_basis = classify_employment(
        item.employment_type, item.title, provenance
    )
    workplace = assess_workplace(
        item.location_text,
        item.geography_text,
        area_municipalities,
        provenance=provenance,
        location_workplace_sources=location_workplace_sources,
        geography_workplace_sources=geography_workplace_sources,
    )
    geography, geo_evidence = classify_geography(
        item.work_mode, item.denmark_eligibility, workplace, provenance
    )
    tech = classify_technical(item.title, profile.technical_terms)
    tech_configured = bool(profile.technical_terms)

    occ_tier = _occupation_tier(family, profile.role_families_preferred)
    family_tie = _family_tiebreak(family, profile.role_families_preferred)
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

    identity = item.identity if item.identity is not None else item.vacancy_id
    sort_key = (occ_tier, sen_rank, emp_rank, geo_rank, tech_rank, family_tie, -identity)

    occ_evidence: tuple[str, ...] = ()
    if occ_terms:
        occ_evidence = (f'title "{" / ".join(occ_terms)}" (field title, {title_src})',)
    else:
        occ_evidence = ("no supported occupation signal in title — abstained",)
    sen_evidence = (
        (
            f'title "{" / ".join(sen_terms)}" (title signal, {title_src}; the vacancy\'s '
            "experience requirements and the candidate's experience fit remain unassessed)",
        )
        if sen_terms
        else (
            "no seniority marker in title — unknown, not junior evidence; experience "
            "requirements and experience fit remain unassessed",
        )
    )

    dimensions = (
        Dimension("occupation", family.value, occ_tier, occ_evidence, family == RoleFamily.UNKNOWN),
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
    # from the dimension ranks, never a probability or score). It describes
    # the AVAILABLE signals and their gaps. M05A (rules m06a.7): a clearly
    # outside-area onsite/hybrid workplace and an unresolved workplace or
    # unresolved remote eligibility stay UNCERTAIN evidence (browsable, never
    # plausible/strong); a confirmed Denmark-ineligible remote role stays "low".
    # "strong" is CONFIRMED suitability and additionally requires explicit
    # (non-unknown) seniority and employment evidence in an acceptable tier, a
    # PREFERRED geography (in-area workplace or confirmed Denmark-eligible
    # remote) AND a KNOWN work mode — an unknown work mode can never establish
    # confirmed suitability, even when the profile prefers its geographic
    # signal. Acceptance is tier MEMBERSHIP, not a rank threshold: a value is
    # acceptable iff it is in the profile's preferred or accepted list, so an
    # explicitly discouraged value can never satisfy these checks regardless
    # of how many values share a tier.
    sen_ok = (
        seniority.value in profile.seniority_preferred
        or seniority.value in profile.seniority_accepted
    )
    sen_confirmed = sen_ok and seniority != SenioritySignal.UNKNOWN
    emp_ok = (
        employment.value in profile.employment_preferred
        or employment.value in profile.employment_accepted
    )
    emp_confirmed = emp_ok and employment != EmploymentSignal.UNKNOWN
    geo_preferred = geography.value in profile.geography_preferred
    occ_preferred = family.value in profile.role_families_preferred
    mode_unknown = item.work_mode == WorkMode.UNKNOWN
    if family == RoleFamily.NOT_ENGINEERING or geography == GeographySignal.REMOTE_INELIGIBLE:
        suitability = "low"
    elif geography in (
        GeographySignal.LOCAL_OUTSIDE,
        GeographySignal.LOCAL_OUTSIDE_MODE_UNKNOWN,
        GeographySignal.LOCAL_UNRESOLVED,
        GeographySignal.REMOTE_UNRESOLVED,
    ):
        # Definite outside-area workplace or unresolved workplace/eligibility:
        # uncertain evidence — stays browsable, never plausible or strong.
        suitability = "uncertain"
    elif occ_preferred and sen_confirmed and emp_confirmed and geo_preferred and not mode_unknown:
        suitability = "strong"
    elif (occ_preferred or family == RoleFamily.ADJACENT) and sen_ok and emp_ok:
        suitability = "plausible"
    else:
        suitability = "uncertain"

    # M05A: the explanation unknowns are one consistent list — the unknown
    # dimensions plus `work_mode` whenever the mode itself is unknown (also
    # with a supported in-area or out-of-area workplace). The displayed
    # uncertainty is recomputed from this list; no sort dimension is added.
    unknowns = tuple(d.name for d in dimensions if d.unknown)
    if mode_unknown and "work_mode" not in unknowns:
        unknowns = (*unknowns, "work_mode")
    n_unknown = len(unknowns)
    uncertainty = "low" if n_unknown <= 1 else ("medium" if n_unknown <= 3 else "high")

    # M05A: explicit provider claims (structured `employment_type`) are
    # explained separately from title-derived signals, using the structured
    # evidence basis (not by parsing the evidence strings).
    if employment == EmploymentSignal.FULL_TIME:
        if emp_basis == "claim":
            reasons_emp = "full-time (explicit employment_type provider claim)"
        elif emp_basis == "title":
            reasons_emp = "full-time (title wording only, no provider claim)"
        else:
            reasons_emp = "full-time"
    elif employment == EmploymentSignal.OTHER_KNOWN:
        if emp_basis == "claim":
            reasons_emp = (
                "employment type other than full-time (explicit employment_type provider claim)"
            )
        elif emp_basis == "title":
            reasons_emp = "employment type other than full-time (title wording only)"
        else:
            reasons_emp = "employment type other than full-time"
    else:
        reasons_emp = "employment type unknown"

    reasons: list[str] = []
    if occ_terms:
        reasons.append(f'role {family.value} (title "{" / ".join(occ_terms)}")')
    else:
        reasons.append("role unknown (no supported title signal)")
    if sen_terms:
        reasons.append(f'seniority {seniority.value} (title signal "{" / ".join(sen_terms)}")')
    else:
        reasons.append("seniority unknown")
    reasons.append(reasons_emp)
    reasons.append(
        f"geography {geography.value}" + (" (work mode unknown)" if mode_unknown else "")
    )
    if tech:
        reasons.append(f"tech {', '.join(tech)} (title)")

    return RelevanceAssessment(
        rules_version=RULES_VERSION,
        profile_version=profile.version,
        profile_source=profile.source,
        dimensions=dimensions,
        sort_key=sort_key,
        role_match=_role_match(family, profile.role_families_preferred),
        suitability=suitability,
        uncertainty=uncertainty,
        reasons=tuple(reasons),
        unknowns=unknowns,
    )
