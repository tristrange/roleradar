"""M04E mode-C live lookup tests (ADR 0007 C, docs/milestones/04e brief).

Covers: the reviewed allowlist and refusals before dispatch (SEB, unknown
keys, caller-supplied URLs impossible), one bounded page per click with the
10 s cap, shared source/group pacing + request-ledger accounting under the
writer lock (cooldowns and concurrent clicks make zero requests; a dispatched
attempt is charged once, success or failure; lookup and ingest cannot bypass
each other), Retry-After embargo shared across boards, sanitized error kinds,
no-store responses, disabled sources still blocking ingest, and ZERO durable
provider-content writes (full database comparison + marker scan + captured
logs) with only allowlisted request accounting changing.

Synthetic fixtures only; no network.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from roleradar.api.app import create_app
from roleradar.catalog.service import apply_page
from roleradar.config import HttpBudgets, LiveLookupSettings, RequestGroup, SourceConfig
from roleradar.domain import ObservationPage, SourceObservation, WorkMode
from roleradar.ingestion.embargo import EmbargoStore
from roleradar.ingestion.lock import IngestionLock
from roleradar.ingestion.service import IngestionService, SourceDisabledError
from roleradar.live.service import (
    LiveLookupService,
    LiveSourceNotAllowedError,
    UnknownLiveSourceError,
)
from roleradar.models import (
    Base,
    BoardBinding,
    IngestionRun,
    LiveEmbargo,
    ProviderRequest,
    SourceOccurrence,
)
from roleradar.providers.lever import LeverProvider
from roleradar.registry import BoardEntry, BoardRef, BoardRegistry, EvidenceEntry
from tests.conftest import (
    FakeClock,
    json_response,
    load_fixture,
    registry_mc,
)

NOW = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)
HOSTS = frozenset(
    {"freehire.me", "jobicy.com", "himalayas.app", "jobs.ashbyhq.com", "api.lever.test"}
)

MARKERS = (
    "ZZSYNTH-MARKER-TITLE",
    "ZZSYNTH-DESC-MARKER",
    "ZZSYNTH-LIST-MARKER",
    "ZZSYNTH-ADD-MARKER",
    "ZZSYNTH-SALARY-MARKER",
    "ZZSYNTH-APPLY-MARKER",
    "aaaa0000-0000-4000-8000-000000000001",
)

U1 = "aaaa0000-0000-4000-8000-000000000001"
U2 = "aaaa0000-0000-4000-8000-000000000002"
U4 = "aaaa0000-0000-4000-8000-000000000004"

REQUEST_GROUPS = (
    RequestGroup(
        name="lever-postings-api",
        hosts=["api.lever.test", "api.eu.lever.test"],
        max_requests_in_window=20,
        request_window_seconds=60,
        min_request_interval_seconds=30.0,
    ),
)


class WallClock:
    def __init__(self) -> None:
        self.t = NOW

    def __call__(self) -> datetime:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += timedelta(seconds=seconds)


def _board_entry(
    namespace: str, tenant: str, region: str = "global", state: str = "staged"
) -> BoardEntry:
    return BoardEntry(
        namespace=namespace,
        employer=namespace,
        vendor="lever",
        endpoint_family="postings-api",
        region=region,
        tenant=tenant,
        site_selector="",
        state=state,
        snapshot_capable=False,
        board_brand=None,
        display_url=None,
        evidence=(EvidenceEntry(date="2026-12-04", kind="synthetic-test", ref="tests"),),
    )


BOARDS = (
    _board_entry("lever-veo", "veo"),
    _board_entry("lever-inpay-2", "inpay-2"),
    _board_entry("lever-seb", "seb", region="eu", state="lookup-only"),
)
REGISTRY = BoardRegistry(
    employers={},
    boards={b.namespace: b for b in BOARDS},
    board_index={(b.vendor, b.region, b.tenant): b.namespace for b in BOARDS},
)


def lever_cfg(
    key: str = "lever-veo",
    tenant: str = "veo",
    base: str = "https://api.lever.test/v0/postings",
    *,
    enabled: bool = False,
) -> SourceConfig:
    return SourceConfig(
        source_key=key,
        enabled=enabled,
        base_url=base,
        page_size=50,
        display_name=f"Lever — {tenant}",
        site_url=f"https://jobs.lever.co/{tenant}",
        kind="lever",
        adapter={"board": tenant, "employer_label": tenant.capitalize()},
        min_request_interval_seconds=30.0,
    )


SOURCES = {
    "lever-veo": lever_cfg(),
    "lever-inpay-2": lever_cfg("lever-inpay-2", "inpay-2"),
    "lever-seb": lever_cfg("lever-seb", "seb", "https://api.eu.lever.test/v0/postings"),
}


def make_live_service(
    engine: Engine,
    transport: httpx.MockTransport,
    clock: FakeClock,
    wall: WallClock,
    *,
    allow: tuple[str, ...] = ("lever-veo", "lever-inpay-2"),
    settings: LiveLookupSettings | None = None,
    sources: dict[str, SourceConfig] | None = None,
    groups: tuple[RequestGroup, ...] = REQUEST_GROUPS,
    captured_timeouts: list[httpx.Timeout] | None = None,
    marker_dir=None,
) -> LiveLookupService:
    refs = tuple(
        BoardRef(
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
        hosts=HOSTS,
        boards=refs,
        source_vendors={k: "lever" for k in (sources or SOURCES)},
    )
    settings = settings or LiveLookupSettings(
        allow=list(allow), dispatch_timeout_seconds=10.0, page_limit=100
    )

    def client_factory(**kwargs: object) -> httpx.Client:
        if captured_timeouts is not None and isinstance(kwargs.get("timeout"), httpx.Timeout):
            captured_timeouts.append(kwargs["timeout"])  # type: ignore[arg-type]
        return httpx.Client(transport=transport, **kwargs)  # type: ignore[arg-type]

    return LiveLookupService(
        engine,
        sources=sources or SOURCES,
        registry=REGISTRY,
        matching=mc,
        request_groups=groups,
        http=HttpBudgets(),
        settings=settings,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=wall,
        client_factory=client_factory,
        embargo_marker_dir=marker_dir,
    )


def static_handler(body: str, status: int = 200, headers: dict[str, str] | None = None):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return json_response(body, status, headers)

    return httpx.MockTransport(handler), requests


def ledger_rows(session_factory: sessionmaker) -> list[tuple]:
    with session_factory() as session:
        return [
            (r.source_key, r.host, r.group_key)
            for r in session.execute(select(ProviderRequest)).scalars().all()
        ]


def dump_all_tables(session_factory: sessionmaker) -> dict[str, list[str]]:
    """Full persistent-state snapshot: every table's rows as sorted strings."""
    dump: dict[str, list[str]] = {}
    with session_factory() as session:
        for table in Base.metadata.sorted_tables:
            rows = session.execute(select(table)).all()
            dump[table.name] = sorted(str(tuple(row)) for row in rows)
    return dump


def scan_all_tables_for_markers(
    session_factory: sessionmaker, markers: tuple[str, ...]
) -> list[str]:
    found: list[str] = []
    with session_factory() as session:
        for table in Base.metadata.sorted_tables:
            for row in session.execute(select(table)).all():
                blob = str(tuple(row))
                for marker in markers:
                    if marker in blob:
                        found.append(f"{table.name}:{marker}")
    return found


# ---------------------------------------------------------------------------
# Allowlist and refusals before dispatch
# ---------------------------------------------------------------------------


def test_boards_list_is_server_resolved_and_limited_to_the_allowlist(
    engine: Engine, session_factory: sessionmaker
) -> None:
    transport, requests = static_handler("[]")
    clock, wall = FakeClock(), WallClock()
    service = make_live_service(engine, transport, clock, wall)
    assert [(b.key, b.display_name) for b in service.boards()] == [
        ("lever-inpay-2", "Lever — inpay-2"),
        ("lever-veo", "Lever — veo"),
    ]
    assert requests == []


def test_unknown_source_and_unapproved_boards_refused_with_zero_requests(
    engine: Engine, session_factory: sessionmaker
) -> None:
    transport, requests = static_handler(load_fixture("lever", "live_veo.json"))
    clock, wall = FakeClock(), WallClock()
    service = make_live_service(engine, transport, clock, wall)
    with pytest.raises(UnknownLiveSourceError):
        service.lookup("no-such-source")
    with pytest.raises(LiveSourceNotAllowedError):
        service.lookup("lever-seb")  # registered but NOT allowlisted
    with pytest.raises(UnknownLiveSourceError):
        service.lookup("freehire")  # not configured at all
    assert requests == []
    assert ledger_rows(session_factory) == []


# ---------------------------------------------------------------------------
# One bounded page per click
# ---------------------------------------------------------------------------


def test_lookup_dispatches_exactly_one_page_and_normalizes_in_memory(
    engine: Engine, session_factory: sessionmaker
) -> None:
    transport, requests = static_handler(load_fixture("lever", "live_veo.json"))
    clock, wall = FakeClock(), WallClock()
    service = make_live_service(engine, transport, clock, wall)
    outcome = service.lookup("lever-veo")
    assert outcome.status == "ok"
    assert outcome.source_key == "lever-veo"
    assert outcome.looked_up_at == NOW
    # exactly one list-page attempt, ungrouped/unfiltered, skip=0, capped limit
    assert len(requests) == 1
    url = requests[0].url
    assert url.path == "/v0/postings/veo"
    assert dict(url.params) == {"mode": "json", "skip": "0", "limit": "100"}
    # the contradictory row (hosted UUID mismatch) is rejected; the rest are items
    assert outcome.rows_returned == 3
    assert outcome.rejected_count == 1
    assert outcome.items[0].title.startswith("ZZSYNTH-MARKER-TITLE Senior")
    first = outcome.items[0]
    assert first.employer_label == "Veo"
    assert first.location_text == "Copenhagen"
    assert first.geography_text == "Copenhagen, Remote - Denmark, DK"
    assert first.work_mode is WorkMode.HYBRID
    assert first.employment_type == "Full Time"
    # validated original links are offered (tracking query preserved)
    assert first.listing_url == f"https://jobs.lever.co/veo/{U1}"
    assert first.apply_url == f"https://jobs.lever.co/veo/{U1}/apply"
    assert outcome.items[1].listing_url == f"https://jobs.lever.co/veo/{U2}?utm_source=careers"
    # the untyped external apply route is NOT offered as an actionable link
    untyped = next(i for i in outcome.items if i.title.endswith("Untyped apply route"))
    assert untyped.apply_url is None
    assert untyped.listing_url == f"https://jobs.lever.co/veo/{U4}"
    assert untyped.work_mode is WorkMode.UNKNOWN  # "unspecified" stays unknown
    # charged exactly once, under the shared group key
    assert ledger_rows(session_factory) == [("lever-veo", "api.lever.test", "lever-postings-api")]
    # no run record, no catalog mutation
    with session_factory() as session:
        assert session.execute(select(func.count(IngestionRun.id))).scalar_one() == 0
        assert session.execute(select(func.count(SourceOccurrence.id))).scalar_one() == 0


def test_lookup_empty_page_is_a_distinct_empty_status(engine: Engine, session_factory) -> None:
    transport, requests = static_handler(load_fixture("lever", "empty.json"))
    clock, wall = FakeClock(), WallClock()
    service = make_live_service(engine, transport, clock, wall)
    outcome = service.lookup("lever-veo")
    assert outcome.status == "empty"
    assert outcome.items == () and outcome.rows_returned == 0 and outcome.bounded is False
    assert len(requests) == 1


def test_lookup_capped_page_is_presented_as_bounded(engine: Engine, session_factory) -> None:
    rows = [
        {
            "id": f"bbbb0000-0000-4000-8000-{i:012d}",
            "text": f"Role {i}",
            "hostedUrl": f"https://jobs.lever.co/veo/bbbb0000-0000-4000-8000-{i:012d}",
        }
        for i in range(3)
    ]
    transport, requests = static_handler(json.dumps(rows))
    clock, wall = FakeClock(), WallClock()
    settings = LiveLookupSettings(allow=["lever-veo"], dispatch_timeout_seconds=10.0, page_limit=3)
    service = make_live_service(engine, transport, clock, wall, settings=settings)
    outcome = service.lookup("lever-veo")
    assert outcome.status == "ok" and outcome.rows_returned == 3
    assert outcome.bounded is True  # full page == capped result
    assert requests[0].url.params.get("limit") == "3"
    # a short page is NOT bounded and never certifies complete traversal
    transport2, _ = static_handler(json.dumps(rows[:2]))
    clock2, wall2 = FakeClock(), WallClock()
    wall2.advance(31.0)  # past the shared 30 s interval (same ledger)
    service2 = make_live_service(engine, transport2, clock2, wall2, settings=settings)
    outcome2 = service2.lookup("lever-veo")
    assert outcome2.status == "ok" and outcome2.bounded is False


def test_slow_drip_response_fails_at_the_ten_second_cap(engine: Engine, session_factory) -> None:
    """PR #12 review: a slow-drip Lever response cannot hold the shared writer
    lock past the 10 s dispatch cap — the deadline is enforced while streaming,
    the attempt is charged once, and the outcome is a sanitized timeout."""
    clock, wall = FakeClock(), WallClock()
    requests: list[httpx.Request] = []

    class SlowDrip:
        def __iter__(self):
            for _ in range(20):
                clock.advance(1.0)  # 1 s per chunk: crosses the 10 s deadline
                yield b"0123456789"

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=SlowDrip())

    service = make_live_service(engine, httpx.MockTransport(handler), clock, wall)
    start = clock.monotonic()
    outcome = service.lookup("lever-veo")
    assert outcome.status == "error"
    assert outcome.error_kind == "timeout"
    assert outcome.dispatched is True  # sent + recorded, then capped mid-response
    assert clock.monotonic() - start <= 11.0  # stopped at the chunk past the cap
    assert len(requests) == 1  # one dispatched attempt...
    assert len(ledger_rows(session_factory)) == 1  # ...charged exactly once


def test_budget_consumed_during_pacing_is_a_refusal_not_a_charged_attempt(
    engine: Engine, session_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR #14 review (P2): if ledger reads in preflight/pacing consume the
    10 s dispatch budget, MinIntervalGate.respect() raises
    RunBudgetExceededError BEFORE it records/sends — the outcome must be
    dispatched=False (a refusal with zero dispatch), never 'accounted for'."""
    transport, requests = static_handler(load_fixture("lever", "live_veo.json"))
    clock, wall = FakeClock(), WallClock()
    service = make_live_service(engine, transport, clock, wall)

    # slow ledger reads: each pacing read burns 6 s of the 10 s budget
    def slow_last(*args: object, **kwargs: object) -> None:
        clock.advance(6.0)
        return None

    monkeypatch.setattr(service._ledger, "last_request_at", slow_last)
    monkeypatch.setattr(service._ledger, "last_request_at_group", lambda *a, **k: None)
    monkeypatch.setattr(service._ledger, "window_wait", lambda *a, **k: 0.0)
    monkeypatch.setattr(service._ledger, "window_wait_group", lambda *a, **k: 0.0)
    outcome = service.lookup("lever-veo")
    assert outcome.status == "error"
    assert outcome.error_kind == "timeout"
    assert outcome.dispatched is False  # refused before the record/send boundary
    assert requests == []  # zero provider dispatch
    assert ledger_rows(session_factory) == []  # nothing charged


def test_dispatch_is_capped_at_ten_seconds_end_to_end(engine: Engine, session_factory) -> None:
    transport, _ = static_handler(load_fixture("lever", "live_veo.json"))
    clock, wall = FakeClock(), WallClock()
    timeouts: list[httpx.Timeout] = []
    service = make_live_service(engine, transport, clock, wall, captured_timeouts=timeouts)
    outcome = service.lookup("lever-veo")
    assert outcome.status == "ok"
    assert timeouts and timeouts[0].read is not None and timeouts[0].read <= 10.0
    assert timeouts[0].connect is not None and timeouts[0].connect <= 10.0


# ---------------------------------------------------------------------------
# Pacing, cooldowns, concurrency, accounting
# ---------------------------------------------------------------------------


def test_repeated_click_in_cooldown_makes_zero_requests(engine: Engine, session_factory) -> None:
    transport, requests = static_handler(load_fixture("lever", "live_veo.json"))
    clock, wall = FakeClock(), WallClock()
    service = make_live_service(engine, transport, clock, wall)
    first = service.lookup("lever-veo")
    assert first.status == "ok" and len(requests) == 1
    second = service.lookup("lever-veo")  # within the 30 s interval
    assert second.status == "cooldown"
    assert second.retry_after_seconds is not None and 0 < second.retry_after_seconds <= 30
    assert len(requests) == 1  # zero dispatch during cooldown
    assert len(ledger_rows(session_factory)) == 1
    wall.advance(31.0)
    third = service.lookup("lever-veo")
    assert third.status == "ok" and len(requests) == 2
    assert len(ledger_rows(session_factory)) == 2


def test_cooldown_is_shared_across_boards_through_the_request_group(
    engine: Engine, session_factory
) -> None:
    transport, requests = static_handler(load_fixture("lever", "live_veo.json"))
    clock, wall = FakeClock(), WallClock()
    service = make_live_service(engine, transport, clock, wall)
    assert service.lookup("lever-veo").status == "ok"
    other = service.lookup("lever-inpay-2")  # same shared lever-postings-api group
    assert other.status == "cooldown"
    assert len(requests) == 1
    assert [r.url.path for r in requests] == ["/v0/postings/veo"]


def test_concurrent_lookup_returns_busy_with_zero_dispatch(engine: Engine, session_factory) -> None:
    transport, requests = static_handler(load_fixture("lever", "live_veo.json"))
    clock, wall = FakeClock(), WallClock()
    service = make_live_service(engine, transport, clock, wall)
    with IngestionLock(engine):  # another writer (e.g. an ingest pass) holds the lock
        outcome = service.lookup("lever-veo")
    assert outcome.status == "busy"
    assert requests == []
    assert ledger_rows(session_factory) == []


def test_throttled_429_charges_once_and_embargoes_all_boards_until_retry_after(
    engine: Engine, session_factory
) -> None:
    transport, requests = static_handler("[]", status=429, headers={"retry-after": "120"})
    clock, wall = FakeClock(), WallClock()
    service = make_live_service(engine, transport, clock, wall)
    outcome = service.lookup("lever-veo")
    assert outcome.status == "error"
    assert outcome.error_kind == "throttled"
    assert outcome.retry_after_seconds == 120.0
    assert outcome.dispatched is True  # the dispatched attempt is charged once
    assert len(requests) == 1
    assert len(ledger_rows(session_factory)) == 1
    # the embargo is shared across the group's boards: zero dispatch
    other = service.lookup("lever-inpay-2")
    assert other.status == "cooldown"
    assert other.dispatched is False
    assert other.retry_after_seconds is not None and 0 < other.retry_after_seconds <= 120
    assert len(requests) == 1
    # after Retry-After elapses, a click dispatches again
    wall.advance(121.0)
    again = service.lookup("lever-veo")
    assert again.status == "error" and again.error_kind == "throttled"  # still 429
    assert len(requests) == 2
    assert len(ledger_rows(session_factory)) == 2


def test_lookup_and_ingest_share_the_same_accounting_boundary(
    engine: Engine, session_factory
) -> None:
    """A live lookup and an ingestion run charge the same source + shared
    group ledger rows and pace each other; neither can bypass the other."""
    transport, requests = static_handler(load_fixture("lever", "page1.json"))
    clock, wall = FakeClock(), WallClock()
    live = make_live_service(engine, transport, clock, wall)
    assert live.lookup("lever-veo").status == "ok"
    assert len(requests) == 1

    refs = tuple(
        BoardRef(
            namespace=b.namespace,
            employer_key=b.employer,
            vendor=b.vendor,
            endpoint_family=b.endpoint_family,
            region=b.region,
            tenant=b.tenant,
        )
        for b in BOARDS
    )
    mc = registry_mc(hosts=HOSTS, boards=refs, source_vendors={k: "lever" for k in SOURCES})
    ingest = IngestionService(
        engine,
        HttpBudgets(),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=wall,
        client_factory=lambda **kw: httpx.Client(transport=transport, **kw),
        matching=mc,
        request_groups=REQUEST_GROUPS,
    )
    cfg = lever_cfg(enabled=True)
    provider = LeverProvider(cfg, sleep=clock.sleep, monotonic=clock.monotonic)
    result = ingest.run(provider, cfg, max_pages=1, page_size=3)
    # the ingest request paced behind the live lookup's ledger row (30 s
    # group interval) and was charged to the same group
    assert result.pages_committed == 1
    assert len(requests) == 2
    assert clock.slept and abs(sum(clock.slept) - 30.0) < 1e-6
    rows = ledger_rows(session_factory)
    assert rows == [
        ("lever-veo", "api.lever.test", "lever-postings-api"),
        ("lever-veo", "api.lever.test", "lever-postings-api"),
    ]
    # and conversely: a live click right after an ingest is in cooldown
    wall.advance(31.0)
    ingest.run(
        LeverProvider(cfg, sleep=clock.sleep, monotonic=clock.monotonic),
        cfg,
        max_pages=1,
        page_size=3,
    )
    assert len(requests) == 3
    cooled = live.lookup("lever-veo")
    assert cooled.status == "cooldown"
    assert len(requests) == 3  # zero dispatch


def test_ledger_failure_is_a_closed_gate_with_zero_dispatch(
    engine: Engine, session_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport, requests = static_handler(load_fixture("lever", "live_veo.json"))
    clock, wall = FakeClock(), WallClock()
    service = make_live_service(engine, transport, clock, wall)

    def boom(*args: object, **kwargs: object) -> None:
        raise SQLAlchemyError("ledger down")

    monkeypatch.setattr(service._ledger, "record", boom)
    outcome = service.lookup("lever-veo")
    assert outcome.status == "error"
    assert outcome.error_kind == "accounting_unavailable"
    assert outcome.dispatched is False  # refused: nothing was sent or charged
    assert requests == []  # the gate records before sending: nothing dispatched


def test_preflight_pacing_ledger_failure_is_a_closed_gate_with_zero_dispatch(
    engine: Engine, session_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M04E closeout: the preflight `pacing_wait(provider)` reads the ledger
    OUTSIDE the dispatch try-block in the reviewed code — a ledger failure
    there must still return a sanitized `accounting_unavailable` outcome with
    ZERO provider dispatch (not an unhandled exception / 500)."""
    transport, requests = static_handler(load_fixture("lever", "live_veo.json"))
    clock, wall = FakeClock(), WallClock()
    service = make_live_service(engine, transport, clock, wall)

    def boom(*args: object, **kwargs: object) -> None:
        raise SQLAlchemyError("ledger down during preflight pacing read")

    # the pacing gate's persisted-last / window hooks read the ledger
    monkeypatch.setattr(service._ledger, "last_request_at", boom)
    monkeypatch.setattr(service._ledger, "window_wait", boom)
    outcome = service.lookup("lever-veo")
    assert outcome.status == "error"
    assert outcome.error_kind == "accounting_unavailable"
    assert outcome.dispatched is False
    assert requests == []  # zero provider dispatch
    assert ledger_rows(session_factory) == []  # nothing charged


def _seed_binding(session_factory: sessionmaker, **overrides: object) -> None:
    row = BoardBinding(
        namespace="lever-veo",
        employer_key="veo",
        vendor="lever",
        endpoint_family="postings-api",
        region="global",
        tenant="veo",
        site_selector="",
        binding={
            "employer_key": "veo",
            "vendor": "lever",
            "endpoint_family": "postings-api",
            "region": "global",
            "tenant": "veo",
            "site_selector": "",
        },
        rule_version="m04a.1",
        populated=False,
        bound_at=NOW,
    )
    for key, value in overrides.items():
        setattr(row, key, value)
    with session_factory() as session:
        session.add(row)
        session.commit()


def _binding_rows(session_factory: sessionmaker) -> list[tuple]:
    with session_factory() as session:
        return [
            (r.namespace, r.vendor, r.region, r.tenant, r.populated)
            for r in session.execute(select(BoardBinding)).scalars().all()
        ]


def test_conflicting_durable_binding_is_rejected_with_zero_requests_and_no_writes(
    engine: Engine, session_factory
) -> None:
    """M04E closeout: the configured live board is validated against its
    DURABLE binding (read-only `verify_board_bindings`) before network
    dispatch. A populated namespace whose stored binding conflicts with the
    reviewed registry is rejected with zero requests, and the transient
    lookup never creates or modifies board bindings."""
    _seed_binding(session_factory, tenant="other-tenant", populated=True)
    before = _binding_rows(session_factory)
    transport, requests = static_handler(load_fixture("lever", "live_veo.json"))
    clock, wall = FakeClock(), WallClock()
    service = make_live_service(engine, transport, clock, wall)
    outcome = service.lookup("lever-veo")
    assert outcome.status == "error"
    assert outcome.error_kind == "binding_conflict"
    assert outcome.dispatched is False
    assert requests == []  # zero provider requests
    assert ledger_rows(session_factory) == []  # nothing charged
    assert _binding_rows(session_factory) == before  # bindings untouched


def test_durable_binding_of_another_vendor_on_the_namespace_is_rejected(
    engine: Engine, session_factory
) -> None:
    """The replacement hole: a durable binding for a DIFFERENT provider on the
    same namespace conflicts with the configured Lever source (read-only
    source-binding check) — rejected before dispatch with zero requests."""
    _seed_binding(session_factory, vendor="ashby", tenant="veo")
    before = _binding_rows(session_factory)
    transport, requests = static_handler(load_fixture("lever", "live_veo.json"))
    clock, wall = FakeClock(), WallClock()
    service = make_live_service(engine, transport, clock, wall)
    outcome = service.lookup("lever-veo")
    assert outcome.status == "error"
    assert outcome.error_kind == "binding_conflict"
    assert outcome.dispatched is False
    assert requests == []
    assert _binding_rows(session_factory) == before


def test_matching_durable_binding_allows_the_lookup_without_modifying_it(
    engine: Engine, session_factory
) -> None:
    """A durable binding that AGREES with the reviewed registry does not block
    the transient lookup, and the lookup leaves the binding untouched."""
    _seed_binding(session_factory)  # exactly the configured lever-veo tuple
    before = _binding_rows(session_factory)
    transport, requests = static_handler(load_fixture("lever", "live_veo.json"))
    clock, wall = FakeClock(), WallClock()
    service = make_live_service(engine, transport, clock, wall)
    outcome = service.lookup("lever-veo")
    assert outcome.status == "ok"
    assert outcome.dispatched is True
    assert len(requests) == 1
    assert _binding_rows(session_factory) == before  # read-only: no binding writes


def test_dispatched_flag_distinguishes_refusals_from_accounted_attempts(
    engine: Engine, session_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M04E closeout: outcomes carry a `dispatched` flag so failure messages
    can distinguish refused requests (zero dispatch) from dispatched and
    accounted-for attempts (charged exactly once)."""
    transport, requests = static_handler(load_fixture("lever", "live_veo.json"))
    clock, wall = FakeClock(), WallClock()
    service = make_live_service(engine, transport, clock, wall)
    ok = service.lookup("lever-veo")
    assert ok.status == "ok" and ok.dispatched is True and len(requests) == 1
    cooldown = service.lookup("lever-veo")  # within the shared 30 s interval
    assert cooldown.status == "cooldown" and cooldown.dispatched is False
    assert len(requests) == 1  # zero dispatch
    with IngestionLock(engine):
        busy = service.lookup("lever-veo")
    assert busy.status == "busy" and busy.dispatched is False
    assert len(requests) == 1

    # a dispatched failure (429) is charged once and flagged dispatched
    throttle_transport, throttle_requests = static_handler(
        "[]", status=429, headers={"retry-after": "60"}
    )
    clock2, wall2 = FakeClock(), WallClock()
    wall2.advance(31.0)
    service2 = make_live_service(engine, throttle_transport, clock2, wall2)
    throttled = service2.lookup("lever-veo")
    assert throttled.status == "error" and throttled.error_kind == "throttled"
    assert throttled.dispatched is True
    assert len(throttle_requests) == 1
    assert len(ledger_rows(session_factory)) == 2  # ok + throttled, each once

    # a ledger failure at dispatch time is a closed gate: NOT dispatched
    def boom(*args: object, **kwargs: object) -> None:
        raise SQLAlchemyError("ledger down")

    monkeypatch.setattr(service2._ledger, "record", boom)
    wall2.advance(61.0)  # past the embargo
    closed = service2.lookup("lever-veo")
    assert closed.status == "error" and closed.error_kind == "accounting_unavailable"
    assert closed.dispatched is False
    assert len(throttle_requests) == 1  # still zero new dispatch


def test_disabled_lever_sources_still_block_ingest_with_zero_requests(
    engine: Engine, session_factory
) -> None:
    transport, requests = static_handler(load_fixture("lever", "live_veo.json"))
    clock, wall = FakeClock(), WallClock()
    refs = tuple(
        BoardRef(
            namespace=b.namespace,
            employer_key=b.employer,
            vendor=b.vendor,
            endpoint_family=b.endpoint_family,
            region=b.region,
            tenant=b.tenant,
        )
        for b in BOARDS
    )
    mc = registry_mc(hosts=HOSTS, boards=refs, source_vendors={k: "lever" for k in SOURCES})
    ingest = IngestionService(
        engine,
        HttpBudgets(),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=wall,
        client_factory=lambda **kw: httpx.Client(transport=transport, **kw),
        matching=mc,
        request_groups=REQUEST_GROUPS,
    )
    for key, tenant in (("lever-veo", "veo"), ("lever-inpay-2", "inpay-2")):
        cfg = lever_cfg(key, tenant, enabled=False)
        provider = LeverProvider(cfg, sleep=clock.sleep, monotonic=clock.monotonic)
        with pytest.raises(SourceDisabledError):
            ingest.run(provider, cfg, max_pages=1, page_size=3)
    assert requests == []
    with session_factory() as session:
        assert session.execute(select(func.count(IngestionRun.id))).scalar_one() == 0


# ---------------------------------------------------------------------------
# Sanitized errors
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "status", "headers", "kind"),
    [
        ("[]", 404, None, "permanent_request"),
        ("{not json", 200, None, "invalid_response"),
        ("[]", 500, None, "transport"),
    ],
)
def test_error_kinds_are_sanitized(
    engine: Engine,
    session_factory,
    body: str,
    status: int,
    headers: dict[str, str] | None,
    kind: str,
) -> None:
    transport, requests = static_handler(body, status, headers)
    clock, wall = FakeClock(), WallClock()
    service = make_live_service(engine, transport, clock, wall)
    outcome = service.lookup("lever-veo")
    assert outcome.status == "error"
    assert outcome.error_kind == kind
    assert len(requests) == 1  # failure still charged once


def test_unexpected_adapter_error_is_sanitized_and_never_leaks_payload(
    engine: Engine, session_factory, caplog: pytest.LogCaptureFixture
) -> None:
    requests: list[httpx.Request] = []

    def counting(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        raise RuntimeError("ZZSYNTH-RAW-EXCEPTION-MARKER boom")

    clock, wall = FakeClock(), WallClock()
    service = make_live_service(engine, httpx.MockTransport(counting), clock, wall)
    with caplog.at_level("WARNING"):
        outcome = service.lookup("lever-veo")
    assert outcome.status == "error"
    assert outcome.error_kind == "adapter_error:RuntimeError"
    outcome_blob = " ".join(str(v) for v in vars(outcome).values())
    assert "ZZSYNTH" not in outcome_blob
    assert "ZZSYNTH" not in caplog.text


# ---------------------------------------------------------------------------
# Zero durable provider-content writes (full DB comparison + marker scan)
# ---------------------------------------------------------------------------


def test_synthetic_lookup_changes_only_request_accounting(
    engine: Engine, session_factory, caplog
) -> None:
    # Seed a little existing catalog so "unchanged" is meaningful.
    with session_factory() as session:
        apply_page(
            session,
            "freehire",
            ObservationPage(
                observations=[
                    SourceObservation(
                        external_id="fh-1",
                        title="Existing catalog row",
                        listing_url="https://ats.example.com/jobs/fh-1",
                    )
                ]
            ),
            NOW,
        )
        session.commit()
    before = dump_all_tables(session_factory)

    transport, requests = static_handler(load_fixture("lever", "live_veo.json"))
    clock, wall = FakeClock(), WallClock()
    service = make_live_service(engine, transport, clock, wall)
    with caplog.at_level("DEBUG"):
        outcome = service.lookup("lever-veo")
    assert outcome.status == "ok" and len(requests) == 1

    after = dump_all_tables(session_factory)
    changed = {name for name in before if before[name] != after.get(name)}
    assert changed == {"provider_requests"}, changed  # only allowlisted accounting moved
    assert len(after["provider_requests"]) - len(before["provider_requests"]) == 1
    # distinctive synthetic title/URL/ID/description markers appear NOWHERE
    # in any database row (provider content, IDs, links, queries, descriptions)
    assert scan_all_tables_for_markers(session_factory, MARKERS) == []
    # ... and nowhere in captured logs
    assert "ZZSYNTH" not in caplog.text
    assert "aaaa0000" not in caplog.text


# ---------------------------------------------------------------------------
# API surface (TestClient): routes, headers, refusals, no automatic dispatch
# ---------------------------------------------------------------------------


def make_client(
    engine: Engine,
    session_factory: sessionmaker,
    transport,
    clock,
    wall,
    *,
    marker_dir=None,
) -> TestClient:
    service = make_live_service(engine, transport, clock, wall, marker_dir=marker_dir)
    app = create_app(session_factory, dict(SOURCES), now=wall, live_service=service)
    return TestClient(app)


def test_api_reads_send_zero_source_requests_and_boards_are_listed(
    engine: Engine, session_factory
) -> None:
    transport, requests = static_handler(load_fixture("lever", "live_veo.json"))
    clock, wall = FakeClock(), WallClock()
    client = make_client(engine, session_factory, transport, clock, wall)
    assert client.get("/health").status_code == 200
    assert client.get("/jobs").status_code == 200
    assert client.get("/catalog/summary").status_code == 200
    assert client.get("/sources").status_code == 200
    assert client.get("/ingestion-runs").status_code == 200
    boards = client.get("/live/boards")
    assert boards.status_code == 200
    assert boards.headers["cache-control"].startswith("no-store")
    assert [b["key"] for b in boards.json()["items"]] == ["lever-inpay-2", "lever-veo"]
    assert requests == []  # page load / filter / refresh paths never dispatch


def test_api_lookup_success_response_shape_and_no_store_header(
    engine: Engine, session_factory
) -> None:
    transport, requests = static_handler(load_fixture("lever", "live_veo.json"))
    clock, wall = FakeClock(), WallClock()
    client = make_client(engine, session_factory, transport, clock, wall)
    resp = client.post("/live/lookup", json={"source": "lever-veo"})
    assert resp.status_code == 200
    assert resp.headers["cache-control"].startswith("no-store")
    assert resp.headers["pragma"] == "no-cache"
    body = resp.json()
    assert body["status"] == "ok"
    assert body["source"] == {
        "key": "lever-veo",
        "name": "Lever — veo",
        "url": "https://jobs.lever.co/veo",
    }
    assert body["looked_up_at"] is not None
    assert body["rows_returned"] == 3 and body["rejected_count"] == 1
    assert body["dispatched"] is True  # a dispatched attempt, charged once
    item = body["items"][0]
    assert item["title"].startswith("ZZSYNTH-MARKER-TITLE Senior")
    assert item["work_mode"] == "hybrid"
    assert item["employment_type"] == "Full Time"
    assert item["listing_url"] == f"https://jobs.lever.co/veo/{U1}"
    assert item["apply_url"] == f"https://jobs.lever.co/veo/{U1}/apply"
    assert len(requests) == 1
    # a second click within the shared interval: cooldown, zero dispatch
    resp2 = client.post("/live/lookup", json={"source": "lever-veo"})
    assert resp2.status_code == 200
    assert resp2.json()["status"] == "cooldown"
    assert resp2.json()["retry_after_seconds"] is not None
    assert resp2.json()["dispatched"] is False  # refused: no request was sent
    assert len(requests) == 1


def test_api_binding_conflict_is_refused_with_zero_requests(
    engine: Engine, session_factory
) -> None:
    """API surface of the durable-binding preflight: a conflicting namespace
    is refused (sanitized kind, dispatched=false) with zero provider
    requests and no board-binding writes."""
    _seed_binding(session_factory, tenant="other-tenant", populated=True)
    before = _binding_rows(session_factory)
    transport, requests = static_handler(load_fixture("lever", "live_veo.json"))
    clock, wall = FakeClock(), WallClock()
    client = make_client(engine, session_factory, transport, clock, wall)
    resp = client.post("/live/lookup", json={"source": "lever-veo"})
    assert resp.status_code == 200
    assert resp.headers["cache-control"].startswith("no-store")
    body = resp.json()
    assert body["status"] == "error"
    assert body["error_kind"] == "binding_conflict"
    assert body["dispatched"] is False
    assert requests == []
    assert ledger_rows(session_factory) == []
    assert _binding_rows(session_factory) == before


def test_api_refusals_and_input_validation_send_zero_requests(
    engine: Engine, session_factory
) -> None:
    transport, requests = static_handler(load_fixture("lever", "live_veo.json"))
    clock, wall = FakeClock(), WallClock()
    client = make_client(engine, session_factory, transport, clock, wall)
    assert client.post("/live/lookup", json={"source": "lever-seb"}).status_code == 403
    assert client.post("/live/lookup", json={"source": "unknown-key"}).status_code == 404
    # caller-supplied URLs are impossible: the schema only accepts a source key
    assert (
        client.post("/live/lookup", json={"source": "https://evil.example.com/x"}).status_code
        == 422
    )
    assert client.post("/live/lookup", json={"source": "lever-veo?mode=json"}).status_code == 422
    assert client.post("/live/lookup", json={}).status_code == 422
    # cross-origin outbound action refused
    resp = client.post(
        "/live/lookup", json={"source": "lever-veo"}, headers={"Origin": "https://evil.example.com"}
    )
    assert resp.status_code == 403
    # loopback origin (the served SPA) is allowed
    ok = client.post(
        "/live/lookup",
        json={"source": "lever-veo"},
        headers={"Origin": "http://127.0.0.1:8000"},
    )
    assert ok.status_code == 200 and ok.json()["status"] == "ok"
    assert len(requests) == 1  # only the allowed loopback click dispatched


# ---------------------------------------------------------------------------
# Post-merge P2: HTTP-level embargo_persistence forwarding on /live/lookup
# ---------------------------------------------------------------------------


def _lookup_429_client(engine: Engine, session_factory, marker_dir=None) -> tuple[TestClient, list]:
    transport, requests = static_handler("[]", status=429, headers={"retry-after": "120"})
    clock, wall = FakeClock(), WallClock()
    client = make_client(engine, session_factory, transport, clock, wall, marker_dir=marker_dir)
    return client, requests


def test_api_lookup_forwards_embargo_persistence_durable(engine: Engine, session_factory) -> None:
    """HTTP-level regression: POST /live/lookup forwards
    `outcome.embargo_persistence` — "durable" when the 429 Retry-After embargo
    landed in `live_embargoes`."""
    client, requests = _lookup_429_client(engine, session_factory)
    resp = client.post("/live/lookup", json={"source": "lever-veo"})
    assert resp.status_code == 200
    assert resp.headers["cache-control"].startswith("no-store")
    body = resp.json()
    assert body["status"] == "error" and body["error_kind"] == "throttled"
    assert body["retry_after_seconds"] == 120.0
    assert body["dispatched"] is True
    assert body["embargo_persistence"] == "durable"
    assert len(requests) == 1  # the dispatched 429 attempt, charged once


def test_api_lookup_forwards_embargo_persistence_recovery_marker(
    engine: Engine, session_factory, monkeypatch, tmp_path
) -> None:
    """... "recovery_marker" when the database write failed but the fail-closed
    marker landed on disk (still restart-safe)."""
    client, requests = _lookup_429_client(engine, session_factory, marker_dir=tmp_path)

    def broken_record(self, scope_key, expires_at):
        raise SQLAlchemyError("db down")

    monkeypatch.setattr(EmbargoStore, "record", broken_record)
    resp = client.post("/live/lookup", json={"source": "lever-veo"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "error" and body["error_kind"] == "throttled"
    assert body["embargo_persistence"] == "recovery_marker"
    assert len(requests) == 1
    with session_factory() as session:
        assert session.execute(select(LiveEmbargo)).scalars().all() == []  # DB write failed
    assert len(list(tmp_path.glob("embargo-*.json"))) == 1  # ...but the marker is on disk


def test_api_lookup_forwards_embargo_persistence_unresolved(
    engine: Engine, session_factory, monkeypatch, tmp_path
) -> None:
    """... "unresolved" when NEITHER durable mechanism worked — surfaced to
    the frontend as the not-restart-safe operational failure requiring
    intervention."""
    client, requests = _lookup_429_client(engine, session_factory, marker_dir=tmp_path)

    def broken_record(self, scope_key, expires_at):
        raise SQLAlchemyError("db down")

    def broken_marker(self, scope_key, expires_at):
        raise OSError("disk unwritable")

    monkeypatch.setattr(EmbargoStore, "record", broken_record)
    monkeypatch.setattr(EmbargoStore, "write_recovery_marker", broken_marker)
    resp = client.post("/live/lookup", json={"source": "lever-veo"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "error" and body["error_kind"] == "throttled"
    assert body["embargo_persistence"] == "unresolved"
    assert body["dispatched"] is True
    assert len(requests) == 1
    assert list(tmp_path.glob("embargo-*")) == []


def test_api_lookup_non_embargo_outcomes_carry_null_embargo_persistence(
    engine: Engine, session_factory
) -> None:
    """The field is always present in the /live/lookup response: null when no
    embargo was recorded (ok and pacing cooldown alike)."""
    transport, requests = static_handler(load_fixture("lever", "live_veo.json"))
    clock, wall = FakeClock(), WallClock()
    client = make_client(engine, session_factory, transport, clock, wall)
    resp = client.post("/live/lookup", json={"source": "lever-veo"})
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"
    assert resp.json()["embargo_persistence"] is None
    # a second click within the shared 30 s group interval: cooldown, null
    resp2 = client.post("/live/lookup", json={"source": "lever-veo"})
    assert resp2.json()["status"] == "cooldown"
    assert resp2.json()["embargo_persistence"] is None
    assert resp2.json()["dispatched"] is False
    assert len(requests) == 1


# ---------------------------------------------------------------------------
# Config validation of the reviewed allowlist
# ---------------------------------------------------------------------------


def test_live_lookup_allowlist_config_validation() -> None:
    from roleradar.config import _check_live_lookup

    base_sources = dict(SOURCES)
    # happy path
    settings = _check_live_lookup({"allow": ["lever-veo", "lever-inpay-2"]}, base_sources, REGISTRY)
    assert settings.allow == ["lever-veo", "lever-inpay-2"]
    # unknown source key
    with pytest.raises(ValueError, match="not a configured"):
        _check_live_lookup({"allow": ["nope"]}, base_sources, REGISTRY)
    # non-ATS / non-board source
    non_ats = dict(base_sources)
    non_ats["freehire"] = SourceConfig(
        source_key="freehire",
        enabled=True,
        base_url="https://freehire.test/api",
        page_size=5,
        display_name="Freehire",
        site_url="https://freehire.me",
        kind="freehire",
    )
    with pytest.raises(ValueError, match="board-scoped ATS"):
        _check_live_lookup({"allow": ["freehire"]}, non_ats, REGISTRY)
    # blocked / retired boards can never be allowlisted
    blocked = BoardRegistry(
        employers={},
        boards={
            "lever-seb": _board_entry("lever-seb", "seb", region="eu", state="blocked"),
        },
        board_index={("lever", "eu", "seb"): "lever-seb"},
    )
    with pytest.raises(ValueError, match="blocked"):
        _check_live_lookup({"allow": ["lever-seb"]}, base_sources, blocked)
    # malformed keys / duplicates / bad bounds
    with pytest.raises(ValueError, match="valid source key"):
        _check_live_lookup({"allow": ["https://x"]}, base_sources, REGISTRY)
    with pytest.raises(ValueError, match="more than once"):
        _check_live_lookup({"allow": ["lever-veo", "lever-veo"]}, base_sources, REGISTRY)
    with pytest.raises(ValueError, match="dispatch_timeout_seconds"):
        _check_live_lookup({"allow": [], "dispatch_timeout_seconds": 0}, base_sources, REGISTRY)
    with pytest.raises(ValueError, match="page_limit"):
        _check_live_lookup({"allow": [], "page_limit": 0}, base_sources, REGISTRY)
    # empty allowlist is valid (surface disabled)
    assert _check_live_lookup(None, base_sources, REGISTRY).allow == []
