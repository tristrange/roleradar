"""M07B task-05 migration tests for the draft-table staleness pair
(selection_revision / letter_selection_revision added in place to the
pre-release, never-deployed `0009_applications` migration).

- Upgrade from a POPULATED 0008 schema reaches head twice (idempotent) with
  the catalog intact and the new draft columns present with their defaults.
- A raw-SQL initial draft (no explicit staleness columns) gets the valid
  defaults: selection_revision = 1, letter_selection_revision = NULL.
- The status CHECK constraints are unaffected by the draft-table-only edit.
- An isolated same-cluster restore preserves the durable staleness pair, so
  letter staleness survives backup/restore deterministically.

Runs against its own disposable databases on the cluster pointed to by
ROLERADAR_TEST_DATABASE_URL, with PER-RUN unique names; it cleans up only the
databases it created. Synthetic data only.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime

import psycopg
import pytest
from alembic.config import Config as AlembicConfig
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import sessionmaker

from alembic import command
from roleradar.applications.repository import derive_letter_stale
from roleradar.models import Application, ApplicationDraft, SourceOccurrence, Vacancy, VacancyState

NOW = datetime(2026, 12, 23, 12, 0, 0, tzinfo=UTC)
TEST_URL = os.environ.get(
    "ROLERADAR_TEST_DATABASE_URL",
    "postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_test",
)

_RUN = uuid.uuid4().hex[:12]
_BASE = TEST_URL.rsplit("/", 1)[0]
ADMIN_URL = (
    TEST_URL.replace("postgresql+psycopg://", "postgresql://").rsplit("/", 1)[0] + "/postgres"
)

_CREATED: list[str] = []


def _db_name(kind: str) -> str:
    return f"roleradar_m07b05_{kind}_{_RUN}"


def _url_for(name: str) -> str:
    return f"{_BASE}/{name}"


def _db_user() -> str:
    return make_url(TEST_URL).username or "roleradar"


def _drop_create(name: str) -> None:
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {name}")
    if name not in _CREATED:
        _CREATED.append(name)


def _cleanup() -> None:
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


def _alembic(url: str) -> AlembicConfig:
    cfg = AlembicConfig("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def _engine(url: str) -> Engine:
    return create_engine(url, pool_pre_ping=True)


def _seed_catalog(sf: sessionmaker) -> tuple[int, int]:
    """Seed one vacancy with one occurrence; return (occurrence_id, handle)."""
    with sf() as session:
        vacancy = Vacancy(
            title="Synthetic Role",
            employer_label="Example ApS",
            state=VacancyState.ACTIVE,
            created_at=NOW,
            updated_at=NOW,
        )
        session.add(vacancy)
        session.flush()
        occurrence = SourceOccurrence(
            source_key="freehire",
            external_id="synth-1",
            vacancy_id=vacancy.id,
            title="Synthetic Role",
            first_observed_at=NOW,
            last_observed_at=NOW,
        )
        session.add(occurrence)
        session.flush()
        session.commit()
        return int(occurrence.id), int(vacancy.id)


def test_upgrade_from_populated_0008_adds_staleness_pair() -> None:
    db = _db_name("mig")
    _drop_create(db)
    url = _url_for(db)
    eng = _engine(url)
    try:
        # Upgrade only to 0008, seed a populated catalog, then upgrade to head.
        command.upgrade(_alembic(url), "0008_vacancy_decisions")
        sf = sessionmaker(bind=eng, expire_on_commit=False)
        _seed_catalog(sf)

        command.upgrade(_alembic(url), "head")
        command.upgrade(_alembic(url), "head")  # repeat head is a no-op

        with eng.connect() as conn:
            # The populated catalog survives the upgrade.
            assert conn.execute(text("SELECT count(*) FROM source_occurrences")).scalar_one() == 1
            # The draft table carries the durable staleness pair.
            columns = {
                row[0]: (row[1], row[2], row[3])
                for row in conn.execute(
                    text(
                        "SELECT column_name, is_nullable, column_default, data_type "
                        "FROM information_schema.columns "
                        "WHERE table_name = 'application_drafts'"
                    )
                )
            }
            assert "selection_revision" in columns
            assert "letter_selection_revision" in columns
            nullable, default, _dtype = columns["selection_revision"]
            assert nullable == "NO"
            assert default is not None and "1" in default
            nullable, default, _dtype = columns["letter_selection_revision"]
            assert nullable == "YES"
            assert default is None
            # The status CHECK constraints are unaffected by the draft-only edit.
            checks = {
                row[0]
                for row in conn.execute(
                    text("SELECT conname FROM pg_constraint WHERE contype = 'c'")
                )
            }
            assert "ck_application_status" in checks
            assert "ck_application_draft_progress" in checks
    finally:
        eng.dispose()


def test_initial_draft_gets_valid_defaults() -> None:
    db = _db_name("defaults")
    _drop_create(db)
    url = _url_for(db)
    eng = _engine(url)
    try:
        command.upgrade(_alembic(url), "head")
        with eng.begin() as conn:
            app_id = conn.execute(
                text(
                    "INSERT INTO applications (status, status_updated_at, target_handle, "
                    "identity_captured_at, created_at, updated_at) "
                    "VALUES ('preparing', :now, 1, :now, :now, :now) RETURNING id"
                ),
                {"now": NOW},
            ).scalar_one()
            # Raw-SQL initial draft without the staleness columns.
            conn.execute(
                text(
                    "INSERT INTO application_drafts (application_id, updated_at) "
                    "VALUES (:app_id, :now)"
                ),
                {"app_id": app_id, "now": NOW},
            )
            row = conn.execute(
                text(
                    "SELECT revision, selection_revision, letter_selection_revision "
                    "FROM application_drafts WHERE application_id = :app_id"
                ),
                {"app_id": app_id},
            ).one()
            assert row[0] == 1
            assert row[1] == 1  # selection_revision server default
            assert row[2] is None  # letter_selection_revision starts NULL

        # ORM insert without explicit staleness values gets the same defaults.
        sf = sessionmaker(bind=eng, expire_on_commit=False)
        with sf() as session:
            app = Application(
                revision=1,
                status="preparing",
                status_updated_at=NOW,
                target_handle=1,
                identity_captured_at=NOW,
                created_at=NOW,
                updated_at=NOW,
            )
            session.add(app)
            session.flush()
            session.add(
                ApplicationDraft(application_id=app.id, updated_at=NOW)  # type: ignore[call-arg]
            )
            session.commit()
            draft = session.get(ApplicationDraft, app.id)
            assert draft is not None
            assert draft.selection_revision == 1
            assert draft.letter_selection_revision is None
            assert derive_letter_stale(draft) is False  # no letter stored
    finally:
        eng.dispose()


def test_restore_preserves_staleness_pair() -> None:
    db = _db_name("mig")
    bak = _db_name("bak")
    _drop_create(db)
    url = _url_for(db)
    eng = _engine(url)
    try:
        command.upgrade(_alembic(url), "head")
        sf = sessionmaker(bind=eng, expire_on_commit=False)
        occurrence_id, handle = _seed_catalog(sf)
        with sf() as session:
            app = Application(
                revision=4,
                status="preparing",
                status_updated_at=NOW,
                target_handle=handle,
                anchor_occurrence_id=occurrence_id,
                identity_captured_at=NOW,
                notes="synthetic note",
                created_at=NOW,
                updated_at=NOW,
            )
            session.add(app)
            session.flush()
            session.add(
                ApplicationDraft(
                    application_id=app.id,
                    revision=4,
                    selection_revision=3,
                    letter_selection_revision=2,  # behind -> the letter is stale
                    profile_revision=2,
                    evidence_snapshot=None,
                    overrides={},
                    selected_order=["exp-1"],
                    cv_text=None,
                    letter_text="Dear Example ApS, ...",
                    letter_template=None,
                    progress=None,
                    updated_at=NOW,
                )
            )
            session.commit()
            app_id = int(app.id)

        # Consistent same-cluster backup restored into an ISOLATED database.
        eng.dispose()
        with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {bak} WITH (FORCE)")
            conn.execute(f"CREATE DATABASE {bak} WITH TEMPLATE {db} OWNER {_db_user()}")
        if bak not in _CREATED:
            _CREATED.append(bak)
        restored = _engine(_url_for(bak))
        try:
            sf2 = sessionmaker(bind=restored, expire_on_commit=False)
            with sf2() as session:
                draft = session.get(ApplicationDraft, app_id)
                assert draft is not None
                assert draft.selection_revision == 3
                assert draft.letter_selection_revision == 2
                assert draft.letter_text == "Dear Example ApS, ..."
                # Staleness derives deterministically from the restored pair.
                assert derive_letter_stale(draft) is True
                app = session.get(Application, app_id)
                assert app is not None
                assert app.status == "preparing"
                assert app.notes == "synthetic note"
        finally:
            restored.dispose()
    finally:
        eng.dispose()
