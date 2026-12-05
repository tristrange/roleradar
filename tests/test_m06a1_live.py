"""M06A.1 transient live-result ranking (slice 3) — regression tests.

Mocks the existing Veo, Inpay and Careers Denmark API actions (synthetic
fixtures only; no network) and verifies: the same deterministic assessment on
equivalent evidence across the three sources, session-local ordinal row keys
and stable ties (returned order preserved), optional/unknown fields, correct
credit and original-link semantics, partial results, unchanged physical
request/embargo counts (ranking adds ZERO provider requests), no durable
writes beyond allowlisted request accounting (full DB comparison + marker
scans), no-store responses, and that changing the relevance ordering never
triggers another provider request. All data is synthetic.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.api.app import create_app
from roleradar.catalog.ranking import PreferenceProfile
from roleradar.config import HttpBudgets, LiveLookupSettings, RequestGroup, SourceConfig
from roleradar.live.service import LiveLookupService
from roleradar.models import Base, ProviderRequest
from tests.conftest import registry_mc
from tests.m04f_helpers import ENDPOINT, MockMcpServer, job, page
from tests.test_m04e_live import (
    BOARDS,
    HOSTS,
    REGISTRY,
    REQUEST_GROUPS,
    WallClock,
)
from tests.test_m04e_live import (
    SOURCES as LEVER_SOURCES,
)
from tests.test_m04f_transport import DualClock

NOW = datetime(2026, 12, 5, 12, 0, 0, tzinfo=UTC)
AREA = ["Copenhagen", "København", "Frederiksberg", "Lyngby"]

PROFILE = PreferenceProfile(
    role_families_preferred=("software", "ai_ml", "data_engineering"),
    seniority_preferred=("early",),
    seniority_accepted=("unknown",),
    seniority_discouraged=("senior",),
    employment_preferred=("full_time",),
    employment_accepted=("unknown",),
    employment_discouraged=("other_known",),
    geography_preferred=("local_area", "remote_eligible"),
    geography_accepted=("local_area_mode_unknown", "remote_unresolved", "local_unresolved"),
    geography_discouraged=("local_outside", "remote_ineligible"),
    technical_terms=("python",),
    source="file",
)

CD_GROUPS = (
    RequestGroup(
        name="careersdenmark-mcp",
        hosts=["careersdenmark.example"],
        max_requests_in_window=2000,
        request_window_seconds=86400,
        min_request_interval_seconds=2.0,
    ),
)


def cd_cfg() -> SourceConfig:
    return SourceConfig(
        source_key="careersdenmark",
        enabled=False,
        base_url=ENDPOINT,
        page_size=25,
        display_name="Careers Denmark (MCP)",
        site_url="https://careersdenmark.example",
        kind="careersdenmark",
        min_request_interval_seconds=2.0,
    )


SOURCES = {**LEVER_SOURCES, "careersdenmark": cd_cfg()}

MARKERS = (
    "ZZSYNTH-MARKER-TITLE",
    "ZZSYNTH-DESC-MARKER",
    "ZZSYNTH-LIST-MARKER",
    "ZZSYNTH-ADD-MARKER",
    "ZZSYNTH-SALARY-MARKER",
    "ZZSYNTH-APPLY-MARKER",
    "aaaa0000-0000-4000-8000-0000000000b1",
    "aaaa0000-0000-4000-8000-0000000000b2",
)


def lever_row(
    n: int,
    title: str,
    *,
    location: str | None = "Copenhagen",
    all_locations: list[str] | None = None,
    commitment: str | None = "Full Time",
    workplace_type: str = "hybrid",
    country: str | None = "DK",
    tenant: str = "veo",
) -> dict:
    uid = f"aaaa0000-0000-4000-8000-0000000000b{n}"
    row: dict = {
        "id": uid,
        "text": f"ZZSYNTH-MARKER-TITLE {title}",
        "hostedUrl": f"https://jobs.lever.co/{tenant}/{uid}",
        "applyUrl": f"https://jobs.lever.co/{tenant}/{uid}/apply",
        "workplaceType": workplace_type,
        "createdAt": 1779435981707,
        "categories": {"team": "Engineering"},
        "description": "ZZSYNTH-DESC-MARKER discarded body.",
        "lists": [{"text": "Requirements", "content": "ZZSYNTH-LIST-MARKER"}],
        "additional": "ZZSYNTH-ADD-MARKER",
        "salaryDescription": "ZZSYNTH-SALARY-MARKER",
    }
    if location is not None:
        row["categories"]["location"] = location
    if all_locations is not None:
        row["categories"]["allLocations"] = all_locations
    if commitment is not None:
        row["categories"]["commitment"] = commitment
    if country is not None:
        row["country"] = country
    return row


def lever_payload(rows: list[dict]) -> str:
    # The Lever postings API answers with a bare JSON array of postings.
    return json.dumps(rows)


def static_transport(body: str):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=body, headers={"Content-Type": "application/json"})

    return httpx.MockTransport(handler), requests


def make_service(
    engine: Engine,
    transport: httpx.MockTransport | None,
    clock,
    wall,
    *,
    mcp_server: MockMcpServer | None = None,
) -> LiveLookupService:
    refs = tuple(
        b.namespace
        and __import__("roleradar.registry", fromlist=["BoardRef"]).BoardRef(
            namespace=b.namespace,
            employer_key=b.employer,
            vendor=b.vendor,
            endpoint_family=b.endpoint_family,
            region=b.region,
            tenant=b.tenant,
        )
        for b in BOARDS
    )
    mc = registry_mc(
        hosts=HOSTS | {"careersdenmark.example"},
        boards=refs,
        source_vendors={**{k: "lever" for k in LEVER_SOURCES}, "careersdenmark": "careersdenmark"},
    )
    settings = LiveLookupSettings(
        allow=["lever-veo", "lever-inpay-2"],
        search_allow=["careersdenmark"],
        dispatch_timeout_seconds=10.0,
        page_limit=100,
        search_page_rows=10,
        search_max_pages=2,
        search_max_rows=20,
    )

    def client_factory(**kwargs: object) -> httpx.Client:
        assert transport is not None
        return httpx.Client(transport=transport, **kwargs)  # type: ignore[arg-type]

    return LiveLookupService(
        engine,
        sources=SOURCES,
        registry=REGISTRY,
        matching=mc,
        request_groups=REQUEST_GROUPS + CD_GROUPS,
        http=HttpBudgets(),
        settings=settings,
        area_municipalities=AREA,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=wall,
        client_factory=client_factory,
        mcp_inner_transport=mcp_server.transport() if mcp_server else None,
    )


def make_client(
    engine: Engine,
    session_factory: sessionmaker,
    service: LiveLookupService,
) -> TestClient:
    app = create_app(
        session_factory,
        dict(SOURCES),
        now=lambda: NOW,
        area_municipalities=AREA,
        live_service=service,
        profile=PROFILE,
    )
    return TestClient(app)


def dump_all_tables(session_factory: sessionmaker) -> dict[str, list[str]]:
    dump: dict[str, list[str]] = {}
    with session_factory() as session:
        for table in Base.metadata.sorted_tables:
            rows = session.execute(select(table)).all()
            dump[table.name] = sorted(str(tuple(row)) for row in rows)
    return dump


def scan_for_markers(session_factory: sessionmaker, markers: tuple[str, ...]) -> list[str]:
    found: list[str] = []
    with session_factory() as session:
        for table in Base.metadata.sorted_tables:
            for row in session.execute(select(table)).all():
                blob = str(tuple(row))
                for marker in markers:
                    if marker in blob:
                        found.append(f"{table.name}:{marker}")
    return found


def ledger_rows(session_factory: sessionmaker) -> list[tuple]:
    with session_factory() as session:
        return [
            (r.source_key, r.host, r.group_key)
            for r in session.execute(select(ProviderRequest)).scalars().all()
        ]


def dims(item: dict) -> dict[str, dict]:
    return {d["dimension"]: d for d in item["relevance"]["dimensions"]}


# ---------------------------------------------------------------------------
# Board lookup (Lever Veo / Inpay): ordinals, assessments, ties, accounting
# ---------------------------------------------------------------------------


def test_lookup_attaches_ordinal_and_transient_relevance(engine, session_factory) -> None:
    wall = WallClock()
    transport, requests = static_transport(
        lever_payload(
            [
                lever_row(
                    1,
                    "Senior Backend Engineer",
                    location="Copenhagen",
                    commitment="Full Time",
                    workplace_type="hybrid",
                ),
                lever_row(
                    2,
                    "Junior AI Engineer",
                    location="Copenhagen",
                    commitment="Full-time",
                    workplace_type="onsite",
                ),
                lever_row(
                    3,
                    "Backend Developer",
                    location="Berlin",
                    commitment="Full Time",
                    workplace_type="onsite",
                    country="DE",
                ),
                lever_row(
                    4,
                    "Data Entry Clerk",
                    location="Copenhagen",
                    commitment=None,
                    workplace_type="unspecified",
                ),
                lever_row(
                    5,
                    "Python Developer",
                    location=None,
                    commitment="Full Time",
                    workplace_type="remote",
                    all_locations=None,
                ),
            ]
        )
    )
    clock = DualClock()
    service = make_service(engine, transport, clock, wall)
    client = make_client(engine, session_factory, service)
    resp = client.post("/live/lookup", json={"source": "lever-veo"})
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store, max-age=0"
    body = resp.json()
    assert body["status"] == "ok"
    assert body["rows_returned"] == 5
    items = body["items"]
    # Session-local ordinals from the normalized response order; the final
    # sort-key element is the ordinal (returned order preserved on ties).
    assert [i["ordinal"] for i in items] == [0, 1, 2, 3, 4]
    for i, item in enumerate(items):
        rel = item["relevance"]
        assert rel is not None and rel["scope"] == "live"
        assert rel["sort_key"][-1] == i
        assert rel["rules_version"] == "m06a.7-2026-12-05"
    # Evidence names the provider field behind each claim.
    senior = items[0]
    assert dims(senior)["occupation"]["value"] == "software"
    assert any(
        "field text" in e and "lever-veo" in e for e in dims(senior)["occupation"]["evidence"]
    )
    assert any(
        "provider claim" in e and "categories.commitment" in e
        for e in dims(senior)["employment"]["evidence"]
    )
    assert dims(senior)["geography"]["value"] == "local_area"
    # Optional/unknown fields stay unknown, never inferred.
    clerk = items[3]
    assert dims(clerk)["employment"]["value"] == "unknown"
    assert clerk["work_mode"] == "unknown"
    assert dims(clerk)["geography"]["value"] == "local_area_mode_unknown"
    # Remote row: Lever supplies no restriction evidence -> eligibility unknown.
    remote = items[4]
    assert remote["work_mode"] == "remote"
    assert dims(remote)["geography"]["value"] == "remote_unresolved"
    # Credit and validated original links are unchanged.
    assert body["source"]["key"] == "lever-veo"
    assert (
        items[0]["listing_url"] == "https://jobs.lever.co/veo/aaaa0000-0000-4000-8000-0000000000b1"
    )
    assert items[0]["apply_url"].endswith("/apply")
    # Physical request accounting unchanged by ranking: exactly one attempt.
    assert body["accounted_attempts"] == 1 and body["http_requests"] == 1
    assert len(requests) == 1


def test_same_assessment_on_equivalent_evidence_across_boards(engine, session_factory) -> None:
    wall = WallClock()
    rows = [
        lever_row(
            1,
            "Junior Backend Developer",
            location="Copenhagen",
            commitment="Full-time",
            workplace_type="hybrid",
        )
    ]
    transport, _ = static_transport(lever_payload([r for r in rows]))
    clock = DualClock()
    service = make_service(engine, transport, clock, wall)
    client = make_client(engine, session_factory, service)
    veo = client.post("/live/lookup", json={"source": "lever-veo"}).json()
    # Second board (inpay-2) with the same evidence except tenant in links.
    inpay_row = lever_row(
        1,
        "Junior Backend Developer",
        location="Copenhagen",
        commitment="Full-time",
        workplace_type="hybrid",
        tenant="inpay-2",
    )
    transport2, _ = static_transport(lever_payload([inpay_row]))
    wall2 = WallClock()
    wall2.t = NOW + timedelta(seconds=60)
    clock2 = DualClock()
    service2 = make_service(engine, transport2, clock2, wall2)
    client2 = make_client(engine, session_factory, service2)
    inpay = client2.post("/live/lookup", json={"source": "lever-inpay-2"}).json()
    a = dims(veo["items"][0])
    b = dims(inpay["items"][0])
    # Same dimension values and ranks on equivalent evidence (only the source
    # label in the evidence strings differs).
    for name in ("occupation", "seniority", "employment", "geography", "technical"):
        assert a[name]["value"] == b[name]["value"], name
        assert a[name]["rank"] == b[name]["rank"], name
    assert veo["items"][0]["relevance"]["sort_key"] == inpay["items"][0]["relevance"]["sort_key"]
    assert veo["items"][0]["relevance"]["suitability"] == "strong"


def test_stable_ordinal_ties_keep_returned_order(engine, session_factory) -> None:
    wall = WallClock()
    same = dict(location="Copenhagen", commitment="Full-time", workplace_type="hybrid")
    transport, _ = static_transport(
        lever_payload(
            [
                lever_row(1, "Backend Developer", **same),
                lever_row(2, "Backend Developer", **same),
                lever_row(3, "Backend Developer", **same),
            ]
        )
    )
    clock = DualClock()
    service = make_service(engine, transport, clock, wall)
    client = make_client(engine, session_factory, service)
    body = client.post("/live/lookup", json={"source": "lever-veo"}).json()
    keys = [tuple(i["relevance"]["sort_key"]) for i in body["items"]]
    # Full ties except the ordinal: sorting by the key preserves the returned
    # order (first returned first) — deterministic, no fabricated IDs.
    assert keys == sorted(keys)
    assert [k[-1] for k in keys] == [0, 1, 2]


def test_partial_results_still_ranked_and_zero_extra_writes(
    engine, session_factory, caplog
) -> None:
    wall = WallClock()
    rows = [
        lever_row(1, "Backend Developer", location="Copenhagen"),
        # Rejected row: hosted UUID contradicts the response id.
        {
            **lever_row(2, "Contradictory row", location="Aarhus"),
            "id": "aaaa0000-0000-4000-8000-0000000000c9",
        },
    ]
    transport, requests = static_transport(lever_payload(rows))
    clock = DualClock()
    service = make_service(engine, transport, clock, wall)
    client = make_client(engine, session_factory, service)
    before = dump_all_tables(session_factory)
    resp = client.post("/live/lookup", json={"source": "lever-veo"})
    body = resp.json()
    assert body["status"] == "ok"
    assert body["rejected_count"] == 1
    assert body["rows_returned"] == 1
    assert body["items"][0]["relevance"] is not None
    assert body["accounted_attempts"] == 1 and len(requests) == 1
    after = dump_all_tables(session_factory)
    # Only allowlisted request accounting changed — no catalog rows, no
    # embargoes, no provider-content anywhere.
    for table in after:
        if table == "provider_requests":
            assert len(after[table]) > len(before.get(table, []))
        else:
            assert after[table] == before.get(table, []), table
    assert scan_for_markers(session_factory, MARKERS) == []
    assert "ZZSYNTH" not in caplog.text
    assert "aaaa0000" not in caplog.text


def test_changing_relevance_order_never_triggers_provider_request(engine, session_factory) -> None:
    wall = WallClock()
    transport, requests = static_transport(lever_payload([lever_row(1, "Backend Developer")]))
    clock = DualClock()
    service = make_service(engine, transport, clock, wall)
    client = make_client(engine, session_factory, service)
    assert client.post("/live/lookup", json={"source": "lever-veo"}).json()["status"] == "ok"
    n_after_lookup = len(ledger_rows(session_factory))
    # A catalog relevance read afterwards makes zero provider requests.
    r = client.get("/jobs", params={"order": "relevance", "limit": 5})
    assert r.status_code == 200
    assert len(ledger_rows(session_factory)) == n_after_lookup
    assert len(requests) == 1
    # A second lookup (after the source interval) is exactly one more attempt:
    # ranking adds no requests of its own.
    wall.advance(60)
    clock.advance(60)
    assert client.post("/live/lookup", json={"source": "lever-veo"}).json()["status"] == "ok"
    assert len(requests) == 2
    assert len(ledger_rows(session_factory)) == n_after_lookup + 1


# ---------------------------------------------------------------------------
# Careers Denmark live search: ordinals across MCP pages, credit, links
# ---------------------------------------------------------------------------


def test_search_ranks_rows_across_pages_with_credit_and_link_semantics(
    engine, session_factory
) -> None:
    clock = DualClock()
    server = MockMcpServer(
        [
            page(
                [
                    job(
                        1,
                        title="Senior Platform Engineer",
                        location="Copenhagen",
                        source="Synthetic ATS",
                    ),
                    job(2, title="Junior Software Engineer", location="Copenhagen"),
                ],
                next_cursor="cursor-2",
            ),
            page([job(3, title="Backend Developer", location="Aarhus", source="Other ATS")]),
        ]
    )
    wall = WallClock()
    service = make_service(engine, None, clock, wall, mcp_server=server)
    client = make_client(engine, session_factory, service)
    before = dump_all_tables(session_factory)
    resp = client.post(
        "/live/search",
        json={"source": "careersdenmark", "query": "engineer", "area": "denmark", "pages": 2},
    )
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store, max-age=0"
    body = resp.json()
    assert body["status"] == "ok"
    assert body["pages_fetched"] == 2
    items = body["items"]
    assert [i["ordinal"] for i in items] == [0, 1, 2]  # across accepted MCP pages
    for i, item in enumerate(items):
        rel = item["relevance"]
        assert rel is not None and rel["scope"] == "live" and rel["sort_key"][-1] == i
    # Upstream credit preserved; original URL stays a LISTING link only.
    assert items[0]["upstream_source"] == "Synthetic ATS"
    assert items[0]["listing_url"] == "https://employer.example/jobs/1"
    assert items[0]["apply_url"] is None
    # Workplace evidence classifies; region/country leave eligibility unknown.
    assert dims(items[0])["geography"]["value"] == "local_area_mode_unknown"
    assert (
        dims(items[2])["geography"]["value"] == "local_outside_mode_unknown"
    )  # Aarhus: outside-area workplace, unknown mode
    # Request accounting unchanged: 3 attempts (init + notification + tool),
    # 1 logical tool call, 2 pages via one cursor follow-up... (tool calls = 2).
    assert body["accounted_attempts"] == 4  # init + notify + 2 tool POSTs
    assert body["tool_calls"] == 2
    assert body["http_requests"] == 4
    after = dump_all_tables(session_factory)
    for table in after:
        if table == "provider_requests":
            assert len(after[table]) > len(before.get(table, []))
        else:
            assert after[table] == before.get(table, []), table
    assert scan_for_markers(session_factory, MARKERS) == []


def test_search_partial_later_page_keeps_earlier_rows_ranked(engine, session_factory) -> None:
    clock = DualClock()
    # Valid first page, malformed second page: an explicit partial outcome
    # keeps the earlier accepted rows (still ranked) — no further pages.
    server = MockMcpServer(
        [
            page([job(1, title="Backend Developer", location="Copenhagen")], next_cursor="c2"),
            {"jobs": "not-a-list"},
        ]
    )
    wall = WallClock()
    service = make_service(engine, None, clock, wall, mcp_server=server)
    client = make_client(engine, session_factory, service)
    resp = client.post(
        "/live/search",
        json={"source": "careersdenmark", "query": "developer", "area": "copenhagen", "pages": 2},
    )
    body = resp.json()
    assert body["status"] == "partial"
    assert body["later_page_failed"] is True
    assert body["stop_reason"] == "page_failed"
    assert body["rows_returned"] == 1  # earlier page kept, still ranked
    assert body["items"][0]["relevance"] is not None
    assert body["items"][0]["relevance"]["scope"] == "live"
    assert body["items"][0]["ordinal"] == 0
    assert body["items"][0]["area_label"] == "area"
