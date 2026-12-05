"""M06A.1 ranking refinement: shared occupational relevance tier, role-match
label, evidence labelling and the reviewed title-rule patches.

Covers the "Rank and labels" regression row of the M06A.1 brief: cross-family
senior-versus-early ordering with equal other facts, the preferred-family
tier vs the finer preferred-list tie-break, unknown versus explicit mismatch,
EN/DA ambiguous titles with positive controls, missing/conflicting evidence,
neutral and existing v1 profiles, literal terms, deterministic ties and the
unchanged newest-first behavior. All data is synthetic.
"""

from __future__ import annotations

from datetime import UTC, datetime

from roleradar.catalog.ranking import (
    PROFILE_VERSION,
    RULES_VERSION,
    PreferenceProfile,
    RankingInput,
    RoleFamily,
    assess_vacancy,
    classify_occupation,
    neutral_profile,
)
from roleradar.domain import DenmarkEligibility, WorkMode

NOW = datetime(2026, 12, 5, 12, 0, 0, tzinfo=UTC)
AREA = ["Copenhagen", "København", "Lyngby"]

# A synthetic private profile mirroring the documented v1 format (NOT the
# owner's real profile — fixtures never contain personal data).
OWNER_LIKE_PROFILE = PreferenceProfile(
    role_families_preferred=("software", "ai_ml", "data_engineering"),
    seniority_preferred=("early",),
    seniority_accepted=("unknown",),
    seniority_discouraged=("senior",),
    employment_preferred=("full_time",),
    employment_accepted=("unknown",),
    employment_discouraged=("other_known",),
    geography_preferred=("local_area", "remote_eligible"),
    geography_accepted=("local_area_mode_unknown", "remote_unresolved", "local_unresolved"),
    geography_discouraged=("local_outside", "remote_ineligible"),
    technical_terms=("python", "kotlin", "docker"),
    source="file",
)


def item(
    vacancy_id: int,
    title: str,
    employment_type: str | None = None,
    work_mode: WorkMode = WorkMode.HYBRID,
    location_text: str | None = "Copenhagen",
    geography_text: str | None = None,
    eligibility: DenmarkEligibility = DenmarkEligibility.UNKNOWN,
    provenance: dict[str, object] | None = None,
) -> RankingInput:
    return RankingInput(
        vacancy_id=vacancy_id,
        title=title,
        employment_type=employment_type,
        work_mode=work_mode,
        location_text=location_text,
        geography_text=geography_text,
        denmark_eligibility=eligibility,
        field_provenance=provenance
        or {
            "title": {"source_key": "freehire", "external_id": "fh-1"},
            "work_mode": {"source_key": "freehire", "external_id": "fh-1"},
        },
    )


# ---------------------------------------------------------------------------
# Shared occupational relevance tier (M06A.1 slice 1)
# ---------------------------------------------------------------------------


def test_preferred_families_share_one_occupational_tier() -> None:
    profile = OWNER_LIKE_PROFILE
    sw = assess_vacancy(item(1, "Backend Developer", "Full-time"), profile, AREA)
    ai = assess_vacancy(item(2, "Machine Learning Engineer", "Full-time"), profile, AREA)
    de = assess_vacancy(item(3, "Data Engineer", "Full-time"), profile, AREA)
    # All preferred core families sit in the SAME tier 0 — family order no
    # longer overrides suitability dimensions.
    assert sw.sort_key[0] == ai.sort_key[0] == de.sort_key[0] == 0


def test_cross_family_early_beats_senior_with_equal_other_facts() -> None:
    # The brief's example: with the same workplace and employment evidence,
    # "Senior Software Engineer" must no longer precede "Junior AI Engineer"
    # merely because software is listed before ai_ml.
    profile = OWNER_LIKE_PROFILE
    senior_sw = assess_vacancy(item(1, "Senior Software Engineer", "Full-time"), profile, AREA)
    junior_ai = assess_vacancy(item(2, "Junior AI Engineer", "Full-time"), profile, AREA)
    assert senior_sw.sort_key[0] == junior_ai.sort_key[0] == 0  # shared tier
    # Seniority decides inside the tier: early (preferred) ranks above senior.
    assert junior_ai.sort_key < senior_sw.sort_key
    # Sanity: reversed seniority preference reverses the order.
    reversed_profile = PreferenceProfile(
        role_families_preferred=profile.role_families_preferred,
        seniority_preferred=("senior",),
        seniority_accepted=("unknown",),
        seniority_discouraged=("early",),
        employment_preferred=("full_time",),
        employment_accepted=("unknown",),
        employment_discouraged=("other_known",),
        geography_preferred=("local_area", "remote_eligible"),
        geography_accepted=("local_area_mode_unknown", "remote_unresolved", "local_unresolved"),
        geography_discouraged=("local_outside", "remote_ineligible"),
        technical_terms=profile.technical_terms,
        source="file",
    )
    s2 = assess_vacancy(item(1, "Senior Software Engineer", "Full-time"), reversed_profile, AREA)
    j2 = assess_vacancy(item(2, "Junior AI Engineer", "Full-time"), reversed_profile, AREA)
    assert s2.sort_key < j2.sort_key


def test_finer_role_preference_survives_as_final_substantive_tiebreak() -> None:
    # With ALL other dimensions equal, the preferred-list position decides
    # (secondary distinction), before the deterministic identity tie-break.
    profile = OWNER_LIKE_PROFILE
    sw = assess_vacancy(item(1, "Backend Developer", "Full-time"), profile, AREA)
    ai = assess_vacancy(item(2, "Machine Learning Engineer", "Full-time"), profile, AREA)
    assert sw.sort_key[:-1] < ai.sort_key[:-1]  # family tie-break at index 5
    assert sw.sort_key[5] == 0 and ai.sort_key[5] == 1
    # Omitting the tie-break (position 5 zeroed) would tie them; the identity
    # tie-break then orders by id descending — both are deterministic, and the
    # kept tie-break preserves the finer preference.
    sw_key = sw.sort_key
    ai_key = ai.sort_key
    assert (sw_key[0], sw_key[1], sw_key[2], sw_key[3], sw_key[4]) == (
        ai_key[0],
        ai_key[1],
        ai_key[2],
        ai_key[3],
        ai_key[4],
    )


def test_unlisted_families_keep_fallback_order_after_preferred_tier() -> None:
    profile = OWNER_LIKE_PROFILE
    adjacent = assess_vacancy(item(1, "Platform Engineer", "Full-time"), profile, AREA)
    unknown = assess_vacancy(item(2, "Mystery Role", "Full-time"), profile, AREA)
    sales = assess_vacancy(item(3, "AI Sales Manager", "Full-time"), profile, AREA)
    assert adjacent.sort_key[0] == 1
    assert unknown.sort_key[0] == 2
    assert sales.sort_key[0] == 3
    # Neutral profile: no preferred families, canonical fallback order.
    neutral = neutral_profile()
    sw = assess_vacancy(item(4, "Backend Developer", "Full-time"), neutral, AREA)
    sales_n = assess_vacancy(item(5, "AI Sales Manager", "Full-time"), neutral, AREA)
    assert sw.sort_key[0] < sales_n.sort_key[0]
    # Neutral profile: no preferred tier, so the canonical fallback starts
    # at tier 1 (core families first).
    assert sw.sort_key[0] == 1


def test_deterministic_ties_and_neutral_profile_inertness() -> None:
    profile = OWNER_LIKE_PROFILE
    a = assess_vacancy(item(10, "Backend Developer", "Full-time"), profile, AREA)
    b = assess_vacancy(item(20, "Backend Developer", "Full-time"), profile, AREA)
    assert a.sort_key[:-1] == b.sort_key[:-1]
    assert b.sort_key < a.sort_key  # -vacancy_id: higher id first
    neutral = neutral_profile()
    keys = {
        assess_vacancy(item(i, "Backend Developer", t), neutral, AREA).sort_key[:-1]
        for i, t in ((1, "Full-time"), (2, "Part-time"), (3, None))
    }
    assert len(keys) == 1  # neutral profile leaves dimensions fully inert


# ---------------------------------------------------------------------------
# Labels: role-match vs suitability, unknowns, evidence wording
# ---------------------------------------------------------------------------


def test_role_match_label_is_separate_from_suitability() -> None:
    profile = OWNER_LIKE_PROFILE
    a = assess_vacancy(item(1, "Junior Backend Developer", "Full-time"), profile, AREA)
    assert a.role_match == "preferred_family"
    assert a.suitability == "strong"  # confirmed: explicit seniority + employment + area
    b = assess_vacancy(item(2, "Backend Developer", "Full-time"), profile, AREA)
    assert b.role_match == "preferred_family"
    # Unknown seniority is browsable but never CONFIRMED suitability.
    assert b.suitability == "plausible"
    assert "seniority" in b.unknowns
    c = assess_vacancy(item(3, "Platform Engineer", None), profile, AREA)
    assert c.role_match == "adjacent"
    d = assess_vacancy(item(4, "AI Sales Manager", "Full-time"), profile, AREA)
    assert d.role_match == "not_engineering" and d.suitability == "low"
    e = assess_vacancy(item(5, "Mystery Role", None), profile, AREA)
    assert e.role_match == "unknown"


def test_unknown_employment_or_seniority_neither_incompatible_nor_confirmed() -> None:
    profile = OWNER_LIKE_PROFILE
    # Unknown employment: stays browsable, not strong, not excluded (no rank
    # beyond the accepted tier).
    no_emp = assess_vacancy(item(1, "Junior Backend Developer", None), profile, AREA)
    assert no_emp.dimensions[2].value == "unknown"
    assert no_emp.suitability == "plausible"  # not "strong", not "low"/excluded
    # Explicit mismatch (discouraged other_known with preferred full_time).
    part = assess_vacancy(item(2, "Junior Backend Developer", "Part-time"), profile, AREA)
    assert part.dimensions[2].value == "other_known"
    assert part.suitability != "strong"
    # Conflicting evidence is unknown, not a confirmed mismatch.
    conflict = assess_vacancy(
        item(3, "Junior Backend Developer", "Full-time, Part-time"), profile, AREA
    )
    assert conflict.dimensions[2].value == "unknown"
    assert conflict.dimensions[2].unknown
    assert conflict.suitability != "strong"


def test_evidence_labels_title_signal_vs_provider_claim() -> None:
    profile = OWNER_LIKE_PROFILE
    prov = {
        "title": {"source_key": "lever-veo", "field": "text"},
        "employment_type": {"source_key": "lever-veo", "field": "categories.commitment"},
    }
    structured = assess_vacancy(
        item(1, "Backend Developer", "Full Time", provenance=prov), profile, AREA
    )
    emp = next(d for d in structured.dimensions if d.name == "employment")
    assert emp.value == "full_time"
    assert any("provider claim" in e and "categories.commitment" in e for e in emp.evidence)
    title_only = assess_vacancy(item(2, "Full-time Backend Developer", None), profile, AREA)
    emp2 = next(d for d in title_only.dimensions if d.name == "employment")
    assert emp2.value == "full_time"
    assert any("title signal" in e for e in emp2.evidence)
    # Seniority wording is labelled a title signal and the experience fit is
    # explicitly unassessed (a junior marker is not a suitability verdict).
    junior = assess_vacancy(item(3, "Junior Backend Developer", "Full-time"), profile, AREA)
    sen = next(d for d in junior.dimensions if d.name == "seniority")
    assert sen.value == "early"
    assert any("title signal" in e and "unassessed" in e for e in sen.evidence)


# ---------------------------------------------------------------------------
# Title rules: reviewed patches with positive controls (EN + DA)
# ---------------------------------------------------------------------------


def test_reviewed_title_rules_abstain_or_qualify_with_controls() -> None:
    cases = [
        # Unsupported bare engineering / analyst wording abstains.
        ("Mechanical Design Engineer", RoleFamily.UNKNOWN),
        ("Kvalitetsingeniør", RoleFamily.UNKNOWN),
        ("Maskiningeniør", RoleFamily.UNKNOWN),
        ("Financial Analyst", RoleFamily.UNKNOWN),
        # "Business Analyst" hits the explicit business-operations negative
        # case (not_engineering), which is the stronger documented signal.
        ("Business Analyst", RoleFamily.NOT_ENGINEERING),
        ("Analytiker", RoleFamily.UNKNOWN),
        # Narrowly qualified terms are retained.
        ("Data Analyst", RoleFamily.ADJACENT),
        ("Dataanalytiker", RoleFamily.ADJACENT),
        # Positive controls: genuine software / AI-ML / data engineering,
        # technical adjacent roles and Danish compounds.
        ("Backend Developer", RoleFamily.SOFTWARE),
        ("Softwareudvikler", RoleFamily.SOFTWARE),
        ("AI Engineer", RoleFamily.AI_ML),
        ("Maskinlæringsingeniør", RoleFamily.AI_ML),
        ("Data Engineer", RoleFamily.DATA_ENGINEERING),
        ("Dataingeniør", RoleFamily.DATA_ENGINEERING),
        ("Platform Engineer", RoleFamily.ADJACENT),
        ("DevOps Engineer", RoleFamily.ADJACENT),
        ("DevOpsUdvikler", RoleFamily.ADJACENT),
        ("Full-stack Developer", RoleFamily.ADJACENT),
        # Qualified non-software engineering still abstains.
        ("Hardware Engineer", RoleFamily.UNKNOWN),
        ("Network Security Engineer", RoleFamily.UNKNOWN),
        # Negative cases still win.
        ("Software Sales Consultant", RoleFamily.NOT_ENGINEERING),
        ("Data Entry Clerk", RoleFamily.NOT_ENGINEERING),
    ]
    for title, family in cases:
        got, terms = classify_occupation(title)
        assert got == family, f"{title!r}: {got} (terms={terms})"
        if family not in (RoleFamily.UNKNOWN,):
            assert terms, f"{title!r}: a classified label must carry its literal term"


def test_literal_technical_terms_and_abstentions_preserved() -> None:
    profile = OWNER_LIKE_PROFILE
    a = assess_vacancy(item(1, "Python Backend Developer", "Full-time"), profile, AREA)
    b = assess_vacancy(item(2, "Backend Developer", "Full-time"), profile, AREA)
    assert a.sort_key[4] < b.sort_key[4]  # literal python term ranks above no match
    # Abstention preserved: no signal -> unknown, terms carry no evidence.
    got, terms = classify_occupation("Mystery Role")
    assert got == RoleFamily.UNKNOWN and terms == ()


def test_rules_and_profile_versions() -> None:
    assert RULES_VERSION == "m06a.6-2026-12-05"
    assert PROFILE_VERSION == 1
    a = assess_vacancy(item(1, "Backend Developer", "Full-time"), OWNER_LIKE_PROFILE, AREA)
    assert a.rules_version == RULES_VERSION and a.profile_version == 1
    n = assess_vacancy(item(1, "Backend Developer", "Full-time"), neutral_profile(), AREA)
    assert n.profile_source == "default"
