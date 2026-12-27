"""M07B route-level mutation guard for /applications and /career-profile.

Task 02 owns this module; task 13 wires it into `create_app` in
`roleradar/api/app.py` (which task 02 must not edit). It extracts the same
guard logic that `app.py` applies inline to review mutations
(`_review_guard` / `_private_review_guard`) into a reusable, independently
testable helper so the application workspace mutations enforce EXACTLY the
same contract:

- **Local mode** (`deployment is None`): loopback `Host`, an exact same
  loopback `Origin` when one is supplied (absent Origin allowed for CLI
  clients), a bounded JSON body (16 KiB cap on the declared `Content-Length`
  and enforced WHILE streaming the actual body — an absent or understated
  length never causes an unbounded buffer), an exact `application/json`
  media type when a content type is present (never substring matching), no
  duplicate or conflicting `Content-Length`/`Transfer-Encoding`/content-type
  headers, and valid JSON. Typed, sanitized errors only — input values are
  never echoed.
- **Private mode** (`deployment` set): defense-in-depth re-check beside the
  ASGI boundary middleware (`PrivateBoundaryMiddleware`) — exactly one
  `Host` equal to the configured private authority, exactly one `Origin`
  equal to the configured private origin, `Sec-Fetch-Site: same-origin` when
  present, a single `application/json` content type, and the 16 KiB body cap.
  The boundary middleware has already enforced peer/identity and the
  pre-parse cap; this re-check keeps the route correct independent of
  middleware ordering.

Wiring instruction for task 13
------------------------------
At the top of every `/applications` and `/career-profile` mutation handler
(`POST /applications`, `PUT /applications/{id}`,
`POST /applications/{id}/status`, `POST /applications/{id}/delete`,
`PUT /career-profile`), call::

    from roleradar.api.application_guard import guard_application_mutation

    async def my_handler(request: Request, ...) -> ...:
        raw_body = await guard_application_mutation(request, deployment)
        # ... then parse raw_body with the route's pydantic model, using the
        # same sanitized 422 pattern as _parse_review_body in app.py.

`deployment` is the `PrivateDeployment | None` already in scope inside
`create_app`. Do NOT duplicate the guard logic inline; import and call this
helper so local and private behavior stay identical to the review writes.
"""

from __future__ import annotations

import json
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from roleradar.deployment import PrivateDeployment

MAX_APPLICATION_BODY_BYTES = 16 * 1024

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _loopback_hostname(host_header: str) -> str | None:
    """The hostname of a Host header if it is loopback, else None."""
    host = host_header.strip().lower()
    if not host:
        return None
    if host.startswith("["):  # IPv6 literal [::1]:8000
        end = host.find("]")
        if end == -1:
            return None
        name = host[1:end]
    else:
        name = host.split(":", 1)[0]
    return name if name in _LOOPBACK_HOSTS else None


def _err(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"error": code, "message": message})


def _check_length_and_type(request: Request, *, require_type: bool) -> None:
    """Strict Content-Length and Content-Type checks shared by both branches.

    Rejects duplicate or conflicting lengths (repeated Content-Length, or
    Content-Length together with Transfer-Encoding), malformed lengths
    (anything but plain ASCII digits — signs, padding and junk included) and
    declared lengths over the cap, plus duplicate or non-JSON content types.
    The media type must be exactly `application/json` (parameters such as
    `charset` allowed) — never substring matching, so `application/jsonp`
    or `text/application/json` are refused. Local mode allows an absent
    content type (CLI clients); private mode requires exactly one.
    """
    lengths = request.headers.getlist("content-length")
    if len(lengths) > 1:
        raise _err(400, "invalid_request", "malformed Content-Length header")
    if lengths and request.headers.getlist("transfer-encoding"):
        raise _err(400, "invalid_request", "malformed Content-Length header")
    if lengths:
        raw_length = lengths[0].strip()
        if not raw_length.isdigit():
            raise _err(400, "invalid_request", "malformed Content-Length header")
        if int(raw_length) > MAX_APPLICATION_BODY_BYTES:
            raise _err(413, "body_too_large", "the request body exceeds the size bound")
    content_types = request.headers.getlist("content-type")
    if len(content_types) > 1:
        raise _err(
            415,
            "unsupported_media_type",
            "application mutations require a JSON body",
        )
    if content_types:
        if content_types[0].split(";", 1)[0].strip().lower() != "application/json":
            raise _err(
                415,
                "unsupported_media_type",
                "application mutations require a JSON body",
            )
    elif require_type:
        raise _err(
            415,
            "unsupported_media_type",
            "application mutations require a JSON body",
        )


async def _read_bounded_body(request: Request) -> bytes:
    """Read the request body WHILE streaming, rejecting as soon as the
    accumulated bytes cross the cap — including when no Content-Length is
    present. Never buffer-then-check: an unbounded body is never held in
    memory whole."""
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_APPLICATION_BODY_BYTES:
            raise _err(413, "body_too_large", "the request body exceeds the size bound")
        chunks.append(chunk)
    return b"".join(chunks)


async def guard_application_mutation(
    request: Request, deployment: PrivateDeployment | None
) -> bytes:
    """Enforce the mutation guard; returns the validated raw request body.

    Raises a typed, sanitized HTTPException on any violation. The returned
    body is guaranteed to be valid JSON within the size bound; the caller
    still validates it against the route's pydantic model (using the same
    sanitized 422 pattern as the review routes — never echo input values).
    """
    if deployment is not None:
        return await _guard_private(request, deployment)
    return await _guard_local(request)


async def _guard_local(request: Request) -> bytes:
    """Local-mode guard: loopback Host, same-origin Origin when supplied,
    strict length/type headers and a stream-bounded JSON body. Mirrors
    `_review_guard`'s local branch in app.py."""
    host_header = request.headers.get("host", "")
    if _loopback_hostname(host_header) is None:
        raise _err(
            403,
            "non_loopback_host",
            "application mutations are only served on a loopback host",
        )
    origin = request.headers.get("origin")
    if origin is not None:
        scheme = ""
        origin_host = ""
        port_ok = False
        try:
            parts = urlsplit(origin)
            scheme = parts.scheme
            origin_host = (parts.hostname or "").lower()
            port_ok = parts.port is None or 0 <= parts.port <= 65535
        except ValueError:
            pass
        expected = f"http://{host_header}"
        if (
            scheme != "http"
            or origin_host not in _LOOPBACK_HOSTS
            or not port_ok
            or origin != expected
        ):
            raise _err(
                403,
                "cross_origin",
                "application mutations require the exact same loopback origin",
            )
    _check_length_and_type(request, require_type=False)
    raw = await _read_bounded_body(request)
    try:
        json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise _err(422, "invalid_request", "the request body is not valid JSON") from None
    return raw


async def _guard_private(request: Request, deployment: PrivateDeployment) -> bytes:
    """Private-mode guard (defense in depth beside the boundary middleware):
    one Host equal to the private authority, one exact private Origin,
    same-origin fetch metadata when present, strict length/type headers and
    the stream-bounded 16 KiB cap. Mirrors `_private_review_guard` in app.py;
    the boundary middleware's own safeguards are unchanged."""
    hosts = request.headers.getlist("host")
    if len(hosts) != 1 or hosts[0].strip().lower() != deployment.authority:
        raise _err(403, "bad_host", "the Host must be the one configured private authority")
    origins = request.headers.getlist("origin")
    if len(origins) != 1 or origins[0] != deployment.origin:
        raise _err(
            403,
            "cross_origin",
            "private actions require the exact configured origin",
        )
    sites = request.headers.getlist("sec-fetch-site")
    if any(v.strip().lower() != "same-origin" for v in sites):
        raise _err(403, "fetch_metadata", "conflicting fetch metadata is refused")
    _check_length_and_type(request, require_type=True)
    raw = await _read_bounded_body(request)
    try:
        json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise _err(422, "invalid_request", "the request body is not valid JSON") from None
    return raw


__all__ = [
    "MAX_APPLICATION_BODY_BYTES",
    "guard_application_mutation",
]
