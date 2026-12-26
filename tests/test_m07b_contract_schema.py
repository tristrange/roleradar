"""M07B schema + migration tests (task 01, ADR 0010, migration 0009).

- A clean database upgrades to head (0009_applications) twice (idempotent);
  the four new tables start EMPTY with their CHECK constraints and indexes.
- An upgrade from a POPULATED 0008_vacancy_decisions schema keeps the existing
  catalog and decision rows intact and starts with empty application tables.
- FK erasure: deleting a captured source_occurrence clears
  applications.anchor_occurrence_id (ON DELETE SET NULL) in the same
  transaction WITHOUT deleting the application, its draft or its history — no
  cascading loss of personal records.
- Cold start: a fresh database reaches head and serves the new tables.
- Downgrade refuses while any new table is populated (no destructive
  downgrade), and succeeds once they are empty.
- Restore: a consistent same-cluster backup restored into an ISOLATED database
  preserves application IDs, revisions, drafts and history.

Runs against its own disposable databases; the shared test database is
untouched. Synthetic data only.

Each run uses PER-RUN unique database names (a UUID suffix) and cleans up only
the databases it created — fixed sibling names are never dropped, so parallel
or repeated runs cannot destroy each other's databases. The restore owner is
derived from the connection user, never hardcoded.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, date, datetime

import psycopg
import pytest
from alembic.config import Config as AlembicConfig
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import sessionmaker

from alembic import command
from roleradar.catalog.service import apply_page
from roleradar.domain import ObservationPage, SourceObservation
from roleradar.models import (
    Application,
    ApplicationDraft,
    ApplicationStatusEvent,
    CareerProfile,
    SourceOccurrence,
)
from tests.conftest import registry_mc

NOW = datetime(2026, 12, 23, 12, 0, 0, tzinfo=UTC)
TEST_URL = os.environ.get(
    "ROLERADAR_TEST_DATABASE_URL",
    "postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_test",
)

# Per-run unique suffix so concurrent/repeated runs never collide or drop a
# sibling run's databases.
_RUN = uuid.uuid4().hex[:12]
_BASE = TEST_URL.rsplit("/", 1)[0]
ADMIN_URL = (
    TEST_URL.replace("postgresql+psycopg://", "postgresql://").rsplit("/", 1)[0] + "/postgres"
)

# Databases created by THIS run, tracked for cleanup of only our own resources.
_CREATED: list[str] = []


def _db_name(kind: str) -> str:
    return f"roleradar_m07b01_{kind}_{_RUN}"


def _url_for(name: str) -> str:
    return f"{_BASE}/{name}"


def _db_user() -> str:
    """The connecting role, derived from the URL — never hardcoded."""
    return make_url(TEST_URL).username or "roleradar"


def _drop_create(name: str) -> None:
    """Create a fresh database owned by this run; track it for cleanup."""
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {name}")
    if name not in _CREATED:
        _CREATED.append(name)


def _cleanup() -> None:
    """Drop only the databases this run created."""
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        for name in _CREATED:
            conn.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
    _CREATED.clear()


@pytest.fixture(autouse=True)
def _run_cleanup():
    yield
    _cleanup()


pytestmark = pytest.mark.skipif(
    os.environ.get("ROLERADAR_SKIP_MIGRATION_TEST") == "1",
    reason="migration test disabled",
)

_NEW_TABLES = (
    "career_profile",
    "applications",
    "application_drafts",
    "application_status_events",
)


def _alembic(url: str) -> AlembicConfig:
    cfg = AlembicConfig("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def _engine(url: str) -> Engine:
    return create_engine(url, pool_pre_ping=True)


MC = registry_mc()


def _seed_catalog(sf: sessionmaker) -> tuple[int, int]:
    """Seed one vacancy with one occurrence; return (occurrence_id, vacancy_handle)."""
    with sf() as session:
        apply_page(
            session,
            "freehire",
            ObservationPage(
                observations=[
                    SourceObservation(
                        external_id="synth-1",
                        title="Synthetic Role",
                        employer_label="Example ApS",
                        listing_url="https://freehire.example/jobs/synth-1",
                    )
                ]
            ),
            NOW,
            matching=MC,
        )
        session.commit()
        occ = session.query(SourceOccurrence).filter_by(external_id="synth-1").one()
        return int(occ.id), int(occ.vacancy_id)


def _seed_application(sf: sessionmaker, occurrence_id: int, handle: int) -> int:
    """Seed one application + draft + history; return the application ID."""
    with sf() as session:
        app = Application(
            revision=1,
            status="preparing",
            status_updated_at=NOW,
            target_handle=handle,
            anchor_occurrence_id=occurrence_id,
            identity_captured_at=NOW,
            notes="synthetic note",
            reminder_date=date(2027, 1, 15),
            created_at=NOW,
            updated_at=NOW,
        )
        session.add(app)
        session.flush()
        session.add(
            ApplicationDraft(
                application_id=app.id,
                revision=1,
                profile_revision=1,
                evidence_snapshot={
                    "profile_revision": 1,
                    "captured_at": NOW.isoformat(),
                    "display_name": "Ada Example",
                    "contact_email": None,
                    "contact_phone": None,
                    "summary": None,
                    "facts": [
                        {
                            "fact_id": "exp-01",
                            "kind": "experience",
                            "role": "Backend Engineer",
                            "organization": "Example ApS",
                            "institution": None,
                            "credential": None,
                            "start_date": "2019-08-01",
                            "end_date": "2023-12-31",
                            "skills": ["Python"],
                            "cv_line": "Built Python services.",
                            "evidence": None,
                            "note": None,
                            "skill": None,
                        }
                    ],
                },
                overrides={},
                selected_order=["exp-01"],
                cv_text="Synthetic CV text",
                letter_text=None,
                letter_template=None,
                progress="cv",
                updated_at=NOW,
            )
        )
        session.add(
            ApplicationStatusEvent(
                application_id=app.id,
                from_status=None,
                to_status="preparing",
                recorded_at=NOW,
            )
        )
        session.commit()
        return int(app.id)


# --- Cold start + idempotent head ---------------------------------------------


def test_cold_start_reaches_head_twice() -> None:
    cold_db = _db_name("cold")
    _drop_create(cold_db)
    cold_url = _url_for(cold_db)
    cfg = _alembic(cold_url)
    command.upgrade(cfg, "head")
    command.upgrade(cfg, "head")  # repeat head is a no-op
    eng = _engine(cold_url)
    try:
        with eng.connect() as conn:
            tables = {
                r[0]
                for r in conn.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                )
            }
            assert set(_NEW_TABLES) <= tables
            for t in _NEW_TABLES:
                count = conn.execute(text(f"SELECT count(*) FROM {t}")).scalar_one()
                assert count == 0, f"{t} starts empty on a cold start"
    finally:
        eng.dispose()


# --- Upgrade from a populated prior schema --------------------------------------


def test_upgrade_from_populated_0008_keeps_catalog() -> None:
    mig_db = _db_name("mig")
    _drop_create(mig_db)
    mig_url = _url_for(mig_db)
    eng = _engine(mig_url)
    try:
        # Upgrade only to 0008, seed catalog + a decision, then upgrade to head.
        command.upgrade(_alembic(mig_url), "0008_vacancy_decisions")
        sf = sessionmaker(bind=eng, expire_on_commit=False)
        occurrence_id, handle = _seed_catalog(sf)
        with sf() as session:
            from roleradar.models import VacancyDecision

            session.add(
                VacancyDecision(
                    state="saved", decided_at=NOW, vacancy_id=handle, occurrence_id=occurrence_id
                )
            )
            session.commit()

        command.upgrade(_alembic(mig_url), "head")
        command.upgrade(_alembic(mig_url), "head")  # idempotent at head

        with eng.connect() as conn:
            # Existing catalog and decision rows are intact.
            occ_count = conn.execute(text("SELECT count(*) FROM source_occurrences")).scalar_one()
            dec_count = conn.execute(text("SELECT count(*) FROM vacancy_decisions")).scalar_one()
            assert occ_count == 1
            assert dec_count == 1
            # New tables exist and start empty.
            for t in _NEW_TABLES:
                assert conn.execute(text(f"SELECT count(*) FROM {t}")).scalar_one() == 0
    finally:
        eng.dispose()


# --- FK erasure: SET NULL without cascading loss --------------------------------


def test_fk_erasure_clears_anchor_without_deleting_record() -> None:
    mig_db = _db_name("mig")
    _drop_create(mig_db)
    mig_url = _url_for(mig_db)
    eng = _engine(mig_url)
    try:
        command.upgrade(_alembic(mig_url), "head")
        sf = sessionmaker(bind=eng, expire_on_commit=False)
        occurrence_id, handle = _seed_catalog(sf)
        app_id = _seed_application(sf, occurrence_id, handle=handle)

        # Erase the captured occurrence (retention purge / required erasure).
        with sf() as session:
            occ = session.get(SourceOccurrence, occurrence_id)
            assert occ is not None
            session.delete(occ)
            session.commit()

        with sf() as session:
            app = session.get(Application, app_id)
            assert app is not None, "the application record survives erasure"
            assert app.anchor_occurrence_id is None, "the anchor pointer is cleared (SET NULL)"
            assert app.notes == "synthetic note", "owner-authored notes survive"
            assert app.reminder_date == date(2027, 1, 15)
            draft = session.get(ApplicationDraft, app_id)
            assert draft is not None, "the draft snapshot survives"
            assert draft.cv_text == "Synthetic CV text"
            events = session.query(ApplicationStatusEvent).filter_by(application_id=app_id).all()
            assert len(events) == 1, "status history survives"
    finally:
        eng.dispose()


# --- Downgrade protection ---------------------------------------------------------


def test_downgrade_refuses_when_populated() -> None:
    mig_db = _db_name("mig")
    _drop_create(mig_db)
    mig_url = _url_for(mig_db)
    eng = _engine(mig_url)
    try:
        command.upgrade(_alembic(mig_url), "head")
        sf = sessionmaker(bind=eng, expire_on_commit=False)
        occurrence_id, handle = _seed_catalog(sf)
        _seed_application(sf, occurrence_id, handle=handle)

        with pytest.raises(RuntimeError, match="refusing to downgrade"):
            command.downgrade(_alembic(mig_url), "0008_vacancy_decisions")

        # Once the owner's records are explicitly removed, downgrade succeeds.
        with sf() as session:
            for app in session.query(Application).all():
                session.delete(app)
            session.commit()
        command.downgrade(_alembic(mig_url), "0008_vacancy_decisions")
        with eng.connect() as conn:
            tables = {
                r[0]
                for r in conn.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                )
            }
            assert not (set(_NEW_TABLES) & tables), "new tables are dropped on downgrade"
            # The pre-existing catalog is untouched.
            assert conn.execute(text("SELECT count(*) FROM source_occurrences")).scalar_one() == 1
    finally:
        eng.dispose()


# --- Restore into an isolated database -------------------------------------------


def test_restore_preserves_application_records() -> None:
    mig_db = _db_name("mig")
    bak_db = _db_name("bak")
    _drop_create(mig_db)
    mig_url = _url_for(mig_db)
    eng = _engine(mig_url)
    try:
        command.upgrade(_alembic(mig_url), "head")
        sf = sessionmaker(bind=eng, expire_on_commit=False)
        occurrence_id, handle = _seed_catalog(sf)
        app_id = _seed_application(sf, occurrence_id, handle=handle)
        with sf() as session:
            session.add(
                CareerProfile(
                    id=1,
                    revision=2,
                    display_name="Ada Example",
                    contact_email=None,
                    contact_phone=None,
                    summary=None,
                    education=[],
                    experience=[],
                    skills=[{"fact_id": "skill-01", "name": "Python"}],
                    created_at=NOW,
                    updated_at=NOW,
                    cleared_at=None,
                )
            )
            session.commit()

        # Consistent same-cluster backup restored into an ISOLATED database.
        # Dispose the source engine first so no connection blocks the TEMPLATE copy.
        eng.dispose()
        with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {bak_db} WITH (FORCE)")
            conn.execute(f"CREATE DATABASE {bak_db} WITH TEMPLATE {mig_db} OWNER {_db_user()}")
        if bak_db not in _CREATED:
            _CREATED.append(bak_db)
        bak = _engine(_url_for(bak_db))
        try:
            with bak.connect() as conn:
                row = conn.execute(
                    text("SELECT id, revision, status, anchor_occurrence_id FROM applications")
                ).one()
                assert row[0] == app_id
                assert row[1] == 1
                assert row[2] == "preparing"
                assert row[3] == occurrence_id
                draft = conn.execute(
                    text("SELECT cv_text FROM application_drafts WHERE application_id = :id"),
                    {"id": app_id},
                ).one()
                assert draft[0] == "Synthetic CV text"
                profile = conn.execute(
                    text("SELECT revision, display_name FROM career_profile WHERE id = 1")
                ).one()
                assert profile[0] == 2
                assert profile[1] == "Ada Example"
        finally:
            bak.dispose()
    finally:
        eng.dispose()
