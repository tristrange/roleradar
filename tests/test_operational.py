"""M02D operational ingestion: cross-invocation request limits, scope
rotation, `ingest --all`, the local scheduler, retention enforcement, and the
evaluation report. Mocked HTTP against real PostgreSQL; no external calls."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from threading import Event

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.catalog.retention import enforce_retention
from roleradar.catalog.service import apply_page
from roleradar.config import (
    ApiSettings,
    AreaSettings,
    Config,
    DatabaseSettings,
    HttpBudgets,
    MatchingSettings,
    RetentionPolicy,
    SourceConfig,
)
from roleradar.domain import ObservationPage, SourceObservation, WorkMode
from roleradar.ingestion.ledger import RequestLedger
from roleradar.ingestion.lock import IngestionLock, LockBusyError
from roleradar.ingestion.report import evaluation_report
from roleradar.ingestion.scheduler import run_all_pass, run_schedule
from roleradar.ingestion.service import (
    NEXT_SCOPE,
    IngestionService,
    SourceCadenceError,
    source_eligibility,
)
from roleradar.models import (
    IngestionRun,
    MatchEdge,
    OccurrenceRemoval,
    ProviderRequest,
    RunOutcome,
    SourceOccurrence,
    Vacancy,
    VacancyState,
)
from roleradar.providers.freehire import FreehireProvider
from tests.conftest import (
    GREENHOUSE_ACME_BOARD,
    FakeClock,
    load_fixture,
    registry_boards,
    registry_mc,
)

NOW0 = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
HOSTS = frozenset({"freehire.test", "slow.test", "jobicy.test"})
MC = registry_mc(hosts=HOSTS, boards=registry_boards(GREENHOUSE_ACME_BOARD))


def fh_config(
    key: str = "freehire",
    *,
    enabled: bool = True,
    scopes: dict[str, dict[str, str]] | None = None,
    cadence: float = 0.0,
    min_interval: float = 0.0,
    window_cap: int = 0,
    window_seconds: float = 60.0,
    retention: RetentionPolicy | None = None,
    base_url: str = "https://freehire.test/api/v1/jobs/search",
    kind: str = "freehire",
) -> SourceConfig:
    return SourceConfig(
        source_key=key,
        kind=kind,
        enabled=enabled,
        base_url=base_url,
        page_size=3,
        display_name=key,
        site_url="https://freehire.test",
        scopes=scopes if scopes is not None else {"default": {"q": "software"}},
        min_request_interval_seconds=min_interval,
        min_run_interval_seconds=cadence,
        max_requests_in_window=window_cap,
        request_window_seconds=window_seconds,
        retention=retention or RetentionPolicy(),
    )


def make_config(sources: dict[str, SourceConfig], http: HttpBudgets) -> Config:
    return Config(
        database=DatabaseSettings(url="postgresql+psycopg://unused"),
        api=ApiSettings(),
        http=http,
        area=AreaSettings(),
        matching=MatchingSettings(),
        sources=sources,
    )


def make_service(
    engine: Engine,
    http: HttpBudgets,
    transport: httpx.MockTransport,
    now: list[datetime],
    clock: FakeClock | None = None,
) -> IngestionService:
    clock = clock or FakeClock()
    return IngestionService(
        engine,
        http,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=lambda: now[0],
        client_factory=lambda **kwargs: httpx.Client(transport=transport, **kwargs),
        matching=MC,
    )


def two_host_transport(
    requests: list[httpx.Request], freehire_pages: dict[str, str] | None = None
) -> httpx.MockTransport:
    pages = freehire_pages or {"0": load_fixture("freehire", "page0.json")}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if "slow.test" in request.url.host:
            return httpx.Response(200, text=load_fixture("freehire", "page0.json"))
        position = request.url.params.get("offset") or "0"
        body = pages.get(position)
        if body is None:
            return httpx.Response(404, json={"error": "unknown page"})
        return httpx.Response(200, text=body)

    return httpx.MockTransport(handler)


# ---------------------------------------------------------------------------
# Cross-invocation request limits (persistent ledger)
# ---------------------------------------------------------------------------


def test_request_ledger_paces_across_separate_invocations(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    """M02B finding 1: the per-instance pacing gate resets between invocations;
    the persistent ledger must keep enforcing the source minimum interval."""
    now = [NOW0]
    clock = FakeClock()
    cfg = fh_config(min_interval=5.0)
    requests: list[httpx.Request] = []
    transport = two_host_transport(requests)
    service = make_service(engine, http_budgets, transport, now, clock)
    # Two separate invocations, each with a FRESH provider instance (as the CLI
    # builds one per run), same clock time: the second run's first request must
    # still wait for the interval since the first run's request.
    r1 = service.run(FreehireProvider(cfg, sleep=clock.sleep, monotonic=clock.monotonic), cfg, 1, 3)
    assert r1.outcome is RunOutcome.COMPLETED
    assert clock.slept == []  # first-ever request: no wait
    r2 = service.run(FreehireProvider(cfg, sleep=clock.sleep, monotonic=clock.monotonic), cfg, 1, 3)
    assert r2.outcome is RunOutcome.COMPLETED
    assert clock.slept == [5.0]  # paced from the LEDGER, not the fresh gate
    assert len(requests) == 2
    with session_factory() as session:
        rows = session.execute(select(func.count(ProviderRequest.id))).scalar_one()
    assert rows == 2  # every sent request is recorded


def test_request_window_cap_blocks_across_invocations(
    engine: Engine, session_factory: sessionmaker
) -> None:
    """A rolling window cap (source level) holds across separate invocations:
    once the cap is reached, the next invocation's request waits for a slot and,
    with a small run budget, is never sent."""
    budgets = HttpBudgets(
        connect_timeout_seconds=5.0,
        read_timeout_seconds=15.0,
        attempts_per_page=1,
        run_budget_seconds=5.0,
    )
    now = [NOW0]
    clock = FakeClock()
    cfg = fh_config(min_interval=0.0, window_cap=2, window_seconds=60.0)
    requests: list[httpx.Request] = []
    transport = two_host_transport(requests)
    service = make_service(engine, budgets, transport, now, clock)
    for _ in range(2):
        result = service.run(
            FreehireProvider(cfg, sleep=clock.sleep, monotonic=clock.monotonic), cfg, 1, 3
        )
        assert result.outcome is RunOutcome.COMPLETED
        now[0] += timedelta(seconds=1)
    # Third invocation: 2 requests already inside the 60s window -> must wait
    # ~58s, which exceeds the 5s run budget -> no request is sent.
    result = service.run(
        FreehireProvider(cfg, sleep=clock.sleep, monotonic=clock.monotonic), cfg, 1, 3
    )
    assert result.stop_reason == "run_budget_exceeded"
    assert len(requests) == 2
    with session_factory() as session:
        rows = session.execute(select(func.count(ProviderRequest.id))).scalar_one()
    assert rows == 2


def test_ledger_prune_removes_old_rows(engine: Engine, session_factory: sessionmaker) -> None:
    now = [NOW0]
    ledger = RequestLedger(engine, now=lambda: now[0])
    ledger.record("freehire", "freehire.test")
    now[0] += timedelta(days=31)
    ledger.record("freehire", "freehire.test")
    assert ledger.prune() == 1
    with session_factory() as session:
        rows = session.execute(select(func.count(ProviderRequest.id))).scalar_one()
    assert rows == 1


# ---------------------------------------------------------------------------
# Scope rotation
# ---------------------------------------------------------------------------


def test_next_scope_rotates_deterministically_and_is_observable(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    now = [NOW0]
    clock = FakeClock()
    scopes = {"alpha": {"q": "a"}, "beta": {"q": "b"}, "gamma": {"q": "c"}}
    cfg = fh_config(scopes=scopes)
    requests: list[httpx.Request] = []
    transport = two_host_transport(requests)
    service = make_service(engine, http_budgets, transport, now, clock)
    seen: list[str] = []
    for _ in range(4):
        result = service.run(
            FreehireProvider(cfg, sleep=clock.sleep, monotonic=clock.monotonic),
            cfg,
            1,
            3,
            scope_name=NEXT_SCOPE,
        )
        assert result.outcome is RunOutcome.COMPLETED
        seen.append(result.scope_name)
        now[0] += timedelta(seconds=10)
    # Never-run scopes first (sorted), then least-recently-run rotation.
    assert seen == ["alpha", "beta", "gamma", "alpha"]
    with session_factory() as session:
        runs = (
            session.execute(select(IngestionRun).where(IngestionRun.source_key == "freehire"))
            .scalars()
            .all()
        )
    assert [r.scope["scope"] for r in runs] == seen
    assert all(r.scope.get("requested_scope") == NEXT_SCOPE for r in runs)
    # Rotation used each scope's own params.
    params_by_scope = {r.scope["scope"]: r.scope["params"]["q"] for r in runs}
    assert params_by_scope == {"alpha": "a", "beta": "b", "gamma": "c"}


# ---------------------------------------------------------------------------
# ingest --all (run_all_pass)
# ---------------------------------------------------------------------------


def test_run_all_pass_skips_disabled_and_cadence_sources(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    now = [NOW0]
    clock = FakeClock()
    requests: list[httpx.Request] = []
    transport = two_host_transport(requests)
    config = make_config(
        {
            "freehire": fh_config(scopes={"default": {"q": "software"}, "remote": {"q": "remote"}}),
            "off": fh_config("off", enabled=False, base_url="https://off.test/api"),
            "slow": fh_config("slow", cadence=3600.0, base_url="https://slow.test/api"),
        },
        http_budgets,
    )
    code, passes = run_all_pass(
        engine,
        http_budgets,
        config,
        max_pages=1,
        matching=MC,
        source_tiers={},
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=lambda: now[0],
        client_factory=lambda **kwargs: httpx.Client(transport=transport, **kwargs),
        log=lambda line: None,
    )
    assert code == 0
    by_key = {p.source_key: p for p in passes}
    assert by_key["freehire"].status == "ran" and by_key["freehire"].outcome is RunOutcome.COMPLETED
    assert by_key["slow"].status == "ran"
    # The disabled source is not even in the pass list (zero requests, skipped).
    assert "off" not in by_key
    assert all("off.test" not in r.url.host for r in requests)
    assert len(requests) == 2  # freehire + slow only

    # Second pass immediately: "slow" is within its cadence -> skipped, no run
    # record, zero new requests. "freehire" (cadence 0) runs again, rotating to
    # its second scope.
    requests.clear()
    code, passes = run_all_pass(
        engine,
        http_budgets,
        config,
        max_pages=1,
        matching=MC,
        source_tiers={},
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=lambda: now[0],
        client_factory=lambda **kwargs: httpx.Client(transport=transport, **kwargs),
        log=lambda line: None,
    )
    assert code == 0
    by_key = {p.source_key: p for p in passes}
    assert by_key["slow"].status == "cadence-skip"
    assert by_key["freehire"].status == "ran" and by_key["freehire"].scope_name == "remote"
    assert len(requests) == 1
    with session_factory() as session:
        slow_runs = session.execute(
            select(func.count(IngestionRun.id)).where(IngestionRun.source_key == "slow")
        ).scalar_one()
    assert slow_runs == 1  # the cadence refusal created no run record


def test_run_all_pass_raises_lock_busy_when_lock_held(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    config = make_config({"freehire": fh_config()}, http_budgets)
    with IngestionLock(engine), pytest.raises(LockBusyError):
        run_all_pass(
            engine,
            http_budgets,
            config,
            max_pages=1,
            matching=MC,
            source_tiers={},
            client_factory=lambda **kwargs: httpx.Client(
                transport=httpx.MockTransport(lambda r: httpx.Response(200, text="{}"))
            ),
            log=lambda line: None,
        )


def test_run_all_pass_exit_1_on_partial_run(engine: Engine, http_budgets: HttpBudgets) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    config = make_config({"freehire": fh_config()}, http_budgets)
    code, passes = run_all_pass(
        engine,
        http_budgets,
        config,
        max_pages=1,
        matching=MC,
        source_tiers={},
        client_factory=lambda **kwargs: httpx.Client(
            transport=httpx.MockTransport(handler), **kwargs
        ),
        log=lambda line: None,
    )
    assert code == 1
    assert passes[0].outcome is RunOutcome.FAILED


# ---------------------------------------------------------------------------
# Scheduler: missed runs, clean shutdown
# ---------------------------------------------------------------------------


def test_source_eligibility_ignores_missed_ticks_no_backlog(
    engine: Engine, session_factory: sessionmaker
) -> None:
    """A Mac that slept through several cadence windows becomes eligible exactly
    once on wake; eligibility never accumulates a catch-up backlog."""
    now = [NOW0]
    clock = FakeClock()
    cfg = fh_config("slow", cadence=3600.0, base_url="https://slow.test/api")
    requests: list[httpx.Request] = []
    transport = two_host_transport(requests)
    http = HttpBudgets()
    service = make_service(engine, http, transport, now, clock)
    service.run(FreehireProvider(cfg, sleep=clock.sleep, monotonic=clock.monotonic), cfg, 1, 3)
    # Three hours pass (Mac asleep): eligible once, next eligible = last run +
    # cadence. Not 3 runs.
    now[0] += timedelta(hours=3)
    eligible, next_at = source_eligibility(session_factory, cfg, now[0])
    assert eligible is True
    assert next_at == NOW0 + timedelta(seconds=3600)
    code, passes = run_all_pass(
        engine,
        http,
        make_config({"slow": cfg}, http),
        max_pages=1,
        matching=MC,
        source_tiers={},
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=lambda: now[0],
        client_factory=lambda **kwargs: httpx.Client(transport=transport, **kwargs),
        log=lambda line: None,
    )
    assert code == 0 and passes[0].status == "ran"
    with session_factory() as session:
        runs = session.execute(
            select(func.count(IngestionRun.id)).where(IngestionRun.source_key == "slow")
        ).scalar_one()
    assert runs == 2  # exactly one catch-up-free run, not one per missed hour
    eligible, next_at = source_eligibility(session_factory, cfg, now[0])
    assert eligible is False
    assert next_at == now[0] + timedelta(seconds=3600)


def test_run_schedule_ticks_and_stops_cleanly(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    now = [NOW0]
    clock = FakeClock()
    requests: list[httpx.Request] = []
    transport = two_host_transport(requests)
    config = make_config(
        {
            "freehire": fh_config(),
            "slow": fh_config("slow", cadence=3600.0, base_url="https://slow.test/api"),
        },
        http_budgets,
    )
    lines: list[str] = []
    code = run_schedule(
        engine,
        http_budgets,
        config,
        tick_seconds=10.0,
        max_pages=1,
        max_ticks=2,
        matching=MC,
        source_tiers={},
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=lambda: now[0],
        client_factory=lambda **kwargs: httpx.Client(transport=transport, **kwargs),
        log=lines.append,
    )
    assert code == 0
    # Two ticks: freehire ran both times (cadence 0), slow only on tick 1.
    assert len(requests) == 3
    assert any("stopped after 2 tick(s)" in line for line in lines)


def test_run_schedule_stops_immediately_when_event_set(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    config = make_config({"freehire": fh_config()}, http_budgets)
    stop = Event()
    stop.set()
    requests: list[httpx.Request] = []
    code = run_schedule(
        engine,
        http_budgets,
        config,
        tick_seconds=1.0,
        max_pages=1,
        max_ticks=0,
        stop_event=stop,
        matching=MC,
        source_tiers={},
        client_factory=lambda **kwargs: httpx.Client(
            transport=two_host_transport(requests), **kwargs
        ),
        log=lambda line: None,
    )
    assert code == 0
    assert requests == []  # clean shutdown before the first tick: zero requests


def test_jobicy_style_cadence_allows_one_pass_per_hour_across_scopes(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    """Several geographic scopes configured, but at most one automated pass per
    hour: the schedule services them one scope per hour via rotation, never
    multiple passes in the same hour."""
    now = [NOW0]
    clock = FakeClock()
    scopes = {"dk": {"geo": "denmark"}, "eu": {"geo": "europe"}, "anywhere": {"geo": "anywhere"}}
    cfg = fh_config(
        "jobicy",
        scopes=scopes,
        cadence=3660.0,
        min_interval=1.0,
        base_url="https://jobicy.test/api/jobs",
    )
    requests: list[httpx.Request] = []
    transport = two_host_transport(requests)
    service = make_service(engine, http_budgets, transport, now, clock)
    scopes_serviced: list[str] = []
    for _hour in range(4):
        now[0] += timedelta(seconds=3700)
        try:
            result = service.run(
                FreehireProvider(cfg, sleep=clock.sleep, monotonic=clock.monotonic),
                cfg,
                1,
                3,
                scope_name=NEXT_SCOPE,
            )
            scopes_serviced.append(result.scope_name)
        except SourceCadenceError:
            pass
    # One run per hour, each a DIFFERENT scope (rotation), never two in an hour.
    assert len(scopes_serviced) == 4
    assert scopes_serviced == [
        "anywhere",
        "dk",
        "eu",
        "anywhere",
    ]  # sorted never-run first, then rotation
    assert len(requests) == 4
    with session_factory() as session:
        runs = session.execute(
            select(func.count(IngestionRun.id)).where(IngestionRun.source_key == "jobicy")
        ).scalar_one()
    assert runs == 4


# ---------------------------------------------------------------------------
# Retention enforcement
# ---------------------------------------------------------------------------


def himalayas_like_config() -> SourceConfig:
    return fh_config(
        "himalayas",
        base_url="https://himalayas.test/api",
        retention=RetentionPolicy(remove_expired=True),
    )


def apply_obs(session_factory, source_key, observations, when=NOW0, tier=1):
    with session_factory() as session:
        apply_page(
            session,
            source_key,
            ObservationPage(observations=list(observations)),
            when,
            source_tier=tier,
            matching=MC,
        )
        session.commit()


def test_retention_removes_expired_single_source_occurrence_and_vacancy(
    engine: Engine, session_factory: sessionmaker
) -> None:
    cfg = himalayas_like_config()
    expired = datetime(2026, 11, 1, tzinfo=UTC)
    apply_obs(
        session_factory,
        "himalayas",
        [
            SourceObservation(
                external_id="h-1",
                title="Old Role",
                work_mode=WorkMode.REMOTE,
                expires_at=expired,
                expires_at_precision="second",
            ),
            SourceObservation(external_id="h-2", title="Fresh Role", work_mode=WorkMode.REMOTE),
        ],
    )
    with session_factory() as session:
        report = enforce_retention(session, cfg, NOW0, matching=MC)
        session.commit()
    # M03A: the emptied handle stays as a content-free vacancy (never deleted);
    # the audit row is allowlisted counts only (no external_id/detail columns).
    assert report.removed == 1 and report.vacancies_emptied == 1
    with session_factory() as session:
        occs = session.execute(select(SourceOccurrence)).scalars().all()
        assert [o.external_id for o in occs] == ["h-2"]  # non-expired stays
        vacancies = session.execute(select(Vacancy)).scalars().all()
        assert len(vacancies) == 2  # content-free handle is kept, not deleted
        emptied = next(v for v in vacancies if not v.occurrences)
        assert emptied.state == VacancyState.CONTENT_FREE
        assert emptied.title is None  # no invented title
        assert emptied.first_discovered_at is None
        removal = session.execute(select(OccurrenceRemoval)).scalar_one()
        assert removal.source_key == "himalayas"
        assert removal.reason == "provider_expired"
        assert removal.occurrences_removed == 1
        assert removal.vacancies_emptied == 1
        # Scrub proof: no identifier columns exist on the audit row at all.
        assert not hasattr(removal, "external_id") and not hasattr(removal, "detail")
        assert "h-1" not in repr(removal.__dict__)


def test_retention_noop_without_policy(session_factory: sessionmaker) -> None:
    cfg = fh_config("freehire")  # no remove_expired policy
    apply_obs(
        session_factory,
        "freehire",
        [
            SourceObservation(
                external_id="f-1",
                title="Expired but retained",
                expires_at=datetime(2026, 11, 1, tzinfo=UTC),
                expires_at_precision="second",
            )
        ],
    )
    with session_factory() as session:
        report = enforce_retention(session, cfg, NOW0, matching=MC)
        session.commit()
    assert report.removed == 0
    with session_factory() as session:
        assert session.execute(select(func.count(SourceOccurrence.id))).scalar_one() == 1


def test_retention_multi_source_removal_preserves_vacancy_and_recomputes(
    session_factory: sessionmaker,
) -> None:
    """Removing one source's expired occurrence from a multi-source vacancy must
    preserve the other occurrence, recompute canonical fields/provenance/
    eligibility, keep the vacancy active, and delete the match edge that
    referenced the removed endpoint (counted in the allowlisted audit row)."""
    url = "https://boards.greenhouse.io/acme/jobs/9"
    apply_obs(
        session_factory,
        "jobicy",
        [
            SourceObservation(
                external_id="j-1", title="Shared Role", work_mode=WorkMode.REMOTE, listing_url=url
            )
        ],
    )
    apply_obs(
        session_factory,
        "himalayas",
        [
            SourceObservation(
                external_id="h-1",
                title="Shared Role",
                work_mode=WorkMode.REMOTE,
                listing_url=url,
                expires_at=datetime(2026, 11, 1, tzinfo=UTC),
                expires_at_precision="second",
            )
        ],
    )
    # The two merged on the canonical URL: one vacancy, two occurrences, one edge.
    with session_factory() as session:
        assert session.execute(select(func.count(Vacancy.id))).scalar_one() == 1
        assert session.execute(select(func.count(MatchEdge.id))).scalar_one() == 1

    cfg = himalayas_like_config()
    with session_factory() as session:
        report = enforce_retention(session, cfg, NOW0, matching=MC)
        session.commit()
    assert report.removed == 1
    assert report.vacancies_emptied == 0  # vacancy preserved: jobicy occurrence remains
    assert report.edges_removed == 1
    with session_factory() as session:
        vacancy = session.execute(select(Vacancy)).scalar_one()
        assert vacancy.state == VacancyState.ACTIVE
        assert [o.source_key for o in vacancy.occurrences] == ["jobicy"]
        assert vacancy.title == "Shared Role"  # recomputed from the remaining occurrence
        provenance = vacancy.field_provenance
        assert provenance is not None and provenance["title"]["source_key"] == "jobicy"
        assert session.execute(select(func.count(MatchEdge.id))).scalar_one() == 0
        removal = session.execute(select(OccurrenceRemoval)).scalar_one()
        assert removal.reason == "provider_expired"
        assert removal.occurrences_removed == 1
        assert removal.vacancies_emptied == 0
        assert removal.match_edges_removed == 1
        assert "h-1" not in repr(removal.__dict__)  # no identifiers in the audit row


def test_retention_runs_at_end_of_ingestion_run_and_counts_on_run(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    """A stored occurrence that expires AFTER ingestion is removed by the next
    run's retention enforcement (not only rejected on first fetch), and the
    removal is counted on the run record."""
    now = [NOW0]
    clock = FakeClock()
    cfg = himalayas_like_config()
    requests: list[httpx.Request] = []
    transport = two_host_transport(requests)
    service = make_service(engine, http_budgets, transport, now, clock)
    # Seed one occurrence that will expire "later".
    apply_obs(
        session_factory,
        "himalayas",
        [
            SourceObservation(
                external_id="h-old",
                title="Soon expired",
                work_mode=WorkMode.REMOTE,
                expires_at=NOW0 + timedelta(hours=1),
                expires_at_precision="second",
            )
        ],
    )
    # Time passes beyond the expiry; the next run fetches a fresh page and then
    # retention removes the expired stored occurrence.
    now[0] += timedelta(hours=2)
    result = service.run(
        FreehireProvider(cfg, sleep=clock.sleep, monotonic=clock.monotonic), cfg, 1, 3
    )
    assert result.outcome is RunOutcome.COMPLETED
    assert result.retention_removed == 1
    with session_factory() as session:
        run = session.execute(
            select(IngestionRun).where(IngestionRun.id == result.run_id)
        ).scalar_one()
        assert run.retention_removed == 1
        occs = session.execute(select(SourceOccurrence)).scalars().all()
        assert all(o.external_id != "h-old" for o in occs)
        assert session.execute(select(func.count(OccurrenceRemoval.id))).scalar_one() == 1


# ---------------------------------------------------------------------------
# Evaluation report
# ---------------------------------------------------------------------------


def test_evaluation_report_covers_metrics(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    now = [NOW0]
    clock = FakeClock()
    cfg = fh_config("slow", cadence=3600.0, base_url="https://slow.test/api")
    requests: list[httpx.Request] = []
    transport = two_host_transport(requests)
    service = make_service(engine, http_budgets, transport, now, clock)
    service.run(FreehireProvider(cfg, sleep=clock.sleep, monotonic=clock.monotonic), cfg, 1, 3)
    config = make_config({"slow": cfg, "off": fh_config("off", enabled=False)}, http_budgets)
    text = evaluation_report(session_factory, config, now[0], days=7.0)
    assert "slow (on)" in text
    assert "off (off)" in text
    assert "runs=1" in text.splitlines()[-2] or "TOTAL runs=1" in text
    assert "completion_rate=100%" in text
    assert "cadence=3600s" in text
    assert "scopes_run=default" in text


# ---------------------------------------------------------------------------
# PR #6 review fixes
# ---------------------------------------------------------------------------


def test_first_request_timeout_shrinks_after_persisted_pacing_wait(
    engine: Engine, session_factory: sessionmaker
) -> None:
    """PR #6: a fresh provider's FIRST request can wait on the persistent
    ledger; its timeout must then shrink to the remaining run budget."""
    from roleradar.config import HttpBudgets as _HB

    budgets = _HB(
        connect_timeout_seconds=5.0,
        read_timeout_seconds=30.0,
        attempts_per_page=1,
        run_budget_seconds=10.0,
    )
    now = [NOW0]
    clock = FakeClock()
    cfg = fh_config(min_interval=9.0)
    requests: list[httpx.Request] = []
    seen_timeouts: list[float | None] = []
    holder: dict[str, httpx.Client] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        seen_timeouts.append(holder["client"].timeout.read)
        return httpx.Response(200, text=load_fixture("freehire", "page0.json"))

    def client_factory(**kwargs):
        client = httpx.Client(transport=httpx.MockTransport(handler), **kwargs)
        holder["client"] = client
        return client

    service = make_service(engine, budgets, httpx.MockTransport(handler), now, clock)
    service._client_factory = client_factory  # type: ignore[attr-defined]
    # First invocation records a request at NOW0 (fixed wall clock).
    service.run(FreehireProvider(cfg, sleep=clock.sleep, monotonic=clock.monotonic), cfg, 1, 3)
    # Second invocation with a FRESH provider at the same wall time: the first
    # request paces 9s from the ledger; only 1s of budget remains, so the
    # request timeout must shrink to 1s (not stay at the pre-wait 10s).
    result = service.run(
        FreehireProvider(cfg, sleep=clock.sleep, monotonic=clock.monotonic), cfg, 1, 3
    )
    assert result.outcome is RunOutcome.COMPLETED
    assert len(requests) == 2
    assert seen_timeouts[0] == 10.0  # first run: service-set min(30, budget 10)
    assert seen_timeouts[1] == 1.0  # after the 9s ledger wait: min(10, 10-9)


def test_run_all_pass_stops_between_sources_when_stop_event_set(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    """PR #6: SIGINT/SIGTERM during a source run must stop the pass after the
    current source, not start the remaining enabled sources."""
    from threading import Event

    stop = Event()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 1:
            stop.set()  # signal arrives during the first source's run
        return httpx.Response(200, text=load_fixture("freehire", "page0.json"))

    config = make_config(
        {
            "aaa": fh_config("aaa", base_url="https://aaa.test/api"),
            "zzz": fh_config("zzz", base_url="https://zzz.test/api"),
        },
        http_budgets,
    )
    lines: list[str] = []
    code, passes = run_all_pass(
        engine,
        http_budgets,
        config,
        max_pages=1,
        stop_event=stop,
        matching=MC,
        source_tiers={},
        client_factory=lambda **kwargs: httpx.Client(
            transport=httpx.MockTransport(handler), **kwargs
        ),
        log=lines.append,
    )
    assert code == 0
    ran = [p.source_key for p in passes if p.status == "ran"]
    assert ran == ["aaa"]  # zzz was never started
    assert len(requests) == 1
    assert any("stop requested" in line for line in lines)


def test_run_all_pass_applies_retention_to_disabled_sources(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    """PR #6: disabling acquisition must not remove a source's retention
    obligations — expired stored occurrences of a DISABLED source are still
    removed during scheduled passes."""
    now = [NOW0]
    clock = FakeClock()
    requests: list[httpx.Request] = []
    transport = two_host_transport(requests)
    disabled_him = fh_config(
        "himalayas",
        enabled=False,
        base_url="https://himalayas.test/api",
        retention=RetentionPolicy(remove_expired=True),
    )
    config = make_config({"freehire": fh_config(), "himalayas": disabled_him}, http_budgets)
    # A previously ingested himalayas occurrence whose provider expiry elapsed.
    apply_obs(
        session_factory,
        "himalayas",
        [
            SourceObservation(
                external_id="h-old",
                title="Expired while disabled",
                work_mode=WorkMode.REMOTE,
                expires_at=datetime(2026, 11, 1, tzinfo=UTC),
                expires_at_precision="second",
            )
        ],
    )
    code, passes = run_all_pass(
        engine,
        http_budgets,
        config,
        max_pages=1,
        matching=MC,
        source_tiers={},
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=lambda: now[0],
        client_factory=lambda **kwargs: httpx.Client(transport=transport, **kwargs),
        log=lambda line: None,
    )
    assert code == 0
    # freehire ran; himalayas was skipped for acquisition (disabled) but its
    # expired occurrence was still removed by retention.
    assert [p.source_key for p in passes] == ["freehire"]
    assert all("himalayas.test" not in r.url.host for r in requests)
    with session_factory() as session:
        assert session.execute(select(func.count(SourceOccurrence.id))).scalar_one() == 3
        removal = session.execute(
            select(OccurrenceRemoval).where(OccurrenceRemoval.source_key == "himalayas")
        ).scalar_one()
        assert removal.reason == "provider_expired"
        assert removal.occurrences_removed == 1
        assert "h-old" not in repr(removal.__dict__)
