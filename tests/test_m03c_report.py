"""M03C operational-report corrections (M03 brief, operations/report section).

The evaluation report must show only measurable facts:
- no expected/missed-run estimates (historical enablement/cadence/scheduler
  coverage is not recorded, so expected counts are not measurable);
- completion rate with a clear denominator; disabled and newly configured
  sources are n/a, never a misleading 0%;
- unfinished/interrupted runs are counted separately;
- retries, recorded request counts, freshness, observed scheduling gaps (no
  cause attributed), scope coverage, separate listing-verification counters,
  retention actions and the current source configuration are all reported;
- gaps are never attributed to Mac sleep without independent evidence.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import sessionmaker

from roleradar.config import (
    ApiSettings,
    AreaSettings,
    AvailabilitySettings,
    Config,
    DatabaseSettings,
    HttpBudgets,
    MatchingSettings,
    RequestGroup,
    SourceConfig,
)
from roleradar.ingestion.report import evaluation_report
from roleradar.models import IngestionRun, ProviderRequest, RunOutcome, RunStatus

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)


def src(
    key: str, *, enabled: bool = True, cadence: float = 0.0, status_route: bool = False
) -> SourceConfig:
    return SourceConfig(
        source_key=key,
        enabled=enabled,
        base_url=f"https://{key}.test/api",
        page_size=5,
        display_name=key,
        site_url=f"https://{key}.test",
        scopes={"default": {"q": "x"}, "extra": {"q": "y"}},
        min_run_interval_seconds=cadence,
        min_request_interval_seconds=1.0,
        max_requests_in_window=25,
        request_window_seconds=60.0,
        availability=AvailabilitySettings(has_status_route=status_route),
    )


def make_config(**sources: SourceConfig) -> Config:
    return Config(
        database=DatabaseSettings(url="postgresql+psycopg://unused"),
        api=ApiSettings(),
        http=HttpBudgets(),
        area=AreaSettings(),
        matching=MatchingSettings(),
        sources=dict(sources),
        request_groups=(
            RequestGroup(
                name="shared",
                hosts=["a.test"],
                max_requests_in_window=10,
                request_window_seconds=60,
                min_request_interval_seconds=1.0,
            ),
        ),
    )


def add_run(
    session_factory: sessionmaker,
    key: str,
    *,
    started: datetime,
    outcome: RunOutcome | None = RunOutcome.COMPLETED,
    status: RunStatus = RunStatus.FINISHED,
    stop_reason: str = "exhausted",
    scope: str = "default",
    retries: int = 0,
    status_batches: int = 0,
    status_ids: int = 0,
    status_failures: int = 0,
) -> None:
    with session_factory() as session:
        session.add(
            IngestionRun(
                source_key=key,
                scope={"scope": scope, "params": {}},
                status=status,
                outcome=outcome,
                stop_reason=stop_reason,
                started_at=started,
                finished_at=started + timedelta(seconds=5),
                elapsed_ms=5000,
                max_pages=2,
                page_size=5,
                pages_committed=1,
                rows_seen=5,
                rows_rejected=0,
                rows_inserted=5,
                rows_updated=0,
                retry_count=retries,
                status_batches=status_batches,
                status_ids_checked=status_ids,
                status_failures=status_failures,
            )
        )
        session.commit()


def test_report_omits_unmeasurable_estimates_and_sleep_attribution(
    session_factory: sessionmaker,
) -> None:
    config = make_config(a=src("a", cadence=3600.0), off=src("off", enabled=False))
    add_run(session_factory, "a", started=NOW - timedelta(hours=2))
    add_run(session_factory, "a", started=NOW - timedelta(hours=1), retries=2)
    text = evaluation_report(session_factory, config, NOW, days=7.0)
    header = next(line for line in text.splitlines() if line.startswith("source"))
    # No expected/missed columns (they assumed constant enablement/cadence and
    # full scheduler coverage, which are not recorded).
    assert " exp" not in header and " miss" not in header
    totals = next(line for line in text.splitlines() if line.startswith("TOTAL"))
    assert "exp=" not in totals and "miss=" not in totals
    # No gap is attributed to sleep/downtime without independent evidence.
    assert "sleep" not in text.lower()
    assert "downtime" not in text.lower()
    # The omission is explained in the header.
    assert "not measurable" in text


def test_report_rates_have_denominators_and_disabled_sources_are_na(
    session_factory: sessionmaker,
) -> None:
    config = make_config(
        a=src("a"),
        off=src("off", enabled=False),
        new=src("new"),  # newly configured: no runs yet
    )
    add_run(session_factory, "a", started=NOW - timedelta(hours=2))
    add_run(
        session_factory,
        "a",
        started=NOW - timedelta(hours=1),
        outcome=RunOutcome.PARTIAL,
        stop_reason="page_failed:transport",
        retries=1,
    )
    text = evaluation_report(session_factory, config, NOW, days=7.0)
    assert "a (on)" in text
    assert "50% (1/2)" in text  # completion rate with explicit denominator
    assert "off (off)" in text and "n/a (disabled)" in text
    assert "new (on)" in text and "n/a (0 runs)" in text  # not penalized
    assert "TOTAL runs=2 completed=1 partial=1 failed=0" in text
    assert "completion_rate=50% (1/2)" in text


def test_report_counts_unfinished_and_interrupted_runs_separately(
    session_factory: sessionmaker,
) -> None:
    config = make_config(a=src("a"))
    add_run(session_factory, "a", started=NOW - timedelta(hours=3))
    # Interrupted run (reconciled by the lock's next acquisition)…
    add_run(
        session_factory,
        "a",
        started=NOW - timedelta(hours=2),
        outcome=RunOutcome.FAILED,
        stop_reason="interrupted",
    )
    # …and a still-running run not yet reconciled.
    add_run(
        session_factory,
        "a",
        started=NOW - timedelta(hours=1),
        outcome=None,
        status=RunStatus.RUNNING,
        stop_reason=None,
    )
    text = evaluation_report(session_factory, config, NOW, days=7.0)
    header = next(line for line in text.splitlines() if line.startswith("source"))
    assert "unfin" in header
    row = next(line for line in text.splitlines() if line.startswith("a (on)"))
    assert "     2" in row  # unfin column = 2 (interrupted + running)
    assert "TOTAL runs=3 completed=1 partial=0 failed=1 unfinished=2" in text


def test_report_keeps_verification_counters_separate_and_reports_config(
    session_factory: sessionmaker,
) -> None:
    config = make_config(a=src("a", cadence=3600.0, status_route=True))
    with session_factory() as session:
        session.add(
            ProviderRequest(
                source_key="a",
                host="a.test",
                group_key="shared",
                requested_at=NOW - timedelta(minutes=5),
            )
        )
        session.commit()
    add_run(
        session_factory,
        "a",
        started=NOW - timedelta(hours=2),
        scope="extra",
        retries=1,
        status_batches=2,
        status_ids=150,
        status_failures=1,
    )
    add_run(session_factory, "a", started=NOW - timedelta(minutes=30), scope="default")
    text = evaluation_report(session_factory, config, NOW, days=7.0)
    detail = next(line for line in text.splitlines() if "occ=" in line)
    # Listing-verification counters are reported separately from run outcomes.
    assert "status_batches=2 status_ids=150 status_failures=1" in detail
    # Observed scheduling gap is reported as a measurement only.
    assert "longest_gap=1.5h" in detail
    # Current source configuration is reported.
    assert "cadence=3600s" in detail
    assert "config: enabled=True min_interval=1.0s window=25/60s status_route=on" in detail
    assert "scopes_run=default,extra" in detail
    # Recorded request counts, including the shared group line.
    header = next(line for line in text.splitlines() if line.startswith("source"))
    assert "reqs" in header
    assert "request_group shared: hosts=a.test requests_in_window=1 cap=10/60s" in text
