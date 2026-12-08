"""M09A.1 private deployment settings (ADR 0009).

Typed, validated configuration for the opt-in `tailscale-serve` deployment
mode. Omission selects `local`. In private mode exactly one canonical
`https://<machine>.<tailnet>.ts.net` origin (implicit port 443) and exactly
one Serve-asserted owner login are configured; invalid modes, partial private
configuration, or contradictory settings are config errors at startup.

Actual hostnames and owner identities stay out of tracked examples and logs:
examples use placeholder-only values.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

DEPLOYMENT_LOCAL = "local"
DEPLOYMENT_TAILSCALE_SERVE = "tailscale-serve"
DEPLOYMENT_MODES = (DEPLOYMENT_LOCAL, DEPLOYMENT_TAILSCALE_SERVE)

_TS_NET_SUFFIX = ".ts.net"
# One DNS label: lowercase alnum, optional inner hyphens, no leading/trailing
# hyphen, 1-63 chars. This also rejects empty labels (trailing dot) and
# underscore/wildcard shapes.
_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_MAX_LOGIN_LENGTH = 253


@dataclass(frozen=True)
class PrivateDeployment:
    """One canonical private HTTPS origin plus the Serve-asserted owner login.

    `authority` is the single accepted `Host` value (no port — 443 is
    implicit); `origin` is the single accepted `Origin` value on private
    writes; `owner_login` is the single accepted `Tailscale-User-Login` value
    in the Serve wire representation.
    """

    origin: str
    authority: str
    owner_login: str


def parse_private_origin(raw: object) -> tuple[str, str]:
    """Validate one canonical private origin; return (origin, authority).

    Accepts only `https://<machine>.<tailnet>.ts.net` on implicit port 443.
    Rejects wildcard, explicit ports, IPs, trailing dot, credentials, query,
    fragment, path, non-HTTPS schemes, non-ts.net hosts, and non-canonical
    (e.g. uppercase or padded) spellings.
    """
    if not isinstance(raw, str) or not raw:
        raise ValueError("api.private_origin must be a non-empty string")
    if raw != raw.strip() or raw != raw.lower():
        raise ValueError(
            "api.private_origin must be the canonical lowercase form "
            "https://<machine>.<tailnet>.ts.net (no padding, no uppercase)"
        )
    if any(not (0x21 <= ord(ch) <= 0x7E) for ch in raw):
        raise ValueError("api.private_origin must be printable ASCII without whitespace")
    if "*" in raw:
        raise ValueError("api.private_origin must not contain a wildcard")
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"api.private_origin is not a valid origin: {exc}") from exc
    if parts.scheme != "https":
        raise ValueError("api.private_origin must use https")
    if parts.username is not None or parts.password is not None or "@" in (parts.netloc or ""):
        raise ValueError("api.private_origin must not carry credentials")
    if port is not None or ":" in (parts.netloc or ""):
        raise ValueError("api.private_origin must use the implicit port 443 (no explicit port)")
    if parts.query or parts.fragment or parts.path:
        raise ValueError("api.private_origin must not carry a query, fragment or path")
    host = parts.hostname
    if host is None or not host:
        raise ValueError("api.private_origin must carry a hostname")
    if host.endswith("."):
        raise ValueError("api.private_origin must not end in a trailing dot")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError("api.private_origin must be a ts.net hostname, not an IP address")
    if not host.endswith(_TS_NET_SUFFIX):
        raise ValueError("api.private_origin must be a <machine>.<tailnet>.ts.net hostname")
    labels = host.split(".")
    # <machine>.<tailnet>.ts.net: at least one machine label and one tailnet
    # label before the fixed "ts.net" suffix.
    if len(labels) < 4:
        raise ValueError(
            "api.private_origin must be https://<machine>.<tailnet>.ts.net "
            "(at least one machine and one tailnet label)"
        )
    for label in labels:
        if not _DNS_LABEL_RE.match(label):
            raise ValueError(
                f"api.private_origin hostname label {label!r} is not a valid lowercase DNS label"
            )
    return f"https://{host}", host


def validate_owner_login(raw: object) -> str:
    """Validate one exact login in the Serve wire representation.

    Rejects blank, comma-joined (multi-value), duplicated, control-character,
    whitespace, and non-printable values; accepts one printable ASCII login.
    """
    if not isinstance(raw, str) or not raw:
        raise ValueError("api.tailscale_owner_login must be a non-empty string")
    if raw != raw.strip():
        raise ValueError("api.tailscale_owner_login must not have surrounding whitespace")
    if len(raw) > _MAX_LOGIN_LENGTH:
        raise ValueError(f"api.tailscale_owner_login must be at most {_MAX_LOGIN_LENGTH} chars")
    if any(not (0x21 <= ord(ch) <= 0x7E) for ch in raw):
        raise ValueError(
            "api.tailscale_owner_login must be printable ASCII without whitespace or "
            "control characters"
        )
    if "," in raw:
        raise ValueError(
            "api.tailscale_owner_login must be exactly one login (comma-joined or duplicated "
            "values are rejected)"
        )
    return raw


def private_deployment(
    deployment_mode: object,
    private_origin: object,
    tailscale_owner_login: object,
) -> PrivateDeployment | None:
    """Validate the [api] deployment settings; return the private deployment
    or None for `local`. Raises ValueError on invalid modes, partial private
    configuration, or contradictory settings."""
    if not isinstance(deployment_mode, str) or deployment_mode not in DEPLOYMENT_MODES:
        raise ValueError(
            f"api.deployment_mode must be one of {list(DEPLOYMENT_MODES)} (got {deployment_mode!r})"
        )
    if deployment_mode == DEPLOYMENT_LOCAL:
        if private_origin is not None or tailscale_owner_login is not None:
            raise ValueError(
                "api.private_origin and api.tailscale_owner_login are only valid with "
                "api.deployment_mode = 'tailscale-serve' (contradictory settings in local mode)"
            )
        return None
    if private_origin is None or tailscale_owner_login is None:
        raise ValueError(
            "api.deployment_mode = 'tailscale-serve' requires both api.private_origin and "
            "api.tailscale_owner_login (partial private configuration is rejected)"
        )
    origin, authority = parse_private_origin(private_origin)
    login = validate_owner_login(tailscale_owner_login)
    return PrivateDeployment(origin=origin, authority=authority, owner_login=login)
