"""M03B shared provider/host request-limit groups (operations section).

Group windows are enforced across sources, endpoints and invocations on top of
per-source limits; actual outgoing attempts (retries included) are recorded
under the group key; a shrunken cap or backfilled over-limit group waits for
entries to age out. Config validation rejects overlapping group hosts and
duplicate enabled instances of pass-limited kinds (Jobicy). Migration 0005
charges pre-upgrade in-window requests to their group.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from alembic.config import Config as AlembicConfig
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from alembic import command
from roleradar.config import (
    RequestGroup,
    load_config,
)
from roleradar.ingestion.ledger import RequestLedger
from roleradar.providers.base import MinIntervalGate, install_pacing_hooks
from tests.conftest import FakeClock

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
TEST_URL = os.environ.get(
    "ROLERADAR_TEST_DATABASE_URL",
    "postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_test",
)
MIG_DB = "roleradar_m03b_migration"
MIG_URL = TEST_URL.rsplit("/", 1)[0] + f"/{MIG_DB}"
ADMIN_URL = (
    TEST_URL.replace("postgresql+psycopg://", "postgresql://").rsplit("/", 1)[0] + "/postgres"
)

pytestmark_migration = pytest.mark.skipif(
    os.environ.get("ROLERADAR_SKIP_MIGRATION_TEST") == "1",
    reason="migration test disabled",
)


def test_group_window_shared_across_sources_and_endpoints(
    engine: Engine, session_factory: sessionmaker
) -> None:
    now = [NOW]
    ledger = RequestLedger(engine, now=lambda: now[0])
    group = RequestGroup(
        name="jobicy",
        hosts=["jobicy.com"],
        max_requests_in_window=3,
        request_window_seconds=60,
        min_request_interval_seconds=1.0,
    )
    # Two different sources (feed + status endpoints of the same provider)
    # share the group quota.
    ledger.record("jobicy", "jobicy.com", group_key=group.name)
    ledger.record("jobicy", "jobicy.com", group_key=group.name)
    assert ledger.window_wait_group("jobicy", 3, 60) == 0.0
    assert ledger.window_wait("jobicy", 25, 60) == 0.0  # source cap not hit
    ledger.record("jobicy-alt", "jobicy.com", group_key=group.name)
    wait = ledger.window_wait_group("jobicy", 3, 60)
    assert wait > 0  # group full: next attempt must wait for age-out
    assert ledger.window_wait("jobicy-alt", 25, 60) == 0.0  # its own source cap fine
    # After the window slides past the oldest entry, a slot frees.
    now[0] = NOW + timedelta(seconds=61)
    assert ledger.window_wait_group("jobicy", 3, 60) == 0.0


def test_shrunken_cap_waits_for_enough_entries_to_age_out(
    engine: Engine, session_factory: sessionmaker
) -> None:
    now = [NOW]
    ledger = RequestLedger(engine, now=lambda: now[0])
    for i in range(10):
        ledger.record("jobicy", "jobicy.com", group_key="jobicy")
        now[0] = NOW + timedelta(seconds=5 * (i + 1))
    # Cap shrinks from 10 to 4: the group starts over-limit (10 in-window
    # entries at NOW+50) and must wait until enough entries age out — the
    # (10-4+1)=7th oldest entry (recorded at NOW+30) leaves the 60s window at
    # NOW+90, i.e. exactly 40s from now — not merely until the oldest leaves.
    wait = ledger.window_wait_group("jobicy", 4, 60)
    assert wait == 40.0
    # At NOW+89 the 7th entry is still in the window: still over-limit.
    now[0] = NOW + timedelta(seconds=89)
    assert ledger.window_wait_group("jobicy", 4, 60) == 1.0
    # At NOW+90 exactly enough entries have aged out: a slot frees.
    now[0] = NOW + timedelta(seconds=90)
    assert ledger.window_wait_group("jobicy", 4, 60) == 0.0
    now[0] = NOW + timedelta(seconds=5 * 10 + 60 + 1)
    assert ledger.window_wait_group("jobicy", 4, 60) == 0.0


def test_window_wait_over_limit_precision_source_scope(
    engine: Engine, session_factory: sessionmaker
) -> None:
    now = [NOW]
    ledger = RequestLedger(engine, now=lambda: now[0])
    for i in range(10):
        ledger.record("ashby-teton", "api.ashbyhq.com")
        now[0] = NOW + timedelta(seconds=5 * (i + 1))
    # Same arithmetic for a per-source window: 10 entries (NOW..NOW+45),
    # cap 4, window 60s, now=NOW+50 -> wait for the 7th oldest (NOW+30) to
    # age out at NOW+90 -> 40s.
    assert ledger.window_wait("ashby-teton", 4, 60) == 40.0
    now[0] = NOW + timedelta(seconds=90)
    assert ledger.window_wait("ashby-teton", 4, 60) == 0.0
    # Below cap: no wait at all.
    now[0] = NOW + timedelta(seconds=91)
    assert ledger.window_wait("ashby-teton", 4, 60) == 0.0
    # Another source sharing the host has its own window.
    assert ledger.window_wait("ashby-pandektes", 4, 60) == 0.0


def test_gate_enforces_group_interval_and_window(
    engine: Engine, session_factory: sessionmaker
) -> None:
    now = [NOW]
    ledger = RequestLedger(engine, now=lambda: now[0])
    clock = FakeClock()
    gate = MinIntervalGate(0.0, sleep=clock.sleep, monotonic=clock.monotonic, now=lambda: now[0])
    group = RequestGroup(
        name="ashby-posting-api",
        hosts=["api.ashbyhq.com"],
        max_requests_in_window=2,
        request_window_seconds=60,
        min_request_interval_seconds=30.0,
    )

    class FakeProvider:
        source_key = "ashby-teton"
        _gate = gate

    install_pacing_hooks(
        FakeProvider(),  # type: ignore[arg-type]
        ledger=ledger,
        source_key="ashby-teton",
        window_cap=0,
        window_seconds=60,
        host="api.ashbyhq.com",
        now=lambda: now[0],
        groups=(
            (
                group.name,
                group.max_requests_in_window,
                group.request_window_seconds,
                group.min_request_interval_seconds,
            ),
        ),
    )
    # Two tenants on the same posting API host share the group.
    ledger.record("ashby-teton", "api.ashbyhq.com", group_key=group.name)
    gate.respect()  # first request: group min interval 30s since last group request
    assert clock.slept and abs(sum(clock.slept) - 30.0) < 1e-6
    ledger.record("ashby-pandektes", "api.ashbyhq.com", group_key=group.name)
    clock.slept.clear()
    gate.respect()  # group window now full (2/2): must wait for age-out
    assert clock.slept and sum(clock.slept) > 0


def _write_config(tmp_path, body: str) -> object:
    path = tmp_path / "config.toml"
    path.write_text(body)
    return path


BASE_TOML = """
[database]
url = "postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_test"
[api]
host = "127.0.0.1"
port = 8000
[http]
[sources.freehire]
kind = "freehire"
enabled = true
base_url = "https://freehire.test/api"
page_size = 5
display_name = "Freehire"
site_url = "https://freehire.test"
"""


def test_config_rejects_overlapping_group_hosts(tmp_path) -> None:
    body = (
        BASE_TOML
        + """
[[request_groups]]
name = "a"
hosts = ["jobicy.com"]
[[request_groups]]
name = "b"
hosts = ["jobicy.com", "example.com"]
"""
    )
    with pytest.raises(ValueError, match="disjoint"):
        load_config(_write_config(tmp_path, body))


def test_config_rejects_duplicate_enabled_jobicy_instances(tmp_path) -> None:
    body = (
        BASE_TOML
        + """
[sources.jobicy]
kind = "jobicy"
enabled = true
base_url = "https://jobicy.test/api/jobs"
page_size = 10
display_name = "Jobicy"
site_url = "https://jobicy.test"
[sources.jobicy.scopes.default]
geo = "denmark"
[sources.jobicy-eu]
kind = "jobicy"
enabled = true
base_url = "https://jobicy.test/api/jobs"
page_size = 10
display_name = "Jobicy EU"
site_url = "https://jobicy.test"
[sources.jobicy-eu.scopes.default]
geo = "europe"
"""
    )
    with pytest.raises(ValueError, match="at most one enabled instance"):
        load_config(_write_config(tmp_path, body))


def test_config_accepts_single_jobicy_with_named_scopes_and_groups(tmp_path) -> None:
    body = (
        BASE_TOML
        + """
[availability]
observation_max_age_seconds = 604800
[[request_groups]]
name = "jobicy"
hosts = ["jobicy.test"]
max_requests_in_window = 25
request_window_seconds = 60
min_request_interval_seconds = 1.0
[sources.jobicy]
kind = "jobicy"
enabled = true
base_url = "https://jobicy.test/api/jobs"
page_size = 10
display_name = "Jobicy"
site_url = "https://jobicy.test"
avoid_minute = 0
[sources.jobicy.availability]
has_status_route = true
status_max_batches_per_run = 2
[sources.jobicy.scopes.default]
geo = "denmark"
[sources.jobicy.scopes.eu]
geo = "europe"
"""
    )
    config = load_config(_write_config(tmp_path, body))
    assert config.source("jobicy").avoid_minute == 0
    assert config.availability_for("jobicy").has_status_route is True
    assert config.availability_for("freehire").has_status_route is False
    assert [g.name for g in config.groups_for_host("jobicy.test")] == ["jobicy"]
    assert config.groups_for_host("freehire.test") == ()


@pytest.mark.skipif(
    os.environ.get("ROLERADAR_SKIP_MIGRATION_TEST") == "1",
    reason="migration test disabled",
)
def test_populated_0004_upgrade_charges_preupgrade_requests_to_groups() -> None:
    """Migration 0005 backfills group_key by host for pre-upgrade ledger rows
    still inside an active window, backfills source_policies from config, and
    adds the nullable availability columns (verification starts unknown)."""
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {MIG_DB} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {MIG_DB}")
    try:
        cfg0004 = AlembicConfig("alembic.ini")
        cfg0004.set_main_option("sqlalchemy.url", MIG_URL)
        command.upgrade(cfg0004, "0004_identity_and_erasure")
        eng = create_engine(MIG_URL)
        with eng.begin() as conn:
            # Pre-upgrade ledger rows on group hosts and a non-group host.
            for source, host in (
                ("jobicy", "jobicy.com"),
                ("jobicy", "jobicy.com"),
                ("ashby-teton", "api.ashbyhq.com"),
                ("freehire", "freehire.me"),
            ):
                conn.execute(
                    text(
                        "INSERT INTO provider_requests (source_key, host, requested_at) "
                        "VALUES (:s, :h, :t)"
                    ),
                    {"s": source, "h": host, "t": NOW},
                )
            # One stored occurrence: availability columns must start NULL.
            conn.execute(
                text(
                    "INSERT INTO vacancies (title, work_mode, denmark_eligibility, state, "
                    "created_at, updated_at) VALUES ('T', 'remote', 'unknown', 'active', :n, :n)"
                ),
                {"n": NOW},
            )
            conn.execute(
                text(
                    "INSERT INTO source_occurrences (source_key, external_id, vacancy_id, title, "
                    "work_mode, authority_tier, first_observed_at, last_observed_at) "
                    "SELECT 'jobicy', '9001', id, 'T', 'remote', 1, :n, :n FROM vacancies"
                ),
                {"n": NOW},
            )
        command.upgrade(cfg0004, "head")  # 0005
        command.upgrade(cfg0004, "head")  # idempotent
        with eng.connect() as conn:
            rows = conn.execute(
                text("SELECT source_key, host, group_key FROM provider_requests ORDER BY id")
            ).fetchall()
            by_host = {(r[0], r[1]): r[2] for r in rows}
            assert by_host[("jobicy", "jobicy.com")] == "jobicy"
            assert by_host[("ashby-teton", "api.ashbyhq.com")] == "ashby-posting-api"
            assert by_host[("freehire", "freehire.me")] is None
            # Availability columns exist and start unknown (NULL).
            occ = conn.execute(
                text(
                    "SELECT last_status, status_evidence_at, missing_since, last_status_attempt_at "
                    "FROM source_occurrences"
                )
            ).fetchone()
            assert occ == (None, None, None, None)
            # source_policies backfilled from the loaded config.
            policies = conn.execute(
                text("SELECT source_key, policy->>'remove_expired' FROM source_policies ORDER BY 1")
            ).fetchall()
            assert ("himalayas", "true") in policies
            assert ("jobicy", "false") in policies
            # Run lifecycle counters exist with zero defaults.
            run_cols = conn.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'ingestion_runs' AND column_name LIKE 'status_%'"
                )
            ).fetchall()
            assert {c[0] for c in run_cols} == {
                "status_batches",
                "status_ids_checked",
                "status_failures",
            }
        eng.dispose()
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {MIG_DB} WITH (FORCE)")
