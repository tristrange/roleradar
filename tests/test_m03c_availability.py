"""M03C focused availability corrections (ADR 0005 + M03 brief reopening/conflict
requirements). Regression tests for the four reviewed findings:

1. Closed listings ARE selected by `select_recheck_due_ids()` when they are
   relevant reopening candidates — a previously closed listing that reappeared
   in discovery (sighting newer than the closure evidence) is due for a
   bounded, provider-compliant recheck inside the source's own pass. A feed
   sighting alone never reopens it; the explicit status check decides.
2. An aged active verification falls back to observed ONLY when the applicable
   sighting is at least as new as the verification evidence AND fresh.
3. A confirmed canonical closure does not disappear because its evidence ages;
   only fresh active evidence NEWER than the closure conflicts (recheck).
4. Linkless vacancies do not appear in normal discovery (actionable feed) but
   stay inspectable, labelled `no_link`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from roleradar.api.app import create_app
from roleradar.catalog.availability import (
    OccurrenceAvailabilityState,
    VacancyAvailabilityState,
    occurrence_availability,
    vacancy_availability,
)
from roleradar.catalog.lifecycle import (
    apply_status_batch,
    count_recheck_due,
    select_recheck_due_ids,
)
from roleradar.catalog.planner import MatchingConfig
from roleradar.catalog.service import apply_page
from roleradar.config import AvailabilitySettings, SourceConfig
from roleradar.domain import ObservationPage, SourceObservation, StatusBatch, StatusResult, WorkMode
from roleradar.models import ListingStatus, SourceOccurrence, Vacancy
from tests.conftest import make_source_config

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
SETTINGS = AvailabilitySettings(has_status_route=True)  # 24h verification, 7d observation


def jobicy_cfg() -> SourceConfig:
    return make_source_config("jobicy")


def seed(session_factory: sessionmaker, ids: list[str], observed: datetime = NOW) -> None:
    with session_factory() as session:
        apply_page(
            session,
            "jobicy",
            ObservationPage(
                observations=[
                    SourceObservation(
                        external_id=i,
                        title=f"Role {i}",
                        work_mode=WorkMode.REMOTE,
                        listing_url=f"https://jobicy.test/jobs/{i}",
                        apply_url=f"https://jobicy.test/jobs/{i}",
                    )
                    for i in ids
                ]
            ),
            observed,
        )
        session.commit()


def get_occs(session_factory: sessionmaker) -> dict[str, SourceOccurrence]:
    with session_factory() as session:
        return {o.external_id: o for o in session.execute(select(SourceOccurrence)).scalars().all()}


def set_status(session_factory: sessionmaker, ext: str, status: str, evidence: datetime) -> None:
    with session_factory() as session:
        batch = StatusBatch(
            results=(
                StatusResult(
                    external_id=ext, status=status, response_at=evidence, cache_age_seconds=None
                ),  # type: ignore[arg-type]
            )
        )
        apply_status_batch(session, "jobicy", batch, evidence, NOW)
        session.commit()


def test_closed_listing_reappearing_in_discovery_is_a_recheck_candidate(
    session_factory: sessionmaker,
) -> None:
    """Bounded, provider-compliant recheck policy for reopening candidates."""
    seed(session_factory, ["9001", "9002", "9003"], observed=NOW - timedelta(hours=3))
    closure = NOW - timedelta(hours=2)
    # 9001: closed, never re-observed since (last_observed < closure evidence).
    set_status(session_factory, "9001", "closed", closure)
    # 9002: closed, then reappeared in discovery (sighting newer than closure).
    set_status(session_factory, "9002", "closed", closure)
    with session_factory() as session:
        apply_page(
            session,
            "jobicy",
            ObservationPage(
                observations=[
                    SourceObservation(
                        external_id="9002",
                        title="Role 9002",
                        work_mode=WorkMode.REMOTE,
                        listing_url="https://jobicy.test/jobs/9002",
                    )
                ]
            ),
            NOW - timedelta(hours=1),  # reappeared after the closure evidence
        )
        session.commit()
    # 9003: closed later; its only sighting is OLDER than the closure evidence.
    set_status(session_factory, "9003", "closed", NOW - timedelta(minutes=30))

    with session_factory() as session:
        due = select_recheck_due_ids(session, "jobicy", 10, NOW, SETTINGS)
        # 9002 is a reopening candidate (reappeared after closure); 9001/9003
        # are closed without a newer sighting and stay out; never-attempted
        # numeric IDs would also be due.
        assert "9002" in due
        assert "9001" not in due and "9003" not in due
        assert count_recheck_due(session, "jobicy", NOW, SETTINGS) == len(due)
        # The policy stays bounded: the batch limit caps the selection.
        seed(session_factory, ["9004"])
        limited = select_recheck_due_ids(session, "jobicy", 1, NOW, SETTINGS)
        assert len(limited) == 1

    # A fresh explicit active result for the reopened listing reopens it
    # (listing level); the feed sighting alone did not.
    occ = get_occs(session_factory)["9002"]
    assert occ.last_status == ListingStatus.CLOSED  # sighting alone did not reopen
    set_status(session_factory, "9002", "active", NOW - timedelta(minutes=10))
    assert get_occs(session_factory)["9002"].last_status == ListingStatus.ACTIVE


def test_aged_active_fallback_requires_evidence_ordering_and_freshness(
    session_factory: sessionmaker,
) -> None:
    seed(session_factory, ["9001", "9002", "9003"], observed=NOW)
    evidence = NOW - timedelta(hours=25)  # older than the 24h verification limit
    with session_factory() as session:
        for ext in ("9001", "9002", "9003"):
            occ = session.execute(
                select(SourceOccurrence).where(SourceOccurrence.external_id == ext)
            ).scalar_one()
            occ.last_status = ListingStatus.ACTIVE
            occ.last_status_at = evidence
            occ.status_evidence_at = evidence
        # 9001: sighting NEWER than the verification and fresh -> observed fallback.
        session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "9001")
        ).scalar_one().last_observed_at = NOW - timedelta(hours=1)
        # 9002: sighting fresh but OLDER than the verification evidence -> no fallback.
        session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "9002")
        ).scalar_one().last_observed_at = NOW - timedelta(hours=26)
        # 9003: sighting newer than verification but stale (> 7d) -> no fallback.
        session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "9003")
        ).scalar_one().last_observed_at = NOW - timedelta(days=8)
        session.commit()

    occs = get_occs(session_factory)
    st1 = occurrence_availability(occs["9001"], NOW, SETTINGS)
    assert st1.state is OccurrenceAvailabilityState.OBSERVED and st1.discoverable
    st2 = occurrence_availability(occs["9002"], NOW, SETTINGS)
    assert st2.state is OccurrenceAvailabilityState.STALE and st2.recheck_due
    st3 = occurrence_availability(occs["9003"], NOW, SETTINGS)
    assert st3.state is OccurrenceAvailabilityState.STALE and st3.recheck_due

    # The recheck selection is the exact complement of the fallback rule.
    with session_factory() as session:
        due = select_recheck_due_ids(session, "jobicy", 10, NOW, SETTINGS)
    assert "9001" not in due  # supported fallback -> not due
    assert "9002" in due and "9003" in due  # no supported fallback -> due


def test_confirmed_canonical_closure_does_not_age_out() -> None:
    from roleradar.models import VacancyClosureFact

    occ = SourceOccurrence(
        id=1,
        source_key="freehire",
        external_id="fh-1",
        vacancy_id=1,
        title="R",
        work_mode=WorkMode.REMOTE,
        authority_tier=1,
        listing_url="https://ats.example.com/jobs/1",
        first_observed_at=NOW - timedelta(days=40),
        last_observed_at=NOW - timedelta(days=40),  # stale: nothing qualifies
    )
    stale = occurrence_availability(occ, NOW, AvailabilitySettings())
    assert not stale.discoverable
    pairs = [(occ, stale)]

    def fact(received: datetime) -> VacancyClosureFact:
        return VacancyClosureFact(
            id=1,
            vacancy_id=1,
            source_key="freehire",
            rule="synthetic_authoritative_closure",
            attested_at=received,
            received_at=received,
            created_at=received,
        )

    # Confirmed closure stands even when its evidence is far older than any
    # former freshness limit (M03C: it must not disappear merely by ageing).
    result = vacancy_availability(pairs, now=NOW, closure_facts=[fact(NOW - timedelta(days=30))])
    assert result.state is VacancyAvailabilityState.CANONICAL_CLOSED
    assert not result.discoverable

    # Fresh active evidence NEWER than the closure fact conflicts -> recheck.
    fresh_occ = SourceOccurrence(
        id=2,
        source_key="freehire",
        external_id="fh-2",
        vacancy_id=1,
        title="R",
        work_mode=WorkMode.REMOTE,
        authority_tier=1,
        listing_url="https://ats.example.com/jobs/2",
        first_observed_at=NOW - timedelta(hours=1),
        last_observed_at=NOW - timedelta(hours=1),
    )
    fresh = occurrence_availability(fresh_occ, NOW, AvailabilitySettings())
    assert fresh.discoverable and fresh.evidence_at == NOW - timedelta(hours=1)
    result = vacancy_availability(
        [(occ, stale), (fresh_occ, fresh)],
        now=NOW,
        closure_facts=[fact(NOW - timedelta(days=30))],
    )
    assert result.state is VacancyAvailabilityState.RECHECK
    assert result.reason == "closure_conflicts_with_fresh_active"

    # Fresh active evidence OLDER than the closure fact is superseded by the
    # newer closure authority -> still canonically closed.
    older_occ = SourceOccurrence(
        id=3,
        source_key="freehire",
        external_id="fh-3",
        vacancy_id=1,
        title="R",
        work_mode=WorkMode.REMOTE,
        authority_tier=1,
        listing_url="https://ats.example.com/jobs/3",
        first_observed_at=NOW - timedelta(hours=3),
        last_observed_at=NOW - timedelta(hours=3),
    )
    older_fresh = occurrence_availability(older_occ, NOW, AvailabilitySettings())
    assert older_fresh.discoverable and older_fresh.evidence_at == NOW - timedelta(hours=3)
    result = vacancy_availability(
        [(occ, stale), (older_occ, older_fresh)],
        now=NOW,
        closure_facts=[fact(NOW - timedelta(hours=1))],  # newer than the verification
    )
    assert result.state is VacancyAvailabilityState.CANONICAL_CLOSED


def test_linkless_vacancy_is_inspect_only_not_in_discovery(
    session_factory: sessionmaker,
) -> None:
    sources = {"freehire": make_source_config("freehire"), "jobicy": make_source_config("jobicy")}
    with session_factory() as session:
        apply_page(
            session,
            "freehire",
            ObservationPage(
                observations=[
                    # Linkless occurrence (no listing/apply URL).
                    SourceObservation(
                        external_id="fh-nolink", title="Linkless Role", work_mode=WorkMode.REMOTE
                    ),
                    # Linked occurrence in its own vacancy.
                    SourceObservation(
                        external_id="fh-linked",
                        title="Linked Role",
                        work_mode=WorkMode.REMOTE,
                        listing_url="https://ats.example.com/jobs/9",
                        apply_url="https://ats.example.com/jobs/9",
                    ),
                ]
            ),
            NOW,
            matching=MatchingConfig(),
        )
        session.commit()
    app = create_app(session_factory, sources, now=lambda: NOW)
    client = TestClient(app)

    # Normal discovery: only the linked vacancy appears (actionable feed).
    body = client.get("/jobs").json()
    assert body["total"] == 1
    assert body["items"][0]["title"] == "Linked Role"

    # Inspection: both, with the linkless one labelled no_link.
    inspect = client.get("/jobs", params={"availability": "inspect"}).json()
    assert inspect["total"] == 2
    by_title = {i["title"]: i for i in inspect["items"]}
    assert by_title["Linkless Role"]["availability"]["state"] == "no_link"
    assert by_title["Linkless Role"]["availability"]["discoverable"] is False
    assert by_title["Linked Role"]["availability"]["state"] == "active"
    assert by_title["Linked Role"]["availability"]["discoverable"] is True

    # Summary counts stay clearly labelled and separated.
    summary = client.get("/catalog/summary").json()
    assert summary["discoverable_vacancies"] == 1
    assert summary["by_availability"].get("no_link") == 1
    assert summary["by_availability"].get("active") == 1

    # A vacancy with one linked AND one linkless qualifying occurrence stays
    # discoverable (the link rule is vacancy-level, not per-occurrence).
    with session_factory() as session:
        apply_page(
            session,
            "jobicy",
            ObservationPage(
                observations=[
                    SourceObservation(
                        external_id="9100",
                        title="Linkless Role",  # distinct vacancy: no identity evidence
                        work_mode=WorkMode.REMOTE,
                    )
                ]
            ),
            NOW,
            matching=MatchingConfig(),
        )
        session.commit()
    # Sanity: still two distinct vacancies; the new one is linkless too.
    assert client.get("/jobs").json()["total"] == 1
    assert client.get("/jobs", params={"availability": "inspect"}).json()["total"] == 3


def _ashby_mc() -> MatchingConfig:
    import re

    return MatchingConfig(
        provider_hosts=frozenset({"freehire.test"}),
        ats_rules=(
            (
                "ashby",
                "jobs.ashbyhq.com",
                re.compile(
                    r"^https://jobs\.ashbyhq\.com/(?P<tenant>[^/]+)/(?P<id>[0-9a-fA-F-]{36})$"
                ),
            ),
        ),
    )


def test_mixed_vacancy_with_one_linked_qualifying_occurrence_stays_discoverable(
    session_factory: sessionmaker,
) -> None:
    """Board-matched pair: employer occurrence linked, mirror linkless -> the
    vacancy stays in normal discovery via the linked qualifying occurrence."""
    sources = {
        "ashby-teton": make_source_config("ashby-teton"),
        "freehire": make_source_config("freehire"),
    }
    uuid = "11111111-1111-4111-8111-111111111111"
    mc = _ashby_mc()
    with session_factory() as session:
        apply_page(
            session,
            "ashby-teton",
            ObservationPage(
                observations=[
                    SourceObservation(
                        external_id=uuid,
                        title="Board Role",
                        work_mode=WorkMode.ONSITE,
                        location_text="Copenhagen",
                        listing_url=f"https://jobs.ashbyhq.com/teton/{uuid}",
                    )
                ]
            ),
            NOW,
            source_tier=0,
            matching=mc,
        )
        apply_page(
            session,
            "freehire",
            ObservationPage(
                observations=[
                    SourceObservation(
                        external_id="fh-mirror",
                        title="Board Role (mirror)",
                        work_mode=WorkMode.ONSITE,
                        upstream_source="ashby",
                        upstream_external_id=f"teton:{uuid}",
                        # linkless mirror
                    )
                ]
            ),
            NOW,
            source_tier=1,
            matching=mc,
        )
        session.commit()
    with session_factory() as session:
        vacancies = session.execute(select(Vacancy)).scalars().all()
        assert len(vacancies) == 1  # matched into one group
    app = create_app(session_factory, sources, now=lambda: NOW)
    client = TestClient(app)
    body = client.get("/jobs").json()
    assert body["total"] == 1  # linked employer occurrence keeps it discoverable
    inspect = client.get("/jobs", params={"availability": "inspect"}).json()
    occ_sources = {o["source"]["key"] for o in inspect["items"][0]["occurrences"]}
    assert occ_sources == {"ashby-teton", "freehire"}
