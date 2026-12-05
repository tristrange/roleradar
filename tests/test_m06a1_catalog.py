"""M06A.1 local discovery from workplace evidence (slice 2) — catalog
regression tests over a synthetic seeded database.

Covers the brief's "Catalog" regression row: unknown mode plus an in-area
workplace enters the local view in both orders; candidate restrictions,
out-of-area workplaces, missing evidence and explicit remote rows stay out;
genuine alternate workplaces (ATS secondary locations) count; configured
areas and explicit work-mode filters are preserved; summary counts derive
from the same discoverable population at one clock (including the
unknown-mode subset); confirmed remote eligibility is unchanged; pages are
stable; stale/expired occurrences are handled; and the discovery list and its
detail explanation agree at one clock. All data is synthetic.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.api.app import create_app
from roleradar.catalog.ranking import PreferenceProfile
from roleradar.catalog.service import apply_page
from roleradar.config import RetentionPolicy, SourceConfig
from roleradar.domain import ObservationPage, SourceObservation, WorkMode
from tests.conftest import make_source_config

NOW = datetime(2026, 12, 5, 12, 0, 0, tzinfo=UTC)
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


def obs(external_id: str, title: str, **kwargs) -> SourceObservation:
    return SourceObservation(external_id=external_id, title=title, **kwargs)


def lever_cfg(key: str = "lever-acme", tenant: str = "acme") -> SourceConfig:
    return SourceConfig(
        source_key=key,
        enabled=False,
        base_url=f"https://api.lever.test/v0/postings/{tenant}",
        page_size=50,
        display_name=f"Lever — {tenant}",
        site_url=f"https://jobs.lever.co/{tenant}",
        kind="lever",
        adapter={"board": tenant, "employer_label": tenant.capitalize()},
    )


def remotive_cfg() -> SourceConfig:
    return SourceConfig(
        source_key="remotive",
        enabled=True,
        base_url="https://remotive.test/api/jobs",
        page_size=20,
        display_name="Remotive",
        site_url="https://remotive.test",
        kind="remotive",
    )


def him_cfg() -> SourceConfig:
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


SOURCES = {
    "freehire": make_source_config("freehire"),
    "jobicy": make_source_config("jobicy"),
    "lever-acme": lever_cfg(),
    "remotive": remotive_cfg(),
    "himalayas": him_cfg(),
}


@pytest.fixture()
def seeded(session_factory: sessionmaker) -> None:
    """Synthetic vacancies exercising workplace-evidence semantics."""
    freehire_rows = [
        # In-area hybrid (baseline local member).
        obs(
            "fh-1",
            "Backend Developer",
            employer_label="Example ApS",
            location_text="Copenhagen",
            work_mode=WorkMode.HYBRID,
            employment_type="Full-time",
            listing_url="https://ats.example.com/jobs/1",
        ),
        # In-area workplace with UNKNOWN mode: enters local in both orders.
        obs(
            "fh-2",
            "Softwareudvikler",
            location_text="Lyngby",
            work_mode=WorkMode.UNKNOWN,
            listing_url="https://ats.example.com/jobs/2",
        ),
        # Out-of-area workplace: stays out of local, counted as outside.
        obs(
            "fh-3",
            "Platform Engineer",
            location_text="Berlin, Germany",
            work_mode=WorkMode.ONSITE,
            listing_url="https://ats.example.com/jobs/3",
        ),
        # No workplace evidence at all: unresolved, stays out of local.
        obs(
            "fh-4",
            "Mystery Role",
            work_mode=WorkMode.ONSITE,
            location_text=None,
            listing_url="https://ats.example.com/jobs/4",
        ),
        # Bare "Remote" wording supplies no local workplace.
        obs(
            "fh-5",
            "Field Technician",
            work_mode=WorkMode.UNKNOWN,
            location_text="Remote",
            listing_url="https://ats.example.com/jobs/5",
        ),
    ]
    lever_rows = [
        # ATS primary workplace outside the area, but a documented alternate
        # workplace (allLocations) inside it: enters local.
        obs(
            "aaaa0000-0000-4000-8000-0000000000a1",
            "Backend Engineer",
            employer_label="Acme",
            location_text="Aarhus",
            geography_text="Aarhus, Copenhagen, Lyngby",
            work_mode=WorkMode.ONSITE,
            employment_type="Full Time",
            listing_url="https://jobs.lever.co/acme/aaaa0000-0000-4000-8000-0000000000a1",
        ),
        # ATS alternate workplace only (no primary): still a supported match.
        obs(
            "aaaa0000-0000-4000-8000-0000000000a2",
            "Junior Data Engineer",
            employer_label="Acme",
            location_text=None,
            geography_text="København",
            work_mode=WorkMode.HYBRID,
            employment_type="Full-time",
            listing_url="https://jobs.lever.co/acme/aaaa0000-0000-4000-8000-0000000000a2",
        ),
    ]
    remotive_rows = [
        # Candidate-location RESTRICTION naming Copenhagen is NOT a workplace:
        # stays out of local even with unknown mode.
        obs(
            "rm-1",
            "Remote Support Engineer",
            location_text=None,
            geography_text="Copenhagen, Denmark",
            work_mode=WorkMode.UNKNOWN,
            employment_type="full_time",
            listing_url="https://remotive.test/job/rm-1",
        ),
        # Explicit remote row: stays in the remote path only.
        obs(
            "rm-2",
            "Python Developer",
            work_mode=WorkMode.REMOTE,
            geography_text="Worldwide",
            candidate_locations=["Worldwide", "Denmark"],
            employment_type="full_time",
            listing_url="https://remotive.test/job/rm-2",
        ),
        obs(
            "rm-3",
            "UK-only Developer",
            work_mode=WorkMode.REMOTE,
            candidate_locations=["UK"],
            listing_url="https://remotive.test/job/rm-3",
        ),
    ]
    # Retention case: expired restricted-source occurrence never contributes.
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
    ]
    with session_factory() as session:
        apply_page(session, "freehire", ObservationPage(observations=freehire_rows), NOW)
        apply_page(session, "lever-acme", ObservationPage(observations=lever_rows), NOW)
        apply_page(session, "remotive", ObservationPage(observations=remotive_rows), NOW)
        apply_page(session, "himalayas", ObservationPage(observations=himalayas_rows), NOW)
        session.commit()


@pytest.fixture()
def client(engine: Engine, session_factory: sessionmaker) -> TestClient:
    app = create_app(
        session_factory,
        dict(SOURCES),
        now=lambda: NOW,
        area_municipalities=AREA,
        profile=PROFILE,
    )
    return TestClient(app)


def titles(body: dict) -> list[str]:
    return [i["title"] for i in body["items"]]


LOCAL_TITLES = {
    "Backend Developer",  # fh-1 hybrid in-area
    "Softwareudvikler",  # fh-2 unknown mode, in-area workplace
    "Backend Engineer",  # lever alternate workplace (allLocations) in area
    "Junior Data Engineer",  # lever geography-only alternate workplace
}


def test_unknown_mode_in_area_enters_local_in_both_orders(client: TestClient, seeded) -> None:
    for order in ("newest", "relevance"):
        body = client.get("/jobs", params={"view": "local", "order": order, "limit": 100}).json()
        assert set(titles(body)) == LOCAL_TITLES, order
        assert body["total"] == 4


def test_candidate_restrictions_and_remote_and_missing_stay_out_of_local(
    client: TestClient, seeded
) -> None:
    for order in ("newest", "relevance"):
        body = client.get("/jobs", params={"view": "local", "order": order, "limit": 100}).json()
        got = titles(body)
        # remotive candidate restriction "Copenhagen, Denmark" is NOT a workplace.
        assert "Remote Support Engineer" not in got
        # Out-of-area workplace, no-evidence and bare-Remote rows stay out.
        assert "Platform Engineer" not in got  # Berlin onsite
        assert "Mystery Role" not in got  # no workplace evidence
        assert "Field Technician" not in got  # bare "Remote" wording
        # Explicit remote rows stay in the remote path only.
        assert "Python Developer" not in got
        assert "UK-only Developer" not in got


def test_explicit_work_mode_filter_still_narrows_within_local(client: TestClient, seeded) -> None:
    body = client.get("/jobs", params={"view": "local", "work_mode": "onsite", "limit": 100}).json()
    assert set(titles(body)) == {"Backend Engineer"}  # only the onsite in-area row
    body = client.get(
        "/jobs", params={"view": "local", "work_mode": "unknown", "limit": 100}
    ).json()
    assert set(titles(body)) == {"Softwareudvikler"}


def test_remote_view_unchanged_and_confirmed_eligible_filter(client: TestClient, seeded) -> None:
    body = client.get("/jobs", params={"view": "remote", "limit": 100}).json()
    # Known-ineligible remote rows stay out of the remote view (unchanged
    # filter); they remain inspectable in the all view.
    assert set(titles(body)) == {"Python Developer"}
    allv = client.get("/jobs", params={"limit": 100}).json()
    assert "UK-only Developer" in titles(allv)
    elig = client.get(
        "/jobs", params={"view": "remote", "eligibility": "eligible", "limit": 100}
    ).json()
    assert titles(elig) == ["Python Developer"]  # zero ineligible rows in the confirmed view
    for order in ("newest", "relevance"):
        b = client.get(
            "/jobs",
            params={"view": "remote", "eligibility": "eligible", "order": order, "limit": 100},
        ).json()
        assert "UK-only Developer" not in titles(b)
        assert all(i["denmark_eligibility"] == "eligible" for i in b["items"])


def test_geography_dimension_reflects_workplace_evidence(client: TestClient, seeded) -> None:
    body = client.get("/jobs", params={"order": "relevance", "limit": 100}).json()
    by_title = {i["title"]: i for i in body["items"]}

    def geo(t):
        return next(
            d["value"]
            for d in by_title[t]["relevance"]["dimensions"]
            if d["dimension"] == "geography"
        )

    assert geo("Softwareudvikler") == "local_area_mode_unknown"
    assert geo("Backend Developer") == "local_area"
    assert geo("Backend Engineer") == "local_area"  # via ATS alternate workplace
    assert geo("Platform Engineer") == "local_outside"
    assert geo("Mystery Role") == "local_unresolved"
    assert geo("Field Technician") == "local_unresolved"  # bare Remote: no workplace
    assert geo("Remote Support Engineer") == "local_unresolved"  # candidate restriction
    assert geo("Python Developer") == "remote_eligible"
    assert geo("UK-only Developer") == "remote_ineligible"
    # The matched workplace field and its source are explained.
    ev = next(
        e
        for d in by_title["Backend Engineer"]["relevance"]["dimensions"]
        if d["dimension"] == "geography"
        for e in d["evidence"]
    )
    assert "geography_text" in ev and "lever-acme" in ev


def test_summary_local_counts_from_discoverable_population_at_one_clock(
    client: TestClient, seeded
) -> None:
    body = client.get("/catalog/summary").json()
    # Non-remote discoverable rows: fh-1..fh-5, lever x2, rm-1 (remote rows and
    # the retention-suppressed himalayas row are out of scope).
    assert body["local_discoverable_in_area"] == 3  # fh-1, lever x2
    assert body["local_discoverable_in_area_mode_unknown"] == 1  # fh-2
    assert body["local_discoverable_outside_area"] == 1  # fh-3 Berlin
    assert body["local_discoverable_unresolved"] == 3  # fh-4, fh-5, rm-1
    assert body["discoverable_vacancies"] == 10  # 5 freehire + 2 lever + 3 remotive
    assert "not availability-filtered" in body["inventory_scope"]


def test_configured_area_list_is_used(client: TestClient, seeded, engine, session_factory) -> None:
    app = create_app(
        session_factory,
        dict(SOURCES),
        now=lambda: NOW,
        area_municipalities=["Aarhus"],
        profile=PROFILE,
    )
    c = TestClient(app)
    body = c.get("/jobs", params={"view": "local", "limit": 100}).json()
    # Under an Aarhus area list, the lever row whose PRIMARY workplace is
    # Aarhus matches; the Copenhagen-only rows do not.
    assert set(titles(body)) == {"Backend Engineer"}
    summary = c.get("/catalog/summary").json()
    assert summary["local_discoverable_in_area"] == 1


def test_stable_pages_and_no_duplicates_at_one_clock(client: TestClient, seeded) -> None:
    pages = [
        client.get(
            "/jobs", params={"view": "local", "order": "relevance", "limit": 2, "offset": o}
        ).json()
        for o in (0, 2)
    ]
    ids = [i["id"] for p in pages for i in p["items"]]
    assert len(ids) == len(set(ids)) == 4
    full = client.get("/jobs", params={"view": "local", "order": "relevance", "limit": 100}).json()
    assert [i["id"] for i in full["items"]] == ids
    keys = [tuple(i["relevance"]["sort_key"]) for i in full["items"]]
    assert keys == sorted(keys)


def test_list_and_detail_relevance_agree_at_one_clock(client: TestClient, seeded) -> None:
    listing = client.get(
        "/jobs", params={"view": "local", "order": "relevance", "limit": 100}
    ).json()
    for entry in listing["items"]:
        detail = client.get(f"/jobs/{entry['id']}", params={"order": "relevance"}).json()
        assert detail["relevance"] == entry["relevance"], entry["title"]
        assert detail["relevance"]["scope"] == "discoverable"


def test_retention_suppressed_and_content_free_carry_no_explanation(
    client: TestClient, seeded, session_factory: sessionmaker
) -> None:
    # The expired himalayas occurrence is invisible in both orders/modes.
    param_sets = (
        {"limit": 100},
        {"limit": 100, "order": "relevance"},
        {"availability": "inspect", "limit": 100},
    )
    for params in param_sets:
        body = client.get("/jobs", params=params).json()
        assert "Senior AI Sales Manager" not in titles(body)
    # Its handle is content-free at detail: no ranking explanation at all.
    with session_factory() as session:
        from sqlalchemy import select

        from roleradar.models import Vacancy

        v = session.execute(
            select(Vacancy).where(Vacancy.title == "Senior AI Sales Manager")
        ).scalar_one()
        vid = v.id
    detail = client.get(f"/jobs/{vid}", params={"order": "relevance"}).json()
    assert detail["title"] is None  # content-free handle
    assert detail["relevance"] is None


def test_newest_first_default_unchanged_on_same_candidates(client: TestClient, seeded) -> None:
    default = client.get("/jobs", params={"view": "local", "limit": 100}).json()
    newest = client.get("/jobs", params={"view": "local", "order": "newest", "limit": 100}).json()
    assert default == newest
    ids = [i["id"] for i in default["items"]]
    assert ids == sorted(ids, reverse=True)
    assert all(i["relevance"] is None for i in default["items"])


def test_inspect_scope_carried_to_detail_and_labelled_consistently(
    client: TestClient, seeded
) -> None:
    # Codex P2: the list's availability scope is labelled on its assessments
    # and carried to the detail request, so opening a row in inspection does
    # not change its explanation at the same clock.
    inspect = client.get(
        "/jobs", params={"availability": "inspect", "order": "relevance", "limit": 100}
    ).json()
    assert all(i["relevance"]["scope"] == "inspect" for i in inspect["items"] if i["relevance"])
    disc = client.get("/jobs", params={"order": "relevance", "limit": 100}).json()
    assert all(i["relevance"]["scope"] == "discoverable" for i in disc["items"] if i["relevance"])
    for entry in inspect["items"]:
        if entry["relevance"] is None:
            continue
        detail = client.get(
            f"/jobs/{entry['id']}",
            params={"order": "relevance", "availability": "inspect"},
        ).json()
        assert detail["relevance"] == entry["relevance"], entry["title"]
        assert detail["relevance"]["scope"] == "inspect"
    # Discovery rows keep the qualifying-projection explanation by default.
    for entry in disc["items"]:
        detail = client.get(f"/jobs/{entry['id']}", params={"order": "relevance"}).json()
        assert detail["relevance"] == entry["relevance"]
        assert detail["relevance"]["scope"] == "discoverable"
