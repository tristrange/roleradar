"""M03B Jobicy batch status verification + freshness projection (ADR 0005).

Provider-level validation (envelope, exact requested ID set, enum values,
duplicates, response-time freshness budget, cache age) and lifecycle
application (older facts ignored, equally-current conflicts -> recheck,
newer explicit active supersedes older status, failures touch attempt health
alone). The status phase runs INSIDE the source's own eligible pass with the
same pacing/request groups — never a parallel poller.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.catalog.availability import (
    OccurrenceAvailabilityState,
    occurrence_availability,
)
from roleradar.catalog.lifecycle import (
    apply_status_batch,
    record_status_attempt_failure,
    select_recheck_due_ids,
)
from roleradar.catalog.service import apply_page
from roleradar.config import AvailabilitySettings, RequestGroup, SourceConfig
from roleradar.domain import (
    InvalidResponseError,
    ObservationPage,
    SourceObservation,
    StatusBatch,
    StatusResult,
    WorkMode,
)
from roleradar.ingestion.service import IngestionService
from roleradar.models import ListingStatus, ProviderRequest, SourceOccurrence
from roleradar.providers.jobicy import JobicyProvider
from tests.conftest import FakeClock, HttpBudgets, json_response, make_source_config

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)


def jobicy_cfg(**overrides: object) -> SourceConfig:
    cfg = make_source_config("jobicy")
    availability = AvailabilitySettings(
        has_status_route=True,
        status_batch_size=100,
        status_max_batches_per_run=2,
    )
    return SourceConfig(
        **{
            **cfg.__dict__,
            "availability": availability,
            "min_run_interval_seconds": 0.0,
            **overrides,
        }
    )


def status_payload(checked_at: datetime, rows: list[tuple[str, str]]) -> str:
    return json.dumps(
        {
            "checkedAt": checked_at.isoformat(),
            "jobs": [{"id": int(i), "status": s} for i, s in rows],
        }
    )


def make_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def status_provider(cfg: SourceConfig | None = None) -> JobicyProvider:
    clock = FakeClock()
    return JobicyProvider(cfg or jobicy_cfg(), sleep=clock.sleep, monotonic=clock.monotonic)


def test_status_batch_validates_envelope_and_exact_id_set() -> None:
    provider = status_provider()
    ids = ["9001", "9002"]

    def ok(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/jobs/status"
        assert request.url.params["ids"] == "9001,9002"
        return json_response(status_payload(NOW, [("9001", "active"), ("9002", "closed")]))

    batch = provider.fetch_status_batch(make_client(ok), ids, now=NOW)
    assert [r.external_id for r in batch.results] == ["9001", "9002"]
    assert batch.results[0].status == "active" and batch.results[0].response_at == NOW

    def missing(request: httpx.Request) -> httpx.Response:
        return json_response(status_payload(NOW, [("9001", "active")]))

    with pytest.raises(InvalidResponseError, match="missing requested IDs"):
        provider.fetch_status_batch(make_client(missing), ids, now=NOW)

    def extra(request: httpx.Request) -> httpx.Response:
        return json_response(
            status_payload(NOW, [("9001", "active"), ("9002", "closed"), ("9003", "unknown")])
        )

    with pytest.raises(InvalidResponseError, match="extra row"):
        provider.fetch_status_batch(make_client(extra), ids, now=NOW)

    def dup(request: httpx.Request) -> httpx.Response:
        return json_response(
            status_payload(NOW, [("9001", "active"), ("9001", "closed"), ("9002", "unknown")])
        )

    with pytest.raises(InvalidResponseError, match="duplicate row"):
        provider.fetch_status_batch(make_client(dup), ids, now=NOW)

    def bad_enum(request: httpx.Request) -> httpx.Response:
        return json_response(status_payload(NOW, [("9001", "maybe"), ("9002", "active")]))

    with pytest.raises(InvalidResponseError, match="invalid status enum"):
        provider.fetch_status_batch(make_client(bad_enum), ids, now=NOW)

    def no_checked(request: httpx.Request) -> httpx.Response:
        return json_response(json.dumps({"jobs": [{"id": 9001, "status": "active"}]}))

    with pytest.raises(InvalidResponseError, match="checkedAt"):
        provider.fetch_status_batch(make_client(no_checked), ["9001"], now=NOW)


def test_status_batch_rejects_stale_and_invalid_response_times() -> None:
    provider = status_provider()

    def stale(request: httpx.Request) -> httpx.Response:
        # checkedAt two hours before receipt: outside the 1h freshness budget.
        return json_response(status_payload(NOW - timedelta(hours=2), [("9001", "active")]))

    with pytest.raises(InvalidResponseError, match="freshness budget"):
        provider.fetch_status_batch(make_client(stale), ["9001"], now=NOW)

    def future(request: httpx.Request) -> httpx.Response:
        return json_response(status_payload(NOW + timedelta(hours=2), [("9001", "active")]))

    with pytest.raises(InvalidResponseError, match="future"):
        provider.fetch_status_batch(make_client(future), ["9001"], now=NOW)

    def bad_ts(request: httpx.Request) -> httpx.Response:
        return json_response(json.dumps({"checkedAt": "not-a-time", "jobs": []}))

    with pytest.raises(InvalidResponseError, match="checkedAt"):
        provider.fetch_status_batch(make_client(bad_ts), ["9001"], now=NOW)


def test_status_batch_rejects_bad_id_shapes_and_oversize() -> None:
    provider = status_provider()

    def ok(request: httpx.Request) -> httpx.Response:
        return json_response(status_payload(NOW, [("9001", "active")]))

    with pytest.raises(InvalidResponseError, match="positive integers"):
        provider.fetch_status_batch(make_client(ok), ["abc"], now=NOW)
    with pytest.raises(InvalidResponseError, match="1-100"):
        provider.fetch_status_batch(make_client(ok), [str(i) for i in range(1, 102)], now=NOW)


def test_status_batch_honors_cache_age_header() -> None:
    provider = status_provider()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text=status_payload(NOW, [("9001", "active")]),
            headers={"Age": "120"},
        )

    batch = provider.fetch_status_batch(make_client(handler), ["9001"], now=NOW)
    assert batch.results[0].cache_age_seconds == 120.0


def test_status_batch_rejects_stale_cached_body_despite_fresh_checked_at() -> None:
    provider = status_provider()

    def cached_stale(request: httpx.Request) -> httpx.Response:
        # Fresh checkedAt but served from a cache two hours old: the evidence
        # was actually produced 2h before receipt, outside the 1h budget.
        return httpx.Response(
            200,
            text=status_payload(NOW, [("9001", "active")]),
            headers={"Age": "7200"},
        )

    with pytest.raises(InvalidResponseError, match="freshness budget"):
        provider.fetch_status_batch(make_client(cached_stale), ["9001"], now=NOW)

    def cached_stale_mixed(request: httpx.Request) -> httpx.Response:
        # checkedAt 30min old but Age 2h: cache-adjusted evidence time is
        # min(checkedAt, receipt - Age) = 2h before receipt -> still stale.
        return httpx.Response(
            200,
            text=status_payload(NOW - timedelta(minutes=30), [("9001", "active")]),
            headers={"Age": "7200"},
        )

    with pytest.raises(InvalidResponseError, match="freshness budget"):
        provider.fetch_status_batch(make_client(cached_stale_mixed), ["9001"], now=NOW)

    def cached_within_budget(request: httpx.Request) -> httpx.Response:
        # Age 120s is inside the budget: accepted, cache age recorded.
        return httpx.Response(
            200,
            text=status_payload(NOW, [("9001", "active")]),
            headers={"Age": "120"},
        )

    batch = provider.fetch_status_batch(make_client(cached_within_budget), ["9001"], now=NOW)
    assert batch.results[0].cache_age_seconds == 120.0
    assert batch.results[0].response_at == NOW


def seed_jobicy(session_factory: sessionmaker, ids: list[str], observed: datetime = NOW) -> None:
    with session_factory() as session:
        page = ObservationPage(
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
        )
        apply_page(session, "jobicy", page, observed)
        session.commit()


def get_occs(session_factory: sessionmaker) -> dict[str, SourceOccurrence]:
    with session_factory() as session:
        return {o.external_id: o for o in session.execute(select(SourceOccurrence)).scalars().all()}


def batch_of(
    rows: list[tuple[str, str]], checked_at: datetime, cache_age: float | None = None
) -> StatusBatch:
    return StatusBatch(
        results=tuple(
            StatusResult(
                external_id=i,
                status=s,  # type: ignore[arg-type]
                response_at=checked_at,
                cache_age_seconds=cache_age,
            )
            for i, s in rows
        )
    )


def test_apply_status_batch_precedence_conflict_and_reopen(session_factory: sessionmaker) -> None:
    seed_jobicy(session_factory, ["9001", "9002", "9003"])
    t1 = NOW - timedelta(hours=2)
    t2 = NOW - timedelta(hours=1)
    with session_factory() as session:
        # Apply active at t1.
        apply_status_batch(session, "jobicy", batch_of([("9001", "active")], t1), t1, NOW)
        session.commit()
    occs = get_occs(session_factory)
    assert occs["9001"].last_status == ListingStatus.ACTIVE
    assert occs["9001"].status_evidence_at == t1
    assert occs["9001"].last_verified_at == t1

    with session_factory() as session:
        # An OLDER fact for the same ID is ignored.
        counters = apply_status_batch(
            session, "jobicy", batch_of([("9001", "closed")], t1 - timedelta(hours=1)), NOW, NOW
        )
        assert counters["ignored_older"] == 1
        session.commit()
    assert get_occs(session_factory)["9001"].last_status == ListingStatus.ACTIVE

    with session_factory() as session:
        # EQUALLY current conflicting status -> unknown (recheck).
        counters = apply_status_batch(
            session, "jobicy", batch_of([("9001", "closed")], t1), NOW, NOW
        )
        assert counters["conflicts"] == 1
        session.commit()
    assert get_occs(session_factory)["9001"].last_status == ListingStatus.UNKNOWN

    t3 = t2 + timedelta(minutes=5)
    with session_factory() as session:
        # A NEWER explicit active supersedes the older conflict (reopening at
        # listing level requires explicit fresh evidence).
        apply_status_batch(session, "jobicy", batch_of([("9001", "active")], t2), NOW, NOW)
        session.commit()
    assert get_occs(session_factory)["9001"].last_status == ListingStatus.ACTIVE

    with session_factory() as session:
        # A strictly newer closed supersedes that active.
        apply_status_batch(session, "jobicy", batch_of([("9001", "closed")], t3), NOW, NOW)
        session.commit()
    occ = get_occs(session_factory)["9001"]
    assert occ.last_status == ListingStatus.CLOSED
    assert occ.status_evidence_at == t3

    with session_factory() as session:
        # And a still newer explicit active reopens the listing.
        apply_status_batch(
            session, "jobicy", batch_of([("9001", "active")], t3 + timedelta(minutes=5)), NOW, NOW
        )
        session.commit()
    assert get_occs(session_factory)["9001"].last_status == ListingStatus.ACTIVE

    # Cache age moves the effective evidence time earlier.
    with session_factory() as session:
        apply_status_batch(
            session,
            "jobicy",
            batch_of([("9002", "active")], NOW, cache_age=600.0),
            NOW,
            NOW,
        )
        session.commit()
    occ = get_occs(session_factory)["9002"]
    assert occ.status_evidence_at == NOW - timedelta(seconds=600)

    # A failed request updates attempt health alone and never clears a
    # previous explicit closure.
    with session_factory() as session:
        record_status_attempt_failure(session, "jobicy", ["9001"], "transport", NOW)
        session.commit()
    occ = get_occs(session_factory)["9001"]
    assert occ.last_status == ListingStatus.ACTIVE  # unchanged
    assert occ.last_status_attempt_at == NOW
    assert occ.last_status_attempt_outcome == "transport"


def test_select_recheck_due_oldest_attempt_first_stable_ties(session_factory: sessionmaker) -> None:
    seed_jobicy(session_factory, ["9003", "9001", "9002"])
    settings = AvailabilitySettings(has_status_route=True)
    with session_factory() as session:
        # Mark 9001 attempted most recently, 9002 attempted earlier.
        record_status_attempt_failure(session, "jobicy", ["9001"], "transport", NOW)
        record_status_attempt_failure(
            session, "jobicy", ["9002"], "transport", NOW - timedelta(hours=1)
        )
        session.commit()
        due = select_recheck_due_ids(session, "jobicy", 10, NOW, settings)
        # Never-attempted first (9003), then oldest attempt (9002), then 9001.
        assert due == ["9003", "9002", "9001"]
        # Batch cap respected.
        assert select_recheck_due_ids(session, "jobicy", 2, NOW, settings) == ["9003", "9002"]
        # Non-numeric IDs never selected.
        seed_jobicy(session_factory, ["notanumber"])
        due = select_recheck_due_ids(session, "jobicy", 10, NOW, settings)
        assert "notanumber" not in due


def test_freshness_projection_states(session_factory: sessionmaker) -> None:
    seed_jobicy(session_factory, ["9001", "9002", "9003", "9004", "9005", "9006"], observed=NOW)
    settings = AvailabilitySettings(has_status_route=True)  # 24h verification, 7d observation
    with session_factory() as session:
        occs = {o.external_id: o for o in session.execute(select(SourceOccurrence)).scalars()}
        # Fresh active -> verified_active, discoverable.
        occs["9001"].last_status = ListingStatus.ACTIVE
        occs["9001"].status_evidence_at = NOW - timedelta(hours=1)
        occs["9001"].last_status_at = NOW - timedelta(hours=1)
        # Active older than the 24h verification limit, fresh sighting -> observed fallback.
        occs["9002"].last_status = ListingStatus.ACTIVE
        occs["9002"].status_evidence_at = NOW - timedelta(hours=25)
        occs["9002"].last_status_at = NOW - timedelta(hours=25)
        # Active older than verification limit AND stale sighting -> stale + recheck.
        occs["9003"].last_status = ListingStatus.ACTIVE
        occs["9003"].status_evidence_at = NOW - timedelta(hours=25)
        occs["9003"].last_status_at = NOW - timedelta(hours=25)
        occs["9003"].last_observed_at = NOW - timedelta(days=8)
        # No status, sighting older than 7d -> stale.
        occs["9004"].last_observed_at = NOW - timedelta(days=8)
        # Closed stands.
        occs["9005"].last_status = ListingStatus.CLOSED
        occs["9005"].status_evidence_at = NOW - timedelta(days=30)
        occs["9005"].last_status_at = NOW - timedelta(days=30)
        # Expired, superseded by newer explicit active -> not expired.
        occs["9006"].expires_at = NOW - timedelta(days=1)
        occs["9006"].last_status = ListingStatus.ACTIVE
        occs["9006"].status_evidence_at = NOW - timedelta(hours=1)
        occs["9006"].last_status_at = NOW - timedelta(hours=1)
        session.commit()
    occs = get_occs(session_factory)
    assert (
        occurrence_availability(occs["9001"], NOW, settings).state
        is OccurrenceAvailabilityState.VERIFIED_ACTIVE
    )
    assert occurrence_availability(occs["9001"], NOW, settings).discoverable
    assert (
        occurrence_availability(occs["9002"], NOW, settings).state
        is OccurrenceAvailabilityState.OBSERVED
    )
    assert occurrence_availability(occs["9002"], NOW, settings).discoverable
    st = occurrence_availability(occs["9003"], NOW, settings)
    assert st.state is OccurrenceAvailabilityState.STALE and st.recheck_due
    assert (
        occurrence_availability(occs["9004"], NOW, settings).state
        is OccurrenceAvailabilityState.STALE
    )
    assert (
        occurrence_availability(occs["9005"], NOW, settings).state
        is OccurrenceAvailabilityState.PROVIDER_CLOSED
    )
    assert not occurrence_availability(occs["9005"], NOW, settings).discoverable
    assert (
        occurrence_availability(occs["9006"], NOW, settings).state
        is OccurrenceAvailabilityState.VERIFIED_ACTIVE
    )

    # Provider-expired (no superseding active).
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "9006")
        ).scalar_one()
        occ.last_status = None
        occ.status_evidence_at = None
        session.commit()
    assert (
        occurrence_availability(get_occs(session_factory)["9006"], NOW, settings).state
        is OccurrenceAvailabilityState.PROVIDER_EXPIRED
    )

    # Clock ageing alone can make availability stale but never closed.
    later = NOW + timedelta(days=30)
    st = occurrence_availability(get_occs(session_factory)["9001"], later, settings)
    assert st.state is OccurrenceAvailabilityState.STALE
    st = occurrence_availability(get_occs(session_factory)["9005"], later, settings)
    assert st.state is OccurrenceAvailabilityState.PROVIDER_CLOSED  # listing-level fact stands


def test_status_phase_runs_inside_jobicy_pass_with_shared_group_ledger(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    """Feed pages + status batches in one pass; both recorded under the shared
    request group; status failure preserves feed pages and reports separately."""
    seed_jobicy(session_factory, ["9001", "9002"])
    now = [NOW]
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/api/jobs/status":
            return json_response(status_payload(NOW, [("9001", "active"), ("9002", "closed")]))
        # Feed page: valid but empty (zero matches for the scope).
        return json_response(json.dumps({"jobs": [], "hasMore": False, "nextCursor": None}))

    cfg = jobicy_cfg()
    groups = (
        RequestGroup(
            name="jobicy",
            hosts=["jobicy.test"],
            max_requests_in_window=25,
            request_window_seconds=60,
            min_request_interval_seconds=1.0,
        ),
    )
    clock = FakeClock()
    service = IngestionService(
        engine,
        http_budgets,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=lambda: now[0],
        client_factory=lambda **kwargs: httpx.Client(
            transport=httpx.MockTransport(handler), **kwargs
        ),
        request_groups=groups,
    )
    result = service.run(
        JobicyProvider(cfg, sleep=clock.sleep, monotonic=clock.monotonic), cfg, 2, 10
    )
    assert result.outcome.value in ("completed", "partial")
    assert result.stop_reason == "empty_result"  # feed exhausted, then status phase ran
    assert result.status_batches == 1
    assert result.status_ids_checked == 2
    assert result.status_failures == 0
    # Both the feed request and the status request were recorded under the
    # shared group key.
    with session_factory() as session:
        rows = session.execute(select(ProviderRequest)).scalars().all()
    assert len(rows) == 2
    assert all(r.group_key == "jobicy" and r.source_key == "jobicy" for r in rows)
    paths = [r.url.path for r in requests]
    assert "/api/jobs" in paths and "/api/jobs/status" in paths
    occs = get_occs(session_factory)
    assert occs["9001"].last_status == ListingStatus.ACTIVE
    assert occs["9002"].last_status == ListingStatus.CLOSED


def test_status_failure_preserves_feed_pages_and_reports_its_own_outcome(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    seed_jobicy(session_factory, ["9001"])
    now = [NOW]
    feed_page = json.dumps(
        {
            "jobs": [
                {
                    "id": 9009,
                    "url": "https://jobicy.test/jobs/9009",
                    "jobTitle": "Fresh Feed Role",
                    "companyName": "DataWorks",
                    "jobType": ["Full-Time"],
                    "jobGeo": "Europe",
                    "pubDate": "2026-12-03T10:00:00+00:00",
                }
            ],
            "hasMore": False,
            "nextCursor": None,
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/jobs/status":
            # Incomplete batch: missing the requested ID -> invalid, applies nothing.
            return json_response(status_payload(NOW, []))
        return json_response(feed_page)

    cfg = jobicy_cfg()
    clock = FakeClock()
    service = IngestionService(
        engine,
        http_budgets,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=lambda: now[0],
        client_factory=lambda **kwargs: httpx.Client(
            transport=httpx.MockTransport(handler), **kwargs
        ),
    )
    result = service.run(
        JobicyProvider(cfg, sleep=clock.sleep, monotonic=clock.monotonic), cfg, 2, 10
    )
    # Feed page committed; status batch failed; run reports the status failure
    # separately from the feed outcome.
    assert result.pages_committed == 1
    assert result.rows_inserted == 1
    assert result.status_failures == 1
    assert result.status_batches == 0
    occs = get_occs(session_factory)
    assert occs["9009"].last_status is None  # feed sighting only
    assert occs["9001"].last_status is None  # status batch applied nothing
    assert occs["9001"].last_status_attempt_outcome == "status_failed:invalid_response"
