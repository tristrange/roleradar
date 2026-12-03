"""Ashby adapter: whole-board single page, field mapping, unlisted exclusion,
failure mapping, and source-level request pacing. Synthetic fixtures only."""

from __future__ import annotations

import httpx
import pytest

from roleradar.config import SourceConfig
from roleradar.domain import (
    InvalidResponseError,
    PermanentRequestError,
    SearchScope,
    ThrottledError,
    TransportError,
    WorkMode,
)
from roleradar.providers.ashby import AshbyProvider
from tests.conftest import FakeClock, json_response, load_fixture


def make_config(**overrides: object) -> SourceConfig:
    base: dict[str, object] = {
        "source_key": "ashby-teton",
        "enabled": True,
        "base_url": "https://ashby.test/posting-api/job-board",
        "page_size": 100,
        "display_name": "Ashby — Teton AI",
        "site_url": "https://jobs.ashbyhq.com/teton",
        "scope": {"snapshot": "complete_board"},
        "kind": "ashby",
        "adapter": {"board": "teton", "employer_label": "Teton AI"},
    }
    base.update(overrides)
    return SourceConfig(**base)  # type: ignore[arg-type]


def make_provider(
    clock: FakeClock | None = None, **overrides: object
) -> tuple[AshbyProvider, FakeClock]:
    clock = clock or FakeClock()
    cfg = make_config(**overrides)
    return AshbyProvider(cfg, sleep=clock.sleep, monotonic=clock.monotonic), clock


def scope() -> SearchScope:
    return SearchScope(source_key="ashby-teton", params={"snapshot": "complete_board"})


def make_client(transport: httpx.MockTransport) -> httpx.Client:
    return httpx.Client(transport=transport)


def board_transport(
    body: str, status: int = 200, headers: dict[str, str] | None = None
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response(body, status, headers)

    return httpx.MockTransport(handler)


def test_parses_whole_board_as_single_page_and_maps_fields() -> None:
    provider, _ = make_provider()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return json_response(load_fixture("ashby", "board.json"))

    page = provider.fetch_page(make_client(httpx.MockTransport(handler)), scope(), None, 100)
    assert len(page.observations) == 2
    assert page.rejected == []
    assert page.next_position is None  # whole board, no continuation
    assert requests[0].url.path == "/posting-api/job-board/teton"

    first = page.observations[0]
    assert first.external_id == "synthetic-uuid-1"
    assert first.title == "Software Engineer (Backend) - Copenhagen"
    assert first.employer_label == "Teton AI"  # from adapter config
    assert first.location_text == "Copenhagen"
    assert first.work_mode is WorkMode.ONSITE
    assert first.employment_type == "FullTime"
    # Primary address parts plus preserved secondaryLocations evidence.
    assert first.geography_text == "Copenhagen, Capital region, Denmark, Aarhus, Remote - Denmark"
    assert first.listing_url == "https://jobs.ashbyhq.com/synthetic-board/synthetic-uuid-1"
    assert first.apply_url is not None and first.apply_url.endswith("/application")
    assert first.published_at is not None and first.published_at_precision == "second"

    remote = page.observations[1]
    assert remote.work_mode is WorkMode.REMOTE
    assert remote.geography_text == "Denmark"
    # Offset timestamp normalized to UTC, second precision kept.
    assert remote.published_at is not None and remote.published_at.hour == 7


def test_unlisted_rows_are_excluded_without_being_rejected() -> None:
    provider, _ = make_provider()
    transport = board_transport(load_fixture("ashby", "malformed.json"))
    page = provider.fetch_page(make_client(transport), scope(), None, 100)
    ids = [o.external_id for o in page.observations]
    assert ids == ["synthetic-uuid-5"]  # unlisted uuid-3 skipped, not observed
    assert all(r.index != 0 for r in page.rejected)  # unlisted row is not a rejection
    reasons = sorted(r.reason for r in page.rejected)
    assert reasons == ["invalid listing url", "missing id", "row is not an object"]
    hybrid = page.observations[0]
    assert hybrid.work_mode is WorkMode.HYBRID
    assert hybrid.published_at_precision == "day"  # date-only precision preserved


def test_empty_board_is_valid_zero_match() -> None:
    provider, _ = make_provider()
    page = provider.fetch_page(
        make_client(board_transport(load_fixture("ashby", "empty.json"))), scope(), None, 100
    )
    assert page.observations == [] and page.rejected == [] and page.next_position is None


def test_invalid_envelope_fails_page() -> None:
    provider, _ = make_provider()
    with pytest.raises(InvalidResponseError):
        provider.fetch_page(
            make_client(board_transport(load_fixture("ashby", "invalid_envelope.json"))),
            scope(),
            None,
            100,
        )


def test_position_is_rejected_boards_are_single_shot() -> None:
    provider, _ = make_provider()
    with pytest.raises(PermanentRequestError):
        provider.fetch_page(
            make_client(board_transport(load_fixture("ashby", "board.json"))), scope(), "1", 100
        )


def test_404_is_permanent_429_is_throttled_500_is_transport() -> None:
    provider, _ = make_provider()
    with pytest.raises(PermanentRequestError):
        provider.fetch_page(make_client(board_transport("{}", status=404)), scope(), None, 100)
    with pytest.raises(ThrottledError) as exc_info:
        provider.fetch_page(
            make_client(board_transport("{}", status=429, headers={"retry-after": "30"})),
            scope(),
            None,
            100,
        )
    assert exc_info.value.retry_after == 30.0
    with pytest.raises(TransportError):
        provider.fetch_page(make_client(board_transport("{}", status=500)), scope(), None, 100)


def test_timeout_is_transport_error() -> None:
    provider, _ = make_provider()

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(TransportError):
        provider.fetch_page(make_client(httpx.MockTransport(handler)), scope(), None, 100)


def test_min_request_interval_is_enforced_per_source() -> None:
    clock = FakeClock()
    provider, _ = make_provider(clock, min_request_interval_seconds=60.0)
    transport = board_transport(load_fixture("ashby", "board.json"))
    client = make_client(transport)
    provider.fetch_page(client, scope(), None, 100)
    clock.advance(10.0)
    provider.fetch_page(client, scope(), None, 100)
    assert clock.slept and abs(sum(clock.slept) - 50.0) < 1e-6


def test_board_is_required_in_adapter_config() -> None:
    with pytest.raises(ValueError, match=r"adapter\.board"):
        AshbyProvider(make_config(adapter={"employer_label": "X"}))
