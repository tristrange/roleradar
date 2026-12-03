"""M02A ingestion behavior: named scopes on runs, source-level run cadence,
and the Ashby board end-to-end path. Mocked HTTP against real PostgreSQL."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.config import SourceConfig
from roleradar.ingestion.service import IngestionService, SourceCadenceError
from roleradar.models import IngestionRun, RunOutcome, SourceOccurrence
from roleradar.providers.ashby import AshbyProvider
from roleradar.providers.freehire import FreehireProvider
from tests.conftest import (
    FakeClock,
    HttpBudgets,
    load_fixture,
    make_source_config,
    paged_transport,
)


def make_service_at(
    engine: Engine,
    http_budgets: HttpBudgets,
    transport: httpx.MockTransport,
    now: list[datetime],
    clock: FakeClock | None = None,
) -> IngestionService:
    clock = clock or FakeClock()
    return IngestionService(
        engine,
        http_budgets,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=lambda: now[0],
        client_factory=lambda **kwargs: httpx.Client(transport=transport, **kwargs),
    )


def freehire_scope_config(scope_name_params: dict[str, str]) -> SourceConfig:
    cfg = make_source_config("freehire")
    return SourceConfig(**{**cfg.__dict__, "scopes": {"remote-dk": scope_name_params}})


def test_named_scope_selects_request_params_and_is_recorded(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    cfg = freehire_scope_config({"work_mode": "remote", "countries": "DK"})
    requests: list[httpx.Request] = []
    transport = paged_transport(
        {"0": load_fixture("freehire", "page0.json"), "3": load_fixture("freehire", "page1.json")},
        request_log=requests,
    )
    service = make_service_at(engine, http_budgets, transport, [datetime.now(UTC)])
    provider = FreehireProvider(cfg)
    result = service.run(provider, cfg, 2, 3, scope_name="remote-dk")
    assert result.outcome is RunOutcome.COMPLETED
    for request in requests:
        assert request.url.params["work_mode"] == "remote"
        assert request.url.params["countries"] == "DK"
    with session_factory() as session:
        run = session.execute(
            select(IngestionRun).where(IngestionRun.id == result.run_id)
        ).scalar_one()
    assert run.scope["scope"] == "remote-dk"
    assert run.scope["params"]["countries"] == "DK"


def test_unknown_scope_raises_before_any_request(engine: Engine, http_budgets: HttpBudgets) -> None:
    cfg = make_source_config("freehire")
    requests: list[httpx.Request] = []
    transport = paged_transport({"0": load_fixture("freehire", "page0.json")}, request_log=requests)
    service = make_service_at(engine, http_budgets, transport, [datetime.now(UTC)])
    with pytest.raises(KeyError, match="unknown scope"):
        service.run(FreehireProvider(cfg), cfg, 1, 3, scope_name="nope")
    assert requests == []


def test_source_cadence_refuses_second_run_across_scopes(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    now = [datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)]
    cfg = SourceConfig(
        **{**make_source_config("jobicy").__dict__, "min_run_interval_seconds": 3660.0}
    )
    requests: list[httpx.Request] = []
    transport = paged_transport(
        {
            "": load_fixture("jobicy", "page0.json"),
            "synthetic-cursor-2": load_fixture("jobicy", "page1.json"),
        },
        first_key="",
        request_log=requests,
    )
    service = make_service_at(engine, http_budgets, transport, now)
    from roleradar.providers.jobicy import JobicyProvider

    provider = JobicyProvider(cfg, sleep=FakeClock().sleep, monotonic=FakeClock().monotonic)
    first = service.run(provider, cfg, 1, 3)
    assert first.outcome is RunOutcome.COMPLETED
    requests_after_first = len(requests)

    # Same source, different scope, within the cadence: refused, zero requests.
    other = SourceConfig(**{**cfg.__dict__, "scopes": {"eu": {"geo": "europe"}}})
    with pytest.raises(SourceCadenceError, match="minimum run interval"):
        service.run(provider, other, 1, 3, scope_name="eu")
    assert len(requests) == requests_after_first
    with session_factory() as session:
        runs = session.execute(select(func.count(IngestionRun.id))).scalar_one()
    assert runs == 1  # no run record was created for the refused invocation

    # After the cadence elapses, the run is allowed again.
    now[0] += timedelta(seconds=3700)
    second = service.run(provider, other, 1, 3, scope_name="eu")
    assert second.outcome is RunOutcome.COMPLETED


def test_cadence_zero_never_refuses(engine: Engine, http_budgets: HttpBudgets) -> None:
    now = [datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)]
    cfg = make_source_config("freehire")  # min_run_interval_seconds defaults to 0
    transport = paged_transport({"0": load_fixture("freehire", "page0.json")})
    service = make_service_at(engine, http_budgets, transport, now)
    provider = FreehireProvider(cfg)
    service.run(provider, cfg, 1, 3)
    service.run(provider, cfg, 1, 3)  # immediate replay is allowed


def make_ashby_config(key: str = "ashby-teton") -> SourceConfig:
    return SourceConfig(
        source_key=key,
        enabled=True,
        base_url="https://ashby.test/posting-api/job-board",
        page_size=100,
        display_name="Ashby — Teton AI",
        site_url="https://jobs.ashbyhq.com/teton",
        scope={"snapshot": "complete_board"},
        kind="ashby",
        adapter={"board": "teton", "employer_label": "Teton AI"},
    )


def ashby_transport(body: str) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/teton")
        return httpx.Response(200, text=body)

    return httpx.MockTransport(handler)


def test_ashby_board_run_persists_and_replays(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    cfg = make_ashby_config()
    transport = ashby_transport(load_fixture("ashby", "board.json"))
    service = make_service_at(engine, http_budgets, transport, [datetime.now(UTC)])
    provider = AshbyProvider(cfg)

    first = service.run(provider, cfg, 2, 100)
    assert first.outcome is RunOutcome.COMPLETED
    assert first.stop_reason == "exhausted"  # whole board in one page
    assert first.pages_committed == 1 and first.rows_inserted == 2

    with session_factory() as session:
        rows = session.execute(select(SourceOccurrence)).scalars().all()
        assert {r.source_key for r in rows} == {"ashby-teton"}
        by_id = {r.external_id: r for r in rows}
        assert by_id["synthetic-uuid-1"].employer_label == "Teton AI"
        assert (
            by_id["synthetic-uuid-1"].geography_text
            == "Copenhagen, Capital region, Denmark, Aarhus, Remote - Denmark"
        )
        run = session.execute(
            select(IngestionRun).where(IngestionRun.id == first.run_id)
        ).scalar_one()
        assert run.scope["params"] == {"snapshot": "complete_board"}

    replay = service.run(provider, cfg, 2, 100)
    assert replay.rows_inserted == 0 and replay.rows_updated == 2


def test_provider_pacing_never_exceeds_run_budget(
    engine: Engine, http_budgets: HttpBudgets
) -> None:
    """A 60s source interval with a 20s run budget: the second request's pacing
    wait is capped by the remaining budget and no request is sent past it."""
    from roleradar.config import HttpBudgets as _HB

    cfg = SourceConfig(
        **{**make_source_config("freehire").__dict__, "min_request_interval_seconds": 60.0}
    )
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(500, text="{}")

    transport = httpx.MockTransport(handler)
    budgets = _HB(
        connect_timeout_seconds=5.0,
        read_timeout_seconds=15.0,
        attempts_per_page=3,
        run_budget_seconds=20.0,
    )
    clock = FakeClock()
    now = [datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)]
    service = IngestionService(
        engine,
        budgets,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=lambda: now[0],
        client_factory=lambda **kwargs: httpx.Client(transport=transport, **kwargs),
    )
    result = service.run(
        FreehireProvider(cfg, sleep=clock.sleep, monotonic=clock.monotonic), cfg, 3, 3
    )
    assert result.stop_reason == "run_budget_exceeded"
    assert result.pages_committed == 0
    assert result.outcome is RunOutcome.FAILED
    # Only the first request was sent; the second pacing wait would have
    # slept past the 20s budget, so the run stopped instead.
    assert len(requests) == 1
    assert result.elapsed_ms <= 20_000


def test_ashby_malformed_board_is_partial_but_persists_valid_rows(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    cfg = make_ashby_config()
    transport = ashby_transport(load_fixture("ashby", "malformed.json"))
    service = make_service_at(engine, http_budgets, transport, [datetime.now(UTC)])
    result = service.run(AshbyProvider(cfg), cfg, 2, 100)
    assert result.outcome is RunOutcome.PARTIAL
    assert result.rows_inserted == 1 and result.rows_rejected == 3
    assert result.failure_summary == "rows_rejected:3"
    with session_factory() as session:
        occ = session.execute(select(SourceOccurrence)).scalars().all()
    assert [o.external_id for o in occ] == ["synthetic-uuid-5"]  # unlisted row not ingested
