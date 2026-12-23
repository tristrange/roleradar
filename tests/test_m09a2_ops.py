"""M09A.2 ops tooling tests (ADR 0009, brief 09a.2).

Drives the shell coordinators (ops/host.sh, ops/web-wrapper.sh,
ops/scheduler.sh, ops/log-rotate.sh, ops/backup.sh, ops/restore.sh) with
temporary directories and STUB launchctl/docker/tailscale/open/uv commands —
no real LaunchAgents are installed, no real tailnet or Docker state is
touched, and all database work uses the disposable roleradar_test database
or a disposable drill database with synthetic rows only.
"""

from __future__ import annotations

import os
import plistlib
import shutil
import stat
import subprocess
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
OPS = REPO / "ops"
DSN_TEST = "postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_test"
LIBPQ_TEST = "postgresql://roleradar:roleradar@127.0.0.1:5432/roleradar_test"
REAL_UV = shutil.which("uv") or "/opt/homebrew/bin/uv"


def lint_plist(path: Path) -> None:
    """Validate a rendered plist cross-platform (plistlib), plus `plutil -lint`
    when the macOS tool exists (CI runners are Linux)."""
    with path.open("rb") as fh:
        data = plistlib.load(fh)
    assert data["Label"]
    if shutil.which("plutil"):
        r = run(["plutil", "-lint", str(path)], os.environ.copy())
        assert r.returncode == 0 and "OK" in r.stdout, r.stdout + r.stderr


def run(
    cmd: list[str], env: dict[str, str], cwd: Path = REPO, timeout: int = 180
) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)


def alembic_head() -> str:
    r = run(["uv", "run", "--no-sync", "alembic", "heads"], os.environ.copy())
    assert r.returncode == 0, r.stderr
    return r.stdout.split()[0]


HEAD = alembic_head()


# ---------------------------------------------------------------------------
# Stub commands
# ---------------------------------------------------------------------------

LAUNCHCTL_STUB = """#!/usr/bin/env bash
echo "launchctl $*" >> "$STUB_STATE/launchctl.log"
cmd="$1"; shift
case "$cmd" in
  list)
    label="$1"
    if [ "${STUB_LAUNCHCTL_LIST_FAIL:-0}" = "1" ]; then exit 77; fi
    if [ -f "$STUB_STATE/loaded-$label" ]; then
      printf '{\n\t"Label" = "%s";\n' "$label"
      if [ -f "$STUB_STATE/running-$label" ]; then
        pid="$(cat "$STUB_STATE/web-wrapper.pid" 2>/dev/null || echo 4242)"
        printf '\t"PID" = %s;\n' "$pid"
      fi
      printf '}\n'
      exit 0
    fi
    exit 113
    ;;
  bootstrap)
    last=""
    for a in "$@"; do last="$a"; done
    label="$(basename "$last" .plist)"
    touch "$STUB_STATE/loaded-$label"
    # a job starts at bootstrap when RunAtLoad=true OR KeepAlive=true
    ral=$(grep -A1 '<key>RunAtLoad</key>' "$last" | grep -c true || true)
    ka=$(grep -A1 '<key>KeepAlive</key>' "$last" | grep -c true || true)
    if [ "$ral" -ge 1 ] || [ "$ka" -ge 1 ]; then
      touch "$STUB_STATE/running-$label"
      if [ "$label" = "com.roleradar.scheduler" ]; then
        nohup bash -c 'exec -a "roleradar schedule" sleep 120' >/dev/null 2>&1 &
        echo $! > "$STUB_STATE/scheduler-fake.pid"
        # register the fake in the stub ps table so the wrapper's
        # executable-anchored process detection can see it (and only it);
        # the command line starts with the executable, as real ps shows
        echo "$! python -m roleradar --config /tmp/cfg.toml schedule --tick-seconds 300" \
          >> "${ROLERADAR_PS_TABLE:-$STUB_STATE/ps-table}"
      fi
      if [ "$label" = "com.roleradar.web" ] && [ "${STUB_LAUNCHCTL_RUN_WEB:-0}" = "1" ]; then
        # simulate launchd actually running the job: run the real wrapper with
        # the inherited (test) environment (STUB_WRAPPER marks it for the uv stub)
        STUB_WRAPPER=1 nohup bash "$ROLERADAR_REPO_DIR/ops/web-wrapper.sh" \
          >"$STUB_STATE/wrapper.out" 2>&1 &
        echo $! > "$STUB_STATE/web-wrapper.pid"
        if [ "${STUB_FAIL_BOOTOUT_AFTER_WEB_START:-0}" = "1" ]; then
          touch "$STUB_STATE/bootout-after-start"
        fi
      fi
    fi
    exit 0
    ;;
  bootout)
    label="${1##*/}"  # target arg is gui/UID/label (single argument)
    if [ "${STUB_LAUNCHCTL_BOOTOUT_FAIL:-0}" = "1" ]; then exit 1; fi
    if [ -f "$STUB_STATE/bootout-after-start" ]; then exit 1; fi
    rm -f "$STUB_STATE/loaded-$label" "$STUB_STATE/running-$label"
    if [ "$label" = "com.roleradar.scheduler" ] && [ -f "$STUB_STATE/scheduler-fake.pid" ]; then
      kill -TERM "$(cat "$STUB_STATE/scheduler-fake.pid")" 2>/dev/null || true
      rm -f "$STUB_STATE/scheduler-fake.pid"
    fi
    if [ "$label" = "com.roleradar.web" ] && [ -f "$STUB_STATE/web-wrapper.pid" ]; then
      kill -TERM "$(cat "$STUB_STATE/web-wrapper.pid")" 2>/dev/null || true
      rm -f "$STUB_STATE/web-wrapper.pid"
    fi
    exit 0
    ;;
  start) exit 0 ;;
esac
exit 0
"""

DOCKER_STUB = """#!/usr/bin/env bash
echo "docker $*" >> "$STUB_STATE/docker.log"
mode="${STUB_DOCKER_MODE:-ok}"
if [ "$1" = "--context" ]; then
  shift 2   # any --context value is accepted and logged; `context show`
            # reports STUB_CONTEXT, so a wrong expected context is caught by
            # the wrapper's effective-context check
fi
case "$1" in
  info)
    if [ "$mode" = "fail" ]; then exit 1; fi
    if [ "$mode" = "flaky" ]; then
      now=$(date +%s)
      ready=$(cat "$STUB_STATE/docker_ready_at" 2>/dev/null || echo 0)
      [ "$now" -ge "$ready" ] && exit 0
      exit 1
    fi
    exit 0
    ;;
  context)
    case "$2" in
      show) echo "${STUB_CONTEXT:-desktop-linux}"; exit 0 ;;
      inspect) [ "$3" = "${STUB_CONTEXT:-desktop-linux}" ] && exit 0; exit 1 ;;
    esac
    exit 0
    ;;
  image) # docker image inspect IMG
    if [ "${STUB_IMAGE_ABSENT:-0}" = "1" ]; then exit 1; fi
    [ "$3" = "${STUB_IMAGE:-postgres:17}" ] && exit 0
    exit 1
    ;;
  volume)
    if [ "${STUB_VOLUME_ABSENT:-0}" = "1" ]; then exit 1; fi
    exit 0
    ;;
  inspect)
    if [ "${STUB_CONTAINER_ABSENT:-0}" = "1" ]; then exit 1; fi
    "${ROLERADAR_PYTHON_BIN:-python3}" - "$STUB_STATE" <<'PYDOCKER'
import json
import os
import sys
from pathlib import Path

state = Path(sys.argv[1])
custom = state / "container.json"
bindings = [{"HostIp": "127.0.0.1", "HostPort": "5432"}]
running = os.getenv("STUB_COMPOSE_STATE", "running") != "exited"
if custom.exists():
    container = json.loads(custom.read_text())
else:
    container = {
        "Id": "a" * 64,
        "Config": {
            "Image": os.getenv("STUB_IMAGE", "postgres:17"),
            "Labels": {
                "com.docker.compose.project": os.getenv("STUB_PROJECT", "roleradar"),
                "com.docker.compose.service": "db",
            },
        },
        "Mounts": [{
            "Type": "volume",
            "Name": os.getenv("STUB_VOLUME", "roleradar_pgdata"),
            "Destination": os.getenv("STUB_VOLUME_DEST", "/var/lib/postgresql/data"),
        }],
        "State": {"Running": running},
        "HostConfig": {"PortBindings": {"5432/tcp": bindings}},
        "NetworkSettings": {"Ports": {"5432/tcp": bindings if running else []}},
    }
if (state / "compose-state").exists():
    container["State"]["Running"] = True
    container["NetworkSettings"]["Ports"]["5432/tcp"] = bindings
    if os.getenv("STUB_REPLACE_STARTED_ID") == "1":
        container["Id"] = "b" * 64
print(json.dumps(container))
PYDOCKER
    exit $?
    ;;
  start)
    if [ -n "${STUB_DOCKER_START_SLEEP:-}" ]; then sleep "$STUB_DOCKER_START_SLEEP"; fi
    echo running > "$STUB_STATE/compose-state"
    exit 0
    ;;
  compose)
    case "$4" in
      ps)
        st="$(cat "$STUB_STATE/compose-state" 2>/dev/null || echo "${STUB_COMPOSE_STATE:-running}")"
        case "$st" in
          running) echo '[{"Name":"roleradar-db","State":"running"}]' ;;
          exited)  echo '[{"Name":"roleradar-db","State":"exited"}]' ;;
          absent)  echo '[]' ;;
        esac
        exit 0
        ;;
      up)
        exit 1
        ;;
      port)
        if [ "${STUB_PORT:-127.0.0.1:5432}" = "none" ]; then exit 1; fi
        echo "${STUB_PORT:-127.0.0.1:5432}"
        exit 0
        ;;
    esac
    exit 0
    ;;
esac
exit 0
"""

TAILSCALE_STUB = """#!/usr/bin/env bash
# Real `tailscale serve status --json` schema (ipn.ServeConfig): Web entries
# nest Handlers -> {"/": {"Proxy": ...}}; Funnel lives in AllowFunnel.
echo "tailscale $*" >> "$STUB_STATE/tailscale.log"
if [ "$1" = "serve" ] && [ "$2" = "status" ]; then
  if [ "${STUB_SERVE_JSON+x}" = "x" ]; then
    printf '%s' "$STUB_SERVE_JSON"
    exit "${STUB_SERVE_RC:-0}"
  fi
  if [ -f "$STUB_STATE/serve-off" ]; then
    echo '{}'
    exit 0
  fi
  if [ "${STUB_SERVE_MAPPED:-0}" = "1" ]; then
    echo '{"TCP":{"443":{"HTTPS":true}},"Web":{"mac-magic.example.ts.net:443":{"Handlers":{"/":{"Proxy":"http://127.0.0.1:8000"}}}},"AllowFunnel":{"mac-magic.example.ts.net:443":true}}'
  else
    echo '{}'
  fi
  exit 0
fi
if [ "$1" = "serve" ]; then
  echo "off $*" >> "$STUB_STATE/serve-off.log"
  touch "$STUB_STATE/serve-off"
  exit 0
fi
exit 0
"""

OPEN_STUB = """#!/usr/bin/env bash
echo "open $*" >> "$STUB_STATE/open.log"
exit 0
"""

NPM_STUB = """#!/usr/bin/env bash
echo "npm $*" >> "$STUB_STATE/npm.log"
if [ "$1" = "ci" ]; then exit 0; fi
if [ "$1" = "run" ] && [ "$2" = "build" ]; then
  mkdir -p dist/assets
  echo '<html>built by stub</html>' > dist/index.html
  echo 'stub-asset' > dist/assets/app-deadbeef.js
  exit 0
fi
exit 0
"""

UV_STUB = """#!/usr/bin/env bash
if [ "${STUB_UV_INTERCEPT_SYNC:-0}" = "1" ] && [ "$1" = "sync" ]; then
  echo "stub-uv: intercepted sync" >> "$STUB_STATE/uv-sync.log"
  exit 0
fi
if [ "$1" = "run" ]; then
  for a in "$@"; do
    if [ "$a" = "serve" ]; then
      mode="${STUB_UV_SERVE_MODE:-}"
      if [ "${STUB_WRAPPER:-0}" = "1" ]; then
        mode="${STUB_WRAPPER_UV_SERVE_MODE:-$mode}"
      fi
      case "$mode" in
        die)
          echo "stub-uv: serve (die)"
          exit 0
          ;;
        stay)
          echo "stub-uv: serve (stay)"
          exec sleep 300
          ;;
        nobind)
          exec sleep 300
          ;;
        competitor)
          port=""
          prev=""
          for a in "$@"; do
            if [ "$prev" = "--port" ]; then port="$a"; fi
            prev="$a"
          done
          python3 - "$port" >"$STUB_STATE/competitor.out" 2>&1 <<'PYEOF' &
import http.server, json, sys
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({
            "status": "ready",
            "release": "9.9.9+cafecafe",
            "schema_revision": "0008_vacancy_decisions",
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a):
        pass
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
PYEOF
          echo $! > "$STUB_STATE/competitor.pid"
          wait
          exit 0
          ;;
      esac
      if [ "${STUB_UV_INTERCEPT_SERVE:-0}" = "1" ]; then
        echo "stub-uv: intercepted serve (no real server started)"
        exit 0
      fi
    fi
  done
fi
exec "__REAL_UV__" "$@"
""".replace("__REAL_UV__", REAL_UV)


@pytest.fixture()
def stubs(tmp_path: Path) -> dict[str, str]:
    """A PATH with stub launchctl/docker/tailscale/open/uv/npm plus state dir."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    state = tmp_path / "stub-state"
    state.mkdir()
    (bin_dir / "launchctl").write_text(LAUNCHCTL_STUB)
    (bin_dir / "docker").write_text(DOCKER_STUB)
    (bin_dir / "tailscale").write_text(TAILSCALE_STUB)
    (bin_dir / "open").write_text(OPEN_STUB)
    (bin_dir / "uv").write_text(UV_STUB)
    (bin_dir / "npm").write_text(NPM_STUB)
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["STUB_STATE"] = str(state)
    # per-test stub ps table (the session default ROLERADAR_PS_BIN from
    # conftest reads it); keeps detection isolated from real processes
    env["ROLERADAR_PS_TABLE"] = str(state / "ps-table")
    return env


def stub_bin(env: dict[str, str], name: str) -> str:
    """Absolute path of a stub command in the fixture PATH."""
    return str(Path(env["PATH"].split(":")[0]) / name)


def write_config(path: Path, port: int = 18095) -> Path:
    path.write_text(
        "[database]\n"
        f'url = "{DSN_TEST}"\n'
        "\n[api]\n"
        'host = "127.0.0.1"\n'
        f"port = {port}\n"
        "\n[sources.freehire]\n"
        "enabled = false\n"
        'base_url = "https://freehire.test/api/v1/jobs/search"\n'
        "page_size = 5\n"
        'display_name = "Freehire"\n'
        'site_url = "https://freehire.test"\n'
    )
    return path


def write_host_env(
    path: Path,
    *,
    release: Path,
    config: Path,
    port: int,
    head: str = HEAD,
    dsn: str = DSN_TEST,
    budget: int = 30,
    retry: int = 2,
    env: dict[str, str] | None = None,
    extra: str = "",
) -> Path:
    """Write a host env; when `env` (the stubs fixture env) is given, pin the
    executable overrides to ABSOLUTE paths (stubs for launchd/docker/
    tailscale/open/uv, real psql/pg_isready/curl, the repo venv python) so the
    scripts never depend on the inherited PATH."""
    bins = ""
    if env is not None:
        bins = (
            f'ROLERADAR_LAUNCHCTL_BIN="{stub_bin(env, "launchctl")}"\n'
            f'ROLERADAR_DOCKER_BIN="{stub_bin(env, "docker")}"\n'
            f'ROLERADAR_TAILSCALE_BIN="{stub_bin(env, "tailscale")}"\n'
            f'ROLERADAR_OPEN_BIN="{stub_bin(env, "open")}"\n'
            f'ROLERADAR_UV_BIN="{stub_bin(env, "uv")}"\n'
            f'ROLERADAR_PSQL_BIN="{shutil.which("psql") or "/usr/bin/psql"}"\n'
            f'ROLERADAR_PG_ISREADY_BIN="{shutil.which("pg_isready") or "/usr/bin/pg_isready"}"\n'
            f'ROLERADAR_CURL_BIN="{shutil.which("curl") or "/usr/bin/curl"}"\n'
            f'ROLERADAR_PYTHON_BIN="{REPO / ".venv" / "bin" / "python"}"\n'
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'ROLERADAR_RELEASE_DIR="{release}"\n'
        f'ROLERADAR_CONFIG="{config}"\n'
        f'ROLERADAR_DATABASE_URL="{dsn}"\n'
        'EXPECTED_COMPOSE_PROJECT="roleradar"\n'
        'EXPECTED_COMPOSE_CONTAINER="roleradar-db"\n'
        'EXPECTED_COMPOSE_VOLUME="roleradar_pgdata"\n'
        'EXPECTED_COMPOSE_IMAGE="postgres:17"\n'
        'EXPECTED_DATABASE="roleradar_test"\n'
        f'EXPECTED_ALEMBIC_HEAD="{head}"\n'
        f"ROLERADAR_WEB_PORT={port}\n"
        f"ROLERADAR_STARTUP_BUDGET_SECONDS={budget}\n"
        f"ROLERADAR_RETRY_DELAY_MAX_SECONDS={retry}\n"
        f"{bins}{extra}"
    )
    path.chmod(0o600)
    return path


def prep_marker(release: Path) -> str:
    """Mirror of ops/host.sh's staged-prep marker: sha256(uv.lock hash +
    frontend-sources digest)."""
    import hashlib

    lock_hash = hashlib.sha256((release / "uv.lock").read_bytes()).hexdigest()
    root = release / "frontend"
    h = hashlib.sha256()
    files: list[Path] = []
    for base in (
        "package.json",
        "package-lock.json",
        "index.html",
        "vite.config.ts",
        "vite.config.js",
        "vite.config.mts",
        "tsconfig.json",
        "tsconfig.app.json",
        "tsconfig.node.json",
    ):
        p = root / base
        if p.is_file():
            files.append(p)
    for d in ("src", "public"):
        dp = root / d
        if dp.is_dir():
            for dirpath, _dirs, names in os.walk(dp):
                for n in names:
                    files.append(Path(dirpath) / n)
    for p in sorted(set(files)):
        h.update(os.path.relpath(p, root).encode())
        h.update(b"\0")
        h.update(hashlib.sha256(p.read_bytes()).digest())
    return hashlib.sha256(f"{lock_hash}\n{h.hexdigest()}\n".encode()).hexdigest()


def wait_for(path: Path, needle: str, timeout: float = 15.0) -> str:
    """Poll a (rotator-written) log file until it contains needle."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if path.exists():
            text = path.read_text(errors="replace")
            if needle in text:
                return text
        time.sleep(0.2)
    return path.read_text(errors="replace") if path.exists() else ""


def base_env(stubs: dict[str, str], tmp_path: Path, port: int = 18097) -> dict[str, str]:
    env = dict(stubs)
    env.update(
        {
            "ROLERADAR_REPO_DIR": str(REPO),
            "ROLERADAR_AGENT_DIR": str(tmp_path / "agents"),
            "ROLERADAR_STATE_DIR": str(tmp_path / "state"),
            "ROLERADAR_LOG_DIR": str(tmp_path / "logs"),
            "ROLERADAR_HOST_ENV": str(tmp_path / "state" / "host.env"),
            "STUB_UV_INTERCEPT_SERVE": "1",
        }
    )
    return env


# ---------------------------------------------------------------------------
# Syntax + plist rendering
# ---------------------------------------------------------------------------


def test_all_ops_scripts_pass_bash_syntax_check() -> None:
    for script in sorted(OPS.glob("*.sh")):
        r = run(["bash", "-n", str(script)], os.environ.copy())
        assert r.returncode == 0, f"{script}: {r.stderr}"


def test_web_plist_render_disarmed_and_armed_lint_clean(
    stubs: dict[str, str], tmp_path: Path
) -> None:
    env = base_env(stubs, tmp_path)
    for mode, expect_true in (("disarmed", False), ("armed", True)):
        out = tmp_path / f"web-{mode}.plist"
        r = run(["bash", str(OPS / "host.sh"), "render", mode, str(out)], env)
        assert r.returncode == 0, r.stderr
        text = out.read_text()
        assert "__RUN_AT_LOAD__" not in text and "__KEEP_ALIVE__" not in text
        assert ("<true/>" in text) if expect_true else ("<false/>" in text)
        if expect_true:
            assert "<key>SuccessfulExit</key>" in text
            assert "<integer>60</integer>" in text  # ThrottleInterval >= 60
        else:
            assert "<key>SuccessfulExit</key>" not in text
        lint_plist(out)


def test_scheduler_plist_render_lint_clean_and_carries_approval_file(
    stubs: dict[str, str], tmp_path: Path
) -> None:
    env = dict(stubs)
    env.update(
        {
            "ROLERADAR_REPO_DIR": str(REPO),
            "ROLERADAR_AGENT_DIR": str(tmp_path / "agents"),
            "ROLERADAR_STATE_DIR": str(tmp_path / "state"),
            "ROLERADAR_LOG_DIR": str(tmp_path / "logs"),
            "ROLERADAR_SCHEDULER_APPROVAL": str(tmp_path / "state" / "scheduler-approval.json"),
            "ROLERADAR_CONFIG": str(write_config(tmp_path / "config.toml")),
        }
    )
    out = tmp_path / "sched.plist"
    r = run(["bash", str(OPS / "scheduler.sh"), "render", "false", str(out)], env)
    assert r.returncode == 0, r.stderr
    text = out.read_text()
    assert "--approval-file" in text
    assert str(tmp_path / "state" / "scheduler-approval.json") in text
    # the job runs the SAME explicitly approved config the approval hashed
    assert "--config" in text
    assert str(tmp_path / "config.toml") in text
    assert "<false/>" in text  # KeepAlive=false at install
    lint_plist(out)


# ---------------------------------------------------------------------------
# log-rotate.sh
# ---------------------------------------------------------------------------


def test_log_rotate_caps_files_and_keeps_rotations(tmp_path: Path) -> None:
    log = tmp_path / "logs" / "web.log"
    env = os.environ.copy()
    proc = subprocess.Popen(
        ["bash", str(OPS / "log-rotate.sh"), str(log), "5000", "3"],
        stdin=subprocess.PIPE,
        env=env,
    )
    assert proc.stdin is not None
    total = 0
    for _ in range(14):
        chunk = b"x" * 3000
        proc.stdin.write(chunk)
        proc.stdin.flush()
        total += len(chunk)
        time.sleep(0.05)
    proc.stdin.close()
    assert proc.wait(timeout=30) == 0
    files = sorted(log.parent.glob("web.log*"))
    names = [f.name for f in files]
    # bounded: active file + exactly 3 rotations; older data retired
    assert names == ["web.log", "web.log.1", "web.log.2", "web.log.3"], names
    assert not (log.parent / "web.log.4").exists()
    sizes = {f.name: f.stat().st_size for f in files}
    # retained bytes are a subset of what was written (window discards the rest)
    assert 0 < sum(sizes.values()) <= total
    for size in sizes.values():
        assert size <= 5000 + 65536  # cap + at most one read chunk
    assert stat.S_IMODE(log.stat().st_mode) == 0o600
    assert stat.S_IMODE(log.parent.stat().st_mode) == 0o700


# ---------------------------------------------------------------------------
# web-wrapper.sh preflight behavior
# ---------------------------------------------------------------------------


def _wrapper_env(stubs, tmp_path, port, **kwargs) -> tuple[dict[str, str], Path, Path]:
    env = base_env(stubs, tmp_path, port)
    config = write_config(tmp_path / "config.toml", port=port)
    # A fake release dir (symlinks to the repo + a built dist): the checkout's
    # frontend/dist is git-ignored and absent in the CI test job.
    rel = _fake_release(tmp_path)
    kwargs.setdefault("env", stubs)
    host_env = write_host_env(
        Path(env["ROLERADAR_HOST_ENV"]), release=rel, config=config, port=port, **kwargs
    )
    return env, host_env, config


def test_wrapper_missing_host_env_blocks_without_restart(stubs, tmp_path) -> None:
    env = base_env(stubs, tmp_path, 18097)
    Path(env["ROLERADAR_HOST_ENV"]).parent.mkdir(parents=True, exist_ok=True)
    r = run(["bash", str(OPS / "web-wrapper.sh")], env)
    assert r.returncode == 0  # permanent failure: exit 0, no launchd restart
    status = (tmp_path / "state" / "web.status").read_text()
    assert status.startswith("blocked:") and "host env" in status


def test_wrapper_happy_path_preflight_then_exec(stubs, tmp_path) -> None:
    env, _host_env, _config = _wrapper_env(stubs, tmp_path, 18097)
    r = run(["bash", str(OPS / "web-wrapper.sh")], env, timeout=240)
    assert r.returncode == 0, r.stderr[-3000:]
    state = tmp_path / "state"
    assert (state / "web.status").read_text().startswith("running")
    assert (state / "web.pid").read_text().strip().isdigit()
    # release id = version + served-frontend digest (M09B can detect frontend
    # updates even when the package version is unchanged)
    release = (state / "web.release").read_text().strip()
    assert release.startswith("0.1.0+") and len(release) == len("0.1.0+") + 8
    # preflight output went to the ROTATED bootstrap log (bounded policy)
    berr = wait_for(tmp_path / "logs" / "web-bootstrap.err.log", "preflight OK")
    assert "preflight OK" in berr
    # server stream went through the rotator (bounded, owner-only)
    web_log = tmp_path / "logs" / "web.log"
    text = wait_for(web_log, "stub-uv: intercepted serve")
    assert "stub-uv: intercepted serve" in text
    assert stat.S_IMODE(web_log.stat().st_mode) == 0o600
    # logs never contain the DSN / credentials
    for name in ("web-bootstrap.log", "web-bootstrap.err.log", "web.log", "web.err.log"):
        p = tmp_path / "logs" / name
        if p.exists():
            assert "postgresql" not in p.read_text()
            assert ":roleradar@" not in p.read_text()


def test_wrapper_blocks_on_wrong_schema_head(stubs, tmp_path) -> None:
    env, _he, _c = _wrapper_env(stubs, tmp_path, 18098, head="deadbeef00")
    r = run(["bash", str(OPS / "web-wrapper.sh")], env, timeout=240)
    assert r.returncode == 0
    status = (tmp_path / "state" / "web.status").read_text()
    assert status.startswith("blocked:") and "schema revision mismatch" in status


def test_wrapper_blocks_on_bad_credentials(stubs, tmp_path) -> None:
    env, _he, _c = _wrapper_env(
        stubs,
        tmp_path,
        18099,
        dsn="postgresql+psycopg://roleradar:wrongpass@127.0.0.1:5432/roleradar_test",
    )
    r = run(["bash", str(OPS / "web-wrapper.sh")], env, timeout=240)
    assert r.returncode == 0
    status = (tmp_path / "state" / "web.status").read_text()
    assert status.startswith("blocked:") and "credentials" in status


def test_wrapper_refuses_occupied_port(stubs, tmp_path) -> None:
    port = 18100
    blocker = subprocess.Popen(
        ["python3", "-m", "http.server", str(port), "--bind", "127.0.0.1"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        time.sleep(1)
        env, _he, _c = _wrapper_env(stubs, tmp_path, port)
        r = run(["bash", str(OPS / "web-wrapper.sh")], env, timeout=240)
        assert r.returncode == 0
        status = (tmp_path / "state" / "web.status").read_text()
        assert status.startswith("blocked:") and "port" in status
    finally:
        blocker.terminate()
        blocker.wait(timeout=10)


def test_wrapper_refuses_duplicate_start(stubs, tmp_path) -> None:
    env, _he, _c = _wrapper_env(stubs, tmp_path, 18101)
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    sleeper = subprocess.Popen(["sleep", "60"])
    try:
        (state / "web.pid").write_text(str(sleeper.pid))
        (state / "web.cmd").write_text("sleep 60")
        r = run(["bash", str(OPS / "web-wrapper.sh")], env, timeout=240)
        assert r.returncode == 0
        status = (state / "web.status").read_text()
        assert status.startswith("blocked:") and "duplicate" in status
    finally:
        sleeper.terminate()
        sleeper.wait(timeout=10)


def test_wrapper_temporary_failure_exits_nonzero_for_throttled_restart(stubs, tmp_path) -> None:
    env, _he, _c = _wrapper_env(stubs, tmp_path, 18102, budget=3, retry=1)
    env["STUB_DOCKER_MODE"] = "fail"
    r = run(["bash", str(OPS / "web-wrapper.sh")], env, timeout=120)
    assert r.returncode == 1  # temporary: launchd restarts after ThrottleInterval
    status = (tmp_path / "state" / "web.status").read_text()
    assert status.startswith("temporary-failure:")
    # Docker Desktop was asked to start at login (stubbed open)
    assert (tmp_path / "stub-state" / "open.log").exists()
    # bounded: retries are capped by the 3 s budget with 1 s delays (at most
    # ~4 loop iterations, each probing the engine at most twice)
    info_calls = sum(
        1
        for line in (tmp_path / "stub-state" / "docker.log").read_text().splitlines()
        if " info" in line
    )
    assert 1 <= info_calls <= 10


def test_wrapper_recovers_when_dependency_arrives_late(stubs, tmp_path) -> None:
    port = 18103
    env, _he, _c = _wrapper_env(stubs, tmp_path, port, budget=30, retry=2)
    env["STUB_DOCKER_MODE"] = "flaky"
    ready_at = int(time.time()) + 4
    (tmp_path / "stub-state" / "docker_ready_at").write_text(str(ready_at))
    r = run(["bash", str(OPS / "web-wrapper.sh")], env, timeout=240)
    assert r.returncode == 0, r.stderr[-2000:]
    assert (tmp_path / "state" / "web.status").read_text().startswith("running")
    # bounded retry delays within the budget (logged to the rotated bootstrap log)
    berr = wait_for(tmp_path / "logs" / "web-bootstrap.err.log", "retrying in")
    assert "retrying in" in berr


# ---------------------------------------------------------------------------
# host.sh install/start/stop/status
# ---------------------------------------------------------------------------


def test_host_install_start_stop_status(stubs, tmp_path) -> None:
    port = 18110
    env, _host_env, _c = _wrapper_env(stubs, tmp_path, port)
    env["ROLERADAR_STOP_GRACE_SECONDS"] = "2"
    # install: disarmed registration
    r = run(["bash", str(OPS / "host.sh"), "install"], env)
    assert r.returncode == 0, r.stderr
    plist = tmp_path / "agents" / "com.roleradar.web.plist"
    assert plist.exists()
    text = plist.read_text()
    assert "<key>RunAtLoad</key>\n    <false/>" in text
    assert "SuccessfulExit" not in text
    assert "postgresql" not in text  # no secrets in LaunchAgent arguments
    lint_plist(plist)
    # start without host env vars complete? host.env exists here; pre-create a
    # blocked status that start must clear
    (tmp_path / "state").mkdir(parents=True, exist_ok=True)
    (tmp_path / "state" / "web.status").write_text("blocked: previous run\n")
    r = run(["bash", str(OPS / "host.sh"), "start"], env)
    assert r.returncode == 0, r.stderr
    text = plist.read_text()
    assert "<true/>" in text and "SuccessfulExit" in text
    assert not (tmp_path / "state" / "web.status").exists()  # cleared after repair
    assert (tmp_path / "stub-state" / "loaded-com.roleradar.web").exists()
    # status runs and reports all sections without crashing
    r = run(["bash", str(OPS / "host.sh"), "status"], env)
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert "launchd" in out and "listener" in out and "startup status" in out
    assert "database preflight" in out and "alembic current" in out
    assert "serve: web_mappings=0" in out  # sanitized: counts only, no hostname
    assert "mac-magic" not in out
    # stop: bootout + disarm
    r = run(["bash", str(OPS / "host.sh"), "stop"], env)
    assert r.returncode == 0, r.stderr
    assert "<false/>" in plist.read_text()
    assert "SuccessfulExit" not in plist.read_text()
    assert not (tmp_path / "stub-state" / "loaded-com.roleradar.web").exists()
    assert (tmp_path / "state" / "web.status").read_text() == "stopped\n"


def test_host_start_refuses_without_host_env(stubs, tmp_path) -> None:
    env = base_env(stubs, tmp_path, 18111)
    r = run(["bash", str(OPS / "host.sh"), "start"], env)
    assert r.returncode == 1
    assert "host env" in r.stderr or "does not define" in r.stderr


def test_host_stop_fails_when_process_still_draining(stubs, tmp_path) -> None:
    port = 18112
    env, _he, _c = _wrapper_env(stubs, tmp_path, port)
    env["ROLERADAR_STOP_GRACE_SECONDS"] = "2"
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    (tmp_path / "agents").mkdir(parents=True, exist_ok=True)
    run(
        [
            "bash",
            str(OPS / "host.sh"),
            "render",
            "armed",
            str(tmp_path / "agents" / "com.roleradar.web.plist"),
        ],
        env,
    )
    (tmp_path / "stub-state" / "loaded-com.roleradar.web").touch()
    sleeper = subprocess.Popen(["sleep", "60"])
    (state / "web.pid").write_text(str(sleeper.pid))
    (state / "web.cmd").write_text("sleep 60")
    try:
        r = run(["bash", str(OPS / "host.sh"), "stop"], env)
        assert r.returncode == 1  # failed stop: still draining
        assert "FAILED" in r.stderr
    finally:
        sleeper.terminate()
        sleeper.wait(timeout=10)


def test_failed_web_bootout_preserves_unrelated_stale_pid(stubs, tmp_path) -> None:
    port = 18112
    env, _he, _c = _wrapper_env(stubs, tmp_path, port)
    env["ROLERADAR_STOP_GRACE_SECONDS"] = "0"
    env["STUB_LAUNCHCTL_BOOTOUT_FAIL"] = "1"
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    (tmp_path / "agents").mkdir(parents=True, exist_ok=True)
    run(
        [
            "bash",
            str(OPS / "host.sh"),
            "render",
            "armed",
            str(tmp_path / "agents" / "com.roleradar.web.plist"),
        ],
        env,
    )
    (tmp_path / "stub-state" / "loaded-com.roleradar.web").touch()
    sleeper = subprocess.Popen(["sleep", "60"])
    (state / "web.pid").write_text(str(sleeper.pid))
    (state / "web.cmd").write_text("sleep 60")
    try:
        r = run(["bash", str(OPS / "host.sh"), "stop"], env)
        assert r.returncode == 1
        assert "FAILED" in r.stderr and "stopped and disarmed" not in r.stdout
        assert sleeper.poll() is None
        assert (state / "web.pid").read_text() == str(sleeper.pid)
    finally:
        sleeper.terminate()
        sleeper.wait(timeout=10)


# ---------------------------------------------------------------------------
# host.sh update (staged, gated) — happy path against the disposable DB
# ---------------------------------------------------------------------------


def _fake_release(tmp_path: Path) -> Path:
    rel = tmp_path / "release"
    rel.mkdir(exist_ok=True)
    for name in ("roleradar", "alembic", ".venv", "alembic.ini", "pyproject.toml", "uv.lock"):
        link = rel / name
        if not link.exists():
            link.symlink_to(REPO / name)
    fe = rel / "frontend"
    (fe / "src").mkdir(parents=True, exist_ok=True)
    (fe / "package.json").write_text('{"name":"roleradar-frontend","version":"0.1.0"}\n')
    (fe / "src" / "main.ts").write_text("// synthetic\n")
    dist = fe / "dist"
    dist.mkdir(parents=True, exist_ok=True)
    (dist / "index.html").write_text("<html>synthetic</html>")
    (dist / "assets").mkdir(exist_ok=True)
    (dist / "assets" / "app-01234567.js").write_text("synthetic-asset\n")
    (rel / ".m09a2-prepared").write_text(prep_marker(rel) + "\n")
    return rel


def test_host_update_happy_path_on_disposable_db(stubs, tmp_path) -> None:
    port = 18120
    env, host_env, _config = _wrapper_env(stubs, tmp_path, port)
    env["STUB_UV_INTERCEPT_SERVE"] = "0"  # the readiness probe runs a REAL server
    env["STUB_LAUNCHCTL_RUN_WEB"] = "1"  # the armed job really runs the wrapper
    env["ROLERADAR_STOP_GRACE_SECONDS"] = "3"
    env["ROLERADAR_UPDATE_VERIFY_SECONDS"] = "20"
    rel = _fake_release(tmp_path)
    try:
        r = run(
            ["bash", str(OPS / "host.sh"), "update", "--release", str(rel), "--allow-no-backup"],
            env,
            timeout=300,
        )
        assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-4000:]
        out = r.stdout
        assert "old release: 0.1.0" in out
        assert "schema now at:" in out
        assert "/ready answered 200 from the prepared release" in out
        assert "verified: managed listener" in out  # release serving verified before success
        assert "scheduler left stopped" in out
        # host env now points at the prepared release AND records the verified new head
        env_text = host_env.read_text()
        assert f'ROLERADAR_RELEASE_DIR="{rel}"' in env_text
        assert f'EXPECTED_ALEMBIC_HEAD="{HEAD}"' in env_text
        # the web job is armed again after the update
        plist = (tmp_path / "agents" / "com.roleradar.web.plist").read_text()
        assert "<true/>" in plist and "SuccessfulExit" in plist
    finally:
        pid_file = tmp_path / "stub-state" / "web-wrapper.pid"
        if pid_file.exists():
            subprocess.run(["kill", "-TERM", pid_file.read_text().strip()], capture_output=True)
            pid_file.unlink(missing_ok=True)


def _private_config(path: Path, port: int) -> Path:
    path.write_text(
        "[database]\n"
        f'url = "{DSN_TEST}"\n'
        "\n[api]\n"
        'host = "127.0.0.1"\n'
        f"port = {port}\n"
        'deployment_mode = "tailscale-serve"\n'
        'private_origin = "https://mac-magic.example.ts.net"\n'
        'tailscale_owner_login = "owner@example.com"\n'
        "\n[sources.freehire]\n"
        "enabled = false\n"
        'base_url = "https://freehire.test/api/v1/jobs/search"\n'
        "page_size = 5\n"
        'display_name = "Freehire"\n'
        'site_url = "https://freehire.test"\n'
    )
    return path


def test_host_update_local_probe_is_authenticated_in_private_mode(stubs, tmp_path) -> None:
    # P1 fix: the update's local /ready probe must supply the configured
    # boundary assertions in tailscale-serve mode (the endpoint is not
    # weakened) — otherwise a healthy private release would be killed.
    port = 18130
    env = base_env(stubs, tmp_path, port)
    env["STUB_UV_INTERCEPT_SERVE"] = "0"  # real server for the readiness probe
    env["STUB_LAUNCHCTL_RUN_WEB"] = "1"
    env["ROLERADAR_STOP_GRACE_SECONDS"] = "3"
    env["ROLERADAR_UPDATE_VERIFY_SECONDS"] = "20"
    config = _private_config(tmp_path / "private-config.toml", port)
    write_host_env(
        Path(env["ROLERADAR_HOST_ENV"]), release=REPO, config=config, port=port, env=stubs
    )
    rel = _fake_release(tmp_path)
    try:
        r = run(
            ["bash", str(OPS / "host.sh"), "update", "--release", str(rel), "--allow-no-backup"],
            env,
            timeout=300,
        )
        assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-4000:]
        assert "/ready answered 200 from the prepared release" in r.stdout
        # the probe never leaked the configured login/origin into logs or output
        assert "owner@example.com" not in r.stdout + r.stderr
        assert "mac-magic.example.ts.net" not in r.stdout + r.stderr
    finally:
        pid_file = tmp_path / "stub-state" / "web-wrapper.pid"
        if pid_file.exists():
            subprocess.run(["kill", "-TERM", pid_file.read_text().strip()], capture_output=True)
            pid_file.unlink(missing_ok=True)


def test_host_update_refuses_on_schema_head_mismatch(stubs, tmp_path) -> None:
    port = 18121
    env, _he, _c = _wrapper_env(stubs, tmp_path, port, head="deadbeef00")
    rel = _fake_release(tmp_path)
    r = run(
        ["bash", str(OPS / "host.sh"), "update", "--release", str(rel), "--allow-no-backup"],
        env,
        timeout=300,
    )
    assert r.returncode == 1
    assert "FAILED" in r.stderr and "alembic head" in r.stderr
    # head mismatch is detected BEFORE quiescence: serving/acquisition unchanged
    assert "before quiescence" in r.stderr and "UNCHANGED" in r.stderr


def test_host_update_refuses_active_serve_without_approval(stubs, tmp_path) -> None:
    port = 18122
    env, _he, _c = _wrapper_env(stubs, tmp_path, port)
    env["STUB_SERVE_MAPPED"] = "1"
    rel = _fake_release(tmp_path)
    r = run(
        ["bash", str(OPS / "host.sh"), "update", "--release", str(rel), "--allow-no-backup"],
        env,
        timeout=300,
    )
    assert r.returncode == 1
    assert "Serve web mapping is active" in r.stderr and "--allow-serve-off" in r.stderr
    assert "left STOPPED and disarmed" in r.stderr  # the Serve gate is after quiescence
    assert not (tmp_path / "stub-state" / "serve-off.log").exists()  # nothing was rewritten
    # the web plist was re-rendered disarmed
    plist = tmp_path / "agents" / "com.roleradar.web.plist"
    assert plist.exists() and "<false/>" in plist.read_text()


# ---------------------------------------------------------------------------
# scheduler.sh approval gating
# ---------------------------------------------------------------------------


def _sched_env(stubs, tmp_path) -> dict[str, str]:
    env = dict(stubs)
    env.update(
        {
            "ROLERADAR_REPO_DIR": str(REPO),
            "ROLERADAR_AGENT_DIR": str(tmp_path / "agents"),
            "ROLERADAR_STATE_DIR": str(tmp_path / "state"),
            "ROLERADAR_LOG_DIR": str(tmp_path / "logs"),
            "ROLERADAR_SCHEDULER_APPROVAL": str(tmp_path / "state" / "scheduler-approval.json"),
            "ROLERADAR_CONFIG": str(write_config(tmp_path / "config.toml")),
            # absolute uv for the scheduler wrapper (no PATH dependence)
            "ROLERADAR_UV_BIN": REAL_UV,
        }
    )
    return env


def test_scheduler_install_is_inert_and_start_requires_approval(stubs, tmp_path) -> None:
    env = _sched_env(stubs, tmp_path)
    r = run(["bash", str(OPS / "scheduler.sh"), "install"], env)
    assert r.returncode == 0, r.stderr
    plist = tmp_path / "agents" / "com.roleradar.scheduler.plist"
    text = plist.read_text()
    assert "<false/>" in text and "--approval-file" in text
    # install registers the job but never STARTS it (RunAtLoad=false)
    assert (tmp_path / "stub-state" / "loaded-com.roleradar.scheduler").exists()
    assert not (tmp_path / "stub-state" / "running-com.roleradar.scheduler").exists()
    # start without approval fails closed
    r = run(["bash", str(OPS / "scheduler.sh"), "start"], env)
    assert r.returncode == 1
    assert "REFUSED" in r.stderr and "approve" in r.stderr
    assert not (tmp_path / "stub-state" / "running-com.roleradar.scheduler").exists()


def test_scheduler_approve_start_stop_remembers_approval(stubs, tmp_path) -> None:
    env = _sched_env(stubs, tmp_path)
    run(["bash", str(OPS / "scheduler.sh"), "install"], env)
    r = run(["bash", str(OPS / "scheduler.sh"), "approve"], env, timeout=180)
    assert r.returncode == 0, r.stderr
    appr = tmp_path / "state" / "scheduler-approval.json"
    assert appr.exists()
    assert stat.S_IMODE(appr.stat().st_mode) == 0o600
    # start with a valid approval arms KeepAlive and starts one process
    r = run(["bash", str(OPS / "scheduler.sh"), "start"], env, timeout=180)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "running" in r.stdout
    text = (tmp_path / "agents" / "com.roleradar.scheduler.plist").read_text()
    assert "<true/>" in text
    # stop disarms but REMEMBERS the approval (maintenance stop)
    r = run(["bash", str(OPS / "scheduler.sh"), "stop"], env)
    assert r.returncode == 0, r.stderr
    text = (tmp_path / "agents" / "com.roleradar.scheduler.plist").read_text()
    assert "<false/>" in text
    assert appr.exists()
    # status shows the valid approval
    r = run(["bash", str(OPS / "scheduler.sh"), "status"], env, timeout=180)
    assert r.returncode == 0
    assert "VALID" in r.stdout
    # revoke: start now fails closed
    r = run(["bash", str(OPS / "scheduler.sh"), "revoke"], env, timeout=180)
    assert r.returncode == 0
    assert not appr.exists()
    r = run(["bash", str(OPS / "scheduler.sh"), "start"], env, timeout=180)
    assert r.returncode == 1
    assert "REFUSED" in r.stderr


def test_scheduler_start_refused_on_config_drift(stubs, tmp_path) -> None:
    env = _sched_env(stubs, tmp_path)
    run(["bash", str(OPS / "scheduler.sh"), "install"], env)
    assert run(["bash", str(OPS / "scheduler.sh"), "approve"], env, timeout=180).returncode == 0
    # a different tick budget than the approved one fails closed
    env["ROLERADAR_TICK_SECONDS"] = "60"
    r = run(["bash", str(OPS / "scheduler.sh"), "start"], env, timeout=180)
    assert r.returncode == 1
    assert "REFUSED" in r.stderr
