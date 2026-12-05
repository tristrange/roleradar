"""M02B read-side filter tests: bounded q, work_mode, browsing views, summary.

Covers the GET /jobs extensions (q / work_mode / view) and GET
/catalog/summary. All data is synthetic, seeded through the catalog write path.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.api.app import create_app
from roleradar.catalog.service import apply_page
from roleradar.domain import ObservationPage, SourceObservation, WorkMode
from tests.conftest import make_source_config

NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
AREA = ["Copenhagen", "København"]


def obs(external_id: str, title: str, **kwargs) -> SourceObservation:
    return SourceObservation(external_id=external_id, title=title, **kwargs)


@pytest.fixture()
def client(engine: Engine, session_factory: sessionmaker) -> TestClient:
    sources = {key: make_source_config(key) for key in ("freehire", "jobicy")}
    app = create_app(session_factory, sources, now=lambda: NOW, area_municipalities=AREA)
    return TestClient(app)


@pytest.fixture()
def seeded(session_factory: sessionmaker) -> None:
    """Six synthetic vacancies across work modes, geographies and sources."""
    freehire_rows = [
        obs(
            "fh-1",
            "Backend Engineer",
            employer_label="Example ApS",
            location_text="Copenhagen, Denmark",
            work_mode=WorkMode.HYBRID,
            geography_text="Copenhagen, dk, eu",
            listing_url="https://ats.example.com/jobs/001",
            apply_url="https://freehire.test/go/fh-1",
            published_at=datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
            published_at_precision="second",
        ),
        obs(
            "fh-2",
            "Platform Engineer",
            employer_label="Example ApS",
            location_text="Berlin, Germany",
            work_mode=WorkMode.ONSITE,
            geography_text="Berlin, de",
            listing_url="https://ats.example.com/jobs/002",
            apply_url="https://freehire.test/go/fh-2",
        ),
        obs(
            "fh-3",
            "Senior % Platform Engineer",
            employer_label="Wildcard ApS",
            location_text="København",
            work_mode=WorkMode.ONSITE,
            listing_url="https://ats.example.com/jobs/003",
            apply_url="https://freehire.test/go/fh-3",
        ),
        obs(
            "fh-4",
            "Mystery Role",
            location_text=None,
            work_mode=WorkMode.UNKNOWN,
            listing_url="https://ats.example.com/jobs/004",
            apply_url="https://freehire.test/go/fh-4",
        ),
    ]
    jobicy_rows = [
        obs(
            "jc-1",
            "Remote Python Developer",
            employer_label="DataWorks",
            location_text="Europe",
            work_mode=WorkMode.REMOTE,
            geography_text="Europe; Denmark eligible per provider filter (unverified)",
            listing_url="https://jobicy.test/jobs/9001",
            apply_url="https://jobicy.test/jobs/9001",
        ),
        obs(
            "jc-2",
            "Backend Engineer",
            employer_label="DataWorks",
            location_text="Remote, UK only",
            work_mode=WorkMode.REMOTE,
            geography_text="United Kingdom",
            listing_url="https://jobicy.test/jobs/9002",
            apply_url="https://jobicy.test/jobs/9002",
        ),
    ]
    with session_factory() as session:
        apply_page(session, "freehire", ObservationPage(observations=freehire_rows), NOW)
        apply_page(session, "jobicy", ObservationPage(observations=jobicy_rows), NOW)
        session.commit()


def titles(client: TestClient, **params) -> tuple[list[str], int]:
    body = client.get("/jobs", params=params).json()
    return [item["title"] for item in body["items"]], body["total"]


def test_q_bounds_are_enforced(client: TestClient, seeded) -> None:
    assert client.get("/jobs", params={"q": ""}).status_code == 422
    assert client.get("/jobs", params={"q": "x" * 101}).status_code == 422
    resp = client.get("/jobs", params={"q": "x" * 100})
    assert resp.status_code == 200


def test_q_matches_case_insensitively_across_fields(client: TestClient, seeded) -> None:
    found, total = titles(client, q="backend engineer")
    assert total == 2 and set(found) == {"Backend Engineer"}
    # Employer label.
    assert titles(client, q="dataworks")[1] == 2
    # Location text.
    assert titles(client, q="BERLIN")[0] == ["Platform Engineer"]
    # Raw geography evidence.
    assert titles(client, q="united kingdom")[0] == ["Backend Engineer"]
    assert titles(client, q="copenhagen")[1] == 1  # location text; geography has it too
    assert titles(client, q="no-such-thing")[1] == 0


def test_q_escapes_like_wildcards(client: TestClient, seeded) -> None:
    # "%" must match only literal percent signs, not act as a wildcard.
    found, total = titles(client, q="%")
    assert total == 1 and found == ["Senior % Platform Engineer"]
    # "_" must not match arbitrary single characters.
    assert titles(client, q="_")[1] == 0
    assert titles(client, q="københavn")[0] == ["Senior % Platform Engineer"]


def test_work_mode_filter_and_invalid_value(client: TestClient, seeded) -> None:
    found, total = titles(client, work_mode="remote")
    assert total == 2 and all("Remote" in t or t == "Backend Engineer" for t in found)
    assert titles(client, work_mode="onsite")[1] == 2
    assert titles(client, work_mode="hybrid")[1] == 1
    assert titles(client, work_mode="unknown")[1] == 1
    assert client.get("/jobs", params={"work_mode": "banana"}).status_code == 422


def test_view_local_requires_area_match_not_just_work_mode(client: TestClient, seeded) -> None:
    found, total = titles(client, view="local")
    # Berlin onsite and remote rows are NOT local despite their work mode;
    # unresolved-location rows stay out of local but remain in all.
    assert total == 2
    assert set(found) == {"Backend Engineer", "Senior % Platform Engineer"}


def test_view_remote_and_all_and_invalid(client: TestClient, seeded) -> None:
    found, total = titles(client, view="remote")
    assert total == 2 and set(found) == {"Remote Python Developer", "Backend Engineer"}
    assert titles(client, view="all")[1] == 6
    assert titles(client)[1] == 6  # no view param = unfiltered catalog
    assert client.get("/jobs", params={"view": "banana"}).status_code == 422


def test_view_combines_with_work_mode_source_q_and_pagination(client: TestClient, seeded) -> None:
    # view=local + work_mode=onsite narrows within the local view.
    found, total = titles(client, view="local", work_mode="onsite")
    assert total == 1 and found == ["Senior % Platform Engineer"]
    # source + q + view + pagination keep a consistent total.
    resp = client.get(
        "/jobs", params={"source": "freehire", "q": "engineer", "limit": 1, "offset": 0}
    ).json()
    assert resp["total"] == 3  # fh-1, fh-2, fh-3 all match "engineer"
    assert len(resp["items"]) == 1
    page2 = client.get(
        "/jobs", params={"source": "freehire", "q": "engineer", "limit": 1, "offset": 2}
    ).json()
    ids = [resp["items"][0]["id"], page2["items"][0]["id"]]
    assert ids[0] > ids[1]  # stable id desc across pages
    # Remote view restricted to one source.
    found, total = titles(client, view="remote", source="jobicy")
    assert total == 2
    found, total = titles(client, view="remote", source="freehire")
    assert total == 0
    # Bounded limit/offset still enforced alongside the new filters.
    assert client.get("/jobs", params={"q": "e", "limit": 0}).status_code == 422
    assert client.get("/jobs", params={"q": "e", "offset": -1}).status_code == 422


def test_catalog_summary_counts(client: TestClient, seeded) -> None:
    resp = client.get("/catalog/summary")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total_vacancies"] == 6
    assert body["total_occurrences"] == 6
    assert body["by_work_mode"] == {"hybrid": 1, "onsite": 2, "remote": 2, "unknown": 1}
    by_source = {s["key"]: s for s in body["by_source"]}
    assert by_source["freehire"]["occurrences"] == 4
    assert by_source["freehire"]["name"] == "Freehire"
    assert by_source["freehire"]["url"] == "https://freehire.test"
    assert by_source["jobicy"]["occurrences"] == 2
    assert body["area_municipalities"] == AREA
    # M06A.1: local counts derive from the discoverable population via the
    # shared workplace assessment. fh-1/fh-3 are in area; fh-2 (Berlin onsite)
    # is supported outside-area workplace evidence; fh-4 (unknown mode, no
    # workplace evidence) is unresolved.
    assert body["local_discoverable_in_area"] == 2
    assert body["local_discoverable_in_area_mode_unknown"] == 0
    assert body["local_discoverable_outside_area"] == 1
    assert body["local_discoverable_unresolved"] == 1


def test_catalog_summary_empty(client: TestClient) -> None:
    body = client.get("/catalog/summary").json()
    assert body["total_vacancies"] == 0
    assert body["by_source"] == []
    assert body["local_discoverable_unresolved"] == 0
    assert body["local_discoverable_in_area"] == 0


def test_static_mount_serves_frontend_but_not_api_routes(
    engine: Engine, session_factory: sessionmaker, tmp_path
) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html><body>roleradar ui</body></html>")
    (dist / "assets").mkdir()
    (dist / "assets" / "app.js").write_text("// built asset")
    sources = {key: make_source_config(key) for key in ("freehire",)}
    app = create_app(
        session_factory, sources, now=lambda: NOW, area_municipalities=AREA, static_dir=dist
    )
    client = TestClient(app)
    assert client.get("/").status_code == 200
    assert "roleradar ui" in client.get("/").text
    assert client.get("/assets/app.js").status_code == 200
    # API routes keep precedence over the SPA catch-all.
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/jobs").json()["items"] == []


def test_empty_area_list_is_valid_and_matches_nothing(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    # An explicitly empty [area] municipalities list is accepted by config and
    # must yield an empty local view (SQL boolean literal), not a 500.
    sources = {key: make_source_config(key) for key in ("freehire", "jobicy")}
    empty_client = TestClient(
        create_app(session_factory, sources, now=lambda: NOW, area_municipalities=[])
    )
    resp = empty_client.get("/jobs", params={"view": "local"})
    assert resp.status_code == 200
    assert resp.json()["total"] == 0
    summary = empty_client.get("/catalog/summary")
    assert summary.status_code == 200
    body = summary.json()
    assert body["area_municipalities"] == []
    # With an empty area list nothing matches: rows WITH supported workplace
    # evidence are outside-area, only evidence-less rows are unresolved.
    assert body["local_discoverable_unresolved"] == 1  # fh-4 (no workplace evidence)
    assert body["local_discoverable_in_area"] == 0
    assert body["local_discoverable_outside_area"] == 3  # fh-1, fh-2, fh-3
    # The all view is unaffected.
    assert empty_client.get("/jobs", params={"view": "all"}).json()["total"] == 6


def test_summary_distinguishes_outside_area_from_unresolved_location(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    # Add one onsite row with NO location evidence at all (genuinely unresolved).
    with session_factory() as session:
        apply_page(
            session,
            "freehire",
            ObservationPage(
                observations=[
                    obs(
                        "fh-9",
                        "Field Engineer",
                        work_mode=WorkMode.ONSITE,
                        location_text=None,
                        listing_url="https://ats.example.com/jobs/009",
                    )
                ]
            ),
            NOW,
        )
        session.commit()
    sources = {key: make_source_config(key) for key in ("freehire", "jobicy")}
    client = TestClient(
        create_app(session_factory, sources, now=lambda: NOW, area_municipalities=AREA)
    )
    body = client.get("/catalog/summary").json()
    # fh-2 (Berlin) is supported outside-area workplace evidence; fh-4 (unknown
    # mode, no location) and fh-9 (onsite, no location) are genuinely unresolved.
    assert body["local_discoverable_outside_area"] == 1
    assert body["local_discoverable_unresolved"] == 2
    assert body["local_discoverable_in_area"] == 2


def test_area_list_is_configurable(engine: Engine, session_factory: sessionmaker, seeded) -> None:
    # The same catalog yields a different local view under a different area list.
    sources = {key: make_source_config(key) for key in ("freehire", "jobicy")}
    berlin_client = TestClient(
        create_app(session_factory, sources, now=lambda: NOW, area_municipalities=["Berlin"])
    )
    resp = berlin_client.get("/jobs", params={"view": "local"}).json()
    assert resp["total"] == 1
    assert resp["items"][0]["title"] == "Platform Engineer"
    summary = berlin_client.get("/catalog/summary").json()
    assert summary["area_municipalities"] == ["Berlin"]
    # Under the Berlin area list, fh-2 is in area; the Copenhagen rows carry
    # supported workplace evidence and are outside; fh-4 stays unresolved.
    assert summary["local_discoverable_in_area"] == 1
    assert summary["local_discoverable_outside_area"] == 2
    assert summary["local_discoverable_unresolved"] == 1
