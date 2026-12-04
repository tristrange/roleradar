"""M03A writer-lock tests: the advisory lock is owned by a dedicated connection,
independent connections contend, failures release it, reconcile/dry-run run
under it consistently, and readers only see committed state."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select
from sqlalchemy.engine import Engine

from roleradar.catalog.planner import reconcile
from roleradar.catalog.service import apply_page
from roleradar.domain import ObservationPage, SourceObservation, WorkMode
from roleradar.ingestion.lock import IngestionLock, LockBusyError
from roleradar.models import (
    IngestionRun,
    MatchEdge,
    RunOutcome,
    RunStatus,
    SourceOccurrence,
    Vacancy,
)
from tests.conftest import GREENHOUSE_ACME_BOARD, registry_boards, registry_mc

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 3, 16, 0, 0, tzinfo=UTC)
HOSTS = frozenset({"freehire.me", "jobicy.com"})
MC = registry_mc(hosts=HOSTS, boards=registry_boards(GREENHOUSE_ACME_BOARD))
UUID1 = "11111111-1111-4111-8111-111111111111"


def obs(external_id: str, title: str, **kwargs) -> SourceObservation:
    return SourceObservation(external_id=external_id, title=title, **kwargs)


def apply(session_factory, source_key, observations, when=NOW, mc=MC):
    with session_factory() as session:
        apply_page(
            session, source_key, ObservationPage(observations=list(observations)), when, matching=mc
        )
        session.commit()


def test_independent_connections_contend_on_the_lock(engine: Engine) -> None:
    first = IngestionLock(engine)
    first.acquire()
    try:
        second = IngestionLock(engine)
        with pytest.raises(LockBusyError):
            second.acquire()
    finally:
        first.release()
    # After release, acquisition succeeds again.
    third = IngestionLock(engine)
    third.acquire()
    third.release()


def test_exception_inside_lock_releases_it(engine: Engine) -> None:
    with pytest.raises(RuntimeError), IngestionLock(engine):
        raise RuntimeError("boom")
    # The lock must be acquirable again: the owned connection was closed, never
    # returned to the pool while held.
    again = IngestionLock(engine)
    again.acquire()
    again.release()


def test_stale_running_runs_are_reconciled_on_next_acquisition(
    engine: Engine, session_factory
) -> None:
    with session_factory() as session:
        session.add(
            IngestionRun(
                source_key="jobicy",
                scope={"scope": "default"},
                status=RunStatus.RUNNING,
                started_at=NOW,
                max_pages=1,
                page_size=5,
            )
        )
        session.commit()
    with IngestionLock(engine):
        pass  # acquisition reconciles stale running runs
    with session_factory() as session:
        run = session.execute(select(IngestionRun)).scalar_one()
        assert run.status == RunStatus.FINISHED
        assert run.outcome == RunOutcome.FAILED
        assert run.stop_reason == "interrupted"


def test_reconcile_under_lock_commits_atomically_and_dry_run_is_consistent(
    engine: Engine, session_factory
) -> None:
    """The same planner + lock path serves apply and dry-run: a dry-run
    (rollback) must leave the catalog byte-identical, and an applied pass must
    be fully visible to a fresh reader session."""
    apply(
        session_factory,
        "ashby-teton",
        [obs(UUID1, "R", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}")],
    )
    apply(
        session_factory,
        "freehire",
        [obs("fh-1", "R (fh)", upstream_source="ashby", upstream_external_id=f"teton:{UUID1}")],
    )
    # Two merged groups so far: {ashby, fh-1}.
    apply(
        session_factory,
        "jobicy",
        [
            obs(
                "j-1",
                "R2",
                listing_url="https://boards.greenhouse.io/acme/jobs/700",
                work_mode=WorkMode.REMOTE,
            )
        ],
    )
    apply(
        session_factory,
        "freehire",
        [obs("fh-2", "R2", listing_url="https://boards.greenhouse.io/acme/jobs/700")],
    )
    # {ashby, fh-1} and {j-1, fh-2}: two vacancies.
    with session_factory() as session:
        assert session.execute(select(func.count(Vacancy.id))).scalar_one() == 2
    # Idempotent reconcile under the lock with rollback (dry-run): no change.
    with IngestionLock(engine):
        session = session_factory()
        try:
            stats = reconcile(session, MC, LATER)
            assert stats.merges == 0  # already merged at ingest time
            session.rollback()
        finally:
            session.close()
    with session_factory() as session:
        assert session.execute(select(func.count(Vacancy.id))).scalar_one() == 2

    # Force a divergence (stale manual move), then dry-run the repair under the
    # lock: the database must stay byte-identical.
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "fh-2")
        ).scalar_one()
        other = session.execute(select(Vacancy).order_by(Vacancy.id)).scalars().first()
        occ.vacancy_id = other.id
        session.commit()
    with session_factory() as session:
        count_before = session.execute(select(func.count(Vacancy.id))).scalar_one()
        edges_before = session.execute(select(func.count(MatchEdge.id))).scalar_one()
    with IngestionLock(engine):
        session = session_factory()
        try:
            stats = reconcile(session, MC, LATER)  # dry-run: rollback after
            assert stats.splits == 1 and stats.merges == 0
            session.rollback()
        finally:
            session.close()
    with session_factory() as session:
        assert session.execute(select(func.count(Vacancy.id))).scalar_one() == count_before
        assert session.execute(select(func.count(MatchEdge.id))).scalar_one() == edges_before
    # Applied under the lock: a fresh reader session sees the committed repair.
    with IngestionLock(engine):
        session = session_factory()
        try:
            stats = reconcile(session, MC, LATER)
            session.commit()
        finally:
            session.close()
    with session_factory() as session:
        assert stats.splits == 1
        assert session.execute(select(func.count(Vacancy.id))).scalar_one() == 2
        fh2 = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "fh-2")
        ).scalar_one()
        j1 = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "j-1")
        ).scalar_one()
        assert fh2.vacancy_id == j1.vacancy_id  # re-merged with its evidence group
