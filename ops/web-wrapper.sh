#!/usr/bin/env bash
# RoleRadar web LaunchAgent wrapper (M09A.2, ADR 0009) — preflight, then exec.
#
# Runs as the `com.roleradar.web` launchd job. It NEVER starts provider work,
# never runs migrations, never pulls images and never initializes a volume:
# it verifies dependencies, refuses unsafe states, and then `exec`s the
# server so launchd signals reach the process directly. Server stdout/stderr
# are wired through ops/log-rotate.sh (bounded 5 MiB x 3 rotations per
# stream, owner-only files); preflight output goes to the launchd bootstrap
# log.
#
# Failure model (bounded, per the brief):
#   - PERMANENT preflight failure (missing config, unexpected volume/image,
#     invalid credentials, wrong migration head, occupied port, duplicate
#     start): record a `blocked: ...` status and exit 0 — with the plist's
#     KeepAlive {SuccessfulExit=false} launchd does NOT request a same-session
#     restart. An explicit restart after repair (`ops/host.sh start`) clears
#     the blocked state.
#   - TEMPORARY failure (Docker engine / DB not ready yet, startup budget
#     exhausted): exit 1 — launchd restarts after ThrottleInterval (>= 60 s).
#     If the dependency recovers within the per-attempt budget the wrapper
#     recovers automatically in the same attempt.
#   - Startup budget per attempt: 5 minutes; retry delays capped at 30 s.
#
# Configuration comes from an owner-readable env file OUTSIDE the checkout
# (default ~/.config/roleradar/host.env, mode 0600) so DB passwords and
# provider config never appear in LaunchAgent arguments, the checkout, or
# logs. Required vars: ROLERADAR_RELEASE_DIR, ROLERADAR_CONFIG,
# ROLERADAR_DATABASE_URL, EXPECTED_COMPOSE_PROJECT, EXPECTED_COMPOSE_CONTAINER,
# EXPECTED_COMPOSE_VOLUME, EXPECTED_COMPOSE_IMAGE, EXPECTED_DATABASE,
# EXPECTED_ALEMBIC_HEAD. Optional: ROLERADAR_WEB_PORT (8000),
# ROLERADAR_DOCKER_CONTEXT (desktop-linux),
# ROLERADAR_STARTUP_BUDGET_SECONDS (300), ROLERADAR_RETRY_DELAY_MAX_SECONDS (30).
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

mkdir -p "$STATE_DIR" "$LOG_DIR"
chmod 700 "$STATE_DIR" "$LOG_DIR" 2>/dev/null || true

# --- load the private host env (outside the checkout; never logged) --------
if [ ! -f "$HOST_ENV" ]; then
    blocked "missing host env $HOST_ENV (see docs/PRIVATE-HOSTING.md; owner prepares it outside the checkout)"
fi
# shellcheck disable=SC1090
set -a; source "$HOST_ENV"; set +a

PORT="${ROLERADAR_WEB_PORT:-8000}"
DOCKER_CONTEXT="${ROLERADAR_DOCKER_CONTEXT:-desktop-linux}"
BUDGET="${ROLERADAR_STARTUP_BUDGET_SECONDS:-300}"
RETRY_MAX="${ROLERADAR_RETRY_DELAY_MAX_SECONDS:-30}"

for var in ROLERADAR_RELEASE_DIR ROLERADAR_CONFIG ROLERADAR_DATABASE_URL \
           EXPECTED_COMPOSE_PROJECT EXPECTED_COMPOSE_CONTAINER EXPECTED_COMPOSE_VOLUME \
           EXPECTED_COMPOSE_IMAGE EXPECTED_DATABASE EXPECTED_ALEMBIC_HEAD; do
    if [ -z "${!var:-}" ]; then
        blocked "host env $HOST_ENV does not define $var"
    fi
done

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
    python3 -c 'import socket,sys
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

# --- bounded dependency startup ----------------------------------------------
# libpq (psql/pg_isready) wants postgresql://; SQLAlchemy wants
# postgresql+psycopg://. Convert for the psql checks below.
libpq_dsn() {
    printf '%s' "${ROLERADAR_DATABASE_URL:-}" | sed 's|^postgresql+psycopg://|postgresql://|'
}

# Short per-call timeout that works on a stock macOS (no GNU `timeout`):
# run_with_timeout SECONDS CMD... — kills the command after SECONDS.
run_with_timeout() {
    local secs="$1"
    shift
    "$@" >/dev/null 2>&1 &
    local pid=$!
    ( sleep "$secs" && kill -KILL "$pid" 2>/dev/null ) &
    local watcher=$!
    wait "$pid"
    local rc=$?
    kill -KILL "$watcher" 2>/dev/null || true
    wait "$watcher" 2>/dev/null || true
    return "$rc"
}

engine_ready() {
    run_with_timeout 10 docker --context "$DOCKER_CONTEXT" info
}

db_accepting() {
    PGCONNECT_TIMEOUT=5 pg_isready -d "$(libpq_dsn)" >/dev/null 2>&1
}

db_credentials_ok() {
    # pg_isready alone does not prove credentials; run a real query with the
    # app credentials (bounded connect timeout). Never log the DSN.
    PGCONNECT_TIMEOUT=5 psql "$(libpq_dsn)" -v ON_ERROR_STOP=1 -c 'SELECT 1' >/dev/null 2>&1
}

schema_head() {
    (cd "$ROLERADAR_RELEASE_DIR" && ROLERADAR_DATABASE_URL="$ROLERADAR_DATABASE_URL" \
        uv run --no-sync alembic current 2>/dev/null | tail -1 | awk '{print $1}') || true
}

compose_container_state() {
    docker compose -p "$EXPECTED_COMPOSE_PROJECT" ps -a --format json 2>/dev/null \
        | python3 -c '
import json, sys
try:
    rows = json.load(sys.stdin)
except Exception:
    print("unreadable"); raise SystemExit
if isinstance(rows, dict):
    rows = [rows]
want = sys.argv[1]
for r in rows:
    if r.get("Name") == want:
        print(r.get("State", "unknown")); raise SystemExit
print("absent")
' "$EXPECTED_COMPOSE_CONTAINER" 2>/dev/null || echo unreadable
}

attempt() {
    # One preflight attempt. Temporary failures return 1 (retry within the
    # budget); permanent failures call blocked() (exit 0, no restart).
    if ! engine_ready; then
        return 1
    fi
    # Compose project state: the approved image and named volume must exist
    # BEFORE anything is started (never pull, never initialize a volume).
    if ! docker image inspect "$EXPECTED_COMPOSE_IMAGE" >/dev/null 2>&1; then
        blocked "expected image $EXPECTED_COMPOSE_IMAGE is absent; refusing to pull or substitute"
    fi
    if ! docker volume inspect "$EXPECTED_COMPOSE_VOLUME" >/dev/null 2>&1; then
        blocked "expected volume $EXPECTED_COMPOSE_VOLUME is absent; refusing to initialize a new volume"
    fi
    local state
    state="$(compose_container_state)"
    if [ "$state" != "running" ]; then
        # Bring up ONLY the existing db service of the recorded project.
        if ! docker compose -p "$EXPECTED_COMPOSE_PROJECT" up -d db >/dev/null 2>&1; then
            return 1
        fi
        state="$(compose_container_state)"
        if [ "$state" != "running" ]; then
            return 1
        fi
    fi
    # Verify the ACTUAL published listener stays loopback-only.
    local published
    published="$(docker compose -p "$EXPECTED_COMPOSE_PROJECT" port db 5432 2>/dev/null || true)"
    if [ -z "$published" ] || ! printf '%s' "$published" | grep -q '^127\.0\.0\.1:5432$'; then
        blocked "db listener is not the expected loopback 127.0.0.1:5432 (got: ${published:-none}); owner repair required"
    fi
    if ! db_accepting; then
        return 1
    fi
    if ! db_credentials_ok; then
        blocked "database credentials check failed for the expected database $EXPECTED_DATABASE; owner repair required (do not edit POSTGRES_PASSWORD in an initialized volume)"
    fi
    local head
    head="$(schema_head)"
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
    if ! engine_ready && [ "$docker_launched" -eq 0 ] && command -v open >/dev/null 2>&1; then
        # Start Docker Desktop at owner login (its login setting is the
        # durable part); then wait for the expected context + engine.
        open -g -a "Docker" >/dev/null 2>&1 || true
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
release="$(python3 -c 'import tomllib,sys; print(tomllib.load(open(sys.argv[1],"rb"))["project"]["version"])' "$ROLERADAR_RELEASE_DIR/pyproject.toml" 2>/dev/null || echo unknown)"
SERVE_CMD="uv run --no-sync python -m roleradar --config $ROLERADAR_CONFIG serve --host 127.0.0.1 --port $PORT --static-dir $ROLERADAR_RELEASE_DIR/frontend/dist"
printf 'running (release %s)\n' "$release" > "$STATUS_FILE"
printf '%s\n' "$$" > "$PID_FILE"
printf '%s\n' "$SERVE_CMD" > "$CMD_FILE"
printf '%s\n' "$release" > "$RELEASE_FILE"
log "preflight OK; exec'ing server release=$release port=$PORT (signals reach the exec'd process)"

# Bounded, owner-only logs for BOTH streams via the rotator (the active
# descriptor is really rotated). Preflight output above went to the launchd
# bootstrap log.
exec > >("$REPO_DIR/ops/log-rotate.sh" "$LOG_DIR/web.log") \
    2> >("$REPO_DIR/ops/log-rotate.sh" "$LOG_DIR/web.err.log")

cd "$ROLERADAR_RELEASE_DIR"
exec uv run --no-sync python -m roleradar --config "$ROLERADAR_CONFIG" serve \
    --host 127.0.0.1 --port "$PORT" --static-dir "$ROLERADAR_RELEASE_DIR/frontend/dist"
