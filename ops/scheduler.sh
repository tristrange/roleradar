#!/usr/bin/env bash
# RoleRadar local scheduler — minimal macOS launchd wrapper (M03C).
#
# The scheduler itself is unchanged: `uv run python -m roleradar schedule
# --tick-seconds N --max-pages M` (run from the repository root; the project is
# not installed into .venv, so the CLI runs from source via `python -m` — see
# docs/DEVELOPMENT.md, "Running the CLI from source"). launchd only keeps that
# ONE process alive across coding-session restarts (a shell `nohup ... &` does
# not survive the launching session). The
# PostgreSQL advisory lock remains the real duplicate-instance guard: a second
# scheduler invocation exits 3 (lock busy) and never writes concurrently.
#
# Start gating (PR #9 review): RunAtLoad=false AND KeepAlive=false at install
# time, so registering the job never starts it and never restarts it on its
# own. `start` is the explicit owner-approved action: it re-renders the plist
# with KeepAlive=true and bootstraps it (which starts the job now). `stop`
# unregisters the job (launchctl bootout sends SIGTERM and removes the
# restart condition) and re-renders KeepAlive=false, so ingestion cannot
# resume during a stop — important for the migration/live-write maintenance
# workflow guarded by `ensure-stopped`.
#
# Privacy boundary is unchanged: the scheduler runs only the local CLI, which
# talks to PostgreSQL on 127.0.0.1:5432 and to the configured provider APIs.
# The read API stays loopback-only. This wrapper adds no network surface and no
# automatically starting system service.
#
# M09A.2 (ADR 0009): the scheduler is authorized SEPARATELY and explicitly.
# `approve` records a local non-secret digest of the approved config +
# tick/page budget (owner-readable file outside the checkout, mode 0600);
# `start` verifies it and refuses when missing/revoked/mismatched, and the
# rendered job passes `--approval-file` so the scheduler re-verifies the
# approval before the first pass and before EVERY pass (fail closed, zero
# provider dispatch, on any drift). `stop` disarms both restart conditions
# but REMEMBERS the approval (a maintenance stop leaves the jobs disarmed
# until an explicit `start`, which re-verifies). `revoke` removes the record.
#
# Usage:
#   ops/scheduler.sh install         render (KeepAlive=false) + register the launchd job (does NOT start it)
#   ops/scheduler.sh approve         record the scheduler authorization (digest of config + tick/pages)
#   ops/scheduler.sh revoke          remove the authorization (start then fails closed)
#   ops/scheduler.sh start           explicit owner-approved start (verifies approval; KeepAlive=true + bootstrap); refuses duplicates
#   ops/scheduler.sh stop            unregister (SIGTERM, clean shutdown after the current source) + render KeepAlive=false; approval is kept
#   ops/scheduler.sh status          launchd state, pid, approval state, duplicate check, last log lines
#   ops/scheduler.sh logs [N]        last N log lines (default 50)
#   ops/scheduler.sh render [true|false] [out]   render the plist for review (default: false, /dev/stdout)
#   ops/scheduler.sh ensure-stopped  exit 1 if the scheduler is running — run this BEFORE
#                                    migrations or live catalog writes
#   ops/scheduler.sh remove          stop + unregister + delete the rendered plist
#
# Environment overrides: ROLERADAR_TICK_SECONDS (default 300), ROLERADAR_MAX_PAGES (default 2),
# ROLERADAR_AGENT_DIR, ROLERADAR_STATE_DIR, ROLERADAR_LOG_DIR, ROLERADAR_CONFIG,
# ROLERADAR_SCHEDULER_APPROVAL (default $ROLERADAR_STATE_DIR/scheduler-approval.json),
# ROLERADAR_UV_BIN (absolute uv; default: well-known Apple Silicon Homebrew
# locations, then PATH — launchd jobs do not inherit the interactive PATH),
# ROLERADAR_PS_BIN (process scan command for scheduler detection; default ps —
# tests point it at a stub so they never see or signal real processes).
# Logs: ~/Library/Logs/roleradar/scheduler.log (persistent, unbuffered).

set -euo pipefail


LABEL="com.roleradar.scheduler"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
AGENT_DIR="${ROLERADAR_AGENT_DIR:-$HOME/Library/LaunchAgents}"
STATE_DIR="${ROLERADAR_STATE_DIR:-$HOME/.config/roleradar}"
LOG_DIR="${ROLERADAR_LOG_DIR:-$HOME/Library/Logs/roleradar}"
PLIST="$AGENT_DIR/$LABEL.plist"
TEMPLATE="$REPO_DIR/ops/$LABEL.plist"
LOG_FILE="$LOG_DIR/scheduler.log"
TICK_SECONDS="${ROLERADAR_TICK_SECONDS:-300}"
MAX_PAGES="${ROLERADAR_MAX_PAGES:-2}"
APPROVAL_FILE="${ROLERADAR_SCHEDULER_APPROVAL:-$STATE_DIR/scheduler-approval.json}"
CONFIG_FILE="${ROLERADAR_CONFIG:-$REPO_DIR/config.toml}"
UID_DOMAIN="gui/$(id -u)"

# Absolute, validated uv: explicit override first, then the well-known
# locations on the owner's Apple Silicon Mac, then PATH. The rendered plist
# bakes this absolute path in (__UV_BIN__), so the launchd job never depends
# on an inherited PATH.
resolve_uv_bin() {
    local v="${ROLERADAR_UV_BIN:-}"
    if [ -n "$v" ]; then
        if [ -x "$v" ]; then printf '%s' "$v"; return 0; fi
        return 1
    fi
    local d
    for d in /opt/homebrew/bin /usr/local/bin; do
        if [ -x "$d/uv" ]; then printf '%s' "$d/uv"; return 0; fi
    done
    command -v uv 2>/dev/null
}
UV_BIN="$(resolve_uv_bin)" || UV_BIN=""
if [ -z "$UV_BIN" ]; then
    echo "error: uv executable not found — install it (Homebrew: /opt/homebrew/bin/uv; see docs/PRIVATE-HOSTING.md) or set ROLERADAR_UV_BIN" >&2
    exit 1
fi

# Process scan command for the detection below (injectable for tests, so they
# never see or signal real processes — e.g. a production scheduler running on
# the owner's Mac). Defaults to the system `ps`.
PS_BIN="${ROLERADAR_PS_BIN:-ps}"

scheduler_pids() {
    # Actual process ownership, verified per process — never a substring
    # search over every field. A process counts only when ALL hold:
    #   1. its EXECUTABLE (argv[0]) is a Python interpreter or the uv
    #      wrapper — an unrelated process whose command line merely
    #      contains the tokens (e.g. `bash -c '… # python -m roleradar
    #      … schedule'`) is rejected (Codex PR #38 P1);
    #   2. scanning forward from the executable, only interpreter options
    #      appear before `-m roleradar` (options like `-u` may sit between
    #      the executable and `-m`; `-c` means no module run) — or the next
    #      token is the console-script path ending in `roleradar` (the
    #      shebang execs the interpreter, so it appears as
    #      `python <script-path>`);
    #   3. after global options (only --config takes a value), the
    #      subcommand is exactly `schedule` (so `schedule-approval` and
    #      other subcommands never match).
    # The released `--config <path> schedule` argv form is detected; the
    # old `pgrep -f "roleradar schedule"` substring missed it.
    "$PS_BIN" -eo pid=,command= 2>/dev/null | awk '
        function basename(s) { sub(/^.*\//, "", s); return s }
        {
            pid = $1
            exe = tolower(basename($2))
            if (exe !~ /^(python[0-9.]*|uv)$/) next
            i = 3
            if (exe == "uv") {
                # known wrapper positions: uv run [uv options] python …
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
            if (j <= NF && $j == "schedule") print pid
        }'
}

job_loaded() {
    launchctl list "$LABEL" >/dev/null 2>&1
}

job_has_pid() {
    # A loaded job with a PID is running (or about to restart under KeepAlive).
    job_loaded && launchctl list "$LABEL" 2>/dev/null | grep -q '"PID"'
}

render_plist() {
    # render_plist <true|false> [outfile] — KeepAlive is gated on explicit start.
    local keep_alive="${1:-false}"
    local out="${2:-$PLIST}"
    local uv_bin
    uv_bin="$UV_BIN"
    mkdir -p "$(dirname "$out")"
    sed -e "s|__REPO_DIR__|$REPO_DIR|g" \
        -e "s|__UV_BIN__|$uv_bin|g" \
        -e "s|__LOG_DIR__|$LOG_DIR|g" \
        -e "s|__TICK_SECONDS__|$TICK_SECONDS|g" \
        -e "s|__MAX_PAGES__|$MAX_PAGES|g" \
        -e "s|__APPROVAL_FILE__|$APPROVAL_FILE|g" \
        -e "s|__CONFIG_FILE__|$CONFIG_FILE|g" \
        -e "s|__KEEP_ALIVE__|$keep_alive|g" \
        "$TEMPLATE" > "$out"
}

approval_verify() {
    # Fail-closed check of the separate scheduler authorization.
    (cd "$REPO_DIR" && "$UV_BIN" run --no-sync python -m roleradar --config "$CONFIG_FILE" \
        schedule-approval verify --file "$APPROVAL_FILE" \
        --tick-seconds "$TICK_SECONDS" --max-pages "$MAX_PAGES")
}

cmd_approve() {
    mkdir -p "$STATE_DIR" "$LOG_DIR"
    chmod 700 "$STATE_DIR" 2>/dev/null || true
    (cd "$REPO_DIR" && "$UV_BIN" run --no-sync python -m roleradar --config "$CONFIG_FILE" \
        schedule-approval approve --file "$APPROVAL_FILE" \
        --tick-seconds "$TICK_SECONDS" --max-pages "$MAX_PAGES" \
        --note "ops/scheduler.sh approve (M09A.2)")
    echo "approve: the scheduler re-verifies this digest before every provider dispatch"
}

cmd_revoke() {
    (cd "$REPO_DIR" && "$UV_BIN" run --no-sync python -m roleradar --config "$CONFIG_FILE" \
        schedule-approval revoke --file "$APPROVAL_FILE")
}

cmd_render() {
    local keep_alive="${1:-false}"
    local out="${2:-/dev/stdout}"
    render_plist "$keep_alive" "$out"
    if [ "$out" != "/dev/stdout" ]; then
        echo "render: wrote $out (KeepAlive=$keep_alive, RunAtLoad=false)"
    fi
}

cmd_install() {
    mkdir -p "$AGENT_DIR" "$STATE_DIR" "$LOG_DIR"
    # Register only: KeepAlive=false + RunAtLoad=false => bootstrap starts
    # nothing and no restart condition exists.
    render_plist false "$PLIST"
    if job_loaded; then
        launchctl bootout "$UID_DOMAIN/$LABEL" >/dev/null 2>&1 || true
    fi
    launchctl bootstrap "$UID_DOMAIN" "$PLIST"
    echo "install: registered $LABEL (RunAtLoad=false, KeepAlive=false — NOT started automatically)"
    echo "install: plist: $PLIST"
    echo "install: logs:  $LOG_FILE"
    echo "next: ops/scheduler.sh start   (explicit, owner-approved start)"
}

cmd_start() {
    if [ -n "$(scheduler_pids)" ]; then
        echo "start: refused — a 'roleradar schedule' process is already running (pids: $(scheduler_pids | tr '\n' ' ')); the advisory lock would also reject a second instance" >&2
        exit 1
    fi
    # M09A.2: separate explicit authorization — fail closed on missing,
    # revoked, or mismatched approval (zero provider dispatch).
    if ! approval_verify; then
        echo "start: REFUSED — scheduler approval at $APPROVAL_FILE is missing, revoked, or does not match the current config/tick/pages" >&2
        echo "start: run 'ops/scheduler.sh approve' after the owner approves source, cadence, scope, request budget, retention and deployment config" >&2
        exit 1
    fi
    mkdir -p "$AGENT_DIR" "$STATE_DIR" "$LOG_DIR"
    # Explicit start: re-render with KeepAlive=true so a crash is recovered,
    # then (re)bootstrap — bootstrap of this render starts the job now.
    render_plist true "$PLIST"
    if job_loaded; then
        launchctl bootout "$UID_DOMAIN/$LABEL" >/dev/null 2>&1 || true
    fi
    launchctl bootstrap "$UID_DOMAIN" "$PLIST"
    # Belt and braces in case this launchd does not auto-start a KeepAlive job:
    launchctl start "$LABEL" 2>/dev/null || true
    sleep 1
    local pids
    pids="$(scheduler_pids)"
    if [ -z "$pids" ]; then
        echo "start: launchctl reports started but no process found; check: ops/scheduler.sh status" >&2
        exit 1
    fi
    echo "start: $LABEL running (pid(s): $(echo "$pids" | tr '\n' ' ')); KeepAlive=true from this explicit start"
    echo "start: log: $LOG_FILE"
}

cmd_stop() {
    # Unregister first: bootout sends SIGTERM (clean shutdown after the current
    # source, bounded by the run budget) AND removes the KeepAlive restart
    # condition, so the job cannot come back during a stop.
    if job_loaded; then
        launchctl bootout "$UID_DOMAIN/$LABEL" >/dev/null 2>&1 || true
    fi
    local pids
    pids="$(scheduler_pids)"
    if [ -n "$pids" ] && ! job_loaded; then
        # Not launchd-managed (e.g. started manually, or a child that
        # outlived its job): SIGTERM the VERIFIED scheduler processes only —
        # never a pattern that can miss the --config argv form or hit an
        # unrelated process.
        # shellcheck disable=SC2086
        kill -TERM $pids 2>/dev/null || true
    fi
    local i
    for i in $(seq 1 10); do
        pids="$(scheduler_pids)"
        [ -z "$pids" ] && break
        sleep 1
    done
    pids="$(scheduler_pids)"
    # Re-render KeepAlive=false so the on-disk plist carries no restart
    # condition while stopped.
    if [ -f "$PLIST" ]; then
        render_plist false "$PLIST"
    fi
    if [ -n "$pids" ]; then
        echo "stop: process still running after grace period (pids: $(echo "$pids" | tr '\n' ' ')); check: ops/scheduler.sh status" >&2
        exit 1
    fi
    echo "stop: $LABEL stopped (unregistered; SIGTERM clean shutdown; KeepAlive=false)"
}

cmd_status() {
    if job_loaded; then
        launchctl list "$LABEL" || true
    else
        echo "status: $LABEL is not registered (run 'ops/scheduler.sh install' to register)"
    fi
    # M09A.2 approval state (digest comparison only; never prints config).
    if (cd "$REPO_DIR" && "$UV_BIN" run --no-sync python -m roleradar --config "$CONFIG_FILE" \
        schedule-approval verify --file "$APPROVAL_FILE" \
        --tick-seconds "$TICK_SECONDS" --max-pages "$MAX_PAGES") >/dev/null 2>&1; then
        echo "status: scheduler approval at $APPROVAL_FILE is VALID for the current config/tick/pages"
    else
        echo "status: scheduler approval at $APPROVAL_FILE is MISSING/REVOKED/MISMATCHED — start would fail closed"
    fi
    local pids
    pids="$(scheduler_pids)"
    if [ -n "$pids" ]; then
        echo "status: RUNNING — 'roleradar schedule' process pid(s): $(echo "$pids" | tr '\n' ' ')"
    else
        echo "status: no 'roleradar schedule' process running"
    fi
    if [ -f "$PLIST" ]; then
        local ka
        ka="$(grep -A1 '<key>KeepAlive</key>' "$PLIST" | tail -1 | sed -e 's/.*<\(true\|false\)\/>.*/\1/')"
        echo "status: rendered plist KeepAlive=$ka (true only after an explicit start)"
    fi
    if [ -f "$LOG_FILE" ]; then
        echo "status: last log lines ($LOG_FILE):"
        tail -n 5 "$LOG_FILE" | sed 's/^/  /'
    else
        echo "status: no log file yet ($LOG_FILE)"
    fi
}

cmd_logs() {
    local n="${1:-50}"
    if [ ! -f "$LOG_FILE" ]; then
        echo "logs: no log file yet ($LOG_FILE)"
        exit 0
    fi
    tail -n "$n" "$LOG_FILE"
}

cmd_ensure_stopped() {
    # Guard for migrations and live catalog writes: fail if the launchd job is
    # running (or loaded with a PID / KeepAlive restart condition active) or
    # any scheduler process exists. (The DB advisory lock is a second guard
    # for writers, but migrations do not take it.)
    local pids
    pids="$(scheduler_pids)"
    if [ -n "$pids" ]; then
        echo "ensure-stopped: FAIL — 'roleradar schedule' process running (pids: $(echo "$pids" | tr '\n' ' ')); run 'ops/scheduler.sh stop' first" >&2
        exit 1
    fi
    if job_has_pid; then
        echo "ensure-stopped: FAIL — launchd job $LABEL is loaded with a running PID; run 'ops/scheduler.sh stop' first" >&2
        exit 1
    fi
    if [ -f "$PLIST" ]; then
        local ka
        ka="$(grep -A1 '<key>KeepAlive</key>' "$PLIST" | tail -1 | sed -e 's/.*<\(true\|false\)\/>.*/\1/')"
        if [ "$ka" = "true" ]; then
            echo "ensure-stopped: FAIL — rendered plist has KeepAlive=true (restart condition active); run 'ops/scheduler.sh stop' to clear it" >&2
            exit 1
        fi
    fi
    echo "ensure-stopped: OK — no scheduler process, no running/keep-alive launchd job"
}

cmd_remove() {
    if job_loaded; then
        launchctl bootout "$UID_DOMAIN/$LABEL" >/dev/null 2>&1 || true
    fi
    local pids
    pids="$(scheduler_pids)"
    if [ -n "$pids" ]; then
        echo "remove: scheduler process still running (pids: $(echo "$pids" | tr '\n' ' ')); run 'ops/scheduler.sh stop' first" >&2
        exit 1
    fi
    rm -f "$PLIST"
    echo "remove: unregistered $LABEL and deleted $PLIST (logs kept at $LOG_FILE)"
}

case "${1:-}" in
    install) cmd_install ;;
    approve) cmd_approve ;;
    revoke) cmd_revoke ;;
    start) cmd_start ;;
    stop) cmd_stop ;;
    status) cmd_status ;;
    logs) cmd_logs "${2:-50}" ;;
    render) cmd_render "${2:-false}" "${3:-/dev/stdout}" ;;
    ensure-stopped) cmd_ensure_stopped ;;
    remove) cmd_remove ;;
    *)
        sed -n '2,32p' "$0" | sed 's/^# \{0,1\}//'
        exit 2
        ;;
esac
