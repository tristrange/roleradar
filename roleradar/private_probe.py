"""M09A.2 executable synthetic proxy-header probe (ADR 0009).

The owner guide's installed-client verification uses this temporary synthetic
probe: it drives a running private server with a fixed matrix of SYNTHETIC
requests (spoofed identity, forwarded headers, Funnel marker, wrong Host,
missing/foreign Origin on a write) and reports only PASS/FAIL plus the HTTP
status — never response bodies, never real hostnames or logins. Run it with
placeholder values against the disposable-catalog deployment before live use,
and remove/retire it afterwards (it is a verification tool, not a service):

    uv run python -m roleradar probe-private-boundary \
        --url http://127.0.0.1:8000 \
        --origin https://mac-magic.example.ts.net \
        --login owner@example.com

The same matrix runs in the test-suite against the in-process app with mocked
live transports (tests/test_m09a2_private_gaps.py), so the documented
disposable-catalog verification procedure is executable end to end.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx


@dataclass(frozen=True)
class ProbeCase:
    name: str
    method: str
    path: str
    extra_headers: tuple[tuple[str, str], ...]
    body: dict[str, object] | None
    accept: frozenset[int]


def probe_cases(origin: str, login: str) -> list[ProbeCase]:
    """The fixed synthetic matrix. Only synthetic values; the wire headers a
    real Serve proxy would set are simulated explicitly."""
    ok = frozenset({200})
    rejected = frozenset({403})
    # This route is mounted with both live allowlists empty. The empty JSON
    # object fails schema validation before any review decision can change.
    review_path = "/review/vacancies/0"
    return [
        ProbeCase(
            "valid read passes the boundary",
            "GET",
            "/health",
            (("tailscale-user-login", login),),
            None,
            ok,
        ),
        ProbeCase("missing identity rejected", "GET", "/health", (), None, rejected),
        ProbeCase(
            "duplicate identity rejected",
            "GET",
            "/health",
            (("tailscale-user-login", login), ("tailscale-user-login", login)),
            None,
            rejected,
        ),
        ProbeCase(
            "foreign login rejected",
            "GET",
            "/health",
            (("tailscale-user-login", "mallory@example.com"),),
            None,
            rejected,
        ),
        ProbeCase(
            "underscore identity variant rejected",
            "GET",
            "/health",
            (("tailscale_user_login", login),),
            None,
            rejected,
        ),
        ProbeCase(
            "funnel marker rejected",
            "GET",
            "/health",
            (("tailscale-user-login", login), ("tailscale-funnel-request", "1")),
            None,
            rejected,
        ),
        ProbeCase(
            "wrong Host rejected",
            "GET",
            "/health",
            (("host", "evil.example.com"), ("tailscale-user-login", login)),
            None,
            rejected,
        ),
        ProbeCase(
            "forwarded headers carry no authority",
            "GET",
            "/health",
            (
                ("tailscale-user-login", login),
                ("x-forwarded-host", "evil.example.com"),
                ("x-forwarded-proto", "http"),
                ("x-forwarded-for", "203.0.113.9"),
            ),
            None,
            ok,
        ),
        ProbeCase(
            "live write without Origin rejected",
            "POST",
            "/live/lookup",
            (("tailscale-user-login", login),),
            {"source": "synthetic-probe"},
            rejected,
        ),
        ProbeCase(
            "live write with foreign Origin rejected",
            "POST",
            "/live/lookup",
            (("tailscale-user-login", login), ("origin", "https://evil.example.com")),
            {"source": "synthetic-probe"},
            rejected,
        ),
        ProbeCase(
            "review write without Origin rejected",
            "PUT",
            review_path,
            (("tailscale-user-login", login),),
            {},
            rejected,
        ),
        ProbeCase(
            "review write with foreign Origin rejected",
            "PUT",
            review_path,
            (("tailscale-user-login", login), ("origin", "https://evil.example.com")),
            {},
            rejected,
        ),
        ProbeCase(
            "review write with exact Origin reaches request validation",
            "PUT",
            review_path,
            (("tailscale-user-login", login), ("origin", origin)),
            {},
            frozenset({422}),
        ),
        ProbeCase(
            "ready endpoint passes the boundary",
            "GET",
            "/ready",
            (("tailscale-user-login", login),),
            None,
            frozenset({200, 503}),
        ),
    ]


def run_probe(client: httpx.Client, *, origin: str, login: str) -> tuple[bool, list[str]]:
    """Run the synthetic matrix; return (all_ok, report_lines).

    Only statuses are compared and printed — response bodies are never read
    into the report (they may contain catalog content on a disposable check).
    """
    authority = urlsplit(origin).hostname or ""
    lines: list[str] = []
    all_ok = True
    for case in probe_cases(origin, login):
        headers: list[tuple[str, str]] = list(case.extra_headers)
        if not any(k.lower() == "host" for k, _ in headers):
            headers.insert(0, ("host", authority))
        if case.method in ("POST", "PUT"):
            headers.append(("content-type", "application/json"))
        try:
            resp = client.request(
                case.method, case.path, json=case.body, headers=headers, timeout=10.0
            )
            status = resp.status_code
        except Exception as exc:  # transport failure is a probe failure
            all_ok = False
            lines.append(f"FAIL {case.name}: transport error {type(exc).__name__}")
            continue
        ok = status in case.accept
        all_ok = all_ok and ok
        lines.append(f"{'PASS' if ok else 'FAIL'} {case.name} (status {status})")
    lines.append(
        f"probe: {'OK — all synthetic boundary cases behaved as expected' if all_ok else 'FAILED'}"
    )
    return all_ok, lines


def probe_with_url(*, url: str, origin: str, login: str) -> tuple[bool, list[str]]:
    """Real-transport entry point used by the CLI against a running server."""
    with httpx.Client(base_url=url) as client:
        return run_probe(client, origin=origin, login=login)


__all__ = ["ProbeCase", "probe_cases", "probe_with_url", "run_probe"]
