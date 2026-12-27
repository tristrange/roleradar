"""M04A migration test: a clean database and a populated M03 fixture both
upgrade to the current Alembic head twice; the two known live namespaces get
deterministic allowlist bindings; a populated board-shaped namespace without
a reviewed binding STOPS the upgrade with a diagnostic; existing occurrences,
handles, evidence, coverage, policies, ledger and restrictions survive; the
supported M03 match is preserved in both arrival orders after upgrade.

Runs against its own disposable database (created/dropped by the test); the
shared test database is untouched.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime

import psycopg
import pytest
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

from alembic import command
from roleradar.catalog.planner import plan_catalog
from roleradar.catalog.service import apply_page
from roleradar.domain import ObservationPage, SourceObservation, WorkMode
from roleradar.models import (
    IngestionRun,
    MatchEdge,
    ProviderRequest,
    RunOutcome,
    RunStatus,
    SourceOccurrence,
    Vacancy,
)
from tests.conftest import registry_mc

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
TEST_URL = os.environ.get(
    "ROLERADAR_TEST_DATABASE_URL",
    "postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_test",
)
MIG_DB = "roleradar_m04a_migration"
MIG_URL = TEST_URL.rsplit("/", 1)[0] + f"/{MIG_DB}"
ADMIN_URL = (
    TEST_URL.replace("postgresql+psycopg://", "postgresql://").rsplit("/", 1)[0] + "/postgres"
)

UUID1 = "11111111-1111-4111-8111-111111111111"

pytestmark = pytest.mark.skipif(
    os.environ.get("ROLERADAR_SKIP_MIGRATION_TEST") == "1",
    reason="migration test disabled",
)


def _alembic(url: str) -> AlembicConfig:
    cfg = AlembicConfig("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def _current_head() -> str:
    """The single current Alembic head, resolved from the script directory so
    this test keeps exercising LATEST as new migrations are added."""
    return ScriptDirectory.from_config(AlembicConfig("alembic.ini")).get_current_head()


def _fresh_db() -> None:
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {MIG_DB} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {MIG_DB}")


def _engine():
    return create_engine(MIG_URL, pool_pre_ping=True)


def _obs(external_id: str, title: str, **kwargs) -> SourceObservation:
    return SourceObservation(external_id=external_id, title=title, **kwargs)


def _seed_populated_m03_fixture(engine) -> None:
    """A representative populated M03 catalog at revision 0005, inserted with
    raw SQL (the M04A planner code expects the head schema, so the fixture is
    built directly, as the M03A migration test does)."""
    sf = sessionmaker(bind=engine, expire_on_commit=False)
    with sf() as session:
        run = IngestionRun(
            source_key="ashby-teton",
            scope={"scope": "default", "params": {"snapshot": "complete_board"}},
            status=RunStatus.FINISHED,
            outcome=RunOutcome.COMPLETED,
            stop_reason="exhausted",
            started_at=NOW,
            finished_at=NOW,
            elapsed_ms=285,
            max_pages=2,
            page_size=100,
            pages_committed=1,
            rows_seen=1,
            rows_rejected=0,
            rows_inserted=1,
            rows_updated=0,
            retry_count=0,
        )
        session.add(run)
        session.add(
            ProviderRequest(source_key="ashby-teton", host="api.ashbyhq.com", requested_at=NOW)
        )
        # one merged group: ashby-teton board occurrence + freehire mirror,
        # linked by the M02C/M03 upstream_board_id evidence
        v1 = Vacancy(title="ML Engineer", state="active", created_at=NOW, updated_at=NOW)
        session.add(v1)
        session.flush()
        board_occ = SourceOccurrence(
            source_key="ashby-teton",
            external_id=UUID1,
            vacancy_id=v1.id,
            title="ML Engineer",
            employer_label="Teton AI",
            work_mode=WorkMode.ONSITE,
            location_text="Copenhagen",
            authority_tier=0,
            listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}",
            first_observed_at=NOW,
            last_observed_at=NOW,
        )
        session.add(board_occ)
        session.flush()
        v1.anchor_occurrence_id = board_occ.id
        v1.first_discovered_at = NOW
        mirror = SourceOccurrence(
            source_key="freehire",
            external_id="fh-1",
            vacancy_id=v1.id,
            title="ML Engineer (Freehire)",
            authority_tier=1,
            upstream_source="ashby",
            upstream_external_id=f"teton:{UUID1}",
            listing_url="https://freehire.me/api/v1/go/fh-1",
            first_observed_at=NOW,
            last_observed_at=NOW,
        )
        session.add(mirror)
        session.flush()
        session.add(
            MatchEdge(
                vacancy_id=v1.id,
                a_source="ashby-teton",
                a_external_id=UUID1,
                b_source="freehire",
                b_external_id="fh-1",
                rule="upstream_board_id",
                rule_version="m03a.1",
                evidence={
                    "rule": "upstream_board_id",
                    "key_domain": "ats_board",
                    "key_scope": "ashby-teton",
                    "posting_id": UUID1,
                },
                created_at=NOW,
            )
        )
        session.commit()


def _snapshot_counts(engine) -> dict[str, int]:
    with engine.connect() as conn:
        tables = [
            "vacancies",
            "source_occurrences",
            "match_edges",
            "match_rejections",
            "vacancy_aliases",
            "ingestion_runs",
            "provider_requests",
            "board_coverage",
            "vacancy_closure_facts",
            "source_policies",
            "occurrence_removals",
        ]
        return {t: conn.execute(text(f"SELECT count(*) FROM {t}")).scalar_one() for t in tables}


def test_clean_upgrade_to_head_twice() -> None:
    _fresh_db()
    try:
        command.upgrade(_alembic(MIG_URL), "head")
        command.upgrade(_alembic(MIG_URL), "head")  # idempotent at head
        engine = _engine()
        with engine.connect() as conn:
            heads = conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
            assert heads == [(_current_head(),)]
            # allowlist bindings seeded even on an empty catalog
            rows = conn.execute(
                text(
                    "SELECT namespace, vendor, region, tenant, populated FROM board_bindings "
                    "ORDER BY namespace"
                )
            ).fetchall()
            assert rows == [
                ("ashby-pandektes", "ashby", "global", "pandektes", False),
                ("ashby-teton", "ashby", "global", "teton", False),
            ]
        engine.dispose()
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {MIG_DB} WITH (FORCE)")


def test_populated_m03_fixture_upgrades_twice_and_preserves_everything() -> None:
    _fresh_db()
    try:
        command.upgrade(_alembic(MIG_URL), "0005_availability_ledger")
        engine = _engine()
        _seed_populated_m03_fixture(engine)
        before = _snapshot_counts(engine)
        assert before["source_occurrences"] == 2 and before["match_edges"] == 1

        command.upgrade(_alembic(MIG_URL), "head")
        command.upgrade(_alembic(MIG_URL), "head")  # second run is a no-op

        after = _snapshot_counts(engine)
        assert after == before  # nothing existing was touched
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT namespace, tenant, populated, rule_version FROM board_bindings "
                    "ORDER BY namespace"
                )
            ).fetchall()
            # allowlist binding for the populated namespace, marked populated
            assert ("ashby-teton", "teton", True, "m04a.1") in rows
            assert ("ashby-pandektes", "pandektes", False, "m04a.1") in rows

        # the supported M03 match (Freehire claim -> ashby-teton) survives the
        # upgrade: stored evidence intact, and the new planner reproduces the
        # same partition through the persisted binding even with an empty
        # config view (dry-run comparison, no writes).
        sf = sessionmaker(bind=engine, expire_on_commit=False)
        mc = registry_mc(boards=(), decoders=("freehire:ashby",))
        with sf() as session:
            plan = plan_catalog(session, mc)
            assert len(plan.groups) == 1 and len(plan.groups[0].members) == 2
            edges = session.execute(select(MatchEdge)).scalars().all()
            assert len(edges) == 1 and edges[0].rule == "upstream_board_id"
            occs = session.execute(select(SourceOccurrence)).scalars().all()
            assert {o.vacancy_id for o in occs} == {occs[0].vacancy_id}
        # both arrival orders at head reproduce the same supported partition
        for order in (("ashby-teton", "freehire"), ("freehire", "ashby-teton")):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "TRUNCATE match_edges, vacancy_aliases, source_occurrences, "
                        "vacancies RESTART IDENTITY CASCADE"
                    )
                )
            rows = {
                "ashby-teton": ObservationPage(
                    observations=[
                        _obs(
                            UUID1,
                            "ML Engineer",
                            employer_label="Teton AI",
                            work_mode=WorkMode.ONSITE,
                            location_text="Copenhagen",
                            listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}",
                        )
                    ]
                ),
                "freehire": ObservationPage(
                    observations=[
                        _obs(
                            "fh-1",
                            "ML Engineer (Freehire)",
                            upstream_source="ashby",
                            upstream_external_id=f"teton:{UUID1}",
                            listing_url="https://freehire.me/api/v1/go/fh-1",
                        )
                    ]
                ),
            }
            for source_key in order:
                with sf() as session:
                    apply_page(
                        session,
                        source_key,
                        rows[source_key],
                        NOW,
                        source_tier=0 if source_key == "ashby-teton" else 1,
                        matching=mc,
                    )
                    session.commit()
            with sf() as session:
                plan = plan_catalog(session, mc)
                assert len(plan.groups) == 1 and len(plan.groups[0].members) == 2
                edges = session.execute(select(MatchEdge)).scalars().all()
                assert len(edges) == 1 and edges[0].rule == "upstream_board_id"
        engine.dispose()
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {MIG_DB} WITH (FORCE)")


def test_populated_board_shaped_namespace_without_reviewed_binding_stops_upgrade() -> None:
    _fresh_db()
    try:
        command.upgrade(_alembic(MIG_URL), "0005_availability_ledger")
        engine = _engine()
        sf = sessionmaker(bind=engine, expire_on_commit=False)
        with sf() as session:
            v = Vacancy(title="Rogue", state="active", created_at=NOW, updated_at=NOW)
            session.add(v)
            session.flush()
            session.add(
                SourceOccurrence(
                    source_key="ashby-rogue",
                    external_id="rogue-id-1",
                    vacancy_id=v.id,
                    title="Rogue",
                    work_mode=WorkMode.UNKNOWN,
                    authority_tier=0,
                    first_observed_at=NOW,
                    last_observed_at=NOW,
                )
            )
            session.commit()
        engine.dispose()
        with pytest.raises(Exception, match="ashby-rogue"):
            command.upgrade(_alembic(MIG_URL), "head")
        # the database is left at 0005 (transaction rolled back)
        engine = _engine()
        with engine.connect() as conn:
            ver = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            assert ver == "0005_availability_ledger"
            # and the diagnostic is actionable
            try:
                command.upgrade(_alembic(MIG_URL), "head")
            except Exception as exc:
                assert "[[boards]]" in str(exc) and "reviewed binding" in str(exc)
        engine.dispose()
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {MIG_DB} WITH (FORCE)")
