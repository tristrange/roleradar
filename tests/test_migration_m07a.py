"""M07A migration + backup/restore tests (ADR 0008, migration 0008).

- A clean database upgrades to the M07A boundary (0008_vacancy_decisions)
  twice (idempotent); the decision table starts EMPTY with the state CHECK
  constraint and the nullable-occurrence index. The boundary is targeted
  explicitly so later migrations (e.g. 0009) do not change what this test
  proves about the M07A table shape.
- An upgrade from 0007_live_embargoes to 0008_vacancy_decisions keeps the
  existing catalog intact and starts with an empty decision table; the exact
  0008 -> 0007 downgrade drops only the decision table.
- Backup/restore: a consistent same-catalog backup (TEMPLATE copy of the
  disposable database, the same cluster) restored into an ISOLATED database
  preserves decision IDs, alias interpretation and Review counts.

Runs against its own disposable databases; the shared test database is
untouched.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime

import psycopg
import pytest
from alembic.config import Config as AlembicConfig
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from alembic import command
from roleradar.catalog.service import apply_page
from roleradar.domain import ObservationPage, SourceObservation, WorkMode
from roleradar.models import SourceOccurrence, Vacancy, VacancyDecision
from tests.conftest import registry_mc

NOW = datetime(2026, 12, 7, 12, 0, 0, tzinfo=UTC)
TEST_URL = os.environ.get(
    "ROLERADAR_TEST_DATABASE_URL",
    "postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_test",
)
MIG_DB = "roleradar_m07a_migration"
MIG_URL = TEST_URL.rsplit("/", 1)[0] + f"/{MIG_DB}"
BAK_DB = "roleradar_m07a_backup"
BAK_URL = TEST_URL.rsplit("/", 1)[0] + f"/{BAK_DB}"
ADMIN_URL = (
    TEST_URL.replace("postgresql+psycopg://", "postgresql://").rsplit("/", 1)[0] + "/postgres"
)

pytestmark = pytest.mark.skipif(
    os.environ.get("ROLERADAR_SKIP_MIGRATION_TEST") == "1",
    reason="migration test disabled",
)

MC = registry_mc()

# The M07A boundary this suite proves. Targeted explicitly (not "head") so
# later additive migrations do not change what these tests assert.
M07A_REV = "0008_vacancy_decisions"
M07A_BASE = "0007_live_embargoes"


def _alembic(url: str) -> AlembicConfig:
    cfg = AlembicConfig("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def _drop_create(name: str) -> None:
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {name}")


def _engine(url: str) -> Engine:
    return create_engine(url, pool_pre_ping=True)


def _obs(external_id: str, title: str, **kwargs) -> SourceObservation:
    return SourceObservation(external_id=external_id, title=title, **kwargs)


def _seed_catalog(sf: sessionmaker) -> dict[str, int]:
    with sf() as session:
        apply_page(
            session,
            "freehire",
            ObservationPage(
                observations=[
                    _obs(
                        "fh-1",
                        "Backend Engineer",
                        location_text="Copenhagen",
                        work_mode=WorkMode.HYBRID,
                        listing_url="https://acme-careers.example.com/jobs/1",
                    ),
                    _obs(
                        "fh-2",
                        "Data Engineer",
                        location_text="Copenhagen",
                        work_mode=WorkMode.ONSITE,
                        listing_url="https://acme-careers.example.com/jobs/2",
                    ),
                ]
            ),
            NOW,
            matching=MC,
        )
        session.commit()
        return {
            o.external_id: o.vacancy_id for o in session.execute(select(SourceOccurrence)).scalars()
        }


def test_clean_upgrade_to_head_twice_and_table_shape() -> None:
    _drop_create(MIG_DB)
    try:
        # Target the M07A boundary explicitly: this test proves the decision
        # table's shape at its introducing revision, independent of later heads.
        command.upgrade(_alembic(MIG_URL), M07A_REV)
        command.upgrade(_alembic(MIG_URL), M07A_REV)  # idempotent at the boundary
        engine = _engine(MIG_URL)
        with engine.connect() as conn:
            heads = conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
            assert heads == [(M07A_REV,)]
            # state CHECK constraint present
            checks = conn.execute(
                text(
                    "SELECT conname FROM pg_constraint "
                    "WHERE conrelid = 'vacancy_decisions'::regclass AND contype = 'c'"
                )
            ).fetchall()
            assert ("ck_vacancy_decision_state",) in checks
            # indexes: nullable occurrence FK index + vacancy handle index
            idx = conn.execute(
                text(
                    "SELECT indexname FROM pg_indexes "
                    "WHERE tablename = 'vacancy_decisions' ORDER BY 1"
                )
            ).fetchall()
            names = {r[0] for r in idx}
            assert "ix_vacancy_decision_occurrence" in names
            assert "ix_vacancy_decision_vacancy" in names
            # FK with ON DELETE SET NULL
            fk = conn.execute(
                text(
                    "SELECT confdeltype FROM pg_constraint "
                    "WHERE conrelid = 'vacancy_decisions'::regclass AND contype = 'f'"
                )
            ).fetchall()
            assert fk == [("n",)]  # SET NULL
            # starts empty
            assert conn.execute(text("SELECT count(*) FROM vacancy_decisions")).scalar_one() == 0
        # the state constraint rejects anything but saved/dismissed
        from sqlalchemy.exc import IntegrityError

        with engine.begin() as conn, pytest.raises(IntegrityError) as excinfo:
            conn.execute(
                text(
                    "INSERT INTO vacancy_decisions (state, decided_at, vacancy_id) "
                    "VALUES ('bogus', now(), 1)"
                )
            )
        assert "ck_vacancy_decision_state" in str(excinfo.value)
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {MIG_DB} WITH (FORCE)")


def test_upgrade_from_0007_preserves_catalog_and_starts_empty() -> None:
    _drop_create(MIG_DB)
    try:
        command.upgrade(_alembic(MIG_URL), M07A_BASE)
        engine = _engine(MIG_URL)
        sf = sessionmaker(bind=engine, expire_on_commit=False)
        ids = _seed_catalog(sf)
        with sf() as session:
            assert session.execute(select(Vacancy.id)).scalars().all()
        # upgrade 0007 -> 0008 (the M07A boundary): catalog intact, decision table empty
        command.upgrade(_alembic(MIG_URL), M07A_REV)
        engine2 = _engine(MIG_URL)
        with engine2.connect() as conn:
            heads = conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
            assert heads == [(M07A_REV,)]
            assert conn.execute(text("SELECT count(*) FROM vacancy_decisions")).scalar_one() == 0
        with sessionmaker(bind=engine2)() as session:
            occs = session.execute(select(SourceOccurrence)).scalars().all()
            assert {o.external_id: o.vacancy_id for o in occs} == ids
        # downgrade across the exact 0008 -> 0007 boundary drops only the
        # decision table; re-upgrade to 0008 works. (A relative "-1" from a
        # later head would remove different tables, so the boundary is named.)
        command.downgrade(_alembic(MIG_URL), M07A_BASE)
        with engine2.connect() as conn:
            assert (
                conn.execute(text("SELECT to_regclass('vacancy_decisions')")).scalar_one() is None
            )
        command.upgrade(_alembic(MIG_URL), M07A_REV)
        with engine2.connect() as conn:
            assert conn.execute(text("SELECT version_num FROM alembic_version")).fetchall() == [
                (M07A_REV,)
            ]
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {MIG_DB} WITH (FORCE)")


def test_consistent_backup_restored_into_isolated_db_preserves_decisions() -> None:
    """A consistent same-catalog backup (TEMPLATE copy within the same
    cluster, taken with no active writers) restored into an ISOLATED database
    preserves decision IDs, alias interpretation and Review counts."""
    _drop_create(MIG_DB)
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {BAK_DB} WITH (FORCE)")
    try:
        command.upgrade(_alembic(MIG_URL), "head")
        engine = _engine(MIG_URL)
        sf = sessionmaker(bind=engine, expire_on_commit=False)
        ids = _seed_catalog(sf)
        # two decisions: one saved on fh-1, one dismissed on fh-2
        with sf() as session:
            occs = {o.external_id: o for o in session.execute(select(SourceOccurrence)).scalars()}
            d1 = VacancyDecision(
                state="saved", decided_at=NOW, vacancy_id=ids["fh-1"], occurrence_id=occs["fh-1"].id
            )
            d2 = VacancyDecision(
                state="dismissed",
                decided_at=NOW,
                vacancy_id=ids["fh-2"],
                occurrence_id=occs["fh-2"].id,
            )
            session.add_all([d1, d2])
            session.commit()
            decision_ids = (d1.id, d2.id)
        engine.dispose()
        # Consistent backup: terminate writers on the source, then TEMPLATE copy.
        with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
            conn.execute(
                f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                f"WHERE datname = '{MIG_DB}' AND pid <> pg_backend_pid()"
            )
            conn.execute(f"CREATE DATABASE {BAK_DB} TEMPLATE {MIG_DB}")
        # Restore target serves the same decisions: same IDs, same counts,
        # same dismissal effect on discovery.
        bak_engine = _engine(BAK_URL)
        bak_sf = sessionmaker(bind=bak_engine, expire_on_commit=False)
        with bak_sf() as session:
            rows = list(
                session.execute(select(VacancyDecision).order_by(VacancyDecision.id)).scalars()
            )
            assert [r.id for r in rows] == list(decision_ids)
            assert [r.state for r in rows] == ["saved", "dismissed"]
        from tests.m07a_helpers import make_client, make_sources

        client = make_client(bak_engine, bak_sf, sources=make_sources(), now=NOW)
        review = client.get("/review").json()
        assert review["counts"] == {"saved": 1, "dismissed": 1, "conflicts": 0}
        jobs = client.get("/jobs", params={"limit": 10}).json()
        assert jobs["total"] == 1  # the dismissed vacancy is excluded
        assert jobs["items"][0]["id"] == ids["fh-1"]
        assert jobs["items"][0]["personal_state"] == "saved"
        bak_engine.dispose()
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {MIG_DB} WITH (FORCE)")
            conn.execute(f"DROP DATABASE IF EXISTS {BAK_DB} WITH (FORCE)")
