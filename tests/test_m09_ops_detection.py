"""M09 ops detection regressions (ADR 0009 follow-up, 2026-12-23).

Reported defect: the scheduler wrapper detected processes with the substring
`pgrep -f "roleradar schedule"`, which (a) MISSES the released M09A.2 argv
form `--config <path> schedule` (global options before the subcommand) — the
production start script reported "no process found" while the scheduler was
running, status reported none, and ensure-stopped passed — and (b) MATCHES
unrelated processes that merely contain the string.

ops/scheduler.sh now verifies argv tokens per process (python -m roleradar /
console script + global options + exactly the `schedule` subcommand), and
ops/host.sh uses the same verified matching for the update quiescence writer
gate. These tests drive the scripts with a stub `ps` (session default from
conftest.py, reading a per-test table file) and a stub launchctl, so no real
process, LaunchAgent, port, database or log is ever touched: fake workers are
disposable `sleep` processes whose argv forms are set with `exec -a` and
registered in the stub ps table.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
OPS = REPO / "ops"
SCHEDULER = OPS / "scheduler.sh"
HOST = OPS / "host.sh"
REAL_UV = shutil.which("uv") or "/opt/homebrew/bin/uv"

LAUNCHCTL_STUB = """#!/usr/bin/env bash
cmd="$1"; shift
case "$cmd" in
  list)
    label="$1"
    if [ -f "$STUB_STATE/loaded-$label" ]; then
      printf '{\\n\\t"Label" = "%s";\\n' "$label"
      if [ -f "$STUB_STATE/running-$label" ] && [ -f "$STUB_STATE/fake.pid" ]; then
        printf '\\t"PID" = %s;\\n' "$(cat "$STUB_STATE/fake.pid")"
      fi
      printf '}\\n'
      exit 0
    fi
    exit 113
    ;;
  bootstrap)
    last=""
    for a in "$@"; do last="$a"; done
    label="$(basename "$last" .plist)"
    touch "$STUB_STATE/loaded-$label"
    ral=$(grep -A1 '<key>RunAtLoad</key>' "$last" | grep -c true || true)
    ka=$(grep -A1 '<key>KeepAlive</key>' "$last" | grep -c true || true)
    if [ "$ral" -ge 1 ] || [ "$ka" -ge 1 ]; then
      touch "$STUB_STATE/running-$label"
      if [ -n "${STUB_SPAWN_ARGV:-}" ]; then
        # simulate launchd starting the job with the given argv form
        nohup bash -c 'exec -a "$0" sleep 60' "$STUB_SPAWN_ARGV" >/dev/null 2>&1 &
        echo $! > "$STUB_STATE/fake.pid"
        echo "$! $STUB_SPAWN_ARGV 60" >> "$ROLERADAR_PS_TABLE"
      fi
    fi
    exit 0
    ;;
  bootout)
    label="${1##*/}"
    rm -f "$STUB_STATE/loaded-$label" "$STUB_STATE/running-$label"
    if [ -f "$STUB_STATE/fake.pid" ]; then
      kill -TERM "$(cat "$STUB_STATE/fake.pid")" 2>/dev/null || true
      rm -f "$STUB_STATE/fake.pid"
    fi
    exit 0
    ;;
  start) exit 0 ;;
esac
exit 0
"""

CONFIG = """[database]
url = "postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_test"

[api]
host = "127.0.0.1"
port = 18095

[sources.freehire]
enabled = false
base_url = "https://freehire.test/api/v1/jobs/search"
page_size = 5
display_name = "Freehire"
site_url = "https://freehire.test"
"""

# Supported scheduler argv forms (global options may precede the subcommand;
# interpreter options like -u may sit between the executable and -m; the
# console script appears as `python <script-path>` because the shebang execs
# the interpreter). Each command line starts with the actual executable.
SCHEDULER_FORMS = [
    "python -m roleradar schedule --tick-seconds 300",
    "python -m roleradar --config /tmp/cfg.toml schedule --tick-seconds 300 --max-pages 2",
    "python -m roleradar --config=/tmp/cfg.toml schedule --tick-seconds 300",
    "/opt/homebrew/bin/uv run python -m roleradar --config /tmp/cfg.toml schedule",
    "/opt/homebrew/bin/uv run --no-sync python -m roleradar --config /tmp/cfg.toml schedule",
    "python /tmp/venv/bin/roleradar --config /tmp/cfg.toml schedule --tick-seconds 300",
    "/usr/bin/python3.13 -m roleradar --config /tmp/cfg.toml schedule",
    # framework builds (e.g. Homebrew python@3.15 on macOS) show a capital
    # executable name; the anchor is case-insensitive
    "/opt/framework/Python -m roleradar --config /tmp/cfg.toml schedule",
    # Codex PR #38 P2: interpreter options before the module switch
    "python -u -m roleradar schedule --tick-seconds 300",
    "python -u -m roleradar --config /tmp/cfg.toml schedule --tick-seconds 300",
    "python -W ignore -m roleradar --config /tmp/cfg.toml schedule",
]

# Processes that must NEVER be detected as schedulers (none runs the
# `schedule` subcommand; some merely contain the scheduler tokens as data).
NON_SCHEDULER_FORMS = [
    "tail -f /tmp/roleradar schedule notes.txt",
    "grep roleradar schedule /tmp/log",
    # Codex PR #38 P1: unrelated processes whose command line contains the
    # scheduler tokens as data — anchored on the executable, these reject.
    "bash -c sleep 60; echo done; # python -m roleradar --config /tmp/cfg.toml schedule",
    "python -c import time; time.sleep(60) # python -m roleradar --config /tmp/cfg.toml schedule",
    "python /tmp/other_script.py -m roleradar --config /tmp/cfg.toml schedule",
    "python -m roleradar serve --host 127.0.0.1 --port 8000",
    "python -m roleradar --config /tmp/cfg.toml serve --host 127.0.0.1",
    "python -m roleradar --config /tmp/cfg.toml ingest --all",
    "python -m roleradar --config /tmp/cfg.toml schedule-approval verify --file /tmp/a.json",
    "python -m roleradar --config /tmp/cfg.toml eval-report --days 7",
    "python -m roleradar --config /tmp/cfg.toml retention --all",
]

# Processes that must NEVER be detected by the host update writer gate
# (read-only or non-CLI commands; the first two contain the old substring).
NON_WRITER_FORMS = [
    "tail -f /tmp/roleradar schedule notes.txt",
    "grep roleradar schedule /tmp/log",
    "python -m roleradar --config /tmp/cfg.toml schedule-approval verify --file /tmp/a.json",
    "python -m roleradar --config /tmp/cfg.toml eval-report --days 7",
    "python -m roleradar --config /tmp/cfg.toml probe-mcp --source careersdenmark",
    "python -m roleradar --config /tmp/cfg.toml boards list",
]


def run(cmd: list[str], env: dict[str, str], timeout: int = 180) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=REPO, env=env, capture_output=True, text=True, timeout=timeout)


@pytest.fixture()
def detect(tmp_path: Path):
    """Stub launchctl + temp dirs + stub ps table; yields (env, state, table,
    spawned-pids list). Fake workers are real disposable sleeps registered in
    the table; everything is killed at teardown."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "launchctl").write_text(LAUNCHCTL_STUB)
    (bin_dir / "launchctl").chmod(0o755)
    state = tmp_path / "stub-state"
    state.mkdir()
    table = tmp_path / "ps-table"
    table.write_text("")
    config = tmp_path / "config.toml"
    config.write_text(CONFIG)
    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{bin_dir}:{env['PATH']}",
            "STUB_STATE": str(state),
            "ROLERADAR_PS_TABLE": str(table),
            "ROLERADAR_REPO_DIR": str(REPO),
            "ROLERADAR_AGENT_DIR": str(tmp_path / "agents"),
            "ROLERADAR_STATE_DIR": str(tmp_path / "state"),
            "ROLERADAR_LOG_DIR": str(tmp_path / "logs"),
            "ROLERADAR_CONFIG": str(config),
            "ROLERADAR_SCHEDULER_APPROVAL": str(tmp_path / "state" / "scheduler-approval.json"),
            "ROLERADAR_UV_BIN": REAL_UV,
        }
    )
    spawned: list[int] = []

    def spawn(argv0: str, ignore_term: bool = False) -> int:
        """Spawn a disposable sleep whose command line is exactly `argv0 60`
        and register it in the stub ps table. The intermediate shell exits
        immediately, so the fake is reparented to launchd, which reaps it
        when it dies (a child of the test process would linger as a zombie
        and keep passing the stub ps liveness check). With ignore_term the
        fake ignores SIGTERM (an ignored signal survives exec), simulating a
        scheduler that will not shut down."""
        inner = 'trap "" TERM; exec -a "$0" sleep 60' if ignore_term else 'exec -a "$0" sleep 60'
        r = subprocess.run(
            [
                "bash",
                "-c",
                f"nohup bash -c '{inner}' \"$1\" >/dev/null 2>&1 & echo $!",
                "rr-spawn",
                argv0,
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        pid = int(r.stdout.strip())
        spawned.append(pid)
        with table.open("a") as fh:
            fh.write(f"{pid} {argv0} 60\n")
        time.sleep(0.1)
        return pid

    yield env, state, table, spawn, spawned

    for pid in spawned:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, 9)
    # fake spawned by the stub launchctl during bootstrap
    fake = state / "fake.pid"
    if fake.exists():
        with contextlib.suppress(ProcessLookupError, ValueError):
            os.kill(int(fake.read_text().strip()), 9)


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def scheduler_status(env: dict[str, str]) -> subprocess.CompletedProcess:
    return run(["bash", str(SCHEDULER), "status"], env)


@pytest.mark.parametrize("argv0", SCHEDULER_FORMS)
def test_status_detects_every_supported_scheduler_argv_form(detect, argv0: str) -> None:
    env, _state, _table, spawn, _spawned = detect
    pid = spawn(argv0)
    r = scheduler_status(env)
    assert r.returncode == 0, r.stderr
    assert "RUNNING" in r.stdout, r.stdout
    assert str(pid) in r.stdout


def test_status_reports_absent_workers(detect) -> None:
    env, _state, _table, _spawn, _spawned = detect
    r = scheduler_status(env)
    assert r.returncode == 0
    assert "no 'roleradar schedule' process running" in r.stdout


@pytest.mark.parametrize("argv0", NON_SCHEDULER_FORMS)
def test_status_ignores_unrelated_and_other_subcommand_processes(detect, argv0: str) -> None:
    env, _state, _table, spawn, _spawned = detect
    spawn(argv0)
    r = scheduler_status(env)
    assert r.returncode == 0
    assert "RUNNING" not in r.stdout, r.stdout
    assert "no 'roleradar schedule' process running" in r.stdout


def test_ensure_stopped_fails_for_released_config_form_scheduler(detect) -> None:
    """Regression: the old substring detection let ensure-stopped PASS while
    a `--config … schedule` scheduler was running (migration hazard)."""
    env, _state, _table, spawn, _spawned = detect
    spawn("python -m roleradar --config /tmp/cfg.toml schedule --tick-seconds 300")
    r = run(["bash", str(SCHEDULER), "ensure-stopped"], env)
    assert r.returncode == 1
    assert "FAIL" in r.stderr


def test_ensure_stopped_passes_with_no_scheduler(detect) -> None:
    env, _state, _table, _spawn, _spawned = detect
    r = run(["bash", str(SCHEDULER), "ensure-stopped"], env)
    assert r.returncode == 0, r.stderr


def test_ensure_stopped_passes_with_unrelated_substring_process(detect) -> None:
    env, _state, _table, spawn, _spawned = detect
    spawn("tail -f /tmp/roleradar schedule notes.txt")
    r = run(["bash", str(SCHEDULER), "ensure-stopped"], env)
    assert r.returncode == 0, r.stderr


def test_start_refuses_duplicate_workers_in_any_argv_form(detect) -> None:
    env, _state, _table, spawn, _spawned = detect
    pid_a = spawn("python -m roleradar --config /tmp/cfg.toml schedule --tick-seconds 300")
    pid_b = spawn("/opt/homebrew/bin/uv run python -m roleradar --config /tmp/cfg.toml schedule")
    r = run(["bash", str(SCHEDULER), "start"], env)
    assert r.returncode == 1
    assert "refused" in r.stderr
    assert str(pid_a) in r.stderr and str(pid_b) in r.stderr


def test_start_post_bootstrap_check_sees_released_argv_form(detect) -> None:
    """Regression: the production start script exited 1 with 'launchctl
    reports started but no process found' because its process search could
    not see the `--config … schedule` argv the job actually runs."""
    env, _state, _table, _spawn, _spawned = detect
    env["STUB_SPAWN_ARGV"] = (
        "/opt/homebrew/bin/uv run python -m roleradar --config /tmp/cfg.toml "
        "schedule --tick-seconds 300 --max-pages 2 --approval-file /tmp/a.json"
    )
    r = run(["bash", str(SCHEDULER), "approve"], env)
    assert r.returncode == 0, r.stderr
    r = run(["bash", str(SCHEDULER), "start"], env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "running" in r.stdout
    assert "no process found" not in r.stderr


def test_stop_signals_only_verified_scheduler_processes(detect) -> None:
    """Regression: the old stop used `pkill -f "roleradar schedule"`, which
    killed an unrelated process containing the substring while missing the
    real `--config … schedule` scheduler."""
    env, _state, _table, spawn, _spawned = detect
    scheduler_pid = spawn("python -m roleradar --config /tmp/cfg.toml schedule --tick-seconds 300")
    unrelated_pid = spawn("tail -f /tmp/roleradar schedule notes.txt")
    # job not loaded (stub launchctl exits 113) => manual-stop path
    r = run(["bash", str(SCHEDULER), "stop"], env)
    assert r.returncode == 0, r.stderr
    deadline = time.time() + 5
    while alive(scheduler_pid) and time.time() < deadline:
        time.sleep(0.1)
    assert not alive(scheduler_pid), "verified scheduler was not signalled"
    assert alive(unrelated_pid), "unrelated process was signalled"


def test_stop_reports_running_scheduler_it_cannot_verify(detect) -> None:
    """Safe failure: a scheduler that stays alive past the grace period is
    reported, never silently declared stopped."""
    env, _state, _table, spawn, _spawned = detect
    pid = spawn(
        "python -m roleradar --config /tmp/cfg.toml schedule --tick-seconds 300",
        ignore_term=True,
    )
    r = run(["bash", str(SCHEDULER), "stop"], env, timeout=60)
    assert r.returncode == 1
    assert "still running" in r.stderr
    assert str(pid) in r.stderr
    assert alive(pid)


def test_ensure_stopped_fails_for_interpreter_option_form(detect) -> None:
    """Codex PR #38 P2 regression: `python -u -m roleradar … schedule` puts
    an interpreter option before `-m`; the matcher must still see it, or
    ensure-stopped passes while the scheduler runs."""
    env, _state, _table, spawn, _spawned = detect
    spawn("python -u -m roleradar --config /tmp/cfg.toml schedule --tick-seconds 300")
    r = run(["bash", str(SCHEDULER), "ensure-stopped"], env)
    assert r.returncode == 1
    assert "FAIL" in r.stderr


def _spawn_real(table: Path, argv: list[str]) -> subprocess.Popen[bytes]:
    """Spawn a REAL process and register its real `ps` command line in the
    stub table (Codex P1 reproductions: the process's actual command line
    contains the scheduler tokens as data)."""
    p = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.2)
    real = subprocess.run(
        ["ps", "-o", "command=", "-p", str(p.pid)], capture_output=True, text=True
    ).stdout.strip()
    assert real, "real process vanished before registration"
    with table.open("a") as fh:
        fh.write(f"{p.pid} {real}\n")
    return p


def test_p1_unrelated_shell_with_scheduler_tokens_in_its_script(detect) -> None:
    """Codex PR #38 P1 reproduction: an ordinary `bash -c` whose script merely
    contains `python -m roleradar --config … schedule` as data. The matcher
    must anchor on the executable, so status/ensure-stopped ignore it and
    stop never signals it."""
    env, _state, table, _spawn, _spawned = detect
    script = "sleep 60; echo done; # python -m roleradar --config /tmp/cfg.toml schedule"
    proc = _spawn_real(table, ["bash", "-c", script])
    try:
        r = scheduler_status(env)
        assert "RUNNING" not in r.stdout, r.stdout
        r = run(["bash", str(SCHEDULER), "ensure-stopped"], env)
        assert r.returncode == 0, r.stderr
        r = run(["bash", str(SCHEDULER), "stop"], env)
        assert r.returncode == 0, r.stderr
        assert proc.poll() is None, f"unrelated shell was signalled (exit {proc.poll()})"
    finally:
        proc.kill()
        proc.wait()


def test_p1_python_c_script_with_scheduler_tokens_in_its_code(detect) -> None:
    """Codex PR #38 P1 variant: a real Python process running `-c` code that
    contains the scheduler tokens in a comment. `-c` means no module run, so
    it must not be detected or signalled."""
    env, _state, table, _spawn, _spawned = detect
    code = "import time; time.sleep(60)  # python -m roleradar --config /tmp/cfg.toml schedule"
    proc = _spawn_real(table, [sys.executable, "-c", code])
    try:
        r = scheduler_status(env)
        assert "RUNNING" not in r.stdout, r.stdout
        r = run(["bash", str(SCHEDULER), "stop"], env)
        assert r.returncode == 0, r.stderr
        assert proc.poll() is None, (
            f"unrelated python -c process was signalled (exit {proc.poll()})"
        )
    finally:
        proc.kill()
        proc.wait()


# ---------------------------------------------------------------------------
# ops/host.sh update quiescence writer gate (same defect class)
# ---------------------------------------------------------------------------


def host_writer_pids(env: dict[str, str]) -> str:
    """Source ops/host.sh (its dispatch is guarded by BASH_SOURCE) and call
    the writer-scan helper directly."""
    r = subprocess.run(
        ["bash", "-c", f'source "{HOST}" >/dev/null 2>&1; roleradar_writer_pids'],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r.returncode == 0, r.stderr
    return r.stdout


WRITER_FORMS = [
    "python -m roleradar --config /tmp/cfg.toml ingest --all",
    "python -m roleradar --config=/tmp/cfg.toml schedule --tick-seconds 300",
    "/opt/homebrew/bin/uv run python -m roleradar --config /tmp/cfg.toml serve --host 127.0.0.1",
    "python -m roleradar --config /tmp/cfg.toml retention --all",
    "python -m roleradar --config /tmp/cfg.toml reconcile-matches",
    "python -m roleradar --config /tmp/cfg.toml matches split --vacancy 1",
    "python /tmp/venv/bin/roleradar --config /tmp/cfg.toml ingest --source freehire",
    "python -u -m roleradar --config /tmp/cfg.toml ingest --all",
]


@pytest.mark.parametrize("argv0", WRITER_FORMS)
def test_host_writer_gate_detects_released_argv_forms(detect, argv0: str) -> None:
    """Regression: the old `pgrep -f "roleradar (ingest|…|serve)"` substring
    missed every `--config`-before-subcommand writer."""
    env, _state, _table, spawn, _spawned = detect
    pid = spawn(argv0)
    out = host_writer_pids(env)
    assert str(pid) in out.split()


@pytest.mark.parametrize("argv0", NON_WRITER_FORMS)
def test_host_writer_gate_ignores_non_writers(detect, argv0: str) -> None:
    env, _state, _table, spawn, _spawned = detect
    spawn(argv0)
    out = host_writer_pids(env)
    assert out.strip() == "", out


def test_host_writer_gate_empty_when_no_processes(detect) -> None:
    env, _state, _table, _spawn, _spawned = detect
    assert host_writer_pids(env).strip() == ""
