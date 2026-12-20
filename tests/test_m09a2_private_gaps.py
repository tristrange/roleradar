"""M09A.2 regression tests for the M09A.1 gaps plus the /ready endpoint.

Covers (all synthetic data, mocked provider transports, disposable DB):

1. Private cache exemption restricted to SUCCESSFUL, explicitly recognized
   content-hashed public assets — errors and other assets stay no-store.
2. Private live endpoint validation errors never echo sensitive input or
   queries (custom sanitized 422 handler; static source-error details).
3. The documented disposable-catalog / installed-client verification is
   executable: the temporary synthetic proxy-header probe
   (`roleradar probe-private-boundary`, roleradar/private_probe.py) runs
   against the in-process app here with mocked live transports.
4. `/ready`: bounded DB check, coarse ready/unavailable, 503 while
   unavailable, non-secret release identifier, no-store under the private
   boundary; `/health` stays process-only.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.api.app import create_app
from roleradar.api.private import PrivateBoundaryMiddleware
from roleradar.private_probe import run_probe
from tests.m04f_helpers import MockMcpServer, job, page
from tests.m07a_helpers import NOW, make_sources, seed_simple
from tests.test_m04f_live_search import SOURCES as CD_SOURCES
from tests.test_m04f_live_search import make_service as make_cd_service
from tests.test_m04f_transport import DualClock
from tests.test_m09a1_private import (
    DEPLOYMENT,
    ORIGIN,
    OWNER,
    H,
    _run,
    _scope,
    make_private_client,
)

# ---------------------------------------------------------------------------
# Gap 1: cache exemption only for successful content-hashed assets
# ---------------------------------------------------------------------------


class StatusApp:
    """Inner ASGI app answering a fixed status (to test error responses)."""

    def __init__(self, status: int) -> None:
        self.status = status

    async def __call__(self, scope, receive, send) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": self.status,
                "headers": [(b"content-type", b"application/octet-stream")],
            }
        )
        await send({"type": "http.response.body", "body": b"x"})


def _mw_with_status(status: int) -> PrivateBoundaryMiddleware:
    return PrivateBoundaryMiddleware(StatusApp(status), DEPLOYMENT)


def test_hashed_asset_200_is_cacheable_but_error_and_plain_assets_are_no_store() -> None:
    # recognized content-hashed asset, successful GET: cacheable
    resp = _run(_mw_with_status(200), _scope(path="/assets/app-1a2b3c4d.js"), [])
    assert resp["status"] == 200
    assert b"cache-control" not in resp["headers"]
    assert resp["headers"][b"x-frame-options"] == b"DENY"
    # the SAME hashed path answering an error (e.g. 404) is no-store
    resp = _run(_mw_with_status(404), _scope(path="/assets/app-1a2b3c4d.js"), [])
    assert resp["status"] == 404
    assert resp["headers"][b"cache-control"] == b"no-store, max-age=0"
    # non-hashed asset name: no-store even on 200
    resp = _run(_mw_with_status(200), _scope(path="/assets/app.js"), [])
    assert resp["headers"][b"cache-control"] == b"no-store, max-age=0"
    # uppercase / short / non-hex "hash" segments are not recognized
    for name in ("app-ABC12345.js", "app-abc123.js", "app-zzzzzzzz.js", "app-.js"):
        resp = _run(_mw_with_status(200), _scope(path=f"/assets/{name}"), [])
        assert resp["headers"][b"cache-control"] == b"no-store, max-age=0", name
    # hashed name OUTSIDE /assets/: no-store
    resp = _run(_mw_with_status(200), _scope(path="/other/app-1a2b3c4d.js"), [])
    assert resp["headers"][b"cache-control"] == b"no-store, max-age=0"
    # non-GET method on a hashed asset: no-store
    resp = _run(_mw_with_status(200), _scope(method="POST", path="/assets/app-1a2b3c4d.js"), [])
    assert resp["headers"][b"cache-control"] == b"no-store, max-age=0"
    # directory index / html / api paths: no-store
    for path in ("/", "/index.html", "/jobs", "/assets/"):
        resp = _run(_mw_with_status(200), _scope(path=path), [])
        assert resp["headers"][b"cache-control"] == b"no-store, max-age=0", path


def test_missing_hashed_asset_404_is_no_store_over_http(
    engine: Engine, session_factory: sessionmaker, tmp_path: Path
) -> None:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>synthetic</html>")
    (dist / "assets" / "app-1a2b3c4d.js").write_text("console.log('synthetic')")
    client = make_private_client(engine, session_factory, static_dir=dist)
    seed_simple(session_factory)
    # present hashed asset: cacheable
    resp = client.get("/assets/app-1a2b3c4d.js", headers=H())
    assert resp.status_code == 200
    assert "no-store" not in resp.headers.get("cache-control", "")
    # missing hashed asset (404): no-store
    resp = client.get("/assets/app-ffffffff.js", headers=H())
    assert resp.status_code == 404
    assert "no-store" in resp.headers["cache-control"]


# ---------------------------------------------------------------------------
# Gap 2: private live validation errors never echo input or queries
# ---------------------------------------------------------------------------


def _cd_client(engine: Engine, session_factory: sessionmaker) -> tuple[TestClient, MockMcpServer]:
    clock = DualClock()
    server = MockMcpServer([page([job(1, title="ZZSYNTH-LIVE-1", location="Copenhagen")])])
    service = make_cd_service(engine, clock, server)
    app = create_app(
        session_factory,
        dict(CD_SOURCES),
        now=clock.now,
        live_service=service,
        deployment=DEPLOYMENT,
    )
    client = TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000))
    return client, server


def test_private_live_search_schema_errors_never_echo_the_query(
    engine: Engine, session_factory: sessionmaker
) -> None:
    client, server = _cd_client(engine, session_factory)
    marker = "ZZSYNTH-QUERY-MARKER"
    # too long (121 chars): pydantic-level failure — the default handler would
    # echo the raw query in "input"; the private handler must not.
    resp = client.post(
        "/live/search",
        json={
            "source": "careersdenmark",
            "query": marker + "Q" * 120,
            "area": "denmark",
            "pages": 1,
        },
        headers=H(Origin=ORIGIN),
    )
    assert resp.status_code == 422
    assert marker not in resp.text
    assert "no-store" in resp.headers["cache-control"]
    assert resp.json()["detail"]["error"] == "invalid_request"
    assert server.requests == []
    # wrong type: the list value must not be echoed either
    resp = client.post(
        "/live/search",
        json={"source": "careersdenmark", "query": [marker, 1], "area": "denmark", "pages": 1},
        headers=H(Origin=ORIGIN),
    )
    assert resp.status_code == 422
    assert marker not in resp.text
    assert server.requests == []
    # missing field: generic sanitized body, no input echo
    resp = client.post(
        "/live/search",
        json={"source": "careersdenmark", "area": "denmark", "pages": 1},
        headers=H(Origin=ORIGIN),
    )
    assert resp.status_code == 422
    assert resp.json() == {
        "detail": {
            "error": "invalid_request",
            "message": "the request body failed schema validation",
        }
    }
    assert server.requests == []
    # invalid enum area: sanitized, no echo of the supplied value
    resp = client.post(
        "/live/search",
        json={"source": "careersdenmark", "query": "synthetic", "area": marker, "pages": 1},
        headers=H(Origin=ORIGIN),
    )
    assert resp.status_code == 422
    assert marker not in resp.text
    assert server.requests == []


def test_private_live_source_errors_do_not_echo_the_body_source_key(
    engine: Engine, session_factory: sessionmaker
) -> None:
    from tests.test_m04e_live import static_handler
    from tests.test_m09a1_private import _lever_client

    transport, requests = static_handler("[]")
    client = _lever_client(engine, session_factory, transport)
    marker = "zzsynth-lookup-marker"
    resp = client.post("/live/lookup", json={"source": marker}, headers=H(Origin=ORIGIN))
    assert resp.status_code == 404
    assert marker not in resp.text
    assert resp.json()["detail"] == "unknown live source; no requests were made"
    assert "no-store" in resp.headers["cache-control"]
    resp = client.post("/live/lookup", json={"source": "lever-seb"}, headers=H(Origin=ORIGIN))
    assert resp.status_code == 403
    assert resp.json()["detail"] == (
        "source is not on the reviewed live allowlist; no requests were made"
    )
    assert requests == []


# ---------------------------------------------------------------------------
# Gap 3: the synthetic proxy-header probe is executable (mocked transports)
# ---------------------------------------------------------------------------


def test_synthetic_proxy_header_probe_passes_against_private_app(
    engine: Engine, session_factory: sessionmaker
) -> None:
    client, server = _cd_client(engine, session_factory)
    # TestClient is an httpx.Client: the probe drives the in-process app
    # directly (the CLI uses a real transport against a running server).
    ok, lines = run_probe(client, origin=ORIGIN, login=OWNER)
    assert ok, lines
    assert any(line.startswith("PASS") for line in lines)
    assert lines[-1].startswith("probe: OK")
    # the probe report never carries response bodies / content markers
    assert all("ZZSYNTH" not in line for line in lines)
    # The review request reaches validation only. The rejected live cases
    # never reach their transport.
    assert server.requests == []


def test_synthetic_probe_passes_when_live_routes_are_disabled(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<html>synthetic</html>")
    app = create_app(sessionmaker(), make_sources(), static_dir=tmp_path, deployment=DEPLOYMENT)
    client = TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000))

    ok, lines = run_probe(client, origin=ORIGIN, login=OWNER)

    assert ok, lines
    assert lines[-1].startswith("probe: OK")


def test_synthetic_probe_detects_a_broken_boundary(
    engine: Engine, session_factory: sessionmaker
) -> None:
    # An app WITHOUT the private boundary must FAIL the probe (guard against
    # a vacuous probe): a plain local-mode app answers 200 to identity-less
    # requests, so the rejection cases fail.
    app = create_app(session_factory, make_sources(), now=lambda: NOW)
    client = TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000))
    ok, lines = run_probe(client, origin=ORIGIN, login=OWNER)
    assert not ok
    assert any(line.startswith("FAIL") for line in lines)


# ---------------------------------------------------------------------------
# /ready endpoint
# ---------------------------------------------------------------------------


def test_ready_endpoint_reports_ready_with_release_and_schema(
    engine: Engine, session_factory: sessionmaker
) -> None:
    app = create_app(session_factory, make_sources(), now=lambda: NOW)
    client = TestClient(app)
    resp = client.get("/ready")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ready"
    assert body["release"] == "0.1.0"  # non-secret release identifier
    assert body["schema_revision"]  # installed alembic revision
    # /health stays process-only
    assert client.get("/health").json() == {"status": "ok"}


def test_ready_endpoint_503_while_database_unavailable() -> None:
    dead = create_engine(
        "postgresql+psycopg://roleradar:roleradar@127.0.0.1:1/roleradar_test",
        connect_args={"connect_timeout": 1},
    )
    factory = sessionmaker(bind=dead, expire_on_commit=False)
    app = create_app(factory, make_sources(), now=lambda: NOW)
    client = TestClient(app)
    resp = client.get("/ready")
    assert resp.status_code == 503
    assert resp.json()["status"] == "unavailable"
    assert client.get("/health").json() == {"status": "ok"}  # process-only
    dead.dispose()


def test_ready_and_health_are_no_store_under_private_boundary(
    engine: Engine, session_factory: sessionmaker
) -> None:
    client = make_private_client(engine, session_factory)
    seed_simple(session_factory)
    for path in ("/health", "/ready"):
        resp = client.get(path, headers=H())
        assert resp.status_code in (200, 503)
        assert "no-store" in resp.headers["cache-control"]
        assert resp.headers["x-frame-options"] == "DENY"
        assert resp.headers["referrer-policy"] == "no-referrer"
    resp = client.get("/ready", headers=H())
    assert resp.json()["status"] == "ready"
    assert resp.json()["release"] == "0.1.0"
    # rejected request to /ready is also no-store + sanitized
    resp = client.get("/ready", headers={"Host": "evil.example.com", "Tailscale-User-Login": OWNER})
    assert resp.status_code == 403
    assert "no-store" in resp.headers["cache-control"]
    assert resp.json()["detail"]["error"] == "bad_host"
