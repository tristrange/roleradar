"""M05B tests — `GET /jobs?view=combined` (the union of the existing local and
remote membership predicates within the single authorized read projection).

Covers the acceptance matrix at a fixed clock: combined contains both
qualifying groups (onsite/hybrid/unknown-mode local in-area AND remote with
confirmed-or-unknown Denmark eligibility) with unique canonical IDs (a
multi-occurrence vacancy is one entry), includes unresolved Denmark
eligibility in the remote group, and leaves explicit remote incompatibility
and out-of-area/unresolved/contradictory workplaces accessible in `all` but
out of combined. Bare requests and the existing `all`/`local`/`remote`
values are unchanged. Active filters (q, source, work_mode), inspection
mode, pagination and both orders are exercised over the same membership.
All data is synthetic.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.api.app import create_app
from roleradar.catalog.service import apply_page
from roleradar.config import SourceConfig
from roleradar.domain import ObservationPage, SourceObservation, WorkMode
from tests.conftest import make_source_config, registry_mc

NOW = datetime(2026, 12, 6, 12, 0, 0, tzinfo=UTC)
AREA = ["Copenhagen", "København", "Frederiksberg", "Lyngby-Taarbæk", "Lyngby", "Høje-Taastrup"]

U1 = "11111111-1111-4111-8111-111111111111"

# Registry-based matching config so the freehire upstream claim merges onto
# the registered ashby-teton posting (same pattern as the M05A identity tests).
MC = registry_mc(hosts=frozenset({"freehire.me", "jobs.ashbyhq.com", "api.ashbyhq.test"}))


def ashby_teton_cfg() -> SourceConfig:
    return SourceConfig(
        source_key="ashby-teton",
        enabled=True,
        base_url="https://api.ashbyhq.test/job-board/teton",
        page_size=50,
        display_name="Ashby — Teton",
        site_url="https://jobs.ashbyhq.test/teton",
        kind="ashby",
        adapter={"board": "teton"},
    )


SOURCES = {
    "freehire": make_source_config("freehire"),
    "remotive": make_source_config("remotive"),
    "ashby-teton": ashby_teton_cfg(),
}


def obs(external_id: str, title: str, **kwargs) -> SourceObservation:
    kwargs.setdefault("listing_url", f"https://ats.example.com/jobs/{external_id}")
    return SourceObservation(external_id=external_id, title=title, **kwargs)


@pytest.fixture()
def seeded(session_factory: sessionmaker) -> None:
    freehire_rows = [
        # Local qualifying group: onsite/hybrid/unknown-mode with a supported
        # in-area workplace.
        obs(
            "fh-1",
            "Local Hybrid Engineer",
            location_text="Copenhagen, Denmark",
            work_mode=WorkMode.HYBRID,
        ),
        obs("fh-2", "Local Unknown Mode", location_text="København K", work_mode=WorkMode.UNKNOWN),
        obs(
            "fh-5",
            "Local Onsite Engineer",
            location_text="Frederiksberg",
            work_mode=WorkMode.ONSITE,
        ),
        # Out-of-area / unresolved / contradictory workplaces: NOT combined,
        # still accessible in all.
        obs(
            "fh-3",
            "Outside Area Engineer",
            location_text="Lyngbyvej 20, Aarhus",
            work_mode=WorkMode.ONSITE,
        ),
        obs(
            "fh-4",
            "Unresolved Workplace",
            location_text="near Copenhagen",
            work_mode=WorkMode.ONSITE,
        ),
        obs(
            "fh-6",
            "Contradictory Country",
            location_text="Copenhagen, Sweden",
            work_mode=WorkMode.HYBRID,
        ),
        # Multi-occurrence vacancy: merges onto the ashby-teton board posting
        # through the registered upstream claim — one canonical ID.
        obs(
            "fh-9",
            "Merged Board Engineer",
            location_text="Frederiksberg",
            work_mode=WorkMode.HYBRID,
            upstream_source="ashby",
            upstream_external_id=f"teton:{U1}",
        ),
    ]
    remotive_rows = [
        # Remote group: confirmed-eligible AND unknown eligibility are both in.
        obs(
            "rm-1",
            "Remote Unknown Eligibility",
            work_mode=WorkMode.REMOTE,
            geography_text="Worldwide",
        ),
        obs(
            "rm-2",
            "Remote Eligible",
            work_mode=WorkMode.REMOTE,
            geography_text="Worldwide",
            candidate_locations=["Worldwide", "Denmark"],
        ),
        # Explicit remote incompatibility: out of combined and remote, in all.
        obs("rm-3", "Remote Ineligible", work_mode=WorkMode.REMOTE, candidate_locations=["UK"]),
    ]
    board_rows = [
        obs(
            U1,
            "Merged Board Engineer",
            location_text="Copenhagen",
            work_mode=WorkMode.ONSITE,
            listing_url=f"https://jobs.ashbyhq.com/teton/{U1}",
        ),
    ]
    with session_factory() as session:
        apply_page(
            session, "freehire", ObservationPage(observations=freehire_rows), NOW, matching=MC
        )
        apply_page(
            session, "remotive", ObservationPage(observations=remotive_rows), NOW, matching=MC
        )
        apply_page(
            session,
            "ashby-teton",
            ObservationPage(observations=board_rows),
            NOW,
            source_tier=0,
            matching=MC,
        )
        # A stale (aged) remote row: retained and inspectable, not discoverable.
        apply_page(
            session,
            "remotive",
            ObservationPage(
                observations=[
                    obs(
                        "rm-4",
                        "Stale Remote Row",
                        work_mode=WorkMode.REMOTE,
                        geography_text="Worldwide",
                    )
                ]
            ),
            NOW - timedelta(days=30),
            matching=MC,
        )
        session.commit()


@pytest.fixture()
def client(engine: Engine, session_factory: sessionmaker) -> TestClient:
    app = create_app(session_factory, dict(SOURCES), now=lambda: NOW, area_municipalities=AREA)
    return TestClient(app)


def body(client: TestClient, **params) -> dict:
    resp = client.get("/jobs", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def ids(resp: dict) -> list[int]:
    return [i["id"] for i in resp["items"]]


COMBINED_TITLES = {
    "Local Hybrid Engineer",
    "Local Unknown Mode",
    "Local Onsite Engineer",
    "Merged Board Engineer",
    "Remote Unknown Eligibility",
    "Remote Eligible",
}
NOT_COMBINED_TITLES = {
    "Outside Area Engineer",
    "Unresolved Workplace",
    "Contradictory Country",
    "Remote Ineligible",
}


def test_combined_is_union_of_local_and_remote_with_unique_ids(client, seeded) -> None:
    resp = body(client, view="combined", limit=100)
    got = {i["title"] for i in resp["items"]}
    assert got == COMBINED_TITLES
    assert resp["total"] == len(COMBINED_TITLES)
    # Unique canonical IDs: the merged two-occurrence vacancy is one entry.
    all_ids = ids(resp)
    assert len(all_ids) == len(set(all_ids))
    merged = [i for i in resp["items"] if i["title"] == "Merged Board Engineer"]
    assert len(merged) == 1
    assert len(merged[0]["occurrences"]) == 2  # ashby-teton + freehire
    # Unresolved Denmark eligibility is included in the remote group...
    by_title = {i["title"]: i for i in resp["items"]}
    assert by_title["Remote Unknown Eligibility"]["denmark_eligibility"] == "unknown"
    assert by_title["Remote Eligible"]["denmark_eligibility"] == "eligible"
    # ...and explicit incompatibility is not.
    assert "Remote Ineligible" not in by_title


def test_combined_excludes_but_all_keeps_out_of_scope_rows(client, seeded) -> None:
    combined = {i["title"] for i in body(client, view="combined", limit=100)["items"]}
    assert NOT_COMBINED_TITLES.isdisjoint(combined)
    all_titles = {i["title"] for i in body(client, view="all", limit=100)["items"]}
    assert all_titles >= NOT_COMBINED_TITLES  # accessible in All
    assert {"Stale Remote Row"}.isdisjoint(all_titles)  # stale: inspect-only
    # The contradictory-country row carries the outside-area verdict.
    all_items = {i["title"]: i for i in body(client, view="all", limit=100)["items"]}
    assert all_items["Contradictory Country"]["workplace"]["verdict"] == "outside_area"


def test_bare_and_existing_views_unchanged(client, seeded) -> None:
    assert body(client, limit=100)["total"] == 10  # bare request = all discoverable
    assert body(client, view="all", limit=100)["total"] == 10
    assert {i["title"] for i in body(client, view="local", limit=100)["items"]} == {
        "Local Hybrid Engineer",
        "Local Unknown Mode",
        "Local Onsite Engineer",
        "Merged Board Engineer",
    }
    assert {i["title"] for i in body(client, view="remote", limit=100)["items"]} == {
        "Remote Unknown Eligibility",
        "Remote Eligible",
    }
    assert client.get("/jobs", params={"view": "banana"}).status_code == 422


def test_combined_both_orders_same_membership_stable_pages(client, seeded) -> None:
    for order in ("newest", "relevance"):
        full = body(client, view="combined", order=order, limit=100)
        assert full["total"] == 6 and len(ids(full)) == 6
        # Paginate at limit=2: disjoint pages whose union is the full set.
        page_ids: list[int] = []
        for offset in (0, 2, 4):
            page = body(client, view="combined", order=order, limit=2, offset=offset)
            assert page["total"] == 6
            page_ids.extend(ids(page))
        assert len(page_ids) == 6 and len(set(page_ids)) == 6
        assert set(page_ids) == set(ids(full))
        # Beyond the end: empty page, total unchanged.
        assert body(client, view="combined", order=order, limit=2, offset=6)["items"] == []


def test_combined_with_active_filters(client, seeded) -> None:
    # work_mode narrows within combined (both predicates must hold).
    remote = body(client, view="combined", work_mode="remote", limit=100)
    assert {i["title"] for i in remote["items"]} == {
        "Remote Unknown Eligibility",
        "Remote Eligible",
    }
    # The merged vacancy's canonical work mode resolves from its tier-0
    # board occurrence (onsite), so it narrows under work_mode=onsite.
    onsite = body(client, view="combined", work_mode="onsite", limit=100)
    assert {i["title"] for i in onsite["items"]} == {
        "Local Onsite Engineer",
        "Merged Board Engineer",
    }
    hybrid = body(client, view="combined", work_mode="hybrid", limit=100)
    assert {i["title"] for i in hybrid["items"]} == {"Local Hybrid Engineer"}
    # Literal search narrows the combined set.
    q = body(client, view="combined", q="remote", limit=100)
    assert {i["title"] for i in q["items"]} == {"Remote Unknown Eligibility", "Remote Eligible"}
    # Source filter narrows within combined.
    src = body(client, view="combined", source="remotive", limit=100)
    assert {i["title"] for i in src["items"]} == {"Remote Unknown Eligibility", "Remote Eligible"}
    # A filter combination that matches nothing returns zero with total 0.
    none = body(client, view="combined", q="no-such-thing", limit=100)
    assert none["total"] == 0 and none["items"] == []


def test_combined_in_inspect_mode_includes_retained_labelled(client, seeded) -> None:
    resp = body(client, view="combined", availability="inspect", limit=100)
    got = {i["title"]: i for i in resp["items"]}
    assert set(got) == COMBINED_TITLES | {"Stale Remote Row"}
    assert resp["total"] == 7
    stale = got["Stale Remote Row"]
    assert stale["availability"]["discoverable"] is False
    assert stale["availability"]["state"] == "stale"
    # The normal feed still excludes it.
    assert "Stale Remote Row" not in {
        i["title"] for i in body(client, view="combined", limit=100)["items"]
    }
