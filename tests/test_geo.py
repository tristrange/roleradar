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
    item_covers_denmark,
    location_vote,
    timezone_covers_denmark,
)
from roleradar.catalog.service import apply_page
from roleradar.domain import DenmarkEligibility, ObservationPage, SourceObservation, WorkMode
from tests.conftest import make_source_config

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)


def occ(**kwargs) -> SourceObservation:
    kwargs.setdefault("title", "Role")
    external_id = kwargs.pop("external_id", "x")
    # Default eligible link per occurrence (M03C: linkless vacancies leave the
    # normal discovery feed); unique per external_id so no accidental matches.
    link = f"https://ats.example.com/jobs/{external_id}"
    kwargs.setdefault("listing_url", link)
    kwargs.setdefault("apply_url", link)
    return SourceObservation(external_id=external_id, **kwargs)


class FakeOcc:
    """Minimal occurrence-shaped object for the classifier (duck-typed)."""

    def __init__(self, source_key: str, candidate_locations=None, timezone_restrictions=None):
        self.source_key = source_key
        self.candidate_locations = candidate_locations
        self.timezone_restrictions = timezone_restrictions


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        ("Denmark", True),
        ("DK", True),
        ("Europe", True),
        ("EMEA", True),
        ("EEA", True),
        ("EU", True),
        ("Worldwide", True),
        ("Anywhere in the World", True),
        ("Global", True),
        ("US Only", False),
        ("USA", False),
        ("Canada", False),
        ("Australia", False),
        ("United Kingdom", False),
        ("United States", False),
        ("United States of America", False),
        ("🇺🇸 United States of America", False),  # WWR country-element shape
        # Qualified or unrecognized phrases must NOT count as evidence:
        ("Anywhere in the US", None),  # cover phrase qualified by a non-DK place
        ("Toronto", None),  # a city is not a reliable exclusion signal
        ("Copenhagen", None),
        ("Flexible", None),
    ],
)
def test_item_covers_denmark_three_states(item: str, expected: bool | None) -> None:
    assert item_covers_denmark(item) is expected


@pytest.mark.parametrize(
    ("restrictions", "expected_vote"),
    [
        (["Denmark, Sweden"], "eligible"),  # alternatives split; Denmark named
        (["Copenhagen, Denmark"], "eligible"),
        (["Canada, UK, USA"], "ineligible"),  # recognized exclusions only
        (["Worldwide"], "eligible"),
        (["Anywhere in the US"], "unknown"),  # unreliable -> unknown, not eligible
        (["Toronto"], "unknown"),
        (["US Only"], "ineligible"),
        (["United States"], "ineligible"),
        (["United States", "Canada"], "ineligible"),
        (["Europe", "US Only"], "eligible"),  # OR alternatives: Europe permits DK
    ],
)
def test_location_vote_splits_items_and_keeps_unknown(
    restrictions: list[str], expected_vote: str
) -> None:
    vote, details = location_vote(restrictions)
    assert vote == expected_vote
    assert details  # per-item evidence recorded


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        ("UTC+1", True),
        ("UTC+2", True),
        ("UTC+0 to UTC+2", True),
        ("UTC-8 to UTC+3", True),
        ("UTC-5", False),
        ("UTC-8 to UTC-2", False),
        ("not a timezone", None),
    ],
)
def test_timezone_covers_denmark(token: str, expected: bool | None) -> None:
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


def test_classifier_qualified_worldwide_phrase_stays_unknown() -> None:
    # "Anywhere in the US" must not be treated as Denmark-covering.
    decision, evidence = classify_eligibility(
        [FakeOcc("remoteok", candidate_locations=["Anywhere in the US"])]
    )
    assert decision is DenmarkEligibility.UNKNOWN
    assert evidence["location_decision"] is None  # no interpretable vote


def test_classifier_denmark_in_alternatives_is_eligible() -> None:
    decision, _ = classify_eligibility(
        [FakeOcc("remotive", candidate_locations=["Denmark, Sweden"])]
    )
    assert decision is DenmarkEligibility.ELIGIBLE


def test_classifier_unrecognized_restriction_is_unknown_not_ineligible() -> None:
    decision, _ = classify_eligibility([FakeOcc("remoteok", candidate_locations=["Toronto"])])
    assert decision is DenmarkEligibility.UNKNOWN


def test_classifier_conflicting_evidence_stays_unknown() -> None:
    decision, _ = classify_eligibility(
        [
            FakeOcc("himalayas", candidate_locations=["Europe"]),
            FakeOcc("jobicy", candidate_locations=["US Only"]),
        ]
    )
    assert decision is DenmarkEligibility.UNKNOWN


def test_classifier_broad_geography_with_restrictive_timezone_is_ineligible() -> None:
    """M02D correction: independent mandatory restrictions combine conjunctively.
    "Worldwide" locations + a mandatory UTC-8..-2 timezone cannot be performed
    from Denmark (UTC+1/+2), so the vacancy is ineligible — not unknown."""
    decision, evidence = classify_eligibility(
        [
            FakeOcc(
                "himalayas",
                candidate_locations=["Worldwide"],
                timezone_restrictions=["UTC-8 to UTC-2"],
            )
        ]
    )
    assert decision is DenmarkEligibility.INELIGIBLE
    assert evidence["location_decision"] == "eligible"
    assert evidence["timezone_decision"] == "ineligible"


def test_classifier_broad_geography_with_dk_timezone_is_eligible() -> None:
    decision, _ = classify_eligibility(
        [
            FakeOcc(
                "himalayas",
                candidate_locations=["Worldwide"],
                timezone_restrictions=["UTC+0 to UTC+3"],
            )
        ]
    )
    assert decision is DenmarkEligibility.ELIGIBLE


# ---------------------------------------------------------------------------
# M02D adversarial regression cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        # The mere presence of "Denmark" is NOT proof Denmark is permitted:
        ("Worldwide except Denmark", False),
        ("Worldwide excluding Denmark", False),
        ("Denmark not supported", False),
        ("Denmark unavailable", False),
        ("Denmark excluded", False),
        ("Not Denmark", False),
        ("No Denmark", False),
        # ... while plain Denmark mentions still permit it:
        ("Denmark", True),
        ("Only Denmark", True),
        ("Denmark or Sweden", True),
        # A negation about ANOTHER place must not exclude Denmark (PR #6):
        ("Denmark (not Copenhagen)", True),
        ("Denmark or Sweden (excluding Norway)", True),
        # Cover phrase narrowed by a recognized non-DK geography stays unknown:
        ("Europe excluding Norway", None),
    ],
)
def test_item_covers_denmark_denmark_negation(item: str, expected: bool | None) -> None:
    assert item_covers_denmark(item) is expected


@pytest.mark.parametrize(
    ("restrictions", "expected_vote"),
    [
        (["Worldwide except Denmark"], "ineligible"),
        (["Denmark not supported"], "ineligible"),
        # Mixed recognized exclusion + unrecognized alternative: the unknown
        # alternative must not silently become a confirmed exclusion.
        (["USA, Copenhagen"], "unknown"),
        (["US Only, Flexible"], "unknown"),
        # Recognized exclusions only still exclude:
        (["USA, UK"], "ineligible"),
        # A permitting alternative wins over excluding siblings (OR):
        (["USA, Denmark"], "eligible"),
    ],
)
def test_location_vote_mixed_alternatives(restrictions: list[str], expected_vote: str) -> None:
    vote, _ = location_vote(restrictions)
    assert vote == expected_vote


def test_classifier_worldwide_except_denmark_is_ineligible() -> None:
    decision, evidence = classify_eligibility(
        [FakeOcc("remoteok", candidate_locations=["Worldwide except Denmark"])]
    )
    assert decision is DenmarkEligibility.INELIGIBLE
    assert evidence["location_decision"] == "ineligible"


def test_classifier_mixed_recognized_and_unrecognized_is_unknown() -> None:
    decision, _ = classify_eligibility([FakeOcc("jobicy", candidate_locations=["USA, Copenhagen"])])
    assert decision is DenmarkEligibility.UNKNOWN


def test_classifier_denmark_not_supported_is_ineligible() -> None:
    decision, _ = classify_eligibility(
        [FakeOcc("himalayas", candidate_locations=["Denmark not supported"])]
    )
    assert decision is DenmarkEligibility.INELIGIBLE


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
