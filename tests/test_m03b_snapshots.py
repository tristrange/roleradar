"""M03B Ashby snapshot coverage matrix (ADR 0005).

Complete/partial/failed/filtered/rolling/truncated/empty and suspicious
snapshots against real PostgreSQL with a mocked transport. Zero false closure
transitions: omission only ever marks missing+recheck, and only from a
VALIDATED whole-board snapshot of the registered tenant; suspicious snapshots
are quarantined with their counts visible and apply nothing.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.catalog.availability import (
    OccurrenceAvailabilityState,
    occurrence_availability,
)
from roleradar.catalog.lifecycle import decide_snapshot
from roleradar.config import AvailabilitySettings, SourceConfig
from roleradar.domain import BoardSnapshot
from roleradar.ingestion.service import IngestionService
from roleradar.models import BoardCoverage, IngestionRun, RunOutcome, SourceOccurrence
from roleradar.providers.ashby import AshbyProvider
from tests.conftest import FakeClock, HttpBudgets

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
UUID1 = "11111111-1111-4111-8111-111111111111"
UUID2 = "22222222-2222-4222-8222-222222222222"
UUID3 = "33333333-3333-4333-8333-333333333333"
UUID4 = "44444444-4444-4444-8444-444444444444"


def ashby_cfg(
    key: str = "ashby-teton", board: str = "teton", snapshot: bool = True
) -> SourceConfig:
    return SourceConfig(
        source_key=key,
        enabled=True,
        base_url="https://ashby.test/posting-api/job-board",
        page_size=100,
        display_name="Ashby — Teton AI",
        site_url="https://jobs.ashbyhq.com/teton",
        scope={"snapshot": "complete_board"} if snapshot else {},
        kind="ashby",
        adapter={"board": board, "employer_label": "Teton AI"},
    )


def job_row(
    jid: str, *, listed: bool = True, tenant: str = "teton", title: str = "Role"
) -> dict[str, object]:
    return {
        "id": jid,
        "title": title,
        "location": "Copenhagen",
        "workplaceType": "OnSite",
        "isRemote": False,
        "isListed": listed,
        "publishedAt": "2026-11-26T10:00:00Z",
        "jobUrl": f"https://jobs.ashbyhq.com/{tenant}/{jid}",
        "applyUrl": f"https://jobs.ashbyhq.com/{tenant}/{jid}/application",
    }


def board_payload(*jobs: dict[str, object]) -> str:
    return json.dumps({"jobs": list(jobs)})


def board_transport(
    bodies: list[str], requests: list[httpx.Request] | None = None
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        index = min(len(requests or []) - 1, len(bodies) - 1) if requests is not None else 0
        return httpx.Response(200, text=bodies[index])

    return httpx.MockTransport(handler)


def make_service(
    engine: Engine, http_budgets: HttpBudgets, transport: httpx.MockTransport, now: list[datetime]
) -> IngestionService:
    clock = FakeClock()
    return IngestionService(
        engine,
        http_budgets,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=lambda: now[0],
        client_factory=lambda **kwargs: httpx.Client(transport=transport, **kwargs),
    )


def run_board(
    engine: Engine,
    http_budgets: HttpBudgets,
    body: str,
    now: list[datetime],
    cfg: SourceConfig | None = None,
) -> object:
    cfg = cfg or ashby_cfg()
    service = make_service(engine, http_budgets, board_transport([body]), now)
    return service.run(AshbyProvider(cfg), cfg, 1, 100)


def coverage_of(
    session_factory: sessionmaker, source_key: str = "ashby-teton"
) -> BoardCoverage | None:
    with session_factory() as session:
        return session.get(BoardCoverage, source_key)


def occurrences(
    session_factory: sessionmaker, source_key: str = "ashby-teton"
) -> list[SourceOccurrence]:
    with session_factory() as session:
        return list(
            session.execute(
                select(SourceOccurrence)
                .where(SourceOccurrence.source_key == source_key)
                .order_by(SourceOccurrence.external_id)
            ).scalars()
        )


SETTINGS = AvailabilitySettings()


def occ_state(occ: SourceOccurrence, now: datetime) -> OccurrenceAvailabilityState:
    return occurrence_availability(occ, now, SETTINGS).state


def test_validated_snapshot_establishes_baseline_and_marks_omission_missing(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    now = [NOW]
    first = run_board(engine, http_budgets, board_payload(job_row(UUID1), job_row(UUID2)), now)
    assert first.outcome is RunOutcome.COMPLETED
    cov = coverage_of(session_factory)
    assert cov is not None
    assert cov.trusted_raw_count == 2 and cov.last_snapshot_outcome == "validated"
    assert cov.trusted_raw_ids == [UUID1, UUID2]
    occs = occurrences(session_factory)
    assert [o.external_id for o in occs] == [UUID1, UUID2]
    assert all(o.missing_since is None for o in occs)

    # A validated snapshot omitting UUID2 marks it missing + recheck due —
    # never closed.
    now[0] = NOW + timedelta(hours=1)
    second = run_board(engine, http_budgets, board_payload(job_row(UUID1)), now)
    assert second.outcome is RunOutcome.COMPLETED
    occs = {o.external_id: o for o in occurrences(session_factory)}
    assert occs[UUID1].missing_since is None
    assert occs[UUID2].missing_since == NOW + timedelta(hours=1)
    assert occs[UUID2].missing_run_id == second.run_id
    assert occ_state(occs[UUID2], NOW + timedelta(hours=1)) is OccurrenceAvailabilityState.MISSING
    assert occ_state(occs[UUID1], NOW + timedelta(hours=1)) is OccurrenceAvailabilityState.OBSERVED

    # A newer authoritative board presence clears the missing fact.
    now[0] = NOW + timedelta(hours=2)
    run_board(engine, http_budgets, board_payload(job_row(UUID1), job_row(UUID2)), now)
    occs = {o.external_id: o for o in occurrences(session_factory)}
    assert occs[UUID2].missing_since is None


def test_empty_snapshot_for_populated_board_is_quarantined_and_applies_nothing(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    now = [NOW]
    run_board(engine, http_budgets, board_payload(job_row(UUID1), job_row(UUID2)), now)
    now[0] = NOW + timedelta(hours=1)
    result = run_board(engine, http_budgets, board_payload(), now)
    assert result.outcome is RunOutcome.PARTIAL
    assert result.stop_reason == "snapshot_quarantined_empty"
    cov = coverage_of(session_factory)
    assert cov is not None
    assert cov.last_snapshot_outcome == "quarantined_empty"
    assert cov.quarantine_reason == "empty snapshot for a formerly populated board"
    # Baseline unchanged; no omissions applied; occurrences untouched.
    assert cov.trusted_raw_count == 2
    occs = {o.external_id: o for o in occurrences(session_factory)}
    assert all(o.missing_since is None for o in occs.values())
    assert len(occs) == 2


def test_shrink_beyond_half_is_quarantined(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    now = [NOW]
    ids = [UUID1, UUID2, UUID3, UUID4]
    run_board(engine, http_budgets, board_payload(*(job_row(i) for i in ids)), now)
    now[0] = NOW + timedelta(hours=1)
    result = run_board(engine, http_budgets, board_payload(job_row(UUID1)), now)
    assert result.outcome is RunOutcome.PARTIAL
    assert result.stop_reason == "snapshot_quarantined_shrink"
    cov = coverage_of(session_factory)
    assert cov is not None and cov.trusted_raw_count == 4  # baseline kept
    occs = {o.external_id: o for o in occurrences(session_factory)}
    assert all(o.missing_since is None for o in occs.values())  # no negatives


def test_duplicate_ids_and_wrong_tenant_quarantine_as_drift(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    now = [NOW]
    # Duplicate usable IDs -> schema drift.
    result = run_board(engine, http_budgets, board_payload(job_row(UUID1), job_row(UUID1)), now)
    assert result.outcome is RunOutcome.PARTIAL
    assert result.stop_reason == "snapshot_quarantined_drift"
    cov = coverage_of(session_factory)
    assert cov is not None and "duplicate_id" in (cov.quarantine_reason or "")
    assert occurrences(session_factory) == []  # quarantined snapshots ingest nothing

    # Wrong-tenant posting URL (parses as a posting of another tenant).
    result2 = run_board(
        engine,
        http_budgets,
        board_payload(job_row(UUID2, tenant="other-board")),
        now,
    )
    assert result2.stop_reason == "snapshot_quarantined_drift"
    cov = coverage_of(session_factory)
    assert cov is not None and "wrong_tenant" in (cov.quarantine_reason or "")
    assert occurrences(session_factory) == []


def test_dropped_rows_quarantine_coverage_but_ingest_validated_rows(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    now = [NOW]
    # Trusted baseline: two listed postings.
    first = run_board(engine, http_budgets, board_payload(job_row(UUID1), job_row(UUID2)), now)
    assert first.outcome is RunOutcome.COMPLETED

    # Next response: UUID1 still valid, UUID2 present but unmappable (no
    # title). The board is incomplete, so coverage is quarantined as
    # dropped_rows and UUID2 must NOT be marked missing from this response;
    # the validated listed row is still ingested on its own merits.
    now[0] = NOW + timedelta(hours=1)
    malformed = {"id": UUID2, "location": "Copenhagen", "isListed": True}
    result = run_board(engine, http_budgets, board_payload(job_row(UUID1), malformed), now)
    assert result.outcome is RunOutcome.PARTIAL
    assert result.failure_summary == "rows_rejected:1"
    assert result.rows_rejected == 1 and result.rows_updated == 1
    cov = coverage_of(session_factory)
    assert cov is not None
    assert cov.last_snapshot_outcome == "quarantined_drift"
    assert cov.quarantine_reason == "dropped_rows"
    assert cov.last_snapshot_rejected_count == 1
    assert cov.trusted_raw_count == 2  # baseline untouched by the quarantine
    occs = {o.external_id: o for o in occurrences(session_factory)}
    assert occs[UUID2].missing_since is None  # no omission from an incomplete board
    assert occs[UUID1].last_observed_at == NOW + timedelta(hours=1)  # valid row refreshed


def test_unlisted_ids_count_in_coverage_but_are_never_ingested(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    now = [NOW]
    result = run_board(
        engine,
        http_budgets,
        board_payload(job_row(UUID1), job_row(UUID3, listed=False)),
        now,
    )
    assert result.outcome is RunOutcome.COMPLETED
    cov = coverage_of(session_factory)
    assert cov is not None
    assert cov.trusted_raw_count == 2  # raw membership INCLUDES unlisted
    assert cov.last_snapshot_unlisted_count == 1
    assert cov.trusted_raw_ids == [UUID1, UUID3]
    occs = {o.external_id: o for o in occurrences(session_factory)}
    assert list(occs) == [UUID1]  # unlisted content is not ingested

    # A previously listed posting that becomes unlisted is marked
    # direct-link-only (not missing, not closed) and leaves discovery.
    now[0] = NOW + timedelta(hours=1)
    run_board(
        engine,
        http_budgets,
        board_payload(job_row(UUID1, listed=False), job_row(UUID3, listed=False)),
        now,
    )
    occs = {o.external_id: o for o in occurrences(session_factory)}
    assert occs[UUID1].unlisted_since == NOW + timedelta(hours=1)
    assert occs[UUID1].missing_since is None
    assert occ_state(occs[UUID1], NOW + timedelta(hours=1)) is OccurrenceAvailabilityState.UNLISTED


def test_failed_and_malformed_responses_never_produce_negatives(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    now = [NOW]
    run_board(engine, http_budgets, board_payload(job_row(UUID1), job_row(UUID2)), now)

    # HTTP 500: transport failure, run failed, no coverage transition.
    def handler_500(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="{}")

    service = make_service(engine, http_budgets, httpx.MockTransport(handler_500), now)
    result = service.run(AshbyProvider(ashby_cfg()), ashby_cfg(), 1, 100)
    assert result.outcome is RunOutcome.FAILED
    cov = coverage_of(session_factory)
    assert cov is not None and cov.trusted_raw_count == 2
    assert all(o.missing_since is None for o in occurrences(session_factory))

    # Invalid envelope: page fails, nothing applied.
    now[0] = NOW + timedelta(hours=1)
    service = make_service(
        engine, http_budgets, board_transport([json.dumps({"error": "nope"})]), now
    )
    result = service.run(AshbyProvider(ashby_cfg()), ashby_cfg(), 1, 100)
    assert result.outcome is RunOutcome.FAILED
    assert result.stop_reason == "page_failed:invalid_response"
    assert all(o.missing_since is None for o in occurrences(session_factory))


def test_rolling_scope_without_snapshot_declaration_applies_no_negatives(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    now = [NOW]
    run_board(engine, http_budgets, board_payload(job_row(UUID1), job_row(UUID2)), now)
    now[0] = NOW + timedelta(hours=1)
    # Same board data served under a scope WITHOUT snapshot=complete_board
    # (rolling/filtered intent): absence has no meaning.
    cfg = ashby_cfg(snapshot=False)
    result = run_board(engine, http_budgets, board_payload(job_row(UUID1)), now, cfg=cfg)
    assert result.outcome is RunOutcome.COMPLETED
    cov = coverage_of(session_factory)
    assert cov is not None and cov.trusted_raw_count == 2  # baseline untouched
    assert all(o.missing_since is None for o in occurrences(session_factory))


def test_page_write_rollback_leaves_no_coverage_transition(
    engine: Engine,
    http_budgets: HttpBudgets,
    session_factory: sessionmaker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import roleradar.ingestion.service as svc

    now = [NOW]
    run_board(engine, http_budgets, board_payload(job_row(UUID1)), now)

    def boom(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise RuntimeError("write exploded")

    monkeypatch.setattr(svc, "apply_page", boom)
    now[0] = NOW + timedelta(hours=1)
    # M03C: a write-path failure is infrastructure — the run is finalized
    # distinctly and the error propagates (the pass stops) instead of being
    # recorded as an ordinary page_write_failed partial run.
    from roleradar.ingestion.lock import InfrastructureError

    with pytest.raises(InfrastructureError):
        run_board(engine, http_budgets, board_payload(job_row(UUID1), job_row(UUID2)), now)
    with session_factory() as session:
        run = (
            session.execute(select(IngestionRun).order_by(IngestionRun.id.desc())).scalars().first()
        )
        assert run.stop_reason == "infrastructure_error"
        assert run.failure_summary == "infrastructure_error:catalog"
        assert run.outcome == RunOutcome.FAILED
    cov = coverage_of(session_factory)
    # The rolled-back page committed no coverage transition.
    assert cov is not None and cov.trusted_raw_count == 1
    assert cov.last_snapshot_outcome == "validated"  # from the first run only
    occs = {o.external_id: o for o in occurrences(session_factory)}
    assert list(occs) == [UUID1]


def test_decide_snapshot_unit_semantics(session_factory: sessionmaker) -> None:
    with session_factory() as session:
        session.add(BoardCoverage(source_key="ashby-teton", trusted_raw_count=10))
        session.commit()
        snap_full = BoardSnapshot(
            scope="complete_board", raw_ids=("a", "b", "c", "d", "e", "f"), unlisted_ids=()
        )
        assert decide_snapshot(session, "ashby-teton", snap_full, NOW).validated
        snap_shrink = BoardSnapshot(
            scope="complete_board", raw_ids=("a", "b", "c", "d"), unlisted_ids=()
        )
        d = decide_snapshot(session, "ashby-teton", snap_shrink, NOW)
        assert d.outcome == "quarantined_shrink"  # 4*2 < 10
        snap_empty = BoardSnapshot(scope="complete_board", raw_ids=(), unlisted_ids=())
        assert (
            decide_snapshot(session, "ashby-teton", snap_empty, NOW).outcome == "quarantined_empty"
        )
        snap_drift = BoardSnapshot(
            scope="complete_board", raw_ids=("a",), unlisted_ids=(), drift=("duplicate_id",)
        )
        d = decide_snapshot(session, "ashby-teton", snap_drift, NOW)
        assert d.outcome == "quarantined_drift" and d.reason == "duplicate_id"
        assert not d.ingest_positives
        # dropped_rows-only drift on a plausible board: coverage quarantined,
        # but the validated listed positives may still be ingested.
        snap_dropped = BoardSnapshot(
            scope="complete_board",
            raw_ids=("a", "b", "c", "d", "e", "f"),
            unlisted_ids=(),
            drift=("dropped_rows",),
            rejected_count=1,
        )
        d = decide_snapshot(session, "ashby-teton", snap_dropped, NOW)
        assert d.outcome == "quarantined_drift" and d.reason == "dropped_rows"
        assert d.ingest_positives
        # dropped_rows combined with a >50% shrink: the shrink wins and no
        # positives are ingested.
        snap_dropped_shrink = BoardSnapshot(
            scope="complete_board",
            raw_ids=("a",),
            unlisted_ids=(),
            drift=("dropped_rows",),
            rejected_count=2,
        )
        d = decide_snapshot(session, "ashby-teton", snap_dropped_shrink, NOW)
        assert d.outcome == "quarantined_shrink" and not d.ingest_positives
        # First-ever snapshot (no baseline): empty is valid zero-match, not quarantined.
        snap = BoardSnapshot(scope="complete_board", raw_ids=(), unlisted_ids=())
        assert decide_snapshot(session, "ashby-pandektes", snap, NOW).validated
