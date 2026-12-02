"""Read API tests: routes, pagination, attribution, nullable timestamps, errors."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.api.app import create_app
from roleradar.catalog.service import apply_page
from roleradar.domain import ObservationPage, SourceObservation, WorkMode
from roleradar.models import IngestionRun, RunOutcome, RunStatus
from tests.conftest import make_source_config

NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)


def observation(external_id: str, title: str = "Role", **kwargs) -> SourceObservation:
    return SourceObservation(external_id=external_id, title=title, **kwargs)


@pytest.fixture()
def client(engine: Engine, session_factory: sessionmaker) -> TestClient:
    sources = {key: make_source_config(key) for key in ("freehire", "jobicy")}
    app = create_app(session_factory, sources, now=lambda: NOW)
    return TestClient(app)


@pytest.fixture()
def seeded(session_factory: sessionmaker) -> None:
    with session_factory() as session:
        page = ObservationPage(
            observations=[
                observation(
                    "fh-1",
                    "Backend Engineer",
                    employer_label="Example ApS",
                    location_text="Copenhagen",
                    work_mode=WorkMode.HYBRID,
                    employment_type="Full-time",
                    geography_text="Copenhagen, dk, eu",
                    upstream_source="comeet",
                    upstream_external_id="exampleaps/001",
                    listing_url="https://ats.example.com/jobs/001",
                    apply_url="https://freehire.me/api/v1/go/fh-1",
                    published_at=datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
                    published_at_precision="second",
                ),
                observation(
                    "jc-1",
                    "Remote Python Developer",
                    employer_label="DataWorks",
                    location_text="Europe",
                    work_mode=WorkMode.REMOTE,
                    employment_type="Full-Time",
                    geography_text="Europe",
                    listing_url="https://jobicy.example.com/jobs/9001",
                    apply_url="https://jobicy.example.com/jobs/9001",
                    published_at=datetime(2026, 12, 1, 9, 0, tzinfo=UTC),
                    published_at_precision="second",
                    expires_at=datetime(2026, 11, 1, 0, 0, tzinfo=UTC),  # elapsed
                    expires_at_precision="second",
                ),
            ]
        )
        apply_page(session, "freehire", ObservationPage(observations=page.observations[:1]), NOW)
        apply_page(session, "jobicy", ObservationPage(observations=page.observations[1:]), NOW)
        run = IngestionRun(
            source_key="freehire",
            scope={"params": {"cities": "Copenhagen"}},
            status=RunStatus.FINISHED,
            outcome=RunOutcome.COMPLETED,
            stop_reason="exhausted",
            started_at=NOW - timedelta(seconds=3),
            finished_at=NOW,
            elapsed_ms=3000,
            max_pages=2,
            page_size=5,
            pages_committed=2,
            rows_seen=5,
            rows_rejected=0,
            rows_inserted=5,
            rows_updated=0,
            retry_count=0,
            failure_summary=None,
        )
        session.add(run)
        session.commit()


def test_health(client: TestClient) -> None:
    assert client.get("/health").json() == {"status": "ok"}


def test_list_jobs_returns_paged_attributed_results(client: TestClient, seeded) -> None:
    resp = client.get("/jobs", params={"limit": 10, "offset": 0})
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 2
    assert len(body["items"]) == 2
    # Stable ordering: newest id first.
    assert [item["id"] for item in body["items"]] == sorted(
        (i["id"] for i in body["items"]), reverse=True
    )
    job = body["items"][0]
    assert job["work_mode"] in {"remote", "hybrid", "onsite", "unknown"}
    assert job["denmark_eligibility"] == "unknown"  # separate fact, unknown in M01
    assert job["geography_text"]  # raw evidence preserved
    occ = job["occurrences"][0]
    assert occ["source"]["name"] in {"Freehire", "Jobicy"}  # provider credit as data
    assert occ["source"]["url"].startswith("https://")
    assert occ["listing_url"].startswith("https://")
    assert occ["apply_url"].startswith("https://")
    assert occ["last_verified_at"] is None  # no verification in M01


def test_provider_expiry_elapsed_is_distinct_from_observation(client: TestClient, seeded) -> None:
    body = client.get("/jobs").json()
    by_title = {item["title"]: item for item in body["items"]}
    expired = by_title["Remote Python Developer"]
    fresh = by_title["Backend Engineer"]
    assert expired["provider_expiry_elapsed"] is True
    assert expired["expires_at"] is not None
    assert fresh["provider_expiry_elapsed"] is False  # no expiry observed
    assert fresh["expires_at"] is None
    # An observed row still carries its observation times.
    occ = expired["occurrences"][0]
    assert occ["first_observed_at"] is not None
    assert occ["last_observed_at"] is not None


def test_source_filter(client: TestClient, seeded) -> None:
    freehire = client.get("/jobs", params={"source": "freehire"}).json()
    jobicy = client.get("/jobs", params={"source": "jobicy"}).json()
    assert (
        freehire["total"] == 1
        and freehire["items"][0]["occurrences"][0]["source"]["key"] == "freehire"
    )
    assert (
        jobicy["total"] == 1 and jobicy["items"][0]["occurrences"][0]["source"]["key"] == "jobicy"
    )


def test_pagination_bounds(client: TestClient, seeded) -> None:
    assert client.get("/jobs", params={"limit": 1, "offset": 1}).json()["total"] == 2
    assert client.get("/jobs", params={"limit": 0}).status_code == 422
    assert client.get("/jobs", params={"limit": 101}).status_code == 422
    assert client.get("/jobs", params={"offset": -1}).status_code == 422


def test_get_job_and_unknown_id(client: TestClient, seeded) -> None:
    listing = client.get("/jobs").json()
    job_id = listing["items"][0]["id"]
    resp = client.get(f"/jobs/{job_id}")
    assert resp.status_code == 200
    assert resp.json()["id"] == job_id
    assert client.get("/jobs/999999").status_code == 404


def test_ingestion_runs_route(client: TestClient, seeded) -> None:
    resp = client.get("/ingestion-runs")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    run = body["items"][0]
    assert run["source_key"] == "freehire"
    assert run["outcome"] == "completed"
    assert run["stop_reason"] == "exhausted"
    assert run["pages_committed"] == 2 and run["rows_inserted"] == 5
    assert run["scope"]["params"]["cities"] == "Copenhagen"
    filtered = client.get("/ingestion-runs", params={"source": "jobicy"}).json()
    assert filtered["total"] == 0
    assert client.get("/ingestion-runs", params={"limit": 1000}).status_code == 422


def test_empty_database_returns_empty_lists(client: TestClient) -> None:
    assert client.get("/jobs").json()["items"] == []
    assert client.get("/ingestion-runs").json()["items"] == []
