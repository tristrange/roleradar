#!/usr/bin/env bash
# RoleRadar web LaunchAgent wrapper (M09A.2, ADR 0009) — preflight, then exec.
#
# Runs as the `com.roleradar.web` launchd job. It NEVER starts provider work,
# never runs migrations, never pulls images and never initializes or recreates
# a database container: it verifies dependencies, refuses unsafe states, and
# then `exec`s the server so launchd signals reach the process directly.
# Server stdout/stderr are wired through ops/log-rotate.sh (bounded 5 MiB x 3
# rotations per stream, owner-only files) — and so is the launchd bootstrap
# log: the wrapper replaces its own stdout/stderr with the rotator IMMEDIATELY
# at startup, so preflight output is bounded too (launchd alone cannot rotate
# StandardOutPath).
#
# Failure model (bounded, per the brief):
#   - PERMANENT preflight failure (missing config, unexpected container/image/
#     volume, invalid credentials, wrong database identity, wrong migration
#     head, occupied port, duplicate start, missing executable): record a
#     `blocked: ...` status and exit 0 — with the plist's KeepAlive
#     {SuccessfulExit=false} launchd does NOT request a same-session restart.
#     An explicit restart after repair (`ops/host.sh start`) clears the state.
#   - TEMPORARY failure (Docker engine / DB not ready yet, startup budget
#     exhausted): exit 1 — launchd restarts after ThrottleInterval (>= 60 s).
#   - Startup budget per attempt: 5 minutes; retry delays capped at 30 s.
#   - EVERY dependency call (docker/compose/inspect, pg_isready/psql, alembic)
#     runs under a short per-call timeout, so a hung dependency cannot stall
#     the wrapper past the budget.
#
# Executables are resolved to ABSOLUTE paths and validated (launchd jobs do
# not inherit the interactive shell's PATH): an explicit ROLERADAR_*_BIN in
# the host env wins and is never silently substituted; otherwise the
# well-known locations on the owner's Apple Silicon Mac (Homebrew
# /opt/homebrew/bin) are tried before PATH. A missing required executable is
# a clear `blocked:` failure naming the variable to set.
#
# Configuration comes from an owner-readable env file OUTSIDE the checkout
# (default ~/.config/roleradar/host.env, mode 0600) so DB passwords and
# provider config never appear in LaunchAgent arguments, the checkout, or
# logs. Required vars: ROLERADAR_RELEASE_DIR, ROLERADAR_CONFIG,
# ROLERADAR_DATABASE_URL, EXPECTED_COMPOSE_PROJECT, EXPECTED_COMPOSE_CONTAINER,
# EXPECTED_COMPOSE_VOLUME, EXPECTED_COMPOSE_IMAGE, EXPECTED_DATABASE,
# EXPECTED_ALEMBIC_HEAD. Optional: ROLERADAR_WEB_PORT (8000),
# ROLERADAR_DOCKER_CONTEXT (desktop-linux),
# EXPECTED_VOLUME_DEST (/var/lib/postgresql/data),
# ROLERADAR_STARTUP_BUDGET_SECONDS (300), ROLERADAR_RETRY_DELAY_MAX_SECONDS (30),
# ROLERADAR_DOCKER_TIMEOUT_SECONDS (15), ROLERADAR_COMPOSE_TIMEOUT_SECONDS (30),
# ROLERADAR_DOCKER_START_TIMEOUT_SECONDS (60, with ROLERADAR_COMPOSE_UP_TIMEOUT_SECONDS
# as fallback), ROLERADAR_ALEMBIC_TIMEOUT_SECONDS (60), ROLERADAR_DB_TIMEOUT_SECONDS
# (15), ROLERADAR_LOG_MAX_BYTES (5 MiB),
# ROLERADAR_LOG_ROTATIONS (3), and the executable overrides ROLERADAR_UV_BIN,
# ROLERADAR_PYTHON_BIN, ROLERADAR_DOCKER_BIN, ROLERADAR_PSQL_BIN,
# ROLERADAR_PG_ISREADY_BIN, ROLERADAR_OPEN_BIN.
#
# Environment overrides for testing with stub commands and temp dirs:
# ROLERADAR_REPO_DIR, ROLERADAR_STATE_DIR, ROLERADAR_LOG_DIR, ROLERADAR_HOST_ENV.

set -euo pipefail

REPO_DIR="${ROLERADAR_REPO_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
STATE_DIR="${ROLERADAR_STATE_DIR:-$HOME/.config/roleradar}"
LOG_DIR="${ROLERADAR_LOG_DIR:-$HOME/Library/Logs/roleradar}"
HOST_ENV="${ROLERADAR_HOST_ENV:-$STATE_DIR/host.env}"

STATUS_FILE="$STATE_DIR/web.status"
PID_FILE="$STATE_DIR/web.pid"
CMD_FILE="$STATE_DIR/web.cmd"
RELEASE_FILE="$STATE_DIR/web.release"

mkdir -p "$STATE_DIR" "$LOG_DIR"
chmod 700 "$STATE_DIR" "$LOG_DIR" 2>/dev/null || true

# --- bounded bootstrap log ---------------------------------------------------
# Replace our own stdout/stderr with the rotator right away: launchd's
# StandardOutPath/ErrorPath files then receive nothing and ALL wrapper output
# (preflight + blocked reasons) is size-rotated like the server streams.
LOG_MAX="${ROLERADAR_LOG_MAX_BYTES:-$((5 * 1024 * 1024))}"
LOG_ROT="${ROLERADAR_LOG_ROTATIONS:-3}"
exec > >("$REPO_DIR/ops/log-rotate.sh" "$LOG_DIR/web-bootstrap.log" "$LOG_MAX" "$LOG_ROT") \
    2> >("$REPO_DIR/ops/log-rotate.sh" "$LOG_DIR/web-bootstrap.err.log" "$LOG_MAX" "$LOG_ROT")

log() {
    printf '%s web-wrapper: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >&2
}

blocked() {
    # Permanent preflight failure: record an actionable blocked status and
    # exit 0 so launchd (KeepAlive SuccessfulExit=false) does not restart in
    # this session. `ops/host.sh start` after repair clears the state.
    log "BLOCKED: $*"
    mkdir -p "$STATE_DIR"
    printf 'blocked: %s\n' "$*" > "$STATUS_FILE"
    exit 0
}

temp_fail() {
    # Temporary failure: non-zero exit asks launchd for a throttled restart.
    log "temporary failure (will be retried by launchd after the throttle): $*"
    mkdir -p "$STATE_DIR"
    printf 'temporary-failure: %s\n' "$*" > "$STATUS_FILE"
    exit 1
}

# --- load the private host env (outside the checkout; never logged) ----------
if [ ! -f "$HOST_ENV" ]; then
    blocked "missing host env $HOST_ENV (see docs/PRIVATE-HOSTING.md; owner prepares it outside the checkout)"
fi
# shellcheck disable=SC1090
set -a; source "$HOST_ENV"; set +a

PORT="${ROLERADAR_WEB_PORT:-8000}"
DOCKER_CONTEXT="${ROLERADAR_DOCKER_CONTEXT:-desktop-linux}"
VOLUME_DEST="${EXPECTED_VOLUME_DEST:-/var/lib/postgresql/data}"
BUDGET="${ROLERADAR_STARTUP_BUDGET_SECONDS:-300}"
RETRY_MAX="${ROLERADAR_RETRY_DELAY_MAX_SECONDS:-30}"
DOCKER_TIMEOUT="${ROLERADAR_DOCKER_TIMEOUT_SECONDS:-15}"
COMPOSE_TIMEOUT="${ROLERADAR_COMPOSE_TIMEOUT_SECONDS:-30}"
# ROLERADAR_DOCKER_START_TIMEOUT_SECONDS takes precedence; ROLERADAR_COMPOSE_UP_TIMEOUT_SECONDS
# is kept as a fallback for existing configurations (Codex review finding 4).
DOCKER_START_TIMEOUT="${ROLERADAR_DOCKER_START_TIMEOUT_SECONDS:-${ROLERADAR_COMPOSE_UP_TIMEOUT_SECONDS:-60}}"
ALEMBIC_TIMEOUT="${ROLERADAR_ALEMBIC_TIMEOUT_SECONDS:-60}"
DB_TIMEOUT="${ROLERADAR_DB_TIMEOUT_SECONDS:-15}"

for var in ROLERADAR_RELEASE_DIR ROLERADAR_CONFIG ROLERADAR_DATABASE_URL \
           EXPECTED_COMPOSE_PROJECT EXPECTED_COMPOSE_CONTAINER EXPECTED_COMPOSE_VOLUME \
           EXPECTED_COMPOSE_IMAGE EXPECTED_DATABASE EXPECTED_ALEMBIC_HEAD; do
    if [ -z "${!var:-}" ]; then
        blocked "host env $HOST_ENV does not define $var"
    fi
done

# --- absolute, validated executables (no interactive-PATH inheritance) ------
# The launchd plist gives the job an explicit PATH (Apple Silicon Homebrew
# first), but the wrapper does not rely on it: explicit ROLERADAR_*_BIN
# overrides in the host env are honored as-is (never silently substituted);
# otherwise well-known absolute locations on the owner's Apple Silicon Mac
# (Homebrew /opt/homebrew/bin) are tried before PATH.
export DOCKER_CONTEXT="$DOCKER_CONTEXT"

resolve_bin() {
    # resolve_bin <ENV_VAR> <name> [well-known dirs...] -> prints absolute path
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
    # Needs tomllib (3.11+): the release venv python first, then Homebrew.
    local v="${ROLERADAR_PYTHON_BIN:-}"
    if [ -n "$v" ]; then
        if [ -x "$v" ] && "$v" -c 'import tomllib' 2>/dev/null; then printf '%s' "$v"; return 0; fi
        return 1
    fi
    local cand
    for cand in "$ROLERADAR_RELEASE_DIR/.venv/bin/python" \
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
PG_ISREADY_BIN="$(resolve_bin ROLERADAR_PG_ISREADY_BIN pg_isready /opt/homebrew/bin /opt/homebrew/opt/libpq/bin /usr/local/bin)" || PG_ISREADY_BIN=""
OPEN_BIN="$(resolve_bin ROLERADAR_OPEN_BIN open /usr/bin /bin)" || OPEN_BIN=""
PYTHON_BIN="$(resolve_python)" || PYTHON_BIN=""

MISSING=""
need() { # need <label> <ROLERADAR_*_BIN var> <resolved-path>
    if [ -z "${3:-}" ] || [ ! -x "$3" ]; then MISSING="$MISSING $1(set $2 in $HOST_ENV)"; fi
}
need uv ROLERADAR_UV_BIN "$UV_BIN"
need python ROLERADAR_PYTHON_BIN "$PYTHON_BIN"
need docker ROLERADAR_DOCKER_BIN "$DOCKER_BIN"
need psql ROLERADAR_PSQL_BIN "$PSQL_BIN"
need pg_isready ROLERADAR_PG_ISREADY_BIN "$PG_ISREADY_BIN"
if [ -n "$MISSING" ]; then
    blocked "required executable(s) unavailable:$MISSING — install them (Homebrew on Apple Silicon: /opt/homebrew/bin; see docs/PRIVATE-HOSTING.md) or fix the ROLERADAR_*_BIN path in $HOST_ENV"
fi

# --- duplicate-start guard (exact managed identity, never a name match) ----
if [ -f "$PID_FILE" ] && [ -f "$CMD_FILE" ]; then
    old_pid="$(cat "$PID_FILE" 2>/dev/null || true)"
    if [ -n "$old_pid" ] && kill -0 "$old_pid" 2>/dev/null; then
        if ps -p "$old_pid" -o command= 2>/dev/null | grep -qF "$(cat "$CMD_FILE")"; then
            blocked "duplicate start refused: managed server pid $old_pid is already running"
        fi
    fi
fi

# --- occupied listener port (portable: no lsof required) --------------------
port_listening() {
    "$PYTHON_BIN" -c 'import socket,sys
s = socket.socket()
s.settimeout(1)
sys.exit(0 if s.connect_ex(("127.0.0.1", int(sys.argv[1]))) == 0 else 1)' "$1" 2>/dev/null
}
listener_pids() {
    local port="$1"
    if command -v lsof >/dev/null 2>&1; then
        lsof -nP -iTCP:"$port" -sTCP:LISTEN -t 2>/dev/null || true
    elif command -v ss >/dev/null 2>&1; then
        ss -ltnp 2>/dev/null | awk -v p=":$port" '$4 ~ p' | grep -oE 'pid=[0-9]+' | cut -d= -f2 | sort -u || true
    fi
}
occupied_by_other() {
    # The port is occupied unless we can prove every listener is our own
    # managed pid. When no pid tool exists, "unknown" counts as occupied
    # (conservative: refuse rather than compete).
    port_listening "$PORT" || return 1
    local pid known=0 any_other=0
    for pid in $(listener_pids "$PORT"); do
        known=1
        if [ ! -f "$PID_FILE" ] || [ "$pid" != "$(cat "$PID_FILE" 2>/dev/null || true)" ]; then
            any_other=1
        fi
    done
    if [ "$known" -eq 0 ]; then
        return 0
    fi
    [ "$any_other" -eq 1 ] && return 0
    return 1
}
if occupied_by_other; then
    blocked "port $PORT is already listened on by another process (pids: $(listener_pids "$PORT" | tr '\n' ' ')); refusing to start a competing deployment"
fi

# --- bounded dependency checks ------------------------------------------------
# Short per-call timeout that works on a stock macOS (no GNU `timeout`):
# run_with_timeout SECONDS CMD... — kills the command after SECONDS (output
# discarded); run_capture_with_timeout — same but echoes captured stdout.
run_with_timeout() {
    local secs="$1"
    shift
    "$@" >/dev/null 2>&1 &
    local pid=$!
    # the watcher (and its sleep child) must NOT inherit our stdout pipe —
    # an orphaned sleep holding the write end would block downstream readers
    ( sleep "$secs" && kill -KILL "$pid" 2>/dev/null ) </dev/null >/dev/null 2>&1 &
    local watcher=$!
    wait "$pid"
    local rc=$?
    kill -KILL "$watcher" 2>/dev/null || true
    wait "$watcher" 2>/dev/null || true
    return "$rc"
}
run_capture_with_timeout() {
    local secs="$1"
    shift
    local out pid watcher rc
    out="$(mktemp "${TMPDIR:-/tmp}/roleradar-cap.XXXXXX")"
    "$@" >"$out" 2>/dev/null &
    pid=$!
    ( sleep "$secs" && kill -KILL "$pid" 2>/dev/null ) </dev/null >/dev/null 2>&1 &
    watcher=$!
    wait "$pid"
    rc=$?
    kill -KILL "$watcher" 2>/dev/null || true
    wait "$watcher" 2>/dev/null || true
    cat "$out"
    rm -f "$out"
    return "$rc"
}

# Every docker command goes through dockerc so the EFFECTIVE context is the
# expected one for every call (image/volume inspect, compose, container
# inspect, engine info) — never a mix of default and expected contexts.
dockerc() {
    "$DOCKER_BIN" --context "$DOCKER_CONTEXT" "$@"
}

engine_ready() {
    run_with_timeout "$DOCKER_TIMEOUT" dockerc info
}

db_accepting() {
    run_with_timeout "$DB_TIMEOUT" env PGCONNECT_TIMEOUT=5 "$PG_ISREADY_BIN" -d "$(libpq_dsn)"
}

# libpq (psql/pg_isready) wants postgresql://; SQLAlchemy wants
# postgresql+psycopg://. Convert for the psql checks below.
libpq_dsn() {
    printf '%s' "${ROLERADAR_DATABASE_URL:-}" | sed 's|^postgresql+psycopg://|postgresql://|'
}

schema_head() {
    # Bounded alembic call; returns 1 on timeout/failure (temporary).
    local out
    out="$(cd "$ROLERADAR_RELEASE_DIR" && run_capture_with_timeout "$ALEMBIC_TIMEOUT" \
        env ROLERADAR_DATABASE_URL="$ROLERADAR_DATABASE_URL" \
        "$UV_BIN" run --no-sync alembic current)" || return 1
    printf '%s' "$out" | tail -1 | awk '{print $1}'
}

compose_container_state() {
    local raw
    raw="$(run_capture_with_timeout "$COMPOSE_TIMEOUT" \
        dockerc compose -p "$EXPECTED_COMPOSE_PROJECT" ps -a --format json)" || { echo unreadable; return; }
    printf '%s' "$raw" | "$PYTHON_BIN" -c '
import json, sys
try:
    rows = json.load(sys.stdin)
except Exception:
    print("unreadable"); raise SystemExit
if isinstance(rows, dict):
    rows = [rows]
want = sys.argv[1]
for r in rows:
    if isinstance(r, dict) and r.get("Name") == want:
        print(r.get("State", "unknown")); raise SystemExit
print("absent")
' "$EXPECTED_COMPOSE_CONTAINER" 2>/dev/null || echo unreadable
}

# Actual container identity, from a type-forced `docker inspect`:
#   inspect_db_container pick    -> "ok <Id> <running:true|false>" | "mismatch: <reason>"
#   inspect_db_container verify  -> "ok" | "mismatch: <reason>" (with
#     RR_EXPECT_ID set, the inspected Id must equal it and the container must
#     be running with effective loopback bindings)
# Verifies compose project AND service labels, the approved image, the
# approved volume mount at its destination, and loopback-only 5432 bindings —
# NetworkSettings.Ports when running, HostConfig.PortBindings when stopped.
inspect_db_container() {
    # the inspect JSON arrives in RR_INSPECT_JSON (stdin is reserved for this
    # heredoc); the expected id for verify mode in RR_EXPECT_ID
    RR_INSPECT_JSON="${RR_INSPECT_JSON:-}" RR_EXPECT_ID="${RR_EXPECT_ID:-}" \
    "$PYTHON_BIN" - "$1" "$EXPECTED_COMPOSE_IMAGE" "$EXPECTED_COMPOSE_VOLUME" "$VOLUME_DEST" "$EXPECTED_COMPOSE_PROJECT" <<'PY'
import json, os, re, sys
mode = sys.argv[1]
image, volume, dest, project = sys.argv[2:6]
expect_id = os.environ.get("RR_EXPECT_ID", "")
LOOPBACK = [{"HostIp": "127.0.0.1", "HostPort": "5432"}]
try:
    d = json.loads(os.environ["RR_INSPECT_JSON"])
except Exception:
    print("mismatch: container inspect output unreadable"); raise SystemExit
if not isinstance(d, dict):
    print("mismatch: container inspect output is not an object"); raise SystemExit

def bad(reason):
    print(f"mismatch: {reason}"); raise SystemExit

cid = d.get("Id") or ""
cfg = d.get("Config") or {}
labels = cfg.get("Labels") or {}
hostcfg = d.get("HostConfig") or {}
mounts = d.get("Mounts") or []
state = d.get("State") or {}
ports = ((d.get("NetworkSettings") or {}).get("Ports") or {})
if not isinstance(cid, str) or not re.fullmatch(r"[a-f0-9]{64}", cid):
    bad("container inspect output has no full container ID")
if cfg.get("Image") != image:
    bad(f"container image {cfg.get('Image')!r} != expected {image!r}")
if labels.get("com.docker.compose.project") != project:
    bad(f"compose project label {labels.get('com.docker.compose.project')!r} != expected {project!r}")
if labels.get("com.docker.compose.service") != "db":
    bad(f"compose service label {labels.get('com.docker.compose.service')!r} != expected 'db'")
if not any(
    isinstance(m, dict) and m.get("Type") == "volume"
    and m.get("Name") == volume and m.get("Destination") == dest
    for m in mounts
):
    bad(f"expected volume {volume!r} mounted at {dest!r} not found in the container's mounts")
running = state.get("Running") is True
if running:
    # effective published bindings of the running container
    bindings = ports.get("5432/tcp") or []
    if bindings != LOOPBACK:
        bad(f"effective published 5432 bindings {bindings!r} != loopback 127.0.0.1:5432 only")
else:
    # a stopped container reports its configured bindings in HostConfig
    pb = (hostcfg.get("PortBindings") or {}).get("5432/tcp") or []
    if pb != LOOPBACK:
        bad(f"configured 5432 port bindings {pb!r} != loopback 127.0.0.1:5432 only (HostConfig.PortBindings of the stopped container)")
if mode == "verify":
    if expect_id and cid != expect_id:
        bad(f"container id {cid!r} != approved inspected id {expect_id!r}")
    if not running:
        bad(f"container is not running (State.Running={state.get('Running')!r})")
    print("ok")
else:
    print(f"ok {cid} {'true' if running else 'false'}")
PY
}

dsn_targets_expected_db() {
    # The configured DSN must target the expected loopback database.
    "$PYTHON_BIN" - "$ROLERADAR_DATABASE_URL" "$EXPECTED_DATABASE" <<'PY'
import sys
from urllib.parse import urlsplit
u = urlsplit(sys.argv[1])
want = sys.argv[2]
db = (u.path or "").lstrip("/")
if (
    u.scheme in ("postgresql", "postgresql+psycopg")
    and u.hostname == "127.0.0.1"
    and (u.port or 5432) == 5432
    and db == want
):
    print("ok")
else:
    print(f"mismatch: DSN targets host={u.hostname} port={u.port} db={db!r}, expected 127.0.0.1:5432/{want}")
PY
}

attempt() {
    # One preflight attempt. Temporary failures return 1 (retry within the
    # budget); permanent failures call blocked() (exit 0, no restart).
    if ! engine_ready; then
        return 1
    fi
    # The effective Docker context must be the expected one, consistently,
    # for every command below (all go through dockerc).
    local ctx
    ctx="$(run_capture_with_timeout 5 dockerc context show || true)"
    if [ "$ctx" != "$DOCKER_CONTEXT" ]; then
        blocked "effective docker context '${ctx:-none}' != expected '$DOCKER_CONTEXT'; owner repair required"
    fi
    if ! run_with_timeout "$DOCKER_TIMEOUT" dockerc context inspect "$DOCKER_CONTEXT"; then
        blocked "docker context '$DOCKER_CONTEXT' does not exist; owner repair required"
    fi
    # The approved image and named volume must exist BEFORE anything is
    # started (never pull, never initialize a volume).
    if ! run_with_timeout "$DOCKER_TIMEOUT" dockerc image inspect "$EXPECTED_COMPOSE_IMAGE"; then
        blocked "expected image $EXPECTED_COMPOSE_IMAGE is absent; refusing to pull or substitute"
    fi
    if ! run_with_timeout "$DOCKER_TIMEOUT" dockerc volume inspect "$EXPECTED_COMPOSE_VOLUME"; then
        blocked "expected volume $EXPECTED_COMPOSE_VOLUME is absent; refusing to initialize a new volume"
    fi
    local state
    state="$(compose_container_state)"
    if [ "$state" = "unreadable" ]; then
        return 1
    fi
    if [ "$state" = "absent" ]; then
        # NEVER silently create or recreate a database container.
        blocked "expected container '$EXPECTED_COMPOSE_CONTAINER' is ABSENT in compose project '$EXPECTED_COMPOSE_PROJECT'; refusing to create or recreate a database container — owner repair required"
    fi
    # Compose's own view of the published binding — a NAME-based check, so it
    # runs BEFORE the approved container ID is picked below.
    local published
    published="$(run_capture_with_timeout "$COMPOSE_TIMEOUT" \
        dockerc compose -p "$EXPECTED_COMPOSE_PROJECT" port db 5432 || true)"
    if [ -n "$published" ] && ! printf '%s' "$published" | grep -q '^127\.0\.0\.1:5432$'; then
        blocked "db listener is not the expected loopback 127.0.0.1:5432 (compose port: $published); owner repair required"
    fi
    if [ "$state" = "running" ] && [ -z "$published" ]; then
        blocked "db listener is not the expected loopback 127.0.0.1:5432 (compose port: none); owner repair required"
    fi
    # Pick the approved container ID from ONE name-based, type-forced inspect
    # and verify the ACTUAL container identity (not just image/volume
    # existence): compose project AND service labels, approved image, approved
    # volume mount, loopback-only 5432 bindings (HostConfig.PortBindings of a
    # stopped container).
    local raw parsed cid running
    if ! raw="$(run_capture_with_timeout "$DOCKER_TIMEOUT" \
            dockerc inspect --type container "$EXPECTED_COMPOSE_CONTAINER" --format '{{json .}}')"; then
        return 1
    fi
    parsed="$(RR_INSPECT_JSON="$raw" inspect_db_container pick)" || true
    case "$parsed" in
        ok\ *)
            cid="${parsed#ok }"; cid="${cid%% *}"
            running="${parsed##* }"
            ;;
        *)
            blocked "actual container '$EXPECTED_COMPOSE_CONTAINER' failed identity verification: ${parsed:-unreadable}"
            ;;
    esac
    if [ "$running" != "true" ]; then
        # Start the EXACT immutable inspected container ID. NEVER `compose
        # up`: under config drift compose would stop and RECREATE the
        # container, silently replacing the approved database container with
        # a new disposable ID.
        if ! run_with_timeout "$DOCKER_START_TIMEOUT" dockerc start "$cid"; then
            return 1
        fi
    fi
    # From here on ONLY the approved ID is addressed — no discovery by name
    # after the approved ID is picked, no creation/recreation. Verify
    # afterwards: same ID, running, effective loopback bindings.
    local raw2 ident
    if ! raw2="$(run_capture_with_timeout "$DOCKER_TIMEOUT" \
            dockerc inspect --type container "$cid" --format '{{json .}}')"; then
        return 1
    fi
    ident="$(RR_INSPECT_JSON="$raw2" RR_EXPECT_ID="$cid" inspect_db_container verify)" || true
    if [ "$ident" != "ok" ]; then
        blocked "approved container $cid failed post-start verification: ${ident:-unreadable}"
    fi
    # The configured DSN must target the expected loopback database.
    local dsn_check
    dsn_check="$(dsn_targets_expected_db)"
    if [ "$dsn_check" != "ok" ]; then
        blocked "database identity: configured DSN is not the expected loopback database — $dsn_check"
    fi
    if ! db_accepting; then
        return 1
    fi
    # Real credential check (pg_isready alone proves nothing) PLUS database
    # identity: together with the DSN check above (client dials the loopback
    # 127.0.0.1:5432 published by the recorded container) and the container
    # inspect (only the expected container publishes that binding),
    # current_database() + inet_server_port() prove the EXPECTED database
    # answered — a different database with the same Alembic revision cannot
    # satisfy this preflight. (inet_server_addr is NOT used: Docker Desktop's
    # userland proxy makes it report the container bridge IP.)
    local db_ident
    if ! db_ident="$(run_capture_with_timeout "$DB_TIMEOUT" \
            env PGCONNECT_TIMEOUT=5 "$PSQL_BIN" "$(libpq_dsn)" -tA -v ON_ERROR_STOP=1 \
            -c "SELECT current_database() || '|' || inet_server_port()")"; then
        blocked "database credentials check failed for the expected database $EXPECTED_DATABASE; owner repair required (do not edit POSTGRES_PASSWORD in an initialized volume)"
    fi
    if [ "$db_ident" != "$EXPECTED_DATABASE|5432" ]; then
        blocked "database identity mismatch: connected to '$db_ident' but expected '$EXPECTED_DATABASE|5432' (the expected database on the recorded container's loopback 127.0.0.1:5432 listener); a different database with the same schema revision is NOT accepted"
    fi
    local head
    if ! head="$(schema_head)"; then
        return 1
    fi
    if [ -z "$head" ] || [ "$head" != "$EXPECTED_ALEMBIC_HEAD" ]; then
        blocked "schema revision mismatch: expected $EXPECTED_ALEMBIC_HEAD, got '${head:-none}'; owner repair required before serving"
    fi
    # Application config + built frontend must exist (private preflight in the
    # app re-checks the loopback DSN and bind).
    if [ ! -f "$ROLERADAR_CONFIG" ]; then
        blocked "application config $ROLERADAR_CONFIG is missing"
    fi
    if [ ! -f "$ROLERADAR_RELEASE_DIR/frontend/dist/index.html" ]; then
        blocked "built frontend missing at $ROLERADAR_RELEASE_DIR/frontend/dist; build it in the update step before starting"
    fi
    return 0
}

start_ts=$(date +%s)
docker_launched=0
while :; do
    if ! engine_ready && [ "$docker_launched" -eq 0 ] && [ -n "$OPEN_BIN" ]; then
        # Start Docker Desktop at owner login (its login setting is the
        # durable part); then wait for the expected context + engine.
        "$OPEN_BIN" -g -a "Docker" >/dev/null 2>&1 || true
        docker_launched=1
    fi
    if attempt; then
        break
    fi
    now=$(date +%s)
    remaining=$((BUDGET - (now - start_ts)))
    if [ "$remaining" -le 0 ]; then
        temp_fail "startup budget of ${BUDGET}s exhausted (docker/db not ready)"
    fi
    delay=$((RETRY_MAX < remaining ? RETRY_MAX : remaining))
    log "retrying in ${delay}s (budget ${BUDGET}s, per-attempt delay cap ${RETRY_MAX}s)"
    sleep "$delay"
done

# --- success: record managed identity, then exec the server ------------------
# Non-secret release id: package version + digest of the served frontend
# build (roleradar.release), so M09B can detect frontend updates even when
# the package version is unchanged.
release="$(cd "$ROLERADAR_RELEASE_DIR" && run_capture_with_timeout "$ALEMBIC_TIMEOUT" \
    "$UV_BIN" run --no-sync python -m roleradar.release --release-dir "$ROLERADAR_RELEASE_DIR")" \
    || release="unknown"
SERVE_CMD="$UV_BIN run --no-sync python -m roleradar --config $ROLERADAR_CONFIG serve --host 127.0.0.1 --port $PORT --static-dir $ROLERADAR_RELEASE_DIR/frontend/dist"
printf 'running (release %s)\n' "$release" > "$STATUS_FILE"
printf '%s\n' "$$" > "$PID_FILE"
printf '%s\n' "$SERVE_CMD" > "$CMD_FILE"
printf '%s\n' "$release" > "$RELEASE_FILE"
log "preflight OK; exec'ing server release=$release port=$PORT (signals reach the exec'd process)"

# Bounded, owner-only logs for BOTH server streams via the rotator (the active
# descriptor is really rotated). Preflight output went to the rotated
# bootstrap logs above.
exec > >("$REPO_DIR/ops/log-rotate.sh" "$LOG_DIR/web.log" "$LOG_MAX" "$LOG_ROT") \
    2> >("$REPO_DIR/ops/log-rotate.sh" "$LOG_DIR/web.err.log" "$LOG_MAX" "$LOG_ROT")

cd "$ROLERADAR_RELEASE_DIR"
exec "$UV_BIN" run --no-sync python -m roleradar --config "$ROLERADAR_CONFIG" serve \
    --host 127.0.0.1 --port "$PORT" --static-dir "$ROLERADAR_RELEASE_DIR/frontend/dist"
