#!/usr/bin/env bash
# RoleRadar local scheduler — minimal macOS launchd wrapper (M03C).
#
# The scheduler itself is unchanged: `uv run roleradar schedule --tick-seconds N
# --max-pages M`. launchd only keeps that ONE process alive across coding-session
# restarts (a shell `nohup ... &` does not survive the launching session). The
# PostgreSQL advisory lock remains the real duplicate-instance guard: a second
# scheduler invocation exits 3 (lock busy) and never writes concurrently.
#
# Privacy boundary is unchanged: the scheduler runs only the local CLI, which
# talks to PostgreSQL on 127.0.0.1:5432 and to the configured provider APIs.
# The read API stays loopback-only. This wrapper adds no network surface and no
# automatically starting system service: RunAtLoad=false, so installation
# registers the job but never starts it — the owner starts it explicitly.
#
# Usage:
#   ops/scheduler.sh install         render + register the launchd job (does NOT start it)
#   ops/scheduler.sh start           start it now (refuses to create a duplicate instance)
#   ops/scheduler.sh stop            SIGTERM; clean shutdown after the current source
#   ops/scheduler.sh status          launchd state, pid, duplicate check, last log lines
#   ops/scheduler.sh logs [N]        last N log lines (default 50)
#   ops/scheduler.sh ensure-stopped  exit 1 if the scheduler is running — run this BEFORE
#                                    migrations or live catalog writes
#   ops/scheduler.sh remove          stop + unregister + delete the rendered plist
#
# Environment overrides: ROLERADAR_TICK_SECONDS (default 300), ROLERADAR_MAX_PAGES (default 2).
# Logs: ~/Library/Logs/roleradar/scheduler.log (persistent, unbuffered).

set -euo pipefail

LABEL="com.roleradar.scheduler"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
AGENT_DIR="$HOME/Library/LaunchAgents"
PLIST="$AGENT_DIR/$LABEL.plist"
TEMPLATE="$REPO_DIR/ops/$LABEL.plist"
LOG_DIR="$HOME/Library/Logs/roleradar"
LOG_FILE="$LOG_DIR/scheduler.log"
TICK_SECONDS="${ROLERADAR_TICK_SECONDS:-300}"
MAX_PAGES="${ROLERADAR_MAX_PAGES:-2}"
UID_DOMAIN="gui/$(id -u)"

scheduler_pids() {
    pgrep -f "roleradar schedule" 2>/dev/null || true
}

job_loaded() {
    launchctl list "$LABEL" >/dev/null 2>&1
}

cmd_install() {
    local uv_bin
    uv_bin="$(command -v uv)"
    mkdir -p "$AGENT_DIR" "$LOG_DIR"
    sed -e "s|__REPO_DIR__|$REPO_DIR|g" \
        -e "s|__UV_BIN__|$uv_bin|g" \
        -e "s|__LOG_DIR__|$LOG_DIR|g" \
        -e "s|__TICK_SECONDS__|$TICK_SECONDS|g" \
        -e "s|__MAX_PAGES__|$MAX_PAGES|g" \
        "$TEMPLATE" > "$PLIST"
    # Register only: RunAtLoad=false, so bootstrap does not start the job.
    if job_loaded; then
        echo "install: $LABEL already registered; re-rendered plist at $PLIST"
        launchctl bootout "$UID_DOMAIN/$LABEL" >/dev/null 2>&1 || true
    fi
    launchctl bootstrap "$UID_DOMAIN" "$PLIST"
    echo "install: registered $LABEL (RunAtLoad=false — NOT started automatically)"
    echo "install: plist: $PLIST"
    echo "install: logs:  $LOG_FILE"
    echo "next: ops/scheduler.sh start   (explicit start; owner approval required for autostart)"
}

cmd_start() {
    if [ -n "$(scheduler_pids)" ]; then
        echo "start: refused — a 'roleradar schedule' process is already running (pids: $(scheduler_pids | tr '\n' ' ')); the advisory lock would also reject a second instance" >&2
        exit 1
    fi
    if ! job_loaded; then
        echo "start: $LABEL is not registered; run 'ops/scheduler.sh install' first" >&2
        exit 1
    fi
    launchctl start "$LABEL"
    sleep 1
    local pids
    pids="$(scheduler_pids)"
    if [ -z "$pids" ]; then
        echo "start: launchctl reports started but no process found; check: ops/scheduler.sh status" >&2
        exit 1
    fi
    echo "start: $LABEL running (pid(s): $(echo "$pids" | tr '\n' ' '))"
    echo "start: log: $LOG_FILE"
}

cmd_stop() {
    if job_loaded; then
        launchctl stop "$LABEL" 2>/dev/null || true
    fi
    # SIGTERM means clean shutdown after the current source (bounded by the
    # run budget); wait briefly for the process to exit.
    local i pids
    for i in 1 2 3 4 5 6 7 8 9 10; do
        pids="$(scheduler_pids)"
        [ -z "$pids" ] && break
        sleep 1
    done
    pids="$(scheduler_pids)"
    if [ -n "$pids" ]; then
        echo "stop: process still running after grace period (pids: $(echo "$pids" | tr '\n' ' ')); check: ops/scheduler.sh status" >&2
        exit 1
    fi
    echo "stop: $LABEL stopped (clean SIGTERM shutdown)"
}

cmd_status() {
    if job_loaded; then
        launchctl list "$LABEL" || true
    else
        echo "status: $LABEL is not registered (run 'ops/scheduler.sh install' to register)"
    fi
    local pids
    pids="$(scheduler_pids)"
    if [ -n "$pids" ]; then
        echo "status: RUNNING — 'roleradar schedule' process pid(s): $(echo "$pids" | tr '\n' ' ')"
    else
        echo "status: no 'roleradar schedule' process running"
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
    # running or any scheduler process exists. (The DB advisory lock is a
    # second guard for writers, but migrations do not take it.)
    local pids
    pids="$(scheduler_pids)"
    if [ -n "$pids" ]; then
        echo "ensure-stopped: FAIL — 'roleradar schedule' process running (pids: $(echo "$pids" | tr '\n' ' ')); run 'ops/scheduler.sh stop' first" >&2
        exit 1
    fi
    if job_loaded && launchctl list "$LABEL" 2>/dev/null | grep -q '"PID"'; then
        echo "ensure-stopped: FAIL — launchd job $LABEL has a running PID; run 'ops/scheduler.sh stop' first" >&2
        exit 1
    fi
    echo "ensure-stopped: OK — no scheduler process and no running launchd job"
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
    start) cmd_start ;;
    stop) cmd_stop ;;
    status) cmd_status ;;
    logs) cmd_logs "${2:-50}" ;;
    ensure-stopped) cmd_ensure_stopped ;;
    remove) cmd_remove ;;
    *)
        sed -n '2,30p' "$0" | sed 's/^# \{0,1\}//'
        exit 2
        ;;
esac
