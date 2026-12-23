"""Jobicy adapter: cursor paging, field mapping, rate limiting, failure mapping."""

from __future__ import annotations

import httpx
import pytest

from roleradar.domain import (
    InvalidResponseError,
    SearchScope,
    ThrottledError,
    WorkMode,
)
from roleradar.providers.jobicy import JobicyProvider
from tests.conftest import FakeClock, load_fixture, make_source_config, paged_transport


def make_provider(clock: FakeClock | None = None) -> tuple[JobicyProvider, FakeClock]:
    clock = clock or FakeClock()
    cfg = make_source_config("jobicy")
    return JobicyProvider(cfg, sleep=clock.sleep, monotonic=clock.monotonic), clock


def scope() -> SearchScope:
    cfg = make_source_config("jobicy")
    return SearchScope(source_key="jobicy", params=dict(cfg.scope))


def make_client(transport: httpx.MockTransport) -> httpx.Client:
    return httpx.Client(transport=transport)


def test_parses_page_and_maps_fields() -> None:
    provider, _ = make_provider()
    transport = paged_transport({"": load_fixture("jobicy", "page0.json")}, first_key="")
    page = provider.fetch_page(make_client(transport), scope(), None, 3)
    assert len(page.observations) == 3
    assert page.next_position == "synthetic-cursor-2"

    first = page.observations[0]
    assert first.external_id == "9001"
    assert first.title == "Synthetic Python Developer"
    assert first.employer_label == "Example ApS"
    assert first.work_mode is WorkMode.REMOTE  # feed-level claim
    assert first.employment_type == "Full-Time"
    assert first.geography_text == "Denmark"
    assert first.location_text == "Denmark"
    # jobGeo is the provider-stated candidate-location restriction: it must
    # reach candidate_locations so the deterministic classifier can use it.
    assert first.candidate_locations == ("Denmark",)
    assert first.listing_url == "https://jobicy.example.com/jobs/9001-synthetic-python-developer"
    assert first.apply_url == first.listing_url
    assert first.published_at is not None and first.published_at_precision == "second"
    assert first.expires_at is not None

    date_only = page.observations[2]
    assert date_only.published_at_precision == "day"  # date-only precision preserved
    assert date_only.expires_at is None
    assert date_only.candidate_locations == ("Anywhere",)

    multi_type = page.observations[1]
    assert multi_type.employment_type == "Full-Time, Contract"
    assert multi_type.candidate_locations == ("Europe",)


def test_cursor_is_passed_as_param() -> None:
    provider, _ = make_provider()
    requests: list[httpx.Request] = []
    transport = paged_transport(
        {"synthetic-cursor-2": load_fixture("jobicy", "page1.json")}, request_log=requests
    )
    page = provider.fetch_page(make_client(transport), scope(), "synthetic-cursor-2", 3)
    assert requests[0].url.params["cursor"] == "synthetic-cursor-2"
    assert requests[0].url.params["count"] == "3"
    assert page.next_position is None  # hasMore false


def test_min_request_interval_is_enforced() -> None:
    clock = FakeClock()
    provider, _ = make_provider(clock)
    transport = paged_transport(
        {
            "": load_fixture("jobicy", "page0.json"),
            "synthetic-cursor-2": load_fixture("jobicy", "page1.json"),
        },
        first_key="",
    )
    client = make_client(transport)
    provider.fetch_page(client, scope(), None, 3)
    clock.advance(0.2)  # only 0.2s elapsed since the first request
    provider.fetch_page(client, scope(), "synthetic-cursor-2", 3)
    # The adapter must have slept the remaining 0.8s of the 1s minimum.
    assert clock.slept and abs(sum(clock.slept) - 0.8) < 1e-6


def test_empty_page_is_valid() -> None:
    provider, _ = make_provider()
    transport = paged_transport({"": load_fixture("jobicy", "empty.json")}, first_key="")
    page = provider.fetch_page(make_client(transport), scope(), None, 5)
    assert page.observations == [] and page.next_position is None


def test_malformed_rows_counted() -> None:
    provider, _ = make_provider()
    transport = paged_transport({"": load_fixture("jobicy", "malformed.json")}, first_key="")
    page = provider.fetch_page(make_client(transport), scope(), None, 3)
    assert [o.external_id for o in page.observations] == ["9010"]
    assert sorted(r.reason for r in page.rejected) == ["invalid listing url", "missing id"]


def test_invalid_envelope_fails() -> None:
    provider, _ = make_provider()
    transport = paged_transport({"": load_fixture("jobicy", "invalid_envelope.json")}, first_key="")
    with pytest.raises(InvalidResponseError):
        provider.fetch_page(make_client(transport), scope(), None, 3)


def test_throttling_maps_retry_after() -> None:
    provider, _ = make_provider()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "30"})

    with pytest.raises(ThrottledError) as exc_info:
        provider.fetch_page(make_client(httpx.MockTransport(handler)), scope(), None, 3)
    assert exc_info.value.retry_after == 30.0


def test_jobgeo_reaches_eligibility_classifier() -> None:
    """jobGeo mapped to candidate_locations lets the classifier resolve
    Denmark eligibility from Jobicy's explicit per-job restriction evidence.
    Before this mapping, all Jobicy vacancies stayed `unknown` because the
    classifier only reads candidate_locations/timezone_restrictions."""
    from roleradar.catalog.geo import classify_eligibility
    from roleradar.domain import DenmarkEligibility

    provider, _ = make_provider()
    transport = paged_transport({"": load_fixture("jobicy", "page0.json")}, first_key="")
    page = provider.fetch_page(make_client(transport), scope(), None, 3)

    class FakeOcc:
        def __init__(self, source_key: str, candidate_locations):
            self.source_key = source_key
            self.candidate_locations = candidate_locations
            self.timezone_restrictions = None

    # "Denmark" → eligible
    occ_dk = FakeOcc("jobicy", list(page.observations[0].candidate_locations or []))
    decision, _ = classify_eligibility([occ_dk])
    assert decision is DenmarkEligibility.ELIGIBLE

    # "Europe" → eligible (cover phrase includes Denmark)
    occ_eu = FakeOcc("jobicy", list(page.observations[1].candidate_locations or []))
    decision, _ = classify_eligibility([occ_eu])
    assert decision is DenmarkEligibility.ELIGIBLE

    # "Anywhere" → eligible (worldwide cover phrase)
    occ_any = FakeOcc("jobicy", list(page.observations[2].candidate_locations or []))
    decision, _ = classify_eligibility([occ_any])
    assert decision is DenmarkEligibility.ELIGIBLE
