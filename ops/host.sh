#!/usr/bin/env bash
# RoleRadar host control (M09A.2, ADR 0009) — one small entry point for the
# web LaunchAgent: start / stop / status / update (+ install / render / logs).
# The scheduler keeps its own explicit controls in ops/scheduler.sh
# (install/start/stop/status/logs/ensure-stopped/approve/revoke/remove).
#
#   ops/host.sh install     render the web plist DISARMED (RunAtLoad=false,
#                           KeepAlive=false) and register it — starts nothing
#   ops/host.sh start       explicit owner-approved arm: RunAtLoad=true +
#                           conditional KeepAlive, bootstrap (starts now and
#                           at every login); clears a previous blocked status
#   ops/host.sh stop        bootout (SIGTERM reaches the exec'd server) +
#                           re-render disarmed; a failed bootout or a still
#                           draining process is a FAILED stop (exit 1)
#   ops/host.sh status      launchd state, actual loopback listener, startup
#                           status, DB + schema preflight, sanitized Serve
#                           status; optional authorized HTTPS /ready probe
#                           (ROLERADAR_PROBE_HTTPS=1)
#   ops/host.sh update      staged, gated release update (see cmd_update)
#   ops/host.sh render [armed|disarmed] [out]   render the plist for review
#   ops/host.sh logs [N]    tail the bootstrap log (server logs: web.log*)
#
# Configuration: owner-readable env file OUTSIDE the checkout (default
# ~/.config/roleradar/host.env, mode 0600) — DB password and provider config
# never appear in LaunchAgent arguments, the checkout, or logs.
#
# Environment overrides (paths only): ROLERADAR_REPO_DIR, ROLERADAR_AGENT_DIR
# (default ~/Library/LaunchAgents), ROLERADAR_STATE_DIR (default
# ~/.config/roleradar), ROLERADAR_LOG_DIR (default ~/Library/Logs/roleradar),
# ROLERADAR_HOST_ENV. Tests drive this with temporary directories and stub
# launchctl/docker/tailscale commands (tests/test_m09a2_ops.py).

set -euo pipefail

LABEL="com.roleradar.web"
REPO_DIR="${ROLERADAR_REPO_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
AGENT_DIR="${ROLERADAR_AGENT_DIR:-$HOME/Library/LaunchAgents}"
STATE_DIR="${ROLERADAR_STATE_DIR:-$HOME/.config/roleradar}"
LOG_DIR="${ROLERADAR_LOG_DIR:-$HOME/Library/Logs/roleradar}"
HOST_ENV="${ROLERADAR_HOST_ENV:-$STATE_DIR/host.env}"
PLIST="$AGENT_DIR/$LABEL.plist"
TEMPLATE="$REPO_DIR/ops/$LABEL.plist"
UID_DOMAIN="gui/$(id -u)"

STATUS_FILE="$STATE_DIR/web.status"
PID_FILE="$STATE_DIR/web.pid"
BOOTSTRAP_LOG="$LOG_DIR/web-bootstrap.log"

load_host_env() {
    if [ -f "$HOST_ENV" ]; then
        # shellcheck disable=SC1090
        set -a; source "$HOST_ENV"; set +a
    fi
}

# Portable SHA-256 of a file (macOS `sha256 -q`, Linux `sha256sum`, ...).
file_sha256() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | awk '{print $1}'
    elif command -v sha256 >/dev/null 2>&1; then
        sha256 -q "$1"
    elif command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$1" | awk '{print $1}'
    else
        python3 -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$1"
    fi
}

# Portable "is something listening on 127.0.0.1:PORT" check (no lsof needed).
port_listening() {
    python3 -c 'import socket,sys
s = socket.socket()
s.settimeout(1)
sys.exit(0 if s.connect_ex(("127.0.0.1", int(sys.argv[1]))) == 0 else 1)' "$1" 2>/dev/null
}

# Best-effort listener PIDs for a port (lsof on macOS, ss on Linux); empty when
# neither tool exists — callers must treat empty as "unknown", not "none".
listener_pids() {
    local port="$1"
    if command -v lsof >/dev/null 2>&1; then
        lsof -nP -iTCP:"$port" -sTCP:LISTEN -t 2>/dev/null || true
    elif command -v ss >/dev/null 2>&1; then
        ss -ltnp 2>/dev/null | awk -v p=":$port" '$4 ~ p' | grep -oE 'pid=[0-9]+' | cut -d= -f2 | sort -u || true
    fi
}

required_host_vars() {
    local var
    for var in ROLERADAR_RELEASE_DIR ROLERADAR_CONFIG ROLERADAR_DATABASE_URL \
               EXPECTED_COMPOSE_PROJECT EXPECTED_COMPOSE_CONTAINER EXPECTED_COMPOSE_VOLUME \
               EXPECTED_COMPOSE_IMAGE EXPECTED_DATABASE EXPECTED_ALEMBIC_HEAD; do
        if [ -z "${!var:-}" ]; then
            echo "error: $HOST_ENV does not define $var" >&2
            return 1
        fi
    done
}

job_loaded() {
    launchctl list "$LABEL" >/dev/null 2>&1
}

web_pids() {
    # Exact managed identity only — never a broad name match.
    if [ -f "$PID_FILE" ]; then
        local pid
        pid="$(cat "$PID_FILE" 2>/dev/null || true)"
        if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
            echo "$pid"
        fi
    fi
}

render_plist() {
    # render_plist <armed|disarmed> [outfile]
    local mode="${1:-disarmed}"
    local out="${2:-$PLIST}"
    local run_at_load keep_alive
    if [ "$mode" = "armed" ]; then
        run_at_load="<true/>"
        keep_alive='<dict><key>SuccessfulExit</key><false/></dict>'
    else
        run_at_load="<false/>"
        keep_alive="<false/>"
    fi
    sed -e "s|__REPO_DIR__|$REPO_DIR|g" \
        -e "s|__AGENT_DIR__|$AGENT_DIR|g" \
        -e "s|__STATE_DIR__|$STATE_DIR|g" \
        -e "s|__LOG_DIR__|$LOG_DIR|g" \
        -e "s|__HOST_ENV__|$HOST_ENV|g" \
        -e "s|<__RUN_AT_LOAD__/>|$run_at_load|g" \
        -e "s|<__KEEP_ALIVE__/>|$keep_alive|g" \
        "$TEMPLATE" > "$out"
}

cmd_render() {
    local mode="${1:-disarmed}"
    local out="${2:-/dev/stdout}"
    render_plist "$mode" "$out"
    if [ "$out" != "/dev/stdout" ]; then
        echo "render: wrote $out ($mode)"
    fi
}

cmd_install() {
    mkdir -p "$AGENT_DIR" "$STATE_DIR" "$LOG_DIR"
    chmod 700 "$STATE_DIR" "$LOG_DIR" 2>/dev/null || true
    # Register DISARMED: RunAtLoad=false and KeepAlive=false — installation
    # never starts the web process and never arms a restart condition.
    render_plist disarmed "$PLIST"
    if job_loaded; then
        launchctl bootout "$UID_DOMAIN/$LABEL" >/dev/null 2>&1 || true
    fi
    launchctl bootstrap "$UID_DOMAIN" "$PLIST"
    echo "install: registered $LABEL disarmed (RunAtLoad=false, KeepAlive=false — NOT started)"
    echo "install: plist: $PLIST"
    echo "next: ops/host.sh start   (explicit, owner-approved arm + start)"
}

cmd_start() {
    load_host_env
    if ! required_host_vars; then
        echo "error: prepare $HOST_ENV first (see docs/PRIVATE-HOSTING.md); refusing to arm" >&2
        exit 1
    fi
    mkdir -p "$AGENT_DIR" "$STATE_DIR" "$LOG_DIR"
    # An explicit start after repair clears a previous blocked status.
    if [ -f "$STATUS_FILE" ] && grep -q '^blocked:' "$STATUS_FILE"; then
        echo "start: clearing previous blocked status ($(cat "$STATUS_FILE"))"
        rm -f "$STATUS_FILE"
    fi
    if [ -n "$(web_pids)" ]; then
        echo "start: refused — managed web server already running (pid $(web_pids | tr '\n' ' '))" >&2
        exit 1
    fi
    render_plist armed "$PLIST"
    if job_loaded; then
        launchctl bootout "$UID_DOMAIN/$LABEL" >/dev/null 2>&1 || true
    fi
    launchctl bootstrap "$UID_DOMAIN" "$PLIST"
    echo "start: $LABEL armed and started (RunAtLoad=true, conditional KeepAlive, ThrottleInterval=60)"
    echo "start: check: ops/host.sh status"
}

cmd_stop() {
    # bootout sends SIGTERM (the wrapper exec'd the server, so the signal
    # reaches it) AND removes the restart condition; then re-render disarmed
    # so the job stays off across logout, reboot and crashes.
    local grace="${ROLERADAR_STOP_GRACE_SECONDS:-30}"
    local bootout_failed=0
    if job_loaded; then
        launchctl bootout "$UID_DOMAIN/$LABEL" >/dev/null 2>&1 || bootout_failed=1
    fi
    local i pids
    for i in $(seq 1 "$grace"); do
        pids="$(web_pids)"
        [ -z "$pids" ] && break
        sleep 1
    done
    pids="$(web_pids)"
    if [ -f "$PLIST" ]; then
        render_plist disarmed "$PLIST"
    fi
    if [ "$bootout_failed" -ne 0 ] || [ -n "$pids" ]; then
        echo "stop: FAILED — bootout_failed=$bootout_failed, still draining pids: ${pids:-none}; check: ops/host.sh status" >&2
        exit 1
    fi
    printf 'stopped\n' > "$STATUS_FILE"
    rm -f "$PID_FILE"
    echo "stop: $LABEL stopped and disarmed (SIGTERM; RunAtLoad=false, KeepAlive=false)"
}

serve_status_sanitized() {
    # Sanitized Tailscale Serve status: booleans/counts only — never the
    # hostname, never policy content. Does not rewrite policy or enable Serve.
    if ! command -v tailscale >/dev/null 2>&1; then
        echo "serve: tailscale CLI unavailable"
        return 0
    fi
    tailscale serve status --json 2>/dev/null | python3 -c '
import json, sys
try:
    data = json.load(sys.stdin)
except Exception:
    print("serve: status unreadable (tailscale disconnected?)")
    raise SystemExit
web = data.get("Web") or {}
targets = sorted({str(v.get("Proxy", "")) for v in web.values()})
funnel = any(bool(v.get("Funnel")) for v in web.values())
print(f"serve: web_mappings={len(web)} targets={targets} funnel={funnel}")
' || echo "serve: status unavailable (tailscale disconnected?)"
}

probe_ready_local() {
    # Local loopback readiness probe for the update path. In `tailscale-serve`
    # mode the private boundary (correctly) rejects a bare loopback request, so
    # the trusted local probe supplies the configured boundary assertions
    # (Host = private authority, Tailscale-User-Login = owner login, read from
    # the app config, kept in a 0600 temp file, never printed or logged) — the
    # endpoint itself is NOT weakened. In local mode no extra headers are sent.
    local url="$1"
    local cfg="${ROLERADAR_CONFIG:-}"
    local hdr
    hdr="$(mktemp "${TMPDIR:-/tmp}/roleradar-probe-headers.XXXXXX")"
    chmod 600 "$hdr"
    if [ -n "$cfg" ] && [ -f "$cfg" ]; then
        python3 - "$cfg" "$hdr" <<'PY'
import sys, tomllib
from urllib.parse import urlsplit
try:
    raw = tomllib.load(open(sys.argv[1], "rb"))
except Exception:
    raise SystemExit
api = raw.get("api", {})
if (
    api.get("deployment_mode") == "tailscale-serve"
    and api.get("private_origin")
    and api.get("tailscale_owner_login")
):
    authority = urlsplit(api["private_origin"]).hostname or ""
    with open(sys.argv[2], "w") as fh:
        fh.write(f'header = "Host: {authority}"\n')
        fh.write(f'header = "Tailscale-User-Login: {api["tailscale_owner_login"]}"\n')
PY
    fi
    if [ -s "$hdr" ]; then
        curl -s -o /dev/null -w '%{http_code}' --max-time 2 -K "$hdr" "$url" 2>/dev/null || true
    else
        curl -s -o /dev/null -w '%{http_code}' --max-time 2 "$url" 2>/dev/null || true
    fi
    rm -f "$hdr"
}

https_ready_probe() {
    # Optional authorized HTTPS health route (opt-in per run). Reads the
    # origin from the app config; prints only the HTTP code + coarse status.
    load_host_env
    local origin
    origin="$(python3 -c '
import sys, tomllib
with open(sys.argv[1], "rb") as fh:
    raw = tomllib.load(fh)
api = raw.get("api", {})
print(api.get("private_origin", ""))
' "${ROLERADAR_CONFIG:-}" 2>/dev/null || true)"
    if [ -z "$origin" ]; then
        echo "https: no private_origin configured (local mode) — nothing to probe"
        return 0
    fi
    python3 - "$origin" <<'PY'
import json, sys, urllib.request
origin = sys.argv[1]
try:
    with urllib.request.urlopen(origin + "/ready", timeout=5) as resp:
        body = json.loads(resp.read().decode())
        print(f"https: /ready -> {resp.status} {body.get('status')} release={body.get('release')}")
except Exception as exc:
    print(f"https: /ready unreachable ({type(exc).__name__}) — web readiness is separate from tailnet reachability")
PY
}

cmd_status() {
    load_host_env
    local port="${ROLERADAR_WEB_PORT:-8000}"
    echo "== launchd =="
    if job_loaded; then
        launchctl list "$LABEL" || true
    else
        echo "status: $LABEL is not registered (run 'ops/host.sh install' to register disarmed)"
    fi
    if [ -f "$PLIST" ]; then
        local ral ka
        ral="$(grep -A1 '<key>RunAtLoad</key>' "$PLIST" | tail -1 | sed -e 's/.*<\(true\|false\)\/>.*/\1/')"
        if grep -q '<key>SuccessfulExit</key>' "$PLIST"; then
            ka="armed(SuccessfulExit=false)"
        else
            ka="$(grep -A1 '<key>KeepAlive</key>' "$PLIST" | tail -1 | sed -e 's/.*<\(true\|false\)\/>.*/\1/')"
        fi
        echo "status: rendered plist RunAtLoad=$ral KeepAlive=$ka (armed only after explicit start)"
    fi
    echo "== listener =="
    if port_listening "$port"; then
        local pids
        pids="$(listener_pids "$port")"
        if [ -n "$pids" ]; then
            echo "status: LISTENING on 127.0.0.1:$port (pids: $(echo "$pids" | tr '\n' ' '))"
        else
            echo "status: LISTENING on 127.0.0.1:$port (pid unknown: no lsof/ss)"
        fi
    else
        echo "status: nothing listening on 127.0.0.1:$port"
    fi
    echo "== startup status =="
    if [ -f "$STATUS_FILE" ]; then
        echo "status: $(cat "$STATUS_FILE")"
    else
        echo "status: no startup status recorded yet"
    fi
    if [ -f "$STATE_DIR/web.release" ]; then
        echo "status: managed release: $(cat "$STATE_DIR/web.release")"
    fi
    if [ -f "$BOOTSTRAP_LOG" ]; then
        echo "bootstrap log tail ($BOOTSTRAP_LOG):"
        tail -n 5 "$BOOTSTRAP_LOG" | sed 's/^/  /'
    fi
    echo "== database preflight =="
    # libpq wants postgresql://; the env DSN may carry the SQLAlchemy driver.
    local libpq
    libpq="$(printf '%s' "${ROLERADAR_DATABASE_URL:-}" | sed 's|^postgresql+psycopg://|postgresql://|')"
    if required_host_vars 2>/dev/null; then
        if PGCONNECT_TIMEOUT=5 pg_isready -d "$libpq" >/dev/null 2>&1; then
            echo "status: db accepting connections on the configured loopback DSN"
        else
            echo "status: db NOT accepting connections yet"
        fi
        if PGCONNECT_TIMEOUT=5 psql "$libpq" -v ON_ERROR_STOP=1 -c 'SELECT 1' >/dev/null 2>&1; then
            echo "status: app credentials verified (SELECT 1 ok)"
        else
            echo "status: app credentials check FAILED (or db unreachable)"
        fi
        local head
        head="$(cd "$ROLERADAR_RELEASE_DIR" && ROLERADAR_DATABASE_URL="$ROLERADAR_DATABASE_URL" \
            uv run --no-sync alembic current 2>/dev/null | tail -1 | awk '{print $1}')"
        echo "status: alembic current='${head:-none}' expected='$EXPECTED_ALEMBIC_HEAD'"
    else
        echo "status: host env incomplete ($HOST_ENV) — db preflight skipped"
    fi
    echo "== tailscale serve (sanitized) =="
    serve_status_sanitized
    if [ "${ROLERADAR_PROBE_HTTPS:-0}" = "1" ]; then
        echo "== authorized HTTPS probe =="
        https_ready_probe
    fi
    echo "note: web readiness, tailnet reachability and scheduler readiness are separate facts;"
    echo "      scheduler: ops/scheduler.sh status (separate authorization)"
}

cmd_logs() {
    local n="${1:-50}"
    for f in "$BOOTSTRAP_LOG" "$LOG_DIR/web.log" "$LOG_DIR/web.err.log"; do
        if [ -f "$f" ]; then
            echo "== $f (last $n) =="
            tail -n "$n" "$f"
        fi
    done
    [ -f "$BOOTSTRAP_LOG" ] || echo "logs: no log files yet under $LOG_DIR"
}

# ---------------------------------------------------------------------------
# Staged update (gated; stops at the first failed check and leaves serving
# and acquisition STOPPED on any failure)
# ---------------------------------------------------------------------------
cmd_update() {
    local new_release="" allow_serve_off=0 allow_no_backup=0 resume_scheduler=0
    while [ $# -gt 0 ]; do
        case "$1" in
            --release) new_release="${2:?--release needs a path}"; shift 2 ;;
            --allow-serve-off) allow_serve_off=1; shift ;;
            --allow-no-backup) allow_no_backup=1; shift ;;
            --resume-scheduler) resume_scheduler=1; shift ;;
            *) echo "update: unknown arg $1" >&2; exit 2 ;;
        esac
    done
    if [ -z "$new_release" ]; then
        echo "usage: ops/host.sh update --release DIR [--allow-serve-off] [--allow-no-backup] [--resume-scheduler]" >&2
        exit 2
    fi
    new_release="$(cd "$new_release" && pwd)"
    if [ ! -f "$new_release/pyproject.toml" ] || [ ! -d "$new_release/roleradar" ]; then
        echo "update: $new_release is not a RoleRadar release checkout" >&2
        exit 2
    fi
    load_host_env
    required_host_vars || exit 2
    local port="${ROLERADAR_WEB_PORT:-8000}"
    local old_release_dir="$ROLERADAR_RELEASE_DIR"

    step() { echo; echo "== update: $* =="; }
    die() { echo "update: FAILED — $*" >&2; echo "update: serving and acquisition are left STOPPED; original database untouched" >&2; exit 1; }

    step "record releases and alembic heads"
    local old_release new_release_ver old_head new_head actual_head
    old_release="$(python3 -c 'import tomllib,sys; print(tomllib.load(open(sys.argv[1],"rb"))["project"]["version"])' "$old_release_dir/pyproject.toml" 2>/dev/null || echo unknown)"
    new_release_ver="$(python3 -c 'import tomllib,sys; print(tomllib.load(open(sys.argv[1],"rb"))["project"]["version"])' "$new_release/pyproject.toml")"
    actual_head="$(cd "$old_release_dir" && ROLERADAR_DATABASE_URL="$ROLERADAR_DATABASE_URL" uv run --no-sync alembic current 2>/dev/null | tail -1 | awk '{print $1}')"
    new_head="$(cd "$new_release" && ROLERADAR_DATABASE_URL="$ROLERADAR_DATABASE_URL" uv run --no-sync alembic heads 2>/dev/null | tail -1 | awk '{print $1}')"
    echo "old release: $old_release ($old_release_dir)"
    echo "new release: $new_release_ver ($new_release)"
    echo "alembic current (actual): ${actual_head:-none}  expected: $EXPECTED_ALEMBIC_HEAD  new heads: ${new_head:-none}"
    [ "$actual_head" = "$EXPECTED_ALEMBIC_HEAD" ] || die "actual alembic head does not match the recorded expected head; record and repair first"
    [ -n "$new_head" ] || die "cannot read the new release's alembic heads"

    step "prepare the staged release BEFORE downtime (locked deps + frontend build)"
    local marker="$new_release/.m09a2-prepared"
    local lock_hash
    lock_hash="$(file_sha256 "$new_release/uv.lock")"
    if [ -f "$marker" ] && [ "$(cat "$marker")" = "$lock_hash" ] && [ -f "$new_release/frontend/dist/index.html" ]; then
        echo "release already prepared (marker matches uv.lock and dist exists)"
    else
        (cd "$new_release" && uv sync --locked) || die "uv sync --locked failed in the staged release"
        (cd "$new_release/frontend" && npm ci && npm run build) || die "frontend build failed in the staged release"
        printf '%s\n' "$lock_hash" > "$marker"
    fi
    [ -f "$new_release/frontend/dist/index.html" ] || die "staged release has no built frontend"

    step "quiesce: both jobs disarmed and no manual writers"
    "$REPO_DIR/ops/scheduler.sh" ensure-stopped || die "scheduler not quiescent (run ops/scheduler.sh stop)"
    if job_loaded; then
        launchctl bootout "$UID_DOMAIN/$LABEL" >/dev/null 2>&1 || true
    fi
    local i pids grace="${ROLERADAR_STOP_GRACE_SECONDS:-30}"
    for i in $(seq 1 "$grace"); do
        pids="$(web_pids)"
        [ -z "$pids" ] && break
        sleep 1
    done
    [ -z "$pids" ] || die "web server still draining (pids: $pids)"
    if pgrep -f "roleradar (ingest|schedule|retention|matches|reconcile|serve)" >/dev/null 2>&1; then
        die "a manual roleradar writer/server process is running (pids: $(pgrep -f 'roleradar (ingest|schedule|retention|matches|reconcile|serve)' | tr '\n' ' '))"
    fi
    render_plist disarmed "$PLIST" 2>/dev/null || true
    echo "quiesced: scheduler stopped, web job booted out, no manual writers"

    step "Serve maintenance (fails closed before touching data)"
    if command -v tailscale >/dev/null 2>&1; then
        local web_count
        web_count="$(tailscale serve status --json 2>/dev/null | python3 -c 'import json,sys
try: print(len(json.load(sys.stdin).get("Web") or {}))
except Exception: print(-1)')"
        if [ "$web_count" -gt 0 ]; then
            if [ "$allow_serve_off" -eq 1 ]; then
                tailscale serve --https=443 off >/dev/null 2>&1 || die "tailscale serve off failed"
                echo "Serve mapping taken down for maintenance"
            else
                die "a Serve mapping is active; re-run with --allow-serve-off (explicit owner approval for this update) or take it down manually"
            fi
        else
            echo "no active Serve web mapping (count=$web_count)"
        fi
    else
        echo "tailscale CLI unavailable; assuming no mapping — the app boundary still fails closed"
    fi

    step "backup (only with a recorded owner approval)"
    if [ -f "$STATE_DIR/backup-approval.json" ]; then
        "$REPO_DIR/ops/backup.sh" run --dest "$STATE_DIR/backups" || die "approved backup failed"
    elif [ "$allow_no_backup" -eq 1 ]; then
        echo "WARNING: proceeding WITHOUT a backup (--allow-no-backup given)"
    else
        die "no approved backup; run ops/backup.sh approve + run, or pass --allow-no-backup"
    fi

    step "apply reviewed migrations explicitly against the recorded database"
    (cd "$new_release" && ROLERADAR_DATABASE_URL="$ROLERADAR_DATABASE_URL" uv run --no-sync alembic upgrade head) \
        || die "alembic upgrade failed — data untouched by this step; serving stays stopped"
    local after_head
    after_head="$(cd "$new_release" && ROLERADAR_DATABASE_URL="$ROLERADAR_DATABASE_URL" uv run --no-sync alembic current 2>/dev/null | tail -1 | awk '{print $1}')"
    [ "$after_head" = "$new_head" ] || die "post-upgrade head '$after_head' != new head '$new_head'"
    echo "schema now at: $after_head"

    step "point the deployment at the prepared release and record the new expected head"
    # Scripted, printed edits of the owner's host env (outside the checkout):
    # the release switch AND the successfully verified new Alembic head, so the
    # wrapper's schema preflight accepts the migrated release after restart.
    if grep -q '^ROLERADAR_RELEASE_DIR=' "$HOST_ENV"; then
        sed -i.bak "s|^ROLERADAR_RELEASE_DIR=.*|ROLERADAR_RELEASE_DIR=\"$new_release\"|" "$HOST_ENV"
        rm -f "$HOST_ENV.bak"
    else
        printf 'ROLERADAR_RELEASE_DIR="%s"\n' "$new_release" >> "$HOST_ENV"
    fi
    if grep -q '^EXPECTED_ALEMBIC_HEAD=' "$HOST_ENV"; then
        sed -i.bak "s|^EXPECTED_ALEMBIC_HEAD=.*|EXPECTED_ALEMBIC_HEAD=\"$new_head\"|" "$HOST_ENV"
        rm -f "$HOST_ENV.bak"
    else
        printf 'EXPECTED_ALEMBIC_HEAD="%s"\n' "$new_head" >> "$HOST_ENV"
    fi
    chmod 600 "$HOST_ENV"
    echo "host env now: ROLERADAR_RELEASE_DIR=$new_release EXPECTED_ALEMBIC_HEAD=$new_head"

    step "local readiness check of the prepared release (bounded)"
    # Start the prepared release once on the configured loopback port, poll
    # /ready with a bounded loop, then stop the ACTUAL listener pid (precise
    # match on the port — never a broad name kill); fall back to the captured
    # background pid when no lsof/ss exists.
    (cd "$new_release" && exec env ROLERADAR_DATABASE_URL="$ROLERADAR_DATABASE_URL" \
        uv run --no-sync python -m roleradar --config "$ROLERADAR_CONFIG" serve \
        --host 127.0.0.1 --port "$port" --static-dir "$new_release/frontend/dist" \
        >/dev/null 2>&1) &
    local probe_bg=$!
    local ready_code="" listener_pid="" i
    for i in $(seq 1 30); do
        # trusted local probe: supplies the configured boundary assertions in
        # private mode (the endpoint itself is not weakened)
        ready_code="$(probe_ready_local "http://127.0.0.1:$port/ready")"
        listener_pid="$(listener_pids "$port" | head -1 || true)"
        if [ "$ready_code" = "200" ]; then
            break
        fi
        sleep 1
    done
    local stop_pid="${listener_pid:-$probe_bg}"
    if [ -n "$stop_pid" ]; then
        kill -TERM "$stop_pid" 2>/dev/null || true
        for i in $(seq 1 5); do
            kill -0 "$stop_pid" 2>/dev/null || break
            sleep 1
        done
        kill -KILL "$stop_pid" 2>/dev/null || true
    fi
    wait "$probe_bg" 2>/dev/null || true
    [ "$ready_code" = "200" ] || die "prepared release did not answer /ready 200 on 127.0.0.1:$port (got '${ready_code:-none}'); serving left stopped"
    echo "/ready answered 200 locally (probe stopped)"

    step "start ONE prepared release via the LaunchAgent"
    cmd_start

    step "confirm (optional authorized HTTPS probe)"
    if [ "${ROLERADAR_PROBE_HTTPS:-0}" = "1" ]; then
        https_ready_probe
    fi

    step "resume acquisition only explicitly"
    if [ "$resume_scheduler" -eq 1 ]; then
        "$REPO_DIR/ops/scheduler.sh" start || die "scheduler resume failed (approval re-verified by scheduler.sh)"
    else
        echo "scheduler left stopped; resume explicitly with: ops/scheduler.sh start (after its approval)"
    fi

    echo
    echo "update: complete — release $new_release_ver serving, schema $new_head, scheduler $([ "$resume_scheduler" -eq 1 ] && echo resumed || echo 'still stopped')"
}

case "${1:-}" in
    install) cmd_install ;;
    start) cmd_start ;;
    stop) cmd_stop ;;
    status) cmd_status ;;
    update) shift; cmd_update "$@" ;;
    render) cmd_render "${2:-disarmed}" "${3:-/dev/stdout}" ;;
    logs) cmd_logs "${2:-50}" ;;
    *)
        sed -n '2,28p' "$0" | sed 's/^# \{0,1\}//'
        exit 2
        ;;
esac
