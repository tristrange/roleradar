"""M09A.1 private-mode request boundary (ADR 0009, brief docs/milestones/09a.1).

A pure ASGI middleware that runs before every route and static mount in
`tailscale-serve` mode and enforces, fail-closed:

- the raw loopback socket peer (`scope["client"]`),
- exactly one `Host` equal to the configured private authority,
- exactly one `Tailscale-User-Login` equal to the configured owner login
  (missing, duplicate, foreign, or underscore-variant values are rejected),
- no `Tailscale-Funnel-Request` marker (hyphen or underscore variant),
- for review writes (`PUT`/`POST` under `/review/`) and provider-triggering
  live POSTs (`/live/lookup`, `/live/search`): exactly one `Origin` equal to
  the configured origin, `Sec-Fetch-Site: same-origin` when present, a single
  `application/json` content type, no unsupported content/transfer encoding,
  an unambiguous in-bound `Content-Length`, and a 16 KiB cap enforced WHILE
  streaming (absent `Content-Length` included) — all before JSON parsing.

Forwarded host/scheme/IP/port headers carry no authority here: the server runs
with `proxy_headers=False` and this middleware never reads them, so header
injection cannot select an origin, recover a missing identity, or redirect.
After the checks pass, the scope scheme is forced to `https` so links and
redirects (e.g. StaticFiles trailing-slash redirects) stay on the configured
origin and can never downgrade to HTTP or another host.

Responses get `Referrer-Policy: no-referrer`, framing is blocked
(`X-Frame-Options: DENY` + CSP `frame-ancestors 'none'`), and every response
except successful, explicitly recognized content-hashed public assets is
`Cache-Control: no-store` (M09A.2 regression fix: the exemption is limited to
GET/HEAD requests that answer 200 with a build-generated
`<name>-<content-hash>.<ext>` basename under `/assets/`; error responses and
any other asset stay no-store). Logs record only method, a sanitized route
category, and status — never request target, query, response, identity, or
review tokens.
"""

from __future__ import annotations

import json
import logging
import re

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from roleradar.deployment import PrivateDeployment

MAX_PRIVATE_BODY_BYTES = 16 * 1024

_LOOPBACK_PEERS = frozenset({"127.0.0.1", "::1"})
_REVIEW_WRITE_PREFIX = "/review/"
_LIVE_POST_PATHS = frozenset({"/live/lookup", "/live/search"})
# Hashed build assets are the only private-mode responses allowed to cache —
# and only when the response is successful (200) and the basename is a
# build-generated content-hashed name (`<name>-<hex hash>.<ext>`, as emitted
# by the Vite build). Error responses and non-hashed files stay no-store.
_ASSET_PREFIX = "/assets/"
_ASSET_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+-[0-9a-f]{8,64}\.[A-Za-z0-9]+$")

_API_PREFIXES = (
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
)

_SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"referrer-policy", b"no-referrer"),
    (b"x-frame-options", b"DENY"),
    (b"content-security-policy", b"frame-ancestors 'none'"),
)
_NO_STORE_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"cache-control", b"no-store, max-age=0"),
    (b"pragma", b"no-cache"),
)

_logger = logging.getLogger("roleradar.private")

_Reject = tuple[int, str, str]


def _route_category(path: str) -> str:
    if path.startswith(_API_PREFIXES):
        return "api"
    if path.startswith(_ASSET_PREFIX):
        return "asset"
    if path == "/" or path.endswith(".html"):
        return "html"
    return "other"


def _is_json_content_type(value: str) -> bool:
    return value.split(";", 1)[0].strip().lower() == "application/json"


def _is_protected_write(path: str, method: str) -> bool:
    if method not in ("PUT", "POST"):
        return False
    return path.startswith(_REVIEW_WRITE_PREFIX) or path in _LIVE_POST_PATHS


def _is_cacheable_asset(path: str, method: str, status: int) -> bool:
    """M09A.2 regression fix: the private cache exemption covers only
    successful (200) GET/HEAD responses whose path is a recognized
    content-hashed build asset under /assets/. Errors and every other
    response remain no-store."""
    if method not in ("GET", "HEAD") or status != 200:
        return False
    if not path.startswith(_ASSET_PREFIX):
        return False
    basename = path.rsplit("/", 1)[-1]
    return _ASSET_NAME_RE.match(basename) is not None


class PrivateBoundaryMiddleware:
    """Fail-closed private-mode boundary; see the module docstring."""

    def __init__(self, app: ASGIApp, deployment: PrivateDeployment) -> None:
        self.app = app
        self.deployment = deployment

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        method = scope.get("method", "")
        path = scope.get("path", "")
        rejection = self._check_peer_host_identity(scope, headers)
        if rejection is not None:
            await self._reject(send, rejection, method)
            return
        # The proxy speaks HTTP to the app; the public scheme is HTTPS. Force
        # it so every generated link/redirect stays on the configured origin
        # (and can never downgrade to http:// or another host).
        scope["scheme"] = "https"
        if _is_protected_write(path, method):
            rejection = self._check_write_headers(headers)
            if rejection is not None:
                await self._reject(send, rejection, method)
                return
            capped = await self._cap_streamed_body(receive)
            if isinstance(capped, tuple):
                await self._reject(send, capped, method)
                return
            receive = capped
        await self._dispatch(scope, receive, send, method, path)

    # -- checks ------------------------------------------------------------

    def _check_peer_host_identity(self, scope: Scope, headers: Headers) -> _Reject | None:
        client = scope.get("client")
        peer = client[0] if isinstance(client, (tuple, list)) and client else None
        if peer not in _LOOPBACK_PEERS:
            return (403, "non_loopback_peer", "private mode accepts loopback socket peers only")
        hosts = headers.getlist("host")
        if len(hosts) != 1 or hosts[0].strip().lower() != self.deployment.authority:
            return (403, "bad_host", "the Host must be the one configured private authority")
        logins = headers.getlist("tailscale-user-login")
        if len(logins) != 1 or logins[0] != self.deployment.owner_login:
            return (
                403,
                "bad_identity",
                "a single proxy-asserted owner login is required",
            )
        if headers.getlist("tailscale_user_login"):
            # Serve strips underscore variants before proxying; one arriving
            # here is not the wire representation.
            return (403, "bad_identity", "unexpected identity header variant")
        if headers.getlist("tailscale-funnel-request") or headers.getlist(
            "tailscale_funnel_request"
        ):
            return (403, "funnel_rejected", "funnel traffic is not served")
        return None

    def _check_write_headers(self, headers: Headers) -> _Reject | None:
        origins = headers.getlist("origin")
        if len(origins) != 1 or origins[0] != self.deployment.origin:
            return (
                403,
                "cross_origin",
                "private actions require the exact configured origin",
            )
        fetch_sites = headers.getlist("sec-fetch-site")
        if any(v.strip().lower() != "same-origin" for v in fetch_sites):
            return (403, "fetch_metadata", "conflicting fetch metadata is refused")
        content_types = headers.getlist("content-type")
        if len(content_types) != 1 or not _is_json_content_type(content_types[0]):
            return (415, "unsupported_media_type", "private actions require application/json")
        encodings = headers.getlist("content-encoding")
        if any(v.strip().lower() != "identity" for v in encodings):
            return (415, "unsupported_media_type", "unsupported content encoding")
        transfers = headers.getlist("transfer-encoding")
        if any(v.strip().lower() != "chunked" for v in transfers):
            return (400, "invalid_request", "unsupported transfer encoding")
        lengths = headers.getlist("content-length")
        if len(lengths) > 1:
            return (400, "invalid_request", "ambiguous Content-Length header")
        if lengths and transfers:
            return (400, "invalid_request", "ambiguous Content-Length with Transfer-Encoding")
        if lengths:
            raw = lengths[0].strip()
            if not raw.isdigit():
                return (400, "invalid_request", "malformed Content-Length header")
            if int(raw) > MAX_PRIVATE_BODY_BYTES:
                return (413, "body_too_large", "the request body exceeds the size bound")
        return None

    async def _cap_streamed_body(self, receive: Receive) -> Receive | _Reject:
        """Buffer the request body, stopping at the cap even when no
        Content-Length is present. Returns a replaying receive callable, or a
        rejection when the streamed body crosses the cap."""
        messages: list[Message] = []
        total = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                messages.append(message)
                break
            total += len(message.get("body", b""))
            if total > MAX_PRIVATE_BODY_BYTES:
                return (413, "body_too_large", "the request body exceeds the size bound")
            messages.append(message)
            if not message.get("more_body", False):
                break

        async def replay() -> Message:
            if messages:
                return messages.pop(0)
            return {"type": "http.disconnect"}

        return replay

    # -- dispatch / responses ----------------------------------------------

    async def _dispatch(
        self, scope: Scope, receive: Receive, send: Send, method: str, path: str
    ) -> None:
        status_box = {"status": 500, "started": False}

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status_box["status"] = message["status"]
                status_box["started"] = True
                headers = MutableHeaders(scope=message)
                for name, value in _SECURITY_HEADERS:
                    headers[name.decode()] = value.decode()
                if not _is_cacheable_asset(path, method, message["status"]):
                    for name, value in _NO_STORE_HEADERS:
                        headers[name.decode()] = value.decode()
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            # Starlette's ServerErrorMiddleware wraps user middleware, so an
            # unhandled error (e.g. a database failure in /jobs) would unwind
            # past this middleware and produce a bare 500 without the private
            # header policy (plus a debug traceback in the server log). Answer
            # with a sanitized 500 carrying the full policy instead; the
            # traceback stays out of private-operation logs.
            if status_box["started"]:
                raise  # response already underway; nothing safe to add
            await self._reject(
                send, (500, "internal_error", "the request could not be completed"), method
            )
            return
        _logger.info(
            "request method=%s category=%s status=%d",
            method,
            _route_category(path),
            status_box["status"],
        )

    async def _reject(self, send: Send, rejection: _Reject, method: str) -> None:
        status, code, message = rejection
        body = json.dumps({"detail": {"error": code, "message": message}}).encode()
        headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
            *_NO_STORE_HEADERS,
            *_SECURITY_HEADERS,
        ]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})
        _logger.info("rejected method=%s category=rejected status=%d", method, status)


__all__ = [
    "MAX_PRIVATE_BODY_BYTES",
    "PrivateBoundaryMiddleware",
    "PrivateDeployment",
]
