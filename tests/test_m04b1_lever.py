"""M04B1 Lever tests: registry-resolved identity across data planes, the
regionless-claim safeguard, strict-UUID validation, the populated-namespace
binding regression guard, config linkage for Lever boards, and a service-level
bounded run (paging, retries, caps, disabled board = zero requests).

Synthetic fixtures only; no network.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, select

from roleradar.catalog.planner import plan_catalog, reconcile
from roleradar.catalog.service import apply_page
from roleradar.config import HttpBudgets, SourceConfig, load_config
from roleradar.domain import (
    ObservationPage,
    SourceObservation,
)
from roleradar.ingestion.service import IngestionService, SourceDisabledError
from roleradar.models import BoardBinding, IngestionRun, MatchEdge, SourceOccurrence, Vacancy
from roleradar.providers.lever import LeverProvider
from roleradar.registry import (
    VENDOR_PROFILES,
    BoardBindingConflictError,
    BoardRef,
    parse_posting_url,
    sync_board_bindings,
    verify_board_bindings,
)
from tests.conftest import (
    LEVER_ACME_BOARD,
    LEVER_EU_ACME_BOARD,
    FakeClock,
    json_response,
    load_fixture,
    registry_boards,
    registry_mc,
)

NOW = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)
HOSTS = frozenset({"freehire.me", "jobicy.com", "himalayas.app", "jobs.ashbyhq.com"})

U1 = "11111111-1111-4111-8111-111111111111"
U2 = "22222222-2222-4222-8222-222222222222"
U3 = "33333333-3333-4333-8333-333333333333"
U4 = "44444444-4444-4444-8444-444444444444"
# 36 dash/hex-shaped characters that are NOT a UUID (invalid hex letters)
NOT_UUID = "gggggggg-gggg-4ggg-8ggg-gggggggggggg"

LEVER_MC = registry_mc(
    hosts=HOSTS,
    boards=registry_boards(LEVER_ACME_BOARD, LEVER_EU_ACME_BOARD),
    decoders=("freehire:ashby", "freehire:lever"),
)

# The fixtures are Veo-flavored; the service tests bind the same shape.
LEVER_VEO_BOARD = BoardRef(
    namespace="lever-veo",
    employer_key="veo",
    vendor="lever",
    endpoint_family="postings-api",
    region="global",
    tenant="veo",
)


def obs(external_id: str, title: str, **kwargs) -> SourceObservation:
    link = kwargs.pop("listing_url", f"https://ats.example.com/jobs/{external_id}")
    kwargs.setdefault("apply_url", link)
    return SourceObservation(external_id=external_id, title=title, listing_url=link, **kwargs)


def apply(session_factory, source_key, observations, when=NOW, tier=1, mc=LEVER_MC):
    with session_factory() as session:
        apply_page(
            session,
            source_key,
            ObservationPage(observations=list(observations)),
            when,
            source_tier=tier,
            matching=mc,
        )
        session.commit()


def partition(session_factory) -> list[frozenset[str]]:
    with session_factory() as session:
        rows = session.execute(select(SourceOccurrence)).scalars().all()
        by_vac: dict[int, set[str]] = {}
        for o in rows:
            by_vac.setdefault(o.vacancy_id, set()).add(f"{o.source_key}:{o.external_id}")
        return sorted(frozenset(v) for v in by_vac.values())


def counts(session_factory) -> tuple[int, int, int]:
    with session_factory() as session:
        v = session.execute(select(func.count(Vacancy.id))).scalar_one()
        o = session.execute(select(func.count(SourceOccurrence.id))).scalar_one()
        m = session.execute(select(func.count(MatchEdge.id))).scalar_one()
        return v, o, m


# ---------------------------------------------------------------------------
# Identity: typed Lever URLs across data planes (ADR 0006, M04B1)
# ---------------------------------------------------------------------------


def test_typed_lever_urls_resolve_to_their_exact_region_board(session_factory) -> None:
    # Same tenant string AND same post ID on both data planes: never merged.
    apply(
        session_factory,
        "lever-acme",
        [obs(U1, "R", listing_url=f"https://jobs.lever.co/acme/{U1}")],
        tier=0,
    )
    apply(
        session_factory,
        "lever-eu-acme",
        [obs(U1, "R", listing_url=f"https://jobs.eu.lever.co/acme/{U1}")],
        tier=0,
    )
    # An aggregator mirror with a typed GLOBAL URL joins only the global board.
    apply(
        session_factory,
        "jobicy",
        [obs("j-1", "R", listing_url=f"https://jobs.lever.co/acme/{U1}?utm_source=x")],
    )
    # An aggregator mirror with a typed EU URL (incl. the /apply variant) joins
    # only the EU board.
    apply(
        session_factory,
        "jobicy",
        [obs("j-2", "R", listing_url=f"https://jobs.eu.lever.co/acme/{U1}/apply")],
    )
    v, o, m = counts(session_factory)
    assert (v, o, m) == (2, 4, 2)
    parts = partition(session_factory)
    assert frozenset({"lever-acme:" + U1, "jobicy:j-1"}) in parts
    assert frozenset({"lever-eu-acme:" + U1, "jobicy:j-2"}) in parts


def test_regionless_lever_claim_stays_unresolved_even_with_one_board(session_factory) -> None:
    """M04B1 safeguard: a regionless Lever upstream claim is ambiguous across
    data planes and must NOT resolve merely because exactly one matching
    tenant is registered. It stays inspection evidence (0 links applied)."""
    mc = registry_mc(
        hosts=HOSTS,
        boards=registry_boards(LEVER_ACME_BOARD),  # only the GLOBAL board
        decoders=("freehire:lever",),
    )
    apply(session_factory, "lever-acme", [obs(U1, "R")], tier=0, mc=mc)
    # regionless claim: eligible shape (strict UUID) but ambiguous region
    apply(
        session_factory,
        "freehire",
        [obs("fh-1", "R", upstream_source="lever", upstream_external_id=f"acme:{U1}")],
        mc=mc,
    )
    v, o, m = counts(session_factory)
    assert (v, o, m) == (2, 2, 0)  # claim parsed but 0 links applied
    # a region-specific typed URL still resolves on the single registered board
    apply(
        session_factory,
        "jobicy",
        [obs("j-1", "R", listing_url=f"https://jobs.lever.co/acme/{U1}")],
        mc=mc,
    )
    v, o, m = counts(session_factory)
    assert (v, o, m) == (2, 3, 1)


def test_lever_claim_mismatch_cannot_contradict_a_typed_url(session_factory) -> None:
    # A regionless Lever claim never resolves (multi-region vendor), so a
    # supplied claim saying posting U1 cannot contradict a typed URL
    # identifying U2: the claim applies 0 links and the URL link alone applies.
    apply(
        session_factory,
        "freehire",
        [
            obs(
                "fh-1",
                "R",
                listing_url=f"https://jobs.lever.co/acme/{U2}",
                upstream_source="lever",
                upstream_external_id=f"acme:{U1}",
            )
        ],
    )
    apply(
        session_factory,
        "lever-acme",
        [obs(U1, "R", listing_url=f"https://jobs.lever.co/acme/{U1}")],
        tier=0,
    )
    apply(
        session_factory,
        "lever-acme",
        [obs(U2, "R", listing_url=f"https://jobs.lever.co/acme/{U2}")],
        tier=0,
    )
    v, o, m = counts(session_factory)
    # 1 raw claim was shape-eligible but 0 claim links applied; the typed URL
    # link applied exactly once (fh-1 joined lever-acme:U2, not U1).
    assert (v, o, m) == (2, 3, 1)
    parts = partition(session_factory)
    assert frozenset({"freehire:fh-1", "lever-acme:" + U2}) in parts
    assert frozenset({"lever-acme:" + U1}) in parts


def test_unsupported_upstream_format_and_non_uuid_urls_stay_inert(session_factory) -> None:
    # claim with a non-UUID id does not parse under the tightened Lever profile
    apply(
        session_factory,
        "freehire",
        [obs("fh-1", "R", upstream_source="lever", upstream_external_id=f"acme:{NOT_UUID}")],
    )
    # URL whose ID segment is 36 hex/dash chars but not a strict UUID
    apply(
        session_factory,
        "jobicy",
        [obs("j-1", "R", listing_url=f"https://jobs.lever.co/acme/{NOT_UUID}")],
    )
    apply(
        session_factory,
        "lever-acme",
        [obs(U1, "R", listing_url=f"https://jobs.lever.co/acme/{U1}")],
        tier=0,
    )
    v, o, m = counts(session_factory)
    assert (v, o, m) == (3, 3, 0)


def test_lever_url_variants_parse_strictly() -> None:
    global_p = VENDOR_PROFILES["lever"].posting_hosts[0]
    eu_p = VENDOR_PROFILES["lever"].posting_hosts[1]
    assert parse_posting_url(global_p, f"https://jobs.lever.co/acme/{U1}") == ("acme", U1)
    assert parse_posting_url(global_p, f"https://jobs.lever.co/acme/{U1}?utm=x") == ("acme", U1)
    assert parse_posting_url(global_p, f"https://jobs.lever.co/acme/{U1}/apply") == ("acme", U1)
    assert parse_posting_url(eu_p, f"https://jobs.eu.lever.co/acme/{U1}/apply") == ("acme", U1)
    # cross-region hosts never parse under the other plane's profile
    assert parse_posting_url(global_p, f"https://jobs.eu.lever.co/acme/{U1}") is None
    assert parse_posting_url(eu_p, f"https://jobs.lever.co/acme/{U1}") is None
    # non-UUID 36-char segment, non-https, port, subdomain, extra segment
    assert parse_posting_url(global_p, f"https://jobs.lever.co/acme/{NOT_UUID}") is None
    assert parse_posting_url(global_p, f"http://jobs.lever.co/acme/{U1}") is None
    assert parse_posting_url(global_p, f"https://jobs.lever.co:8443/acme/{U1}") is None
    assert parse_posting_url(global_p, f"https://www.jobs.lever.co/acme/{U1}") is None
    assert parse_posting_url(global_p, f"https://jobs.lever.co/acme/{U1}/x") is None
    # uppercase hex UUID is not the verified lowercase format
    letter_uuid = "abcdefab-cdef-4cef-8ef1-abcdefabcdef"
    assert parse_posting_url(global_p, f"https://jobs.lever.co/acme/{letter_uuid}") == (
        "acme",
        letter_uuid,
    )
    assert parse_posting_url(global_p, f"https://jobs.lever.co/acme/{letter_uuid.upper()}") is None


def test_lever_identity_replay_both_orders_is_idempotent(session_factory) -> None:
    for order in (0, 1):
        # fresh DB per order via the fixture's per-test database
        rows = [
            ("lever-acme", [obs(U1, "R", listing_url=f"https://jobs.lever.co/acme/{U1}")], 0),
            ("jobicy", [obs("j-1", "R", listing_url=f"https://jobs.lever.co/acme/{U1}")], 1),
        ]
        seq = rows if order == 0 else rows[::-1]
        for src, observations, tier in seq:
            apply(session_factory, src, observations, tier=tier)
        # replay in both orders again
        for src, observations, tier in rows + rows[::-1]:
            apply(session_factory, src, observations, tier=tier)
        v, o, m = counts(session_factory)
        assert (v, o, m) == (1, 2, 1)
        with session_factory() as session:
            stats = reconcile(session, LEVER_MC, NOW)
            session.commit()
        assert stats is not None
        assert counts(session_factory) == (1, 2, 1)
        # reset for the second order: purge everything through the planner path
        with session_factory() as session:
            session.execute(select(MatchEdge).limit(0))  # no-op, keep session warm
            for table in (SourceOccurrence, Vacancy):
                session.query(table).delete()
            session.commit()


# ---------------------------------------------------------------------------
# Durable bindings: populated-namespace regression guard (M04B1 finding)
# ---------------------------------------------------------------------------


def test_new_ats_binding_on_populated_non_ats_namespace_rejected(session_factory, engine) -> None:
    """Creating a new ATS binding for an already-populated non-ATS namespace
    would reinterpret historical data: sync/verify raise BEFORE any write, and
    a service run fails before any provider request or catalog mutation."""
    mc = registry_mc(hosts=HOSTS, boards=registry_boards())  # no lever board yet
    # freehire (a non-ATS source) collects data first
    apply(session_factory, "freehire", [obs("fh-1", "R")], mc=mc)
    with session_factory() as session:
        sync_board_bindings(session, mc.boards, NOW)
        session.commit()
    # now the reviewed registry wants to bind the SAME populated namespace as
    # a Lever board
    rogue = BoardRef(
        namespace="freehire",
        employer_key="acme",
        vendor="lever",
        endpoint_family="postings-api",
        region="global",
        tenant="acme",
    )
    conflicting = registry_mc(
        hosts=HOSTS,
        boards=(*registry_boards(), rogue),
        source_vendors={"freehire": None, "lever-acme": "lever"},
    )
    with session_factory() as session:
        before = {r.namespace: r.tenant for r in session.execute(select(BoardBinding)).scalars()}
        with pytest.raises(BoardBindingConflictError, match="freehire"):
            sync_board_bindings(session, conflicting.boards, NOW, conflicting.source_vendors)
        session.rollback()
        after = {r.namespace: r.tenant for r in session.execute(select(BoardBinding)).scalars()}
        assert before == after  # nothing written
        conflicts = verify_board_bindings(session, conflicting.boards, conflicting.source_vendors)
        assert any(c[0] == "freehire" and c[1] is None for c in conflicts)

    # service run: zero requests, no run record
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text="[]")

    clock = FakeClock()
    service = IngestionService(
        engine,
        HttpBudgets(),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=lambda: NOW,
        client_factory=lambda **kw: httpx.Client(transport=httpx.MockTransport(handler), **kw),
        matching=conflicting,
    )
    cfg = SourceConfig(
        source_key="freehire",
        enabled=True,
        base_url="https://freehire.test/api",
        page_size=10,
        display_name="freehire",
        site_url="https://freehire.me",
        kind="freehire",
    )
    with pytest.raises(BoardBindingConflictError, match="freehire"):
        service.run(_StubProvider("freehire"), cfg, max_pages=1, page_size=10)
    assert requests == []
    with session_factory() as session:
        runs = session.execute(select(func.count(IngestionRun.id))).scalar_one()
        assert runs == 0


class _StubProvider:
    source_key = "freehire"

    def __init__(self, key: str) -> None:
        self.source_key = key

    def fetch_page(self, client, scope, position, page_size):  # pragma: no cover
        raise AssertionError("must not be called")


def test_lever_bindings_created_unpopulated_by_sync(session_factory) -> None:
    mc = registry_mc(hosts=HOSTS, boards=registry_boards(LEVER_ACME_BOARD, LEVER_EU_ACME_BOARD))
    with session_factory() as session:
        report = sync_board_bindings(session, mc.boards, NOW)
        session.commit()
    assert set(report.created) >= {"lever-acme", "lever-eu-acme"}
    with session_factory() as session:
        rows = {r.namespace: r for r in session.execute(select(BoardBinding)).scalars()}
    assert rows["lever-acme"].vendor == "lever" and rows["lever-acme"].region == "global"
    assert rows["lever-eu-acme"].region == "eu"
    assert all(not r.populated for r in rows.values())
    # same tenant string in two regions resolves to distinct namespaces
    assert mc.board_index[("lever", "global", "acme")] == "lever-acme"
    assert mc.board_index[("lever", "eu", "acme")] == "lever-eu-acme"


# ---------------------------------------------------------------------------
# Config linkage for Lever boards (example config ships staged/disabled)
# ---------------------------------------------------------------------------


def test_example_config_lever_boards_staged_and_disabled() -> None:
    config = load_config(Path("config.example.toml"))
    boards = config.registry.boards
    assert boards["lever-veo"].state == "staged"
    assert boards["lever-veo"].region == "global" and boards["lever-veo"].tenant == "veo"
    assert boards["lever-inpay-2"].state == "staged" and boards["lever-inpay-2"].tenant == "inpay-2"
    assert boards["lever-seb"].state == "lookup-only" and boards["lever-seb"].region == "eu"
    for key in ("lever-veo", "lever-inpay-2", "lever-seb"):
        src = config.sources[key]
        assert src.enabled is False  # no unattended acquisition without a retention policy
        assert src.provider_kind == "lever"
        assert all(not params for params in src.all_scopes().values())  # ungrouped/unfiltered
        assert all(p.get("snapshot") != "complete_board" for p in src.all_scopes().values())
    assert config.sources["lever-seb"].base_url == "https://api.eu.lever.co/v0/postings"
    assert config.sources["lever-veo"].base_url == "https://api.lever.co/v0/postings"
    group = next(g for g in config.request_groups if g.name == "lever-postings-api")
    assert set(group.hosts) == {"api.lever.co", "api.eu.lever.co"}
    assert group.min_request_interval_seconds == 30.0
    # no Lever upstream-claim decoder is configured: claims stay inert
    assert all(c.vendor != "lever" for c in config.matching.upstream_claims)


LEVER_TOML_BASE = """
[database]
url = "postgresql+psycopg://u:p@127.0.0.1:5432/db"

[[employers]]
key = "acme"
display_name = "Acme"
[[employers.evidence]]
date = "2026-12-04"
kind = "bounded-live-probe"
ref = "docs/SOURCES.md"

[[boards]]
namespace = "lever-acme"
employer = "acme"
vendor = "lever"
endpoint_family = "postings-api"
region = "{region}"
tenant = "acme"
state = "{state}"
[[boards.evidence]]
date = "2026-12-04"
kind = "endpoint-docs"
ref = "https://github.com/lever/postings-api"

[sources.lever-acme]
kind = "lever"
enabled = {enabled}
base_url = "{origin}"
page_size = 50
[sources.lever-acme.adapter]
board = "{board}"
[sources.lever-acme.scopes.default]{scope_params}

[sources.freehire]
kind = "freehire"
base_url = "https://freehire.test/api"
page_size = 5
"""


def _lever_toml(**kw) -> str:
    values = {
        "region": "global",
        "state": "staged",
        "enabled": "false",
        "origin": "https://api.lever.co/v0/postings",
        "board": "acme",
        "scope_params": "",
    }
    values.update(kw)
    return LEVER_TOML_BASE.format(**values)


def _write(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "config.toml"
    p.write_text(body)
    return p


def test_lever_source_requires_registered_board(tmp_path: Path) -> None:
    import re as _re

    body = _re.sub(r"\[\[boards\]\].*?(?=\[sources\.lever-acme\])", "", _lever_toml(), flags=_re.S)
    assert "[[boards]]" not in body
    with pytest.raises(ValueError, match="register namespace 'lever-acme'"):
        load_config(_write(tmp_path, body))


def test_lever_source_endpoint_must_match_region_origin(tmp_path: Path) -> None:
    # EU origin on a global board (and vice versa) is a config error
    with pytest.raises(ValueError, match="registry endpoint origin"):
        load_config(_write(tmp_path, _lever_toml(origin="https://api.eu.lever.co/v0/postings")))
    with pytest.raises(ValueError, match="registry endpoint origin"):
        load_config(
            _write(
                tmp_path,
                _lever_toml(region="eu", origin="https://api.lever.co/v0/postings"),
            )
        )
    # correct EU pairing loads
    config = load_config(
        _write(tmp_path, _lever_toml(region="eu", origin="https://api.eu.lever.co/v0/postings"))
    )
    assert config.registry.boards["lever-acme"].region == "eu"


def test_lever_adapter_board_must_equal_registered_tenant(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"adapter\.board must equal the registered tenant"):
        load_config(_write(tmp_path, _lever_toml(board="other")))


def test_lever_enabled_requires_board_state_enabled(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="requires board state 'enabled'"):
        load_config(_write(tmp_path, _lever_toml(enabled="true")))  # state stays staged
    config = load_config(_write(tmp_path, _lever_toml(state="enabled", enabled="true")))
    assert config.sources["lever-acme"].enabled is True


def test_lever_scope_filters_and_snapshot_scope_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="ungrouped, unfiltered"):
        load_config(_write(tmp_path, _lever_toml(scope_params='\nlocation = "Copenhagen"')))
    with pytest.raises(ValueError, match="ungrouped, unfiltered"):
        load_config(_write(tmp_path, _lever_toml(scope_params='\ngroup = "location"')))
    with pytest.raises(ValueError, match="snapshot=complete_board"):
        load_config(
            _write(
                tmp_path,
                _lever_toml(
                    state="enabled",
                    enabled="true",
                    scope_params='\nsnapshot = "complete_board"',
                ),
            )
        )


# ---------------------------------------------------------------------------
# Service-level bounded run: paging + terminal check, retries, caps, disabled
# ---------------------------------------------------------------------------


def lever_config(**overrides: object) -> SourceConfig:
    base: dict[str, object] = {
        "source_key": "lever-veo",
        "enabled": True,
        "base_url": "https://api.lever.test/v0/postings",
        "page_size": 3,
        "display_name": "Lever — Veo",
        "site_url": "https://jobs.lever.co/veo",
        "kind": "lever",
        "adapter": {"board": "veo", "employer_label": "Veo"},
    }
    base.update(overrides)
    return SourceConfig(**base)  # type: ignore[arg-type]


def _lever_service(engine, transport, clock: FakeClock, matching=None) -> IngestionService:
    return IngestionService(
        engine,
        HttpBudgets(),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=lambda: NOW,
        client_factory=lambda **kw: httpx.Client(transport=transport, **kw),
        matching=matching or registry_mc(hosts=HOSTS, boards=registry_boards(LEVER_VEO_BOARD)),
    )


def test_lever_service_run_pages_terminal_check_and_persists(session_factory, engine) -> None:
    pages = {
        "0": load_fixture("lever", "page1.json"),  # 3 rows == page_size 3 -> continue
        "3": load_fixture("lever", "page2.json"),  # 1 row (short) -> forward check
        "4": load_fixture("lever", "empty.json"),  # terminal empty page
    }
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return json_response(pages[request.url.params.get("skip", "0")])

    clock = FakeClock()
    service = _lever_service(engine, httpx.MockTransport(handler), clock)
    provider = LeverProvider(lever_config(), sleep=clock.sleep, monotonic=clock.monotonic)
    result = service.run(provider, lever_config(), max_pages=10, page_size=3)
    assert result.outcome.value == "completed"
    assert result.pages_committed == 3
    assert result.rows_seen == 4 and result.rows_inserted == 4 and result.rows_rejected == 0
    assert [r.url.params.get("skip") for r in requests] == ["0", "3", "4"]
    with session_factory() as session:
        occs = session.execute(select(SourceOccurrence)).scalars().all()
        assert {o.external_id for o in occs} == {U1, U2, U3, U4}
        # registry-resolved identity: the board namespace asserts its board key
        plan = plan_catalog(session, service._matching.with_persisted_boards(session))
        assert all(not g.abstained for g in plan.groups)


def test_lever_service_run_retries_429_then_succeeds(session_factory, engine) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return json_response("[]", status=429, headers={"retry-after": "0"})
        return json_response(load_fixture("lever", "empty.json"))

    clock = FakeClock()
    service = _lever_service(engine, httpx.MockTransport(handler), clock)
    provider = LeverProvider(lever_config(), sleep=clock.sleep, monotonic=clock.monotonic)
    result = service.run(provider, lever_config(), max_pages=5, page_size=3)
    assert result.outcome.value == "completed"
    assert result.retry_count == 1
    assert len(calls) == 2


def test_lever_service_run_capped_by_max_pages(session_factory, engine) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response(load_fixture("lever", "page1.json"))

    clock = FakeClock()
    service = _lever_service(engine, httpx.MockTransport(handler), clock)
    provider = LeverProvider(lever_config(), sleep=clock.sleep, monotonic=clock.monotonic)
    result = service.run(provider, lever_config(), max_pages=1, page_size=3)
    assert result.stop_reason == "max_pages"  # early/capped termination
    assert result.pages_committed == 1
    assert result.rows_inserted == 3


def test_lever_service_run_404_fails_without_persisting(session_factory, engine) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return json_response("[]", status=404)

    clock = FakeClock()
    service = _lever_service(engine, httpx.MockTransport(handler), clock)
    provider = LeverProvider(lever_config(), sleep=clock.sleep, monotonic=clock.monotonic)
    result = service.run(provider, lever_config(), max_pages=3, page_size=3)
    assert result.outcome.value == "failed"
    assert result.stop_reason == "page_failed:permanent_request"
    assert result.rows_inserted == 0
    with session_factory() as session:
        assert session.execute(select(func.count(SourceOccurrence.id))).scalar_one() == 0


def test_lever_service_run_stalled_traversal_preserves_first_page(session_factory, engine) -> None:
    """PR #11 review fix: if the endpoint repeats a nonempty page (ignoring
    `skip`), the run must fail the repeated traversal and report partial,
    preserving the first committed page — never report completed via
    max_pages on a stalled cursor."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return json_response(load_fixture("lever", "page1.json"))  # every skip

    clock = FakeClock()
    service = _lever_service(engine, httpx.MockTransport(handler), clock)
    provider = LeverProvider(lever_config(), sleep=clock.sleep, monotonic=clock.monotonic)
    result = service.run(provider, lever_config(), max_pages=10, page_size=3)
    assert result.outcome.value == "partial"
    assert "invalid_response" in (result.failure_summary or "")
    assert result.pages_committed == 1  # the repeated page was not committed
    assert result.rows_inserted == 3 and result.rows_updated == 0
    assert len(requests) == 2  # page 1, then the repeated page failed
    with session_factory() as session:
        assert session.execute(select(func.count(SourceOccurrence.id))).scalar_one() == 3


def test_lever_cadence_refuses_second_run_with_zero_requests(session_factory, engine) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return json_response(load_fixture("lever", "empty.json"))

    clock = FakeClock()
    service = _lever_service(engine, httpx.MockTransport(handler), clock)
    provider = LeverProvider(lever_config(), sleep=clock.sleep, monotonic=clock.monotonic)
    cfg = lever_config(min_run_interval_seconds=43200)
    first = service.run(provider, cfg, max_pages=5, page_size=3)
    assert first.outcome.value == "completed"
    assert len(requests) == 1
    from roleradar.ingestion.service import SourceCadenceError

    with pytest.raises(SourceCadenceError):
        service.run(provider, cfg, max_pages=5, page_size=3)
    assert len(requests) == 1  # second run within the cadence: zero requests


def test_disabled_lever_board_makes_zero_requests(session_factory, engine) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return json_response("[]")

    clock = FakeClock()
    service = _lever_service(engine, httpx.MockTransport(handler), clock)
    provider = LeverProvider(
        lever_config(enabled=False), sleep=clock.sleep, monotonic=clock.monotonic
    )
    with pytest.raises(SourceDisabledError):
        service.run(provider, lever_config(enabled=False), max_pages=1, page_size=3)
    assert requests == []
    with session_factory() as session:
        assert session.execute(select(func.count(IngestionRun.id))).scalar_one() == 0
