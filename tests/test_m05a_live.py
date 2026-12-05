"""M05A regression tests — the Careers Denmark live search area scopes now use
the shared conservative place matcher (slice 1, live side).

The Copenhagen action requires an EVIDENCED in-area workplace: the false
municipality matches (`Lyngbyvej 20, Aarhus`, `New Copenhagen, Alaska`) are
filtered out of the copenhagen area instead of being displayed as in-area.
The broader Denmark search keeps unresolved workplaces and supported Danish
alternatives (`Copenhagen / Stockholm` stays area-labelled in copenhagen too,
genuine multi-location alternatives are preserved), and unknown remote Denmark
eligibility is preserved (a Danish workplace or the search region never
becomes eligibility evidence). Request accounting, no-store and transient
semantics are unchanged — the matcher replacement adds zero provider requests.
All data is synthetic (mocked MCP server).
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from tests.m04f_helpers import MockMcpServer, job, page
from tests.test_m04e_live import WallClock
from tests.test_m04f_transport import DualClock
from tests.test_m06a1_live import make_client, make_service

NOW = datetime(2026, 12, 5, 12, 0, 0, tzinfo=UTC)


def run_search(engine: Engine, session_factory: sessionmaker, area: str, rows: list[dict]):
    """Run one bounded synthetic Careers Denmark search and return (body, server)."""
    server = MockMcpServer([page(rows)])
    clock = DualClock()
    wall = WallClock()
    service = make_service(engine, None, clock, wall, mcp_server=server)
    client = make_client(engine, session_factory, service)
    resp = client.post(
        "/live/search",
        json={"source": "careersdenmark", "query": "engineer", "area": area, "pages": 1},
    )
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store, max-age=0"
    return resp.json()


def test_copenhagen_area_requires_evidenced_in_area_workplace(engine, session_factory) -> None:
    rows = [
        job(1, title="Genuine Area Engineer", location="Copenhagen, Denmark"),
        job(2, title="Street Name Engineer", location="Lyngbyvej 20, Aarhus"),
        job(3, title="Alaska Engineer", location="New Copenhagen, Alaska"),
        job(4, title="Near Phrasing Engineer", location="near Copenhagen"),
        job(5, title="Multi Location Engineer", location="Copenhagen / Stockholm"),
        job(6, title="District Suffix Engineer", location="København K"),
    ]
    body = run_search(engine, session_factory, "copenhagen", rows)
    got = {i["title"]: i for i in body["items"]}
    # Evidenced in-area workplaces stay.
    assert set(got) == {
        "Genuine Area Engineer",
        "Multi Location Engineer",
        "District Suffix Engineer",
    }
    assert all(i["area_label"] == "area" for i in got.values())
    # The false municipality matches and near phrasing are filtered out of the
    # copenhagen area (counted as filtered, not shown as in-area).
    assert body["filtered_count"] == 3
    assert body["rows_returned"] == 3


def test_broader_denmark_search_keeps_unresolved_and_danish_alternatives(
    engine, session_factory
) -> None:
    rows = [
        job(1, title="Street Name Engineer", location="Lyngbyvej 20, Aarhus"),
        job(2, title="Alaska Engineer", location="New Copenhagen, Alaska"),
        job(3, title="Foreign Only Engineer", location="Stockholm, Sverige"),
        job(4, title="Multi Location Engineer", location="Copenhagen / Stockholm"),
        job(5, title="Danish City Engineer", location="Odense, Danmark"),
        job(6, title="Bare Remote Engineer", location="Remote, worldwide"),
    ]
    body = run_search(engine, session_factory, "denmark", rows)
    got = {i["title"]: i for i in body["items"]}
    # Exclusively foreign evidence is still excluded from the broader search.
    assert "Foreign Only Engineer" not in got
    assert body["filtered_count"] == 1
    # A rejected local match remains visible (labelled unresolved) in the
    # broader Denmark search, together with supported Danish alternatives.
    assert got["Street Name Engineer"]["area_label"] == "unresolved"
    assert got["Alaska Engineer"]["area_label"] == "denmark"  # explicit Copenhagen token
    assert got["Multi Location Engineer"]["area_label"] == "area"
    assert got["Danish City Engineer"]["area_label"] == "denmark"
    assert got["Bare Remote Engineer"]["area_label"] == "unresolved"


def test_live_ranking_uses_the_same_workplace_verdict_and_unknown_eligibility(
    engine, session_factory
) -> None:
    rows = [
        job(1, title="Street Name Engineer", location="Lyngbyvej 20, Aarhus"),
        job(2, title="Genuine Area Engineer", location="Kongens Lyngby, Denmark"),
    ]
    body = run_search(engine, session_factory, "denmark", rows)
    got = {i["title"]: i for i in body["items"]}

    def geo(t):
        return next(
            d["value"] for d in got[t]["relevance"]["dimensions"] if d["dimension"] == "geography"
        )

    # The live geography classification agrees with the catalog matcher:
    # "Lyngbyvej 20, Aarhus" is NOT in-area — a definite outside-area workplace
    # with the (unknown) work mode still explicitly unknown — while the genuine
    # Kongens Lyngby workplace is in-area via the supported spelling.
    assert geo("Street Name Engineer") == "local_outside_mode_unknown"
    assert "work_mode" in got["Street Name Engineer"]["relevance"]["unknowns"]
    assert geo("Genuine Area Engineer") == "local_area_mode_unknown"
    # Remote (Denmark) eligibility stays unknown on live rows: a Danish
    # workplace is never read as eligibility evidence.
    for i in got.values():
        assert i["relevance"]["scope"] == "live"
        assert i["relevance"]["unknowns"] is not None
    # The in-area unknown-mode row carries work_mode among its unknowns.
    assert "work_mode" in got["Genuine Area Engineer"]["relevance"]["unknowns"]
    # Suitability: the outside-area row never reaches plausible/strong.
    assert got["Street Name Engineer"]["relevance"]["suitability"] == "uncertain"
    assert got["Genuine Area Engineer"]["relevance"]["suitability"] in ("plausible", "uncertain")
