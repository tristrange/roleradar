"""M09A.2 backup/restore drill on synthetic data (ADR 0009, ADR 0004).

Runs ops/backup.sh and ops/restore.sh end to end against DISPOSABLE drill
databases (created and dropped here) with synthetic rows only: personal
decisions, the request-ledger high-water state, an occurrence-removals audit
row, and a due (expired) Himalayas occurrence that the restore path must
purge. The owner's real database is never touched; backups stay inert until
`approve` records the owner decision. Verifies the encrypted-at-creation
copy, the separate owner-only key, the manifest fields, permissions, and the
restored-copy invariants (schema, decisions, ledger, removals replay, erased
content absent).
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from tests.m07a_helpers import MC, seed_simple

REPO = Path(__file__).resolve().parent.parent
OPS = REPO / "ops"
DRILL = "roleradar_m09a2_drill"
RESTORED = "roleradar_m09a2_restored"
ADMIN = "postgresql://roleradar:roleradar@127.0.0.1:5432/postgres"
DRILL_DSN = f"postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/{DRILL}"
DRILL_LIBPQ = f"postgresql://roleradar:roleradar@127.0.0.1:5432/{DRILL}"


def run(
    cmd: list[str], env: dict[str, str], cwd: Path = REPO, timeout: int = 300
) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)


def psql_admin(sql: str) -> None:
    r = subprocess.run(
        ["psql", ADMIN, "-v", "ON_ERROR_STOP=1", "-c", sql],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r.returncode == 0, r.stderr


@pytest.fixture()
def drill_db():
    psql_admin(f"DROP DATABASE IF EXISTS {DRILL}")
    psql_admin(f"DROP DATABASE IF EXISTS {RESTORED}")
    psql_admin(f"CREATE DATABASE {DRILL}")
    env = os.environ.copy()
    env["ROLERADAR_DATABASE_URL"] = DRILL_DSN
    r = run(["uv", "run", "--no-sync", "alembic", "upgrade", "head"], env)
    assert r.returncode == 0, r.stderr
    engine = create_engine(DRILL_DSN, pool_pre_ping=True)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    # Synthetic catalog: three vacancies via the shared helper, one personal
    # decision, one ledger high-water row, one removal audit row, and one
    # EXPIRED himalayas occurrence that the restore purge must remove.
    seed_simple(factory, mc=MC)
    with factory() as session:
        from roleradar.models import OccurrenceRemoval, ProviderRequest, VacancyDecision

        now = datetime.now(UTC)
        session.add(VacancyDecision(state="saved", decided_at=now, vacancy_id=1, occurrence_id=1))
        session.add(
            ProviderRequest(
                source_key="freehire",
                group_key=None,
                requested_at=now,
            )
        )
        session.add(
            OccurrenceRemoval(
                source_key="himalayas",
                reason="expired",
                removed_at=now,
                occurrences_removed=1,
                vacancies_emptied=0,
                match_edges_removed=0,
                rejections_scrubbed=0,
            )
        )
        # expired himalayas occurrence (remove_expired policy in config.toml)
        from roleradar.domain import WorkMode
        from roleradar.models import SourceOccurrence

        vacancy_id = session.execute(text("SELECT min(id) FROM vacancies")).scalar_one()
        session.add(
            SourceOccurrence(
                source_key="himalayas",
                external_id="https://himalayas.app/jobs/synthetic-expired",
                vacancy_id=vacancy_id,
                title="Synthetic Expired Role",
                work_mode=WorkMode.REMOTE,
                listing_url="https://himalayas.app/jobs/synthetic-expired",
                expires_at=now - timedelta(hours=2),
                first_observed_at=now,
                last_observed_at=now,
            )
        )
        session.commit()
        counts = {
            "vacancies": session.execute(text("SELECT count(*) FROM vacancies")).scalar_one(),
            "decisions": session.execute(
                text("SELECT count(*) FROM vacancy_decisions")
            ).scalar_one(),
            "ledger": session.execute(text("SELECT count(*) FROM provider_requests")).scalar_one(),
            "removals": session.execute(
                text("SELECT count(*) FROM occurrence_removals")
            ).scalar_one(),
            "expired_occ": session.execute(
                text("SELECT count(*) FROM source_occurrences WHERE source_key='himalayas'")
            ).scalar_one(),
        }
    engine.dispose()
    yield counts
    psql_admin(f"DROP DATABASE IF EXISTS {DRILL}")
    psql_admin(f"DROP DATABASE IF EXISTS {RESTORED}")


def _drill_config(path: Path) -> Path:
    """A real config file (the checkout's config.toml is git-ignored and absent
    in CI): the restore's retention/replan steps load it via ROLERADAR_CONFIG,
    and it carries the himalayas remove_expired policy the drill relies on."""
    path.write_text(
        "[database]\n"
        f'url = "{DRILL_DSN}"\n'
        "\n[api]\n"
        'host = "127.0.0.1"\n'
        "port = 8000\n"
        "\n[sources.freehire]\n"
        "enabled = true\n"
        'base_url = "https://freehire.test/api/v1/jobs/search"\n'
        "page_size = 5\n"
        'display_name = "Freehire"\n'
        'site_url = "https://freehire.test"\n'
        "\n[sources.jobicy]\n"
        "enabled = true\n"
        'base_url = "https://jobicy.test/api/jobs"\n'
        "page_size = 5\n"
        'display_name = "Jobicy"\n'
        'site_url = "https://jobicy.test"\n'
        "\n[sources.himalayas]\n"
        'kind = "himalayas"\n'
        "enabled = true\n"
        'base_url = "https://himalayas.app/jobs/api/search"\n'
        "page_size = 20\n"
        'display_name = "Himalayas"\n'
        'site_url = "https://himalayas.app"\n'
        "auto_match = false\n"
        "\n[sources.himalayas.retention]\n"
        "remove_expired = true\n"
    )
    return path


def _env(tmp_path: Path, stubs_bin: Path | None = None) -> dict[str, str]:
    env = os.environ.copy()
    if stubs_bin is not None:
        env["PATH"] = f"{stubs_bin}:{env['PATH']}"
    env.update(
        {
            "ROLERADAR_REPO_DIR": str(REPO),
            "ROLERADAR_STATE_DIR": str(tmp_path / "state"),
            "ROLERADAR_LOG_DIR": str(tmp_path / "logs"),
            "ROLERADAR_AGENT_DIR": str(tmp_path / "agents"),  # keep real launchctl away
            "ROLERADAR_HOST_ENV": str(tmp_path / "state" / "host.env"),
            "ROLERADAR_PG_DUMP_CMD": f"pg_dump {DRILL_LIBPQ} --no-owner --no-privileges",
            "ROLERADAR_PSQL_CMD": "psql",  # database-less prefix; restore.sh passes the target URI
            "ROLERADAR_PSQL_ADMIN_CMD": f"psql {ADMIN}",
        }
    )
    config = _drill_config(tmp_path / "config.toml")
    host_env = tmp_path / "state" / "host.env"
    host_env.parent.mkdir(parents=True, exist_ok=True)
    host_env.write_text(
        f'ROLERADAR_RELEASE_DIR="{REPO}"\n'
        f'ROLERADAR_CONFIG="{config}"\n'
        f'ROLERADAR_DATABASE_URL="{DRILL_DSN}"\n'
        f'EXPECTED_DATABASE="{DRILL}"\n'
    )
    host_env.chmod(0o600)
    return env


def test_backup_requires_approval_and_stays_inert(tmp_path: Path) -> None:
    env = _env(tmp_path)
    r = run(["bash", str(OPS / "backup.sh"), "run", "--dest", str(tmp_path / "backups")], env)
    assert r.returncode == 1
    assert "REFUSED" in r.stderr and "approve" in r.stderr
    assert not (tmp_path / "backups").exists() or not any((tmp_path / "backups").iterdir())


def test_backup_restore_drill_on_synthetic_data(drill_db: dict[str, int], tmp_path: Path) -> None:
    env = _env(tmp_path)
    # owner approval: key generated once, owner-only, separate from backups
    r = run(["bash", str(OPS / "backup.sh"), "approve", "--note", "synthetic drill"], env)
    assert r.returncode == 0, r.stderr
    state = tmp_path / "state"
    key = state / "backup.key"
    approval = state / "backup-approval.json"
    assert key.exists() and approval.exists()
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    assert stat.S_IMODE(approval.stat().st_mode) == 0o600
    assert "roleradar" not in approval.read_text()  # digest/metadata only

    # take the encrypted backup
    dest = tmp_path / "backups"
    r = run(["bash", str(OPS / "backup.sh"), "run", "--dest", str(dest)], env, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    encs = sorted(dest.glob("*.sql.enc"))
    assert len(encs) == 1
    enc = encs[0]
    manifest = dest / (enc.name.removesuffix(".sql.enc") + ".manifest.json")
    assert manifest.exists()
    assert stat.S_IMODE(enc.stat().st_mode) == 0o600
    # no plaintext dump remains anywhere in the backup dir
    assert not list(dest.glob("*.sql"))
    # the encrypted copy does not contain readable synthetic content
    raw = enc.read_bytes()
    assert b"synthetic-expired" not in raw and b"Backend Engineer" not in raw
    m = json.loads(manifest.read_text())
    assert m["schema_revision"]
    assert m["database"] == DRILL
    assert m["outstanding_removal_obligations_count"] == str(drill_db["removals"])
    assert "himalayas" in m["included_source_policies"]
    assert m["sha256_encrypted"]
    # the key is NOT stored with the backups
    assert not (dest / "backup.key").exists()

    # post-backup durable state in the ORIGINAL: a newer ledger row (high-water)
    # and a newer removal audit row for freehire (a completed post-backup purge)
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker as sm

    eng = create_engine(DRILL_DSN, pool_pre_ping=True)
    fac = sm(bind=eng, expire_on_commit=False)
    later = datetime.now(UTC) + timedelta(seconds=5)
    with fac() as s:
        from roleradar.models import OccurrenceRemoval, ProviderRequest

        s.add(ProviderRequest(source_key="jobicy", group_key=None, requested_at=later))
        s.add(
            OccurrenceRemoval(
                source_key="freehire",
                reason="expired",
                removed_at=later,
                occurrences_removed=2,
                vacancies_emptied=0,
                match_edges_removed=0,
                rejections_scrubbed=0,
            )
        )
        s.execute(text("DELETE FROM source_occurrences WHERE source_key='freehire'"))
        s.commit()
        orig_ledger = s.execute(text("SELECT count(*) FROM provider_requests")).scalar_one()
        orig_freehire = s.execute(
            text("SELECT count(*) FROM source_occurrences WHERE source_key='freehire'")
        ).scalar_one()
    eng.dispose()
    assert orig_freehire == 0  # the original purged freehire after the backup

    # restore into an isolated database (original untouched, writers off)
    r = run(
        [
            "bash",
            str(OPS / "restore.sh"),
            "run",
            "--backup",
            str(enc),
            "--target-db",
            RESTORED,
        ],
        env,
        timeout=300,
    )
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-4000:]
    assert "reconcile:" in r.stdout

    # verify the restored copy (counts only)
    restored = f"postgresql://roleradar:roleradar@127.0.0.1:5432/{RESTORED}"

    def q(sql: str) -> str:
        out = subprocess.run(
            ["psql", restored, "-tAc", sql], capture_output=True, text=True, timeout=60
        )
        assert out.returncode == 0, out.stderr
        return out.stdout.strip()

    assert int(q("SELECT count(*) FROM vacancies")) == drill_db["vacancies"]
    assert int(q("SELECT count(*) FROM vacancy_decisions")) == drill_db["decisions"]
    # request-ledger high-water state never rolls back: the restored copy keeps
    # the backup rows PLUS everything the original recorded after the backup
    # (same-second rows around the second-truncated stamp are conservatively
    # recovered too — over-counting is fail-safe for quotas)
    assert int(q("SELECT count(*) FROM provider_requests")) >= orig_ledger
    assert int(q("SELECT count(*) FROM provider_requests WHERE source_key='jobicy'")) == 1
    # removal audit replayed (backup rows + restore purge + copied newer rows)
    assert int(q("SELECT count(*) FROM occurrence_removals")) >= drill_db["removals"] + 1
    # schema verified
    assert q("SELECT version_num FROM alembic_version")
    # the due (expired) himalayas occurrence was PURGED on the restored copy
    # by the retention pass, while the source drill DB still holds it
    assert int(q("SELECT count(*) FROM source_occurrences WHERE source_key='himalayas'")) == 0
    assert int(q("SELECT count(*) FROM occurrence_removals WHERE source_key='himalayas'")) >= 1
    # P1 reconciliation: the post-backup freehire purge is reconciled — the
    # restored copy must NOT resurrect freehire content (exact erased rows
    # cannot be re-established from the allowlisted audit, so the namespace is
    # purged in the copy)
    assert int(q("SELECT count(*) FROM source_occurrences WHERE source_key='freehire'")) == 0
    assert (
        int(
            q(
                "SELECT count(*) FROM occurrence_removals "
                "WHERE source_key='freehire' AND reason='restore_reconciled'"
            )
        )
        == 1
    )
    src = subprocess.run(
        [
            "psql",
            DRILL_LIBPQ,
            "-tAc",
            "SELECT count(*) FROM source_occurrences WHERE source_key='himalayas'",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert int(src.stdout.strip()) == drill_db["expired_occ"] == 1  # original untouched


def test_restore_refuses_production_and_existing_targets(
    drill_db: dict[str, int], tmp_path: Path
) -> None:
    env = _env(tmp_path)
    assert run(["bash", str(OPS / "backup.sh"), "approve"], env).returncode == 0
    assert (
        run(["bash", str(OPS / "backup.sh"), "run", "--dest", str(tmp_path / "b")], env).returncode
        == 0
    )
    enc = next((tmp_path / "b").glob("*.sql.enc"))
    # the configured production database is never a valid target
    r = run(
        ["bash", str(OPS / "restore.sh"), "run", "--backup", str(enc), "--target-db", DRILL],
        env,
    )
    assert r.returncode == 1
    assert "production database" in r.stderr
    # an existing database is never dropped
    r = subprocess.run(
        ["psql", ADMIN, "-c", f"CREATE DATABASE {RESTORED}"], capture_output=True, text=True
    )
    assert r.returncode == 0
    r = run(
        ["bash", str(OPS / "restore.sh"), "run", "--backup", str(enc), "--target-db", RESTORED],
        env,
    )
    assert r.returncode == 1
    assert "already exists" in r.stderr and "refusing to drop" in r.stderr
    subprocess.run(["psql", ADMIN, "-c", f"DROP DATABASE {RESTORED}"], capture_output=True)


def test_interrupted_backup_leaves_no_plaintext_or_partial_output(
    drill_db: dict[str, int], tmp_path: Path
) -> None:
    # P2 fix: the dump streams straight into encryption; an interrupted run
    # must not leave a plaintext .sql or a partial .enc behind.
    env = _env(tmp_path)
    assert run(["bash", str(OPS / "backup.sh"), "approve"], env).returncode == 0
    slow_dump = tmp_path / "slow-pg-dump.sh"
    slow_dump.write_text("#!/usr/bin/env bash\necho 'CREATE TABLE partial;'\nsleep 60\n")
    slow_dump.chmod(0o755)
    env["ROLERADAR_PG_DUMP_CMD"] = str(slow_dump)
    dest = tmp_path / "backups"
    proc = subprocess.Popen(
        ["bash", str(OPS / "backup.sh"), "run", "--dest", str(dest)],
        cwd=REPO,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,  # kill the whole pipeline (dump | openssl)
    )
    time.sleep(3)
    os.killpg(proc.pid, 15)  # SIGTERM the process group
    proc.wait(timeout=15)
    assert proc.returncode != 0
    files = list(dest.glob("*")) if dest.exists() else []
    assert files == [], f"interrupted backup left files: {files}"


def test_restore_refuses_wrong_key(drill_db: dict[str, int], tmp_path: Path) -> None:
    env = _env(tmp_path)
    assert run(["bash", str(OPS / "backup.sh"), "approve"], env).returncode == 0
    assert (
        run(["bash", str(OPS / "backup.sh"), "run", "--dest", str(tmp_path / "b")], env).returncode
        == 0
    )
    enc = next((tmp_path / "b").glob("*.sql.enc"))
    bad_key = tmp_path / "bad.key"
    bad_key.write_text("0" * 64 + "\n")
    bad_key.chmod(0o600)
    r = run(
        [
            "bash",
            str(OPS / "restore.sh"),
            "run",
            "--backup",
            str(enc),
            "--target-db",
            RESTORED,
            "--key",
            str(bad_key),
        ],
        env,
    )
    assert r.returncode == 1
    assert "decryption failed" in r.stderr
