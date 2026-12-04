"""Lever public Postings API adapter (M04B1): bare-array JSON list with
skip/limit paging and a terminal empty page, ungrouped/unfiltered requests,
bounded decoded payload, strict-UUID IDs, allowed-field mapping (descriptions
and personal fields discarded, createdAt never mapped to publication), wrong
tenant/region rejection, failure mapping and source-level pacing.
Synthetic fixtures only; no network."""

from __future__ import annotations

import dataclasses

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
from roleradar.providers.lever import LeverProvider
from tests.conftest import FakeClock, json_response, load_fixture

U1 = "11111111-1111-4111-8111-111111111111"
U2 = "22222222-2222-4222-8222-222222222222"
U3 = "33333333-3333-4333-8333-333333333333"
U4 = "44444444-4444-4444-8444-444444444444"


def make_config(**overrides: object) -> SourceConfig:
    base: dict[str, object] = {
        "source_key": "lever-veo",
        "enabled": True,
        "base_url": "https://api.lever.test/v0/postings",
        "page_size": 50,
        "display_name": "Lever — Veo",
        "site_url": "https://jobs.lever.co/veo",
        "kind": "lever",
        "adapter": {"board": "veo", "employer_label": "Veo"},
    }
    base.update(overrides)
    return SourceConfig(**base)  # type: ignore[arg-type]


def make_provider(
    clock: FakeClock | None = None, **overrides: object
) -> tuple[LeverProvider, FakeClock]:
    clock = clock or FakeClock()
    cfg = make_config(**overrides)
    return LeverProvider(cfg, sleep=clock.sleep, monotonic=clock.monotonic), clock


def scope(params: dict[str, str] | None = None) -> SearchScope:
    return SearchScope(source_key="lever-veo", params=params or {})


def make_client(transport: httpx.MockTransport) -> httpx.Client:
    return httpx.Client(transport=transport)


def static_transport(body: str, status: int = 200, headers: dict[str, str] | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response(body, status, headers)

    return httpx.MockTransport(handler)


def test_parses_page_and_maps_allowed_fields_only() -> None:
    provider, _ = make_provider()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return json_response(load_fixture("lever", "page1.json"))

    page = provider.fetch_page(make_client(httpx.MockTransport(handler)), scope(), None, 50)
    assert len(page.observations) == 3
    assert page.rejected == []
    # non-empty page continues by the number of rows received (terminal check)
    assert page.next_position == "3"
    # ungrouped, unfiltered request: only mode/skip/limit, tenant in the path
    url = requests[0].url
    assert url.path == "/v0/postings/veo"
    assert dict(url.params) == {"mode": "json", "skip": "0", "limit": "50"}
    # positive-only: never a snapshot
    assert page.snapshot is None

    first = page.observations[0]
    assert first.external_id == U1
    assert first.title == "Senior Software Engineer"
    assert first.employer_label == "Veo"
    assert first.location_text == "Copenhagen Office"
    # primary + alternate locations and the country code, as separate facts
    assert first.geography_text == "Copenhagen Office, Remote - Denmark, DK"
    assert first.work_mode is WorkMode.HYBRID
    assert first.employment_type == "Full Time"
    assert first.listing_url == f"https://jobs.lever.co/veo/{U1}"
    assert first.apply_url == f"https://jobs.lever.co/veo/{U1}/apply"
    # createdAt is a creation timestamp, never a publication timestamp
    assert first.published_at is None and first.published_at_precision is None
    # description bodies and other non-allowed fields are discarded at mapping
    field_names = {f.name for f in dataclasses.fields(first)}
    assert not any("description" in n or "additional" in n or "lists" in n for n in field_names)

    remote = page.observations[1]
    assert remote.work_mode is WorkMode.REMOTE
    assert remote.employment_type == "Full-time"
    assert remote.geography_text == "Copenhagen, DK"

    unspecified = page.observations[2]
    assert unspecified.work_mode is WorkMode.UNKNOWN  # "unspecified" stays unknown
    assert unspecified.location_text == "Aarhus"
    assert unspecified.geography_text == "Aarhus"  # null country contributes nothing
    assert unspecified.employment_type == "Intern"


def test_paging_uses_skip_limit_and_terminates_on_empty_page() -> None:
    provider, _ = make_provider()
    pages = {
        "0": load_fixture("lever", "page1.json"),
        "3": load_fixture("lever", "page2.json"),
        "4": load_fixture("lever", "empty.json"),
    }
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return json_response(pages[request.url.params.get("skip", "0")])

    client = make_client(httpx.MockTransport(handler))
    page1 = provider.fetch_page(client, scope(), None, 3)  # full page (3 == limit)
    assert page1.next_position == "3"
    assert [o.external_id for o in page1.observations] == [U1, U2, U3]
    page2 = provider.fetch_page(client, scope(), "3", 3)  # short page still checks forward
    assert page2.next_position == "4"
    assert [o.external_id for o in page2.observations] == [U4]
    page3 = provider.fetch_page(client, scope(), "4", 3)  # terminal empty page
    assert page3.observations == [] and page3.rejected == []
    assert page3.next_position is None
    skips = [r.url.params.get("skip") for r in requests]
    limits = [r.url.params.get("limit") for r in requests]
    assert skips == ["0", "3", "4"] and limits == ["3", "3", "3"]


def test_repeated_page_fails_the_traversal() -> None:
    """A server that repeats a nonempty page (ignoring `skip`) must fail the
    page, not commit the same rows behind a fresh cursor (PR #11 review)."""
    provider, _ = make_provider()
    body = load_fixture("lever", "page1.json")
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return json_response(body)  # same page for every skip

    client = make_client(httpx.MockTransport(handler))
    page1 = provider.fetch_page(client, scope(), None, 3)
    assert page1.next_position == "3"
    with pytest.raises(InvalidResponseError, match="repeated page"):
        provider.fetch_page(client, scope(), "3", 3)
    assert [r.url.params.get("skip") for r in requests] == ["0", "3"]


def test_distinct_pages_do_not_trigger_the_repeated_guard() -> None:
    provider, _ = make_provider()
    pages = {"0": load_fixture("lever", "page1.json"), "3": load_fixture("lever", "page2.json")}

    def handler(request: httpx.Request) -> httpx.Response:
        return json_response(pages[request.url.params.get("skip", "0")])

    client = make_client(httpx.MockTransport(handler))
    assert provider.fetch_page(client, scope(), None, 3).next_position == "3"
    assert provider.fetch_page(client, scope(), "3", 3).next_position == "4"


def test_empty_first_page_is_valid_zero_match() -> None:
    provider, _ = make_provider()
    page = provider.fetch_page(
        make_client(static_transport(load_fixture("lever", "empty.json"))), scope(), None, 50
    )
    assert page.observations == [] and page.rejected == [] and page.next_position is None


def test_position_must_be_a_non_negative_integer() -> None:
    provider, _ = make_provider()
    client = make_client(static_transport(load_fixture("lever", "empty.json")))
    for bad in ("abc", "-1", "1.5", " 1", "01"):
        with pytest.raises(PermanentRequestError):
            provider.fetch_page(client, scope(), bad, 50)


def test_scope_params_are_rejected_before_any_request() -> None:
    provider, _ = make_provider()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return json_response("[]")

    with pytest.raises(PermanentRequestError, match="ungrouped and unfiltered"):
        provider.fetch_page(
            make_client(httpx.MockTransport(handler)),
            scope({"location": "Copenhagen"}),
            None,
            50,
        )
    assert requests == []  # zero requests on filter misuse


def test_envelope_must_be_a_json_array() -> None:
    provider, _ = make_provider()
    with pytest.raises(InvalidResponseError, match="array"):
        provider.fetch_page(
            make_client(static_transport(load_fixture("lever", "invalid_envelope.json"))),
            scope(),
            None,
            50,
        )


def test_bad_json_fails_page() -> None:
    provider, _ = make_provider()
    with pytest.raises(InvalidResponseError, match="not valid JSON"):
        provider.fetch_page(make_client(static_transport("{not json")), scope(), None, 50)


def test_page_with_more_rows_than_limit_is_invalid() -> None:
    provider, _ = make_provider()
    with pytest.raises(InvalidResponseError, match="row limit"):
        provider.fetch_page(
            make_client(static_transport(load_fixture("lever", "page1.json"))), scope(), None, 2
        )


def test_decoded_payload_cap_is_enforced() -> None:
    provider, _ = make_provider()
    huge = "[" + " " * (3 * 1024 * 1024 + 16) + "]"
    with pytest.raises(InvalidResponseError, match="cap"):
        provider.fetch_page(make_client(static_transport(huge)), scope(), None, 50)


def test_malformed_rows_are_rejected_with_safe_reasons() -> None:
    provider, _ = make_provider()
    page = provider.fetch_page(
        make_client(static_transport(load_fixture("lever", "malformed.json"))), scope(), None, 50
    )
    accepted = [o.external_id for o in page.observations]
    assert accepted == [
        "55555555-5555-4555-8555-555555555555",
        "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
    ]
    reasons = sorted(r.reason for r in page.rejected)
    assert reasons == [
        "duplicate id",
        "invalid apply url",
        "invalid id",
        "invalid listing url",
        "missing id",
        "missing title",
        "row is not an object",
        "wrong region",
        "wrong tenant",
    ]
    # conflicting (non-string) workplaceType stays UNKNOWN, never an exclusion
    conflicting = page.observations[1]
    assert conflicting.work_mode is WorkMode.UNKNOWN
    assert conflicting.employment_type is None  # missing commitment stays unknown


def test_eu_board_uses_the_eu_posting_host_profile() -> None:
    provider, _ = make_provider(
        source_key="lever-seb",
        base_url="https://api.eu.lever.co/v0/postings",
        site_url="https://jobs.eu.lever.co/seb",
        adapter={"board": "seb", "employer_label": "SEB"},
    )
    body = (
        "["
        '{"id": "dddddddd-dddd-4ddd-8ddd-dddddddddddd", "text": "Engineer", '
        '"hostedUrl": "https://jobs.eu.lever.co/seb/dddddddd-dddd-4ddd-8ddd-dddddddddddd", '
        '"applyUrl": "https://jobs.eu.lever.co/seb/dddddddd-dddd-4ddd-8ddd-dddddddddddd/apply", '
        '"workplaceType": "hybrid", '
        '"categories": {"location": "Stockholm", "allLocations": ["Stockholm"], '
        '"commitment": "Full Time"}},'
        '{"id": "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee", "text": "Engineer 2", '
        '"hostedUrl": "https://jobs.lever.co/seb/eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"}'
        "]"
    )
    page = provider.fetch_page(make_client(static_transport(body)), scope(), None, 50)
    assert [o.external_id for o in page.observations] == ["dddddddd-dddd-4ddd-8ddd-dddddddddddd"]
    assert [r.reason for r in page.rejected] == ["wrong region"]  # global host on an EU board
    assert page.observations[0].work_mode is WorkMode.HYBRID


def test_429_is_throttled_404_and_410_permanent_500_transport() -> None:
    provider, _ = make_provider()
    with pytest.raises(ThrottledError) as exc_info:
        provider.fetch_page(
            make_client(static_transport("[]", status=429, headers={"retry-after": "30"})),
            scope(),
            None,
            50,
        )
    assert exc_info.value.retry_after == 30.0
    for status in (404, 410):
        with pytest.raises(PermanentRequestError):
            provider.fetch_page(
                make_client(static_transport("[]", status=status)), scope(), None, 50
            )
    with pytest.raises(TransportError):
        provider.fetch_page(make_client(static_transport("[]", status=500)), scope(), None, 50)


def test_timeout_is_transport_error() -> None:
    provider, _ = make_provider()

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(TransportError):
        provider.fetch_page(make_client(httpx.MockTransport(handler)), scope(), None, 50)


def test_min_request_interval_is_enforced_per_source() -> None:
    clock = FakeClock()
    provider, _ = make_provider(clock, min_request_interval_seconds=30.0)
    transport = static_transport(load_fixture("lever", "empty.json"))
    client = make_client(transport)
    provider.fetch_page(client, scope(), None, 50)
    clock.advance(10.0)
    provider.fetch_page(client, scope(), None, 50)
    assert clock.slept and abs(sum(clock.slept) - 20.0) < 1e-6


def test_board_is_required_in_adapter_config() -> None:
    with pytest.raises(ValueError, match=r"adapter\.board"):
        LeverProvider(make_config(adapter={"employer_label": "X"}))
