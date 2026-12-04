"""M04A durable board-binding tests (ADR 0006): sync/verify of the registry
into `board_bindings`, immutability after acquisition, actionable conflict
failure BEFORE any provider request or catalog mutation, rebinding allowed
only before first acquisition, and preservation of evidence when a board's
fetch config is removed.

Synthetic fixtures only; no network.
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import func, select

from roleradar.catalog.planner import plan_catalog
from roleradar.catalog.service import apply_page
from roleradar.config import SourceConfig
from roleradar.domain import ObservationPage, SourceObservation
from roleradar.ingestion.service import IngestionService
from roleradar.models import BoardBinding, MatchEdge, Vacancy
from roleradar.providers.ashby import AshbyProvider
from roleradar.registry import (
    BoardBindingConflictError,
    BoardRef,
    sync_board_bindings,
    verify_board_bindings,
)
from tests.conftest import (
    GREENHOUSE_ACME_BOARD,
    FakeClock,
    registry_boards,
    registry_mc,
)

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
U1 = "11111111-1111-4111-8111-111111111111"
MC = registry_mc(boards=registry_boards(GREENHOUSE_ACME_BOARD))


def obs(external_id: str, title: str, **kwargs) -> SourceObservation:
    link = kwargs.pop("listing_url", f"https://jobs.ashbyhq.com/teton/{external_id}")
    return SourceObservation(external_id=external_id, title=title, listing_url=link, **kwargs)


def ashby_source_config(key: str = "ashby-teton", board: str = "teton") -> SourceConfig:
    return SourceConfig(
        source_key=key,
        enabled=True,
        base_url="https://api.ashbyhq.com/posting-api/job-board",
        page_size=100,
        display_name=key,
        site_url=f"https://jobs.ashbyhq.com/{board}",
        kind="ashby",
        adapter={"board": board},
        scope={"snapshot": "complete_board"},
    )


def bindings(session_factory) -> dict[str, BoardBinding]:
    with session_factory() as session:
        return {r.namespace: r for r in session.execute(select(BoardBinding)).scalars()}


def test_sync_creates_bindings_and_marks_populated(session_factory) -> None:
    with session_factory() as session:
        report = sync_board_bindings(session, MC.boards, NOW)
        session.commit()
    rows = bindings(session_factory)
    assert set(rows) == {"ashby-teton", "ashby-pandektes", "greenhouse-acme"}
    assert set(report.created) == set(rows)
    assert all(not r.populated for r in rows.values())  # nothing collected yet
    # idempotent second sync
    with session_factory() as session:
        report2 = sync_board_bindings(session, MC.boards, NOW)
        session.commit()
    assert report2.created == () and report2.updated == ()
    # collect data for ashby-teton, then sync marks it populated
    with session_factory() as session:
        apply_page(
            session,
            "ashby-teton",
            ObservationPage(observations=[obs(U1, "R")]),
            NOW,
            source_tier=0,
            matching=MC,
        )
        session.commit()
    with session_factory() as session:
        report3 = sync_board_bindings(session, MC.boards, NOW)
        session.commit()
    rows = bindings(session_factory)
    assert rows["ashby-teton"].populated is True
    assert rows["ashby-pandektes"].populated is False
    assert report3.marked_populated == ("ashby-teton",)


def test_populated_binding_is_immutable_conflict_raises_before_writes(session_factory) -> None:
    # seed + collect
    with session_factory() as session:
        sync_board_bindings(session, MC.boards, NOW)
        session.commit()
    with session_factory() as session:
        apply_page(
            session,
            "ashby-teton",
            ObservationPage(observations=[obs(U1, "R")]),
            NOW,
            source_tier=0,
            matching=MC,
        )
        session.commit()
    # config edit reassigns the POPULATED namespace to another tenant
    rogue = BoardRef(
        namespace="ashby-teton",
        employer_key="evil",
        vendor="ashby",
        endpoint_family="posting-api",
        region="global",
        tenant="evil-tenant",
    )
    conflicting = dict(MC.boards)
    conflicting["ashby-teton"] = rogue
    with session_factory() as session:
        before = {
            r.namespace: (r.tenant, r.populated)
            for r in session.execute(select(BoardBinding)).scalars()
        }
        with pytest.raises(BoardBindingConflictError, match="ashby-teton"):
            sync_board_bindings(session, conflicting, NOW)
        session.rollback()
        after = {
            r.namespace: (r.tenant, r.populated)
            for r in session.execute(select(BoardBinding)).scalars()
        }
        assert before == after  # nothing was written
        conflicts = verify_board_bindings(session, conflicting)
        assert conflicts and conflicts[0][0] == "ashby-teton"
        assert "evil-tenant" in str(conflicts[0][2])


def test_rebind_allowed_before_first_acquisition(session_factory) -> None:
    with session_factory() as session:
        sync_board_bindings(session, MC.boards, NOW)
        session.commit()
    # namespace not populated yet: rebind to a different tenant is allowed
    moved = BoardRef(
        namespace="greenhouse-acme",
        employer_key="acme",
        vendor="greenhouse",
        endpoint_family="board-api",
        region="global",
        tenant="acme-v2",
    )
    changed = dict(MC.boards)
    changed["greenhouse-acme"] = moved
    with session_factory() as session:
        report = sync_board_bindings(session, changed, NOW)
        session.commit()
    rows = bindings(session_factory)
    assert rows["greenhouse-acme"].tenant == "acme-v2"
    assert report.updated == ("greenhouse-acme",)


def test_service_run_fails_before_any_request_on_conflict(session_factory, engine) -> None:
    """A config edit reassigning a populated namespace stops the run with an
    actionable error BEFORE any provider request (zero requests) and before
    any catalog mutation (no run record)."""
    with session_factory() as session:
        sync_board_bindings(session, MC.boards, NOW)
        apply_page(
            session,
            "ashby-teton",
            ObservationPage(observations=[obs(U1, "R")]),
            NOW,
            source_tier=0,
            matching=MC,
        )
        session.commit()
    rogue = BoardRef(
        namespace="ashby-teton",
        employer_key="evil",
        vendor="ashby",
        endpoint_family="posting-api",
        region="global",
        tenant="evil-tenant",
    )
    conflicting = registry_mc(
        boards=(
            rogue,
            *[b for b in registry_boards(GREENHOUSE_ACME_BOARD) if b.namespace != "ashby-teton"],
        )
    )
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"jobs": []})

    clock = FakeClock()
    service = IngestionService(
        engine,
        __import__("roleradar.config", fromlist=["HttpBudgets"]).HttpBudgets(),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=lambda: NOW,
        client_factory=lambda **kw: httpx.Client(transport=httpx.MockTransport(handler), **kw),
        matching=conflicting,
    )
    provider = AshbyProvider(ashby_source_config(), sleep=clock.sleep, monotonic=clock.monotonic)
    with pytest.raises(BoardBindingConflictError, match="ashby-teton"):
        service.run(provider, ashby_source_config(), max_pages=1, page_size=100)
    assert requests == []  # zero provider requests
    with session_factory() as session:
        runs = session.execute(
            select(
                func.count(
                    __import__("roleradar.models", fromlist=["IngestionRun"]).IngestionRun.id
                )
            )
        ).scalar_one()
        assert runs == 0  # no run record was created (no catalog mutation)


def test_removing_board_from_config_preserves_evidence_and_obligations(session_factory) -> None:
    """Removing/pausing a board's fetch config keeps its durable binding, its
    occurrences, match evidence and removal obligations."""
    with session_factory() as session:
        sync_board_bindings(session, MC.boards, NOW)
        session.commit()
    with session_factory() as session:
        apply_page(
            session,
            "ashby-teton",
            ObservationPage(observations=[obs(U1, "R")]),
            NOW,
            source_tier=0,
            matching=MC,
        )
        session.commit()
    with session_factory() as session:
        apply_page(
            session,
            "freehire",
            ObservationPage(
                observations=[
                    SourceObservation(
                        external_id="fh-1",
                        title="R (mirror)",
                        upstream_source="ashby",
                        upstream_external_id=f"teton:{U1}",
                        listing_url="https://freehire.me/api/v1/go/fh-1",
                    )
                ]
            ),
            NOW,
            matching=MC,
        )
        session.commit()
    with session_factory() as session:
        v = session.execute(select(func.count(Vacancy.id))).scalar_one()
        m = session.execute(select(func.count(MatchEdge.id))).scalar_one()
        assert (v, m) == (1, 1)
    # config now omits ashby-teton entirely: binding preserved, planner still
    # resolves the namespace through the persisted binding
    reduced = registry_mc(boards=(), decoders=("freehire:ashby",))
    with session_factory() as session:
        sync_board_bindings(session, reduced.boards, NOW)  # must NOT delete
        session.commit()
    rows = bindings(session_factory)
    assert "ashby-teton" in rows and rows["ashby-teton"].populated is True
    with session_factory() as session:
        plan = plan_catalog(session, reduced)
        assert len(plan.groups) == 1 and len(plan.groups[0].members) == 2
    with session_factory() as session:
        v = session.execute(select(func.count(Vacancy.id))).scalar_one()
        m = session.execute(select(func.count(MatchEdge.id))).scalar_one()
        assert (v, m) == (1, 1)  # lawful match evidence intact
