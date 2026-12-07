"""M06A.2 occupational classification precision — targeted regression tests.

The reported failure: "Finance Systems Engineer" (Teton AI) ranked third in
relevance order because the bare word "Engineer" claimed the preferred
software family. Rules m06a.8 require meaningful POSITIVE occupational
evidence before assigning a preferred family (software / ai_ml /
data_engineering): a bare or ambiguously qualified engineer/developer word
abstains (UNKNOWN, still browsable) unless supported technical context is
also present (software-specific wording or a language/stack -> software;
platform/security/QA context -> adjacent). Customer-facing wording
(solutions / forward-deployed / support / field-application engineer) blocks
the positive claims entirely.

Covers: the reported case and its equivalents (EN + DA), the positive-evidence
gate and its context lists, preserved legitimate software titles / technical
adjacent roles / recognizable specializations (analytics engineer, computer
vision / deep learning, language-qualified developers, self-qualifying Danish
compounds), browsability of abstentions, the versioned rules bump, and the
SAME shared classifier driving the catalog role_family filter, the retained
relevance ranking and the transient live ranking. All data is synthetic.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.api.app import create_app
from roleradar.catalog.ranking import (
    RULES_VERSION,
    PreferenceProfile,
    RankingInput,
    RoleFamily,
    assess_vacancy,
    classify_occupation,
    neutral_profile,
)
from roleradar.catalog.service import apply_page
from roleradar.config import SourceConfig
from roleradar.domain import DenmarkEligibility, ObservationPage, SourceObservation, WorkMode
from roleradar.live.ranking import assess_live_rows
from roleradar.live.service import LiveItem
from tests.conftest import make_source_config

NOW = datetime(2026, 12, 6, 12, 0, 0, tzinfo=UTC)
AREA = ["Copenhagen", "København", "Lyngby"]

PROFILE = PreferenceProfile(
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
    technical_terms=("python",),
    source="file",
)


def item(
    vacancy_id: int,
    title: str,
    employment_type: str | None = "Full-time",
    work_mode: WorkMode = WorkMode.HYBRID,
    location_text: str | None = "Copenhagen",
) -> RankingInput:
    return RankingInput(
        vacancy_id=vacancy_id,
        title=title,
        employment_type=employment_type,
        work_mode=work_mode,
        location_text=location_text,
        geography_text=None,
        denmark_eligibility=DenmarkEligibility.UNKNOWN,
        field_provenance={"title": {"source_key": "freehire", "external_id": "fh-1"}},
        identity=None,
    )


def assess(a_item: RankingInput, profile: PreferenceProfile = PROFILE):
    return assess_vacancy(a_item, profile, AREA)


# ---------------------------------------------------------------------------
# The positive-evidence gate: bare / ambiguously qualified role words abstain
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title",
    [
        # The reported case and its closest equivalents: no supported
        # technical context, so the bare "engineer" word must NOT claim the
        # preferred software family.
        "Finance Systems Engineer",
        "Accounting Engineer",
        "Systems Engineer",
        "System Engineer (Compute Node)",
        "IT Engineer",
        "Principal Engineer",
        "Staff Engineer",
        "Product Engineer",
        "Engineer",
        "Developer",
        # Danish equivalents: bare role words and ambiguous compounds abstain.
        "Udvikler",
        "Ingeniør",
        "Systemingeniør",
        "Finanssystemsingeniør",
        # Customer-facing wording is not positive engineering evidence.
        "Solutions Engineer",
        "Customer Solutions Engineer",
        "Forward Deployed Engineer",
        "Support Engineer",
        "IT Support Engineer",
        "Field Application Engineer",
        "Presales / Solution Engineer",
        "System Administrator / Helpdesk Engineer",
        "Løsningsingeniør",
        "Supportingeniør",
        # Customer-facing wording also blocks the AI family.
        "AI Solution Engineer (m/w/d)",
        "AI Forward Deployed Engineer",
        "Forward Deployed AI Engineer",
    ],
)
def test_bare_or_ambiguous_engineer_word_abstains(title: str) -> None:
    got, terms = classify_occupation(title)
    assert got == RoleFamily.UNKNOWN, f"{title!r}: {got} terms={terms}"
    # The refused literal term is still recorded as explanation evidence.
    assert terms, f"{title!r}: an abstention after a role-word hit names the term"


# ---------------------------------------------------------------------------
# Preserved positive evidence: legitimate software titles and recognizable
# technical specializations keep their families
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "family"),
    [
        # Software-qualified titles (prefix / discipline wording).
        ("Software Engineer (Backend) - Copenhagen", RoleFamily.SOFTWARE),
        ("Backend Developer", RoleFamily.SOFTWARE),
        ("Frontend Engineer", RoleFamily.SOFTWARE),
        ("Mobile iOS Developer", RoleFamily.SOFTWARE),
        ("Team Lead for Software Engineering", RoleFamily.SOFTWARE),
        ("Graduate Software Engineer", RoleFamily.SOFTWARE),
        # Language / stack-qualified bare role words: direct software evidence.
        ("Java Developer", RoleFamily.SOFTWARE),
        ("Senior .NET Developer", RoleFamily.SOFTWARE),
        ("C++ Engineer", RoleFamily.SOFTWARE),
        ("Senior Rust Engineer", RoleFamily.SOFTWARE),
        ("Senior TypeScript Developer", RoleFamily.SOFTWARE),
        ("WordPress Theme & Plugin Developer", RoleFamily.SOFTWARE),
        ("Agentic Low-Code Developer", RoleFamily.SOFTWARE),
        ("Smart Contract Developer", RoleFamily.SOFTWARE),
        ("Lead Engineer - Controls and Embedded Software", RoleFamily.SOFTWARE),
        # Reordered / separated discipline wording still carries the evidence
        # (Codex P2): standalone backend/front-end terms in the context gate.
        ("Developer (Backend)", RoleFamily.SOFTWARE),
        ("Engineer - Backend", RoleFamily.SOFTWARE),
        ("Backend Development Engineer", RoleFamily.SOFTWARE),
        ("Engineer, Front-End", RoleFamily.SOFTWARE),
        # Self-qualifying Danish compounds.
        ("Softwareudvikler", RoleFamily.SOFTWARE),
        ("Backendudvikler", RoleFamily.SOFTWARE),
        ("Webudvikler", RoleFamily.SOFTWARE),
        ("Programmør", RoleFamily.SOFTWARE),
        # An explicit literal "Software Engineer" survives customer-facing
        # wording around it.
        ("Forward Deployed Engineer - Software Engineer - United Kingdom", RoleFamily.SOFTWARE),
        # Platform / security / QA context -> technical ADJACENT role.
        ("Cloud Engineer", RoleFamily.ADJACENT),
        ("Cloud Security Engineer (m/f/d)", RoleFamily.ADJACENT),
        ("Security Engineer (m/w/d)", RoleFamily.ADJACENT),
        ("Cyber Security Engineer", RoleFamily.ADJACENT),
        ("Senior Kubernetes Engineer", RoleFamily.ADJACENT),
        ("Test Automation Engineer (Cypress)", RoleFamily.ADJACENT),
        ("Sikkerhedsingeniør", RoleFamily.ADJACENT),
        ("Cloududvikler", RoleFamily.ADJACENT),
        ("Platformingeniør", RoleFamily.ADJACENT),
        # Recognizable ML specializations -> ai_ml (with an engineering word).
        ("Deep Learning Engineer", RoleFamily.AI_ML),
        ("Computer Vision Engineer", RoleFamily.AI_ML),
        ("Machine Learning Engineer", RoleFamily.AI_ML),
        ("Maskinlæringsingeniør", RoleFamily.AI_ML),
        # Recognizable data-engineering specialization -> data_engineering.
        ("Analytics Engineer", RoleFamily.DATA_ENGINEERING),
        ("Data Engineer", RoleFamily.DATA_ENGINEERING),
        ("Dataingeniør", RoleFamily.DATA_ENGINEERING),
        # Qualified non-software engineering still abstains.
        ("Hardware Engineer", RoleFamily.UNKNOWN),
        ("Electronics Engineer", RoleFamily.UNKNOWN),
        ("Firewall Engineer", RoleFamily.UNKNOWN),
        ("Elektronikingeniør", RoleFamily.UNKNOWN),
        ("Mechanical Design Engineer", RoleFamily.UNKNOWN),
        ("Kvalitetsingeniør", RoleFamily.UNKNOWN),
        # Negative cases still win over positive terms.
        ("AI Sales Manager", RoleFamily.NOT_ENGINEERING),
        ("Software Sales Consultant", RoleFamily.NOT_ENGINEERING),
        ("Data Entry Clerk", RoleFamily.NOT_ENGINEERING),
        # A bare graduate-marked role word without technical context falls to
        # the graduate marker -> adjacent (graduate programmes), never a
        # preferred family.
        ("Graduate Geotechnical Engineer", RoleFamily.ADJACENT),
        ("Nyuddannet udvikler", RoleFamily.ADJACENT),
        # Nothing supported at all.
        ("Mystery Role", RoleFamily.UNKNOWN),
    ],
)
def test_positive_evidence_preserves_legitimate_families(title: str, family: RoleFamily) -> None:
    got, terms = classify_occupation(title)
    assert got == family, f"{title!r}: {got} terms={terms}"
    if family != RoleFamily.UNKNOWN:
        assert terms, f"{title!r}: a classified label must carry its literal term"


def test_context_evidence_is_recorded_with_the_bare_term() -> None:
    # A bare role word claimed via technical context names BOTH literals.
    got, terms = classify_occupation("Java Developer")
    assert got == RoleFamily.SOFTWARE
    assert "Developer" in terms and "Java" in terms
    got, terms = classify_occupation("Cloud Engineer")
    assert got == RoleFamily.ADJACENT
    assert "Engineer" in terms and "Cloud" in terms


# ---------------------------------------------------------------------------
# Assessment level: abstention stays browsable and ranks below preferred
# ---------------------------------------------------------------------------


def test_reported_case_abstains_but_stays_browsable() -> None:
    fse = assess(item(82, "Finance Systems Engineer"))
    occ = next(d for d in fse.dimensions if d.name == "occupation")
    assert occ.value == "unknown" and occ.unknown
    assert fse.role_match == "unknown"
    # Abstention is NOT "demonstrably non-engineering": suitability stays
    # above "low" and the row is never excluded (no filter drops unknown).
    assert fse.suitability in ("uncertain", "plausible")
    assert fse.suitability != "low"
    # Unknown ranks BELOW every preferred family but ABOVE not_engineering.
    sw = assess(item(1, "Backend Developer"))
    sales = assess(item(2, "AI Sales Manager"))
    assert sw.sort_key[0] == 0
    assert fse.sort_key[0] > sw.sort_key[0]
    assert fse.sort_key[0] < sales.sort_key[0]
    # The explanation names the refused literal term.
    assert any("Engineer" in e for e in occ.evidence)
    assert any("role unknown" in r for r in fse.reasons)


def test_preferred_families_still_share_tier_zero_with_positive_evidence() -> None:
    sw = assess(item(1, "Backend Developer"))
    ai = assess(item(2, "Machine Learning Engineer"))
    de = assess(item(3, "Data Engineer"))
    assert sw.sort_key[0] == ai.sort_key[0] == de.sort_key[0] == 0
    # A bare-word title no longer enters the preferred tier.
    assert assess(item(4, "Systems Engineer")).sort_key[0] > 0


def test_rules_version_is_bumped_and_reported() -> None:
    assert RULES_VERSION == "m06a.8-2026-12-06"
    a = assess(item(1, "Backend Developer"))
    assert a.rules_version == "m06a.8-2026-12-06"
    n = assess_vacancy(item(1, "Backend Developer"), neutral_profile(), AREA)
    assert n.rules_version == RULES_VERSION and n.profile_source == "default"


# ---------------------------------------------------------------------------
# The SAME shared classifier drives retained ranking, the catalog
# role_family filter and the transient live ranking
# ---------------------------------------------------------------------------


def test_shared_classifier_across_retained_and_live_ranking() -> None:
    titles = [
        "Finance Systems Engineer",
        "Backend Developer",
        "Softwareudvikler",
        "Cloud Engineer",
        "AI Solution Engineer",
        "Analytics Engineer",
        "Computer Vision Engineer",
        "AI Sales Manager",
        "Mystery Role",
    ]
    rows = [
        LiveItem(
            title=t,
            employer_label="Synthetic ApS",
            location_text="Copenhagen",
            geography_text=None,
            work_mode=WorkMode.HYBRID,
            employment_type="Full-time",
            listing_url=f"https://ats.example.com/jobs/{i}",
            apply_url=None,
        )
        for i, t in enumerate(titles)
    ]
    live = assess_live_rows(
        rows,
        source_key="lever-veo",
        provider_kind="lever",
        profile=PROFILE,
        area_municipalities=AREA,
    )
    for row, title in zip(live, titles, strict=True):
        direct, _ = classify_occupation(title)
        retained = assess(item(1, title))
        live_occ = next(d for d in row.assessment.dimensions if d.name == "occupation")
        assert live_occ.value == direct.value == retained.dimensions[0].value, title
        assert row.assessment.rules_version == RULES_VERSION


# ---------------------------------------------------------------------------
# Catalog surface: the role_family filter and relevance order agree, and the
# abstaining row stays in the browsable feed
# ---------------------------------------------------------------------------


def freehire_cfg() -> SourceConfig:
    return make_source_config("freehire")


@pytest.fixture()
def seeded(session_factory: sessionmaker) -> None:
    rows = [
        SourceObservation(
            external_id="fh-1",
            title="Backend Developer",
            employer_label="Example ApS",
            location_text="Copenhagen, Denmark",
            work_mode=WorkMode.HYBRID,
            employment_type="Full-time",
            listing_url="https://ats.example.com/jobs/fh-1",
        ),
        SourceObservation(
            external_id="fh-2",
            title="Finance Systems Engineer",
            employer_label="Teton AI",
            location_text="Copenhagen, Denmark",
            work_mode=WorkMode.HYBRID,
            employment_type="Full-time",
            listing_url="https://ats.example.com/jobs/fh-2",
        ),
        SourceObservation(
            external_id="fh-3",
            title="Cloud Engineer",
            employer_label="Example ApS",
            location_text="Copenhagen, Denmark",
            work_mode=WorkMode.HYBRID,
            employment_type="Full-time",
            listing_url="https://ats.example.com/jobs/fh-3",
        ),
    ]
    with session_factory() as session:
        apply_page(session, "freehire", ObservationPage(observations=rows), NOW)
        session.commit()


@pytest.fixture()
def client(engine: Engine, session_factory: sessionmaker, seeded) -> TestClient:
    app = create_app(
        session_factory,
        {"freehire": freehire_cfg()},
        now=lambda: NOW,
        area_municipalities=AREA,
        profile=PROFILE,
    )
    return TestClient(app)


def test_catalog_filter_and_relevance_agree_and_row_stays_browsable(client) -> None:
    # The shared classifier drives the role_family filter identically.
    sw = client.get("/jobs", params={"role_family": "software", "limit": 100}).json()
    assert {i["title"] for i in sw["items"]} == {"Backend Developer"}
    adj = client.get("/jobs", params={"role_family": "adjacent", "limit": 100}).json()
    assert {i["title"] for i in adj["items"]} == {"Cloud Engineer"}
    unk = client.get("/jobs", params={"role_family": "unknown", "limit": 100}).json()
    assert {i["title"] for i in unk["items"]} == {"Finance Systems Engineer"}
    # ... and the default feed still lists the abstaining row (browsable).
    all_rows = client.get("/jobs", params={"limit": 100}).json()
    assert all_rows["total"] == 3
    assert "Finance Systems Engineer" in {i["title"] for i in all_rows["items"]}
    # Relevance order: preferred family first, the abstaining row after it.
    rel = client.get("/jobs", params={"order": "relevance", "limit": 100}).json()
    rel_titles = [i["title"] for i in rel["items"]]
    assert rel_titles[0] == "Backend Developer"
    assert rel_titles.index("Finance Systems Engineer") > 0
    fse = next(i for i in rel["items"] if i["title"] == "Finance Systems Engineer")
    assert fse["relevance"]["role_match"] == "unknown"
    assert fse["relevance"]["rules_version"] == "m06a.8-2026-12-06"
