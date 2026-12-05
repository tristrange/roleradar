"""M05A regression tests — typed workplace verdict in read projections and the
scoped list/detail contract (slice 3), over a synthetic seeded database.

Covers: the false municipality matches (`Lyngbyvej 20, Aarhus`,
`New Copenhagen, Alaska`) stay out of `view=local` in BOTH orders and are
classified outside-area in the summary and in the ranking geography dimension,
while genuine in-area evidence (incl. ATS alternate workplaces and
multi-location alternatives) stays in; every list and detail row carries the
typed workplace verdict with its contributing municipality/field/source;
`GET /jobs/{id}?presentation=list` reproduces the list row exactly at one clock
(headline, mode, locality, dates, evidence, links, workplace, relevance) even
when a stale higher-authority occurrence is visible in inspection; a
discoverable-list row that no longer qualifies returns a clear
unavailable-to-discovery state with an explicit retained-inspection path;
aliases and content-free handles stay resolvable; the legacy detail contract
(no presentation) is unchanged; inspection presentation keeps all
retention-visible evidence labelled with its scope. All data is synthetic.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.api.app import create_app
from roleradar.catalog.ranking import PreferenceProfile
from roleradar.catalog.service import apply_page
from roleradar.config import SourceConfig
from roleradar.domain import ObservationPage, SourceObservation, WorkMode
from roleradar.models import SourceOccurrence, Vacancy, VacancyAlias
from tests.conftest import make_source_config, registry_mc

NOW = datetime(2026, 12, 5, 12, 0, 0, tzinfo=UTC)
AREA = ["Copenhagen", "København", "Frederiksberg", "Lyngby-Taarbæk", "Lyngby", "Høje-Taastrup"]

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
    kwargs.setdefault("listing_url", f"https://ats.example.com/jobs/{external_id}")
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


def ashby_teton_cfg() -> SourceConfig:
    return SourceConfig(
        source_key="ashby-teton",
        enabled=True,
        base_url="https://api.ashbyhq.test/job-board/teton",
        page_size=50,
        display_name="Ashby — Teton",
        site_url="https://jobs.ashbyhq.test/teton",
        kind="ashby",
        adapter={"board": "teton"},
    )


SOURCES = {
    "freehire": make_source_config("freehire"),
    "lever-acme": lever_cfg(),
    "ashby-teton": ashby_teton_cfg(),
}

# Registry-based matching config so the freehire upstream claim merges onto
# the registered ashby-teton posting (same pattern as the M04A identity tests).
MC = registry_mc(hosts=frozenset({"freehire.me", "jobs.ashbyhq.com", "api.ashbyhq.test"}))

U1 = "11111111-1111-4111-8111-111111111111"


@pytest.fixture()
def seeded(session_factory: sessionmaker) -> None:
    freehire_rows = [
        # Genuine in-area hybrid.
        obs(
            "fh-1",
            "Backend Developer",
            employer_label="Example ApS",
            location_text="Copenhagen, Denmark",
            work_mode=WorkMode.HYBRID,
            employment_type="Full-time",
        ),
        # In-area with district suffix and Danish spelling.
        obs("fh-2", "Softwareudvikler", location_text="København K", work_mode=WorkMode.UNKNOWN),
        # FALSE municipality matches: a street name in Aarhus and a different
        # locality carrying the Copenhagen token. Both are supported
        # workplace evidence OUTSIDE the configured area.
        obs(
            "fh-3",
            "Street-name Engineer",
            location_text="Lyngbyvej 20, Aarhus",
            work_mode=WorkMode.ONSITE,
        ),
        obs(
            "fh-4",
            "Alaska Engineer",
            location_text="New Copenhagen, Alaska",
            work_mode=WorkMode.HYBRID,
        ),
        # Near phrasing and broad regions stay unresolved, never in-area.
        obs("fh-5", "Near Role", location_text="near Copenhagen", work_mode=WorkMode.ONSITE),
        obs("fh-6", "Region Role", location_text="Hovedstaden", work_mode=WorkMode.ONSITE),
        # Genuine multi-location alternative keeps the row in area.
        obs(
            "fh-7",
            "Multi-location Engineer",
            location_text="Copenhagen / Stockholm",
            work_mode=WorkMode.ONSITE,
        ),
        # Candidate restriction naming Copenhagen is NOT a workplace.
        obs(
            "fh-8",
            "Restricted Engineer",
            work_mode=WorkMode.UNKNOWN,
            geography_text="Copenhagen, Denmark",
        ),
    ]
    lever_rows = [
        # ATS alternate workplace (allLocations) inside the area.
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
    ]
    # Stale higher-authority (tier 0) board occurrence + a fresh qualifying
    # aggregator occurrence merged onto ONE canonical vacancy through the
    # registered Ashby posting key: the discoverable headline must come from
    # the qualifying occurrence in both list and detail, while inspection
    # still shows the stale one with its status.
    board_rows = [
        obs(
            U1,
            "Stale Authority Title",
            employer_label="Teton AI",
            location_text="Berlin, Germany",
            work_mode=WorkMode.ONSITE,
            listing_url=f"https://jobs.ashbyhq.com/teton/{U1}",
        ),
    ]
    fresh_rows = [
        obs(
            "fh-9",
            "Fresh Qualifying Engineer",
            employer_label="Example ApS",
            location_text="Frederiksberg",
            work_mode=WorkMode.HYBRID,
            employment_type="Full-time",
            upstream_source="ashby",
            upstream_external_id=f"teton:{U1}",
        ),
    ]
    with session_factory() as session:
        apply_page(
            session, "freehire", ObservationPage(observations=freehire_rows), NOW, matching=MC
        )
        apply_page(
            session, "lever-acme", ObservationPage(observations=lever_rows), NOW, matching=MC
        )
        apply_page(
            session,
            "ashby-teton",
            ObservationPage(observations=board_rows),
            NOW,
            source_tier=0,
            matching=MC,
        )
        apply_page(session, "freehire", ObservationPage(observations=fresh_rows), NOW, matching=MC)
        # Age the tier-0 board occurrence: it stays retention-visible for
        # inspection but stops qualifying for the discovery feed.
        stale = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == U1)
        ).scalar_one()
        stale.last_observed_at = NOW - timedelta(days=30)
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


def test_false_municipality_matches_stay_out_of_local_in_both_orders(client, seeded) -> None:
    for order in ("newest", "relevance"):
        body = client.get("/jobs", params={"view": "local", "order": order, "limit": 100}).json()
        got = titles(body)
        assert "Street-name Engineer" not in got, order  # Lyngbyvej 20, Aarhus
        assert "Alaska Engineer" not in got, order  # New Copenhagen, Alaska
        assert "Near Role" not in got, order  # near phrasing
        assert "Region Role" not in got, order  # broad region
        assert "Restricted Engineer" not in got, order  # candidate restriction
        # Genuine in-area evidence stays in.
        assert {
            "Backend Developer",
            "Softwareudvikler",
            "Multi-location Engineer",
            "Backend Engineer",
            "Fresh Qualifying Engineer",
        } <= set(got), order
        assert body["total"] == 5


def test_false_matches_are_outside_area_in_summary_and_ranking(client, seeded) -> None:
    summary = client.get("/catalog/summary").json()
    # fh-3, fh-4 are supported outside-area workplaces; fh-5/fh-6/fh-8 unresolved.
    assert summary["local_discoverable_in_area"] == 4  # fh-1, fh-7, fh-9, lever a1
    assert summary["local_discoverable_in_area_mode_unknown"] == 1  # fh-2
    assert summary["local_discoverable_outside_area"] == 2  # fh-3, fh-4
    assert summary["local_discoverable_unresolved"] == 3  # fh-5, fh-6, fh-8
    body = client.get("/jobs", params={"order": "relevance", "limit": 100}).json()
    by_title = {i["title"]: i for i in body["items"]}

    def geo(t):
        return next(
            d["value"]
            for d in by_title[t]["relevance"]["dimensions"]
            if d["dimension"] == "geography"
        )

    assert geo("Street-name Engineer") == "local_outside"
    assert geo("Alaska Engineer") == "local_outside"
    assert geo("Near Role") == "local_unresolved"
    assert geo("Region Role") == "local_unresolved"
    assert geo("Multi-location Engineer") == "local_area"
    # The outside-area rows never reach plausible/strong under the profile.
    assert by_title["Street-name Engineer"]["relevance"]["suitability"] == "uncertain"
    assert by_title["Alaska Engineer"]["relevance"]["suitability"] == "uncertain"


def test_list_rows_carry_typed_workplace_verdict(client, seeded) -> None:
    body = client.get("/jobs", params={"limit": 100}).json()
    by_title = {i["title"]: i for i in body["items"]}
    w = by_title["Backend Developer"]["workplace"]
    assert w["verdict"] == "in_area"
    assert w["municipality"] in ("Copenhagen", "København")
    assert w["field"] == "location_text"
    assert w["source_key"] == "freehire"
    assert "Copenhagen" in w["evidence"]
    w = by_title["Street-name Engineer"]["workplace"]
    assert w["verdict"] == "outside_area"
    assert w["municipality"] is None
    w = by_title["Near Role"]["workplace"]
    assert w["verdict"] == "unresolved"
    # ATS alternate workplace verdict names the geography field + source.
    w = by_title["Backend Engineer"]["workplace"]
    assert w["verdict"] == "in_area"
    assert w["field"] == "geography_text"
    assert w["source_key"] == "lever-acme"


def test_presentation_list_matches_list_row_at_one_clock(client, seeded) -> None:
    for order in ("newest", "relevance"):
        listing = client.get("/jobs", params={"view": "local", "order": order, "limit": 100}).json()
        for entry in listing["items"]:
            detail = client.get(
                f"/jobs/{entry['id']}",
                params={"order": order, "presentation": "list"},
            ).json()
            for field in (
                "title",
                "employer_label",
                "location_text",
                "work_mode",
                "employment_type",
                "geography_text",
                "denmark_eligibility",
                "published_at",
                "expires_at",
                "workplace",
                "relevance",
                "availability",
                "occurrences",
            ):
                assert detail[field] == entry[field], (order, entry["title"], field)


def test_presentation_list_on_non_qualifying_row_returns_inspection_path(
    client, seeded, session_factory
) -> None:
    # Make fh-1's only occurrence stale: the vacancy leaves the discovery feed
    # but stays retained (inspectable).
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "fh-1")
        ).scalar_one()
        occ.last_observed_at = NOW - timedelta(days=30)
        vid = occ.vacancy_id
        session.commit()
    # It is out of the normal feed...
    body = client.get("/jobs", params={"limit": 100}).json()
    assert "Backend Developer" not in titles(body)
    # ...but a discoverable-list detail request returns a clear state with an
    # explicit retained-inspection path.
    resp = client.get(f"/jobs/{vid}", params={"presentation": "list"})
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert detail["error"] == "not_in_discovery_feed"
    assert "inspect" in detail["inspect_path"]
    # The legacy contract (no presentation) still serves the retained detail.
    legacy = client.get(f"/jobs/{vid}").json()
    assert legacy["title"] == "Backend Developer"
    assert legacy["availability"]["discoverable"] is False
    # And the explicit inspection path works, labelled with its scope.
    insp = client.get(f"/jobs/{vid}", params={"presentation": "inspect"}).json()
    assert insp["title"] == "Backend Developer"
    assert insp["availability"]["state"] == "stale"
    insp_rel = client.get(
        f"/jobs/{vid}",
        params={"presentation": "inspect", "order": "relevance", "availability": "inspect"},
    ).json()
    assert insp_rel["relevance"]["scope"] == "inspect"


def test_stale_higher_authority_occurrence_agrees_across_list_and_detail(
    client, seeded, session_factory
) -> None:
    # One vacancy owns the stale tier-0 board occurrence (Berlin) and the
    # fresh qualifying freehire occurrence (Frederiksberg).
    with session_factory() as session:
        stale = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == U1)
        ).scalar_one()
        vid = stale.vacancy_id
        fresh = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "fh-9")
        ).scalar_one()
        assert fresh.vacancy_id == vid  # merged onto one canonical vacancy
    for order in ("newest", "relevance"):
        listing = client.get("/jobs", params={"order": order, "limit": 100}).json()
        entry = next(i for i in listing["items"] if i["id"] == vid)
        # The discoverable headline comes from the FRESH QUALIFYING occurrence.
        assert entry["title"] == "Fresh Qualifying Engineer"
        assert entry["location_text"] == "Frederiksberg"
        assert entry["work_mode"] == "hybrid"
        assert entry["workplace"]["verdict"] == "in_area"
        assert entry["workplace"]["municipality"] == "Frederiksberg"
        detail = client.get(f"/jobs/{vid}", params={"order": order, "presentation": "list"}).json()
        for field in (
            "title",
            "location_text",
            "work_mode",
            "employment_type",
            "workplace",
            "availability",
            "occurrences",
            "relevance",
        ):
            assert detail[field] == entry[field], (order, field)
        # Links come from the qualifying occurrence only.
        assert {o["external_id"] for o in detail["occurrences"]} == {"fh-9"}
    # Inspection keeps the lawful stale occurrence, labelled with its status;
    # the legacy (no presentation) detail still shows all retained evidence.
    insp = client.get(f"/jobs/{vid}", params={"presentation": "inspect"}).json()
    assert {o["external_id"] for o in insp["occurrences"]} == {U1, "fh-9"}
    occs = {o["external_id"]: o for o in insp["occurrences"]}
    assert occs[U1]["availability"]["state"] == "stale"
    assert occs[U1]["location_text"] == "Berlin, Germany"
    legacy = client.get(f"/jobs/{vid}").json()
    assert {o["external_id"] for o in legacy["occurrences"]} == {U1, "fh-9"}
    # The legacy detail headline resolves from all retained occurrences (the
    # higher-authority stale one wins its fields) — the documented difference
    # between legacy inspection and the scoped list presentation.
    assert legacy["location_text"] == "Berlin, Germany"


def test_inspect_presentation_assesses_the_full_retention_visible_projection(
    client, seeded, session_factory
) -> None:
    # Codex review: with presentation=inspect (and availability omitted, i.e.
    # the discoverable default) the ranking evidence must be the FULL
    # retention-visible projection — the same one the headline and workplace
    # resolve from — not the qualifying-only projection. Otherwise the stale
    # higher-authority Berlin occurrence yields a Berlin headline alongside a
    # Frederiksberg ranking.
    with session_factory() as session:
        stale = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == U1)
        ).scalar_one()
        vid = stale.vacancy_id

    def geo_of(relevance: dict) -> str:
        return next(d["value"] for d in relevance["dimensions"] if d["dimension"] == "geography")

    insp = client.get(
        f"/jobs/{vid}", params={"presentation": "inspect", "order": "relevance"}
    ).json()
    assert insp["location_text"] == "Berlin, Germany"  # headline: all retained
    assert insp["workplace"]["verdict"] == "outside_area"
    assert insp["relevance"]["scope"] == "inspect"
    assert geo_of(insp["relevance"]) == "local_outside"  # same full projection
    # The list row (and its list-scoped detail) still assess the qualifying
    # projection only, at scope "discoverable".
    listing = client.get("/jobs", params={"order": "relevance", "limit": 100}).json()
    entry = next(i for i in listing["items"] if i["id"] == vid)
    assert entry["location_text"] == "Frederiksberg"
    assert entry["relevance"]["scope"] == "discoverable"
    assert geo_of(entry["relevance"]) == "local_area"
    listed = client.get(
        f"/jobs/{vid}", params={"order": "relevance", "presentation": "list"}
    ).json()
    assert listed["relevance"] == entry["relevance"]


def test_alias_and_content_free_handles_stay_resolvable_with_presentation(
    client, seeded, session_factory
) -> None:
    with session_factory() as session:
        vac = session.execute(
            select(Vacancy).where(Vacancy.title == "Backend Developer")
        ).scalar_one()
        alias = VacancyAlias(
            old_vacancy_id=999999,
            anchor_occurrence_id=None,
            current_vacancy_id=vac.id,
            state="resolvable",
            created_at=NOW,
        )
        session.add(alias)
        session.commit()
    resp = client.get("/jobs/999999", params={"presentation": "list"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["resolved_from"] == 999999
    assert body["title"] == "Backend Developer"
    assert body["workplace"]["verdict"] == "in_area"


def test_content_free_and_retention_suppressed_handles_with_presentation(
    client, seeded, session_factory
) -> None:
    # Retention-suppressed evidence (expired restricted-source occurrence)
    # leaves a content-free handle: it stays resolvable in every presentation,
    # carries no invented title and no workplace verdict, and is never 409.
    from roleradar.config import RetentionPolicy

    him_cfg = SourceConfig(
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
    app = create_app(
        session_factory,
        {**SOURCES, "himalayas": him_cfg},
        now=lambda: NOW,
        area_municipalities=AREA,
        profile=PROFILE,
    )
    c = TestClient(app)
    with session_factory() as session:
        apply_page(
            session,
            "himalayas",
            ObservationPage(
                observations=[
                    obs(
                        "https://himalayas.app/job/expired-1",
                        "Expired Restricted Role",
                        work_mode=WorkMode.REMOTE,
                        candidate_locations=["Worldwide"],
                        expires_at=NOW - timedelta(hours=1),
                        expires_at_precision="second",
                    )
                ]
            ),
            NOW,
            matching=MC,
        )
        session.commit()
        vid = (
            session.execute(select(Vacancy).where(Vacancy.title == "Expired Restricted Role"))
            .scalar_one()
            .id
        )
    # Not in any list (retention-suppressed in both modes).
    for params in ({"limit": 100}, {"availability": "inspect", "limit": 100}):
        assert "Expired Restricted Role" not in titles(c.get("/jobs", params=params).json())
    # presentation=list on the content-free handle: a resolvable explicit
    # unavailable result (200, not 409), no title, no workplace verdict.
    resp = c.get(f"/jobs/{vid}", params={"presentation": "list"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["state"] == "content_free"
    assert body["title"] is None
    assert body["workplace"] is None
    # Same for the explicit inspection presentation and the legacy contract.
    for params in (
        {"presentation": "inspect"},
        {"presentation": "list", "availability": "inspect"},
        {},
    ):
        r = c.get(f"/jobs/{vid}", params=params)
        assert r.status_code == 200
        assert r.json()["state"] == "content_free"


def test_legacy_detail_contract_unchanged(client, seeded) -> None:
    body = client.get("/jobs", params={"limit": 100}).json()
    # A single-occurrence row: legacy detail and list agree completely.
    entry = next(i for i in body["items"] if i["title"] == "Backend Developer")
    detail = client.get(f"/jobs/{entry['id']}").json()
    # Legacy detail still shows every retention-visible occurrence and carries
    # the workplace verdict too.
    assert detail["id"] == entry["id"]
    assert detail["workplace"] == entry["workplace"]
    assert len(detail["occurrences"]) == len(entry["occurrences"])
    # order=relevance without presentation keeps the qualifying-projection
    # explanation for discoverable rows (existing behavior preserved).
    rel_list = client.get("/jobs", params={"order": "relevance", "limit": 100}).json()
    for e in rel_list["items"]:
        d = client.get(f"/jobs/{e['id']}", params={"order": "relevance"}).json()
        assert d["relevance"] == e["relevance"]
