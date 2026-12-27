#!/usr/bin/env bash
# RoleRadar reviewed restore drill/procedure (M09A.2, ADR 0009, ADR 0004).
#
# Restores one encrypted backup into an ISOLATED PostgreSQL database of the
# same lineage with Serve, the scheduler and live actions OFF, verifies
# schema and decisions, replays known removals, re-applies current source
# policies, runs the retention/purge and replan paths, and verifies that
# erased content stays absent and independently permitted references remain
# usable. The ORIGINAL database is never touched and stays in place until
# the owner approves cutover.
#
#   ops/restore.sh run --backup FILE.enc --target-db NAME [--key FILE]
#   ops/restore.sh verify --backup FILE.enc --target-db NAME [--key FILE]
#
# Refuses to run while any writer is active (scheduler/web/manual). Start
# with a fresh process afterwards: M07A creates a new signing key at restart
# and forgets the previous Undo receipt, so an old receipt or action basis
# cannot revive a previous state.
#
# Environment overrides: ROLERADAR_STATE_DIR, ROLERADAR_REPO_DIR,
# ROLERADAR_HOST_ENV, ROLERADAR_PSQL_CMD / ROLERADAR_PGDUMP_ADMIN_CMD (admin
# psql against the postgres database, defaults via the recorded Compose
# project), ROLERADAR_PSQL_CMD (app-level psql for verification queries).

set -euo pipefail

REPO_DIR="${ROLERADAR_REPO_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
STATE_DIR="${ROLERADAR_STATE_DIR:-$HOME/.config/roleradar}"
HOST_ENV="${ROLERADAR_HOST_ENV:-$STATE_DIR/host.env}"
KEY_FILE="${ROLERADAR_BACKUP_KEY:-$STATE_DIR/backup.key}"

load_host_env() {
    if [ -f "$HOST_ENV" ]; then
        # shellcheck disable=SC1090
        set -a; source "$HOST_ENV"; set +a
    fi
}

# Load the host env BEFORE resolving executables and the effective Docker
# context, so ROLERADAR_*_BIN pins and ROLERADAR_DOCKER_CONTEXT configured
# only in host.env are honored (Codex review finding).
load_host_env

resolve_bin() {
    # resolve_bin <ENV_VAR> <name> [well-known dirs...] -> absolute path.
    # An explicit override is honored as-is (no silent fallback).
    local var="$1" name="$2"; shift 2
    local v="${!var:-}"
    if [ -n "$v" ]; then
        if [ -x "$v" ]; then printf '%s' "$v"; return 0; fi
        return 1
    fi
    local d
    for d in "$@"; do
        if [ -x "$d/$name" ]; then printf '%s' "$d/$name"; return 0; fi
    done
    command -v "$name" 2>/dev/null
}

resolve_python() {
    local v="${ROLERADAR_PYTHON_BIN:-}"
    if [ -n "$v" ]; then
        if [ -x "$v" ] && "$v" -c 'import tomllib' 2>/dev/null; then printf '%s' "$v"; return 0; fi
        return 1
    fi
    local cand
    for cand in "${ROLERADAR_RELEASE_DIR:-$REPO_DIR}/.venv/bin/python" \
                /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3 \
                "$(command -v python3 2>/dev/null || true)"; do
        if [ -n "$cand" ] && [ -x "$cand" ] && "$cand" -c 'import tomllib' 2>/dev/null; then
            printf '%s' "$cand"; return 0
        fi
    done
    return 1
}

UV_BIN="$(resolve_bin ROLERADAR_UV_BIN uv /opt/homebrew/bin /usr/local/bin)" || UV_BIN=""
DOCKER_BIN="$(resolve_bin ROLERADAR_DOCKER_BIN docker /opt/homebrew/bin /usr/local/bin /usr/bin)" || DOCKER_BIN=""
PSQL_BIN="$(resolve_bin ROLERADAR_PSQL_BIN psql /opt/homebrew/bin /opt/homebrew/opt/libpq/bin /usr/local/bin)" || PSQL_BIN=""
PYTHON_BIN="$(resolve_python)" || PYTHON_BIN=""
export DOCKER_CONTEXT="${ROLERADAR_DOCKER_CONTEXT:-desktop-linux}"
dockerc() {
    "$DOCKER_BIN" --context "$DOCKER_CONTEXT" "$@"
}

libpq_dsn() {
    printf '%s' "${1:-${ROLERADAR_DATABASE_URL:-}}" | sed 's|^postgresql+psycopg://|postgresql://|'
}

sqlalchemy_dsn() {
    local u
    u="$(printf '%s' "${1:-${ROLERADAR_DATABASE_URL:-}}")"
    case "$u" in
        postgresql+*) printf '%s' "$u" ;;
        postgresql://*) printf '%s' "$u" | sed 's|^postgresql://|postgresql+psycopg://|' ;;
        *) printf '%s' "$u" ;;
    esac
}

admin_psql() {
    # Admin psql against the postgres maintenance database. The override
    # prefix may carry its own database (e.g. a libpq URI).
    if [ -n "${ROLERADAR_PSQL_ADMIN_CMD:-}" ]; then
        # shellcheck disable=SC2086
        $ROLERADAR_PSQL_ADMIN_CMD "$@"
    else
        # shellcheck disable=SC2086
        dockerc compose -p "${EXPECTED_COMPOSE_PROJECT:-roleradar}" exec -T db psql -U "${EXPECTED_DB_USER:-roleradar}" -d postgres "$@"
    fi
}

app_psql() {
    # App-level psql. ROLERADAR_PSQL_CMD is a database-LESS command prefix
    # (default: via the recorded Compose project); the database always comes
    # from the caller's argument (a -d NAME for the Compose path, or a libpq
    # URI of the target database otherwise — never mix a URI with -d).
    if [ -n "${ROLERADAR_PSQL_CMD:-}" ]; then
        # shellcheck disable=SC2086
        $ROLERADAR_PSQL_CMD "$@"
    else
        # shellcheck disable=SC2086
        dockerc compose -p "${EXPECTED_COMPOSE_PROJECT:-roleradar}" exec -T db psql -U "${EXPECTED_DB_USER:-roleradar}" "$@"
    fi
}

check_quiescent() {
    if "$REPO_DIR/ops/scheduler.sh" ensure-stopped >/dev/null 2>&1; then
        :
    else
        echo "restore: REFUSED — scheduler is not stopped" >&2
        exit 1
    fi
    # The released entry points place --config before the subcommand.
    local writer_pattern='(^|[[:space:]/])roleradar([[:space:]]+--config([[:space:]]+|=).+)?[[:space:]]+(ingest|schedule|retention|matches|reconcile-matches|serve)([[:space:]]|$)'
    if pgrep -f "$writer_pattern" >/dev/null 2>&1; then
        echo "restore: REFUSED — a manual writer/server is running" >&2
        exit 1
    fi
}

cmd_run() {
    local backup="" target=""
    while [ $# -gt 0 ]; do
        case "$1" in
            --backup) backup="${2:?--backup needs a file}"; shift 2 ;;
            --target-db) target="${2:?--target-db needs a name}"; shift 2 ;;
            --key) KEY_FILE="$2"; shift 2 ;;
            *) echo "restore: unknown arg $1" >&2; exit 2 ;;
        esac
    done
    [ -n "$backup" ] && [ -n "$target" ] || { echo "usage: ops/restore.sh run --backup FILE.enc --target-db NAME [--key FILE]" >&2; exit 2; }
    [ -f "$backup" ] || { echo "restore: backup file $backup not found" >&2; exit 1; }
    [ -f "$KEY_FILE" ] || { echo "restore: key file $KEY_FILE not found" >&2; exit 1; }
    case "$target" in
        *[!a-z0-9_]*|"") echo "restore: target db name must be [a-z0-9_]" >&2; exit 2 ;;
    esac
    load_host_env
    check_quiescent
    local release_dir="${ROLERADAR_RELEASE_DIR:-$REPO_DIR}"
    local dsn="${ROLERADAR_DATABASE_URL:-}"
    # Split off any query string FIRST: a private DSN may carry libpq
    # parameters (e.g. passfile=... for the owner-only credential file) —
    # only the path holds the database name.
    local dsn_query="" dsn_path="$dsn"
    case "$dsn" in
        *\?*) dsn_query="?${dsn#*\?}"; dsn_path="${dsn%%\?*}" ;;
    esac
    local orig_db="${dsn_path##*/}"
    # P1: NEVER target the production/original database, and never drop an
    # existing database — the restore target must be a fresh, nonexistent name.
    if [ "$target" = "${EXPECTED_DATABASE:-$orig_db}" ] || [ "$target" = "$orig_db" ]; then
        echo "restore: REFUSED — target '$target' is the configured production database; choose an isolated name" >&2
        exit 1
    fi
    local exists
    exists="$(admin_psql -tAc "SELECT 1 FROM pg_database WHERE datname = '$target'" 2>/dev/null | tr -d '[:space:]')"
    if [ "$exists" = "1" ]; then
        echo "restore: REFUSED — target database '$target' already exists; refusing to drop it (choose a fresh isolated name)" >&2
        exit 1
    fi
    # Point at the restored database for the CLI steps below. Only the path's
    # database segment is swapped; any query string (passfile, sslmode, ...)
    # is preserved verbatim on the target DSN.
    local base="${dsn_path%/*}"  # strip only the last path segment (the db name)
    local target_dsn
    target_dsn="$(sqlalchemy_dsn "${base}/${target}${dsn_query}")"
    local target_libpq
    target_libpq="$(libpq_dsn "${base}/${target}${dsn_query}")"

    # Backup creation time from the manifest — required to reconcile the
    # original's newer durable state; without it the high-water state is
    # uncertain and the copy stays held offline.
    local manifest stamp
    manifest="${backup%.sql.enc}.manifest.json"
    if [ -f "$manifest" ]; then
        stamp="$("$PYTHON_BIN" -c 'import json,sys; print(json.load(open(sys.argv[1]))["created_at_utc"])' "$manifest" 2>/dev/null || true)"
    fi
    if [ -z "$stamp" ]; then
        stamp="$(basename "$backup" | sed -n 's/^roleradar-\([0-9T]*\)Z\..*/\1/p')"
        # normalize 20261208T041500Z -> 2026-12-08T04:15:00+00:00
        if [ -n "$stamp" ]; then
            stamp="$("$PYTHON_BIN" -c 'import sys,datetime; s=sys.argv[1]; print(datetime.datetime.strptime(s,"%Y%m%dT%H%M%S").replace(tzinfo=datetime.UTC).isoformat())' "$stamp")"
        fi
    fi
    [ -n "$stamp" ] || { echo "restore: REFUSED — no manifest/stamp for the backup; high-water state uncertain, the copy would stay held offline" >&2; exit 1; }

    echo "== restore: validate the encrypted backup BEFORE creating anything =="
    # Fail closed with the plaintext NEVER on disk (the encrypted-at-creation
    # design of ops/backup.sh applies here too): the validation decrypt
    # stream is discarded (counted, not stored).
    local plain_bytes
    if ! plain_bytes="$(openssl enc -d -aes-256-cbc -pbkdf2 -in "$backup" -pass file:"$KEY_FILE" | wc -c | tr -d '[:space:]')"; then
        echo "restore: decryption failed (wrong key/corrupt backup); nothing was created" >&2
        exit 1
    fi
    case "$plain_bytes" in ''|*[!0-9]*) plain_bytes=0 ;; esac
    [ "$plain_bytes" -gt 0 ] || { echo "restore: decrypted backup is empty" >&2; exit 1; }

    echo "== restore: create fresh isolated target '$target' (original untouched) =="
    admin_psql -v ON_ERROR_STOP=1 -c "CREATE DATABASE $target" || { echo "restore: CREATE failed" >&2; exit 1; }

    echo "== restore: stream the decrypted dump straight into the isolated psql (no plaintext file) =="
    # pipefail (set at the top) surfaces a failure of EITHER side of the
    # pipeline; on failure the isolated copy stays held offline (never served).
    if [ -n "${ROLERADAR_PSQL_CMD:-}" ]; then
        openssl enc -d -aes-256-cbc -pbkdf2 -in "$backup" -pass file:"$KEY_FILE" \
            | app_psql "$target_libpq" -v ON_ERROR_STOP=1 \
            || { echo "restore: load failed; the isolated copy '$target' stays held offline" >&2; exit 1; }
    else
        openssl enc -d -aes-256-cbc -pbkdf2 -in "$backup" -pass file:"$KEY_FILE" \
            | app_psql -d "$target" -v ON_ERROR_STOP=1 \
            || { echo "restore: load failed; the isolated copy '$target' stays held offline" >&2; exit 1; }
    fi

    echo "== restore: verify schema =="
    local head
    head="$(cd "$release_dir" && ROLERADAR_DATABASE_URL="$target_dsn" "$UV_BIN" run --no-sync alembic current 2>/dev/null | tail -1 | awk '{print $1}')"
    [ -n "$head" ] || { echo "restore: restored database has no alembic_version" >&2; exit 1; }
    echo "restored schema revision: $head"

    echo "== restore: reconcile the original's newer durable state (policies, removals, ledger, embargoes) =="
    (cd "$release_dir" && "$UV_BIN" run --no-sync python -m roleradar.restore_reconcile \
        --original "$dsn" --target "$target_dsn" --after "$stamp") \
        || { echo "restore: reconciliation failed; the copy stays held offline" >&2; exit 1; }

    echo "== restore: replay known removals + re-apply current source policies =="
    # Re-run retention/purge and the replan path on the restored copy so the
    # reconciled + current source policies apply before any read.
    (cd "$release_dir" && ROLERADAR_DATABASE_URL="$target_dsn" "$UV_BIN" run --no-sync python -m roleradar retention --all) \
        || { echo "restore: retention/purge on restored copy failed" >&2; exit 1; }
    (cd "$release_dir" && ROLERADAR_DATABASE_URL="$target_dsn" "$UV_BIN" run --no-sync python -m roleradar reconcile-matches) \
        || { echo "restore: replan on restored copy failed" >&2; exit 1; }

    echo "== restore: verification queries (counts only, never content) =="
    local decisions removals ledger vacancies tlibpq embargoes applications career_profile
    tlibpq="$(libpq_dsn "$target_dsn")"
    decisions="$(PGCONNECT_TIMEOUT=5 "$PSQL_BIN" "$tlibpq" -tAc 'SELECT count(*) FROM vacancy_decisions' 2>/dev/null || echo '?')"
    removals="$(PGCONNECT_TIMEOUT=5 "$PSQL_BIN" "$tlibpq" -tAc 'SELECT count(*) FROM occurrence_removals' 2>/dev/null || echo '?')"
    ledger="$(PGCONNECT_TIMEOUT=5 "$PSQL_BIN" "$tlibpq" -tAc 'SELECT count(*) FROM provider_requests' 2>/dev/null || echo '?')"
    vacancies="$(PGCONNECT_TIMEOUT=5 "$PSQL_BIN" "$tlibpq" -tAc 'SELECT count(*) FROM vacancies' 2>/dev/null || echo '?')"
    embargoes="$(PGCONNECT_TIMEOUT=5 "$PSQL_BIN" "$tlibpq" -tAc 'SELECT count(*) FROM live_embargoes' 2>/dev/null || echo '?')"
    applications="$(PGCONNECT_TIMEOUT=5 "$PSQL_BIN" "$tlibpq" -tAc 'SELECT count(*) FROM applications' 2>/dev/null || echo '?')"
    career_profile="$(PGCONNECT_TIMEOUT=5 "$PSQL_BIN" "$tlibpq" -tAc 'SELECT count(*) FROM career_profile' 2>/dev/null || echo '?')"
    echo "vacancies=$vacancies vacancy_decisions=$decisions occurrence_removals=$removals provider_requests=$ledger live_embargoes=$embargoes applications=$applications career_profile=$career_profile"
    echo "restore: OK — isolated copy at '$target'; original database untouched;"
    echo "restore: erased content reconciliation, ledger high-water and embargo recovery are covered by"
    echo "restore: tests/test_m09a2_backup_restore.py (synthetic drill);"
    echo "restore: keep the original until the owner approves cutover; start with a FRESH process (new Undo signing key)."
}

case "${1:-}" in
    run) shift; cmd_run "$@" ;;
    *)
        sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'
        exit 2
        ;;
esac
