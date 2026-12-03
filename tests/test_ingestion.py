"""Ingestion service tests against real PostgreSQL with mocked provider HTTP.

Covers replay idempotence, identity rules, failure modes, locking, budgets,
and page-rollback semantics required by the milestone acceptance checks.
"""

from __future__ import annotations

from datetime import UTC

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.ingestion.lock import IngestionLock, LockBusyError
from roleradar.ingestion.service import SourceDisabledError
from roleradar.models import IngestionRun, RunOutcome, RunStatus, SourceOccurrence, Vacancy
from roleradar.providers.freehire import FreehireProvider
from roleradar.providers.jobicy import JobicyProvider
from tests.conftest import (
    FakeClock,
    load_fixture,
    make_service,
    make_source_config,
    paged_transport,
)


def freehire_provider() -> FreehireProvider:
    return FreehireProvider(make_source_config("freehire"))


def jobicy_provider(clock: FakeClock) -> JobicyProvider:
    return JobicyProvider(
        make_source_config("jobicy"), sleep=clock.sleep, monotonic=clock.monotonic
    )


def freehire_pages() -> dict[str, str]:
    return {
        "0": load_fixture("freehire", "page0.json"),
        "3": load_fixture("freehire", "page1.json"),
    }


def jobicy_pages() -> dict[str, str]:
    return {
        "": load_fixture("jobicy", "page0.json"),
        "synthetic-cursor-2": load_fixture("jobicy", "page1.json"),
    }


def run_freehire(
    engine: Engine,
    http_budgets,
    transport: httpx.MockTransport,
    max_pages: int = 2,
    page_size: int = 3,
) -> object:
    service = make_service(engine, http_budgets, transport)
    return service.run(freehire_provider(), make_source_config("freehire"), max_pages, page_size)


def run_jobicy(
    engine: Engine,
    http_budgets,
    transport: httpx.MockTransport,
    clock: FakeClock | None = None,
    max_pages: int = 2,
    page_size: int = 3,
) -> object:
    clock = clock or FakeClock()
    service = make_service(engine, http_budgets, transport, clock=clock)
    return service.run(jobicy_provider(clock), make_source_config("jobicy"), max_pages, page_size)


def jobicy_transport(pages: dict[str, str]) -> httpx.MockTransport:
    return paged_transport(pages, first_key="")


def counts(session_factory: sessionmaker) -> tuple[int, int]:
    with session_factory() as session:
        vac = session.execute(select(func.count(Vacancy.id))).scalar_one()
        occ = session.execute(select(func.count(SourceOccurrence.id))).scalar_one()
        return vac, occ


# ---------------------------------------------------------------- replay


def test_freehire_two_page_run_persists_all_rows(engine, http_budgets, session_factory) -> None:
    result = run_freehire(engine, http_budgets, paged_transport(freehire_pages()))
    assert result.outcome is RunOutcome.COMPLETED
    assert result.stop_reason == "exhausted"
    assert result.pages_committed == 2
    assert result.rows_seen == 5
    assert result.rows_inserted == 5
    assert result.rows_rejected == 0
    assert counts(session_factory) == (5, 5)


def test_jobicy_two_page_run_persists_all_rows(engine, http_budgets, session_factory) -> None:
    result = run_jobicy(engine, http_budgets, jobicy_transport(jobicy_pages()))
    assert result.outcome is RunOutcome.COMPLETED
    assert result.stop_reason == "exhausted"
    assert result.rows_inserted == 5
    assert counts(session_factory) == (5, 5)


def test_replay_creates_no_new_occurrences_and_preserves_ids(
    engine, http_budgets, session_factory
) -> None:
    transport1 = paged_transport(freehire_pages())
    run_freehire(engine, http_budgets, transport1)
    with session_factory() as session:
        before = {
            (o.source_key, o.external_id): (
                o.id,
                o.vacancy_id,
                o.first_observed_at,
                o.title,
                o.listing_url,
            )
            for o in session.execute(select(SourceOccurrence)).scalars()
        }

    transport2 = paged_transport(freehire_pages())
    result = run_freehire(engine, http_budgets, transport2)
    assert result.rows_inserted == 0
    assert result.rows_updated == 5
    assert counts(session_factory) == (5, 5)

    with session_factory() as session:
        after = {
            (o.source_key, o.external_id): (
                o.id,
                o.vacancy_id,
                o.first_observed_at,
                o.title,
                o.listing_url,
            )
            for o in session.execute(select(SourceOccurrence)).scalars()
        }
    assert before == after  # stable IDs, first observation, unchanged claims


def test_replay_updates_only_changed_claims(engine, http_budgets, session_factory) -> None:
    run_freehire(engine, http_budgets, paged_transport(freehire_pages()))
    v2 = {
        "0": load_fixture("freehire", "page0_v2.json"),
        "3": load_fixture("freehire", "page1.json"),
    }
    result = run_freehire(engine, http_budgets, paged_transport(v2))
    assert result.rows_inserted == 0
    assert result.rows_updated == 5

    with session_factory() as session:
        changed = session.execute(
            select(SourceOccurrence).where(
                SourceOccurrence.external_id == "synthetic-backend-engineer-example-aps-001"
            )
        ).scalar_one()
        unchanged = session.execute(
            select(SourceOccurrence).where(
                SourceOccurrence.external_id == "synthetic-ml-engineer-dataworks-002"
            )
        ).scalar_one()
    assert changed.title == "Backend Engineer (Updated)"
    assert changed.listing_url == "https://ats.example.com/jobs/001-v2"
    assert changed.apply_url is not None and changed.apply_url.endswith("v=2")
    assert unchanged.title == "ML Engineer"
    assert unchanged.listing_url == "" or unchanged.listing_url is None
    # Verification is not performed in M01.
    assert changed.last_verified_at is None
    assert unchanged.last_verified_at is None


def test_jobicy_replay_updates_links_and_title(engine, http_budgets, session_factory) -> None:
    run_jobicy(engine, http_budgets, jobicy_transport(jobicy_pages()))
    v2 = {
        "": load_fixture("jobicy", "page0_v2.json"),
        "synthetic-cursor-2": load_fixture("jobicy", "page1.json"),
    }
    result = run_jobicy(engine, http_budgets, jobicy_transport(v2))
    assert result.rows_inserted == 0 and result.rows_updated == 5
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "9001")
        ).scalar_one()
    assert occ.title == "Synthetic Senior Python Developer"
    assert occ.listing_url == "https://jobicy.example.com/jobs/9001-synthetic-python-developer-v2"


# ---------------------------------------------------------------- identity


def test_same_external_id_across_two_sources_is_two_occurrences(
    engine, http_budgets, session_factory
) -> None:
    # Freehere slug "42" and Jobicy id 42 share the provider-ID string but not
    # the namespace: they must stay separate occurrences and vacancies.
    fh = {
        "0": '{"data": [{"public_slug": "42", "title": "FH Role", "company": "C", '
        '"apply_url": "https://freehire.me/api/v1/go/42", "work_mode": "onsite", '
        '"posted_at": "2026-12-01T00:00:00Z"}], "meta": {"total": 1, "limit": 3, "offset": 0}}'
    }
    run_freehire(engine, http_budgets, paged_transport(fh), max_pages=1)
    jc = {
        "": '{"jobCount": 1, "hasMore": false, "jobs": [{"id": 42, '
        '"url": "https://jobicy.example.com/jobs/42-x", "jobTitle": "JC Role", '
        '"companyName": "C", "jobType": ["Full-Time"], "jobGeo": "Denmark", '
        '"pubDate": "2026-12-01T00:00:00+00:00"}]}'
    }
    run_jobicy(engine, http_budgets, jobicy_transport(jc), max_pages=1)
    with session_factory() as session:
        occs = (
            session.execute(select(SourceOccurrence).order_by(SourceOccurrence.source_key))
            .scalars()
            .all()
        )
    assert [(o.source_key, o.external_id) for o in occs] == [("freehire", "42"), ("jobicy", "42")]
    assert occs[0].vacancy_id != occs[1].vacancy_id


def test_same_id_across_two_scopes_on_one_source_is_one_occurrence(
    engine, http_budgets, session_factory
) -> None:
    pages = freehire_pages()
    service = make_service(engine, http_budgets, paged_transport(pages))
    cfg = make_source_config("freehire")
    provider = freehire_provider()
    service.run(provider, cfg, 2, 3)
    # Second run with a different query scope (params differ) but same rows.
    other_scope_cfg = make_source_config("freehire")
    object.__setattr__(other_scope_cfg, "scope", {**other_scope_cfg.scope, "q": "engineer"})
    result = service.run(provider, other_scope_cfg, 2, 3)
    assert result.rows_inserted == 0
    assert result.rows_updated == 5
    assert counts(session_factory) == (5, 5)


def test_same_title_distinct_ids_are_separate_vacancies(
    engine, http_budgets, session_factory
) -> None:
    body = (
        '{"data": ['
        '{"public_slug": "slug-a", "title": "Same Title", "company": "C", "work_mode": "onsite"},'
        '{"public_slug": "slug-b", "title": "Same Title", "company": "C", "work_mode": "onsite"}'
        '], "meta": {"total": 2, "limit": 3, "offset": 0}}'
    )
    result = run_freehire(engine, http_budgets, paged_transport({"0": body}), max_pages=1)
    assert result.rows_inserted == 2
    vacancies, occurrences = counts(session_factory)
    assert vacancies == 2 and occurrences == 2


# ---------------------------------------------------------------- failure modes


def test_mixed_page_persists_valid_rows_and_marks_partial(
    engine, http_budgets, session_factory
) -> None:
    pages = {
        "0": load_fixture("freehire", "malformed.json"),
        "3": load_fixture("freehire", "page1.json"),
    }
    result = run_freehire(engine, http_budgets, paged_transport(pages))
    # A mixed valid/rejected page persists the valid rows but makes the run
    # partial: records were dropped, so the CLI exits nonzero.
    assert result.outcome is RunOutcome.PARTIAL
    assert result.stop_reason == "exhausted"
    assert result.failure_summary is not None and "rows_rejected:2" in result.failure_summary
    assert result.rows_seen == 5  # 3 + 2
    assert result.rows_rejected == 2
    assert result.rows_inserted == 3  # 1 valid + 2 from page 1
    assert counts(session_factory) == (3, 3)
    with session_factory() as session:
        run = session.execute(
            select(IngestionRun).where(IngestionRun.id == result.run_id)
        ).scalar_one()
        assert run.status is RunStatus.FINISHED
        assert run.outcome.value == "partial"


def test_invalid_envelope_fails_run_before_any_commit(
    engine, http_budgets, session_factory
) -> None:
    pages = {"0": load_fixture("freehire", "invalid_envelope.json")}
    result = run_freehire(engine, http_budgets, paged_transport(pages), max_pages=2)
    assert result.outcome is RunOutcome.FAILED
    assert result.pages_committed == 0
    assert result.failure_summary is not None and "invalid_response" in result.failure_summary
    assert counts(session_factory) == (0, 0)


def test_page_one_success_page_two_failure_is_partial_and_preserves_page_one(
    engine, http_budgets, session_factory
) -> None:
    def scripted(request: httpx.Request, n: int) -> httpx.Response:
        if n == 1:
            return httpx.Response(200, text=load_fixture("freehire", "page0.json"))
        return httpx.Response(500)

    transport = paged_transport({}, scripted=[scripted])
    result = run_freehire(engine, http_budgets, transport, max_pages=2)
    assert result.outcome is RunOutcome.PARTIAL
    assert result.stop_reason == "retry_exhausted"
    assert result.pages_committed == 1
    assert result.rows_inserted == 3
    # Earlier committed page is preserved; nothing is marked closed.
    vacancies, occurrences = counts(session_factory)
    assert (vacancies, occurrences) == (3, 3)
    with session_factory() as session:
        runs = session.execute(select(IngestionRun)).scalars().all()
        assert len(runs) == 1
        assert runs[0].status is RunStatus.FINISHED
        assert runs[0].outcome.value == "partial"
        assert runs[0].failure_summary is not None


def test_throttling_is_retried_with_retry_after(engine, http_budgets, session_factory) -> None:
    calls = {"n": 0}

    def scripted(request: httpx.Request, n: int) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] <= 2:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return httpx.Response(200, text=load_fixture("freehire", "page0.json"))

    transport = paged_transport({}, scripted=[scripted])
    clock = FakeClock()
    service = make_service(engine, http_budgets, transport, clock=clock)
    result = service.run(freehire_provider(), make_source_config("freehire"), 1, 3)
    assert result.outcome is RunOutcome.COMPLETED
    assert result.retry_count == 2
    assert result.rows_inserted == 3
    # Retry-After of 1s is honored (wait >= 1s each time).
    assert len(clock.slept) == 2 and all(w >= 1.0 for w in clock.slept)


def test_timeout_then_retry_exhaustion_fails_run(engine, http_budgets, session_factory) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    result = run_freehire(engine, http_budgets, httpx.MockTransport(handler))
    assert result.outcome is RunOutcome.FAILED
    assert result.stop_reason == "retry_exhausted"
    assert result.retry_count == 3
    assert counts(session_factory) == (0, 0)


def test_repeated_cursor_stops_run(engine, http_budgets, session_factory) -> None:
    # A jobicy page that always returns the same nextCursor must be rejected.
    loop = (
        '{"jobCount": 1, "hasMore": true, "nextCursor": "same-cursor", "jobs": ['
        '{"id": 1, "url": "https://jobicy.example.com/jobs/1-x", "jobTitle": "Loop", '
        '"companyName": "C", "jobType": ["Full-Time"], "jobGeo": "Denmark", '
        '"pubDate": "2026-12-01T00:00:00+00:00"}]}'
    )
    result = run_jobicy(
        engine, http_budgets, jobicy_transport({"": loop, "same-cursor": loop}), max_pages=5
    )
    assert result.outcome is RunOutcome.PARTIAL
    assert result.stop_reason == "repeated_cursor"
    # The repeated cursor is fetched once more, then rejected: no infinite loop,
    # and the single row is inserted once and updated once, never duplicated.
    assert result.pages_committed == 2
    assert result.rows_inserted == 1
    assert result.rows_updated == 1
    assert counts(session_factory) == (1, 1)


def test_run_budget_stops_retrying(engine, session_factory) -> None:
    from roleradar.config import HttpBudgets

    budgets = HttpBudgets(
        connect_timeout_seconds=5.0,
        read_timeout_seconds=15.0,
        attempts_per_page=5,
        run_budget_seconds=2.0,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "30"})

    clock = FakeClock()
    service = make_service(engine, budgets, httpx.MockTransport(handler), clock=clock)
    result = service.run(freehire_provider(), make_source_config("freehire"), 3, 3)
    assert result.stop_reason == "run_budget_exceeded"
    assert result.outcome is RunOutcome.FAILED
    # Stopped instead of sleeping 30s: total slept stays within the budget.
    assert sum(clock.slept) <= 2.0 + 1e-9


def test_empty_response_is_valid_zero_match(engine, http_budgets, session_factory) -> None:
    result = run_freehire(
        engine,
        http_budgets,
        paged_transport({"0": load_fixture("freehire", "empty.json")}),
        max_pages=2,
    )
    assert result.outcome is RunOutcome.COMPLETED
    assert result.stop_reason == "empty_result"
    assert result.pages_committed == 1
    assert result.rows_seen == 0
    assert counts(session_factory) == (0, 0)


def test_max_pages_bound_is_reported(engine, http_budgets, session_factory) -> None:
    # meta.total=104 would allow many pages; the bound stops at 2.
    big = load_fixture("freehire", "page0.json").replace('"total": 5', '"total": 104')
    pages = {"0": big, "3": big.replace('"offset": 0', '"offset": 3')}
    result = run_freehire(engine, http_budgets, paged_transport(pages), max_pages=2)
    assert result.outcome is RunOutcome.COMPLETED
    assert result.stop_reason == "max_pages"
    assert result.pages_committed == 2


def test_page_write_failure_is_infrastructure_and_finalizes_run(
    engine, http_budgets, session_factory, monkeypatch
) -> None:
    # M03C: a failure in the catalog write path (catalog + database only, no
    # provider code) is infrastructure, never an ordinary partial source run.
    # The page rolls back, the run is finalized distinctly with the already
    # committed counters (page one preserved, not left 'running'), and the
    # error propagates as InfrastructureError so the pass stops.
    import roleradar.ingestion.service as service_module
    from roleradar.ingestion.lock import InfrastructureError

    pages = freehire_pages()
    calls = {"n": 0}
    real_apply_page = service_module.apply_page

    def flaky_apply_page(session, source_key, page, observed_at, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("simulated catalog failure")
        return real_apply_page(session, source_key, page, observed_at, **kwargs)

    monkeypatch.setattr(service_module, "apply_page", flaky_apply_page)
    service = make_service(engine, http_budgets, paged_transport(pages))
    with pytest.raises(InfrastructureError) as excinfo:
        service.run(freehire_provider(), make_source_config("freehire"), 2, 3)
    assert excinfo.value.category == "catalog"
    assert counts(session_factory) == (3, 3)  # first page preserved
    with session_factory() as session:
        run = session.execute(select(IngestionRun)).scalar_one()
        assert run.status is RunStatus.FINISHED  # not left 'running'
        assert run.outcome is RunOutcome.FAILED  # never claimed as success/partial
        assert run.stop_reason == "infrastructure_error"
        assert run.failure_summary == "infrastructure_error:catalog"
        assert run.pages_committed == 1
        assert run.rows_inserted == 3


def test_each_request_is_bounded_by_remaining_run_budget(engine, session_factory) -> None:
    from roleradar.config import HttpBudgets

    budgets = HttpBudgets(
        connect_timeout_seconds=5.0,
        read_timeout_seconds=15.0,
        attempts_per_page=3,
        run_budget_seconds=20.0,
    )
    # Every response "takes" 10s of the fake clock; with a 20s budget the run
    # may start a second request (10s remaining) but never a third.
    big = load_fixture("freehire", "page0.json").replace('"total": 5', '"total": 500')
    pages = {"0": big, "3": big.replace('"offset": 0', '"offset": 3')}
    seen_timeouts: list[float] = []
    clock = FakeClock()

    def handler(request: httpx.Request) -> httpx.Response:
        timeout = request.extensions.get("timeout", {})
        seen_timeouts.append(float(timeout.get("read", -1)))
        clock.advance(10.0)  # simulate a slow response
        position = request.url.params.get("offset", "0")
        return httpx.Response(200, text=pages[position])

    service = make_service(engine, budgets, httpx.MockTransport(handler), clock=clock)
    result = service.run(freehire_provider(), make_source_config("freehire"), 5, 3)
    assert result.stop_reason == "run_budget_exceeded"
    assert result.outcome is RunOutcome.PARTIAL
    assert result.pages_committed == 2
    assert len(seen_timeouts) == 2  # no third request past the budget
    # The second request was bounded by the remaining 10s, not the full 15s.
    assert seen_timeouts[0] == 15.0
    assert seen_timeouts[1] == 10.0


# ---------------------------------------------------------------- isolation, lock, config


def test_disabled_source_makes_zero_requests(engine, http_budgets) -> None:
    requests: list[httpx.Request] = []
    transport = paged_transport(freehire_pages(), request_log=requests)
    service = make_service(engine, http_budgets, transport)
    cfg = make_source_config("freehire", enabled=False)
    with pytest.raises(SourceDisabledError):
        service.run(freehire_provider(), cfg, 2, 3)
    assert requests == []


def test_second_invocation_under_lock_fails(engine, http_budgets, session_factory) -> None:
    with IngestionLock(engine):
        service = make_service(engine, http_budgets, paged_transport(freehire_pages()))
        with pytest.raises(LockBusyError):
            service.run(freehire_provider(), make_source_config("freehire"), 1, 3)


def test_stale_running_run_is_reconciled_on_next_lock(
    engine, http_budgets, session_factory
) -> None:
    from datetime import datetime

    with session_factory() as session:
        stale = IngestionRun(
            source_key="freehire",
            scope={"params": {}},
            status=RunStatus.RUNNING,
            outcome=None,
            stop_reason=None,
            started_at=datetime.now(UTC),
            finished_at=None,
            elapsed_ms=None,
            max_pages=2,
            page_size=3,
            pages_committed=0,
            rows_seen=0,
            rows_rejected=0,
            rows_inserted=0,
            rows_updated=0,
            retry_count=0,
            failure_summary=None,
        )
        session.add(stale)
        session.commit()

    with IngestionLock(engine):  # acquisition reconciles the stale run
        pass

    with session_factory() as session:
        run = session.execute(select(IngestionRun)).scalar_one()
    assert run.status is RunStatus.FINISHED
    assert run.outcome.value == "failed"
    assert run.stop_reason == "interrupted"


def test_run_records_scope_and_counters(engine, http_budgets, session_factory) -> None:
    result = run_freehire(engine, http_budgets, paged_transport(freehire_pages()))
    with session_factory() as session:
        run = session.execute(
            select(IngestionRun).where(IngestionRun.id == result.run_id)
        ).scalar_one()
    assert run.source_key == "freehire"
    scope = run.scope
    assert isinstance(scope, dict)
    params = scope["params"]
    assert isinstance(params, dict) and params["cities"] == "Copenhagen"
    assert run.max_pages == 2 and run.page_size == 3
    assert run.pages_committed == 2 and run.rows_inserted == 5
    assert run.elapsed_ms is not None and run.finished_at is not None
