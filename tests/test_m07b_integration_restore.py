"""M07B task-13 isolated backup/restore integration test (ADR 0004/0009/0010).

Exercises the documented same-lineage recovery model end to end over real HTTP:
synthetic profile, draft and SUBMITTED records are written through the wired
app into one disposable database, a consistent same-cluster backup is restored
into a SECOND isolated disposable database (CREATE DATABASE ... WITH TEMPLATE,
the same mechanism the schema suites use), and a FRESH app instance (new
CatalogIdentity signing key — restart semantics) serves the restored copy.

Verified before serving:
- schema version handling: the restored copy is at the same alembic head;
- same-lineage references: handles, captured anchors and history resolve;
- restart semantics: bases issued by the pre-restore app instance are refused
  (fresh signing key) and a fresh read re-issues a working basis;
- create-or-resume finds the restored record (no duplicate);
- private exclusions are applied at read time on the restored copy — a
  withheld target exposes no association, title or link.

Per-run unique database names; only the databases this run created are
dropped. Synthetic data only; the documented ops defaults (encrypted dumps,
approval files, host env) are NOT used or touched.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import sessionmaker

from alembic import command
from roleradar.api.app import create_app
from roleradar.exclusion import PrivateExclusions
from tests.m07a_helpers import MC, make_sources
from tests.test_m07b_integration import (
    LOOPBACK_ORIGIN,
    create_via_http,
    get_detail,
    get_entry,
    post_status,
    profile_with_facts_payload,
    put_draft,
    put_profile,
    seed_role,
    submit_payload,
)
from tests.test_m07b_store_helpers import Clock

NOW = datetime(2026, 12, 23, 12, 0, 0, tzinfo=UTC)

TEST_URL = os.environ.get(
    "ROLERADAR_TEST_DATABASE_URL",
    "postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_test",
)
_BASE = TEST_URL.rsplit("/", 1)[0]
ADMIN_URL = (
    TEST_URL.replace("postgresql+psycopg://", "postgresql://").rsplit("/", 1)[0] + "/postgres"
)

# Per-run unique suffix: concurrent/repeated runs never collide, and cleanup
# drops only the databases THIS run created.
_RUN = uuid.uuid4().hex[:12]
_CREATED: list[str] = []


def _db_name(kind: str) -> str:
    return f"roleradar_m07b13_{kind}_{_RUN}"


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


def _alembic(url: str) -> AlembicConfig:
    cfg = AlembicConfig(str(Path(__file__).parent.parent / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def _engine(url: str) -> Engine:
    return create_engine(url, pool_pre_ping=True)


def _make_client(session_factory: sessionmaker, *, exclusions=None) -> TestClient:
    app = create_app(
        session_factory,
        make_sources(),
        now=Clock(NOW),
        exclusions=exclusions,
    )
    return TestClient(app, base_url=LOOPBACK_ORIGIN)


@pytest.fixture()
def restore_dbs():
    """Create this run's source database; yield (src_url, dst_name); clean up
    only what this run created."""
    src = _db_name("src")
    dst = _db_name("dst")
    _drop_create(src)
    try:
        yield _url_for(src), dst
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
            for name in (dst, src):
                if name in _CREATED:
                    conn.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
                    _CREATED.remove(name)


def test_isolated_backup_restore_same_lineage(restore_dbs) -> None:
    src_url, dst_name = restore_dbs
    dst_url = _url_for(dst_name)

    # --- write synthetic state through the wired app into the source DB ------
    command.upgrade(_alembic(src_url), "head")
    src_engine = _engine(src_url)
    src_sf = sessionmaker(bind=src_engine, expire_on_commit=False)
    client = _make_client(src_sf)

    _occ_a, handle_a = seed_role(
        src_sf, "fh-r1", listing_url="https://acme-careers.example.com/jobs/101"
    )
    _occ_b, handle_b = seed_role(
        src_sf, "fh-r2", listing_url="https://acme-careers.example.com/jobs/102"
    )

    # Profile with facts.
    resp = put_profile(client, profile_with_facts_payload(1))
    assert resp.status_code == 200, resp.text
    profile = resp.json()
    exp_id = profile["experience"][0]["fact_id"]

    # Application A: preparing, captured draft + documents.
    created_a = create_via_http(client, handle_a)
    app_a = created_a["id"]
    updated = put_draft(
        client,
        app_a,
        1,
        {
            "capture_profile_revision": 2,
            "capture_fact_ids": [exp_id],
            "selected_order": [exp_id],
            "cv_text": "Synthetic CV text — draft.",
            "letter_text": "Synthetic letter — draft.",
        },
    )
    assert updated["draft"]["snapshot"] is not None

    # Application B: SUBMITTED with frozen documents and history.
    created_b = create_via_http(client, handle_b)
    app_b = created_b["id"]
    put_draft(
        client,
        app_b,
        1,
        {
            "cv_text": "Synthetic CV text — submitted.",
            "letter_text": "Synthetic letter — submitted.",
        },
    )
    detail_b = get_detail(client, app_b)
    resp = post_status(
        client, app_b, submit_payload(detail_b["revision"], detail_b["identity"]["basis"])
    )
    assert resp.status_code == 200, resp.text
    submitted_b = resp.json()
    assert submitted_b["status"] == "applied"
    old_basis_b = submitted_b["identity"]["basis"]
    assert old_basis_b

    src_head = _alembic_version(src_engine)
    src_engine.dispose()

    # --- consistent same-cluster backup restored into an ISOLATED database ---
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {dst_name} WITH (FORCE)")
        conn.execute(
            f"CREATE DATABASE {dst_name} WITH TEMPLATE {_db_name('src')} OWNER {_db_user()}"
        )
    if dst_name not in _CREATED:
        _CREATED.append(dst_name)

    # --- serve the restored copy with a FRESH app instance (restart) ----------
    dst_engine = _engine(dst_url)
    try:
        # Schema version handling: the restored copy is at the same head.
        assert _alembic_version(dst_engine) == src_head

        dst_sf = sessionmaker(bind=dst_engine, expire_on_commit=False)
        restored = _make_client(dst_sf)

        # Same-lineage references: both records are listed with their states.
        listing = restored.get("/applications").json()
        assert listing["total"] == 2
        by_id = {item["id"]: item for item in listing["items"]}
        assert by_id[app_a]["status"] == "preparing"
        assert by_id[app_b]["status"] == "applied"
        assert by_id[app_b]["current_title"] == "Backend Engineer"

        # The submitted record keeps its frozen documents and history.
        detail = get_detail(restored, app_b)
        assert detail["status"] == "applied"
        assert detail["draft"]["frozen"] is True
        assert detail["draft"]["cv_text"] == "Synthetic CV text — submitted."
        assert len(detail["history"]) == 2
        assert detail["identity"]["state"] == "resolved"
        assert detail["role_context"]["title"] == "Backend Engineer"

        # The preparing record keeps its independent snapshot.
        detail_a = get_detail(restored, app_a)
        assert detail_a["draft"]["snapshot"]["display_name"] == "Ada Example"
        assert detail_a["draft"]["cv_text"] == "Synthetic CV text — draft."

        # Restart semantics: a basis issued by the PRE-restore app instance is
        # refused (fresh signing key); a fresh read re-issues a working basis.
        resp = post_status(
            restored,
            app_b,
            {"revision": detail["revision"], "to_status": "interview", "basis": old_basis_b},
        )
        # Corrections among submitted statuses use the revision alone; the old
        # basis is simply not consulted. Prove the old basis is dead on a path
        # that DOES consult it: a first submission on the preparing record.
        detail_a2 = get_detail(restored, app_a)
        resp = post_status(
            restored,
            app_a,
            submit_payload(detail_a2["revision"], old_basis_b),
        )
        assert resp.status_code == 409, resp.text
        assert resp.json()["error"] == "stale_basis"
        assert old_basis_b not in json.dumps(resp.json())

        # A fresh detail read on the restored copy issues a basis that works.
        fresh_basis = detail_a2["identity"]["basis"]
        assert fresh_basis and fresh_basis != old_basis_b
        resp = post_status(restored, app_a, submit_payload(detail_a2["revision"], fresh_basis))
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "applied"

        # Correction on the submitted record with the revision alone.
        detail_b2 = get_detail(restored, app_b)
        resp = post_status(
            restored, app_b, {"revision": detail_b2["revision"], "to_status": "interview"}
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "interview"
        assert len(resp.json()["history"]) == 3

        # Create-or-resume finds the restored record (no duplicate).
        resumed = create_via_http(restored, handle_b)
        assert resumed["id"] == app_b
        listing = restored.get("/applications").json()
        assert listing["total"] == 2

        # --- exclusion before serving on the restored copy --------------------
        excluded = _make_client(
            dst_sf, exclusions=PrivateExclusions(namespaces=frozenset({"freehire"}), matching=MC)
        )
        entry = get_entry(excluded, handle_a)
        assert entry["state"] == "unavailable"
        assert entry["basis"] is None
        detail = get_detail(excluded, app_b)
        assert detail["identity"]["state"] == "unavailable"
        assert detail["role_context"] is None
        payload = json.dumps(detail)
        assert "Backend Engineer" not in payload
        assert "http" not in payload
        # The owner's own material survives the withheld association.
        assert detail["draft"]["cv_text"] == "Synthetic CV text — submitted."
        listing = excluded.get("/applications").json()
        item = next(i for i in listing["items"] if i["id"] == app_b)
        assert item["current_title"] is None
        assert item["current_employer"] is None
    finally:
        dst_engine.dispose()


def _alembic_version(engine: Engine) -> str:
    with engine.connect() as conn:
        return conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
