"""Deterministic geographic eligibility classifier tests + API integration.

The classifier reads ONLY explicit, provider-stated restrictions (candidate
locations, timezone restrictions). It never infers ineligibility from an
employer's office address, and conflicting evidence stays `unknown`.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.api.app import create_app
from roleradar.catalog.geo import (
    classify_eligibility,
    timezone_covers_denmark,
    token_covers_denmark,
)
from roleradar.catalog.service import apply_page
from roleradar.domain import DenmarkEligibility, ObservationPage, SourceObservation, WorkMode
from tests.conftest import make_source_config

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)


def occ(**kwargs) -> SourceObservation:
    kwargs.setdefault("title", "Role")
    return SourceObservation(external_id=kwargs.pop("external_id", "x"), **kwargs)


class FakeOcc:
    """Minimal occurrence-shaped object for the classifier (duck-typed)."""

    def __init__(self, source_key: str, candidate_locations=None, timezone_restrictions=None):
        self.source_key = source_key
        self.candidate_locations = candidate_locations
        self.timezone_restrictions = timezone_restrictions


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        ("Denmark", True),
        ("DK", True),
        ("Europe", True),
        ("EMEA", True),
        ("EEA", True),
        ("EU", True),
        ("Worldwide", True),
        ("Anywhere", True),
        ("Global", True),
        ("Europe, Middle East, Africa", True),
        ("US Only", False),
        ("Canada, UK, USA", False),
        ("Australia", False),
        ("United Kingdom", False),
    ],
)
def test_token_covers_denmark(token: str, expected: bool) -> None:
    assert token_covers_denmark(token) is expected


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        ("UTC+1", True),
        ("UTC+2", True),
        ("UTC+0 to UTC+2", True),
        ("UTC-8 to UTC+3", True),
        ("UTC-5", False),
        ("UTC-8 to UTC-2", False),
        ("not a timezone", False),
    ],
)
def test_timezone_covers_denmark(token: str, expected: bool) -> None:
    assert timezone_covers_denmark(token) is expected


def test_classifier_ineligible_from_explicit_location_restriction() -> None:
    decision, evidence = classify_eligibility(
        [FakeOcc("jobicy", candidate_locations=["Canada, UK, USA"])]
    )
    assert decision is DenmarkEligibility.INELIGIBLE
    assert evidence["basis"] == "explicit_source_restrictions"
    assert evidence["location_decision"] == "ineligible"


def test_classifier_eligible_when_restriction_covers_denmark() -> None:
    decision, _ = classify_eligibility([FakeOcc("himalayas", candidate_locations=["Europe"])])
    assert decision is DenmarkEligibility.ELIGIBLE
    # Empty locationRestrictions at Himalayas means worldwide.
    decision2, _ = classify_eligibility([FakeOcc("himalayas", candidate_locations=[])])
    assert decision2 is DenmarkEligibility.UNKNOWN  # empty list = no explicit evidence here


def test_classifier_timezone_restriction_can_exclude_denmark() -> None:
    decision, _ = classify_eligibility(
        [FakeOcc("himalayas", timezone_restrictions=["UTC-8 to UTC-2"])]
    )
    assert decision is DenmarkEligibility.INELIGIBLE


def test_classifier_conflicting_evidence_stays_unknown() -> None:
    decision, _ = classify_eligibility(
        [
            FakeOcc("himalayas", candidate_locations=["Europe"]),
            FakeOcc("jobicy", candidate_locations=["US Only"]),
        ]
    )
    assert decision is DenmarkEligibility.UNKNOWN
    # Location says eligible, timezone says not: conservative -> unknown.
    decision2, _ = classify_eligibility(
        [
            FakeOcc(
                "himalayas",
                candidate_locations=["Worldwide"],
                timezone_restrictions=["UTC-8 to UTC-2"],
            )
        ]
    )
    assert decision2 is DenmarkEligibility.UNKNOWN


def test_classifier_no_evidence_is_unknown() -> None:
    decision, evidence = classify_eligibility([FakeOcc("ashby-teton")])
    assert decision is DenmarkEligibility.UNKNOWN
    assert evidence["basis"] == "none"


@pytest.fixture()
def client(engine: Engine, session_factory: sessionmaker) -> TestClient:
    sources = {key: make_source_config(key) for key in ("freehire", "jobicy")}
    app = create_app(session_factory, sources, now=lambda: NOW)
    return TestClient(app)


@pytest.fixture()
def seeded(session_factory: sessionmaker) -> None:
    rows = [
        occ(
            external_id="j-1",
            title="Remote Python Developer",
            work_mode=WorkMode.REMOTE,
            candidate_locations=("Europe",),  # explicit: Denmark covered
        ),
        occ(
            external_id="j-2",
            title="US-only Backend Engineer",
            work_mode=WorkMode.REMOTE,
            candidate_locations=("US Only",),  # explicit: Denmark excluded
        ),
        occ(
            external_id="j-3",
            title="Unrestricted Remote Role",
            work_mode=WorkMode.REMOTE,  # no structured evidence
        ),
        occ(
            external_id="fh-1",
            title="Copenhagen Onsite Role",
            work_mode=WorkMode.ONSITE,
            location_text="Copenhagen, Denmark",
        ),
    ]
    with session_factory() as session:
        apply_page(session, "jobicy", ObservationPage(observations=rows[:3]), NOW)
        apply_page(session, "freehire", ObservationPage(observations=rows[3:]), NOW)
        session.commit()


def test_remote_view_excludes_explicitly_ineligible(client: TestClient, seeded) -> None:
    body = client.get("/jobs", params={"view": "remote"}).json()
    titles = {i["title"] for i in body["items"]}
    assert titles == {"Remote Python Developer", "Unrestricted Remote Role"}
    assert body["total"] == 2
    # The excluded vacancy stays inspectable in the All view with its label.
    all_body = client.get("/jobs", params={"view": "all"}).json()
    by_title = {i["title"]: i for i in all_body["items"]}
    assert by_title["US-only Backend Engineer"]["denmark_eligibility"] == "ineligible"
    assert by_title["Remote Python Developer"]["denmark_eligibility"] == "eligible"
    assert by_title["Unrestricted Remote Role"]["denmark_eligibility"] == "unknown"
    # Eligibility evidence is exposed for inspection.
    ev = by_title["US-only Backend Engineer"]["eligibility_evidence"]
    assert ev["location_decision"] == "ineligible"


def test_eligibility_filter_param(client: TestClient, seeded) -> None:
    assert client.get("/jobs", params={"eligibility": "ineligible"}).json()["total"] == 1
    assert client.get("/jobs", params={"eligibility": "eligible"}).json()["total"] == 1
    assert client.get("/jobs", params={"eligibility": "unknown"}).json()["total"] == 2
    assert client.get("/jobs", params={"eligibility": "banana"}).status_code == 422
    # Composes with work_mode.
    resp = client.get("/jobs", params={"eligibility": "ineligible", "work_mode": "remote"}).json()
    assert resp["total"] == 1
    resp = client.get("/jobs", params={"eligibility": "ineligible", "work_mode": "onsite"}).json()
    assert resp["total"] == 0


def test_summary_reports_by_eligibility(client: TestClient, seeded) -> None:
    body = client.get("/catalog/summary").json()
    assert body["by_eligibility"] == {"eligible": 1, "ineligible": 1, "unknown": 2}
    occ = client.get("/jobs", params={"eligibility": "ineligible"}).json()["items"][0][
        "occurrences"
    ][0]
    assert occ["candidate_locations"] == ["US Only"]
