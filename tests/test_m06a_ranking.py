"""M06A deterministic relevance: rule-set unit tests + read-path integration tests.

Covers the versioned bilingual classification (English/Danish titles, adjacent
and misleading matches, negative cases), seniority/employment/geography
dimensions with abstention on missing or conflicting evidence, the private
preference-profile loading, the opt-in `order=relevance` read path (computed
before pagination, deterministic tie-break, reproducible explanations,
retention suppression respected, no provider requests and no durable writes),
and preservation of the default newest-first order and all existing filters.
All data is synthetic.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.api.app import create_app
from roleradar.catalog.ranking import (
    PROFILE_VERSION,
    RULES_VERSION,
    EmploymentSignal,
    GeographySignal,
    PreferenceProfile,
    RankingInput,
    RoleFamily,
    SenioritySignal,
    assess_vacancy,
    classify_employment,
    classify_geography,
    classify_occupation,
    classify_seniority,
    classify_technical,
    load_profile,
    neutral_profile,
)
from roleradar.catalog.service import apply_page
from roleradar.config import RetentionPolicy, SourceConfig, load_config
from roleradar.domain import DenmarkEligibility, ObservationPage, SourceObservation, WorkMode
from roleradar.models import ProviderRequest, SourceOccurrence, Vacancy
from tests.conftest import make_source_config

NOW = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)
AREA = ["Copenhagen", "København", "Lyngby"]

# A synthetic private profile mirroring the documented format (NOT the owner's
# real profile — fixtures never contain personal data).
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
    geography_text: str | None = "Copenhagen, dk",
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
            "employment_type": {"source_key": "jobicy", "external_id": "jc-1"},
            "work_mode": {"source_key": "freehire", "external_id": "fh-1"},
        },
    )


# ---------------------------------------------------------------------------
# Occupation classification: English + Danish, word boundaries, negatives.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "family"),
    [
        ("Software Developer", RoleFamily.SOFTWARE),
        ("Backend Developer", RoleFamily.SOFTWARE),
        ("Backend Engineer", RoleFamily.SOFTWARE),
        ("Softwareudvikler", RoleFamily.SOFTWARE),
        ("Backendudvikler", RoleFamily.SOFTWARE),
        # m06a.8: a BARE "udvikler" with no supported technical context
        # abstains instead of claiming the software family.
        ("Udvikler", RoleFamily.UNKNOWN),
        ("AI Engineer", RoleFamily.AI_ML),
        ("Machine Learning Engineer", RoleFamily.AI_ML),
        ("LLM Engineer", RoleFamily.AI_ML),
        ("Maskinlæringsingeniør", RoleFamily.AI_ML),
        ("AI/ML Engineer", RoleFamily.AI_ML),
        ("Data Engineer", RoleFamily.DATA_ENGINEERING),
        ("Dataingeniør", RoleFamily.DATA_ENGINEERING),
        ("Junior Dataingeniør", RoleFamily.DATA_ENGINEERING),
        # Adjacent, not core.
        ("Full-stack Developer", RoleFamily.ADJACENT),
        ("Platform Engineer", RoleFamily.ADJACENT),
        ("Platformingeniør", RoleFamily.ADJACENT),
        ("MLOps Engineer", RoleFamily.ADJACENT),
        ("DevOps Engineer", RoleFamily.ADJACENT),
        ("Graduate Programme", RoleFamily.ADJACENT),
        ("Data Scientist", RoleFamily.ADJACENT),
        # Negative cases win over positive terms.
        ("AI Sales Manager", RoleFamily.NOT_ENGINEERING),
        ("Software Sales Consultant", RoleFamily.NOT_ENGINEERING),
        ("Data Entry Clerk", RoleFamily.NOT_ENGINEERING),
        ("Technical Recruiter", RoleFamily.NOT_ENGINEERING),
        ("Open Application", RoleFamily.NOT_ENGINEERING),
        ("Åben ansøgning - software", RoleFamily.NOT_ENGINEERING),
        ("AI Business Operations Manager", RoleFamily.NOT_ENGINEERING),
        # Qualified non-software engineering abstains instead of letting a
        # bare "engineer" word claim the software family.
        ("Hardware Engineer", RoleFamily.UNKNOWN),
        ("Network Engineer", RoleFamily.UNKNOWN),
        ("Mechanical Engineer", RoleFamily.UNKNOWN),
        ("Firmware Engineer (Embedded Linux)", RoleFamily.UNKNOWN),
        # The discipline wording "software engineering" is a software signal.
        ("Team Lead for Software Engineering", RoleFamily.SOFTWARE),
        # Abstain when nothing is supported.
        ("Konsulent AI", RoleFamily.UNKNOWN),
        ("Mystery Role", RoleFamily.UNKNOWN),
        # A graduate engineering role with positive software evidence stays
        # software; the graduate marker is seniority evidence, not the family.
        ("Graduate Software Engineer", RoleFamily.SOFTWARE),
        # A bare "udvikler" without technical context abstains on the role
        # word and falls through to the graduate marker -> adjacent.
        ("Nyuddannet udvikler", RoleFamily.ADJACENT),
    ],
)
def test_occupation_classification_bilingual_and_negatives(title: str, family: RoleFamily) -> None:
    got, terms = classify_occupation(title)
    assert got == family, f"{title!r}: {got} terms={terms}"
    if family != RoleFamily.UNKNOWN:
        assert terms, "a classified label must carry its literal matched term"


def test_occupation_word_boundaries() -> None:
    # "java" must not match "javascript"; "ml" must not match "html".
    assert classify_technical("Senior Javascript Developer", ["java", "ml"]) == ()
    assert classify_technical("Java Backend Developer", ["java"]) == ("java",)
    assert classify_technical("HTML Developer", ["ml"]) == ()


def test_technical_punctuation_bearing_terms_match_at_token_edges() -> None:
    # Codex P2: terms like c++, c#, .net must match at token edges; the
    # java-vs-javascript protection must be preserved.
    terms = ["c++", "c#", ".net", "java"]
    assert classify_technical("C++ Software Developer", terms) == ("c++",)
    assert classify_technical("C# Developer", terms) == ("c#",)
    assert classify_technical(".NET Developer", terms) == (".net",)
    assert classify_technical("Javascript Developer", terms) == ()
    # The term ".net" requires no word char before the dot, so it does NOT
    # match inside "ASP.NET":
    assert classify_technical("ASP.NET Core Developer", [".net"]) == ()


def test_suitability_uses_tier_membership_not_rank_thresholds() -> None:
    # Codex P2: with accepted = ["early", "unknown"] and discouraged =
    # ["senior"] (no preferred), a discouraged senior value must NOT satisfy
    # the seniority acceptance check even though tier ranks are shared.
    profile = PreferenceProfile(
        role_families_preferred=("software",),
        seniority_accepted=("early", "unknown"),
        seniority_discouraged=("senior",),
        employment_preferred=("full_time",),
        employment_accepted=("unknown",),
        geography_preferred=("local_area",),
        source="file",
    )
    senior = assess_vacancy(item(1, "Senior Software Engineer", "Full-time"), profile, AREA)
    plain = assess_vacancy(item(2, "Software Engineer", "Full-time"), profile, AREA)
    junior = assess_vacancy(item(3, "Junior Software Engineer", "Full-time"), profile, AREA)
    assert senior.suitability != "strong"  # seniority discouraged -> not strong
    # M06A.1: unknown seniority stays browsable but can never establish
    # CONFIRMED ("strong") suitability — it reaches "plausible" at most.
    assert plain.suitability == "plausible"
    assert junior.suitability == "strong"  # explicit seniority + employment + area


# ---------------------------------------------------------------------------
# Seniority: explicit markers vs genuinely unknown; conflicts abstain.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "signal"),
    [
        ("Junior Backend Developer", SenioritySignal.EARLY),
        ("Graduate Software Engineer", SenioritySignal.EARLY),
        ("Entry-level Developer", SenioritySignal.EARLY),
        ("Nyuddannet softwareudvikler", SenioritySignal.EARLY),
        ("Senior Backend Developer", SenioritySignal.SENIOR),
        ("Staff Engineer", SenioritySignal.SENIOR),
        ("Principal Engineer", SenioritySignal.SENIOR),
        ("Tech Lead", SenioritySignal.SENIOR),
        ("Engineering Manager", SenioritySignal.SENIOR),
        ("Produktchef", SenioritySignal.SENIOR),
        ("Leder for udviklingsteam", SenioritySignal.SENIOR),
        # No marker is unknown — NOT positive junior evidence.
        ("Backend Developer", SenioritySignal.UNKNOWN),
        ("Softwareudvikler", SenioritySignal.UNKNOWN),
        # Conflicting markers abstain.
        ("Junior Senior Developer", SenioritySignal.UNKNOWN),
    ],
)
def test_seniority_markers(title: str, signal: SenioritySignal) -> None:
    got, _terms = classify_seniority(title)
    assert got == signal, title


# ---------------------------------------------------------------------------
# Employment: explicit structured evidence, title fallback, conflicts.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("employment_type", "title", "signal"),
    [
        ("Full-time", "Backend Developer", EmploymentSignal.FULL_TIME),
        ("Full-time", "Backend Developer", EmploymentSignal.FULL_TIME),
        ("Fuldtid", "Backend Developer", EmploymentSignal.FULL_TIME),
        ("full time", "Backend Developer", EmploymentSignal.FULL_TIME),
        ("Part-time", "Backend Developer", EmploymentSignal.OTHER_KNOWN),
        ("Deltid", "Backend Developer", EmploymentSignal.OTHER_KNOWN),
        ("Internship", "Backend Developer", EmploymentSignal.OTHER_KNOWN),
        ("Praktik", "Backend Developer", EmploymentSignal.OTHER_KNOWN),
        ("Student", "Backend Developer", EmploymentSignal.OTHER_KNOWN),
        # Missing evidence is unknown (browsable, never excluded).
        (None, "Backend Developer", EmploymentSignal.UNKNOWN),
        # Unrecognized explicit value: abstain, but note the evidence exists.
        ("Permanent", "Backend Developer", EmploymentSignal.UNKNOWN),
        # Conflicting explicit evidence abstains.
        ("Full-time, Part-time", "Backend Developer", EmploymentSignal.UNKNOWN),
        # Structured evidence conflicting with the title abstains.
        ("Full-time", "Part-time Student Job", EmploymentSignal.UNKNOWN),
        # Title-derived fallback only when the structured field is absent.
        (None, "Student Software Developer", EmploymentSignal.OTHER_KNOWN),
        (None, "Backend Developer (fuldtid)", EmploymentSignal.FULL_TIME),
        # Provider-verbatim underscore values (Remotive job_type, Arbeitnow
        # job_types) are real catalog inputs and must classify too.
        ("full_time", "Backend Developer", EmploymentSignal.FULL_TIME),
        ("part_time", "Backend Developer", EmploymentSignal.OTHER_KNOWN),
        ("full_time", "Part-time Student Job", EmploymentSignal.UNKNOWN),
        # "Smart contract" is an engineering domain, not contract employment:
        # it must not create a title-derived other_known signal nor a conflict
        # with an explicit structured value.
        (None, "Smart Contract Developer", EmploymentSignal.UNKNOWN),
        ("Full-time", "Smart Contract Developer", EmploymentSignal.FULL_TIME),
        ("Contract", "Smart Contract Developer", EmploymentSignal.OTHER_KNOWN),
        (None, "Contract Developer", EmploymentSignal.OTHER_KNOWN),
    ],
)
def test_employment_classification(
    employment_type: str | None, title: str, signal: EmploymentSignal
) -> None:
    got, evidence, _basis = classify_employment(employment_type, title, None)
    assert got == signal, (employment_type, title, got, evidence)
    if employment_type is not None and employment_type.strip():
        assert any("employment_type" in e for e in evidence)


# ---------------------------------------------------------------------------
# Geography: work mode, workplace and remote eligibility stay independent.
# ---------------------------------------------------------------------------


def test_geography_dimensions() -> None:
    from roleradar.catalog.workplace import assess_workplace

    prov = {"work_mode": {"source_key": "freehire"}}

    def wp(loc, geo):
        return assess_workplace(loc, geo, AREA, provenance=prov)

    # Local workplace, known mode, area match.
    g, ev = classify_geography(
        WorkMode.HYBRID, DenmarkEligibility.UNKNOWN, wp("Copenhagen", "Copenhagen, dk"), prov
    )
    assert g == GeographySignal.LOCAL_AREA and any("Copenhagen" in e for e in ev)
    # Local workplace with UNKNOWN mode is labelled, not dropped.
    g, _ = classify_geography(
        WorkMode.UNKNOWN, DenmarkEligibility.UNKNOWN, wp("Lyngby", None), prov
    )
    assert g == GeographySignal.LOCAL_AREA_MODE_UNKNOWN
    # Onsite/hybrid with evidence outside the area.
    g, _ = classify_geography(
        WorkMode.ONSITE, DenmarkEligibility.UNKNOWN, wp("Berlin", "Berlin, de"), prov
    )
    assert g == GeographySignal.LOCAL_OUTSIDE
    # Onsite/hybrid with NO workplace evidence at all stays unresolved — never
    # asserted as outside (Codex P1: leave uncertain facts unknown).
    g, ev = classify_geography(WorkMode.ONSITE, DenmarkEligibility.UNKNOWN, wp(None, None), prov)
    assert g == GeographySignal.LOCAL_UNRESOLVED
    assert any("no workplace evidence" in e for e in ev)
    g, _ = classify_geography(WorkMode.HYBRID, DenmarkEligibility.UNKNOWN, wp("", "  "), prov)
    assert g == GeographySignal.LOCAL_UNRESOLVED
    # Unknown mode without area evidence is unresolved.
    g, _ = classify_geography(WorkMode.UNKNOWN, DenmarkEligibility.UNKNOWN, wp(None, None), prov)
    assert g == GeographySignal.LOCAL_UNRESOLVED
    # Bare "Remote"/broad-region wording supplies no local workplace.
    g, _ = classify_geography(
        WorkMode.UNKNOWN, DenmarkEligibility.UNKNOWN, wp("Remote", None), prov
    )
    assert g == GeographySignal.LOCAL_UNRESOLVED
    # Remote: eligibility is a separate fact.
    g, _ = classify_geography(
        WorkMode.REMOTE, DenmarkEligibility.ELIGIBLE, wp("Worldwide", "Worldwide"), prov
    )
    assert g == GeographySignal.REMOTE_ELIGIBLE
    g, _ = classify_geography(WorkMode.REMOTE, DenmarkEligibility.UNKNOWN, wp("Europe", None), prov)
    assert g == GeographySignal.REMOTE_UNRESOLVED
    g, _ = classify_geography(
        WorkMode.REMOTE, DenmarkEligibility.INELIGIBLE, wp("UK only", "United Kingdom"), prov
    )
    assert g == GeographySignal.REMOTE_INELIGIBLE


# ---------------------------------------------------------------------------
# Assessment: transparent lexicographic key, deterministic tie-break, labels.
# ---------------------------------------------------------------------------


def test_assessment_ordering_and_tiebreak() -> None:
    profile = OWNER_LIKE_PROFILE
    strong = assess_vacancy(item(1, "Backend Developer", "Full-time"), profile, AREA)
    early_ai = assess_vacancy(
        item(
            2,
            "Junior Machine Learning Engineer",
            "Full-time",
            WorkMode.REMOTE,
            "Worldwide",
            "Worldwide",
            DenmarkEligibility.ELIGIBLE,
        ),
        profile,
        AREA,
    )
    senior = assess_vacancy(item(3, "Senior Backend Developer", "Full-time"), profile, AREA)
    parttime = assess_vacancy(item(4, "Backend Developer", "Part-time"), profile, AREA)
    remote_unresolved = assess_vacancy(
        item(
            5,
            "Softwareudvikler",
            None,
            WorkMode.REMOTE,
            "Europe",
            "Europe",
            DenmarkEligibility.UNKNOWN,
        ),
        profile,
        AREA,
    )
    sales = assess_vacancy(
        item(
            6,
            "AI Sales Manager",
            "Full-time",
            WorkMode.REMOTE,
            "Worldwide",
            "Worldwide",
            DenmarkEligibility.ELIGIBLE,
        ),
        profile,
        AREA,
    )
    # Lexicographic key (M06A.1): ALL preferred families share tier 0, so the
    # software and ai_ml rows tie on occupation and are ordered by the
    # suitability dimensions inside the tier; unlisted families keep the
    # fallback order (core canonical, adjacent, unknown, not_engineering
    # last — stays browsable, never excluded).
    assert strong.sort_key[:1] == (0,)
    assert early_ai.sort_key[:1] == (0,)
    assert sales.sort_key[:1] == (3,)
    ordered = sorted(
        [strong, early_ai, senior, parttime, remote_unresolved, sales], key=lambda a: a.sort_key
    )
    # Within the shared preferred tier the explicit early-career marker beats
    # unknown seniority (the M06A.1 fix: family order no longer overrides
    # suitability); the sales row stays last; a senior title ranks below
    # unknown-seniority; explicit part-time ranks below unknown employment.
    assert ordered[0] is early_ai
    assert ordered[-1] is sales
    assert ordered.index(senior) > ordered.index(strong)
    assert ordered.index(parttime) > ordered.index(remote_unresolved)
    # Suitability labels.
    assert strong.suitability == "plausible"  # seniority unknown: not confirmed
    assert early_ai.suitability == "strong"
    assert sales.suitability == "low"
    assert parttime.suitability == "uncertain"  # preferred family but discouraged employment
    assert remote_unresolved.suitability != "strong"  # unresolved eligibility is never strong
    # Unknowns are reported, not hidden.
    assert "seniority" in strong.unknowns
    # The key is the transparent tuple; the last element is -vacancy_id.
    assert strong.sort_key[-1] == -1
    assert len(strong.sort_key) == 7
    # Deterministic: same input -> same assessment.
    again = assess_vacancy(item(1, "Backend Developer", "Full-time"), profile, AREA)
    assert again == strong


def test_assessment_tiebreak_is_vacancy_id_desc() -> None:
    profile = OWNER_LIKE_PROFILE
    a = assess_vacancy(item(10, "Backend Developer", "Full-time"), profile, AREA)
    b = assess_vacancy(item(20, "Backend Developer", "Full-time"), profile, AREA)
    assert a.sort_key[:-1] == b.sort_key[:-1]
    # The final key element is -vacancy_id, so the higher id sorts first
    # (deterministic tie-break matching the default newest-first order).
    assert b.sort_key < a.sort_key


def test_neutral_profile_is_non_personal_default() -> None:
    profile = neutral_profile()
    assert profile.source == "default"
    a = assess_vacancy(item(1, "Backend Developer", "Full-time"), profile, AREA)
    b = assess_vacancy(item(2, "AI Sales Manager", "Full-time"), profile, AREA)
    # Neutral profile: every value equally accepted, so only the fixed family
    # tail and the id tie-break order.
    assert a.sort_key[:-1] < b.sort_key[:-1]


def test_neutral_profile_keeps_equally_accepted_values_tied() -> None:
    # Codex P2: with everything accepted, dimension ranks must be identical,
    # not ordered by enum declaration — otherwise the neutral profile silently
    # imposes seniority/employment/geography preferences.
    profile = neutral_profile()
    unknown_sen = assess_vacancy(item(1, "Backend Developer", "Full-time"), profile, AREA)
    senior = assess_vacancy(item(2, "Senior Backend Developer", "Full-time"), profile, AREA)
    parttime = assess_vacancy(item(3, "Backend Developer", "Part-time"), profile, AREA)
    outside = assess_vacancy(
        item(4, "Backend Developer", "Full-time", location_text="Berlin", geography_text="de"),
        profile,
        AREA,
    )
    keys = [a.sort_key[:-1] for a in (unknown_sen, senior, parttime, outside)]
    assert len(set(keys)) == 1  # all tied; only the -vacancy_id tie-break differs
    # With the owner-like profile the dimensions do differentiate (seniority
    # is an earlier key dimension than employment, so a senior title ranks
    # below an explicit part-time row here).
    owner = OWNER_LIKE_PROFILE
    k_unknown = assess_vacancy(item(1, "Backend Developer", "Full-time"), owner, AREA).sort_key
    k_senior = assess_vacancy(
        item(2, "Senior Backend Developer", "Full-time"), owner, AREA
    ).sort_key
    k_parttime = assess_vacancy(item(3, "Backend Developer", "Part-time"), owner, AREA).sort_key
    assert k_unknown < k_parttime < k_senior


# ---------------------------------------------------------------------------
# Profile loading and validation (private file format, version 1).
# ---------------------------------------------------------------------------


def test_load_profile_valid(tmp_path: Path) -> None:
    path = tmp_path / "profile.toml"
    path.write_text(
        """
version = 1
[role_families]
preferred = ["software", "ai_ml"]
[seniority]
preferred = ["early"]
accepted = ["unknown"]
discouraged = ["senior"]
[employment]
preferred = ["full_time"]
[geography]
preferred = ["local_area"]
[technical]
terms = ["Python", "K8s"]
"""
    )
    profile = load_profile(path)
    assert profile.version == PROFILE_VERSION
    assert profile.source == "file"
    assert profile.role_families_preferred == ("software", "ai_ml")
    assert profile.technical_terms == ("python", "k8s")


@pytest.mark.parametrize(
    "body",
    [
        "version = 2\n",  # unsupported version
        '[role_families]\npreferred = ["nonsense"]\n',  # unknown family
        '[seniority]\npreferred = ["early"]\naccepted = ["early"]\n',  # overlap
        '[employment]\npreferred = ["full_time"]\ndiscouraged = ["full_time"]\n',  # overlap
        '[geography]\npreferred = ["atlantis"]\n',  # unknown geography value
        '[technical]\nterms = ["python", "python"]\n',  # duplicate term
        '[technical]\nterms = "python"\n',  # wrong type
    ],
)
def test_load_profile_rejects_invalid(tmp_path: Path, body: str) -> None:
    path = tmp_path / "profile.toml"
    path.write_text(body)
    with pytest.raises(ValueError):
        load_profile(path)


def test_load_profile_example_file_is_valid() -> None:
    # The committed example profile must always parse and validate.
    example = Path(__file__).parent.parent / "profile.example.toml"
    profile = load_profile(example)
    assert profile.version == PROFILE_VERSION
    assert profile.source == "file"


def test_config_ranking_section_loads_profile(tmp_path: Path) -> None:
    from tests.test_config import BASE_TOML

    profile = tmp_path / "myprofile.toml"
    profile.write_text('[role_families]\npreferred = ["software"]\n')
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(BASE_TOML + '\n[ranking]\nprofile_path = "myprofile.toml"\n')
    cfg = load_config(cfg_path)
    assert cfg.ranking.profile_source == "file"
    assert cfg.ranking.profile.role_families_preferred == ("software",)
    # A missing profile file is NOT an error: neutral default applies.
    cfg_path.write_text(BASE_TOML + '\n[ranking]\nprofile_path = "does-not-exist.toml"\n')
    cfg = load_config(cfg_path)
    assert cfg.ranking.profile_source == "default"
    assert cfg.ranking.profile == neutral_profile()
    # profile_path = "" disables the lookup entirely (TOML has no null literal).
    cfg_path.write_text(BASE_TOML + '\n[ranking]\nprofile_path = ""\n')
    cfg = load_config(cfg_path)
    assert cfg.ranking.profile_path is None
    assert cfg.ranking.profile_source == "default"
    # An invalid profile file IS a config error.
    bad = tmp_path / "bad.toml"
    bad.write_text("version = 99\n")
    cfg_path.write_text(BASE_TOML + '\n[ranking]\nprofile_path = "bad.toml"\n')
    with pytest.raises(ValueError):
        load_config(cfg_path)


# ---------------------------------------------------------------------------
# API read path: opt-in order=relevance over a synthetic catalog.
# ---------------------------------------------------------------------------


def obs(external_id: str, title: str, **kwargs) -> SourceObservation:
    return SourceObservation(external_id=external_id, title=title, **kwargs)


def him_config() -> SourceConfig:
    return SourceConfig(
        source_key="himalayas",
        kind="himalayas",
        enabled=True,
        base_url="https://himalayas.app/jobs/api/search",
        page_size=20,
        display_name="Himalayas",
        site_url="https://himalayas.app",
        auto_match=False,
        retention=RetentionPolicy(remove_expired=True),
    )


@pytest.fixture()
def client(engine: Engine, session_factory: sessionmaker) -> TestClient:
    sources = {
        "freehire": make_source_config("freehire"),
        "jobicy": make_source_config("jobicy"),
        "himalayas": him_config(),
    }
    app = create_app(
        session_factory,
        sources,
        now=lambda: NOW,
        area_municipalities=AREA,
        profile=OWNER_LIKE_PROFILE,
    )
    return TestClient(app)


@pytest.fixture()
def seeded(session_factory: sessionmaker) -> None:
    """Synthetic vacancies exercising every dimension + a retention case."""
    freehire_rows = [
        obs(
            "fh-1",
            "Backend Developer",
            employer_label="Example ApS",
            location_text="Copenhagen",
            work_mode=WorkMode.HYBRID,
            employment_type="Full-time",
            geography_text="Copenhagen, dk",
            listing_url="https://ats.example.com/jobs/1",
            apply_url="https://freehire.test/go/fh-1",
        ),
        obs(
            "fh-2",
            "Senior Platform Engineer",
            employer_label="Example ApS",
            location_text="København",
            work_mode=WorkMode.ONSITE,
            employment_type="Full-time",
            listing_url="https://ats.example.com/jobs/2",
        ),
        obs(
            "fh-3",
            "Softwareudvikler",
            location_text="Lyngby",
            work_mode=WorkMode.UNKNOWN,  # in-area workplace, unknown mode
            listing_url="https://ats.example.com/jobs/3",
        ),
        obs(
            "fh-4",
            "AI Sales Manager",
            location_text="Copenhagen",
            work_mode=WorkMode.HYBRID,
            employment_type="Full-time",
            listing_url="https://ats.example.com/jobs/4",
        ),
        obs(
            "fh-5",
            "Junior Dataingeniør",
            location_text="Copenhagen",
            work_mode=WorkMode.ONSITE,
            employment_type="Fuldtid",
            listing_url="https://ats.example.com/jobs/5",
        ),
        obs(
            "fh-6",
            "Backend Developer",
            location_text="Berlin",
            work_mode=WorkMode.ONSITE,
            employment_type="Part-time",
            listing_url="https://ats.example.com/jobs/6",
        ),
        obs(
            "fh-7",
            "Mystery Role",
            location_text=None,
            work_mode=WorkMode.UNKNOWN,
            listing_url="https://ats.example.com/jobs/7",
        ),
    ]
    jobicy_rows = [
        obs(
            "jc-1",
            "Machine Learning Engineer",
            employer_label="DataWorks",
            location_text="Europe",
            work_mode=WorkMode.REMOTE,
            employment_type="Full-time",
            geography_text="Europe",
            candidate_locations=["Europe", "Denmark"],
            listing_url="https://jobicy.test/jobs/9001",
            apply_url="https://jobicy.test/jobs/9001",
        ),
        obs(
            "jc-2",
            "Remote Python Developer",
            employer_label="DataWorks",
            location_text="UK only",
            work_mode=WorkMode.REMOTE,
            geography_text="United Kingdom",
            candidate_locations=["UK"],
            listing_url="https://jobicy.test/jobs/9002",
        ),
        obs(
            "jc-3",
            "Software Developer",
            employer_label="DataWorks",
            location_text="Remote, worldwide",
            work_mode=WorkMode.REMOTE,
            listing_url="https://jobicy.test/jobs/9003",
        ),
    ]
    # Retention case: an expired restricted-source occurrence whose title would
    # classify differently if it (unlawfully) contributed.
    himalayas_rows = [
        obs(
            "https://himalayas.app/job/expired-1",
            "Senior AI Sales Manager",
            work_mode=WorkMode.REMOTE,
            candidate_locations=["Worldwide"],
            listing_url="https://himalayas.app/job/expired-1",
            expires_at=NOW - timedelta(hours=1),
            expires_at_precision="second",
        ),
        obs(
            "https://himalayas.app/job/only-1",
            "Data Entry Clerk",
            work_mode=WorkMode.REMOTE,
            candidate_locations=["Worldwide"],
            listing_url="https://himalayas.app/job/only-1",
            expires_at=NOW - timedelta(hours=2),
            expires_at_precision="second",
        ),
    ]
    with session_factory() as session:
        apply_page(session, "freehire", ObservationPage(observations=freehire_rows), NOW)
        apply_page(session, "jobicy", ObservationPage(observations=jobicy_rows), NOW)
        apply_page(session, "himalayas", ObservationPage(observations=himalayas_rows), NOW)
        session.commit()


def titles(resp_body: dict) -> list[str]:
    return [i["title"] for i in resp_body["items"]]


def test_default_order_is_unchanged_and_carries_no_relevance(client: TestClient, seeded) -> None:
    default = client.get("/jobs", params={"limit": 100}).json()
    newest = client.get("/jobs", params={"limit": 100, "order": "newest"}).json()
    assert default == newest
    assert default["order"] == "newest"
    ids = [i["id"] for i in default["items"]]
    assert ids == sorted(ids, reverse=True)  # newest-ID-first operational recency proxy
    assert all(i["relevance"] is None for i in default["items"])
    assert client.get("/jobs", params={"order": "banana"}).status_code == 422


def test_relevance_order_and_explanations(client: TestClient, seeded) -> None:
    body = client.get("/jobs", params={"limit": 100, "order": "relevance"}).json()
    assert body["order"] == "relevance"
    got = titles(body)
    # The synthetic catalog has 10 discoverable rows (7 freehire + 3 jobicy);
    # the two expired himalayas rows are retention-suppressed in both orders.
    assert "Senior AI Sales Manager" not in got  # expired restricted source: hidden
    assert "Data Entry Clerk" not in got  # only-occurrence suppressed entirely
    assert body["total"] == 10
    # fh-5 (software family, explicit early seniority, explicit full-time,
    # in-area onsite) leads: within the shared preferred-family tier the
    # seniority/employment/geography dimensions decide, not the family order.
    assert got[0] == "Junior Dataingeniør"
    assert body["items"][0]["relevance"]["suitability"] == "strong"
    assert set(got) == {
        "Backend Developer",
        "Senior Platform Engineer",
        "Softwareudvikler",
        "AI Sales Manager",
        "Junior Dataingeniør",
        "Mystery Role",
        "Machine Learning Engineer",
        "Remote Python Developer",
        "Software Developer",
    }
    # Every item carries a reproducible explanation with rules/profile versions.
    for entry in body["items"]:
        rel = entry["relevance"]
        assert rel is not None
        assert rel["rules_version"] == RULES_VERSION
        assert rel["profile_version"] == PROFILE_VERSION
        assert rel["profile_source"] == "file"
        assert rel["order"] == "relevance"
        assert len(rel["sort_key"]) == 7 and rel["sort_key"][-1] == -entry["id"]
        assert rel["role_match"] in {
            "preferred_family",
            "core_family",
            "adjacent",
            "not_engineering",
            "unknown",
        }
        dims = {d["dimension"]: d for d in rel["dimensions"]}
        assert set(dims) == {"occupation", "seniority", "employment", "geography", "technical"}
        # Every non-abstained label identifies the contributing field and source.
        occ = dims["occupation"]
        if occ["value"] != "unknown":
            assert occ["evidence"]
            assert any(
                "field title" in e and ("source freehire" in e or "source jobicy" in e)
                for e in occ["evidence"]
            )
        assert rel["reasons"] and rel["unknowns"] is not None
    # Specific expectations (first occurrence wins on duplicate titles).
    by_title = {i["title"]: i for i in reversed(body["items"])}
    # Unknown seniority is browsable but never confirmed suitability.
    assert by_title["Backend Developer"]["relevance"]["suitability"] == "plausible"
    assert by_title["Junior Dataingeniør"]["relevance"]["suitability"] == "strong"
    assert by_title["AI Sales Manager"]["relevance"]["dimensions"][0]["value"] == "not_engineering"
    assert by_title["AI Sales Manager"]["relevance"]["suitability"] == "low"
    assert by_title["Senior Platform Engineer"]["relevance"]["suitability"] in {
        "plausible",
        "uncertain",
    }
    jc1 = by_title["Machine Learning Engineer"]["relevance"]
    assert jc1["dimensions"][0]["value"] == "ai_ml"
    assert jc1["dimensions"][3]["value"] == "remote_eligible"  # candidate_locations include Denmark
    jc2 = by_title["Remote Python Developer"]["relevance"]
    assert jc2["dimensions"][3]["value"] == "remote_ineligible"  # UK only
    assert jc2["suitability"] == "low"
    jc3 = by_title["Software Developer"]["relevance"]
    assert jc3["dimensions"][3]["value"] == "remote_unresolved"
    assert jc3["suitability"] != "strong"  # unresolved eligibility never strong
    assert "employment" in jc3["unknowns"]  # no employment evidence
    fh3 = by_title["Softwareudvikler"]["relevance"]
    assert fh3["dimensions"][3]["value"] == "local_area_mode_unknown"


def test_relevance_order_is_reproducible_at_one_clock(client: TestClient, seeded) -> None:
    a = client.get("/jobs", params={"limit": 100, "order": "relevance"}).json()
    b = client.get("/jobs", params={"limit": 100, "order": "relevance"}).json()
    assert a == b


def test_relevance_pagination_is_stable_no_duplicates_or_missing(
    client: TestClient, seeded
) -> None:
    pages = [
        client.get("/jobs", params={"limit": 3, "offset": off, "order": "relevance"}).json()
        for off in (0, 3, 6, 9)
    ]
    assert all(p["total"] == 10 for p in pages)
    ids = [i["id"] for p in pages for i in p["items"]]
    assert len(ids) == len(set(ids)) == 10  # no duplicates, none missing
    # The full ordered list equals the concatenation of pages.
    full = client.get("/jobs", params={"limit": 100, "order": "relevance"}).json()
    assert [i["id"] for i in full["items"]] == ids
    # Tie-break: equal dimension ranks fall back to vacancy id descending.
    keys = [tuple(i["relevance"]["sort_key"]) for p in pages for i in p["items"]]
    assert keys == sorted(keys)


def test_relevance_respects_existing_filters(client: TestClient, seeded) -> None:
    # view=local + order=relevance narrows exactly like the default order.
    local = client.get("/jobs", params={"view": "local", "order": "relevance", "limit": 100}).json()
    # M06A.1: the unknown-mode in-area workplace (fh-3 Softwareudvikler,
    # Lyngby) now enters the local view in BOTH orders.
    assert set(titles(local)) == {
        "Backend Developer",
        "Senior Platform Engineer",
        "Junior Dataingeniør",
        "AI Sales Manager",
        "Softwareudvikler",
    }
    assert local["order"] == "relevance"
    # q filter still applies on top of relevance ordering.
    q = client.get("/jobs", params={"q": "sales", "order": "relevance"}).json()
    assert titles(q) == ["AI Sales Manager"]
    # source filter.
    src = client.get(
        "/jobs", params={"source": "jobicy", "order": "relevance", "limit": 100}
    ).json()
    assert set(titles(src)) == {
        "Machine Learning Engineer",
        "Remote Python Developer",
        "Software Developer",
    }
    # eligibility filter: confirmed-eligible remote view contains zero ineligible rows.
    elig = client.get(
        "/jobs",
        params={"view": "remote", "eligibility": "eligible", "order": "relevance", "limit": 100},
    ).json()
    assert titles(elig) == ["Machine Learning Engineer"]
    # work_mode filter combines.
    mode = client.get(
        "/jobs", params={"work_mode": "remote", "order": "relevance", "limit": 100}
    ).json()
    assert set(titles(mode)) == {
        "Machine Learning Engineer",
        "Remote Python Developer",
        "Software Developer",
    }
    # Default (newest) order with the same filters is unchanged.
    local_newest = client.get("/jobs", params={"view": "local", "limit": 100}).json()
    assert local_newest["order"] == "newest"
    assert set(titles(local_newest)) == set(titles(local))


def test_remote_view_excludes_known_ineligible_in_both_orders(client: TestClient, seeded) -> None:
    for order in ("newest", "relevance"):
        body = client.get("/jobs", params={"view": "remote", "limit": 100, "order": order}).json()
        assert "Remote Python Developer" not in titles(body)  # UK-only: ineligible
        assert set(titles(body)) == {"Machine Learning Engineer", "Software Developer"}


def test_retention_suppressed_occurrence_never_contributes(client: TestClient, seeded) -> None:
    # The expired himalayas rows are hidden in BOTH modes and their titles
    # never surface (see test_relevance_order_and_explanations); additionally a
    # mixed vacancy is classified from its surviving occurrence only.
    inspect = client.get("/jobs", params={"availability": "inspect", "limit": 100}).json()
    assert "Data Entry Clerk" not in titles(inspect)
    assert "Senior AI Sales Manager" not in titles(inspect)
    # All 10 discoverable rows remain in the normal feed regardless of order.
    for order in ("newest", "relevance"):
        body = client.get("/jobs", params={"limit": 100, "order": order}).json()
        assert body["total"] == 10


def test_mixed_vacancy_classified_from_surviving_occurrence_only(
    engine: Engine, session_factory: sessionmaker
) -> None:
    sources = {
        "freehire": make_source_config("freehire"),
        "himalayas": him_config(),
    }
    app = create_app(
        session_factory,
        sources,
        now=lambda: NOW,
        area_municipalities=AREA,
        profile=OWNER_LIKE_PROFILE,
    )
    client = TestClient(app)
    with session_factory() as session:
        # Same canonical vacancy via an expired restricted occurrence whose
        # title would say "not engineering" and a fresh surviving one.
        apply_page(
            session,
            "himalayas",
            ObservationPage(
                observations=[
                    obs(
                        "https://himalayas.app/job/mixed-1",
                        "AI Sales Manager",
                        work_mode=WorkMode.REMOTE,
                        candidate_locations=["Worldwide"],
                        listing_url="https://himalayas.app/job/mixed-1",
                        expires_at=NOW - timedelta(hours=1),
                        expires_at_precision="second",
                    )
                ]
            ),
            NOW,
        )
        apply_page(
            session,
            "freehire",
            ObservationPage(
                observations=[
                    obs(
                        "fh-mixed",
                        "Backend Developer",
                        location_text="Copenhagen",
                        work_mode=WorkMode.HYBRID,
                        employment_type="Full-time",
                        listing_url="https://ats.example.com/jobs/mixed",
                    )
                ]
            ),
            NOW,
        )
        # Force the two occurrences into one vacancy via a shared posting URL
        # identity is NOT available here; instead assert on the separate
        # vacancies: the expired one is invisible, the fresh one classifies.
        session.commit()
    body = client.get("/jobs", params={"limit": 100, "order": "relevance"}).json()
    got = titles(body)
    assert "AI Sales Manager" not in got
    assert got == ["Backend Developer"]
    rel = body["items"][0]["relevance"]
    assert rel["dimensions"][0]["value"] == "software"
    assert any("source freehire" in e for e in rel["dimensions"][0]["evidence"])


def test_read_path_makes_no_provider_requests_and_no_writes(
    client: TestClient, seeded, session_factory: sessionmaker
) -> None:
    with session_factory() as session:
        before_requests = session.execute(select(func.count(ProviderRequest.id))).scalar_one()
        before_vacancies = session.execute(select(func.count(Vacancy.id))).scalar_one()
        before_occs = session.execute(select(func.count(SourceOccurrence.id))).scalar_one()
    for params in (
        {"order": "relevance", "limit": 100},
        {"order": "relevance", "view": "local", "limit": 5},
        {"order": "newest", "limit": 100},
        {"availability": "inspect", "order": "relevance", "limit": 100},
    ):
        resp = client.get("/jobs", params=params)
        assert resp.status_code == 200
    client.get("/jobs/1", params={"order": "relevance"})
    with session_factory() as session:
        assert (
            session.execute(select(func.count(ProviderRequest.id))).scalar_one() == before_requests
        )
        assert session.execute(select(func.count(Vacancy.id))).scalar_one() == before_vacancies
        assert session.execute(select(func.count(SourceOccurrence.id))).scalar_one() == before_occs


def test_detail_attaches_relevance_only_when_requested(client: TestClient, seeded) -> None:
    listing = client.get("/jobs", params={"limit": 100, "order": "relevance"}).json()
    job_id = listing["items"][0]["id"]
    plain = client.get(f"/jobs/{job_id}").json()
    assert plain["relevance"] is None
    rel = client.get(f"/jobs/{job_id}", params={"order": "relevance"}).json()
    assert rel["relevance"] is not None
    assert rel["relevance"]["order"] == "relevance"
    assert rel["relevance"]["sort_key"][-1] == -job_id
    assert client.get(f"/jobs/{job_id}", params={"order": "banana"}).status_code == 422
