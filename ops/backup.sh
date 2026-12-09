#!/usr/bin/env bash
# RoleRadar encrypted local backup (M09A.2, ADR 0009) — INERT until the
# owner approves storage, copy scope, erasure and restore.
#
#   ops/backup.sh approve [--note ...]   record the backup approval (key is
#                                         generated once, owner-only, kept
#                                         SEPARATE from the backups)
#   ops/backup.sh run [--dest DIR]       take one consistent, encrypted dump
#                                         + manifest (rotation window kept)
#   ops/backup.sh status                 approval + latest backups (metadata)
#
# A whole-database dump contains provider and derived content (an encrypted
# dump can still hold an expired Himalayas occurrence): included source
# policies and outstanding removal obligations are recorded in the manifest,
# and affected backups must be retired by the earliest source deadline.
# Automatic backups stay OFF until approval; nothing is synced or cloud-copied.
#
# Environment overrides: ROLERADAR_STATE_DIR (default ~/.config/roleradar),
# ROLERADAR_REPO_DIR, ROLERADAR_HOST_ENV (default $STATE_DIR/host.env) for the
# database DSN / expected facts, ROLERADAR_PG_DUMP_CMD / ROLERADAR_PSQL_CMD
# (defaults use the recorded Compose project; tests point them at local
# pg_dump/psql with a disposable database). Rotation: keep the newest
# ROLERADAR_BACKUP_KEEP (default 3) backups in the destination.

set -euo pipefail

REPO_DIR="${ROLERADAR_REPO_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
STATE_DIR="${ROLERADAR_STATE_DIR:-$HOME/.config/roleradar}"
HOST_ENV="${ROLERADAR_HOST_ENV:-$STATE_DIR/host.env}"
APPROVAL_FILE="$STATE_DIR/backup-approval.json"
KEY_FILE="$STATE_DIR/backup.key"
KEEP="${ROLERADAR_BACKUP_KEEP:-3}"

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

# libpq (psql/pg_isready) wants postgresql://; SQLAlchemy wants
# postgresql+psycopg://. Convert between the two forms.
libpq_dsn() {
    printf '%s' "${1:-${ROLERADAR_DATABASE_URL:-}}" | sed 's|^postgresql+psycopg://|postgresql://|'
}

# Portable SHA-256 of a file (macOS `sha256 -q`, Linux `sha256sum`, fallback
# `shasum`/python3) — used for approval/policy digests, never for secrets.
file_sha256() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | awk '{print $1}'
    elif command -v sha256 >/dev/null 2>&1; then
        sha256 -q "$1"
    elif command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$1" | awk '{print $1}'
    else
        "$PYTHON_BIN" -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$1"
    fi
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

pg_dump_cmd() {
    if [ -n "${ROLERADAR_PG_DUMP_CMD:-}" ]; then
        printf '%s' "$ROLERADAR_PG_DUMP_CMD"
    else
        printf 'dockerc compose -p %s exec -T db pg_dump -U %s -d %s --no-owner --no-privileges' \
            "${EXPECTED_COMPOSE_PROJECT:-roleradar}" "${EXPECTED_DB_USER:-roleradar}" "${EXPECTED_DATABASE:-roleradar}"
    fi
}

cmd_approve() {
    local note=""
    while [ $# -gt 0 ]; do
        case "$1" in
            --note) note="${2:-}"; shift 2 ;;
            *) shift ;;
        esac
    done
    mkdir -p "$STATE_DIR"
    chmod 700 "$STATE_DIR"
    if [ ! -f "$KEY_FILE" ]; then
        umask 077
        openssl rand -hex 32 > "$KEY_FILE"
        chmod 600 "$KEY_FILE"
        echo "approve: generated the backup key at $KEY_FILE (owner-only; kept SEPARATE from backups; no synced folder, no cloud copy)"
    fi
    local digest
    digest="$(file_sha256 "$0")"
    "$PYTHON_BIN" - "$APPROVAL_FILE" "$digest" "$note" <<'PY'
import json, os, sys, datetime
path, digest, note = sys.argv[1], sys.argv[2], sys.argv[3]
record = {
    "v": 1,
    "script_sha256": digest,
    "created_at": datetime.datetime.now(datetime.UTC).isoformat(),
    "note": note,
    "scope": "one consistent encrypted PostgreSQL dump + manifest; local only; rotation window; retire by the earliest included source deadline",
}
tmp = path + ".tmp"
with open(tmp, "w") as fh:
    fh.write(json.dumps(record, indent=2) + "\n")
os.chmod(tmp, 0o600)
os.replace(tmp, path)
os.chmod(path, 0o600)
PY
    echo "approve: backup approval recorded at $APPROVAL_FILE (automatic backups stay off until this exists)"
}

cmd_run() {
    local dest="$STATE_DIR/backups"
    if [ "${1:-}" = "--dest" ]; then dest="$2"; shift 2; fi
    if [ ! -f "$APPROVAL_FILE" ] || [ ! -f "$KEY_FILE" ]; then
        echo "run: REFUSED — no backup approval ($APPROVAL_FILE) or key ($KEY_FILE); run 'ops/backup.sh approve' first (owner decision)" >&2
        exit 1
    fi
    load_host_env
    local db="${EXPECTED_DATABASE:-roleradar}"
    mkdir -p "$dest"
    chmod 700 "$dest"
    local stamp enc manifest
    stamp="$(date -u +%Y%m%dT%H%M%SZ)"
    enc="$dest/roleradar-$stamp.sql.enc"
    manifest="$dest/roleradar-$stamp.manifest.json"
    echo "run: taking consistent dump of database '$db' (streamed straight into encryption; key stays at $KEY_FILE)"
    # Encrypted at creation: the plaintext dump is NEVER materialized on disk —
    # pg_dump streams into openssl, and any interruption removes the partial
    # encrypted output (an unencrypted leftover would defeat the whole design).
    cleanup() { rm -f "$enc" "$manifest"; }
    trap cleanup EXIT
    trap 'exit 1' TERM INT HUP
    # shellcheck disable=SC2086
    if ! $(pg_dump_cmd) | openssl enc -aes-256-cbc -pbkdf2 -salt -out "$enc" -pass file:"$KEY_FILE"; then
        echo "run: dump/encryption failed; partial output removed" >&2
        exit 1
    fi
    chmod 600 "$enc"
    trap - EXIT
    # Manifest: release, schema, catalog lineage, time, included source
    # policies, outstanding removal obligations. Counts only — no content.
    local release schema removals policies
    release="$("$PYTHON_BIN" -c 'import tomllib,sys; print(tomllib.load(open(sys.argv[1],"rb"))["project"]["version"])' "${ROLERADAR_RELEASE_DIR:-$REPO_DIR}/pyproject.toml" 2>/dev/null || echo unknown)"
    schema="$(cd "${ROLERADAR_RELEASE_DIR:-$REPO_DIR}" 2>/dev/null && ROLERADAR_DATABASE_URL="$(sqlalchemy_dsn)" "$UV_BIN" run --no-sync alembic current 2>/dev/null | tail -1 || true)"
    removals="$(PGCONNECT_TIMEOUT=5 "$PSQL_BIN" "$(libpq_dsn)" -tAc 'SELECT count(*) FROM occurrence_removals' 2>/dev/null || echo '?')"
    policies="$(PGCONNECT_TIMEOUT=5 "$PSQL_BIN" "$(libpq_dsn)" -tAc "SELECT coalesce(string_agg(source_key || ':' || coalesce(policy::text,''), ',' ORDER BY source_key), '') FROM source_policies" 2>/dev/null || echo '?')"
    "$PYTHON_BIN" - "$manifest" "$stamp" "$release" "$schema" "$enc" "$removals" "$policies" "$db" <<'PY'
import hashlib, json, os, sys
manifest, stamp, release, schema, enc, removals, policies, db = sys.argv[1:9]
with open(enc, "rb") as fh:
    digest = hashlib.sha256(fh.read()).hexdigest()
record = {
    "created_at_utc": stamp,
    "release": release,
    "schema_revision": schema or None,
    "database": db,
    "encrypted_file": os.path.basename(enc),
    "sha256_encrypted": digest,
    "catalog_lineage": "same catalog lineage; whole-database dump CONTAINS provider and derived content",
    "included_source_policies": policies,
    "outstanding_removal_obligations_count": removals,
    "retire_by": "earliest included source storage deadline; sleep/power loss can delay physical deletion",
    "key_location": "separate owner-only key file (not in this directory, no synced folder, no cloud backup)",
}
with open(manifest, "w") as fh:
    fh.write(json.dumps(record, indent=2) + "\n")
os.chmod(manifest, 0o600)
PY
    echo "run: wrote $enc + $manifest"
    # Rotation window: keep the newest KEEP backups (by name = UTC stamp).
    ls -1 "$dest"/roleradar-*.sql.enc 2>/dev/null | sort -r | tail -n +$((KEEP + 1)) | while read -r old; do
        rm -f "$old" "${old%.sql.enc}.manifest.json" 2>/dev/null || true
        echo "run: retired old backup $(basename "$old") (rotation window $KEEP)"
    done
    echo "run: OK"
}

cmd_status() {
    if [ -f "$APPROVAL_FILE" ]; then
        echo "status: backup approval present at $APPROVAL_FILE"
    else
        echo "status: NO backup approval — automatic backups are OFF"
    fi
    if [ -f "$KEY_FILE" ]; then
        echo "status: key present at $KEY_FILE (owner-only, separate from backups)"
    fi
    local dest="$STATE_DIR/backups"
    if [ -d "$dest" ]; then
        echo "status: backups in $dest:"
        ls -1 "$dest" 2>/dev/null | sed 's/^/  /' || true
    fi
}

case "${1:-}" in
    approve) shift; cmd_approve "$@" ;;
    run) shift; cmd_run "$@" ;;
    status) cmd_status ;;
    *)
        sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'
        exit 2
        ;;
esac
