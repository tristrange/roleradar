"""M09A.1 private HTTPS access tests (ADR 0009, docs/milestones/09a.1 brief).

Covers: typed deployment config validation (invalid modes, partial private
configuration, contradictory settings, origin/login shapes); the fail-closed
private boundary before every route and static mount (loopback socket peer,
one Host, one Tailscale-User-Login, no Funnel marker, forwarded-header
injection inert, HTTPS-forced redirects); the exact-Origin + fetch-metadata +
16 KiB pre-parse body cap on review writes and live POSTs; cache/security
headers and sanitized logging; the M07A review contracts exercised under the
private boundary from two clients (signed bases, stale/retry rejection,
writer-busy, undo receipt single use, restart invalidation); and both live
paths with mocked provider transports (success/validation/throttled/
unauthorized, zero dispatch on rejected requests and on plain reads).

Synthetic data and mocked transports only; no network, no real hostnames or
logins (placeholder values).
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.api.app import create_app
from roleradar.api.private import MAX_PRIVATE_BODY_BYTES, PrivateBoundaryMiddleware
from roleradar.cli import _private_serve_preflight, main
from roleradar.config import load_config
from roleradar.deployment import (
    PrivateDeployment,
    parse_private_origin,
    private_deployment,
    validate_owner_login,
)
from roleradar.ingestion.lock import IngestionLock
from roleradar.models import LiveEmbargo, ProviderRequest
from tests.conftest import FakeClock, load_fixture
from tests.m04f_helpers import MockMcpServer, job, page
from tests.m07a_helpers import NOW, decisions, make_sources, seed_simple
from tests.test_m04e_live import WallClock, static_handler
from tests.test_m04e_live import make_live_service as make_lever_service
from tests.test_m04f_live_search import make_service as make_cd_service

# Placeholder-only synthetic values (never real hostnames/logins).
AUTHORITY = "mac-magic.example.ts.net"
ORIGIN = f"https://{AUTHORITY}"
OWNER = "owner@example.com"
DEPLOYMENT = PrivateDeployment(origin=ORIGIN, authority=AUTHORITY, owner_login=OWNER)


def H(**extra: str) -> dict[str, str]:
    """Boundary headers: the Serve-asserted owner login plus extras."""
    return {"Tailscale-User-Login": OWNER, **extra}


# ---------------------------------------------------------------------------
# Deployment config validation (no database)
# ---------------------------------------------------------------------------


def test_local_mode_is_the_default_and_rejects_private_settings() -> None:
    assert private_deployment("local", None, None) is None
    for origin, login in ((ORIGIN, None), (None, OWNER), (ORIGIN, OWNER)):
        with pytest.raises(ValueError, match="tailscale-serve"):
            private_deployment("local", origin, login)


def test_invalid_deployment_mode_rejected() -> None:
    for mode in ("", "LOCAL", "serve", "tailscale", None, 5):
        with pytest.raises(ValueError, match="deployment_mode"):
            private_deployment(mode, None, None)  # type: ignore[arg-type]


def test_partial_private_configuration_rejected() -> None:
    with pytest.raises(ValueError, match="requires both"):
        private_deployment("tailscale-serve", ORIGIN, None)
    with pytest.raises(ValueError, match="requires both"):
        private_deployment("tailscale-serve", None, OWNER)


@pytest.mark.parametrize(
    "raw",
    [
        "http://mac-magic.example.ts.net",  # wrong scheme
        "https://mac-magic.example.ts.net:443",  # explicit port
        "https://mac-magic.example.ts.net:8443",
        "https://user:pw@mac-magic.example.ts.net",  # credentials
        "https://mac-magic.example.ts.net/?q=1",  # query
        "https://mac-magic.example.ts.net/#f",  # fragment
        "https://mac-magic.example.ts.net/path",  # path
        "https://mac-magic.example.ts.net.",  # trailing dot
        "https://*.example.ts.net",  # wildcard
        "https://example.ts.net",  # missing machine label
        "https://mac-magic.example.com",  # not ts.net
        "https://MAC-MAGIC.example.ts.net",  # not canonical lowercase
        " https://mac-magic.example.ts.net",  # padding
        "https://mac_magic.example.ts.net",  # underscore label
        "",
        None,
    ],
)
def test_private_origin_rejects_invalid_shapes(raw: Any) -> None:
    with pytest.raises(ValueError):
        parse_private_origin(raw)


def test_private_origin_rejects_ip_literals() -> None:
    for raw in ("https://1.2.3.4", "https://[::1]"):
        with pytest.raises(ValueError):
            parse_private_origin(raw)


def test_private_origin_accepts_one_canonical_shape() -> None:
    origin, authority = parse_private_origin(ORIGIN)
    assert origin == ORIGIN and authority == AUTHORITY
    dep = private_deployment("tailscale-serve", ORIGIN, OWNER)
    assert dep == DEPLOYMENT


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "owner@example.com,other@example.com",  # comma-joined
        "owner@example.com\x00",  # control character
        "owner@example.com\x7f",
        "owner @example.com",  # whitespace
        "\towner@example.com",
        "owner@example.com\n",
        "x" * 254,
        None,
        42,
    ],
)
def test_owner_login_rejects_invalid_values(raw: Any) -> None:
    with pytest.raises(ValueError):
        validate_owner_login(raw)


def test_owner_login_accepts_one_exact_login() -> None:
    assert validate_owner_login(OWNER) == OWNER


def _write_config(tmp_path: Path, api_extra: str = "") -> Path:
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        "[database]\n"
        'url = "postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_test"\n'
        "\n[api]\n"
        'host = "127.0.0.1"\n'
        "port = 8000\n"
        f"{api_extra}\n"
        "\n[sources.freehire]\n"
        "enabled = false\n"
        'base_url = "https://freehire.test/api/v1/jobs/search"\n'
        "page_size = 5\n"
        'display_name = "Freehire"\n'
        'site_url = "https://freehire.test"\n'
    )
    return cfg


def test_load_config_local_default_and_private_roundtrip(tmp_path: Path) -> None:
    cfg = load_config(_write_config(tmp_path))
    assert cfg.deployment is None
    private = load_config(
        _write_config(
            tmp_path,
            'deployment_mode = "tailscale-serve"\n'
            f'private_origin = "{ORIGIN}"\n'
            f'tailscale_owner_login = "{OWNER}"\n',
        )
    )
    assert private.deployment == DEPLOYMENT


def test_load_config_rejects_invalid_private_settings(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="deployment_mode"):
        load_config(_write_config(tmp_path, 'deployment_mode = "bogus"\n'))
    with pytest.raises(ValueError, match="requires both"):
        load_config(_write_config(tmp_path, 'deployment_mode = "tailscale-serve"\n'))
    with pytest.raises(ValueError, match="contradictory"):
        load_config(_write_config(tmp_path, f'private_origin = "{ORIGIN}"\n'))
    with pytest.raises(ValueError):
        load_config(
            _write_config(
                tmp_path,
                'deployment_mode = "tailscale-serve"\n'
                'private_origin = "https://mac-magic.example.ts.net:8443"\n'
                f'tailscale_owner_login = "{OWNER}"\n',
            )
        )


# ---------------------------------------------------------------------------
# CLI serve preflight (no database, no uvicorn: failure paths return before it)
# ---------------------------------------------------------------------------


def test_serve_preflight_requirements(tmp_path: Path) -> None:
    cfg = load_config(
        _write_config(
            tmp_path,
            'deployment_mode = "tailscale-serve"\n'
            f'private_origin = "{ORIGIN}"\n'
            f'tailscale_owner_login = "{OWNER}"\n',
        )
    )
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html>synthetic</html>")
    assert _private_serve_preflight(cfg, "127.0.0.1", dist) is None
    # exact 127.0.0.1 required
    assert _private_serve_preflight(cfg, "localhost", dist) is not None
    assert _private_serve_preflight(cfg, "::1", dist) is not None
    # missing frontend artifacts fail closed
    assert _private_serve_preflight(cfg, "127.0.0.1", tmp_path / "nope") is not None
    empty = tmp_path / "empty"
    empty.mkdir()
    assert _private_serve_preflight(cfg, "127.0.0.1", empty) is not None
    # non-loopback DSN rejected
    import dataclasses

    from roleradar.config import DatabaseSettings

    bad = dataclasses.replace(
        cfg,
        database=DatabaseSettings(url="postgresql+psycopg://u:p@10.0.0.9:5432/db"),
    )
    assert _private_serve_preflight(bad, "127.0.0.1", dist) is not None


def test_serve_refuses_non_loopback_bind_in_both_modes(tmp_path: Path) -> None:
    local_cfg = _write_config(tmp_path)
    assert main(["--config", str(local_cfg), "serve", "--host", "0.0.0.0"]) == 2
    private_cfg = _write_config(
        tmp_path,
        'deployment_mode = "tailscale-serve"\n'
        f'private_origin = "{ORIGIN}"\n'
        f'tailscale_owner_login = "{OWNER}"\n',
    )
    assert main(["--config", str(private_cfg), "serve", "--host", "0.0.0.0"]) == 2
    # private mode additionally refuses a non-127.0.0.1 loopback bind
    assert main(["--config", str(private_cfg), "serve", "--host", "localhost"]) == 2
    # and a missing frontend
    assert (
        main(["--config", str(private_cfg), "serve", "--static-dir", str(tmp_path / "none")]) == 2
    )


# ---------------------------------------------------------------------------
# Raw ASGI boundary unit tests (no database)
# ---------------------------------------------------------------------------


class EchoApp:
    """Minimal inner ASGI app: reads the full request body and echoes it."""

    def __init__(self) -> None:
        self.scopes: list[dict[str, Any]] = []
        self.bodies: list[bytes] = []

    async def __call__(self, scope, receive, send) -> None:
        self.scopes.append(scope)
        body = b""
        while True:
            message = await receive()
            if message["type"] == "http.request":
                body += message.get("body", b"")
                if not message.get("more_body", False):
                    break
            else:
                break
        self.bodies.append(body)
        payload = json.dumps({"ok": True, "body_len": len(body)}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(payload)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": payload})


def _scope(
    method: str = "GET",
    path: str = "/jobs",
    headers: list[tuple[str, str]] | None = None,
    client: tuple[str, int] | None = ("127.0.0.1", 50000),
) -> dict[str, Any]:
    base = [("host", AUTHORITY), ("tailscale-user-login", OWNER)]
    if headers is not None:
        base = headers
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in base],
        "client": client,
        "server": ("127.0.0.1", 8000),
    }


def _run(middleware: PrivateBoundaryMiddleware, scope: dict, messages: list[dict]) -> dict:
    sent: list[dict] = []

    async def receive() -> dict:
        if messages:
            return messages.pop(0)
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        sent.append(message)

    asyncio.run(middleware(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return {"status": start["status"], "headers": dict(start["headers"]), "body": body}


@pytest.fixture()
def echo() -> EchoApp:
    return EchoApp()


@pytest.fixture()
def mw(echo: EchoApp) -> PrivateBoundaryMiddleware:
    return PrivateBoundaryMiddleware(echo, DEPLOYMENT)


def test_boundary_passes_valid_request_and_forces_https(mw, echo) -> None:
    resp = _run(mw, _scope(), [])
    assert resp["status"] == 200
    assert echo.scopes[0]["scheme"] == "https"  # redirects/links stay on https origin
    assert resp["headers"][b"referrer-policy"] == b"no-referrer"
    assert resp["headers"][b"x-frame-options"] == b"DENY"
    assert resp["headers"][b"content-security-policy"] == b"frame-ancestors 'none'"
    assert resp["headers"][b"cache-control"] == b"no-store, max-age=0"


def test_boundary_keeps_hashed_assets_cacheable_but_still_protected(mw) -> None:
    # M09A.2 tightened rule: only a successful (200) GET of a recognized
    # content-hashed asset basename is cacheable; see test_m09a2_private_gaps
    # for the no-store cases (errors, non-hashed names, non-asset paths).
    resp = _run(mw, _scope(path="/assets/app-1a2b3c4d.js"), [])
    assert resp["status"] == 200
    assert b"cache-control" not in resp["headers"]  # hashed asset stays cacheable
    assert resp["headers"][b"x-frame-options"] == b"DENY"
    assert resp["headers"][b"referrer-policy"] == b"no-referrer"


@pytest.mark.parametrize(
    "headers,client,code",
    [
        (
            [("host", "evil.example.com"), ("tailscale-user-login", OWNER)],
            ("127.0.0.1", 1),
            "bad_host",
        ),
        (
            [("host", AUTHORITY), ("host", AUTHORITY), ("tailscale-user-login", OWNER)],
            ("127.0.0.1", 1),
            "bad_host",
        ),
        (
            [("host", f"{AUTHORITY}:443"), ("tailscale-user-login", OWNER)],
            ("127.0.0.1", 1),
            "bad_host",
        ),
        ([], ("127.0.0.1", 1), "bad_host"),  # missing Host and identity
        ([("host", AUTHORITY)], ("127.0.0.1", 1), "bad_identity"),  # missing login
        (
            [("host", AUTHORITY), ("tailscale-user-login", "mallory@example.com")],
            ("127.0.0.1", 1),
            "bad_identity",
        ),
        (
            [("host", AUTHORITY), ("tailscale-user-login", OWNER), ("tailscale-user-login", OWNER)],
            ("127.0.0.1", 1),
            "bad_identity",
        ),
        (
            [("host", AUTHORITY), ("tailscale_user_login", OWNER)],
            ("127.0.0.1", 1),
            "bad_identity",
        ),  # underscore variant
        (
            [
                ("host", AUTHORITY),
                ("tailscale-user-login", OWNER),
                ("tailscale-funnel-request", "1"),
            ],
            ("127.0.0.1", 1),
            "funnel_rejected",
        ),
        (
            [
                ("host", AUTHORITY),
                ("tailscale-user-login", OWNER),
                ("tailscale_funnel_request", "1"),
            ],
            ("127.0.0.1", 1),
            "funnel_rejected",
        ),
        (
            [("host", AUTHORITY), ("tailscale-user-login", OWNER)],
            ("203.0.113.9", 1),
            "non_loopback_peer",
        ),
        ([("host", AUTHORITY), ("tailscale-user-login", OWNER)], None, "non_loopback_peer"),
    ],
)
def test_boundary_fail_closed(mw, echo, headers, client, code) -> None:
    resp = _run(mw, _scope(headers=headers, client=client), [])
    assert resp["status"] == 403
    assert json.loads(resp["body"])["detail"]["error"] == code
    assert resp["headers"][b"cache-control"] == b"no-store, max-age=0"
    assert echo.scopes == []  # the inner app never ran


def test_boundary_forwarded_headers_carry_no_authority(mw, echo) -> None:
    scope = _scope(
        headers=[
            ("host", AUTHORITY),
            ("tailscale-user-login", OWNER),
            ("x-forwarded-host", "evil.example.com"),
            ("x-forwarded-proto", "http"),
            ("x-forwarded-for", "203.0.113.9"),
            ("forwarded", "for=203.0.113.9;host=evil.example.com;proto=https"),
        ]
    )
    resp = _run(mw, scope, [])
    assert resp["status"] == 200  # forwarded injection changes nothing
    # ...and cannot recover a missing identity
    scope2 = _scope(
        headers=[
            ("host", AUTHORITY),
            ("x-forwarded-for", OWNER),
            ("x-forwarded-host", AUTHORITY),
        ]
    )
    resp2 = _run(mw, scope2, [])
    assert resp2["status"] == 403
    assert json.loads(resp2["body"])["detail"]["error"] == "bad_identity"


def _write_scope(**kw: Any) -> dict:
    headers = kw.pop(
        "headers",
        [
            ("host", AUTHORITY),
            ("tailscale-user-login", OWNER),
            ("origin", ORIGIN),
            ("content-type", "application/json"),
        ],
    )
    return _scope(
        method=kw.pop("method", "PUT"), path=kw.pop("path", "/review/undo"), headers=headers, **kw
    )


def test_write_requires_exact_origin(mw, echo) -> None:
    body = [{"type": "http.request", "body": b'{"receipt":"x"}', "more_body": False}]
    for origin in (
        None,  # missing
        "null",
        "http://mac-magic.example.ts.net",
        f"https://{AUTHORITY}:8443",
        "https://other.tailnet.ts.net",
        "https://localhost:8000",
        "::::",
    ):
        headers = [
            ("host", AUTHORITY),
            ("tailscale-user-login", OWNER),
            ("content-type", "application/json"),
        ]
        if origin is not None:
            headers.append(("origin", origin))
        resp = _run(mw, _write_scope(headers=headers), list(body))
        assert resp["status"] == 403, origin
        assert json.loads(resp["body"])["detail"]["error"] == "cross_origin"
    # duplicate Origin headers fail
    headers = [
        ("host", AUTHORITY),
        ("tailscale-user-login", OWNER),
        ("origin", ORIGIN),
        ("origin", ORIGIN),
        ("content-type", "application/json"),
    ]
    resp = _run(mw, _write_scope(headers=headers), list(body))
    assert resp["status"] == 403
    # exact origin passes and the body reaches the app intact
    resp = _run(mw, _write_scope(), list(body))
    assert resp["status"] == 200
    assert echo.bodies[-1] == b'{"receipt":"x"}'


def test_write_fetch_metadata(mw) -> None:
    body = [{"type": "http.request", "body": b"{}", "more_body": False}]
    base = [
        ("host", AUTHORITY),
        ("tailscale-user-login", OWNER),
        ("origin", ORIGIN),
        ("content-type", "application/json"),
    ]
    for site in ("same-origin",):
        resp = _run(mw, _write_scope(headers=[*base, ("sec-fetch-site", site)]), list(body))
        assert resp["status"] == 200
    for site in ("cross-site", "same-site", "none"):
        resp = _run(mw, _write_scope(headers=[*base, ("sec-fetch-site", site)]), list(body))
        assert resp["status"] == 403
        assert json.loads(resp["body"])["detail"]["error"] == "fetch_metadata"


def test_write_content_type_and_encoding(mw) -> None:
    body = [{"type": "http.request", "body": b"a=1", "more_body": False}]
    base = [("host", AUTHORITY), ("tailscale-user-login", OWNER), ("origin", ORIGIN)]
    for ct, expected in (
        ([("content-type", "text/plain")], 415),
        ([("content-type", "application/x-www-form-urlencoded")], 415),
        ([], 415),  # missing content type
        ([("content-type", "application/json"), ("content-type", "application/json")], 415),
        ([("content-type", "application/json; charset=utf-8")], 200),
    ):
        resp = _run(mw, _write_scope(headers=[*base, *ct]), list(body))
        assert resp["status"] == expected, ct
    # unsupported content encoding
    resp = _run(
        mw,
        _write_scope(
            headers=[*base, ("content-type", "application/json"), ("content-encoding", "gzip")]
        ),
        list(body),
    )
    assert resp["status"] == 415
    # identity encoding is fine
    resp = _run(
        mw,
        _write_scope(
            headers=[*base, ("content-type", "application/json"), ("content-encoding", "identity")]
        ),
        list(body),
    )
    assert resp["status"] == 200


def test_write_length_and_streaming_cap(mw, echo) -> None:
    base = [
        ("host", AUTHORITY),
        ("tailscale-user-login", OWNER),
        ("origin", ORIGIN),
        ("content-type", "application/json"),
    ]
    good = b'{"receipt":"x"}'
    # content-length over the cap: rejected before reading
    resp = _run(
        mw, _write_scope(headers=[*base, ("content-length", str(MAX_PRIVATE_BODY_BYTES + 1))]), []
    )
    assert resp["status"] == 413
    # invalid / ambiguous lengths
    for cl in ("abc", "-5", "12.5"):
        resp = _run(mw, _write_scope(headers=[*base, ("content-length", cl)]), [])
        assert resp["status"] == 400, cl
    resp = _run(
        mw,
        _write_scope(headers=[*base, ("content-length", "10"), ("content-length", "20")]),
        [],
    )
    assert resp["status"] == 400
    # content-length together with chunked transfer-encoding is ambiguous
    resp = _run(
        mw,
        _write_scope(headers=[*base, ("content-length", "10"), ("transfer-encoding", "chunked")]),
        [],
    )
    assert resp["status"] == 400
    # unsupported transfer encoding
    resp = _run(mw, _write_scope(headers=[*base, ("transfer-encoding", "gzip")]), [])
    assert resp["status"] == 400
    # exactly at the cap passes
    padded = b'{"x":"' + b"a" * (MAX_PRIVATE_BODY_BYTES - 8) + b'"}'
    assert len(padded) == MAX_PRIVATE_BODY_BYTES
    resp = _run(
        mw,
        _write_scope(headers=[*base, ("content-length", str(len(padded)))]),
        [{"type": "http.request", "body": padded, "more_body": False}],
    )
    assert resp["status"] == 200 and echo.bodies[-1] == padded
    # streamed body WITHOUT content-length crossing the cap stops reading: 413
    chunks = [
        {"type": "http.request", "body": b"x" * 8192, "more_body": True},
        {"type": "http.request", "body": b"x" * 8192, "more_body": True},
        {"type": "http.request", "body": b"x" * 100, "more_body": False},
    ]
    resp = _run(mw, _write_scope(headers=base), list(chunks))
    assert resp["status"] == 413
    assert json.loads(resp["body"])["detail"]["error"] == "body_too_large"
    # streamed body within the cap (chunked, no content-length) passes whole
    chunks = [
        {"type": "http.request", "body": good[:5], "more_body": True},
        {"type": "http.request", "body": good[5:], "more_body": False},
    ]
    resp = _run(mw, _write_scope(headers=base), list(chunks))
    assert resp["status"] == 200 and echo.bodies[-1] == good


def test_reads_do_not_require_origin_and_live_gets_pass(mw) -> None:
    for path in ("/jobs", "/review", "/health", "/live/boards", "/"):
        resp = _run(
            mw,
            _scope(path=path, headers=[("host", AUTHORITY), ("tailscale-user-login", OWNER)]),
            [],
        )
        assert resp["status"] == 200, path
    # a GET on a write path is a read: no Origin needed
    resp = _run(
        mw,
        _scope(
            method="GET",
            path="/review",
            headers=[("host", AUTHORITY), ("tailscale-user-login", OWNER)],
        ),
        [],
    )
    assert resp["status"] == 200


def test_boundary_logs_are_sanitized(mw) -> None:
    import logging

    records: list[str] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record.getMessage())

    logger = logging.getLogger("roleradar.private")
    handler = _Capture(level=logging.INFO)
    old_level = logger.level
    old_disabled = logger.disabled
    logger.setLevel(logging.INFO)
    logger.disabled = False  # other suites' caplog use can leave loggers disabled
    logger.addHandler(handler)
    try:
        _run(
            mw,
            _scope(
                path="/jobs?secret-query=1",
                headers=[("host", AUTHORITY), ("tailscale-user-login", OWNER)],
            ),
            [],
        )
        _run(mw, _scope(headers=[("host", "evil.example.com")]), [])
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        logger.disabled = old_disabled
    blob = "\n".join(records)
    assert "secret-query" not in blob
    assert AUTHORITY not in blob
    assert OWNER not in blob
    assert "/jobs" not in blob  # route category only, never the target
    assert "category=api status=200" in blob
    assert "category=rejected status=403" in blob


# ---------------------------------------------------------------------------
# DB-backed private app: boundary over real routes and the static mount
# ---------------------------------------------------------------------------


@pytest.fixture()
def static_dir(tmp_path: Path) -> Path:
    d = tmp_path / "dist"
    (d / "assets").mkdir(parents=True)
    (d / "index.html").write_text("<html><body>synthetic shell ZZSHELL</body></html>")
    (d / "assets" / "app.js").write_text("console.log('synthetic asset')")
    (d / "assets" / "app-1a2b3c4d.js").write_text("console.log('synthetic hashed asset')")
    (d / "subdir").mkdir()
    (d / "subdir" / "index.html").write_text("<html>synthetic subdir</html>")
    return d


def make_private_client(
    engine: Engine,
    session_factory: sessionmaker,
    *,
    sources=None,
    now=NOW,
    live_service=None,
    static_dir: Path | None = None,
    peer: tuple[str, int] = ("127.0.0.1", 50000),
) -> TestClient:
    clock = now if callable(now) else (lambda: now)
    app = create_app(
        session_factory,
        sources or make_sources(),
        now=clock,
        live_service=live_service,
        static_dir=static_dir,
        deployment=DEPLOYMENT,
    )
    return TestClient(app, base_url=ORIGIN, client=peer)


@pytest.fixture()
def client(engine: Engine, session_factory: sessionmaker, static_dir: Path) -> TestClient:
    return make_private_client(engine, session_factory, static_dir=static_dir)


@pytest.fixture()
def seeded(session_factory: sessionmaker) -> dict[str, int]:
    return seed_simple(session_factory)


READ_PATHS = ["/", "/health", "/jobs", "/review", "/assets/app.js", "/subdir/"]


@pytest.mark.parametrize("path", READ_PATHS)
def test_private_reads_pass_with_full_boundary(client: TestClient, seeded, path: str) -> None:
    resp = client.get(path, headers=H())
    assert resp.status_code == 200, (path, resp.status_code, resp.text)
    assert resp.headers["referrer-policy"] == "no-referrer"
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["content-security-policy"] == "frame-ancestors 'none'"
    # M09A.2: even under /assets/ only recognized content-hashed assets may
    # cache; a plain app.js is no-store now (see test_m09a2_private_gaps).
    assert "no-store" in resp.headers["cache-control"]


def test_private_hashed_asset_read_stays_cacheable_but_protected(
    client: TestClient, seeded
) -> None:
    resp = client.get("/assets/app-1a2b3c4d.js", headers=H())
    assert resp.status_code == 200
    assert "no-store" not in resp.headers.get("cache-control", "")
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["referrer-policy"] == "no-referrer"


@pytest.mark.parametrize("path", READ_PATHS)
@pytest.mark.parametrize(
    "headers,peer,code",
    [
        ({"Host": "evil.example.com"}, ("127.0.0.1", 50000), "bad_host"),
        ({"Tailscale-User-Login": "mallory@example.com"}, ("127.0.0.1", 50000), "bad_identity"),
        (
            {"Tailscale-User-Login": OWNER, "Tailscale-Funnel-Request": "1"},
            ("127.0.0.1", 50000),
            "funnel_rejected",
        ),
        ({"Tailscale-User-Login": OWNER}, ("203.0.113.9", 50000), "non_loopback_peer"),
    ],
)
def test_private_reads_fail_closed(
    engine: Engine,
    session_factory: sessionmaker,
    static_dir: Path,
    seeded,
    path,
    headers,
    peer,
    code,
) -> None:
    c = make_private_client(engine, session_factory, static_dir=static_dir, peer=peer)
    resp = c.get(path, headers=headers)
    assert resp.status_code == 403, (path, resp.status_code)
    assert resp.json()["detail"]["error"] == code
    assert "no-store" in resp.headers["cache-control"]
    assert "ZZSHELL" not in resp.text  # no protected content leaks
    if path == "/jobs":
        assert "Backend Engineer" not in resp.text


def test_private_missing_or_duplicate_identity_fails(
    engine: Engine, session_factory, seeded
) -> None:
    c = make_private_client(engine, session_factory)
    assert c.get("/jobs").status_code == 403  # no login header at all
    assert (
        c.get(
            "/jobs", headers=[("Tailscale-User-Login", OWNER), ("Tailscale-User-Login", OWNER)]
        ).status_code
        == 403
    )
    assert c.get("/jobs", headers={"Tailscale_User_Login": OWNER}).status_code == 403
    assert (
        c.get(
            "/jobs", headers={"Host": f"{AUTHORITY}:443", "Tailscale-User-Login": OWNER}
        ).status_code
        == 403
    )
    # health endpoints are NOT a localhost bypass either
    assert c.get("/health").status_code == 403


def test_private_forwarded_injection_cannot_select_origin_or_redirect(
    client: TestClient, seeded
) -> None:
    resp = client.get(
        "/jobs",
        headers=H(
            **{
                "X-Forwarded-Host": "evil.example.com",
                "X-Forwarded-Proto": "http",
                "X-Forwarded-For": "203.0.113.9",
                "Forwarded": "for=203.0.113.9;host=evil.example.com;proto=https",
            }
        ),
    )
    assert resp.status_code == 200
    assert resp.json()["total"] == 3  # forwarded headers changed nothing
    # trailing-slash / mount redirect stays on the configured https origin
    redir = client.get("/subdir", headers=H(), follow_redirects=False)
    assert redir.status_code in (307, 308), (redir.status_code, redir.text[:200])
    location = redir.headers["location"]
    assert location == f"{ORIGIN}/subdir/"
    assert not location.startswith("http://")
    assert "evil.example.com" not in location


# ---------------------------------------------------------------------------
# Cross-origin writes do no work (review mutations under the private boundary)
# ---------------------------------------------------------------------------


def put_private(client: TestClient, job_id: int, state: str, basis: str, **header_extra: str):
    return client.put(
        f"/review/vacancies/{job_id}",
        json={"state": state, "basis": basis},
        headers=H(Origin=ORIGIN, **header_extra),
    )


def get_basis_private(client: TestClient, job_id: int) -> str:
    resp = client.get(f"/jobs/{job_id}", headers=H())
    assert resp.status_code == 200, resp.text
    basis = resp.json()["action_basis"]
    assert basis
    return basis


def test_private_review_write_requires_exact_origin_and_does_no_work(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    ids = seeded
    basis = get_basis_private(client, ids["fh-1"])
    bad_origins = [
        "http://mac-magic.example.ts.net",  # wrong scheme
        f"https://{AUTHORITY}:8443",  # wrong port
        "https://other.tailnet.ts.net",  # another tailnet
        "https://localhost:8000",  # localhost origin
        "null",
        "::::",  # malformed
    ]
    for origin in bad_origins:
        resp = client.put(
            f"/review/vacancies/{ids['fh-1']}",
            json={"state": "saved", "basis": basis},
            headers=H(Origin=origin),
        )
        assert resp.status_code == 403, origin
        assert resp.json()["detail"]["error"] == "cross_origin"
        assert "no-store" in resp.headers["cache-control"]
    # missing Origin
    resp = client.put(
        f"/review/vacancies/{ids['fh-1']}", json={"state": "saved", "basis": basis}, headers=H()
    )
    assert resp.status_code == 403
    # duplicate Origin headers
    resp = client.put(
        f"/review/vacancies/{ids['fh-1']}",
        json={"state": "saved", "basis": basis},
        headers=[("Tailscale-User-Login", OWNER), ("Origin", ORIGIN), ("Origin", ORIGIN)],
    )
    assert resp.status_code == 403
    # conflicting fetch metadata
    for site in ("cross-site", "none", "same-site"):
        resp = put_private(client, ids["fh-1"], "saved", basis, **{"Sec-Fetch-Site": site})
        assert resp.status_code == 403
        assert resp.json()["detail"]["error"] == "fetch_metadata"
    # nothing was written anywhere
    assert decisions(session_factory) == []
    assert client.get("/review", headers=H()).json()["total"] == 0
    # the exact origin succeeds
    resp = put_private(client, ids["fh-1"], "saved", basis, **{"Sec-Fetch-Site": "same-origin"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["changed"] is True and resp.json()["undo_receipt"]
    assert [d.state for d in decisions(session_factory)] == ["saved"]


def test_private_review_body_cap_and_content_type_before_parsing(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    ids = seeded
    # oversized body -> 413, no write
    big = client.put(
        f"/review/vacancies/{ids['fh-1']}",
        content=b'{"state": "saved", "basis": "' + b"x" * (17 * 1024) + b'"}',
        headers=H(Origin=ORIGIN, **{"Content-Type": "application/json"}),
    )
    assert big.status_code == 413
    assert big.json()["detail"]["error"] == "body_too_large"
    assert "no-store" in big.headers["cache-control"]
    # form content type -> 415 before parsing
    form = client.put(
        f"/review/vacancies/{ids['fh-1']}",
        content=b"state=saved&basis=x",
        headers=H(Origin=ORIGIN, **{"Content-Type": "application/x-www-form-urlencoded"}),
    )
    assert form.status_code == 415
    # malformed JSON -> sanitized 422
    bad = client.put(
        f"/review/vacancies/{ids['fh-1']}",
        content=b'{"state": "saved", "basis": ',
        headers=H(Origin=ORIGIN, **{"Content-Type": "application/json"}),
    )
    assert bad.status_code == 422
    assert bad.json()["detail"] == {
        "error": "invalid_request",
        "message": "the request body is not valid JSON",
    }
    assert decisions(session_factory) == []
    # boundary size exactly at the cap still parses: pad a valid-JSON body
    # with trailing whitespace to exactly 16 KiB — it must reach schema
    # handling (409 invalid basis), not the 413 cap
    compact = b'{"state": "saved", "basis": "v1.AAAA.BBBB"}'
    padded = compact + b" " * (MAX_PRIVATE_BODY_BYTES - len(compact))
    assert len(padded) == MAX_PRIVATE_BODY_BYTES
    resp = client.put(
        f"/review/vacancies/{ids['fh-1']}",
        content=padded,
        headers=H(Origin=ORIGIN, **{"Content-Type": "application/json"}),
    )
    assert resp.status_code == 409  # invalid basis, not 413
    assert resp.json()["detail"]["error"] == "invalid_basis"
    assert decisions(session_factory) == []


def test_private_preflight_options_cannot_do_work(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    resp = client.options(
        "/live/lookup",
        headers=H(Origin="https://evil.example.com", **{"Access-Control-Request-Method": "POST"}),
    )
    assert resp.status_code == 405  # CORS stays disabled; no handler ran
    with session_factory() as session:
        assert session.execute(select(func.count(ProviderRequest.id))).scalar_one() == 0


# ---------------------------------------------------------------------------
# M07A review contracts under the private boundary, from two clients
# ---------------------------------------------------------------------------


def test_m07a_flows_work_under_private_boundary_from_two_clients(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    # Two clients (e.g. Mac + iPhone) of the SAME serve process: one app, two
    # loopback peers presenting the same Serve-asserted owner login.
    app = create_app(session_factory, make_sources(), now=lambda: NOW, deployment=DEPLOYMENT)
    mac = TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50001))
    phone = TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50002))
    ids = seeded
    # save from the "mac" client
    basis = get_basis_private(mac, ids["fh-1"])
    saved = put_private(mac, ids["fh-1"], "saved", basis)
    assert saved.status_code == 200 and saved.json()["changed"] is True
    receipt = saved.json()["undo_receipt"]
    # the "phone" client sees the same state (one source of truth)
    row = next(i for i in phone.get("/jobs", headers=H()).json()["items"] if i["id"] == ids["fh-1"])
    assert row["personal_state"] == "saved"
    assert phone.get("/review", params={"tab": "saved"}, headers=H()).json()["total"] == 1
    # identical retry returns the prior receipt, no new write
    again = put_private(phone, ids["fh-1"], "saved", basis)
    assert again.status_code == 200
    assert again.json()["changed"] is False and again.json()["undo_receipt"] == receipt
    # stale basis (pre-save) is rejected
    stale = put_private(phone, ids["fh-1"], "dismissed", basis)
    assert stale.status_code == 409 and stale.json()["detail"]["error"] == "stale_basis"
    # association-bound basis: fh-2's basis cannot address fh-1
    other = get_basis_private(phone, ids["fh-2"])
    wrong = put_private(phone, ids["fh-1"], "saved", other)
    assert wrong.status_code == 409 and wrong.json()["detail"]["error"] == "invalid_basis"
    # undo from the phone, single use
    u = phone.post("/review/undo", json={"receipt": receipt}, headers=H(Origin=ORIGIN))
    assert u.status_code == 200 and u.json()["changed"] is True
    u2 = phone.post("/review/undo", json={"receipt": receipt}, headers=H(Origin=ORIGIN))
    assert u2.status_code == 200 and u2.json()["changed"] is False
    assert decisions(session_factory) == []
    # restore via a fresh basis
    basis2 = get_basis_private(mac, ids["fh-2"])
    put_private(mac, ids["fh-2"], "dismissed", basis2)
    review = mac.get("/review", params={"tab": "dismissed"}, headers=H()).json()
    restore_basis = review["items"][0]["personal"]["basis"]
    restored = put_private(mac, ids["fh-2"], "unreviewed", restore_basis)
    assert restored.status_code == 200 and restored.json()["state"] == "unreviewed"
    assert decisions(session_factory) == []


def test_private_writer_busy_and_restart_invalidate_receipt(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    ids = seeded
    client = make_private_client(engine, session_factory)
    basis = get_basis_private(client, ids["fh-1"])
    saved = put_private(client, ids["fh-1"], "saved", basis).json()
    receipt = saved["undo_receipt"]
    # writer busy: another writer holds the shared lock -> 503, no change
    with IngestionLock(engine):
        busy = put_private(client, ids["fh-2"], "saved", get_basis_private(client, ids["fh-2"]))
    assert busy.status_code == 503
    assert busy.json()["detail"]["error"] == "writer_busy"
    assert [d.vacancy_id for d in decisions(session_factory)] == [ids["fh-1"]]
    # restart: a new app instance forgets the in-process receipt but keeps
    # the durable decision
    restarted = make_private_client(engine, session_factory)
    u = restarted.post("/review/undo", json={"receipt": receipt}, headers=H(Origin=ORIGIN))
    assert u.status_code == 409 and u.json()["detail"]["error"] == "unknown_receipt"
    review = restarted.get("/review", params={"tab": "saved"}, headers=H()).json()
    assert review["total"] == 1 and review["items"][0]["job"]["id"] == ids["fh-1"]
    # reread server state after the "dropped" response: a fresh read agrees
    row = next(
        i for i in restarted.get("/jobs", headers=H()).json()["items"] if i["id"] == ids["fh-1"]
    )
    assert row["personal_state"] == "saved"


def test_private_undo_expiry_under_boundary(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    class MutableClock:
        def __init__(self, t: datetime) -> None:
            self.t = t

        def __call__(self) -> datetime:
            return self.t

    clock = MutableClock(NOW)
    client = make_private_client(engine, session_factory, now=clock)
    ids = seeded
    basis = get_basis_private(client, ids["fh-1"])
    saved = put_private(client, ids["fh-1"], "saved", basis).json()
    clock.t = NOW + timedelta(minutes=11)
    u = client.post(
        "/review/undo", json={"receipt": saved["undo_receipt"]}, headers=H(Origin=ORIGIN)
    )
    assert u.status_code == 409 and u.json()["detail"]["error"] == "receipt_expired"


# ---------------------------------------------------------------------------
# Live actions under the private boundary (mocked provider transports)
# ---------------------------------------------------------------------------


def _lever_client(engine: Engine, session_factory, transport, *, clock=None, wall=None):
    from tests.test_m04e_live import SOURCES as LEVER_SOURCES

    clock = clock or FakeClock()
    wall = wall or WallClock()
    service = make_lever_service(engine, transport, clock, wall)
    app = create_app(
        session_factory,
        dict(LEVER_SOURCES),
        now=wall,
        live_service=service,
        deployment=DEPLOYMENT,
    )
    return TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000))


def _ledger_count(session_factory) -> int:
    with session_factory() as session:
        return session.execute(select(func.count(ProviderRequest.id))).scalar_one()


def test_private_live_lookup_success_and_zero_dispatch_on_rejection(
    engine: Engine, session_factory: sessionmaker
) -> None:
    transport, requests = static_handler(load_fixture("lever", "live_veo.json"))
    client = _lever_client(engine, session_factory, transport)
    # plain reads and health: zero provider requests
    for path in ("/health", "/jobs", "/catalog/summary", "/live/boards", "/live/search-sources"):
        resp = client.get(path, headers=H())
        assert resp.status_code == 200, (path, resp.text)
        assert "no-store" in resp.headers["cache-control"]
    assert requests == [] and _ledger_count(session_factory) == 0
    # unauthorized origin: 403 before any dispatch
    resp = client.post(
        "/live/lookup", json={"source": "lever-veo"}, headers=H(Origin="https://evil.example.com")
    )
    assert resp.status_code == 403
    assert "no-store" in resp.headers["cache-control"]
    assert requests == [] and _ledger_count(session_factory) == 0
    # missing origin
    resp = client.post("/live/lookup", json={"source": "lever-veo"}, headers=H())
    assert resp.status_code == 403 and requests == []
    # exact origin dispatches exactly one bounded page, no-store response
    resp = client.post("/live/lookup", json={"source": "lever-veo"}, headers=H(Origin=ORIGIN))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "ok" and body["dispatched"] is True
    assert "no-store" in resp.headers["cache-control"]
    assert len(requests) == 1 and _ledger_count(session_factory) == 1
    # unknown / not-allowlisted sources: sanitized errors, no-store, zero dispatch
    before = len(requests)
    resp = client.post("/live/lookup", json={"source": "no-such"}, headers=H(Origin=ORIGIN))
    assert resp.status_code == 404 and "no-store" in resp.headers["cache-control"]
    resp = client.post("/live/lookup", json={"source": "lever-seb"}, headers=H(Origin=ORIGIN))
    assert resp.status_code == 403 and "no-store" in resp.headers["cache-control"]
    assert len(requests) == before and _ledger_count(session_factory) == 1


def test_private_live_lookup_throttled_response_policy_and_embargo(
    engine: Engine, session_factory: sessionmaker
) -> None:
    transport, requests = static_handler("[]", status=429, headers={"retry-after": "120"})
    client = _lever_client(engine, session_factory, transport)
    resp = client.post("/live/lookup", json={"source": "lever-veo"}, headers=H(Origin=ORIGIN))
    assert resp.status_code == 200
    body = resp.json()
    assert body["error_kind"] == "throttled" and body["dispatched"] is True
    assert "no-store" in resp.headers["cache-control"]
    assert len(requests) == 1  # charged once
    with session_factory() as session:
        rows = list(session.execute(select(LiveEmbargo)).scalars())
    assert len(rows) == 1  # durable embargo, restart-safe
    # a second click within the embargo: cooldown answer, zero new dispatch
    resp2 = client.post("/live/lookup", json={"source": "lever-inpay-2"}, headers=H(Origin=ORIGIN))
    assert resp2.status_code == 200
    assert resp2.json()["status"] == "cooldown" or resp2.json()["dispatched"] is False
    assert len(requests) == 1


def test_private_live_search_mocked_transport(
    engine: Engine, session_factory: sessionmaker
) -> None:
    from tests.test_m04f_live_search import SOURCES as CD_SOURCES
    from tests.test_m04f_transport import DualClock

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
    # reads dispatch nothing
    assert client.get("/live/search-sources", headers=H()).status_code == 200
    assert server.requests == []
    # wrong origin: refused before dispatch
    resp = client.post(
        "/live/search",
        json={"source": "careersdenmark", "query": "synthetic", "area": "denmark", "pages": 1},
        headers=H(Origin="https://localhost:8000"),
    )
    assert resp.status_code == 403 and server.requests == []
    # validation error (passes the schema, fails the service's trimmed-term
    # rule): sanitized 422, no-store, zero dispatch — the term is not echoed
    resp = client.post(
        "/live/search",
        json={"source": "careersdenmark", "query": " " * 120, "area": "denmark", "pages": 1},
        headers=H(Origin=ORIGIN),
    )
    assert resp.status_code == 422
    assert "no-store" in resp.headers["cache-control"]
    assert resp.json()["detail"] == "query must be a trimmed 1-120 character search term"
    assert server.requests == []
    # accepted action dispatches through the mock and stays no-store
    resp = client.post(
        "/live/search",
        json={"source": "careersdenmark", "query": "synthetic", "area": "denmark", "pages": 1},
        headers=H(Origin=ORIGIN, **{"Sec-Fetch-Site": "same-origin"}),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "ok"
    assert "no-store" in resp.headers["cache-control"]
    assert len(server.requests) > 0
    assert _ledger_count(session_factory) > 0
    # the synthetic query/result markers never persist anywhere
    with session_factory() as session:
        from roleradar.models import Base

        for table in Base.metadata.sorted_tables:
            for row in session.execute(select(table)).all():
                blob = str(tuple(row))
                assert "ZZSYNTH-LIVE-1" not in blob
                assert "synthetic" not in blob


def test_private_rejected_requests_and_errors_are_no_store_and_sanitized(
    client: TestClient, seeded
) -> None:
    # rejected boundary request
    resp = client.get("/jobs", headers={"Host": "evil.example.com", "Tailscale-User-Login": OWNER})
    assert resp.status_code == 403
    assert "no-store" in resp.headers["cache-control"]
    assert "Backend Engineer" not in resp.text
    # API error path (unknown job) is no-store and sanitized
    resp = client.get("/jobs/999999", headers=H())
    assert resp.status_code == 404 and "no-store" in resp.headers["cache-control"]
    # review error path no-store
    resp = client.get("/review", params={"limit": 0}, headers=H())
    assert resp.status_code == 422 and "no-store" in resp.headers["cache-control"]
    # HTML shell is protected and no-store
    resp = client.get("/", headers=H())
    assert resp.status_code == 200
    assert "ZZSHELL" in resp.text
    assert "no-store" in resp.headers["cache-control"]


def test_local_mode_unchanged_without_deployment(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    """Default local mode keeps the loopback workflow: no boundary headers,
    loopback origin-if-present on writes, Origin-less CLI writes work."""
    from tests.m07a_helpers import LOOPBACK_ORIGIN, get_basis, put_vacancy

    app = create_app(session_factory, make_sources(), now=lambda: NOW)
    local = TestClient(app, base_url=LOOPBACK_ORIGIN)
    ids = seeded
    assert local.get("/health").status_code == 200
    basis = get_basis(local, ids["fh-1"])
    resp = put_vacancy(local, ids["fh-1"], "saved", basis, origin=None)
    assert resp.status_code == 200
    assert [d.state for d in decisions(session_factory)] == ["saved"]
    # a private-style request (ts.net Host + identity header) is NOT special
    # in local mode: the Host guard rejects the non-loopback host.
    resp = local.put(
        f"/review/vacancies/{ids['fh-2']}",
        json={"state": "saved", "basis": get_basis(local, ids["fh-2"])},
        headers={"Host": AUTHORITY, "Tailscale-User-Login": OWNER, "Origin": ORIGIN},
    )
    assert resp.status_code == 403
    assert resp.json()["detail"]["error"] == "non_loopback_host"


# ---------------------------------------------------------------------------
# Review fixes (PR #28): server-generated 500s keep the private header
# policy; the DSN preflight validates the EFFECTIVE connection destination
# ---------------------------------------------------------------------------


def test_boundary_unhandled_exception_gets_full_header_policy() -> None:
    """Starlette's ServerErrorMiddleware sits OUTSIDE user middleware, so an
    unhandled exception must be answered by the boundary itself: sanitized 500
    with no-store + referrer + framing headers, no traceback in the body."""

    class Boom:
        async def __call__(self, scope, receive, send) -> None:
            raise RuntimeError("ZZSECRET-TRACEBACK-DETAIL")

    mw = PrivateBoundaryMiddleware(Boom(), DEPLOYMENT)
    resp = _run(mw, _scope(), [])
    assert resp["status"] == 500
    assert resp["headers"][b"cache-control"] == b"no-store, max-age=0"
    assert resp["headers"][b"referrer-policy"] == b"no-referrer"
    assert resp["headers"][b"x-frame-options"] == b"DENY"
    assert resp["headers"][b"content-security-policy"] == b"frame-ancestors 'none'"
    assert b"ZZSECRET-TRACEBACK-DETAIL" not in resp["body"]
    assert json.loads(resp["body"])["detail"]["error"] == "internal_error"


def test_private_api_unhandled_db_error_gets_header_policy(
    engine: Engine, session_factory: sessionmaker
) -> None:
    """A database failure inside /jobs (unhandled by any route) still gets the
    private header policy on the generated 500 — not a bare ServerErrorMiddleware
    response."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker as sm

    bad_engine = create_engine(
        "postgresql+psycopg://roleradar:roleradar@127.0.0.1:59999/roleradar_test"
    )
    bad_factory = sm(bind=bad_engine)
    app = create_app(bad_factory, make_sources(), now=lambda: NOW, deployment=DEPLOYMENT)
    client = TestClient(
        app, base_url=ORIGIN, client=("127.0.0.1", 50000)
    )  # raise_server_exceptions=True
    resp = client.get("/jobs", headers=H())
    assert resp.status_code == 500
    assert "no-store" in resp.headers["cache-control"]
    assert resp.headers["referrer-policy"] == "no-referrer"
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["content-security-policy"] == "frame-ancestors 'none'"
    assert "Traceback" not in resp.text and "OperationalError" not in resp.text
    bad_engine.dispose()


def test_private_preflight_rejects_dsn_query_host_overrides(tmp_path: Path) -> None:
    """psycopg honors query-string host/hostaddr over the URL authority, so the
    preflight must validate the EFFECTIVE destination, not just the authority."""
    import dataclasses

    from roleradar.config import DatabaseSettings

    cfg = load_config(
        _write_config(
            tmp_path,
            'deployment_mode = "tailscale-serve"\n'
            f'private_origin = "{ORIGIN}"\n'
            f'tailscale_owner_login = "{OWNER}"\n',
        )
    )
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html>synthetic</html>")
    base = "postgresql+psycopg://u:p@127.0.0.1:5432/roleradar_test"
    # query-string host override to a remote server: rejected even though the
    # URL authority is loopback
    for dsn in (
        base + "?host=10.0.0.9",
        base + "?hostaddr=10.0.0.9",
        base + "?host=127.0.0.1&host=10.0.0.9",
        base + "?host=10.0.0.9,127.0.0.1",
        "postgresql+psycopg://u:p@10.0.0.9:5432/db",
        "postgresql+psycopg://u:p@127.0.0.1:5432/db?host=/var/run/socket",  # non-TCP destination
        "mysql://u:p@127.0.0.1/db",
    ):
        bad = dataclasses.replace(cfg, database=DatabaseSettings(url=dsn))
        assert _private_serve_preflight(bad, "127.0.0.1", dist) is not None, dsn
    # loopback destinations and unrelated params stay accepted
    for dsn in (
        base,
        base + "?connect_timeout=5",
        base + "?hostaddr=127.0.0.1",
        "postgresql+psycopg://u:p@localhost:5432/db?host=127.0.0.1",
    ):
        ok = dataclasses.replace(cfg, database=DatabaseSettings(url=dsn))
        assert _private_serve_preflight(ok, "127.0.0.1", dist) is None, dsn
