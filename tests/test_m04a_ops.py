"""M04A operational smoke tests (fake clock, mocked HTTP, disposable PG):

- `run_all_pass` with the CURRENT source count (2 enabled Ashby boards + the
  other enabled sources) and the PROPOSED staged boards (disabled): staged
  boards make zero requests; group pacing (60 s shared Ashby minimum) holds;
  retries are budget-accounted; due sources outside Ashby are still serviced;
  a wake with elapsed cadence creates no catch-up; retention still runs;
  adapter failures isolate cleanly. Pass/lock duration, request wait vs work,
  and the worst late source are recorded from the fake clock.
- A new positive-only board (plain scope, no snapshot) creates no
  absence/closure facts; the certified Ashby path still quarantines
  suspicious snapshots (wrong-tenant evidence) under the registry.

Synthetic fixtures only; no network.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.catalog.service import apply_page
from roleradar.config import (
    ApiSettings,
    AreaSettings,
    Config,
    DatabaseSettings,
    HttpBudgets,
    MatchingSettings,
    RequestGroup,
    RetentionPolicy,
    SourceConfig,
)
from roleradar.domain import ObservationPage, SourceObservation, WorkMode
from roleradar.ingestion.scheduler import run_all_pass
from roleradar.models import (
    BoardBinding,
    BoardCoverage,
    IngestionRun,
    OccurrenceRemoval,
    ProviderRequest,
    SourceOccurrence,
)
from tests.conftest import (
    FakeClock,
    registry_boards,
    registry_mc,
)

T0 = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)


class WallClock:
    """Fake monotonic + wall clock pair driven together."""

    def __init__(self) -> None:
        self.mono = FakeClock()
        self.wall = T0

    def monotonic(self) -> float:
        return self.mono.monotonic()

    def sleep(self, seconds: float) -> None:
        self.mono.sleep(seconds)
        self.wall += timedelta(seconds=seconds)

    def now(self) -> datetime:
        return self.wall

    def advance(self, seconds: float) -> None:
        self.mono.advance(seconds)
        self.wall += timedelta(seconds=seconds)


def ashby_source(
    key: str, tenant: str, *, enabled: bool = True, snapshot: bool = True, cadence: float = 3600
) -> SourceConfig:
    scope = {"snapshot": "complete_board"} if snapshot else {}
    return SourceConfig(
        source_key=key,
        enabled=enabled,
        kind="ashby",
        base_url="https://api.ashbyhq.com/posting-api/job-board",
        page_size=100,
        display_name=key,
        site_url=f"https://jobs.ashbyhq.com/{tenant}",
        min_request_interval_seconds=60,
        min_run_interval_seconds=cadence,
        authority_tier=0,
        adapter={"board": tenant, "employer_label": tenant},
        scope=scope,
    )


def other_source(key: str, *, retention: bool = False, cadence: float = 0) -> SourceConfig:
    return SourceConfig(
        source_key=key,
        enabled=True,
        kind="freehire",
        base_url=f"https://{key}.test/api",
        page_size=5,
        display_name=key,
        site_url=f"https://{key}.test",
        min_run_interval_seconds=cadence,
        retention=RetentionPolicy(remove_expired=retention),
        scope={"q": "software"},
    )


def make_config(sources: dict[str, SourceConfig], http: HttpBudgets) -> Config:
    return Config(
        database=DatabaseSettings(url="postgresql+psycopg://unused"),
        api=ApiSettings(),
        http=http,
        area=AreaSettings(),
        matching=MatchingSettings(),
        sources=sources,
        request_groups=(
            RequestGroup(
                name="ashby-posting-api",
                hosts=["api.ashbyhq.com"],
                max_requests_in_window=60,
                request_window_seconds=60,
                min_request_interval_seconds=60.0,
            ),
        ),
    )


def board_json(tenant: str, ids: list[str], *, wrong_tenant: bool = False) -> str:
    jobs = []
    for jid in ids:
        url_tenant = "other-tenant" if wrong_tenant else tenant
        jobs.append(
            {
                "id": jid,
                "title": f"Role {jid}",
                "location": "Copenhagen",
                "employmentType": "FullTime",
                "workplaceType": "OnSite",
                "isListed": True,
                "publishedAt": "2026-12-01T10:00:00Z",
                "jobUrl": f"https://jobs.ashbyhq.com/{url_tenant}/{jid}",
                "applyUrl": f"https://jobs.ashbyhq.com/{url_tenant}/{jid}/apply",
            }
        )
    return json.dumps({"jobs": jobs})


def feed_json(key: str, n: int = 2) -> str:
    return json.dumps(
        {
            "jobs": [
                {
                    "public_slug": f"{key}-{i}",
                    "title": f"Role {i}",
                    "url": f"https://{key}.test/jobs/{i}",
                    "apply_url": f"https://{key}.test/go/{i}",
                    "posted_at": "2026-12-01T10:00:00Z",
                }
                for i in range(n)
            ],
            "meta": {"total": n, "ignored_params": []},
        }
    )


def make_transport(
    clock: WallClock, requests: list[httpx.Request], *, pandektes_429_once: bool = False
) -> httpx.MockTransport:
    state = {"pandektes_429": pandektes_429_once}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        path = request.url.path
        if path.startswith("/posting-api/job-board/"):
            tenant = path.rsplit("/", 1)[1]
            if tenant == "pandektes" and state["pandektes_429"]:
                state["pandektes_429"] = False
                return httpx.Response(429, json={}, headers={"retry-after": "1"})
            if tenant == "broken":
                return httpx.Response(200, text="not json")
            uuids = ["11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"]
            return httpx.Response(200, text=board_json(tenant, uuids))
        return httpx.Response(200, text=feed_json(request.url.host.split(".")[0]))

    return httpx.MockTransport(handler)


def run_pass(engine, http_budgets, config, clock, requests, mc):
    return run_all_pass(
        engine,
        http_budgets,
        config,
        max_pages=1,
        matching=mc,
        source_tiers={k: s.authority_tier for k, s in config.sources.items()},
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=clock.now,
        client_factory=lambda **kw: httpx.Client(
            transport=make_transport(clock, requests, pandektes_429_once=True), **kw
        ),
        log=lambda line: None,
    )


def test_fake_clock_smoke_current_and_proposed_counts(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    clock = WallClock()
    requests: list[httpx.Request] = []
    # seed an expired himalayas occurrence so pass-wide retention has work
    with session_factory() as session:
        apply_page(
            session,
            "himalayas",
            ObservationPage(
                observations=[
                    SourceObservation(
                        external_id="him-expired",
                        title="Expired",
                        work_mode=WorkMode.REMOTE,
                        listing_url="https://himalayas.test/job/him-expired",
                        expires_at=T0 - timedelta(hours=1),
                        expires_at_precision="second",
                    )
                ]
            ),
            T0 - timedelta(days=2),
            matching=registry_mc(),
        )
        session.commit()

    sources = {
        "ashby-teton": ashby_source("ashby-teton", "teton"),
        "ashby-pandektes": ashby_source("ashby-pandektes", "pandektes"),
        # proposed staged boards: registered but disabled -> zero requests
        "ashby-toogoodtogo": ashby_source(
            "ashby-toogoodtogo", "toogoodtogo", enabled=False, snapshot=False, cadence=43200
        ),
        "ashby-corti": ashby_source(
            "ashby-corti", "corti", enabled=False, snapshot=False, cadence=86400
        ),
        "ashby-light-inc": ashby_source(
            "ashby-light-inc", "light-inc", enabled=False, snapshot=False, cadence=86400
        ),
        "freehire": other_source("freehire"),
        "himalayas": other_source("himalayas", retention=True, cadence=3600),
    }
    config = make_config(sources, http_budgets)
    mc = registry_mc(boards=registry_boards())

    start_mono = clock.monotonic()
    code, passes = run_pass(engine, http_budgets, config, clock, requests, mc)
    pass_duration = clock.monotonic() - start_mono
    wait = sum(clock.mono.slept)
    print(
        f"\npass: exit={code} duration={pass_duration:.1f}s request_wait={wait:.1f}s "
        f"work={pass_duration - wait:.1f}s"
    )
    by_key = {p.source_key: p for p in passes}
    # staged boards are not even attempted (zero requests, no run records)
    for staged in ("ashby-toogoodtogo", "ashby-corti", "ashby-light-inc"):
        assert staged not in by_key
        assert not any(staged in str(r.url) for r in requests)
    # current enabled boards ran; pandektes retried once after a 429 within budget
    assert by_key["ashby-teton"].status == "ran"
    assert by_key["ashby-pandektes"].status == "ran"
    assert by_key["freehire"].status == "ran"  # due source outside Ashby serviced
    assert by_key["himalayas"].status == "ran"
    # group pacing: the two Ashby board requests are >= 60s apart (fake clock)
    ashby_reqs = [r for r in requests if urlsplit(str(r.url)).hostname == "api.ashbyhq.com"]
    assert len(ashby_reqs) == 3  # teton + pandektes (429 attempt + retry)
    ledger_times = sorted(
        row[0] for row in _ledger_rows(session_factory) if row[1] == "ashby-posting-api"
    )
    assert len(ledger_times) == 3
    assert (ledger_times[1] - ledger_times[0]).total_seconds() >= 60.0
    # worst late source: the second board starts at least 60s after the first
    print(f"ashby group request times: {[t.isoformat() for t in ledger_times]}")
    assert wait >= 60.0  # at least one full group-pacing wait happened
    # budget-accounted retry: pandektes run completed with 1 retry
    with session_factory() as session:
        runs = {r.source_key: r for r in session.execute(select(IngestionRun)).scalars()}
    assert runs["ashby-pandektes"].retry_count == 1
    assert runs["ashby-pandektes"].outcome.value == "completed"
    # bindings were synced under the lock before any run
    with session_factory() as session:
        rows = {r.namespace: r for r in session.execute(select(BoardBinding)).scalars()}
    assert set(rows) >= {"ashby-teton", "ashby-pandektes"}
    assert rows["ashby-teton"].populated is True
    # retention still ran pass-wide: the expired himalayas row was removed
    with session_factory() as session:
        remaining = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "him-expired")
        ).scalar_one_or_none()
        removals = session.execute(select(OccurrenceRemoval)).scalars().all()
    assert remaining is None
    assert any(r.source_key == "himalayas" for r in removals)

    # no catch-up on wake: an immediate second pass skips cadence-bound sources
    # with zero new requests
    n_requests = len(requests)
    _code2, passes2 = run_pass(engine, http_budgets, config, clock, requests, mc)
    ashby_reqs_after = [r for r in requests if urlsplit(str(r.url)).hostname == "api.ashbyhq.com"]
    assert len(ashby_reqs_after) == 3  # no new ashby requests
    by_key2 = {p.source_key: p for p in passes2}
    assert by_key2["ashby-teton"].status == "cadence-skip"
    assert by_key2["ashby-pandektes"].status == "cadence-skip"
    assert by_key2["freehire"].status == "ran"  # cadence 0: runs again, no backlog
    assert len(requests) > n_requests  # only freehire (and nothing else due)


def _ledger_rows(session_factory: sessionmaker):
    with session_factory() as session:
        return [
            (r.requested_at, r.group_key)
            for r in session.execute(
                select(ProviderRequest).order_by(ProviderRequest.requested_at)
            ).scalars()
        ]


def test_adapter_failure_isolates_and_pass_continues(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    clock = WallClock()
    requests: list[httpx.Request] = []
    sources = {
        "ashby-broken": ashby_source("ashby-broken", "broken"),
        "ashby-teton": ashby_source("ashby-teton", "teton"),
    }
    config = make_config(sources, http_budgets)
    mc = registry_mc()
    code, passes = run_pass(engine, http_budgets, config, clock, requests, mc)
    assert code == 1  # one partial/failed run
    by_key = {p.source_key: p for p in passes}
    assert by_key["ashby-broken"].status == "ran"
    assert "page_failed" in by_key["ashby-broken"].detail
    assert by_key["ashby-teton"].status == "ran"  # next source still ran
    with session_factory() as session:
        runs = {r.source_key: r for r in session.execute(select(IngestionRun)).scalars()}
    assert runs["ashby-broken"].failure_summary is not None
    assert "invalid" in runs["ashby-broken"].failure_summary  # sanitized category


def test_new_positive_only_board_creates_no_absence_facts(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    """A staged-style board (registered, plain scope, no snapshot) ingests
    listed rows only and creates NO coverage baseline and NO missing/unlisted
    facts — positive-only until omission validation is reviewed."""
    from roleradar.ingestion.service import IngestionService
    from roleradar.providers.ashby import AshbyProvider

    clock = WallClock()
    requests: list[httpx.Request] = []
    tenant = "corti"
    payload = json.dumps(
        {
            "jobs": [
                {
                    "id": "corti-1",
                    "title": "Backend Engineer",
                    "location": "Copenhagen",
                    "workplaceType": "Hybrid",
                    "isListed": True,
                    "publishedAt": "2026-12-01T10:00:00Z",
                    "jobUrl": f"https://jobs.ashbyhq.com/{tenant}/corti-1",
                    "applyUrl": f"https://jobs.ashbyhq.com/{tenant}/corti-1/apply",
                },
                {
                    "id": "corti-2",
                    "title": "Secret direct-link role",
                    "isListed": False,
                    "jobUrl": f"https://jobs.ashbyhq.com/{tenant}/corti-2",
                },
            ]
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=payload)

    src = ashby_source("ashby-corti", tenant, snapshot=False, cadence=86400)
    service = IngestionService(
        engine,
        http_budgets,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=clock.now,
        client_factory=lambda **kw: httpx.Client(transport=httpx.MockTransport(handler), **kw),
        matching=registry_mc(),
    )
    result = service.run(
        AshbyProvider(src, sleep=clock.sleep, monotonic=clock.monotonic),
        src,
        max_pages=1,
        page_size=100,
    )
    assert result.outcome.value == "completed"
    assert result.rows_seen == 1 and result.rows_inserted == 1  # unlisted not ingested
    with session_factory() as session:
        occs = session.execute(select(SourceOccurrence)).scalars().all()
        assert [o.external_id for o in occs] == ["corti-1"]
        assert all(o.missing_since is None and o.unlisted_since is None for o in occs)
        coverage = session.execute(select(BoardCoverage)).scalars().all()
        assert coverage == []  # no snapshot declared -> no coverage baseline, no negatives


def test_certified_board_still_quarantines_wrong_tenant_snapshot(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    """The certified Ashby path (registered board, snapshot scope) still
    quarantines a suspicious snapshot with wrong-tenant URL evidence and
    applies no negatives (ADR 0005 preserved under ADR 0006)."""
    from roleradar.ingestion.service import IngestionService
    from roleradar.providers.ashby import AshbyProvider

    clock = WallClock()
    requests: list[httpx.Request] = []
    tenant = "teton"

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        # whole board whose rows claim ANOTHER tenant's posting URLs
        return httpx.Response(
            200,
            text=board_json(tenant, ["11111111-1111-4111-8111-111111111111"], wrong_tenant=True),
        )

    src = ashby_source("ashby-teton", tenant, snapshot=True)
    service = IngestionService(
        engine,
        http_budgets,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=clock.now,
        client_factory=lambda **kw: httpx.Client(transport=httpx.MockTransport(handler), **kw),
        matching=registry_mc(),
    )
    result = service.run(
        AshbyProvider(src, sleep=clock.sleep, monotonic=clock.monotonic),
        src,
        max_pages=1,
        page_size=100,
    )
    assert result.stop_reason == "snapshot_quarantined_drift"
    with session_factory() as session:
        coverage = session.execute(select(BoardCoverage)).scalar_one()
        assert coverage.last_snapshot_outcome == "quarantined_drift"
        assert coverage.quarantine_reason and "wrong_tenant" in coverage.quarantine_reason
        assert coverage.trusted_raw_count == 0  # no baseline updated
        occs = session.execute(select(SourceOccurrence)).scalars().all()
        assert occs == []  # nothing ingested from the suspicious snapshot
        assert all(o.missing_since is None for o in occs)
