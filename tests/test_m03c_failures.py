"""M03C operational failure isolation (M03 brief, operations section).

Two-source fault injection through `run_all_pass` / `IngestionService`:

- Unexpected source-local adapter fetch failures are contained at the
  provider boundary: the run is finalized with a sanitized category
  (`adapter_error:<ExceptionType>` — never messages or payloads) and its
  already committed counters, provider resources are closed, and the NEXT
  enabled source still runs.
- Cleanup (`close`) failures are source-local: recorded sanitized
  (`cleanup_error:<ExceptionType>`), the pass continues.
- Database / ledger / catalog-invariant failures are infrastructure
  (`InfrastructureError`): the affected page rolls back, the run is finalized
  with `infrastructure_error:<category>` (never as source success or as an
  ordinary `page_write_failed`), and the whole pass STOPS — the remaining
  source is not started.
- Process-control exceptions (KeyboardInterrupt) are never caught or
  reclassified; the writer lock reconciles the interrupted run on its next
  acquisition.
- The status phase treats write failures as infrastructure and its failure
  recording never swallows database failures or process-control exceptions.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import ClassVar

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from roleradar.catalog.planner import MatchingConfig
from roleradar.catalog.service import apply_page
from roleradar.config import (
    ApiSettings,
    AreaSettings,
    AvailabilitySettings,
    Config,
    DatabaseSettings,
    HttpBudgets,
    MatchingSettings,
    SourceConfig,
)
from roleradar.domain import (
    ObservationPage,
    PermanentRequestError,
    SourceObservation,
    StatusBatch,
    StatusResult,
    WorkMode,
)
from roleradar.ingestion.lock import IngestionLock
from roleradar.ingestion.scheduler import run_all_pass
from roleradar.ingestion.service import InfrastructureError, IngestionService
from roleradar.models import IngestionRun, ListingStatus, RunOutcome, RunStatus, SourceOccurrence
from roleradar.providers.base import register_provider

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
MC = MatchingConfig(provider_hosts=frozenset({"alpha.test", "beta.test", "jobicy.test"}))


class FlakyProvider:
    """Test adapter with fault-injection modes selected via `adapter`."""

    instances: ClassVar[list[FlakyProvider]] = []

    def __init__(self, source_config: SourceConfig, *, sleep, monotonic) -> None:
        self.source_key = source_config.source_key
        self._cfg = source_config
        self.closed = False
        self.fetches = 0
        FlakyProvider.instances.append(self)

    def _page(self, ext: str, next_position: str | None = None) -> ObservationPage:
        return ObservationPage(
            observations=[
                SourceObservation(
                    external_id=ext,
                    title=f"Role {ext}",
                    work_mode=WorkMode.REMOTE,
                    listing_url=f"https://{self.source_key}.test/jobs/{ext}",
                    apply_url=f"https://{self.source_key}.test/jobs/{ext}",
                )
            ],
            next_position=next_position,
        )

    def fetch_page(self, client, scope, position, page_size):  # type: ignore[no-untyped-def]
        self.fetches += 1
        mode = self._cfg.adapter.get("mode", "ok")
        if mode == "boom":
            raise RuntimeError("secret provider payload — must never be logged")
        if mode == "boom_second":
            if self.fetches >= 2:
                raise ValueError("second page boom — secret")
            return self._page(f"{self.source_key}-{self.fetches}", next_position="page2")
        if mode == "interrupt":
            raise KeyboardInterrupt
        return self._page(f"{self.source_key}-{self.fetches}")

    def fetch_status_batch(self, client, ids, *, now):  # type: ignore[no-untyped-def]
        if self._cfg.adapter.get("status_mode") == "fail":
            raise PermanentRequestError("status endpoint down — secret")
        return StatusBatch(
            results=tuple(
                StatusResult(
                    external_id=i, status="active", response_at=now, cache_age_seconds=None
                )
                for i in ids
            )
        )

    def close(self) -> None:
        self.closed = True
        if self._cfg.adapter.get("close_mode") == "boom":
            raise RuntimeError("cleanup leak — secret")


@register_provider("flaky")
def _flaky_factory(source_config: SourceConfig, *, sleep, monotonic) -> FlakyProvider:
    return FlakyProvider(source_config, sleep=sleep, monotonic=monotonic)


def flaky_cfg(
    key: str,
    *,
    mode: str = "ok",
    close_mode: str | None = None,
    status: bool = False,
    status_mode: str = "ok",
) -> SourceConfig:
    adapter = {"mode": mode, "status_mode": status_mode}
    if close_mode:
        adapter["close_mode"] = close_mode
    return SourceConfig(
        source_key=key,
        kind="flaky",
        enabled=True,
        base_url=f"https://{key}.test/api",
        page_size=5,
        display_name=key,
        site_url=f"https://{key}.test",
        scopes={"default": {"q": "x"}},
        adapter=adapter,
        availability=AvailabilitySettings(
            has_status_route=status, status_batch_size=100, status_max_batches_per_run=2
        ),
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


def client_factory(**kwargs) -> httpx.Client:
    return httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, text="{}")), **kwargs
    )


def run_pass(engine, http_budgets, config):  # type: ignore[no-untyped-def]
    return run_all_pass(
        engine,
        http_budgets,
        config,
        max_pages=2,
        matching=MC,
        source_tiers={},
        client_factory=client_factory,
        log=lambda line: None,
    )


def get_runs(session_factory: sessionmaker) -> dict[str, IngestionRun]:
    with session_factory() as session:
        return {r.source_key: r for r in session.execute(select(IngestionRun)).scalars().all()}


def test_adapter_fetch_error_isolated_and_next_source_continues(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    FlakyProvider.instances.clear()
    config = make_config(
        {"alpha": flaky_cfg("alpha", mode="boom"), "beta": flaky_cfg("beta")}, http_budgets
    )
    code, passes = run_pass(engine, http_budgets, config)
    assert code == 1
    by_key = {p.source_key: p for p in passes}
    # The failing source is finalized as a normal (sanitized) source failure…
    assert by_key["alpha"].outcome is RunOutcome.FAILED
    # …and the subsequent enabled source still runs to completion.
    assert by_key["beta"].outcome is RunOutcome.COMPLETED
    runs = get_runs(session_factory)
    alpha_run = runs["alpha"]
    assert alpha_run.status == RunStatus.FINISHED
    assert alpha_run.outcome == RunOutcome.FAILED
    assert alpha_run.stop_reason == "adapter_error:RuntimeError"
    # Sanitized: the exception message/payload never reaches the run record.
    assert alpha_run.failure_summary == "adapter_error:RuntimeError"
    assert "secret" not in (alpha_run.failure_summary or "")
    # Provider resources were closed despite the failure.
    alpha_prov = next(p for p in FlakyProvider.instances if p.source_key == "alpha")
    beta_prov = next(p for p in FlakyProvider.instances if p.source_key == "beta")
    assert alpha_prov.closed and beta_prov.closed


def test_adapter_error_after_committed_page_keeps_accurate_counters(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    FlakyProvider.instances.clear()
    config = make_config(
        {"alpha": flaky_cfg("alpha", mode="boom_second"), "beta": flaky_cfg("beta")}, http_budgets
    )
    code, passes = run_pass(engine, http_budgets, config)
    assert code == 1
    by_key = {p.source_key: p for p in passes}
    assert by_key["alpha"].outcome is RunOutcome.PARTIAL
    assert by_key["beta"].outcome is RunOutcome.COMPLETED
    alpha_run = get_runs(session_factory)["alpha"]
    # The first page committed before the adapter error: counters are accurate.
    assert alpha_run.pages_committed == 1
    assert alpha_run.rows_inserted == 1
    assert alpha_run.stop_reason == "adapter_error:ValueError"
    assert "secret" not in (alpha_run.failure_summary or "")


def test_cleanup_failure_is_source_local_and_reported_sanitized(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    FlakyProvider.instances.clear()
    config = make_config(
        {"alpha": flaky_cfg("alpha", close_mode="boom"), "beta": flaky_cfg("beta")}, http_budgets
    )
    code, passes = run_pass(engine, http_budgets, config)
    assert code == 1
    by_key = {p.source_key: p for p in passes}
    assert by_key["alpha"].outcome is RunOutcome.PARTIAL  # cleanup failure: not "completed"
    assert by_key["beta"].outcome is RunOutcome.COMPLETED  # pass continued
    alpha_run = get_runs(session_factory)["alpha"]
    assert "cleanup_error:RuntimeError" in (alpha_run.failure_summary or "")
    assert "secret" not in (alpha_run.failure_summary or "")
    # close() was attempted (and flagged) on both providers.
    assert all(p.closed for p in FlakyProvider.instances)


def test_page_write_db_failure_is_infrastructure_and_stops_the_pass(
    engine: Engine,
    http_budgets: HttpBudgets,
    session_factory: sessionmaker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import roleradar.ingestion.service as svc

    real_apply_page = svc.apply_page

    def broken_apply_page(session, source_key, page, now, **kwargs):  # type: ignore[no-untyped-def]
        if source_key == "alpha":
            raise IntegrityError(
                "INSERT INTO source_occurrences …", {}, Exception("secret invariant violation")
            )
        return real_apply_page(session, source_key, page, now, **kwargs)

    monkeypatch.setattr(svc, "apply_page", broken_apply_page)
    FlakyProvider.instances.clear()
    config = make_config({"alpha": flaky_cfg("alpha"), "beta": flaky_cfg("beta")}, http_budgets)
    with pytest.raises(InfrastructureError) as excinfo:
        run_pass(engine, http_budgets, config)
    assert excinfo.value.category == "db"
    runs = get_runs(session_factory)
    # The affected run is finalized distinctly — never as an ordinary
    # page_write_failed source failure, never as success.
    alpha_run = runs["alpha"]
    assert alpha_run.status == RunStatus.FINISHED
    assert alpha_run.outcome == RunOutcome.FAILED
    assert alpha_run.stop_reason == "infrastructure_error"
    assert alpha_run.failure_summary == "infrastructure_error:db"
    assert "secret" not in (alpha_run.failure_summary or "")
    # The pass STOPPED: the second source was never started (no run record).
    assert "beta" not in runs
    assert not any(p.source_key == "beta" for p in FlakyProvider.instances)


def test_process_control_exception_propagates_and_lock_reconciles(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    FlakyProvider.instances.clear()
    service = IngestionService(engine, http_budgets, client_factory=client_factory, matching=MC)
    cfg = flaky_cfg("alpha", mode="interrupt")
    with pytest.raises(KeyboardInterrupt):
        service.run(FlakyProvider(cfg, sleep=lambda s: None, monotonic=lambda: 0.0), cfg, 2, 5)
    # Provider resources were still closed by the finally path.
    assert FlakyProvider.instances[-1].closed
    with session_factory() as session:
        run = session.execute(select(IngestionRun)).scalar_one()
        assert run.status == RunStatus.RUNNING  # not finalized by any handler
    # The writer lock's next acquisition reconciles the stale run.
    with IngestionLock(engine):
        pass
    with session_factory() as session:
        run = session.execute(select(IngestionRun)).scalar_one()
        assert run.status == RunStatus.FINISHED
        assert run.outcome == RunOutcome.FAILED
        assert run.stop_reason == "interrupted"


def seed_numeric_occurrence(session_factory: sessionmaker, external_id: str = "9001") -> None:
    with session_factory() as session:
        apply_page(
            session,
            "jobicy",
            ObservationPage(
                observations=[
                    SourceObservation(
                        external_id=external_id,
                        title="Status Role",
                        work_mode=WorkMode.REMOTE,
                        listing_url=f"https://jobicy.test/jobs/{external_id}",
                        apply_url=f"https://jobicy.test/jobs/{external_id}",
                    )
                ]
            ),
            NOW,
        )
        session.commit()


def jobicy_flaky_cfg(**overrides: object) -> SourceConfig:
    cfg = flaky_cfg("jobicy", status=True, **overrides)  # type: ignore[arg-type]
    return SourceConfig(**{**cfg.__dict__, "source_key": "jobicy", "kind": "flaky"})


def test_status_phase_write_failure_is_infrastructure(
    engine: Engine,
    http_budgets: HttpBudgets,
    session_factory: sessionmaker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import roleradar.ingestion.service as svc

    seed_numeric_occurrence(session_factory)
    cfg = jobicy_flaky_cfg()

    def broken_apply_status_batch(session, source_key, batch, receipt, now):  # type: ignore[no-untyped-def]
        raise IntegrityError("UPDATE source_occurrences …", {}, Exception("secret write failure"))

    monkeypatch.setattr(svc, "apply_status_batch", broken_apply_status_batch)
    service = IngestionService(engine, http_budgets, client_factory=client_factory, matching=MC)
    with pytest.raises(InfrastructureError) as excinfo:
        service.run(FlakyProvider(cfg, sleep=lambda s: None, monotonic=lambda: 0.0), cfg, 1, 5)
    assert excinfo.value.category == "db"
    with session_factory() as session:
        run = session.execute(select(IngestionRun)).scalar_one()
        # Feed page committed; run finalized as infrastructure, not as an
        # ordinary status_write_failed outcome.
        assert run.pages_committed == 1
        assert run.outcome == RunOutcome.FAILED
        assert run.stop_reason == "infrastructure_error"
        assert run.failure_summary == "infrastructure_error:db"
        assert "secret" not in (run.failure_summary or "")
        occ = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "9001")
        ).scalar_one()
        assert occ.last_status is None  # the failed batch applied nothing


def test_status_attempt_health_write_failure_is_not_swallowed(
    engine: Engine,
    http_budgets: HttpBudgets,
    session_factory: sessionmaker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import roleradar.ingestion.service as svc

    seed_numeric_occurrence(session_factory)
    cfg = jobicy_flaky_cfg(status_mode="fail")

    def broken_record_failure(session, source_key, external_ids, outcome, now):  # type: ignore[no-untyped-def]
        raise IntegrityError("UPDATE source_occurrences …", {}, Exception("secret"))

    monkeypatch.setattr(svc, "record_status_attempt_failure", broken_record_failure)
    service = IngestionService(engine, http_budgets, client_factory=client_factory, matching=MC)
    # The provider-level status failure is ordinary, but recording its attempt
    # health hits a database failure: that must surface as infrastructure,
    # not be silently swallowed by a BaseException handler.
    with pytest.raises(InfrastructureError) as excinfo:
        service.run(FlakyProvider(cfg, sleep=lambda s: None, monotonic=lambda: 0.0), cfg, 1, 5)
    assert excinfo.value.category == "db"


def test_status_provider_failure_still_preserves_feed_pages(
    engine: Engine, http_budgets: HttpBudgets, session_factory: sessionmaker
) -> None:
    """Ordinary provider-level status failure: feed pages preserved, separate
    counters, run not failed by the status phase (regression guard for S1)."""
    seed_numeric_occurrence(session_factory)
    cfg = jobicy_flaky_cfg(status_mode="fail")
    service = IngestionService(engine, http_budgets, client_factory=client_factory, matching=MC)
    result = service.run(FlakyProvider(cfg, sleep=lambda s: None, monotonic=lambda: 0.0), cfg, 1, 5)
    assert result.pages_committed == 1
    assert result.status_failures == 1
    assert result.status_batches == 0
    assert result.outcome is RunOutcome.COMPLETED  # feed outcome unaffected
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "9001")
        ).scalar_one()
        assert occ.last_status is None
        assert occ.last_status_attempt_outcome == "status_failed:permanent_request"


def test_infrastructure_finalization_preserves_committed_status_counters(
    engine: Engine,
    http_budgets: HttpBudgets,
    session_factory: sessionmaker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR #9 review: if one status batch commits and a later batch hits an
    infrastructure failure, finalizing the run must not overwrite the durable
    status counters already committed by the successful batch (the stored
    verification facts survive and must stay counted in eval-report)."""
    import roleradar.ingestion.service as svc

    seed_numeric_occurrence(session_factory, "9001")
    seed_numeric_occurrence(session_factory, "9002")
    base = flaky_cfg("jobicy", status=True)
    cfg = SourceConfig(
        **{
            **base.__dict__,
            "source_key": "jobicy",
            "kind": "flaky",
            # One ID per batch so the phase runs two batches.
            "availability": AvailabilitySettings(
                has_status_route=True, status_batch_size=1, status_max_batches_per_run=2
            ),
        }
    )
    real_apply = svc.apply_status_batch
    calls = {"n": 0}

    def apply_then_fail(session, source_key, batch, receipt, now):  # type: ignore[no-untyped-def]
        calls["n"] += 1
        if calls["n"] >= 2:
            raise IntegrityError("UPDATE source_occurrences …", {}, Exception("secret"))
        return real_apply(session, source_key, batch, receipt, now)

    monkeypatch.setattr(svc, "apply_status_batch", apply_then_fail)
    service = IngestionService(engine, http_budgets, client_factory=client_factory, matching=MC)
    with pytest.raises(InfrastructureError):
        service.run(FlakyProvider(cfg, sleep=lambda s: None, monotonic=lambda: 0.0), cfg, 1, 5)
    with session_factory() as session:
        run = session.execute(select(IngestionRun)).scalar_one()
        assert run.stop_reason == "infrastructure_error"
        assert run.outcome == RunOutcome.FAILED
        # The first batch's durable counters survive the failure finalization.
        assert run.status_batches == 1
        assert run.status_ids_checked == 1
        occs = {o.external_id: o for o in session.execute(select(SourceOccurrence)).scalars()}
        assert occs["9001"].last_status == ListingStatus.ACTIVE  # fact stored
        assert occs["9002"].last_status is None  # failed batch applied nothing
