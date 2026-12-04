"""M04E Lever correctness fixes (the M04E brief's validation requirements):

1. Hosted posting identity: a strictly typed hosted URL whose UUID differs
   from the response posting ID is a row contradiction, rejected with a
   fixed reason and no response values; unrelated good rows survive.
2. Application URL identity: applyUrl is validated independently against the
   expected tenant, region and posting ID (also when hostedUrl is absent),
   including foreign tenants that are NOT registered; the evidenced /apply
   route and tracking queries are accepted; untyped routes and unrelated
   external URLs stay non-identity evidence (never typed, never rejected).
3. Cross-page observability: a whole repeated ID set (any order) still fails
   the traversal, while a partial overlap advances by the raw page length
   without triggering the repeat failure; the overlap count is a bare
   diagnostic number with no identifiers.

Synthetic fixtures only; no network.
"""

from __future__ import annotations

import json

import httpx
import pytest

from roleradar.domain import InvalidResponseError, PermanentRequestError, RunBudgetExceededError
from roleradar.providers.lever import LeverProvider
from tests.conftest import FakeClock, json_response
from tests.test_providers_lever import make_client, make_provider, scope, static_transport

U1 = "11111111-1111-4111-8111-111111111111"
U2 = "22222222-2222-4222-8222-222222222222"
U3 = "33333333-3333-4333-8333-333333333333"
U4 = "44444444-4444-4444-8444-444444444444"


def row(
    rid: str,
    *,
    text: str = "Role",
    hosted: str | None = None,
    apply: str | None = None,
    **extra: object,
) -> dict[str, object]:
    body: dict[str, object] = {"id": rid, "text": text}
    if hosted is not None:
        body["hostedUrl"] = hosted
    if apply is not None:
        body["applyUrl"] = apply
    body.update(extra)
    return body


def page_body(*rows: dict[str, object]) -> str:
    return json.dumps(list(rows))


def fetch(
    provider: LeverProvider, body: str, status: int = 200, headers: dict[str, str] | None = None
):
    return provider.fetch_page(
        make_client(static_transport(body, status, headers)), scope(), None, 50
    )


# ---------------------------------------------------------------------------
# 1. Hosted posting identity: UUID in the typed hosted URL vs response ID
# ---------------------------------------------------------------------------


def test_hosted_url_uuid_mismatch_is_rejected_and_good_rows_survive() -> None:
    provider, _ = make_provider()
    body = page_body(
        row(U1, hosted=f"https://jobs.lever.co/veo/{U2}"),  # UUID B in URL, ID A in row
        row(U2, hosted=f"https://jobs.lever.co/veo/{U2}"),
        row(U3, hosted=f"https://jobs.lever.co/veo/{U3}"),
    )
    page = fetch(provider, body)
    assert [o.external_id for o in page.observations] == [U2, U3]
    assert [r.reason for r in page.rejected] == ["posting url id mismatch"]
    assert page.rejected[0].index == 0


def test_hosted_url_matching_id_with_tracking_query_and_apply_variant_accepted() -> None:
    provider, _ = make_provider()
    body = page_body(
        row(
            U1,
            hosted=f"https://jobs.lever.co/veo/{U1}?utm_source=board&utm_medium=organic",
        ),
        row(U2, hosted=f"https://jobs.lever.co/veo/{U2}/apply"),  # canonical variant
    )
    page = fetch(provider, body)
    assert [o.external_id for o in page.observations] == [U1, U2]
    assert page.rejected == []
    assert page.observations[0].listing_url is not None
    assert "utm_source=board" in page.observations[0].listing_url  # original preserved


# ---------------------------------------------------------------------------
# 2. Application URL identity (independent of hostedUrl)
# ---------------------------------------------------------------------------


def test_apply_url_wrong_tenant_rejected_even_when_hosted_matches() -> None:
    provider, _ = make_provider()
    body = page_body(
        row(
            U1,
            hosted=f"https://jobs.lever.co/veo/{U1}",
            apply=f"https://jobs.lever.co/othertenant/{U1}/apply",
        )
    )
    page = fetch(provider, body)
    assert page.observations == []
    assert [r.reason for r in page.rejected] == ["wrong tenant"]


def test_apply_url_unregistered_foreign_tenant_rejected() -> None:
    provider, _ = make_provider()
    body = page_body(
        row(
            U1,
            hosted=f"https://jobs.lever.co/veo/{U1}",
            apply=f"https://jobs.lever.co/never-registered-co/{U1}/apply",
        )
    )
    page = fetch(provider, body)
    assert page.observations == []
    assert [r.reason for r in page.rejected] == ["wrong tenant"]


def test_apply_url_wrong_region_rejected() -> None:
    provider, _ = make_provider()  # global board (api.lever.test -> global fallback)
    body = page_body(
        row(
            U1,
            hosted=f"https://jobs.lever.co/veo/{U1}",
            apply=f"https://jobs.eu.lever.co/veo/{U1}/apply",
        )
    )
    page = fetch(provider, body)
    assert page.observations == []
    assert [r.reason for r in page.rejected] == ["wrong region"]


def test_apply_url_uuid_mismatch_rejected() -> None:
    provider, _ = make_provider()
    body = page_body(
        row(
            U1,
            hosted=f"https://jobs.lever.co/veo/{U1}",
            apply=f"https://jobs.lever.co/veo/{U2}/apply",
        )
    )
    page = fetch(provider, body)
    assert page.observations == []
    assert [r.reason for r in page.rejected] == ["posting url id mismatch"]


def test_apply_url_checked_when_hosted_url_absent() -> None:
    provider, _ = make_provider()
    body = page_body(
        row(U1, apply=f"https://jobs.lever.co/othertenant/{U1}/apply"),  # no hostedUrl
        row(U2, apply=f"https://jobs.lever.co/veo/{U2}/apply"),
    )
    page = fetch(provider, body)
    assert [o.external_id for o in page.observations] == [U2]
    assert [r.reason for r in page.rejected] == ["wrong tenant"]


def test_apply_url_evidenced_route_and_tracking_query_accepted() -> None:
    provider, _ = make_provider()
    body = page_body(
        row(
            U1,
            hosted=f"https://jobs.lever.co/veo/{U1}",
            apply=f"https://jobs.lever.co/veo/{U1}/apply?ref=board",
        )
    )
    page = fetch(provider, body)
    assert [o.external_id for o in page.observations] == [U1]
    assert page.rejected == []
    assert page.observations[0].apply_url == f"https://jobs.lever.co/veo/{U1}/apply?ref=board"


def test_untyped_lever_routes_and_external_urls_are_not_identity_evidence() -> None:
    """A malformed/nonposting Lever URL and an unrelated external URL are
    kept as non-identity evidence: not rejected as contradictions, and never
    treated as typed posting URLs."""
    provider, _ = make_provider()
    body = page_body(
        row(
            U1,
            hosted=f"https://jobs.lever.co/veo/{U1}",
            apply="https://jobs.lever.co/veo/not-a-posting-slug",  # untyped route
        ),
        row(
            U2,
            hosted="https://jobs.lever.co/veo/some-other-slug",  # untyped hosted route
            apply="https://apply.example-corp.com/form/123",  # unrelated external URL
        ),
        row(
            U3,
            hosted=f"https://jobs.lever.co/veo/{U3}",
            apply=f"https://jobs.lever.co/veo/{U3}/apply",
        ),
    )
    page = fetch(provider, body)
    assert [o.external_id for o in page.observations] == [U1, U2, U3]
    assert page.rejected == []
    # the untyped/external links are preserved as plain (non-identity) evidence
    assert page.observations[0].apply_url == "https://jobs.lever.co/veo/not-a-posting-slug"
    assert page.observations[1].listing_url == "https://jobs.lever.co/veo/some-other-slug"
    assert page.observations[1].apply_url == "https://apply.example-corp.com/form/123"


def test_each_identity_case_is_checked_separately() -> None:
    """hosted and apply are validated independently: each contradiction kind
    rejects on its own field, in any combination."""
    provider, _ = make_provider()
    body = page_body(
        row(U1, hosted=f"https://jobs.lever.co/veo/{U2}"),  # hosted mismatch only
        row(U2, apply=f"https://jobs.lever.co/veo/{U1}/apply"),  # apply mismatch only
        row(
            U3,
            hosted=f"https://jobs.eu.lever.co/veo/{U3}",
            apply=f"https://jobs.lever.co/veo/{U3}/apply",
        ),
    )
    page = fetch(provider, body)
    assert page.observations == []
    assert sorted(r.reason for r in page.rejected) == [
        "posting url id mismatch",
        "posting url id mismatch",
        "wrong region",
    ]


# ---------------------------------------------------------------------------
# 3. Cross-page observability: repeat vs overlap vs within-page duplicate
# ---------------------------------------------------------------------------


def test_whole_repeated_id_set_in_different_order_fails_the_traversal() -> None:
    provider, _ = make_provider()
    body_a = page_body(row(U1), row(U2))
    body_b = page_body(row(U2), row(U1))  # same set, different order

    def handler(request: httpx.Request) -> httpx.Response:
        skip = request.url.params.get("skip", "0")
        return json_response(body_a if skip == "0" else body_b)

    client = make_client(httpx.MockTransport(handler))
    page1 = provider.fetch_page(client, scope(), None, 2)
    assert page1.next_position == "2"
    with pytest.raises(InvalidResponseError, match="repeated page"):
        provider.fetch_page(client, scope(), "2", 2)


def test_partial_overlap_advances_by_raw_page_length_without_repeat_failure() -> None:
    """A page with some previously seen IDs and some new IDs may reflect an
    evolving board: it advances (next position = skip + raw page length),
    does not trigger the repeat failure, and the overlap is only a bare
    count diagnostic (no identifiers)."""
    provider, _ = make_provider()
    body_a = page_body(row(U1), row(U2))
    body_b = page_body(row(U2), row(U3), row(U4))  # 1 overlap + 2 new

    def handler(request: httpx.Request) -> httpx.Response:
        skip = request.url.params.get("skip", "0")
        return json_response(body_a if skip == "0" else body_b)

    client = make_client(httpx.MockTransport(handler))
    page1 = provider.fetch_page(client, scope(), None, 3)
    assert page1.next_position == "2"
    assert provider.last_page_overlap == 0
    page2 = provider.fetch_page(client, scope(), "2", 3)
    assert page2.next_position == "5"  # advanced by the RAW page length (3 rows)
    assert [o.external_id for o in page2.observations] == [U2, U3, U4]
    assert provider.last_page_overlap == 1  # bare count, no identifiers


def test_duplicate_within_one_page_is_a_row_rejection_not_an_overlap() -> None:
    provider, _ = make_provider()
    body = page_body(row(U1), row(U1, text="Duplicate"), row(U2))
    page = fetch(provider, body)
    assert [o.external_id for o in page.observations] == [U1, U2]
    assert [r.reason for r in page.rejected] == ["duplicate id"]
    assert provider.last_page_overlap == 0  # first page: no cross-page overlap


def test_redirects_are_never_followed() -> None:
    provider, _ = make_provider()
    with pytest.raises(PermanentRequestError, match="redirect"):
        fetch(provider, "[]", status=302, headers={"location": "https://evil.example.com/veo"})


def test_slow_drip_response_cannot_run_past_the_deadline() -> None:
    """PR #12 review: the elapsed-time budget is enforced between streamed
    chunks, so a slow-drip response (chunks frequent enough to avoid the read
    timeout) fails instead of running past the deadline."""
    clock = FakeClock()
    provider, _ = make_provider(clock)
    deadline = clock.monotonic() + 10.0
    provider.set_remaining_budget(lambda: deadline - clock.monotonic())

    class SlowDrip:
        def __iter__(self):
            for _ in range(20):
                clock.advance(1.0)  # 1 s per chunk: crosses the 10 s deadline
                yield b'{"i": 1},'

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=SlowDrip())

    with pytest.raises(RunBudgetExceededError):
        provider.fetch_page(make_client(httpx.MockTransport(handler)), scope(), None, 50)
    # failed at the first chunk after the deadline, not after all 20 chunks
    assert clock.monotonic() <= deadline + 1.0
