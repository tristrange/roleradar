"""M09A.2 restore-path streaming regression (ADR 0009, brief 09a.2).

Drives ops/restore.sh with SYNTHETIC shell stubs only — no real database,
container, launchd, tailnet or backup is touched:

- real openssl (synthetic key + synthetic SQL payload) wrapped in a logging
  stub, so every decrypt invocation and its output target is recorded;
- stub psql-admin / psql-app / psql (the ROLERADAR_PSQL_ADMIN_CMD /
  ROLERADAR_PSQL_CMD / ROLERADAR_PSQL_BIN overrides) recording an ordered
  event log; the app stub captures its stdin AND scans TMPDIR for plaintext
  while the load runs;
- stub uv / pgrep / launchctl (quiescence + alembic/reconcile/retention steps).

Regression under test: ops/restore.sh used to materialize the DECRYPTED
plaintext dump in a mktemp file under TMPDIR (ops/restore.sh lines ~196-215
on main 4d36a36), contrary to the encrypted-at-creation design of
ops/backup.sh. The restore must instead validate the decryption with a
discarded stream BEFORE creating anything, then stream
`openssl enc -d | psql` straight into the isolated target — no plaintext on
disk at any point, pipeline failures surfaced (pipefail) with the target
held offline.

A related defect in the same lines: the target DSN was derived with
`${dsn%/*}` / `${dsn##*/}`, which mangles a private DSN carrying libpq query
parameters (e.g. `?passfile=...` for the owner-only credential file) — the
"isolated" target DSN then still points at the production database path.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
OPS = REPO / "ops"
REAL_OPENSSL = shutil.which("openssl") or "/opt/homebrew/bin/openssl"
REAL_PYTHON = sys.executable

PROD_DB = "roleradar_prod"
DSN = f"postgresql+psycopg://roleradar:secret@127.0.0.1:5432/{PROD_DB}"
# private DSN shape with libpq query parameters (owner-only passfile etc.)
DSN_QUERY = f"{DSN}?passfile=/synthetic/pgpass&sslmode=require"

PLAINTEXT = (
    "CREATE TABLE synthetic_marker (id int);\n"
    "-- SYNTHETIC-PLAINTEXT-MARKER\n"
    "INSERT INTO synthetic_marker VALUES (1);\n"
)
MARKER = "SYNTHETIC-PLAINTEXT-MARKER"

STUBS = {
    "openssl": """#!/usr/bin/env bash
echo "openssl $*" >> "$STUB_STATE/events.log"
n=$(cat "$STUB_STATE/openssl.count" 2>/dev/null || echo 0)
n=$((n+1)); echo "$n" > "$STUB_STATE/openssl.count"
if [ -n "${STUB_OPENSSL_FAIL_AT:-}" ] && [ "$n" = "$STUB_OPENSSL_FAIL_AT" ]; then
  echo "stub openssl: injected failure on call $n" >&2
  exit 1
fi
exec "@REAL_OPENSSL@" "$@"
""",
    "psql-admin": """#!/usr/bin/env bash
echo "admin $*" >> "$STUB_STATE/events.log"
for a in "$@"; do
  case "$a" in
    "SELECT 1 FROM pg_database"*)
      if [ "${STUB_DB_EXISTS:-0}" = "1" ]; then echo "1"; fi
      exit 0 ;;
    "CREATE DATABASE"*)
      echo "CREATE_DATABASE_EVENT $a" >> "$STUB_STATE/events.log"
      exit "${STUB_CREATE_EXIT:-0}" ;;
  esac
done
exit 0
""",
    "psql-app": """#!/usr/bin/env bash
echo "app $*" >> "$STUB_STATE/events.log"
cat > "$STUB_STATE/app-stdin.sql"
if [ -n "${TMPDIR:-}" ] && [ -d "$TMPDIR" ]; then
  if grep -rqs "@MARKER@" "$TMPDIR"; then
    echo "PLAINTEXT_ON_DISK" >> "$STUB_STATE/events.log"
  fi
fi
if grep -q "@MARKER@" "$STUB_STATE/app-stdin.sql"; then
  echo "STDIN_HAS_PLAINTEXT" >> "$STUB_STATE/events.log"
fi
exit "${STUB_APP_PSQL_EXIT:-0}"
""",
    "psql": """#!/usr/bin/env bash
echo "verify $*" >> "$STUB_STATE/events.log"
echo "3"
""",
    "uv": """#!/usr/bin/env bash
echo "uv $* | URL=${ROLERADAR_DATABASE_URL:-}" >> "$STUB_STATE/events.log"
case "$*" in
  *"alembic current"*) echo "0008_vacancy_decisions" ;;
  *restore_reconcile*) echo "reconcile: ok (synthetic stub)" ;;
  *) echo "stub ok" ;;
esac
exit "${STUB_UV_EXIT:-0}"
""",
    "pgrep": """#!/usr/bin/env bash
[ -n "${STUB_WRITER_COMMAND:-}" ] || exit 1
printf '%s\n' "$STUB_WRITER_COMMAND" | grep -Eq -- "$2"
""",
    "launchctl": """#!/usr/bin/env bash
exit 113
""",
}


def run(cmd: list[str], env: dict[str, str], timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=REPO, env=env, capture_output=True, text=True, timeout=timeout)


class RestoreFixture:
    def __init__(self, tmp_path: Path, dsn: str = DSN, expected_db: str | None = PROD_DB):
        self.tmp_path = tmp_path
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        self.state = tmp_path / "stub-state"
        self.state.mkdir()
        (self.state / "events.log").write_text("")
        self.tmpdir = tmp_path / "tmpdir"
        self.tmpdir.mkdir()
        for name, body in STUBS.items():
            p = self.bin / name
            p.write_text(body.replace("@REAL_OPENSSL@", REAL_OPENSSL).replace("@MARKER@", MARKER))
            p.chmod(0o755)
        # synthetic key (at the default $STATE_DIR/backup.key) + encrypted
        # backup (real openssl, synthetic payload)
        self.state_dir = tmp_path / "state"
        self.state_dir.mkdir()
        self.key = self.state_dir / "backup.key"
        self.key.write_text("ab" * 32 + "\n")
        self.key.chmod(0o600)
        sql = tmp_path / "dump.sql"
        sql.write_text(PLAINTEXT)
        self.enc = tmp_path / "roleradar-20261208T041500Z.sql.enc"
        r = subprocess.run(
            [
                REAL_OPENSSL,
                "enc",
                "-aes-256-cbc",
                "-pbkdf2",
                "-salt",
                "-in",
                str(sql),
                "-out",
                str(self.enc),
                "-pass",
                f"file:{self.key}",
            ],
            capture_output=True,
            text=True,
        )
        assert r.returncode == 0, r.stderr
        sql.unlink()  # no plaintext fixture left around
        manifest = tmp_path / "roleradar-20261208T041500Z.manifest.json"
        manifest.write_text(
            json.dumps(
                {
                    "created_at_utc": "2026-12-08T04:15:00+00:00",
                    "database": PROD_DB,
                    "encrypted_file": self.enc.name,
                }
            )
        )
        manifest.chmod(0o600)
        # host env (loaded+exported by restore.sh before resolving anything)
        host_env = self.state_dir / "host.env"
        lines = [
            f'ROLERADAR_DATABASE_URL="{dsn}"',
            f'ROLERADAR_PSQL_ADMIN_CMD="{self.bin}/psql-admin"',
            f'ROLERADAR_PSQL_CMD="{self.bin}/psql-app"',
            f'ROLERADAR_PSQL_BIN="{self.bin}/psql"',
            f'ROLERADAR_UV_BIN="{self.bin}/uv"',
            f'ROLERADAR_PYTHON_BIN="{REAL_PYTHON}"',
            f'ROLERADAR_RELEASE_DIR="{REPO}"',
        ]
        if expected_db is not None:
            lines.append(f'EXPECTED_DATABASE="{expected_db}"')
        host_env.write_text("\n".join(lines) + "\n")
        host_env.chmod(0o600)
        self.env = os.environ.copy()
        self.env.update(
            {
                "PATH": f"{self.bin}:{os.environ['PATH']}",
                "STUB_STATE": str(self.state),
                "TMPDIR": str(self.tmpdir),
                "ROLERADAR_REPO_DIR": str(REPO),
                "ROLERADAR_STATE_DIR": str(self.state_dir),
                "ROLERADAR_HOST_ENV": str(host_env),
                "ROLERADAR_AGENT_DIR": str(tmp_path / "agents"),
                "ROLERADAR_LOG_DIR": str(tmp_path / "logs"),
            }
        )

    def events(self) -> list[str]:
        return (self.state / "events.log").read_text().splitlines()

    def restore(self, target: str, key: Path | None = None, extra: dict[str, str] | None = None):
        env = dict(self.env)
        if extra:
            env.update(extra)
        cmd = [
            "bash",
            str(OPS / "restore.sh"),
            "run",
            "--backup",
            str(self.enc),
            "--target-db",
            target,
        ]
        if key is not None:
            cmd += ["--key", str(key)]
        return run(cmd, env)


@pytest.fixture()
def fx(tmp_path: Path) -> RestoreFixture:
    return RestoreFixture(tmp_path)


def test_restore_streams_decrypted_dump_with_no_plaintext_on_disk(fx: RestoreFixture) -> None:
    """Main regression (fails on main 4d36a36): the decrypted dump must never
    touch disk. Validation decrypts to a discarded stream BEFORE anything is
    created; the load then pipes `openssl enc -d` straight into psql."""
    r = fx.restore("rr_restore_1")
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    assert "restore: OK" in r.stdout

    events = fx.events()
    openssl_calls = [e for e in events if e.startswith("openssl ")]
    creates = [e for e in events if e.startswith("CREATE_DATABASE_EVENT")]
    app_calls = [e for e in events if e.startswith("app ")]
    assert len(openssl_calls) == 2, events  # 1 validation + 1 load
    assert len(creates) == 1, events
    assert len(app_calls) == 1, events
    # no decrypt call writes plaintext to a file (only a discarded stream)
    for call in openssl_calls:
        parts = call.split()
        if "-out" in parts:
            assert parts[parts.index("-out") + 1] == "/dev/null", f"decrypt wrote to a file: {call}"
    # Validation precedes creation. Both concurrent loading processes start afterwards.
    pos_openssl = [i for i, e in enumerate(events) if e.startswith("openssl ")]
    pos_create = [i for i, e in enumerate(events) if e.startswith("CREATE_DATABASE_EVENT")]
    pos_app = [i for i, e in enumerate(events) if e.startswith("app ")]
    assert pos_openssl[0] < pos_create[0] < pos_openssl[1], events
    assert pos_create[0] < pos_app[0], events
    # the app psql received the full decrypted dump on stdin ...
    assert "STDIN_HAS_PLAINTEXT" in events, events
    assert (fx.state / "app-stdin.sql").read_text() == PLAINTEXT
    # ... and at load time no plaintext file existed under TMPDIR
    assert "PLAINTEXT_ON_DISK" not in events, events
    # nothing left behind afterwards either
    assert list(fx.tmpdir.iterdir()) == []
    # downstream steps still ran against the isolated target (unchanged path)
    assert any(e.startswith("uv ") and "alembic current" in e for e in events), events
    assert any("restore_reconcile" in e and "rr_restore_1" in e for e in events), events


def test_restore_fail_closed_on_wrong_key_creates_nothing(fx: RestoreFixture) -> None:
    bad = fx.tmp_path / "bad.key"
    bad.write_text("cd" * 32 + "\n")
    bad.chmod(0o600)
    r = fx.restore("rr_restore_2", key=bad)
    assert r.returncode == 1
    assert "decryption failed" in r.stderr
    events = fx.events()
    # exactly one (failed) decrypt attempt; nothing created, nothing loaded
    assert len([e for e in events if e.startswith("openssl ")]) == 1, events
    assert not any(e.startswith("CREATE_DATABASE_EVENT") for e in events), events
    assert not any(e.startswith("app ") for e in events), events
    assert list(fx.tmpdir.iterdir()) == []


def test_restore_load_pipeline_failure_surfaced_and_target_held_offline(fx: RestoreFixture) -> None:
    r = fx.restore("rr_restore_3", extra={"STUB_APP_PSQL_EXIT": "3"})
    assert r.returncode == 1
    assert "load failed" in r.stderr
    events = fx.events()
    # validation passed and the target was created BEFORE the load attempt
    assert any(e.startswith("CREATE_DATABASE_EVENT") for e in events), events
    assert any(e.startswith("app ") for e in events), events
    # the failure is surfaced: no schema/reconcile/retention/verify step ran —
    # the copy stays held offline
    assert not any(e.startswith("uv ") for e in events), events
    assert not any(e.startswith("verify ") for e in events), events
    assert "PLAINTEXT_ON_DISK" not in events, events
    assert list(fx.tmpdir.iterdir()) == []


def test_restore_decrypt_failure_mid_pipeline_surfaced(fx: RestoreFixture) -> None:
    # second openssl call (the load stream) fails -> pipefail must surface it
    r = fx.restore("rr_restore_4", extra={"STUB_OPENSSL_FAIL_AT": "2"})
    assert r.returncode == 1
    assert "load failed" in r.stderr
    events = fx.events()
    assert len([e for e in events if e.startswith("openssl ")]) == 2, events
    assert not any(e.startswith("uv ") for e in events), events
    assert list(fx.tmpdir.iterdir()) == []


def test_restore_preserves_dsn_query_params_in_isolated_target(tmp_path: Path) -> None:
    """Related defect (fails on main): a private DSN with libpq query params
    (passfile=...) was mangled by ${dsn%/*}, so the 'isolated' target DSN
    still pointed at the production database path."""
    fx = RestoreFixture(tmp_path, dsn=DSN_QUERY)
    r = fx.restore("rr_restore_5")
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    events = fx.events()
    app_call = next(e for e in events if e.startswith("app "))
    # the load went to the ISOLATED target with the query string preserved
    assert (
        "postgresql://roleradar:secret@127.0.0.1:5432/rr_restore_5"
        "?passfile=/synthetic/pgpass&sslmode=require" in app_call
    ), app_call
    # CLI steps ran with ROLERADAR_DATABASE_URL at the isolated target
    # (path swapped, query preserved) ...
    target_dsn = (
        "postgresql+psycopg://roleradar:secret@127.0.0.1:5432/rr_restore_5"
        "?passfile=/synthetic/pgpass&sslmode=require"
    )
    for e in events:
        if e.startswith("uv ") and "restore_reconcile" not in e:
            assert f"URL={target_dsn}" in e, e
    # ... while reconciliation still points --original at the full private
    # DSN and --target at the isolated one
    reconcile = next(e for e in events if "restore_reconcile" in e)
    assert f"--original {DSN_QUERY}" in reconcile, reconcile
    assert f"--target {target_dsn}" in reconcile, reconcile
    assert "PLAINTEXT_ON_DISK" not in events, events


def test_restore_refuses_production_target_from_dsn_query_params(tmp_path: Path) -> None:
    """The DSN-derived production name must ignore query params: targeting the
    production db by its path name is refused even without EXPECTED_DATABASE
    (fails on main: ${dsn##*/} returned the tail of the query string)."""
    fx = RestoreFixture(tmp_path, dsn=DSN_QUERY, expected_db=None)
    r = fx.restore(PROD_DB)
    assert r.returncode == 1
    assert "production database" in r.stderr
    events = fx.events()
    assert not any(e.startswith("CREATE_DATABASE_EVENT") for e in events), events
    assert not any(e.startswith("openssl ") for e in events), events


@pytest.mark.parametrize(
    "command",
    [
        "python -m roleradar serve",
        "python -m roleradar --config /synthetic/path.toml serve --host 127.0.0.1",
        "uv run python -m roleradar --config=/synthetic/path.toml schedule",
    ],
)
def test_restore_refuses_a_running_writer(fx: RestoreFixture, command: str) -> None:
    result = fx.restore("rr_restore_guard", extra={"STUB_WRITER_COMMAND": command})
    assert result.returncode == 1
    assert "REFUSED" in result.stderr
    assert not any(event.startswith("CREATE_DATABASE_EVENT") for event in fx.events())


def test_restore_refuses_existing_target(fx: RestoreFixture) -> None:
    r = fx.restore("rr_restore_6", extra={"STUB_DB_EXISTS": "1"})
    assert r.returncode == 1
    assert "already exists" in r.stderr and "refusing to drop" in r.stderr
    events = fx.events()
    assert not any(e.startswith("CREATE_DATABASE_EVENT") for e in events), events
    assert not any(e.startswith("openssl ") for e in events), events


def test_encrypted_backup_fixture_holds_no_readable_plaintext(fx: RestoreFixture) -> None:
    raw = fx.enc.read_bytes()
    assert MARKER.encode() not in raw
    r = subprocess.run(
        [
            REAL_OPENSSL,
            "enc",
            "-d",
            "-aes-256-cbc",
            "-pbkdf2",
            "-in",
            str(fx.enc),
            "-pass",
            f"file:{fx.key}",
        ],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0 and MARKER in r.stdout  # round-trips with the right key
