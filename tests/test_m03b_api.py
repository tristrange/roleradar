"""M03B read-side correctness tests (ADR 0005 + M03B brief section 2).

The visible/qualifying projection is applied BEFORE filtering, counting,
distinct-ID pagination and source filtering: an expired, closed, missing,
unlisted or stale occurrence must not supply the normal discovery feed's
qualifying source, an advertised apply link, or its only qualifying search /
geographic evidence. Inspection mode is explicit and independent of the
geographic view. Canonical closure is covered with synthetic verified
evidence. One clock + one snapshot per request.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from roleradar.api.app import create_app
from roleradar.catalog.lifecycle import record_vacancy_closure_fact
from roleradar.catalog.planner import MatchingConfig
from roleradar.catalog.policies import restricted_sources, upsert_source_policies
from roleradar.catalog.retention import enforce_retention_for_all
from roleradar.catalog.service import apply_page
from roleradar.config import RetentionPolicy, SourceConfig
from roleradar.domain import ObservationPage, SourceObservation, WorkMode
from roleradar.models import ListingStatus, OccurrenceRemoval, SourceOccurrence, Vacancy
from tests.conftest import make_source_config, registry_mc

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
UUID1 = "11111111-1111-4111-8111-111111111111"


def ashby_cfg() -> SourceConfig:
    return SourceConfig(
        source_key="ashby-teton",
        enabled=True,
        base_url="https://ashby.test/posting-api/job-board",
        page_size=100,
        display_name="Ashby — Teton AI",
        site_url="https://jobs.ashbyhq.com/teton",
        scope={"snapshot": "complete_board"},
        kind="ashby",
        adapter={"board": "teton"},
        authority_tier=0,
    )


def freehire_cfg(tier: int = 1) -> SourceConfig:
    cfg = make_source_config("freehire")
    return SourceConfig(**{**cfg.__dict__, "authority_tier": tier})


def jobicy_cfg() -> SourceConfig:
    return make_source_config("jobicy")


def himalayas_cfg() -> SourceConfig:
    cfg = make_source_config("freehire")
    return SourceConfig(
        **{
            **cfg.__dict__,
            "source_key": "himalayas",
            "kind": "himalayas",
            "display_name": "Himalayas",
            "site_url": "https://himalayas.test",
            "base_url": "https://himalayas.test/api/search",
            "retention": RetentionPolicy(remove_expired=True),
        }
    )


def obs(external_id: str, title: str, **kwargs) -> SourceObservation:
    return SourceObservation(external_id=external_id, title=title, **kwargs)


def seed(
    session_factory: sessionmaker,
    source_key: str,
    observations,
    observed: datetime = NOW,
    tier: int = 1,
) -> None:
    with session_factory() as session:
        apply_page(
            session,
            source_key,
            ObservationPage(observations=list(observations)),
            observed,
            source_tier=tier,
            matching=registry_mc(hosts=frozenset({"freehire.test", "jobicy.test"})),
        )
        session.commit()


def get_occ(session_factory: sessionmaker, source_key: str, external_id: str) -> SourceOccurrence:
    with session_factory() as session:
        return session.execute(
            select(SourceOccurrence).where(
                SourceOccurrence.source_key == source_key,
                SourceOccurrence.external_id == external_id,
            )
        ).scalar_one()


def make_client(session_factory: sessionmaker, sources: dict[str, SourceConfig]) -> TestClient:
    app = create_app(session_factory, sources, now=lambda: NOW)
    return TestClient(app)


@pytest.fixture()
def matched_pair(session_factory: sessionmaker) -> dict[str, SourceConfig]:
    """One vacancy with an ashby-teton employer occurrence and a fresh
    freehire mirror (linked via the upstream board id)."""
    sources = {
        "freehire": freehire_cfg(),
        "jobicy": jobicy_cfg(),
        "ashby-teton": ashby_cfg(),
    }
    seed(
        session_factory,
        "ashby-teton",
        [
            obs(
                UUID1,
                "Employer Board Role",
                employer_label="Teton AI",
                work_mode=WorkMode.ONSITE,
                location_text="Copenhagen",
                listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}",
                apply_url=f"https://jobs.ashbyhq.com/teton/{UUID1}/application",
            )
        ],
        tier=0,
    )
    seed(
        session_factory,
        "freehire",
        [
            obs(
                "fh-mirror",
                "Mirror Secret Closed Title",
                employer_label="Teton AI",
                work_mode=WorkMode.ONSITE,
                location_text="Copenhagen",
                upstream_source="ashby",
                upstream_external_id=f"teton:{UUID1}",
                listing_url="https://freehire.test/go/fh-mirror",
                apply_url="https://freehire.test/api/v1/go/fh-mirror",
            )
        ],
        tier=1,
    )
    return sources


def test_closed_occurrence_cannot_supply_link_source_or_search(
    session_factory: sessionmaker, matched_pair: dict[str, SourceConfig]
) -> None:
    # Mark the freehire mirror listing-closed.
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(
                SourceOccurrence.source_key == "freehire",
                SourceOccurrence.external_id == "fh-mirror",
            )
        ).scalar_one()
        occ.last_status = ListingStatus.CLOSED
        occ.last_status_at = NOW - timedelta(hours=1)
        occ.status_evidence_at = NOW - timedelta(hours=1)
        session.commit()

    client = make_client(session_factory, matched_pair)
    # The vacancy is still discoverable via the fresh ashby occurrence...
    body = client.get("/jobs").json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item["availability"]["state"] == "active"
    # ...but the closed occurrence supplies nothing in the normal feed: no
    # apply link, no qualifying source, no search evidence from it.
    assert [o["source"]["key"] for o in item["occurrences"]] == ["ashby-teton"]
    assert all("freehire" not in (o["apply_url"] or "") for o in item["occurrences"])
    assert client.get("/jobs", params={"source": "freehire"}).json()["total"] == 0
    assert client.get("/jobs", params={"q": "Mirror Secret"}).json()["total"] == 0

    # Inspection mode shows both occurrences, labelled, and the closed
    # occurrence CAN be found there (retention permits; it is labelled
    # listing-level closed, never canonical closure).
    inspect = client.get("/jobs", params={"availability": "inspect"}).json()
    assert inspect["total"] == 1 and inspect["availability"] == "inspect"
    item = inspect["items"][0]
    by_key = {o["source"]["key"]: o for o in item["occurrences"]}
    assert set(by_key) == {"ashby-teton", "freehire"}
    assert by_key["freehire"]["availability"]["state"] == "provider_closed"
    assert by_key["freehire"]["availability"]["discoverable"] is False
    assert by_key["ashby-teton"]["availability"]["state"] == "observed"
    # In inspection the projection still resolves from the visible set (the
    # employer occurrence wins the title), so the closed mirror's title is not
    # search evidence there either; its source filter and labels remain.
    assert (
        client.get("/jobs", params={"availability": "inspect", "q": "Employer Board"}).json()[
            "total"
        ]
        == 1
    )
    assert (
        client.get("/jobs", params={"availability": "inspect", "source": "freehire"}).json()[
            "total"
        ]
        == 1
    )
    # Detail lookup carries the same labels.
    detail = client.get(f"/jobs/{item['id']}").json()
    assert detail["availability"]["state"] == "active"
    occ_avail = {o["source"]["key"]: o["availability"] for o in detail["occurrences"]}
    assert occ_avail["freehire"]["state"] == "provider_closed"


def test_single_closed_vacancy_is_searchable_only_in_inspection(
    session_factory: sessionmaker,
) -> None:
    sources = {"jobicy": jobicy_cfg()}
    seed(
        session_factory,
        "jobicy",
        [
            obs(
                "9001",
                "Only Closed Role",
                work_mode=WorkMode.REMOTE,
                listing_url="https://jobicy.test/jobs/9001",
                apply_url="https://jobicy.test/jobs/9001",
            )
        ],
    )
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "9001")
        ).scalar_one()
        occ.last_status = ListingStatus.CLOSED
        occ.last_status_at = NOW - timedelta(hours=1)
        occ.status_evidence_at = NOW - timedelta(hours=1)
        session.commit()
    client = make_client(session_factory, sources)
    # Normal discovery: entirely absent — it cannot supply apply link, source
    # or search evidence.
    assert client.get("/jobs").json()["total"] == 0
    assert client.get("/jobs", params={"q": "Only Closed"}).json()["total"] == 0
    assert client.get("/jobs", params={"source": "jobicy"}).json()["total"] == 0
    # Inspection: present, labelled, searchable by its own title, and its
    # apply link is shown with the listing-closed label (not canonical).
    inspect = client.get("/jobs", params={"availability": "inspect"}).json()
    assert inspect["total"] == 1
    assert (
        client.get("/jobs", params={"availability": "inspect", "q": "Only Closed"}).json()["total"]
        == 1
    )
    item = inspect["items"][0]
    assert item["availability"]["state"] == "provider_closed"
    assert item["occurrences"][0]["apply_url"] == "https://jobicy.test/jobs/9001"
    assert item["occurrences"][0]["availability"]["state"] == "provider_closed"


def test_provider_closure_does_not_suppress_independent_occurrence(
    session_factory: sessionmaker, matched_pair: dict[str, SourceConfig]
) -> None:
    """Provider-scoped closed listings never confirm canonical closure or
    suppress a still-eligible independent occurrence."""
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(
                SourceOccurrence.source_key == "ashby-teton",
                SourceOccurrence.external_id == UUID1,
            )
        ).scalar_one()
        occ.last_status = ListingStatus.CLOSED
        occ.last_status_at = NOW - timedelta(hours=1)
        occ.status_evidence_at = NOW - timedelta(hours=1)
        session.commit()
    client = make_client(session_factory, matched_pair)
    body = client.get("/jobs").json()
    # The freehire mirror is still fresh -> vacancy discoverable, and the
    # listing-level closure is NOT canonical closure.
    assert body["total"] == 1
    assert body["items"][0]["availability"]["state"] == "active"
    inspect = client.get("/jobs", params={"availability": "inspect"}).json()
    assert inspect["items"][0]["availability"]["state"] == "active"
    occ_avail = {o["source"]["key"]: o["availability"] for o in inspect["items"][0]["occurrences"]}
    assert occ_avail["ashby-teton"]["state"] == "provider_closed"


def test_board_omission_suppresses_mirror_only_discovery(
    session_factory: sessionmaker, matched_pair: dict[str, SourceConfig]
) -> None:
    # The employer-board occurrence is missing (validated board omission).
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(
                SourceOccurrence.source_key == "ashby-teton",
                SourceOccurrence.external_id == UUID1,
            )
        ).scalar_one()
        occ.missing_since = NOW - timedelta(hours=1)
        session.commit()
    client = make_client(session_factory, matched_pair)
    # Board omission suppresses discovery when the only alternative is the
    # mirror (aggregator, tier 1): the vacancy leaves the normal feed.
    assert client.get("/jobs").json()["total"] == 0
    inspect = client.get("/jobs", params={"availability": "inspect"}).json()
    assert inspect["total"] == 1
    assert inspect["items"][0]["availability"]["state"] == "missing"
    occ_avail = {o["source"]["key"]: o["availability"] for o in inspect["items"][0]["occurrences"]}
    assert occ_avail["ashby-teton"]["state"] == "missing"
    assert occ_avail["ashby-teton"]["recheck_due"] is True

    # Fresh, independently sourced EMPLOYER evidence (tier 0) keeps it
    # discoverable despite the board omission.
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(
                SourceOccurrence.source_key == "freehire",
                SourceOccurrence.external_id == "fh-mirror",
            )
        ).scalar_one()
        occ.authority_tier = 0  # employer-sourced evidence
        session.commit()
    client = make_client(session_factory, matched_pair)
    assert client.get("/jobs").json()["total"] == 1


def test_canonical_closure_synthetic_evidence(
    session_factory: sessionmaker,
) -> None:
    sources = {"freehire": freehire_cfg()}
    seed(
        session_factory,
        "freehire",
        [
            obs(
                "fh-1",
                "Synthetic Closure Role",
                work_mode=WorkMode.REMOTE,
                listing_url="https://ats.example.com/jobs/1",
            )
        ],
    )
    with session_factory() as session:
        vac = session.execute(select(Vacancy)).scalar_one()
        vac_id = vac.id
        # Stale the only occurrence so nothing qualifies.
        occ = session.execute(select(SourceOccurrence)).scalar_one()
        occ.last_observed_at = NOW - timedelta(days=8)
        # Fresh explicit authoritative closure about the underlying vacancy.
        record_vacancy_closure_fact(
            session,
            vacancy_id=vac_id,
            source_key="freehire",
            rule="synthetic_authoritative_closure",
            attested_at=NOW - timedelta(hours=1),
            received_at=NOW - timedelta(hours=1),
            now=NOW,
        )
        session.commit()
    client = make_client(session_factory, sources)
    assert client.get("/jobs").json()["total"] == 0
    inspect = client.get("/jobs", params={"availability": "inspect"}).json()
    assert inspect["items"][0]["availability"]["state"] == "canonical_closed"
    assert inspect["items"][0]["availability"]["discoverable"] is False

    # A conflicting fresh active occurrence turns closure into recheck.
    with session_factory() as session:
        occ = session.execute(select(SourceOccurrence)).scalar_one()
        occ.last_observed_at = NOW
        session.commit()
    inspect = client.get("/jobs", params={"availability": "inspect"}).json()
    assert inspect["items"][0]["availability"]["state"] == "recheck"
    assert inspect["items"][0]["availability"]["reason"] == "closure_conflicts_with_fresh_active"
    # The canonical projection is recheck (not discoverable), so the default
    # feed must withhold the vacancy even though a fresh active occurrence
    # exists — canonical discoverability gates the feed, not just occurrence
    # qualification.
    assert client.get("/jobs").json()["total"] == 0
    assert inspect["items"][0]["availability"]["discoverable"] is False

    # M03C correction: a confirmed canonical closure does NOT age out. Even a
    # closure fact far older than any former freshness limit keeps the vacancy
    # canonically closed while no newer applicable authority conflicts.
    with session_factory() as session:
        occ = session.execute(select(SourceOccurrence)).scalar_one()
        occ.last_observed_at = NOW - timedelta(days=8)
        from roleradar.models import VacancyClosureFact

        fact = session.execute(select(VacancyClosureFact)).scalar_one()
        fact.received_at = NOW - timedelta(days=30)
        session.commit()
    inspect = client.get("/jobs", params={"availability": "inspect"}).json()
    assert inspect["items"][0]["availability"]["state"] == "canonical_closed"

    # A FRESH verification older than the closure fact is superseded by the
    # newer closure authority: the vacancy stays canonically closed.
    with session_factory() as session:
        occ = session.execute(select(SourceOccurrence)).scalar_one()
        occ.last_observed_at = NOW - timedelta(hours=2)
        occ.last_status = ListingStatus.ACTIVE
        occ.last_status_at = NOW - timedelta(hours=2)
        occ.status_evidence_at = NOW - timedelta(hours=2)
        fact = session.execute(select(VacancyClosureFact)).scalar_one()
        fact.received_at = NOW - timedelta(hours=1)  # newer than the verification
        session.commit()
    inspect = client.get("/jobs", params={"availability": "inspect"}).json()
    assert inspect["items"][0]["availability"]["state"] == "canonical_closed"

    # Fresh active evidence NEWER than the closure fact is an explicit conflict
    # that requires recheck.
    with session_factory() as session:
        occ = session.execute(select(SourceOccurrence)).scalar_one()
        occ.last_observed_at = NOW - timedelta(minutes=30)
        occ.last_status = ListingStatus.ACTIVE
        occ.last_status_at = NOW - timedelta(minutes=30)
        occ.status_evidence_at = NOW - timedelta(minutes=30)  # newer than closure (NOW-1h)
        session.commit()
    inspect = client.get("/jobs", params={"availability": "inspect"}).json()
    assert inspect["items"][0]["availability"]["state"] == "recheck"
    assert inspect["items"][0]["availability"]["reason"] == "closure_conflicts_with_fresh_active"


def test_pagination_and_summary_are_availability_aware(
    session_factory: sessionmaker,
) -> None:
    sources = {"freehire": freehire_cfg(), "jobicy": jobicy_cfg()}
    seed(
        session_factory,
        "freehire",
        [
            obs(
                "fh-1",
                "Fresh One",
                work_mode=WorkMode.REMOTE,
                listing_url="https://ats.example.com/jobs/1",
                apply_url="https://ats.example.com/jobs/1",
            )
        ],
    )
    seed(
        session_factory,
        "freehire",
        [
            obs(
                "fh-2",
                "Fresh Two",
                work_mode=WorkMode.REMOTE,
                listing_url="https://ats.example.com/jobs/2",
                apply_url="https://ats.example.com/jobs/2",
            )
        ],
    )
    seed(
        session_factory,
        "jobicy",
        [
            obs(
                "9001",
                "Closed One",
                work_mode=WorkMode.REMOTE,
                listing_url="https://jobicy.test/jobs/9001",
            )
        ],
    )
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "9001")
        ).scalar_one()
        occ.last_status = ListingStatus.CLOSED
        occ.last_status_at = NOW - timedelta(hours=1)
        occ.status_evidence_at = NOW - timedelta(hours=1)
        session.commit()
    client = make_client(session_factory, sources)
    # Distinct-ID pagination AFTER availability filtering: total 2, not 3.
    page1 = client.get("/jobs", params={"limit": 1, "offset": 0}).json()
    page2 = client.get("/jobs", params={"limit": 1, "offset": 1}).json()
    assert page1["total"] == 2 and page2["total"] == 2
    assert page1["items"][0]["id"] != page2["items"][0]["id"]
    assert {i["title"] for i in (page1["items"] + page2["items"])} == {"Fresh One", "Fresh Two"}
    inspect = client.get("/jobs", params={"availability": "inspect", "limit": 10}).json()
    assert inspect["total"] == 3
    summary = client.get("/catalog/summary").json()
    assert summary["by_availability"].get("active") == 2
    assert summary["by_availability"].get("provider_closed") == 1
    assert summary["discoverable_vacancies"] == 2
    assert summary["availability_now"] == "2026-12-03T12:00:00Z"


def test_restricted_erasure_read_time_and_retention_survive_config_removal(
    session_factory: sessionmaker,
) -> None:
    sources = {"himalayas": himalayas_cfg()}
    secret_url = "https://himalayas.test/job/secret-1"
    seed(
        session_factory,
        "himalayas",
        [
            obs(
                secret_url,
                "Restricted Expired Role",
                work_mode=WorkMode.REMOTE,
                listing_url=secret_url,
                apply_url=secret_url,
                expires_at=NOW - timedelta(hours=1),
            )
        ],
        observed=NOW - timedelta(days=2),
    )
    with session_factory() as session:
        # Persist the active policy (as every writer pass does).
        upsert_source_policies(session, sources, NOW)
        session.commit()

    # The source is REMOVED from configuration: the durable policy store must
    # still hide the expired restricted occurrence at read time.
    client = make_client(session_factory, {})
    with session_factory() as session:
        assert restricted_sources(session, {}) == frozenset({"himalayas"})
    inspect = client.get("/jobs", params={"availability": "inspect"}).json()
    assert inspect["total"] == 0
    assert secret_url not in str(inspect)

    # ...and retention enforcement still purges it without any config entry.
    with session_factory() as session:
        reports = enforce_retention_for_all(session, {}, NOW, matching=MatchingConfig())
        session.commit()
    assert reports["himalayas"].removed == 1
    with session_factory() as session:
        assert session.execute(select(SourceOccurrence)).scalars().all() == []
        removals = session.execute(select(OccurrenceRemoval)).scalars().all()
        assert len(removals) == 1 and removals[0].source_key == "himalayas"
        assert secret_url not in str(removals[0].__dict__)
