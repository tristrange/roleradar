"""M07B task 02 — private routing and data protection for /applications and /career-profile.

Covers (all synthetic, inert handlers, no database, no network):

1. Strict API path classification (`is_api_path`): exact roots plus
   path-segment descendants for /applications and /career-profile; near-prefix
   lookalikes (/applicationsx, /career-profile-evil, /career-profile/extra)
   are NOT API paths — no permissive prefix matching.
2. Write-protection classification (`is_protected_write`): root POST/PUT on
   /applications and /career-profile plus all /applications/{id}/...
   descendants get the same strict guard as existing review writes and live
   POSTs; reads, unsupported verbs, and lookalikes do not.
3. ASGI boundary behavior with inert synthetic handlers: allowed same-origin,
   missing/duplicate/foreign Origin, host mismatch, near-prefix lookalikes,
   unsupported verbs, normalized path cases, oversized inputs, no-store on
   every response including errors, and rejected routes never reaching the
   inner (SPA) app.
4. Route-level guard (`guard_application_mutation`) in both local and private
   modes — the helper task 13 wires into app.py.
5. Existing review/live behavior is unchanged by the classification refactor.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from roleradar.api.application_guard import (
    MAX_APPLICATION_BODY_BYTES,
    guard_application_mutation,
)
from roleradar.api.private import (
    MAX_PRIVATE_BODY_BYTES,
    PrivateBoundaryMiddleware,
    is_api_path,
    is_protected_write,
)
from roleradar.deployment import PrivateDeployment

# Placeholder-only synthetic values (never real hostnames/logins).
AUTHORITY = "mac-magic.example.ts.net"
ORIGIN = f"https://{AUTHORITY}"
OWNER = "owner@example.com"
DEPLOYMENT = PrivateDeployment(origin=ORIGIN, authority=AUTHORITY, owner_login=OWNER)


def H(**extra: str) -> dict[str, str]:
    return {"Tailscale-User-Login": OWNER, **extra}


# ---------------------------------------------------------------------------
# 1. Strict API path classification — no permissive prefix matching
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        # Exact roots — existing
        "/jobs",
        "/review",
        "/live",
        "/health",
        "/ready",
        "/sources",
        "/catalog",
        "/ingestion-runs",
        "/docs",
        "/openapi.json",
        "/redoc",
        # Exact roots — M07B new
        "/applications",
        "/career-profile",
        # Valid descendants — existing
        "/jobs/123",
        "/jobs/456?availability=inspect",  # query string is not part of path
        "/review/undo",
        "/review/vacancies/789",
        "/review/decisions/42",
        "/live/boards",
        "/live/lookup",
        "/live/search",
        "/live/search-sources",
        "/sources/freehire",
        "/catalog/summary",
        "/docs/oauth2-redirect",
        # Valid descendants — M07B new
        "/applications/01HX7Y4Z3QW8E5R6T9P2M3N4B5",
        "/applications/01HX7Y4Z3QW8E5R6T9P2M3N4B5/status",
        "/applications/01HX7Y4Z3QW8E5R6T9P2M3N4B5/delete",
        "/applications/42",
        "/applications/42/status",
        "/applications/42/delete",
    ],
)
def test_is_api_path_accepts_exact_roots_and_valid_descendants(path: str) -> None:
    # Query strings are stripped before classification (scope["path"] never
    # carries them), so test the pure path portion.
    pure = path.split("?", 1)[0]
    assert is_api_path(pure), pure


@pytest.mark.parametrize(
    "path",
    [
        # Near-prefix lookalikes — must NOT be classified as API
        "/applicationsx",
        "/applications-evil",
        "/applications_extra",
        "/applications.json",
        "/application",  # missing the s
        "/career-profilex",
        "/career-profile-evil",
        "/career-profile_extra",
        "/career-profile.json",
        "/career-profiles",
        "/career-profile/extra",  # no valid descendants under career-profile
        "/career-profile/123",
        "/jobsx",
        "/jobs-anything",
        "/jobs.json",
        "/job",  # missing the s
        "/reviewx",
        "/reviewed",
        "/livex",
        "/lively",
        "/healthx",
        "/healthz",
        "/readyx",
        "/sourcesx",
        "/catalogue",  # different word that prefix-matches /catalog
        "/catalogx",
        "/ingestion-runsx",
        "/docsx",
        "/openapi.jsonx",
        "/redocx",
        # Case sensitivity — paths are case-sensitive
        "/Applications",
        "/APPLICATIONS",
        "/Career-Profile",
        "/CAREER-PROFILE",
        "/Jobs",
        "/Review",
        # Root and SPA paths
        "/",
        "/index.html",
        "/assets/app-1a2b3c4d.js",
        "/manifest.webmanifest",
        "/favicon.ico",
        "/some/spa/route",
        "",
    ],
)
def test_is_api_path_rejects_lookalikes_and_non_api(path: str) -> None:
    assert not is_api_path(path), path


# ---------------------------------------------------------------------------
# 2. Write-protection classification — same strict guard on all mutations
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path,method",
    [
        # M07B: /applications root mutations
        ("/applications", "POST"),  # create or resume
        ("/applications", "PUT"),
        # M07B: /applications descendants
        ("/applications/abc-123", "PUT"),  # editable fields
        ("/applications/abc-123", "POST"),
        ("/applications/abc-123/status", "POST"),  # status transition
        ("/applications/abc-123/status", "PUT"),
        ("/applications/abc-123/delete", "POST"),  # explicit delete
        ("/applications/abc-123/delete", "PUT"),
        # M07B: /career-profile root mutation
        ("/career-profile", "PUT"),  # revisioned write / confirmed clear
        ("/career-profile", "POST"),
        # Existing review writes — unchanged
        ("/review/vacancies/1", "PUT"),
        ("/review/decisions/2", "PUT"),
        ("/review/undo", "POST"),
        ("/review/undo", "PUT"),
        # Existing live POSTs — unchanged
        ("/live/lookup", "POST"),
        ("/live/lookup", "PUT"),
        ("/live/search", "POST"),
        ("/live/search", "PUT"),
    ],
)
def test_is_protected_write_covers_all_mutations(path: str, method: str) -> None:
    assert is_protected_write(path, method), f"{method} {path}"


@pytest.mark.parametrize(
    "path,method",
    [
        # Reads are never write-protected
        ("/applications", "GET"),
        ("/applications/abc-123", "GET"),
        ("/career-profile", "GET"),
        ("/review", "GET"),
        ("/review/vacancies/1", "GET"),
        ("/live/boards", "GET"),
        ("/live/lookup", "GET"),
        ("/jobs", "GET"),
        ("/jobs/1", "GET"),
        ("/health", "GET"),
        # Unsupported verbs are not PUT/POST — not write-protected by this
        # gate (the router answers 405; no Origin/body pre-check needed)
        ("/applications", "DELETE"),
        ("/applications/abc-123", "DELETE"),
        ("/applications/abc-123", "PATCH"),
        ("/career-profile", "DELETE"),
        ("/career-profile", "PATCH"),
        ("/review/undo", "DELETE"),
        ("/live/lookup", "DELETE"),
        ("/applications", "HEAD"),
        ("/applications", "OPTIONS"),
        # Near-prefix lookalikes are NOT protected writes
        ("/applicationsx", "POST"),
        ("/applicationsx", "PUT"),
        ("/applications-evil", "POST"),
        ("/career-profilex", "PUT"),
        ("/career-profile-evil", "POST"),
        ("/career-profile/extra", "PUT"),  # no valid descendants
        ("/career-profile/extra", "POST"),
        ("/jobsx", "POST"),
        ("/reviewx", "POST"),
        # Non-write paths
        ("/live/boards", "POST"),  # GET-only route; POST is not a known write
        ("/health", "POST"),
        ("/", "POST"),
        ("/index.html", "PUT"),
    ],
)
def test_is_protected_write_excludes_reads_verbs_and_lookalikes(path: str, method: str) -> None:
    assert not is_protected_write(path, method), f"{method} {path}"


# ---------------------------------------------------------------------------
# 3. ASGI boundary tests with inert synthetic handlers
# ---------------------------------------------------------------------------


class EchoApp:
    """Minimal inner ASGI app: reads the full request body and echoes it.
    Tracks whether it was reached at all (rejected routes must not reach it).
    """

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


class BoomApp:
    """Inner app that raises — tests the sanitized 500 boundary."""

    async def __call__(self, scope, receive, send) -> None:
        raise RuntimeError("ZZSECRET-TRACEBACK-DETAIL")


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


def _write_scope(path: str, method: str = "POST", **kw: Any) -> dict:
    headers = kw.pop(
        "headers",
        [
            ("host", AUTHORITY),
            ("tailscale-user-login", OWNER),
            ("origin", ORIGIN),
            ("content-type", "application/json"),
        ],
    )
    return _scope(method=method, path=path, headers=headers, **kw)


# --- 3a. Allowed same-origin writes to the new roots pass through ----------


@pytest.mark.parametrize(
    "path,method",
    [
        ("/applications", "POST"),
        ("/applications", "PUT"),
        ("/applications/abc-123", "PUT"),
        ("/applications/abc-123/status", "POST"),
        ("/applications/abc-123/delete", "POST"),
        ("/career-profile", "PUT"),
    ],
)
def test_boundary_allows_same_origin_writes_to_new_roots(
    mw: PrivateBoundaryMiddleware, echo: EchoApp, path: str, method: str
) -> None:
    body = [{"type": "http.request", "body": b'{"key":"value"}', "more_body": False}]
    resp = _run(mw, _write_scope(path, method), list(body))
    assert resp["status"] == 200, (method, path, resp["body"])
    assert echo.bodies[-1] == b'{"key":"value"}'
    assert resp["headers"][b"cache-control"] == b"no-store, max-age=0"
    assert resp["headers"][b"referrer-policy"] == b"no-referrer"
    assert resp["headers"][b"x-frame-options"] == b"DENY"


# --- 3b. Missing, duplicate, and foreign Origin on the new roots -----------


@pytest.mark.parametrize("path,method", [("/applications", "POST"), ("/career-profile", "PUT")])
def test_boundary_rejects_missing_origin_on_new_roots(
    mw: PrivateBoundaryMiddleware, echo: EchoApp, path: str, method: str
) -> None:
    headers = [
        ("host", AUTHORITY),
        ("tailscale-user-login", OWNER),
        ("content-type", "application/json"),
    ]
    resp = _run(mw, _write_scope(path, method, headers=headers), [])
    assert resp["status"] == 403
    assert json.loads(resp["body"])["detail"]["error"] == "cross_origin"
    assert resp["headers"][b"cache-control"] == b"no-store, max-age=0"
    assert echo.scopes == []  # inner app never ran


@pytest.mark.parametrize("path,method", [("/applications", "POST"), ("/career-profile", "PUT")])
def test_boundary_rejects_duplicate_origin_on_new_roots(
    mw: PrivateBoundaryMiddleware, echo: EchoApp, path: str, method: str
) -> None:
    headers = [
        ("host", AUTHORITY),
        ("tailscale-user-login", OWNER),
        ("origin", ORIGIN),
        ("origin", ORIGIN),
        ("content-type", "application/json"),
    ]
    resp = _run(mw, _write_scope(path, method, headers=headers), [])
    assert resp["status"] == 403
    assert json.loads(resp["body"])["detail"]["error"] == "cross_origin"
    assert echo.scopes == []


@pytest.mark.parametrize("path,method", [("/applications", "POST"), ("/career-profile", "PUT")])
@pytest.mark.parametrize(
    "foreign_origin",
    [
        "https://evil.example.com",
        "http://mac-magic.example.ts.net",  # wrong scheme
        f"https://{AUTHORITY}:8443",  # wrong port
        "https://other.tailnet.ts.net",  # another tailnet
        "https://localhost:8000",
        "null",
        "::::",
        "https://mac-magic.example.ts.net.evil.com",  # suffix lookalike
    ],
)
def test_boundary_rejects_foreign_origin_on_new_roots(
    mw: PrivateBoundaryMiddleware,
    echo: EchoApp,
    path: str,
    method: str,
    foreign_origin: str,
) -> None:
    headers = [
        ("host", AUTHORITY),
        ("tailscale-user-login", OWNER),
        ("origin", foreign_origin),
        ("content-type", "application/json"),
    ]
    resp = _run(mw, _write_scope(path, method, headers=headers), [])
    assert resp["status"] == 403, foreign_origin
    assert json.loads(resp["body"])["detail"]["error"] == "cross_origin"
    assert resp["headers"][b"cache-control"] == b"no-store, max-age=0"
    assert echo.scopes == []


# --- 3c. Host mismatch and identity failures on the new roots ---------------


@pytest.mark.parametrize("path", ["/applications", "/career-profile", "/applications/abc/status"])
def test_boundary_rejects_host_mismatch_on_new_roots(
    mw: PrivateBoundaryMiddleware, echo: EchoApp, path: str
) -> None:
    for host in ("evil.example.com", f"{AUTHORITY}:443", f"{AUTHORITY}.evil.com", ""):
        headers = [("host", host), ("tailscale-user-login", OWNER)]
        resp = _run(mw, _scope(path=path, headers=headers), [])
        assert resp["status"] == 403, host
        assert json.loads(resp["body"])["detail"]["error"] == "bad_host"
        assert echo.scopes == []


@pytest.mark.parametrize("path", ["/applications", "/career-profile"])
def test_boundary_rejects_missing_duplicate_foreign_identity_on_new_roots(
    mw: PrivateBoundaryMiddleware, echo: EchoApp, path: str
) -> None:
    # Missing identity
    resp = _run(mw, _scope(path=path, headers=[("host", AUTHORITY)]), [])
    assert resp["status"] == 403
    assert json.loads(resp["body"])["detail"]["error"] == "bad_identity"
    # Duplicate identity
    resp = _run(
        mw,
        _scope(
            path=path,
            headers=[
                ("host", AUTHORITY),
                ("tailscale-user-login", OWNER),
                ("tailscale-user-login", OWNER),
            ],
        ),
        [],
    )
    assert resp["status"] == 403
    # Foreign identity
    resp = _run(
        mw,
        _scope(
            path=path,
            headers=[("host", AUTHORITY), ("tailscale-user-login", "mallory@example.com")],
        ),
        [],
    )
    assert resp["status"] == 403
    # Underscore variant
    resp = _run(
        mw,
        _scope(path=path, headers=[("host", AUTHORITY), ("tailscale_user_login", OWNER)]),
        [],
    )
    assert resp["status"] == 403
    # Funnel marker
    resp = _run(
        mw,
        _scope(
            path=path,
            headers=[
                ("host", AUTHORITY),
                ("tailscale-user-login", OWNER),
                ("tailscale-funnel-request", "1"),
            ],
        ),
        [],
    )
    assert resp["status"] == 403
    assert json.loads(resp["body"])["detail"]["error"] == "funnel_rejected"
    assert echo.scopes == []


@pytest.mark.parametrize("path", ["/applications", "/career-profile"])
def test_boundary_rejects_non_loopback_peer_on_new_roots(
    mw: PrivateBoundaryMiddleware, echo: EchoApp, path: str
) -> None:
    resp = _run(
        mw,
        _scope(path=path, client=("203.0.113.9", 50000)),
        [],
    )
    assert resp["status"] == 403
    assert json.loads(resp["body"])["detail"]["error"] == "non_loopback_peer"
    assert echo.scopes == []


# --- 3d. Near-prefix lookalikes are NOT treated as protected writes ---------


@pytest.mark.parametrize(
    "path,method",
    [
        ("/applicationsx", "POST"),
        ("/applications-evil", "POST"),
        ("/career-profilex", "PUT"),
        ("/career-profile-evil", "PUT"),
        ("/career-profile/extra", "PUT"),
    ],
)
def test_boundary_lookalike_paths_skip_write_guard(
    mw: PrivateBoundaryMiddleware, echo: EchoApp, path: str, method: str
) -> None:
    """A lookalike path is not a protected write: no Origin is required and
    the request reaches the inner app (which would 404 or serve the SPA).
    The boundary must not over-block — but it also must not misclassify these
    as API paths for logging/caching."""
    # No Origin header at all — a real protected write would 403 here.
    headers = [
        ("host", AUTHORITY),
        ("tailscale-user-login", OWNER),
        ("content-type", "application/json"),
    ]
    body = [{"type": "http.request", "body": b"{}", "more_body": False}]
    resp = _run(mw, _scope(method=method, path=path, headers=headers), list(body))
    assert resp["status"] == 200  # reached the inner app (no write guard)
    assert len(echo.scopes) == 1


# --- 3e. Unsupported verbs on the new roots ---------------------------------


@pytest.mark.parametrize(
    "path,method",
    [
        ("/applications", "DELETE"),
        ("/applications/abc-123", "DELETE"),
        ("/applications/abc-123", "PATCH"),
        ("/career-profile", "DELETE"),
        ("/career-profile", "PATCH"),
    ],
)
def test_boundary_unsupported_verbs_skip_write_guard(
    mw: PrivateBoundaryMiddleware, echo: EchoApp, path: str, method: str
) -> None:
    """DELETE/PATCH are not PUT/POST: the write guard (Origin + body cap)
    does not apply. The router answers 405; the boundary lets the request
    through to the inner app."""
    headers = [("host", AUTHORITY), ("tailscale-user-login", OWNER)]
    resp = _run(mw, _scope(method=method, path=path, headers=headers), [])
    assert resp["status"] == 200  # reached inner app; no Origin required
    assert len(echo.scopes) == 1


# --- 3f. Normalized path cases -----------------------------------------------


@pytest.mark.parametrize(
    "path,expected_api,expected_write_post",
    [
        # Trailing slash on a descendant root — still a descendant
        ("/applications/", True, True),
        ("/applications/abc-123/", True, True),
        # Double slash — the segment after /applications/ is empty; still
        # starts with "/applications/" so it classifies as a descendant.
        ("/applications//status", True, True),
        # Trailing slash on career-profile — NOT an exact root match and
        # career-profile has no descendants, so NOT an API path.
        ("/career-profile/", False, False),
        # Dot segments (already normalized by the ASGI server upstream, but
        # the classifier must not be fooled by raw strings)
        ("/applications/../etc", True, True),  # starts with /applications/
        ("/x/../applications", False, False),  # does NOT start with the root
    ],
)
def test_boundary_normalized_path_classification(
    path: str, expected_api: bool, expected_write_post: bool
) -> None:
    assert is_api_path(path) == expected_api, path
    assert is_protected_write(path, "POST") == expected_write_post, path


# --- 3g. Oversized inputs on the new roots -----------------------------------


@pytest.mark.parametrize("path,method", [("/applications", "POST"), ("/career-profile", "PUT")])
def test_boundary_rejects_oversized_content_length_on_new_roots(
    mw: PrivateBoundaryMiddleware, echo: EchoApp, path: str, method: str
) -> None:
    headers = [
        ("host", AUTHORITY),
        ("tailscale-user-login", OWNER),
        ("origin", ORIGIN),
        ("content-type", "application/json"),
        ("content-length", str(MAX_PRIVATE_BODY_BYTES + 1)),
    ]
    resp = _run(mw, _write_scope(path, method, headers=headers), [])
    assert resp["status"] == 413
    assert json.loads(resp["body"])["detail"]["error"] == "body_too_large"
    assert resp["headers"][b"cache-control"] == b"no-store, max-age=0"
    assert echo.scopes == []


@pytest.mark.parametrize("path,method", [("/applications", "POST"), ("/career-profile", "PUT")])
def test_boundary_rejects_streamed_overflow_on_new_roots(
    mw: PrivateBoundaryMiddleware, echo: EchoApp, path: str, method: str
) -> None:
    """No Content-Length: the cap is enforced WHILE streaming."""
    headers = [
        ("host", AUTHORITY),
        ("tailscale-user-login", OWNER),
        ("origin", ORIGIN),
        ("content-type", "application/json"),
    ]
    chunks = [
        {"type": "http.request", "body": b"x" * 8192, "more_body": True},
        {"type": "http.request", "body": b"x" * 8192, "more_body": True},
        {"type": "http.request", "body": b"x" * 100, "more_body": False},
    ]
    resp = _run(mw, _write_scope(path, method, headers=headers), list(chunks))
    assert resp["status"] == 413
    assert json.loads(resp["body"])["detail"]["error"] == "body_too_large"
    assert echo.scopes == []


@pytest.mark.parametrize("path,method", [("/applications", "POST"), ("/career-profile", "PUT")])
def test_boundary_rejects_non_json_content_type_on_new_roots(
    mw: PrivateBoundaryMiddleware, echo: EchoApp, path: str, method: str
) -> None:
    base = [
        ("host", AUTHORITY),
        ("tailscale-user-login", OWNER),
        ("origin", ORIGIN),
    ]
    for ct in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data"):
        resp = _run(
            mw,
            _write_scope(path, method, headers=[*base, ("content-type", ct)]),
            [{"type": "http.request", "body": b"a=1", "more_body": False}],
        )
        assert resp["status"] == 415, ct
        assert echo.scopes == []
    # Missing content type entirely
    resp = _run(mw, _write_scope(path, method, headers=base), [])
    assert resp["status"] == 415
    # Duplicate content-type
    resp = _run(
        mw,
        _write_scope(
            path,
            method,
            headers=[
                *base,
                ("content-type", "application/json"),
                ("content-type", "application/json"),
            ],
        ),
        [],
    )
    assert resp["status"] == 415


# --- 3h. Fetch metadata on the new roots --------------------------------------


@pytest.mark.parametrize("path,method", [("/applications", "POST"), ("/career-profile", "PUT")])
def test_boundary_fetch_metadata_on_new_roots(
    mw: PrivateBoundaryMiddleware, echo: EchoApp, path: str, method: str
) -> None:
    base = [
        ("host", AUTHORITY),
        ("tailscale-user-login", OWNER),
        ("origin", ORIGIN),
        ("content-type", "application/json"),
    ]
    body = [{"type": "http.request", "body": b"{}", "more_body": False}]
    # same-origin passes
    resp = _run(
        mw,
        _write_scope(path, method, headers=[*base, ("sec-fetch-site", "same-origin")]),
        list(body),
    )
    assert resp["status"] == 200
    # conflicting values are refused
    for site in ("cross-site", "same-site", "none"):
        resp = _run(
            mw, _write_scope(path, method, headers=[*base, ("sec-fetch-site", site)]), list(body)
        )
        assert resp["status"] == 403, site
        assert json.loads(resp["body"])["detail"]["error"] == "fetch_metadata"


# --- 3i. Reads on the new roots need no Origin --------------------------------


@pytest.mark.parametrize("path", ["/applications", "/applications/abc-123", "/career-profile"])
def test_boundary_reads_on_new_roots_need_no_origin(
    mw: PrivateBoundaryMiddleware, echo: EchoApp, path: str
) -> None:
    headers = [("host", AUTHORITY), ("tailscale-user-login", OWNER)]
    resp = _run(mw, _scope(method="GET", path=path, headers=headers), [])
    assert resp["status"] == 200, path
    assert resp["headers"][b"cache-control"] == b"no-store, max-age=0"


# --- 3j. Rejected routes cannot reach the SPA / inner app --------------------


def test_boundary_rejected_write_never_reaches_inner_app(
    mw: PrivateBoundaryMiddleware, echo: EchoApp
) -> None:
    """When the boundary rejects (bad origin, bad host, etc.), the inner app
    — which would serve the SPA or a handler — must never run."""
    # Bad origin on POST /applications
    headers = [
        ("host", AUTHORITY),
        ("tailscale-user-login", OWNER),
        ("origin", "https://evil.example.com"),
        ("content-type", "application/json"),
    ]
    resp = _run(mw, _write_scope("/applications", "POST", headers=headers), [])
    assert resp["status"] == 403
    assert echo.scopes == []
    # Bad host on GET /career-profile
    resp = _run(
        mw,
        _scope(
            path="/career-profile",
            headers=[("host", "evil.example.com"), ("tailscale-user-login", OWNER)],
        ),
        [],
    )
    assert resp["status"] == 403
    assert echo.scopes == []


# --- 3k. Unsafe error echoes: sanitized 500, no traceback leakage ------------


def test_boundary_unhandled_exception_on_new_roots_is_sanitized() -> None:
    mw = PrivateBoundaryMiddleware(BoomApp(), DEPLOYMENT)
    for path, _method in (("/applications", "GET"), ("/career-profile", "GET")):
        resp = _run(mw, _scope(path=path), [])
        assert resp["status"] == 500
        assert json.loads(resp["body"])["detail"]["error"] == "internal_error"
        assert b"ZZSECRET-TRACEBACK-DETAIL" not in resp["body"]
        assert resp["headers"][b"cache-control"] == b"no-store, max-age=0"
        assert resp["headers"][b"referrer-policy"] == b"no-referrer"
        assert resp["headers"][b"x-frame-options"] == b"DENY"


# --- 3l. All responses including errors are no-store --------------------------


@pytest.mark.parametrize(
    "path,method,headers,expected_status",
    [
        # Successful read
        ("/applications", "GET", None, 200),
        ("/career-profile", "GET", None, 200),
        # Rejected: bad host
        (
            "/applications",
            "GET",
            [("host", "evil.example.com"), ("tailscale-user-login", OWNER)],
            403,
        ),
        # Rejected: bad identity
        ("/career-profile", "GET", [("host", AUTHORITY)], 403),
        # Rejected: cross-origin write
        (
            "/applications",
            "POST",
            [
                ("host", AUTHORITY),
                ("tailscale-user-login", OWNER),
                ("origin", "https://evil.example.com"),
                ("content-type", "application/json"),
            ],
            403,
        ),
        # Rejected: oversized
        (
            "/career-profile",
            "PUT",
            [
                ("host", AUTHORITY),
                ("tailscale-user-login", OWNER),
                ("origin", ORIGIN),
                ("content-type", "application/json"),
                ("content-length", str(MAX_PRIVATE_BODY_BYTES + 1)),
            ],
            413,
        ),
    ],
)
def test_boundary_all_responses_no_store(
    mw: PrivateBoundaryMiddleware,
    path: str,
    method: str,
    headers: list[tuple[str, str]] | None,
    expected_status: int,
) -> None:
    resp = _run(mw, _scope(method=method, path=path, headers=headers), [])
    assert resp["status"] == expected_status
    assert resp["headers"][b"cache-control"] == b"no-store, max-age=0"
    assert resp["headers"][b"pragma"] == b"no-cache"
    assert resp["headers"][b"referrer-policy"] == b"no-referrer"
    assert resp["headers"][b"x-frame-options"] == b"DENY"
    assert resp["headers"][b"content-security-policy"] == b"frame-ancestors 'none'"


# --- 3m. Existing review/live behavior is unchanged ---------------------------


def test_boundary_existing_review_writes_still_protected(
    mw: PrivateBoundaryMiddleware, echo: EchoApp
) -> None:
    # Review write without Origin still 403s
    headers = [
        ("host", AUTHORITY),
        ("tailscale-user-login", OWNER),
        ("content-type", "application/json"),
    ]
    resp = _run(mw, _write_scope("/review/undo", "POST", headers=headers), [])
    assert resp["status"] == 403
    assert json.loads(resp["body"])["detail"]["error"] == "cross_origin"
    # Review write with exact Origin still passes
    body = [{"type": "http.request", "body": b'{"receipt":"x"}', "more_body": False}]
    resp = _run(mw, _write_scope("/review/undo", "POST"), list(body))
    assert resp["status"] == 200
    # Review read still needs no Origin
    resp = _run(
        mw,
        _scope(path="/review", headers=[("host", AUTHORITY), ("tailscale-user-login", OWNER)]),
        [],
    )
    assert resp["status"] == 200


def test_boundary_existing_live_posts_still_protected(
    mw: PrivateBoundaryMiddleware, echo: EchoApp
) -> None:
    headers = [
        ("host", AUTHORITY),
        ("tailscale-user-login", OWNER),
        ("content-type", "application/json"),
    ]
    for path in ("/live/lookup", "/live/search"):
        resp = _run(mw, _write_scope(path, "POST", headers=headers), [])
        assert resp["status"] == 403, path
        body = [{"type": "http.request", "body": b"{}", "more_body": False}]
        resp = _run(mw, _write_scope(path, "POST"), list(body))
        assert resp["status"] == 200, path


def test_boundary_existing_api_classification_unchanged() -> None:
    """The strict classifier must agree with the old prefix behavior on all
    previously-known API paths (no regression), while rejecting lookalikes
    the old code would have misclassified."""
    # All exact roots and descendants that the old tuple-prefix matched
    for path in (
        "/jobs",
        "/jobs/1",
        "/review",
        "/review/undo",
        "/live",
        "/live/boards",
        "/health",
        "/ready",
        "/sources",
        "/sources/x",
        "/catalog",
        "/catalog/summary",
        "/ingestion-runs",
        "/docs",
        "/docs/oauth2-redirect",
        "/openapi.json",
        "/redoc",
    ):
        assert is_api_path(path), path


# --- 3n. Logging is sanitized on the new roots --------------------------------


def test_boundary_logs_sanitized_on_new_roots(mw: PrivateBoundaryMiddleware) -> None:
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
    logger.disabled = False
    logger.addHandler(handler)
    try:
        _run(
            mw,
            _scope(
                path="/applications/secret-id-123?token=abc",
                headers=[("host", AUTHORITY), ("tailscale-user-login", OWNER)],
            ),
            [],
        )
        _run(
            mw,
            _scope(
                path="/career-profile",
                headers=[("host", "evil.example.com"), ("tailscale-user-login", OWNER)],
            ),
            [],
        )
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        logger.disabled = old_disabled
    blob = "\n".join(records)
    assert "secret-id-123" not in blob
    assert "token=abc" not in blob
    assert AUTHORITY not in blob
    assert OWNER not in blob
    assert "/applications" not in blob  # category only, never the target
    assert "category=api status=200" in blob
    assert "category=rejected status=403" in blob


# ---------------------------------------------------------------------------
# 4. Route-level guard (guard_application_mutation) — the task-13 helper
# ---------------------------------------------------------------------------


def _make_request(
    method: str,
    path: str,
    headers: list[tuple[str, str]],
    body: bytes = b"{}",
) -> Request:
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8000),
    }
    sent = False

    async def receive() -> dict:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    return Request(scope, receive)


def _run_guard(request: Request, deployment: PrivateDeployment | None) -> bytes | HTTPException:
    async def _call() -> bytes:
        return await guard_application_mutation(request, deployment)

    try:
        return asyncio.run(_call())
    except HTTPException as exc:
        return exc


# --- 4a. Local mode -----------------------------------------------------------


def test_guard_local_accepts_loopback_same_origin() -> None:
    req = _make_request(
        "POST",
        "/applications",
        [
            ("host", "127.0.0.1:8000"),
            ("origin", "http://127.0.0.1:8000"),
            ("content-type", "application/json"),
        ],
        body=b'{"key":"value"}',
    )
    result = _run_guard(req, None)
    assert result == b'{"key":"value"}'


def test_guard_local_accepts_missing_origin() -> None:
    req = _make_request(
        "PUT",
        "/career-profile",
        [("host", "localhost:8000"), ("content-type", "application/json")],
        body=b"{}",
    )
    result = _run_guard(req, None)
    assert result == b"{}"


def test_guard_local_rejects_non_loopback_host() -> None:
    req = _make_request(
        "POST",
        "/applications",
        [("host", "evil.example.com"), ("content-type", "application/json")],
    )
    result = _run_guard(req, None)
    assert isinstance(result, HTTPException)
    assert result.status_code == 403
    assert result.detail["error"] == "non_loopback_host"


def test_guard_local_rejects_foreign_origin() -> None:
    for origin in ("https://evil.example.com", "http://other-host:8000", "null", "::::"):
        req = _make_request(
            "POST",
            "/applications",
            [
                ("host", "127.0.0.1:8000"),
                ("origin", origin),
                ("content-type", "application/json"),
            ],
        )
        result = _run_guard(req, None)
        assert isinstance(result, HTTPException), origin
        assert result.status_code == 403, origin
        assert result.detail["error"] == "cross_origin", origin


def test_guard_local_rejects_oversized_body() -> None:
    big = b'{"x":"' + b"a" * (MAX_APPLICATION_BODY_BYTES) + b'"}'
    req = _make_request(
        "POST",
        "/applications",
        [("host", "127.0.0.1:8000"), ("content-type", "application/json")],
        body=big,
    )
    result = _run_guard(req, None)
    assert isinstance(result, HTTPException)
    assert result.status_code == 413
    assert result.detail["error"] == "body_too_large"


def test_guard_local_rejects_non_json_content_type() -> None:
    req = _make_request(
        "POST",
        "/applications",
        [("host", "127.0.0.1:8000"), ("content-type", "text/plain")],
        body=b"hello",
    )
    result = _run_guard(req, None)
    assert isinstance(result, HTTPException)
    assert result.status_code == 415


def test_guard_local_rejects_invalid_json() -> None:
    req = _make_request(
        "POST",
        "/applications",
        [("host", "127.0.0.1:8000"), ("content-type", "application/json")],
        body=b"{not valid json",
    )
    result = _run_guard(req, None)
    assert isinstance(result, HTTPException)
    assert result.status_code == 422
    assert result.detail["error"] == "invalid_request"
    # The error must not echo the input
    assert "not valid json" not in str(result.detail)


# --- 4b. Private mode ----------------------------------------------------------


def test_guard_private_accepts_exact_host_and_origin() -> None:
    req = _make_request(
        "POST",
        "/applications",
        [
            ("host", AUTHORITY),
            ("origin", ORIGIN),
            ("content-type", "application/json"),
            ("tailscale-user-login", OWNER),
        ],
        body=b'{"key":"value"}',
    )
    result = _run_guard(req, DEPLOYMENT)
    assert result == b'{"key":"value"}'


def test_guard_private_rejects_wrong_host() -> None:
    req = _make_request(
        "POST",
        "/applications",
        [
            ("host", "evil.example.com"),
            ("origin", ORIGIN),
            ("content-type", "application/json"),
        ],
    )
    result = _run_guard(req, DEPLOYMENT)
    assert isinstance(result, HTTPException)
    assert result.status_code == 403
    assert result.detail["error"] == "bad_host"


def test_guard_private_rejects_missing_origin() -> None:
    req = _make_request(
        "PUT",
        "/career-profile",
        [("host", AUTHORITY), ("content-type", "application/json")],
    )
    result = _run_guard(req, DEPLOYMENT)
    assert isinstance(result, HTTPException)
    assert result.status_code == 403
    assert result.detail["error"] == "cross_origin"


def test_guard_private_rejects_foreign_origin() -> None:
    req = _make_request(
        "POST",
        "/applications/abc/status",
        [
            ("host", AUTHORITY),
            ("origin", "https://evil.example.com"),
            ("content-type", "application/json"),
        ],
    )
    result = _run_guard(req, DEPLOYMENT)
    assert isinstance(result, HTTPException)
    assert result.status_code == 403
    assert result.detail["error"] == "cross_origin"


def test_guard_private_rejects_conflicting_fetch_metadata() -> None:
    req = _make_request(
        "POST",
        "/applications",
        [
            ("host", AUTHORITY),
            ("origin", ORIGIN),
            ("content-type", "application/json"),
            ("sec-fetch-site", "cross-site"),
        ],
    )
    result = _run_guard(req, DEPLOYMENT)
    assert isinstance(result, HTTPException)
    assert result.status_code == 403
    assert result.detail["error"] == "fetch_metadata"


def test_guard_private_rejects_non_json_content_type() -> None:
    req = _make_request(
        "PUT",
        "/career-profile",
        [
            ("host", AUTHORITY),
            ("origin", ORIGIN),
            ("content-type", "text/plain"),
        ],
    )
    result = _run_guard(req, DEPLOYMENT)
    assert isinstance(result, HTTPException)
    assert result.status_code == 415


def test_guard_private_rejects_oversized_body() -> None:
    big = b'{"x":"' + b"a" * (MAX_APPLICATION_BODY_BYTES) + b'"}'
    req = _make_request(
        "POST",
        "/applications",
        [
            ("host", AUTHORITY),
            ("origin", ORIGIN),
            ("content-type", "application/json"),
        ],
        body=big,
    )
    result = _run_guard(req, DEPLOYMENT)
    assert isinstance(result, HTTPException)
    assert result.status_code == 413


def test_guard_private_rejects_invalid_json_without_echo() -> None:
    req = _make_request(
        "POST",
        "/applications",
        [
            ("host", AUTHORITY),
            ("origin", ORIGIN),
            ("content-type", "application/json"),
        ],
        body=b'{"secret":"ZZLEAK-ME",',
    )
    result = _run_guard(req, DEPLOYMENT)
    assert isinstance(result, HTTPException)
    assert result.status_code == 422
    assert "ZZLEAK-ME" not in str(result.detail)
