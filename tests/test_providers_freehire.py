"""Freehire adapter parsing, mapping, and failure mapping against synthetic fixtures."""

from __future__ import annotations

import httpx
import pytest

from roleradar.domain import (
    InvalidResponseError,
    PermanentRequestError,
    SearchScope,
    ThrottledError,
    TransportError,
    WorkMode,
)
from roleradar.providers.freehire import FreehireProvider
from tests.conftest import load_fixture, make_source_config, paged_transport


def make_provider() -> FreehireProvider:
    return FreehireProvider(make_source_config("freehire"))


def make_client(transport: httpx.MockTransport) -> httpx.Client:
    return httpx.Client(transport=transport)


def scope() -> SearchScope:
    cfg = make_source_config("freehire")
    return SearchScope(source_key="freehire", params=dict(cfg.scope))


def test_parses_page_and_maps_fields() -> None:
    transport = paged_transport({"0": load_fixture("freehire", "page0.json")})
    page = make_provider().fetch_page(make_client(transport), scope(), None, 3)
    assert len(page.observations) == 3
    assert page.rejected == []
    # Offset paging: next position is offset + page_size.
    assert page.next_position == "3"

    first = page.observations[0]
    assert first.external_id == "synthetic-backend-engineer-example-aps-001"
    assert first.title == "Backend Engineer"
    assert first.employer_label == "Example ApS"
    assert first.location_text == "Copenhagen"
    assert first.work_mode is WorkMode.HYBRID
    assert first.employment_type == "Full-time"
    assert first.geography_text is not None and "dk" in first.geography_text
    assert first.upstream_source == "comeet"
    assert first.upstream_external_id == "exampleaps/001"
    assert first.listing_url == "https://ats.example.com/jobs/001"
    assert first.apply_url is not None and first.apply_url.startswith("https://freehire.me/")
    assert first.published_at is not None and first.published_at_precision == "second"

    remote_row = page.observations[2]
    assert remote_row.work_mode is WorkMode.REMOTE
    assert remote_row.employment_type == "Full-time"


def test_last_page_has_no_continuation() -> None:
    transport = paged_transport({"3": load_fixture("freehire", "page1.json")})
    page = make_provider().fetch_page(make_client(transport), scope(), "3", 3)
    assert len(page.observations) == 2
    assert page.next_position is None  # offset+len(rows) >= meta.total


def test_empty_page_is_valid_zero_match() -> None:
    transport = paged_transport({"0": load_fixture("freehire", "empty.json")})
    page = make_provider().fetch_page(make_client(transport), scope(), None, 5)
    assert page.observations == []
    assert page.next_position is None


def test_malformed_rows_are_counted_not_fatal() -> None:
    transport = paged_transport({"0": load_fixture("freehire", "malformed.json")})
    page = make_provider().fetch_page(make_client(transport), scope(), None, 3)
    assert len(page.observations) == 1
    assert page.observations[0].external_id == "synthetic-valid-row-006"
    reasons = sorted(r.reason for r in page.rejected)
    assert reasons == ["invalid listing url", "missing public_slug"]


def test_invalid_envelope_fails_page() -> None:
    transport = paged_transport({"0": load_fixture("freehire", "invalid_envelope.json")})
    with pytest.raises(InvalidResponseError):
        make_provider().fetch_page(make_client(transport), scope(), None, 3)


def test_ignored_configured_scope_param_fails_page() -> None:
    # The fixture's meta.ignored_params includes source_type, which the test
    # scope configures: the page must not be persisted as an observation of
    # the requested scope.
    transport = paged_transport({"0": load_fixture("freehire", "ignored_scope_param.json")})
    with pytest.raises(InvalidResponseError) as exc_info:
        make_provider().fetch_page(make_client(transport), scope(), None, 3)
    assert "source_type" in str(exc_info.value)


def test_ignored_unconfigured_param_is_tolerated() -> None:
    # `page` is ignored by the provider but not part of RoleRadar's scope, so
    # the page remains valid (offset paging is what RoleRadar uses).
    body = load_fixture("freehire", "ignored_scope_param.json").replace(
        '"ignored_params": ["source_type", "page"]', '"ignored_params": ["page"]'
    )
    transport = paged_transport({"0": body})
    page = make_provider().fetch_page(make_client(transport), scope(), None, 3)
    assert len(page.observations) == 1


def test_throttling_maps_retry_after() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "7"})

    with pytest.raises(ThrottledError) as exc_info:
        make_provider().fetch_page(make_client(httpx.MockTransport(handler)), scope(), None, 3)
    assert exc_info.value.retry_after == 7.0


def test_client_error_is_permanent() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "bad request"})

    with pytest.raises(PermanentRequestError):
        make_provider().fetch_page(make_client(httpx.MockTransport(handler)), scope(), None, 3)


def test_server_error_is_transport() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    with pytest.raises(TransportError) as exc_info:
        make_provider().fetch_page(make_client(httpx.MockTransport(handler)), scope(), None, 3)
    assert not isinstance(exc_info.value, ThrottledError)


def test_timeout_is_transport_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(TransportError):
        make_provider().fetch_page(make_client(httpx.MockTransport(handler)), scope(), None, 3)


def test_request_params_include_scope_and_offset() -> None:
    requests: list[httpx.Request] = []
    transport = paged_transport({"0": load_fixture("freehire", "empty.json")}, request_log=requests)
    make_provider().fetch_page(make_client(transport), scope(), None, 5)
    params = requests[0].url.params
    assert params["cities"] == "Copenhagen"
    assert params["limit"] == "5"
    assert params["offset"] == "0"
