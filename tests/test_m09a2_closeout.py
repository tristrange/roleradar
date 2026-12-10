"""M09A.2 focused correctness closeout (merged-code review findings).

Each finding was reproduced first with disposable databases, temporary
directories and stub commands, then fixed and covered here:

1. Actual database identity: the wrapper verifies the ACTUAL container
   (image, compose project label, mounted volume + destination, running
   state, effective published ports via `docker inspect`), uses one effective
   Docker context for every command, refuses a missing container instead of
   creating one, and proves the connected database is the expected one (DSN
   loopback target + current_database()/inet_server_port()) so a different
   database with the same Alembic revision cannot satisfy preflight.
2. Update process ownership: the port is refused when occupied before the
   probe; only the process tree created by the update invocation (including
   the uv child) is signalled; /ready must be answered by the prepared release
   itself; an unrelated listener or a competing process is left untouched.
3. Real LaunchAgent environment: executables resolve to absolute validated
   paths without the interactive shell's PATH; missing executables fail
   clearly.
4. Update failure/release correctness: pre- vs post-quiescence failures are
   distinguished; bootout success is verified; post-quiescence failures leave
   serving/acquisition disarmed and never claim an untouched database after
   migrations ran; the prepared release is verified before success/resume;
   the release identifier carries the served-frontend digest (M09B); staged
   prep cannot reuse stale frontend artifacts when only uv.lock is unchanged.
5. Bounded operation: the bootstrap log is rotated under the same bounded
   policy; every dependency call (compose/alembic/psql/docker/tailscale) has
   a per-call timeout; the real `tailscale serve status --json` schema is
   parsed and unreadable/ambiguous maintenance status fails closed.

All database work uses the disposable roleradar_test database or a disposable
alt database only; no real LaunchAgents, Docker state, tailnet or owner data
is touched.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.api.app import create_app
from roleradar.release import assets_digest, release_id, release_id_for_dir
from tests.m07a_helpers import NOW, make_sources
from tests.test_m09a2_ops import (
    OPS,
    REPO,
    _fake_release,
    _wrapper_env,
    base_env,
    prep_marker,
    run,
    wait_for,
)
from tests.test_m09a2_ops import stubs as _ops_stubs_fixture

# re-use the ops stub fixture in this module
stubs = _ops_stubs_fixture

ALT_DB = "roleradar_m09a2_alt"
ALT_DSN = f"postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/{ALT_DB}"
ALT_LIBPQ = f"postgresql://roleradar:roleradar@127.0.0.1:5432/{ALT_DB}"
ADMIN_LIBPQ = "postgresql://roleradar:roleradar@127.0.0.1:5432/postgres"


def _container_json(**overrides) -> str:
    cfg = {
        "Id": "a" * 64,
        "HostConfig": {"PortBindings": {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "5432"}]}},
        "Config": {
            "Image": overrides.get("image", "postgres:17"),
            "Labels": {
                "com.docker.compose.project": overrides.get("project", "roleradar"),
                "com.docker.compose.service": "db",
            },
        },
        "Mounts": overrides.get(
            "mounts",
            [
                {
                    "Type": "volume",
                    "Name": "roleradar_pgdata",
                    "Destination": "/var/lib/postgresql/data",
                }
            ],
        ),
        "State": {"Running": overrides.get("running", True)},
        "NetworkSettings": {
            "Ports": overrides.get(
                "ports", {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "5432"}]}
            )
        },
    }
    return json.dumps(cfg)


def _write_container(stubs_env: dict[str, str], **overrides) -> None:
    stub_state = Path(stubs_env["STUB_STATE"])
    stub_state.mkdir(parents=True, exist_ok=True)
    (stub_state / "container.json").write_text(_container_json(**overrides))


def _bootstrap_err(tmp_path: Path) -> str:
    return wait_for(tmp_path / "logs" / "web-bootstrap.err.log", "web-wrapper:", timeout=20)


def _status(tmp_path: Path) -> str:
    return (tmp_path / "state" / "web.status").read_text()


# ---------------------------------------------------------------------------
# Finding 1 — actual database identity (ops/web-wrapper.sh)
# ---------------------------------------------------------------------------


def test_wrapper_uses_one_effective_context_and_inspects_actual_container(stubs, tmp_path) -> None:
    env, _he, _c = _wrapper_env(stubs, tmp_path, 18201)
    r = run(["bash", str(OPS / "web-wrapper.sh")], env, timeout=240)
    assert r.returncode == 0, r.stderr[-2000:]
    assert _status(tmp_path).startswith("running")
    docker_log = (tmp_path / "stub-state" / "docker.log").read_text()
    calls = [ln for ln in docker_log.splitlines() if ln.startswith("docker ")]
    assert calls, "no docker calls recorded"
    # EVERY docker command carried the expected --context
    for ln in calls:
        assert "--context desktop-linux" in ln, ln
    # the actual container was inspected for identity
    assert any(" inspect --type container roleradar-db " in ln for ln in calls)
    assert any(" context show" in ln for ln in calls)


def test_wrapper_blocks_on_container_image_mismatch(stubs, tmp_path) -> None:
    env, _he, _c = _wrapper_env(stubs, tmp_path, 18202)
    _write_container(env, image="postgres:16")
    r = run(["bash", str(OPS / "web-wrapper.sh")], env, timeout=240)
    assert r.returncode == 0
    status = _status(tmp_path)
    assert status.startswith("blocked:") and "identity verification" in status
    assert "image" in status and "postgres:16" in status


def test_wrapper_blocks_on_missing_volume_mount_or_wrong_destination(stubs, tmp_path) -> None:
    env, _he, _c = _wrapper_env(stubs, tmp_path, 18203)
    _write_container(
        env,
        mounts=[
            {"Type": "volume", "Name": "other_volume", "Destination": "/var/lib/postgresql/data"}
        ],
    )
    r = run(["bash", str(OPS / "web-wrapper.sh")], env, timeout=240)
    assert r.returncode == 0
    status = _status(tmp_path)
    assert status.startswith("blocked:") and "volume" in status

    second = tmp_path / "second"
    second.mkdir()
    env2, _he2, _c2 = _wrapper_env(stubs, second, 18204)
    _write_container(
        env2,
        mounts=[{"Type": "volume", "Name": "roleradar_pgdata", "Destination": "/elsewhere"}],
    )
    r = run(["bash", str(OPS / "web-wrapper.sh")], env2, timeout=240)
    assert r.returncode == 0
    status = (second / "state" / "web.status").read_text()
    assert status.startswith("blocked:") and "mounted at" in status


def test_wrapper_blocks_on_non_loopback_effective_published_port(stubs, tmp_path) -> None:
    env, _he, _c = _wrapper_env(stubs, tmp_path, 18205)
    _write_container(
        env,
        ports={"5432/tcp": [{"HostIp": "0.0.0.0", "HostPort": "5432"}]},
    )
    r = run(["bash", str(OPS / "web-wrapper.sh")], env, timeout=240)
    assert r.returncode == 0
    status = _status(tmp_path)
    assert status.startswith("blocked:") and "bindings" in status


def test_wrapper_blocks_on_wrong_compose_project_label(stubs, tmp_path) -> None:
    env, _he, _c = _wrapper_env(stubs, tmp_path, 18206)
    _write_container(env, project="other-project")
    r = run(["bash", str(OPS / "web-wrapper.sh")], env, timeout=240)
    assert r.returncode == 0
    status = _status(tmp_path)
    assert status.startswith("blocked:") and "project label" in status


def test_wrapper_refuses_absent_container_without_creating_it(stubs, tmp_path) -> None:
    env, _he, _c = _wrapper_env(stubs, tmp_path, 18207, budget=6, retry=1)
    env["STUB_COMPOSE_STATE"] = "absent"
    env["STUB_CONTAINER_ABSENT"] = "1"
    r = run(["bash", str(OPS / "web-wrapper.sh")], env, timeout=240)
    assert r.returncode == 0
    status = _status(tmp_path)
    assert status.startswith("blocked:") and "ABSENT" in status
    assert "refusing to create or recreate" in status
    docker_log = (tmp_path / "stub-state" / "docker.log").read_text()
    assert " up -d db" not in docker_log  # never tried to create the container


def test_wrapper_starts_existing_stopped_container_then_verifies_identity(stubs, tmp_path) -> None:
    env, _he, _c = _wrapper_env(stubs, tmp_path, 18208)
    env["STUB_COMPOSE_STATE"] = "exited"
    r = run(["bash", str(OPS / "web-wrapper.sh")], env, timeout=240)
    assert r.returncode == 0, r.stderr[-2000:]
    assert _status(tmp_path).startswith("running")
    docker_log = (tmp_path / "stub-state" / "docker.log").read_text()
    assert " up -d db" not in docker_log
    approved = "a" * 64
    calls = docker_log.splitlines()
    start = next(i for i, call in enumerate(calls) if call.endswith(f" start {approved}"))
    assert any(" inspect --type container roleradar-db " in call for call in calls[:start])
    assert any(f" inspect --type container {approved} " in call for call in calls[start + 1 :])
    assert any(" inspect --type container roleradar-db " in ln for ln in docker_log.splitlines())


def test_wrapper_refuses_changed_container_id_after_start(stubs, tmp_path) -> None:
    env, _he, _c = _wrapper_env(stubs, tmp_path, 18209)
    env["STUB_COMPOSE_STATE"] = "exited"
    env["STUB_REPLACE_STARTED_ID"] = "1"
    result = run(["bash", str(OPS / "web-wrapper.sh")], env)
    assert result.returncode == 0
    assert "approved inspected id" in _status(tmp_path)
    assert _status(tmp_path).startswith("blocked:")


def test_wrapper_blocks_on_effective_context_mismatch(stubs, tmp_path) -> None:
    extra = 'ROLERADAR_DOCKER_CONTEXT="other-context"\n'
    env, _he, _c = _wrapper_env(stubs, tmp_path, 18209, budget=6, retry=1, extra=extra)
    r = run(["bash", str(OPS / "web-wrapper.sh")], env, timeout=240)
    assert r.returncode == 0
    status = _status(tmp_path)
    assert status.startswith("blocked:") and "effective docker context" in status
    assert "other-context" in status


def test_wrapper_blocks_on_dsn_not_targeting_expected_loopback_db(stubs, tmp_path) -> None:
    # DSN points at a different database name than EXPECTED_DATABASE
    env, _he, _c = _wrapper_env(
        stubs,
        tmp_path,
        18210,
        budget=6,
        retry=1,
        dsn="postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar",
    )
    r = run(["bash", str(OPS / "web-wrapper.sh")], env, timeout=240)
    assert r.returncode == 0
    status = _status(tmp_path)
    assert status.startswith("blocked:") and "DSN" in status


def test_wrapper_rejects_different_database_with_same_alembic_head(stubs, tmp_path) -> None:
    # Disposable alt database migrated to the SAME head: identity must refuse it.
    psql = shutil.which("psql") or "/usr/bin/psql"
    subprocess.run(
        [psql, ADMIN_LIBPQ, "-c", f"DROP DATABASE IF EXISTS {ALT_DB}"],
        capture_output=True,
        check=False,
    )
    subprocess.run(
        [psql, ADMIN_LIBPQ, "-c", f"CREATE DATABASE {ALT_DB}"],
        capture_output=True,
        check=True,
    )
    env_up = os.environ.copy()
    env_up["ROLERADAR_DATABASE_URL"] = ALT_DSN
    r = run(["uv", "run", "--no-sync", "alembic", "upgrade", "head"], env_up, timeout=180)
    assert r.returncode == 0, r.stderr[-2000:]
    try:
        env, _he, _c = _wrapper_env(stubs, tmp_path, 18211, budget=6, retry=1, dsn=ALT_DSN)
        r = run(["bash", str(OPS / "web-wrapper.sh")], env, timeout=240)
        assert r.returncode == 0
        status = _status(tmp_path)
        assert status.startswith("blocked:") and "identity" in status
        assert ALT_DB in status and "roleradar_test" in status
    finally:
        subprocess.run(
            [psql, ADMIN_LIBPQ, "-c", f"DROP DATABASE IF EXISTS {ALT_DB}"],
            capture_output=True,
            check=False,
        )


# ---------------------------------------------------------------------------
# Finding 3 — real LaunchAgent environment (no interactive-PATH inheritance)
# ---------------------------------------------------------------------------


def test_wrapper_resolves_absolute_executables_with_launchd_like_path(stubs, tmp_path) -> None:
    # PATH is exactly what launchd provides — the stub dir is NOT on it; all
    # executables must come from the absolute ROLERADAR_*_BIN host-env pins.
    env, _he, _c = _wrapper_env(stubs, tmp_path, 18220)
    env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
    r = run(["bash", str(OPS / "web-wrapper.sh")], env, timeout=240)
    assert r.returncode == 0, r.stderr[-2000:]
    assert _status(tmp_path).startswith("running")


def test_wrapper_fails_clearly_when_a_required_executable_is_missing(stubs, tmp_path) -> None:
    env, _he, _c = _wrapper_env(
        stubs,
        tmp_path,
        18221,
        extra='ROLERADAR_DOCKER_BIN="/nonexistent/docker"\n',
    )
    env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"  # explicit override must not fall back
    r = run(["bash", str(OPS / "web-wrapper.sh")], env, timeout=240)
    assert r.returncode == 0  # permanent: blocked, no launchd restart
    status = _status(tmp_path)
    assert status.startswith("blocked:") and "required executable(s) unavailable" in status
    assert "docker" in status and "ROLERADAR_DOCKER_BIN" in status


def test_web_plist_carries_explicit_path_and_absolute_program(stubs, tmp_path) -> None:
    env = base_env(stubs, tmp_path, 18222)
    out = tmp_path / "web.plist"
    r = run(["bash", str(OPS / "host.sh"), "render", "armed", str(out)], env)
    assert r.returncode == 0, r.stderr
    text = out.read_text()
    assert "<key>PATH</key>" in text and "/opt/homebrew/bin" in text
    assert "<string>/bin/bash</string>" in text  # absolute program
    assert "__REPO_DIR__" not in text


# ---------------------------------------------------------------------------
# Finding 2 — update process ownership (ops/host.sh update)
# ---------------------------------------------------------------------------


def _start_blocker(port: int) -> subprocess.Popen:
    blocker = subprocess.Popen(
        ["python3", "-m", "http.server", str(port), "--bind", "127.0.0.1"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    time.sleep(1)
    return blocker


def test_update_refuses_occupied_port_before_probe_and_preserves_listener(stubs, tmp_path) -> None:
    port = 18230
    env, _he, _c = _wrapper_env(stubs, tmp_path, port)
    env["ROLERADAR_STOP_GRACE_SECONDS"] = "2"
    rel = _fake_release(tmp_path)
    blocker = _start_blocker(port)
    try:
        r = run(
            ["bash", str(OPS / "host.sh"), "update", "--release", str(rel), "--allow-no-backup"],
            env,
            timeout=300,
        )
        assert r.returncode == 1
        assert "shutdown could not be verified" in r.stderr
        assert "apply reviewed migrations" not in r.stdout
        # the unrelated listener was NOT signalled
        assert blocker.poll() is None
    finally:
        blocker.terminate()
        blocker.wait(timeout=10)


def test_update_detects_competing_process_arriving_during_startup(stubs, tmp_path) -> None:
    port = 18231
    env, _he, _c = _wrapper_env(stubs, tmp_path, port)
    env["ROLERADAR_STOP_GRACE_SECONDS"] = "2"
    env["STUB_UV_SERVE_MODE"] = "nobind"  # our probe never binds the port
    rel = _fake_release(tmp_path)

    # The update's readiness-probe process is `sleep 300` (nobind mode);
    # once it exists, the occupied-port pre-check has passed — start the
    # competitor THEN to simulate a process arriving during startup.
    def _wait_for_probe(timeout: float = 240.0) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if subprocess.run(["pgrep", "-f", "sleep 300"], capture_output=True).returncode == 0:
                return
            time.sleep(0.5)
        raise AssertionError("update probe process never appeared")

    competitor: dict = {}

    def _start_competitor() -> None:
        _wait_for_probe()
        proc = subprocess.Popen(
            ["python3", "-m", "http.server", str(port), "--bind", "127.0.0.1"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        competitor["proc"] = proc
        time.sleep(1)  # let it bind

    t = threading.Thread(target=_start_competitor, daemon=True)
    t.start()
    try:
        r = _run_update(env, rel)
        t.join(timeout=15)
        assert r.returncode == 1
        assert "competing process" in r.stderr
        assert "left untouched" in r.stderr
        # the competing process (not created by this update) was NOT killed
        assert competitor["proc"].poll() is None
    finally:
        if "proc" in competitor:
            competitor["proc"].terminate()
            competitor["proc"].wait(timeout=10)


def test_update_rejects_ready_answered_by_a_different_release(stubs, tmp_path) -> None:
    port = 18232
    env, _he, _c = _wrapper_env(stubs, tmp_path, port)
    env["ROLERADAR_STOP_GRACE_SECONDS"] = "2"
    env["STUB_UV_SERVE_MODE"] = "competitor"  # /ready 200 but release 9.9.9+cafecafe
    rel = _fake_release(tmp_path)
    try:
        r = run(
            ["bash", str(OPS / "host.sh"), "update", "--release", str(rel), "--allow-no-backup"],
            env,
            timeout=300,
        )
        assert r.returncode == 1
        assert "not from the prepared release" in r.stderr
        assert "9.9.9+cafecafe" in r.stderr
        assert "left STOPPED and disarmed" in r.stderr
        # the probe tree (our own child) WAS cleaned up
        pid_file = tmp_path / "stub-state" / "competitor.pid"
        if pid_file.exists():
            pid = int(pid_file.read_text().strip())
            with pytest.raises(ProcessLookupError):
                os.kill(pid, 0)
    finally:
        pid_file = tmp_path / "stub-state" / "competitor.pid"
        if pid_file.exists():
            pid = pid_file.read_text().strip()
            subprocess.run(["kill", "-KILL", pid], capture_output=True)
            pid_file.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Finding 4 — update failure and release correctness
# ---------------------------------------------------------------------------


def _update_env(stubs, tmp_path, port, env_extra=None):
    """Build the update test env WITHOUT running the update."""
    env, host_env, _c = _wrapper_env(stubs, tmp_path, port, env=stubs)
    env["ROLERADAR_STOP_GRACE_SECONDS"] = "2"
    if env_extra:
        env.update(env_extra)
    return env, host_env


def _run_update(env, rel, args=None):
    cmd = ["bash", str(OPS / "host.sh"), "update", "--release", str(rel)]
    cmd += args or ["--allow-no-backup"]
    return run(cmd, env, timeout=300)


def test_update_bootout_failure_aborts_before_quiescence(stubs, tmp_path) -> None:
    port = 18240
    rel = _fake_release(tmp_path)
    env, _he = _update_env(stubs, tmp_path, port, env_extra={"STUB_LAUNCHCTL_BOOTOUT_FAIL": "1"})
    # make the web job "loaded" so the bootout path runs
    (tmp_path / "stub-state" / "loaded-com.roleradar.web").touch()
    r = _run_update(env, rel)
    assert r.returncode == 1
    assert "bootout of the web job FAILED" in r.stderr
    assert "before quiescence" in r.stderr and "UNCHANGED" in r.stderr
    assert "apply reviewed migrations" not in r.stdout  # never got there


def test_update_post_quiescence_failure_disarms_and_reports_migrations(stubs, tmp_path) -> None:
    port = 18241
    rel = _fake_release(tmp_path)
    # the probe server never starts (intercepted serve exits immediately), so
    # the update fails AFTER migrations ran
    env, _he = _update_env(stubs, tmp_path, port, env_extra={"STUB_UV_INTERCEPT_SERVE": "1"})
    r = _run_update(env, rel)
    assert r.returncode == 1
    assert "left STOPPED and disarmed" in r.stderr
    assert "migrations were already applied" in r.stderr.lower()
    assert "schema now at" in r.stderr
    assert "database was not modified" not in r.stderr
    # the web plist stays disarmed
    plist = tmp_path / "agents" / "com.roleradar.web.plist"
    assert plist.exists() and "<false/>" in plist.read_text()
    assert "SuccessfulExit" not in plist.read_text()


def test_update_stale_frontend_artifacts_are_rebuilt(stubs, tmp_path) -> None:
    # marker matches uv.lock but the frontend SOURCES changed -> rebuild
    port = 18242
    rel = _fake_release(tmp_path)
    # simulate a stale marker: the marker was written for the ORIGINAL sources,
    # then a frontend source file changed (uv.lock unchanged)
    env, _he = _update_env(
        stubs,
        tmp_path,
        port,
        env_extra={"STUB_UV_INTERCEPT_SYNC": "1", "STUB_LAUNCHCTL_BOOTOUT_FAIL": "1"},
    )
    # now change a frontend source (uv.lock unchanged) — the stale marker must
    # not match anymore
    (rel / "frontend" / "src" / "main.ts").write_text("// changed after prepare\n")
    (tmp_path / "stub-state" / "loaded-com.roleradar.web").touch()
    r = _run_update(env, rel)
    assert r.returncode == 1  # bootout failure, but AFTER the prep step
    assert "release already prepared" not in r.stdout
    npm_log = tmp_path / "stub-state" / "npm.log"
    assert npm_log.exists() and "run build" in npm_log.read_text()
    sync_log = tmp_path / "stub-state" / "uv-sync.log"
    assert sync_log.exists()
    # the marker was rewritten for the NEW sources
    assert (rel / ".m09a2-prepared").read_text().strip() == prep_marker(rel)


def test_update_prepared_release_skips_build_when_marker_matches(stubs, tmp_path) -> None:
    port = 18244
    rel = _fake_release(tmp_path)  # marker matches sources + uv.lock
    env, _he = _update_env(
        stubs,
        tmp_path,
        port,
        env_extra={"STUB_UV_INTERCEPT_SYNC": "1", "STUB_LAUNCHCTL_BOOTOUT_FAIL": "1"},
    )
    (tmp_path / "stub-state" / "loaded-com.roleradar.web").touch()
    r = _run_update(env, rel)
    assert r.returncode == 1  # bootout failure, but AFTER a skipped prep
    assert "release already prepared" in r.stdout
    assert not (tmp_path / "stub-state" / "npm.log").exists()
    assert not (tmp_path / "stub-state" / "uv-sync.log").exists()


def test_release_identifier_carries_frontend_digest(tmp_path: Path) -> None:
    # roleradar.release: version + digest of the served build; changes when an
    # asset changes even with an unchanged package version (M09B detection)
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>a</html>")
    (dist / "assets" / "app-01234567.js").write_text("one\n")
    rel = tmp_path / "rel"
    rel.mkdir()
    (rel / "pyproject.toml").write_text('[project]\nname = "roleradar"\nversion = "0.1.0"\n')
    fe = rel / "frontend"
    fe.mkdir()
    (fe / "dist").symlink_to(dist, target_is_directory=True)
    rid1 = release_id_for_dir(rel)
    assert rid1.startswith("0.1.0+") and len(rid1) == len("0.1.0+") + 8
    assert assets_digest(dist) == rid1.split("+")[1]
    (dist / "assets" / "app-01234567.js").write_text("two\n")
    rid2 = release_id_for_dir(rel)
    assert rid2 != rid1 and rid2.startswith("0.1.0+")
    # no build -> plain version
    assert release_id("0.1.0", None) == "0.1.0"
    # CLI form used by the wrapper and host.sh update
    r = run(
        ["uv", "run", "--no-sync", "python", "-m", "roleradar.release", "--release-dir", str(rel)],
        os.environ.copy(),
    )
    assert r.returncode == 0 and r.stdout.strip() == rid2


def test_ready_endpoint_reports_release_with_assets_digest(
    engine: Engine, session_factory: sessionmaker, tmp_path: Path
) -> None:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>x</html>")
    (dist / "assets" / "app-89abcdef.js").write_text("asset\n")
    app = create_app(session_factory, make_sources(), now=lambda: NOW, static_dir=dist)
    client = TestClient(app)
    resp = client.get("/ready")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ready"
    assert body["assets"] == assets_digest(dist)
    assert body["release"] == f"0.1.0+{body['assets']}"
    assert body["schema_revision"]


# ---------------------------------------------------------------------------
# Finding 5 — bounded operation (timeouts, bootstrap rotation, Serve schema)
# ---------------------------------------------------------------------------


def test_bootstrap_log_is_rotated_under_the_bounded_policy(stubs, tmp_path) -> None:
    env, _he, _c = _wrapper_env(stubs, tmp_path, 18250, budget=25, retry=1)
    env["STUB_DOCKER_MODE"] = "fail"
    env["ROLERADAR_LOG_MAX_BYTES"] = "700"
    env["ROLERADAR_LOG_ROTATIONS"] = "3"
    r = run(["bash", str(OPS / "web-wrapper.sh")], env, timeout=240)
    assert r.returncode == 1  # temporary failure after the small budget
    assert _status(tmp_path).startswith("temporary-failure:")
    logs = sorted((tmp_path / "logs").glob("web-bootstrap.err.log*"))
    names = [p.name for p in logs]
    assert "web-bootstrap.err.log.1" in names  # the bootstrap stream really rotated
    total = sum(p.stat().st_size for p in logs)
    assert total <= 700 * 4 + 65536 * 2  # active + 3 rotations + slack for one chunk
    for p in logs:
        assert stat.S_IMODE(p.stat().st_mode) == 0o600


def test_wrapper_times_out_a_hung_docker_start(stubs, tmp_path) -> None:
    env, _he, _c = _wrapper_env(stubs, tmp_path, 18251, budget=8, retry=1)
    env["STUB_COMPOSE_STATE"] = "exited"
    env["STUB_DOCKER_START_SLEEP"] = "60"
    env["ROLERADAR_COMPOSE_UP_TIMEOUT_SECONDS"] = "2"
    started = time.time()
    r = run(["bash", str(OPS / "web-wrapper.sh")], env, timeout=240)
    elapsed = time.time() - started
    assert r.returncode == 1
    assert _status(tmp_path).startswith("temporary-failure:")
    assert elapsed < 60  # the 60 s hang was cut by the 2 s per-call timeout


def test_serve_status_parses_real_schema_and_never_leaks_hostnames(stubs, tmp_path) -> None:
    env, _he, _c = _wrapper_env(stubs, tmp_path, 18252)
    env["STUB_SERVE_MAPPED"] = "1"  # real-schema mapping with Funnel
    r = run(["bash", str(OPS / "host.sh"), "status"], env, timeout=180)
    assert r.returncode == 0, r.stderr[-2000:]
    assert "serve: web_mappings=1 targets=[http://127.0.0.1:8000] funnel=true" in r.stdout
    assert "mac-magic" not in r.stdout  # hostname never printed
    # old/wrong shape (Proxy directly on the Web entry) is AMBIGUOUS, not ok
    env["STUB_SERVE_JSON"] = '{"Web":{"h:443":{"Proxy":"http://127.0.0.1:8000"}}}'
    r = run(["bash", str(OPS / "host.sh"), "status"], env, timeout=180)
    assert r.returncode == 0
    assert "ambiguous" in r.stdout


def test_update_fails_closed_on_unreadable_or_ambiguous_serve_status(stubs, tmp_path) -> None:
    port = 18253
    rel = _fake_release(tmp_path)
    for payload, rc in (("not json at all", "0"), ('{"Web":["not-a-dict"]}', "0"), ("", "1")):
        sub = tmp_path / f"case-{rc}-{abs(hash(payload)) % 1000}"
        sub.mkdir(parents=True)
        env, _he = _update_env(
            stubs, sub, port, env_extra={"STUB_SERVE_JSON": payload, "STUB_SERVE_RC": rc}
        )
        r = _run_update(env, rel)
        assert r.returncode == 1, payload
        assert "failing closed before touching data" in r.stderr, payload
        assert "left STOPPED and disarmed" in r.stderr
        assert "apply reviewed migrations" not in r.stdout


def test_update_allow_serve_off_takes_mapping_down_and_verifies(stubs, tmp_path) -> None:
    port = 18254
    rel = _fake_release(tmp_path)
    env, _he = _update_env(
        stubs,
        tmp_path,
        port,
        env_extra={"STUB_SERVE_MAPPED": "1", "STUB_UV_INTERCEPT_SERVE": "1"},
    )
    r = _run_update(env, rel, args=["--allow-no-backup", "--allow-serve-off"])
    # Serve was taken down and verified off; the update then proceeded to
    # migrations and failed only at the (intercepted) readiness probe
    assert (tmp_path / "stub-state" / "serve-off.log").exists()
    assert "verified off" in r.stdout
    assert "schema now at:" in r.stdout
    assert r.returncode == 1  # probe failed (intercepted serve), post-quiescence
    assert "left STOPPED and disarmed" in r.stderr


# ---------------------------------------------------------------------------
# Codex PR #30 review findings
# ---------------------------------------------------------------------------


def test_backup_loads_host_env_before_resolving_executables(stubs, tmp_path) -> None:
    # ROLERADAR_DOCKER_CONTEXT is pinned ONLY in host.env; the docker commands
    # issued by backup.sh run must use it (resolution must happen after the
    # host env is sourced).
    from tests.test_m09a2_ops import DSN_TEST, stub_bin

    state = tmp_path / "state"
    state.mkdir()
    host_env = state / "host.env"
    # both pins live ONLY in host.env — resolution must source it first
    host_env.write_text(
        'ROLERADAR_RELEASE_DIR="' + str(REPO) + '"\n'
        'ROLERADAR_DATABASE_URL="' + DSN_TEST + '"\n'
        'ROLERADAR_DOCKER_BIN="' + stub_bin(stubs, "docker") + '"\n'
        'ROLERADAR_DOCKER_CONTEXT="stub-context"\n'
        'EXPECTED_COMPOSE_PROJECT="roleradar"\n'
        'EXPECTED_DB_USER="roleradar"\n'
        'EXPECTED_DATABASE="roleradar_test"\n'
    )
    host_env.chmod(0o600)
    env = dict(stubs)
    env.update(
        {
            "ROLERADAR_REPO_DIR": str(REPO),
            "ROLERADAR_STATE_DIR": str(state),
            "ROLERADAR_LOG_DIR": str(tmp_path / "logs"),
            "ROLERADAR_HOST_ENV": str(host_env),
        }
    )
    env.pop("ROLERADAR_PG_DUMP_CMD", None)  # use the Compose default (stub docker)
    r = run(["bash", str(OPS / "backup.sh"), "approve", "--note", "closeout"], env)
    assert r.returncode == 0, r.stderr[-2000:]
    r = run(
        ["bash", str(OPS / "backup.sh"), "run", "--dest", str(tmp_path / "backups")],
        env,
        timeout=240,
    )
    assert r.returncode == 0, r.stderr[-2000:]
    docker_log = (tmp_path / "stub-state" / "docker.log").read_text()
    assert "--context stub-context compose" in docker_log  # host-env pin honored


@pytest.mark.parametrize("bootout_fails", [False, True])
def test_update_rejects_running_records_without_listener_and_stops_job(
    stubs, tmp_path, bootout_fails
) -> None:
    # The wrapper writes running records then runs a live sleep process rather
    # than a listening server. Post-start verification cannot pass, and failure
    # must STOP the managed job (bootout + drain), not just rewrite the plist.
    port = 18260
    env, _he = _update_env(
        stubs,
        tmp_path,
        port,
        env_extra={
            "STUB_UV_INTERCEPT_SERVE": "0",  # probe runs a REAL server
            "STUB_LAUNCHCTL_RUN_WEB": "1",
            "STUB_WRAPPER_UV_SERVE_MODE": "stay",
            "ROLERADAR_UPDATE_VERIFY_SECONDS": "5",
        },
    )
    rel = _fake_release(tmp_path)
    if bootout_fails:
        env["STUB_FAIL_BOOTOUT_AFTER_WEB_START"] = "1"
    try:
        r = _run_update(env, rel)
        assert r.returncode == 1
        assert "did not answer /ready 200" in r.stderr
        assert "bootout" in (tmp_path / "stub-state" / "launchctl.log").read_text()
        plist = tmp_path / "agents" / "com.roleradar.web.plist"
        assert "<false/>" in plist.read_text() and "SuccessfulExit" not in plist.read_text()
        pid_file = tmp_path / "stub-state" / "web-wrapper.pid"
        if bootout_fails:
            assert "shutdown or disarm could not be verified" in r.stderr
            assert "stopped and disarmed" not in r.stdout + r.stderr
            pid = int(pid_file.read_text().strip())
            os.kill(pid, 0)
            assert (tmp_path / "state" / "web.pid").exists()
        else:
            assert "stopped and disarmed" in r.stderr
            assert not pid_file.exists()
    finally:
        pid_file = tmp_path / "stub-state" / "web-wrapper.pid"
        if pid_file.exists():
            subprocess.run(["kill", "-TERM", pid_file.read_text().strip()], capture_output=True)
