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
#   ops/host.sh stop        bootout (launchd SIGTERMs its own job; no PID from
#                           web.pid or a listener is ever signalled) + verify
#                           job unloaded, port drained, disarm persisted (both
#                           plist keys); any failure is a FAILED stop (exit 1)
#   ops/host.sh status      launchd state, actual loopback listener, startup
#                           status, DB + schema preflight, sanitized Serve
#                           status; optional authorized HTTPS /ready probe
#                           (ROLERADAR_PROBE_HTTPS=1)
#   ops/host.sh update      staged, gated release update (see cmd_update)
#   ops/host.sh render [armed|disarmed] [out]   render the plist for review
#   ops/host.sh logs [N]    tail the (bounded, rotated) logs
#
# Configuration: owner-readable env file OUTSIDE the checkout (default
# ~/.config/roleradar/host.env, mode 0600) — DB password and provider config
# never appear in LaunchAgent arguments, the checkout, or logs.
#
# Executables are resolved to absolute, validated paths (launchd jobs do not
# inherit the interactive shell's PATH): explicit ROLERADAR_*_BIN in the host
# env wins; otherwise well-known Apple Silicon locations (Homebrew
# /opt/homebrew/bin) before PATH. A missing required executable fails clearly.
#
# Environment overrides (paths only): ROLERADAR_REPO_DIR, ROLERADAR_AGENT_DIR
# (default ~/Library/LaunchAgents), ROLERADAR_STATE_DIR (default
# ~/.config/roleradar), ROLERADAR_LOG_DIR (default ~/Library/Logs/roleradar),
# ROLERADAR_HOST_ENV. Tests drive this with temporary
# directories and stub launchctl/docker/tailscale/open/uv/npm commands
# (tests/test_m09a2_ops.py, tests/test_m09a2_closeout.py).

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
BOOTSTRAP_ERR_LOG="$LOG_DIR/web-bootstrap.err.log"


load_host_env() {
    if [ -f "$HOST_ENV" ]; then
        # shellcheck disable=SC1090
        set -a; source "$HOST_ENV"; set +a
    fi
}

# --- absolute, validated executables -----------------------------------------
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

BINS_RESOLVED=0
resolve_bins() {
    [ "$BINS_RESOLVED" -eq 1 ] && return 0
    load_host_env
    LAUNCHCTL_BIN="$(resolve_bin ROLERADAR_LAUNCHCTL_BIN launchctl /bin /usr/bin /usr/sbin)" || LAUNCHCTL_BIN=""
    UV_BIN="$(resolve_bin ROLERADAR_UV_BIN uv /opt/homebrew/bin /usr/local/bin)" || UV_BIN=""
    DOCKER_BIN="$(resolve_bin ROLERADAR_DOCKER_BIN docker /opt/homebrew/bin /usr/local/bin /usr/bin)" || DOCKER_BIN=""
    TAILSCALE_BIN="$(resolve_bin ROLERADAR_TAILSCALE_BIN tailscale /opt/homebrew/bin /usr/local/bin /Applications/Tailscale.app/Contents/MacOS)" || TAILSCALE_BIN=""
    PSQL_BIN="$(resolve_bin ROLERADAR_PSQL_BIN psql /opt/homebrew/bin /opt/homebrew/opt/libpq/bin /usr/local/bin)" || PSQL_BIN=""
    PG_ISREADY_BIN="$(resolve_bin ROLERADAR_PG_ISREADY_BIN pg_isready /opt/homebrew/bin /opt/homebrew/opt/libpq/bin /usr/local/bin)" || PG_ISREADY_BIN=""
    CURL_BIN="$(resolve_bin ROLERADAR_CURL_BIN curl /usr/bin /bin)" || CURL_BIN=""
    PYTHON_BIN="$(resolve_python)" || PYTHON_BIN=""
    if [ -n "${ROLERADAR_DATABASE_URL:-}" ]; then
        export DOCKER_CONTEXT="${ROLERADAR_DOCKER_CONTEXT:-desktop-linux}"
    fi
    BINS_RESOLVED=1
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
        "$PYTHON_BIN" -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$1"
    fi
}

# Short per-call timeout (stock macOS has no GNU `timeout`).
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

# Portable "is something listening on 127.0.0.1:PORT" check (no lsof needed).
port_listening() {
    "$PYTHON_BIN" -c 'import socket,sys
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

# Verified RoleRadar writer/server processes for the update quiescence gate.
# Same token-verified, executable-anchored rules as ops/scheduler.sh (Codex
# PR #38 P1/P2): argv[0] must be a Python interpreter or the uv wrapper;
# scanning forward from it, only interpreter options may precede
# `-m roleradar` (or the console-script path ending in `roleradar`); after
# global options (only --config takes a value) the subcommand must be
# EXACTLY one writer subcommand. The released entry points place --config
# before the subcommand, which the old
# `pgrep -f "roleradar (ingest|…|serve)"` substring missed. The scan command
# is injectable (ROLERADAR_PS_BIN) so tests never see real processes.
roleradar_writer_pids() {
    "${ROLERADAR_PS_BIN:-ps}" -eo pid=,command= 2>/dev/null | awk '
        function basename(s) { sub(/^.*\//, "", s); return s }
        {
            pid = $1
            exe = tolower(basename($2))
            if (exe !~ /^(python[0-9.]*|uv)$/) next
            i = 3
            if (exe == "uv") {
                if ($i != "run") next
                i++
                while (i <= NF && $i ~ /^--/) i++
                if (i > NF || tolower(basename($i)) !~ /^python[0-9.]*$/) next
                i++
            }
            cli = 0
            while (i <= NF) {
                t = $i
                if (t == "-m") {
                    if (i < NF && $(i + 1) == "roleradar") cli = i + 1
                    break
                }
                if (t == "-c") break
                if (t ~ /^-/) {
                    if (t == "-W" || t == "-X" || t == "--check-hash-based-pycs") i++
                    i++
                    continue
                }
                if (basename(t) == "roleradar") cli = i
                break
            }
            if (cli == 0) next
            j = cli + 1
            while (j <= NF && $j ~ /^--/) {
                if ($j == "--config") j += 2; else j++
            }
            if (j <= NF && $j ~ /^(ingest|schedule|retention|matches|reconcile-matches|serve)$/) print pid
        }'
}

# --- process-tree ownership (update readiness probe) --------------------------
ppid_of() {
    ps -o ppid= -p "$1" 2>/dev/null | tr -d '[:space:]'
}
pid_is_own_tree() {
    # pid_is_own_tree <pid> <root>: true when pid is root or a descendant of it
    local root="$2" cur="$1" guard=0
    while [ -n "$cur" ] && [ "$cur" != "0" ] && [ "$guard" -lt 50 ]; do
        [ "$cur" = "$root" ] && return 0
        cur="$(ppid_of "$cur")"
        guard=$((guard + 1))
    done
    return 1
}
descendants_of() {
    # all pids whose ancestry includes root (root included)
    ps -eo pid=,ppid= 2>/dev/null | awk -v r="$1" '
        { pid[$1] = $2 }
        END {
            for (p in pid) {
                cur = p; g = 0
                while (cur != "" && cur != "0" && g++ < 50) {
                    if (cur == r) { print p; break }
                    cur = pid[cur]
                }
            }
        }'
}
kill_tree() {
    # kill_tree <TERM|KILL> <root>: signal root and its descendants only —
    # never a broad name match, never an unrelated listener.
    local sig="$1" root="$2" pids
    pids="$(descendants_of "$root" | sort -rn)"
    if [ -n "$pids" ]; then
        # shellcheck disable=SC2086
        kill -"$sig" $pids 2>/dev/null || true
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

require_bins() {
    # require_bins <label:path>... — fail clearly when a required executable is
    # unavailable (explicit owner override or well-known location).
    resolve_bins
    local missing="" spec label path
    for spec in "$@"; do
        label="${spec%%:*}"
        path="${spec#*:}"
        if [ -z "$path" ] || [ ! -x "$path" ]; then
            missing="$missing $label(${path:-unset})"
        fi
    done
    if [ -n "$missing" ]; then
        echo "error: required executable(s) unavailable:$missing — install them (Homebrew on Apple Silicon: /opt/homebrew/bin; see docs/PRIVATE-HOSTING.md) or set the matching ROLERADAR_*_BIN in $HOST_ENV" >&2
        return 1
    fi
}

job_state() {
    # job_state -> "loaded" | "unloaded" | "unknown".
    # `launchctl list LABEL` exits 0 when the label is registered and 113 when
    # it is not found; ANY OTHER nonzero (or a watchdog kill) is UNKNOWN and is
    # never treated as safely unloaded.
    local rc=0
    run_with_timeout 30 "$LAUNCHCTL_BIN" list "$LABEL" >/dev/null 2>&1 || rc=$?
    if [ "$rc" -eq 0 ]; then
        echo loaded
    elif [ "$rc" -eq 113 ]; then
        echo unloaded
    else
        echo unknown
    fi
}

web_pids() {
    # Exact managed identity only — never a broad name match.
    if [ -f "$PID_FILE" ]; then
        local pid
        pid="$(cat "$PID_FILE" 2>/dev/null || true)"
        if [[ "$pid" =~ ^[1-9][0-9]*$ ]] && kill -0 "$pid" 2>/dev/null; then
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
    resolve_bins
    require_bins "launchctl:$LAUNCHCTL_BIN" || exit 1
    mkdir -p "$AGENT_DIR" "$STATE_DIR" "$LOG_DIR"
    chmod 700 "$STATE_DIR" "$LOG_DIR" 2>/dev/null || true
    # Register DISARMED: RunAtLoad=false and KeepAlive=false — installation
    # never starts the web process and never arms a restart condition.
    render_plist disarmed "$PLIST"
    case "$(job_state)" in
        loaded)
            run_with_timeout 30 "$LAUNCHCTL_BIN" bootout "$UID_DOMAIN/$LABEL" >/dev/null 2>&1 \
                || { echo "install: FAILED — bootout of the already-loaded $LABEL failed; state unknown" >&2; exit 1; }
            ;;
        unknown)
            echo "install: FAILED — launchctl state for $LABEL is unknown (list exited nonzero, not 113); refusing to touch it" >&2
            exit 1
            ;;
    esac
    run_with_timeout 30 "$LAUNCHCTL_BIN" bootstrap "$UID_DOMAIN" "$PLIST" \
        || { echo "install: FAILED — bootstrap of $LABEL failed" >&2; exit 1; }
    echo "install: registered $LABEL disarmed (RunAtLoad=false, KeepAlive=false — NOT started)"
    echo "install: plist: $PLIST"
    echo "next: ops/host.sh start   (explicit, owner-approved arm + start)"
}

cmd_start() {
    # Returns 1 (never exits) so the update path can run its post-failure
    # stop; the top-level dispatch turns a nonzero return into exit 1.
    resolve_bins
    load_host_env
    if ! required_host_vars; then
        echo "error: prepare $HOST_ENV first (see docs/PRIVATE-HOSTING.md); refusing to arm" >&2
        return 1
    fi
    require_bins "launchctl:$LAUNCHCTL_BIN" || return 1
    mkdir -p "$AGENT_DIR" "$STATE_DIR" "$LOG_DIR"
    # An explicit start after repair clears a previous blocked status.
    if [ -f "$STATUS_FILE" ] && grep -q '^blocked:' "$STATUS_FILE"; then
        echo "start: clearing previous blocked status ($(cat "$STATUS_FILE"))"
        rm -f "$STATUS_FILE"
    fi
    if [ -n "$(web_pids)" ]; then
        echo "start: refused — managed web server already running (pid $(web_pids | tr '\n' ' '))" >&2
        return 1
    fi
    render_plist armed "$PLIST"
    local st
    st="$(job_state)"
    if [ "$st" != "unloaded" ]; then
        if ! run_with_timeout 30 "$LAUNCHCTL_BIN" bootout "$UID_DOMAIN/$LABEL" >/dev/null 2>&1; then
            echo "start: FAILED — bootout of the already-loaded $LABEL failed; its state is unknown, refusing to re-bootstrap" >&2
            return 1
        fi
        st="$(job_state)"
        if [ "$st" != "unloaded" ]; then
            echo "start: FAILED — $LABEL is still loaded or its state is unknown after bootout (launchctl list: $st); refusing to bootstrap over it" >&2
            return 1
        fi
    fi
    run_with_timeout 30 "$LAUNCHCTL_BIN" bootstrap "$UID_DOMAIN" "$PLIST" \
        || { echo "start: FAILED — bootstrap of $LABEL failed" >&2; return 1; }
    echo "start: $LABEL armed and started (RunAtLoad=true, conditional KeepAlive, ThrottleInterval=60)"
    echo "start: check: ops/host.sh status"
    return 0
}

# The persisted plist is disarmed only when BOTH keys are exactly false on
# disk: RunAtLoad is False AND KeepAlive is False. A KeepAlive dict with
# SuccessfulExit=false is the ARMED conditional-restart form — it must NOT
# count as disarmed. Parsed with plistlib so malformed or partially written
# plists never count as disarmed either.
plist_is_disarmed() {
    local f="$1"
    [ -f "$f" ] || return 1
    "$PYTHON_BIN" - "$f" <<'PY'
import plistlib, sys
try:
    with open(sys.argv[1], "rb") as fh:
        data = plistlib.load(fh)
except Exception:
    raise SystemExit(1)
if isinstance(data, dict) and data.get("RunAtLoad") is False and data.get("KeepAlive") is False:
    raise SystemExit(0)
raise SystemExit(1)
PY
}

# launchctl lists a single service as a dictionary with unsorted keys.
launchctl_label_pid() {
    local out
    out="$(run_capture_with_timeout 10 "$LAUNCHCTL_BIN" list "$LABEL")" || return 1

    LC_ALL=C awk -v label="$LABEL" '
        $1 == "\"Label\"" && $2 == "=" && $3 == "\"" label "\";" { named = 1 }
        $1 == "\"PID\"" && $2 == "=" && $3 ~ /^[1-9][0-9]*;$/ {
            pid = $3; sub(/;$/, "", pid)
        }
        END { if (named && pid) print pid; else exit 1 }
    ' <<< "$out"
}

stop_managed_web() {
    # Shared managed stop (cmd_stop and the update failure path).
    # Shutdown relies on launchd signalling its OWN job: bootout delivers
    # SIGTERM to the job's process and removes the restart condition. This
    # NEVER signals any PID read from web.pid or from a listener — those
    # records can be stale (e.g. after sleep) and name a reused, unrelated
    # process. Success is asserted ONLY when ALL of these are verified:
    # the bootout result was ok (or the job was not loaded), the job is
    # verified unloaded afterwards (launchctl list exits 113 — any other
    # nonzero is unknown, not unloaded), the web port drained AND the
    # recorded managed pid is gone, and the disarm persisted on disk (both
    # plist keys exactly false). On any failure the evidence (status/pid
    # files) is preserved and the ACTUAL failed/unknown state is reported —
    # never success.
    resolve_bins
    load_host_env
    local port="${ROLERADAR_WEB_PORT:-8000}"
    local grace="${ROLERADAR_STOP_GRACE_SECONDS:-30}"
    if ! require_bins "launchctl:$LAUNCHCTL_BIN" "python:$PYTHON_BIN"; then
        echo "stop: FAILED — required executables unavailable; shutdown state unknown; nothing was signalled" >&2
        return 1
    fi
    local initial bootout="FAILED" final="unknown" drained=0 disarmed=0 i pids=""
    initial="$(job_state)"
    if [ "$initial" = "unloaded" ]; then
        bootout="not-loaded"
    elif run_with_timeout 30 "$LAUNCHCTL_BIN" bootout "$UID_DOMAIN/$LABEL" >/dev/null 2>&1; then
        bootout="ok"
    fi
    for i in $(seq 1 "$grace"); do
        if [ -z "$(web_pids)" ] && ! port_listening "$port"; then
            drained=1
            break
        fi
        sleep 1
    done
    # Final re-check: a listener or a recorded pid may have (re)appeared.
    if [ "$drained" -eq 1 ] && { port_listening "$port" || [ -n "$(web_pids)" ]; }; then
        drained=0
    fi
    pids="$(web_pids)"
    if port_listening "$port"; then
        pids="$pids $(listener_pids "$port" | tr '\n' ' ')"
    fi
    if [ -f "$TEMPLATE" ]; then
        render_plist disarmed "$PLIST" 2>/dev/null || true
    fi
    if plist_is_disarmed "$PLIST"; then disarmed=1; fi
    final="$(job_state)"
    if { [ "$bootout" = "ok" ] || [ "$bootout" = "not-loaded" ]; } \
        && [ "$final" = "unloaded" ] && [ "$drained" -eq 1 ] && [ "$disarmed" -eq 1 ]; then
        printf 'stopped\n' > "$STATUS_FILE"
        rm -f "$PID_FILE"
        echo "stop: $LABEL stopped and disarmed (bootout=$bootout SIGTERM via launchd, job verified unloaded, port $port drained, plist persisted RunAtLoad=false KeepAlive=false)"
        return 0
    fi
    # Failure / unknown: preserve the PID evidence, report the actual state.
    printf 'stop-failed: bootout=%s initial=%s final=%s port_drained=%s plist_disarmed=%s pids=%s\n' \
        "$bootout" "$initial" "$final" "$drained" "$disarmed" "$(echo ${pids:-none} | tr '\n' ' ')" > "$STATUS_FILE"
    echo "stop: FAILED/unknown — bootout=$bootout, launchd state initial=$initial final=$final (unloaded only on exit 113), port $port drained=$drained, pids: ${pids:-none}, plist disarmed on disk=$disarmed; NO pid was signalled directly (launchd owns the job); PID evidence preserved in $PID_FILE; check: ops/host.sh status" >&2
    return 1
}

cmd_stop() {
    # bootout sends SIGTERM (the wrapper exec'd the server, so the signal
    # reaches it) AND removes the restart condition; then re-render disarmed
    # so the job stays off across logout, reboot and crashes. A failed
    # bootout, a job that stays loaded, a port that stays drained-occupied or
    # an unverifiable disarm is a FAILED stop (exit 1).
    stop_managed_web || exit 1
}

# --- Tailscale Serve status (REAL `serve status --json` schema) ---------------
# `tailscale serve status --json` emits the raw ipn.ServeConfig:
#   { "TCP": {...},
#     "Web": { "<host>:<port>": { "Handlers": { "/": { "Proxy": "http://127.0.0.1:8000" } } } },
#     "AllowFunnel": { "<host>:<port>": true },
#     "Services": { "svc:x": { "Web": {...} } },
#     "Foreground": { "<session>": <ServeConfig> } }
# Web mappings are counted across Web, Foreground and Services; Funnel comes
# from AllowFunnel. Unreadable or shape-ambiguous output is reported as such —
# the update path fails CLOSED on it.
serve_status_json() {
    run_capture_with_timeout "${ROLERADAR_TAILSCALE_TIMEOUT_SECONDS:-15}" "$TAILSCALE_BIN" serve status --json
}

parse_serve() {
    # raw JSON arrives in RR_SERVE_JSON (stdin is reserved for this heredoc);
    # prints "ok <web_count> <targets-csv> <funnel>" or "unreadable" /
    # "ambiguous: <reason>"
    RR_SERVE_JSON="${RR_SERVE_JSON:-}" "$PYTHON_BIN" <<'PY'
import json, os, sys
try:
    data = json.loads(os.environ["RR_SERVE_JSON"])
except Exception:
    print("unreadable"); raise SystemExit
if not isinstance(data, dict):
    print("ambiguous: top level is not an object"); raise SystemExit

def scan(cfg):
    """-> (count, targets, funnel) or None when the shape is ambiguous."""
    if not isinstance(cfg, dict):
        return None
    web = cfg.get("Web")
    if web is None:
        web = {}
    if not isinstance(web, dict):
        return None
    n = 0
    targets = []
    for hp, entry in web.items():
        if not isinstance(entry, dict):
            return None
        handlers = entry.get("Handlers")
        if handlers is None:
            return None
        if not isinstance(handlers, dict):
            return None
        for mount, h in handlers.items():
            if not isinstance(h, dict):
                return None
            n += 1
            proxy = h.get("Proxy")
            if isinstance(proxy, str) and proxy:
                targets.append(proxy)
    funnel = False
    af = cfg.get("AllowFunnel")
    if af is not None:
        if not isinstance(af, dict):
            return None
        funnel = any(v is True for v in af.values())
    return n, targets, funnel

top = scan(data)
if top is None:
    print("ambiguous: Web/AllowFunnel shape unexpected"); raise SystemExit
n, targets, funnel = top
fg = data.get("Foreground")
if fg is not None:
    if not isinstance(fg, dict):
        print("ambiguous: Foreground is not an object"); raise SystemExit
    for key, cfg in fg.items():
        r = scan(cfg)
        if r is None:
            print("ambiguous: Foreground entry shape unexpected"); raise SystemExit
        n += r[0]; targets += r[1]; funnel = funnel or r[2]
svcs = data.get("Services")
if svcs is not None:
    if not isinstance(svcs, dict):
        print("ambiguous: Services is not an object"); raise SystemExit
    for key, svc in svcs.items():
        r = scan(svc)
        if r is None:
            print("ambiguous: service Web shape unexpected"); raise SystemExit
        n += r[0]; targets += r[1]; funnel = funnel or r[2]
t = ",".join(sorted(set(targets))) or "-"
print(f"ok {n} {t} {'true' if funnel else 'false'}")
PY
}

serve_status_sanitized() {
    # Sanitized Serve status for `status`: booleans/counts/targets only —
    # never the hostname, never policy content. Does not rewrite policy.
    resolve_bins
    if [ -z "$TAILSCALE_BIN" ]; then
        echo "serve: tailscale CLI unavailable"
        return 0
    fi
    local raw parsed
    if ! raw="$(serve_status_json)"; then
        echo "serve: status unreadable (tailscale CLI failed/disconnected?)"
        return 0
    fi
    parsed="$(RR_SERVE_JSON="$raw" parse_serve)" || true
    case "$parsed" in
        ok\ *)
            # shellcheck disable=SC2206
            local parts=($parsed)
            local t="${parts[2]}"
            [ "$t" = "-" ] && t=""
            echo "serve: web_mappings=${parts[1]} targets=[$t] funnel=${parts[3]}"
            ;;
        unreadable) echo "serve: status unreadable (tailscale disconnected?)" ;;
        ambiguous:*) echo "serve: status ambiguous (${parsed#ambiguous: })" ;;
        *) echo "serve: status unavailable" ;;
    esac
}

probe_ready_local() {
    # Local loopback readiness probe for the update path: URL BODYFILE —
    # prints the HTTP code, body is written to BODYFILE. In `tailscale-serve`
    # mode the private boundary (correctly) rejects a bare loopback request, so
    # the trusted local probe supplies the configured boundary assertions
    # (Host = private authority, Tailscale-User-Login = owner login, read from
    # the app config into a 0600 temp curl header file, never printed/logged) —
    # the endpoint itself is NOT weakened. In local mode no extra headers.
    local url="$1" bodyfile="$2"
    local cfg="${ROLERADAR_CONFIG:-}"
    local hdr
    hdr="$(mktemp "${TMPDIR:-/tmp}/roleradar-probe-headers.XXXXXX")"
    chmod 600 "$hdr"
    if [ -n "$cfg" ] && [ -f "$cfg" ]; then
        "$PYTHON_BIN" - "$cfg" "$hdr" <<'PY'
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
        "$CURL_BIN" -s -o "$bodyfile" -w '%{http_code}' --noproxy '*' --max-time 2 -K "$hdr" "$url" 2>/dev/null || true
    else
        "$CURL_BIN" -s -o "$bodyfile" -w '%{http_code}' --noproxy '*' --max-time 2 "$url" 2>/dev/null || true
    fi
    rm -f "$hdr"
}

parse_ready_body() {
    # parse_ready_body <bodyfile> <expected_release> <expected_head> -> "ok" or
    # a reason; robust for malformed responses (never crashes the caller)
    "$PYTHON_BIN" - "$1" "$2" "$3" <<'PY'
import json, sys
try:
    with open(sys.argv[1], "rb") as fh:
        raw = fh.read(65536)
    body = json.loads(raw.decode("utf-8", "replace"))
except Exception:
    print("unreadable body (not JSON)"); raise SystemExit
if not isinstance(body, dict):
    print(f"malformed body (JSON {type(body).__name__}, not an object)"); raise SystemExit
status = body.get("status")
if status != "ready":
    print(f"status={status!r}"); raise SystemExit
release = body.get("release")
if release != sys.argv[2]:
    print(f"release {release!r} != prepared {sys.argv[2]!r}"); raise SystemExit
head = body.get("schema_revision")
if sys.argv[3] and head != sys.argv[3]:
    print(f"schema_revision {head!r} != new head {sys.argv[3]!r}"); raise SystemExit
print("ok")
PY
}

https_ready_probe() {
    # Optional authorized HTTPS health route (opt-in per run). Reads the
    # origin from the app config; prints only the HTTP code + coarse status.
    resolve_bins
    load_host_env
    local origin
    origin="$("$PYTHON_BIN" -c '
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
    "$PYTHON_BIN" - "$origin" <<'PY'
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
    resolve_bins
    load_host_env
    local port="${ROLERADAR_WEB_PORT:-8000}"
    echo "== launchd =="
    if [ -n "$LAUNCHCTL_BIN" ]; then
        case "$(job_state)" in
            loaded)
                run_with_timeout 30 "$LAUNCHCTL_BIN" list "$LABEL" || true
                ;;
            unloaded)
                echo "status: $LABEL is not registered (run 'ops/host.sh install' to register disarmed)"
                ;;
            unknown)
                echo "status: launchd state for $LABEL is UNKNOWN (launchctl list exited nonzero, not 113) — not treated as unloaded"
                ;;
        esac
    else
        echo "status: launchctl unavailable"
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
        if plist_is_disarmed "$PLIST"; then
            echo "status: persisted plist verified DISARMED (RunAtLoad=false AND KeepAlive=false)"
        else
            echo "status: persisted plist NOT verified disarmed (need RunAtLoad=false AND KeepAlive=false exactly)"
        fi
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
    for f in "$BOOTSTRAP_LOG" "$BOOTSTRAP_ERR_LOG"; do
        if [ -f "$f" ]; then
            echo "bootstrap log tail ($f):"
            tail -n 5 "$f" | sed 's/^/  /'
        fi
    done
    echo "== database preflight =="
    # libpq wants postgresql://; the env DSN may carry the SQLAlchemy driver.
    local libpq
    libpq="$(printf '%s' "${ROLERADAR_DATABASE_URL:-}" | sed 's|^postgresql+psycopg://|postgresql://|')"
    if required_host_vars 2>/dev/null; then
        require_bins "psql:$PSQL_BIN" "pg_isready:$PG_ISREADY_BIN" "uv:$UV_BIN" "python:$PYTHON_BIN" || true
        if [ -n "$PG_ISREADY_BIN" ] && run_with_timeout 10 env PGCONNECT_TIMEOUT=5 "$PG_ISREADY_BIN" -d "$libpq"; then
            echo "status: db accepting connections on the configured loopback DSN"
        else
            echo "status: db NOT accepting connections yet"
        fi
        if [ -n "$PSQL_BIN" ] && run_with_timeout 15 env PGCONNECT_TIMEOUT=5 "$PSQL_BIN" "$libpq" -v ON_ERROR_STOP=1 -c 'SELECT 1' >/dev/null 2>&1; then
            echo "status: app credentials verified (SELECT 1 ok)"
        else
            echo "status: app credentials check FAILED (or db unreachable)"
        fi
        local head
        head="$(cd "$ROLERADAR_RELEASE_DIR" && run_capture_with_timeout 60 \
            env ROLERADAR_DATABASE_URL="$ROLERADAR_DATABASE_URL" \
            "$UV_BIN" run --no-sync alembic current 2>/dev/null | tail -1 | awk '{print $1}')" || true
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
    local f
    for f in "$BOOTSTRAP_LOG" "$BOOTSTRAP_ERR_LOG" "$LOG_DIR/web.log" "$LOG_DIR/web.err.log"; do
        if [ -f "$f" ]; then
            echo "== $f (last $n) =="
            tail -n "$n" "$f"
        fi
    done
    [ -f "$BOOTSTRAP_LOG" ] || [ -f "$LOG_DIR/web.log" ] || echo "logs: no log files yet under $LOG_DIR"
}

# ---------------------------------------------------------------------------
# Staged update (gated; stops at the first failed check)
#
# Failure semantics are explicit:
#   - failures BEFORE quiescence (head record, staged prep, scheduler/web job
#     checks, bootout) abort with serving and acquisition UNCHANGED and the
#     database untouched by this run;
#   - failures AFTER quiescence leave serving and acquisition STOPPED and
#     disarmed, and never claim the database was untouched when migrations
#     already ran.
# The readiness probe only ever starts and signals the process tree created by
# THIS invocation (including its uv child), refuses an occupied port before
# launching, and accepts /ready only when it is answered by the prepared
# release itself (release id + schema head) — an unrelated listener or a
# competing process is left untouched and fails the update. After start, the
# managed release is verified by a real bounded /ready 200 (release + schema
# head) from the LIVE listener rooted at the PID launchd reports for the
# service label — never from web.pid/web.release records, which can outlive a
# listener (e.g. after sleep); the update fails closed when the listener
# identity cannot be determined.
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
    mkdir -p "$AGENT_DIR" "$STATE_DIR" "$LOG_DIR"
    resolve_bins
    load_host_env
    required_host_vars || exit 2
    require_bins "launchctl:$LAUNCHCTL_BIN" "uv:$UV_BIN" "python:$PYTHON_BIN" "curl:$CURL_BIN" \
        "psql:$PSQL_BIN" "pg_isready:$PG_ISREADY_BIN" || exit 2
    local port="${ROLERADAR_WEB_PORT:-8000}"
    local old_release_dir="$ROLERADAR_RELEASE_DIR"
    local alembic_timeout="${ROLERADAR_ALEMBIC_TIMEOUT_SECONDS:-120}"
    local verify_secs="${ROLERADAR_UPDATE_VERIFY_SECONDS:-60}"

    local QUIESCED=0 MIGRATED=0 STARTED=0 after_head=""

    step() { echo; echo "== update: $* =="; }
    die_pre() {
        echo "update: FAILED before quiescence — $*" >&2
        echo "update: serving and acquisition state UNCHANGED; the database was not touched by this run" >&2
        exit 1
    }
    die_post() {
        local serving="serving and acquisition are left STOPPED and disarmed"
        if [ "$STARTED" -eq 1 ]; then
            if ! stop_managed_web >&2; then
                serving="managed web shutdown or disarm could not be verified; check ops/host.sh status"
            fi
        elif [ "$QUIESCED" -ne 1 ]; then
            serving="web shutdown could not be verified; check ops/host.sh status"
        elif ! plist_is_disarmed "$PLIST"; then
            serving="the web plist could not be verified disarmed"
        fi
        echo "update: FAILED after quiescence — $*" >&2
        if [ "$MIGRATED" -eq 1 ]; then
            echo "update: $serving. Migrations were already applied (schema now at ${after_head:-unknown})." >&2
        else
            echo "update: $serving. The database was not modified by this run." >&2
        fi
        exit 1
    }

    step "record releases and alembic heads"
    local old_release new_release_ver old_head new_head actual_head
    old_release="$("$PYTHON_BIN" -c 'import tomllib,sys; print(tomllib.load(open(sys.argv[1],"rb"))["project"]["version"])' "$old_release_dir/pyproject.toml" 2>/dev/null || echo unknown)"
    new_release_ver="$("$PYTHON_BIN" -c 'import tomllib,sys; print(tomllib.load(open(sys.argv[1],"rb"))["project"]["version"])' "$new_release/pyproject.toml")"
    actual_head="$(cd "$old_release_dir" && run_capture_with_timeout "$alembic_timeout" \
        env ROLERADAR_DATABASE_URL="$ROLERADAR_DATABASE_URL" \
        "$UV_BIN" run --no-sync alembic current 2>/dev/null | tail -1 | awk '{print $1}')" || actual_head=""
    new_head="$(cd "$new_release" && run_capture_with_timeout "$alembic_timeout" \
        env ROLERADAR_DATABASE_URL="$ROLERADAR_DATABASE_URL" \
        "$UV_BIN" run --no-sync alembic heads 2>/dev/null | tail -1 | awk '{print $1}')" || new_head=""
    echo "old release: $old_release ($old_release_dir)"
    echo "new release: $new_release_ver ($new_release)"
    echo "alembic current (actual): ${actual_head:-none}  expected: $EXPECTED_ALEMBIC_HEAD  new heads: ${new_head:-none}"
    [ "$actual_head" = "$EXPECTED_ALEMBIC_HEAD" ] || die_pre "actual alembic head does not match the recorded expected head; record and repair first"
    [ -n "$new_head" ] || die_pre "cannot read the new release's alembic heads"

    step "prepare the staged release BEFORE downtime (locked deps + frontend build)"
    # The preparation marker covers uv.lock AND the frontend sources, so a
    # stale dist can never be reused merely because uv.lock is unchanged.
    local marker="$new_release/.m09a2-prepared"
    local lock_hash fe_digest prep_digest
    lock_hash="$(file_sha256 "$new_release/uv.lock")"
    fe_digest="$("$PYTHON_BIN" - "$new_release/frontend" <<'PY'
import hashlib, os, sys
root = sys.argv[1]
h = hashlib.sha256()
files = []
for base in ("package.json", "package-lock.json", "index.html", "vite.config.ts",
             "vite.config.js", "vite.config.mts", "tsconfig.json", "tsconfig.app.json",
             "tsconfig.node.json"):
    p = os.path.join(root, base)
    if os.path.isfile(p):
        files.append(p)
for d in ("src", "public"):
    dp = os.path.join(root, d)
    if os.path.isdir(dp):
        for dirpath, _dirs, names in os.walk(dp):
            for n in names:
                files.append(os.path.join(dirpath, n))
for p in sorted(set(files)):
    h.update(os.path.relpath(p, root).encode())
    h.update(b"\0")
    with open(p, "rb") as fh:
        h.update(hashlib.sha256(fh.read()).digest())
print(h.hexdigest())
PY
)"
    prep_digest="$(printf '%s\n%s\n' "$lock_hash" "$fe_digest" | "$PYTHON_BIN" -c 'import hashlib,sys; print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())')"
    if [ -f "$marker" ] && [ "$(cat "$marker")" = "$prep_digest" ] \
        && [ -f "$new_release/frontend/dist/index.html" ] \
        && [ -n "$(find "$new_release/frontend/dist" -type f 2>/dev/null | head -1)" ]; then
        echo "release already prepared (marker matches uv.lock + frontend sources and dist exists)"
    else
        (cd "$new_release" && "$UV_BIN" sync --locked) || die_pre "uv sync --locked failed in the staged release"
        (cd "$new_release/frontend" && npm ci && npm run build) || die_pre "frontend build failed in the staged release"
        printf '%s\n' "$prep_digest" > "$marker"
    fi
    [ -f "$new_release/frontend/dist/index.html" ] || die_pre "staged release has no built frontend"

    step "quiesce: both jobs disarmed and no manual writers"
    "$REPO_DIR/ops/scheduler.sh" ensure-stopped || die_pre "scheduler not quiescent (run ops/scheduler.sh stop)"
    local jst
    jst="$(job_state)"
    if [ "$jst" != "unloaded" ]; then
        # Verify the bootout actually succeeded — never ignore the result.
        if ! run_with_timeout 30 "$LAUNCHCTL_BIN" bootout "$UID_DOMAIN/$LABEL" >/dev/null 2>&1; then
            die_pre "bootout of the web job FAILED — its state is unknown; nothing else was changed by this run"
        fi
        jst="$(job_state)"
        if [ "$jst" != "unloaded" ]; then
            die_pre "web job $LABEL is still loaded or its state is unknown after bootout (launchctl list: $jst); refusing to continue"
        fi
    fi
    render_plist disarmed "$PLIST" 2>/dev/null || true
    # Verify the plist is truly disarmed by checking BOTH keys with plistlib
    # (Codex review finding 3: check both plist keys in quiescence).
    if ! plist_is_disarmed "$PLIST"; then
        die_pre "could not re-render the web plist disarmed; refusing to continue with a restart condition active (both RunAtLoad and KeepAlive must be off)"
    fi
    local i pids grace="${ROLERADAR_STOP_GRACE_SECONDS:-30}"
    for i in $(seq 1 "$grace"); do
        pids="$(web_pids)"
        if [ -z "$pids" ] && ! port_listening "$port"; then break; fi
        sleep 1
    done
    pids="$(web_pids)"
    if [ -n "$pids" ] || port_listening "$port"; then
        die_post "web server still draining (record pids: ${pids:-none}; port $port listener pids: $(listener_pids "$port" | tr '\n' ' '))"
    fi
    QUIESCED=1
    local writer_pids
    writer_pids="$(roleradar_writer_pids)"
    if [ -n "$writer_pids" ]; then
        die_post "a manual roleradar writer/server process is running (pids: $(echo "$writer_pids" | tr '\n' ' '))"
    fi
    echo "quiesced: scheduler stopped, web job booted out and verified, no manual writers"

    step "Serve maintenance (fails closed before touching data)"
    if [ -z "$TAILSCALE_BIN" ]; then
        die_post "tailscale CLI unavailable — cannot verify the Serve maintenance state; failing closed before touching data"
    fi
    local raw parsed
    if ! raw="$(serve_status_json)"; then
        die_post "tailscale serve status failed; cannot verify maintenance state — failing closed before touching data"
    fi
    parsed="$(RR_SERVE_JSON="$raw" parse_serve)" || true
    local web_count=0
    case "$parsed" in
        ok\ *)
            # shellcheck disable=SC2206
            local sparts=($parsed)
            web_count="${sparts[1]}"
            ;;
        *) die_post "Serve status ${parsed:-unreadable} — unreadable or ambiguous; failing closed before touching data" ;;
    esac
    if [ "$web_count" -gt 0 ]; then
        if [ "$allow_serve_off" -eq 1 ]; then
            run_with_timeout 30 "$TAILSCALE_BIN" serve --https=443 off >/dev/null 2>&1 \
                || die_post "tailscale serve off failed"
            local raw2 parsed2
            if ! raw2="$(serve_status_json)"; then
                die_post "Serve status unreadable after 'serve off'; failing closed"
            fi
            parsed2="$(RR_SERVE_JSON="$raw2" parse_serve)" || true
            case "$parsed2" in
                ok\ *)
                    # shellcheck disable=SC2206
                    local sparts2=($parsed2)
                    [ "${sparts2[1]}" -eq 0 ] || die_post "a Serve web mapping is still active after 'serve off' (count=${sparts2[1]}); failing closed"
                    ;;
                *) die_post "Serve status ${parsed2:-unreadable} after 'serve off' — ambiguous; failing closed" ;;
            esac
            echo "Serve mapping taken down for maintenance and verified off"
        else
            die_post "a Serve web mapping is active (count=$web_count); re-run with --allow-serve-off (explicit owner approval for this update) or take it down manually"
        fi
    else
        echo "no active Serve web mapping (count=$web_count)"
    fi

    step "backup (only with a recorded owner approval)"
    if [ -f "$STATE_DIR/backup-approval.json" ]; then
        "$REPO_DIR/ops/backup.sh" run --dest "$STATE_DIR/backups" || die_post "approved backup failed"
    elif [ "$allow_no_backup" -eq 1 ]; then
        echo "WARNING: proceeding WITHOUT a backup (--allow-no-backup given)"
    else
        die_post "no approved backup; run ops/backup.sh approve + run, or pass --allow-no-backup"
    fi

    step "apply reviewed migrations explicitly against the recorded database"
    if ! (cd "$new_release" && run_capture_with_timeout "$alembic_timeout" \
            env ROLERADAR_DATABASE_URL="$ROLERADAR_DATABASE_URL" \
            "$UV_BIN" run --no-sync alembic upgrade head >/dev/null); then
        die_post "alembic upgrade failed — data untouched by this step; serving stays stopped"
    fi
    MIGRATED=1
    after_head="$(cd "$new_release" && run_capture_with_timeout "$alembic_timeout" \
        env ROLERADAR_DATABASE_URL="$ROLERADAR_DATABASE_URL" \
        "$UV_BIN" run --no-sync alembic current 2>/dev/null | tail -1 | awk '{print $1}')" || after_head=""
    [ "$after_head" = "$new_head" ] || die_post "post-upgrade head '$after_head' != new head '$new_head'"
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

    step "local readiness check of the prepared release (bounded, this invocation's own process tree)"
    # Refuse an occupied port BEFORE launching the probe.
    if port_listening "$port"; then
        die_post "port $port is already listened on before launching the readiness probe (pids: $(listener_pids "$port" | tr '\n' ' ')); refusing to start a competing server"
    fi
    # The release identifier of the prepared release (version + served
    # frontend digest) — /ready must be answered by exactly this release.
    local expected_release
    expected_release="$(cd "$new_release" && run_capture_with_timeout "$alembic_timeout" \
        "$UV_BIN" run --no-sync python -m roleradar.release --release-dir "$new_release")" \
        || expected_release=""
    [ -n "$expected_release" ] || die_post "cannot compute the prepared release identifier"
    echo "prepared release id: $expected_release"
    # Start the prepared release once on the configured loopback port. The
    # subshell execs uv, so probe_bg IS the uv process; its python server is a
    # child — the whole tree is ours and only it is ever signalled.
    (cd "$new_release" && exec env ROLERADAR_DATABASE_URL="$ROLERADAR_DATABASE_URL" \
        "$UV_BIN" run --no-sync python -m roleradar --config "$ROLERADAR_CONFIG" serve \
        --host 127.0.0.1 --port "$port" --static-dir "$new_release/frontend/dist" \
        >/dev/null 2>&1) &
    local probe_bg=$!
    cleanup_probe() {
        kill_tree TERM "$probe_bg"
        local i
        for i in $(seq 1 5); do
            kill -0 "$probe_bg" 2>/dev/null || break
            sleep 1
        done
        kill_tree KILL "$probe_bg"
        kill -KILL "$probe_bg" 2>/dev/null || true
        wait "$probe_bg" 2>/dev/null || true
    }
    local ready_code="" ready_ok=0 body_file verdict i pid ours
    body_file="$(mktemp "${TMPDIR:-/tmp}/roleradar-ready.XXXXXX")"
    for i in $(seq 1 30); do
        ready_code="$(probe_ready_local "http://127.0.0.1:$port/ready" "$body_file")"
        if port_listening "$port"; then
            ours=""
            for pid in $(listener_pids "$port"); do
                if pid_is_own_tree "$pid" "$probe_bg"; then ours="$pid"; break; fi
            done
            if [ -z "$ours" ] && [ -n "$(listener_pids "$port")" ]; then
                # A listener exists but NONE is ours: a competing process took
                # the port during startup. Never signal it; fail the update.
                cleanup_probe
                rm -f "$body_file"
                die_post "port $port is held by a competing process not created by this update (pids: $(listener_pids "$port" | tr '\n' ' ')); readiness cannot be attributed to the prepared release; the competing process was left untouched"
            fi
        fi
        if [ "$ready_code" = "200" ]; then
            verdict="$(parse_ready_body "$body_file" "$expected_release" "$new_head")" || verdict="unreadable body"
            if [ "$verdict" = "ok" ]; then
                ready_ok=1
                break
            fi
            cleanup_probe
            rm -f "$body_file"
            die_post "/ready answered 200 but not from the prepared release: $verdict; serving left stopped"
        fi
        sleep 1
    done
    cleanup_probe
    rm -f "$body_file"
    [ "$ready_ok" -eq 1 ] || die_post "prepared release did not answer /ready 200 from itself on 127.0.0.1:$port (got '${ready_code:-none}'); serving left stopped"
    echo "/ready answered 200 from the prepared release $expected_release (schema $new_head); probe tree stopped"

    step "start ONE prepared release via the LaunchAgent"
    # STARTED is set BEFORE the call: if cmd_start partially bootstrapped and
    # then failed, die_post still stops the managed job through the shared
    # verified stop (never a direct PID signal).
    STARTED=1
    cmd_start || die_post "the managed web job could not be armed/started (see the start report above)"

    step "verify the prepared release is the one serving before reporting success"
    # Records (web.status / web.release / web.pid) can outlive a listener —
    # e.g. after sleep — so readiness is NOT accepted from records. Require a
    # real bounded /ready HTTP 200 with the expected release AND schema head,
    # answered by the LIVE listener whose ancestry is rooted at the PID
    # launchd reports for THIS service label. Ownership is checked before AND
    # after probing; fail closed when the listener identity cannot be
    # determined; an unrelated listener is never signalled.
    local verified=0 st code verdict root_pid ours
    body_file="$(mktemp "${TMPDIR:-/tmp}/roleradar-ready.XXXXXX")"
    for i in $(seq 1 "$verify_secs"); do
        st="$(cat "$STATUS_FILE" 2>/dev/null || true)"
        case "$st" in
            blocked:*)
                rm -f "$body_file"
                die_post "web job blocked after update: $st"
                ;;
        esac
        if port_listening "$port"; then
            root_pid="$(launchctl_label_pid)" || root_pid=""
            ours="$(listener_pids "$port" | sort -u)"
            if [ -z "$root_pid" ] || ! [[ "$ours" =~ ^[1-9][0-9]*$ ]] || ! pid_is_own_tree "$ours" "$root_pid"; then
                rm -f "$body_file"
                die_post "listener on port $port cannot be attributed to the managed web job (launchd PID: ${root_pid:-unknown}; listener PIDs: ${ours:-unknown})"
            fi

            code="$(probe_ready_local "http://127.0.0.1:$port/ready" "$body_file")"
            if [ "$root_pid" != "$(launchctl_label_pid || true)" ] ||
                [ "$ours" != "$(listener_pids "$port" | sort -u)" ] ||
                ! pid_is_own_tree "$ours" "$root_pid"; then
                rm -f "$body_file"
                die_post "managed listener changed during readiness verification"
            fi
            if [ "$code" = "200" ]; then
                verdict="$(parse_ready_body "$body_file" "$expected_release" "$new_head")" \
                    || verdict="unreadable body"
                if [ "$verdict" = "ok" ]; then
                    verified=1
                    break
                fi
                case "$verdict" in
                    *release\ *|*schema_revision\ *)
                        rm -f "$body_file"
                        die_post "/ready answered 200 by the managed listener but with the wrong identity: $verdict"
                        ;;
                esac
                # malformed body or status != ready: not attributable yet — keep polling
            fi
        fi
        sleep 1
    done
    rm -f "$body_file"
    [ "$verified" -eq 1 ] || die_post "the managed web job did not answer /ready 200 from its own listener on 127.0.0.1:$port (release '$expected_release', schema '$new_head') within ${verify_secs}s (status: $(cat "$STATUS_FILE" 2>/dev/null || echo none); launchctl pid: $(launchctl_label_pid 2>/dev/null || echo unknown))"
    echo "verified: managed listener (pid $ours) on 127.0.0.1:$port — rooted at launchd job pid ${root_pid:-unknown} — answers /ready 200 release=$expected_release schema=$new_head"

    step "confirm (optional authorized HTTPS probe)"
    if [ "${ROLERADAR_PROBE_HTTPS:-0}" = "1" ]; then
        https_ready_probe
    fi

    step "resume acquisition only explicitly"
    if [ "$resume_scheduler" -eq 1 ]; then
        "$REPO_DIR/ops/scheduler.sh" start || die_post "scheduler resume failed (approval re-verified by scheduler.sh)"
    else
        echo "scheduler left stopped; resume explicitly with: ops/scheduler.sh start (after its approval)"
    fi

    echo
    echo "update: complete — release $expected_release serving, schema $new_head, scheduler $([ "$resume_scheduler" -eq 1 ] && echo resumed || echo 'still stopped')"
}

# Dispatch only when executed (not sourced): tests source this file to unit
# test job_state / launchctl_label_pid / plist_is_disarmed against stubs.
if [ "${BASH_SOURCE[0]}" = "$0" ]; then
case "${1:-}" in
    install) cmd_install ;;
    start) cmd_start || exit 1 ;;
    stop) cmd_stop ;;
    status) cmd_status ;;
    update) shift; cmd_update "$@" ;;
    render) cmd_render "${2:-disarmed}" "${3:-/dev/stdout}" ;;
    logs) cmd_logs "${2:-50}" ;;
    *)
        sed -n '2,30p' "$0" | sed 's/^# \{0,1\}//'
        exit 2
        ;;
esac
fi
