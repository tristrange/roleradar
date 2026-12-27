"""FastAPI app factory. Read-only views over the catalog; loopback only.

The app makes no network calls on startup and never triggers ingestion;
ingestion is an explicit CLI command. When `static_dir` points at a built
frontend, the SPA is served from the same loopback origin; API routes take
precedence and the frontend only talks to the JSON API.

M04E (ADR 0007 C) adds one narrow, explicitly user-initiated live lookup
action (`POST /live/lookup`, plus the server-resolved `GET /live/boards`
list) for reviewed allowlisted boards only. It reuses the provider adapter,
registry validation, the shared request ledger and pacing under the writer
lock, but performs NO catalog mutation and persists only allowlisted request
accounting. Lookup responses are transient (`Cache-Control: no-store`) and
are never triggered by page load, filter changes or background refresh.

M03B (ADR 0005) read path: every list/detail/summary response uses ONE clock
and ONE coherent database snapshot (REPEATABLE READ) across totals, projected
rows and detail evidence. Availability is projected per occurrence and per
vacancy from the typed latest facts, and the VISIBLE projection is applied
BEFORE filtering, counting, distinct-ID pagination and source filtering, so an
expired, closed, missing, unlisted or stale occurrence can never supply the
normal discovery feed's qualifying source, an advertised apply link, or its
only qualifying search/geographic evidence. Normal discovery
(`availability=discoverable`, the default) returns only vacancies with a
fresh observed or verified-active occurrence; `availability=inspect` is an
explicit inspection mode independent of the geographic `view`, returning all
retained entries labelled with state, reason and evidence time. Retention
visibility (approved expiry of restricted sources, read from the durable
policy store) applies in BOTH modes.

M06A adds an OPT-IN relevance ordering to the discovery read path:
`GET /jobs?order=relevance` (default `order=newest` is unchanged) classifies
each qualifying vacancy at read time with a versioned bilingual rule set
(roleradar.catalog.ranking) over the retention-visible projection, orders the
qualifying set BEFORE pagination with a deterministic lexicographic key
(-identity tie-break), and attaches a compact explanation (contributing
fields, matched terms, unknowns) to each item. Nothing is persisted, no
provider requests are made, and retention-suppressed occurrences never
contribute because the assessment reads only the presented projection.

M06A.1 refines this: the local view, the relevance geography dimension and
the discovery summary share ONE workplace assessment
(roleradar.catalog.workplace) traced to the contributing occurrence's source,
admitting onsite/hybrid/unknown-mode vacancies with a supported in-area
workplace (unknown mode labelled); summary local counts derive from the same
discoverable population at one clock; detail relevance uses the qualifying
projection so list and detail agree at one snapshot (content-free handles
carry no explanation). The mode-C live lookup/search responses additionally
carry a transient, session-local ranking of their accepted rows (ordinal row
keys + read-time assessment, scope "live") computed at this presentation
boundary — still no persistence and zero extra provider requests.

M05A corrects the shared place matcher (conservative whole-place-component
matching — street names, substrings in other localities, near/exclusion
phrasing and contradictory localities never qualify) and shares it with the
live read-side check; every list/detail row carries the typed `workplace`
verdict, and `GET /jobs/{id}` gains an opt-in `presentation` (`list` scopes
the detail to the same projection selection as the list row and answers 409
with an explicit retained-inspection path when the row no longer qualifies;
`inspect` keeps all retention-visible evidence labelled; omitted keeps the
legacy detail contract).

M05B adds `view=combined` to `GET /jobs`: the union of the existing local and
remote membership predicates (onsite/hybrid/unknown-mode with a supported
in-area workplace OR remote with confirmed-or-unknown Denmark eligibility)
within the same single authorized read projection — unique canonical IDs
before count, order and pagination, exactly like the other views. Bare
requests and the existing `all`/`local`/`remote` values are unchanged.

M05C adds bounded evidence/discovery-age filters to `GET /jobs`:
`role_family`, `seniority_signal`, `employment_signal` (validated enums) and
`discovered_within_days` (7 or 30). Family, seniority and employment are
derived with the SAME shared classifiers as the relevance assessment
(roleradar.catalog.ranking), independently of the profile preference and
under either order; the age filter uses the non-null `first_discovered_at`
of the presented projection, inclusive in the elapsed interval ending at
the request clock (publication and later sightings stay independent).
All filters apply after the retention/availability projection and before
the canonical total, ordering and pagination at one clock/snapshot. When
relevance ordering (or an evidence filter) needs an assessment anyway, it
is computed once per vacancy and reused for both filtering and ordering;
the unfiltered newest-first path computes no assessment at all.

M07A (ADR 0008) adds the personal vacancy review workflow. `GET /jobs` and
`GET /jobs/{job_id}` carry the personal state of each row's resolved group
plus a bounded opaque action basis on retained rows that can take a decision;
EFFECTIVE dismissals (resolved groups whose decisions all say dismissed) are
excluded before total, order and pagination in BOTH discoverable and inspect
modes — saved and conflicted vacancies keep their usual discovery position.
`GET /review` pages the saved/dismissed/conflicts tabs with all three
unfiltered Review counts at one clock and snapshot; `PUT
/review/vacancies/{job_id}`, `PUT /review/decisions/{decision_id}` and
`POST /review/undo` are the only mutations, all under the shared writer lock
(nonblocking; `503 writer_busy` when held), each in one transaction with
desired-state idempotency, typed 409/404/422 errors and one in-process
ten-minute undo receipt. Review mutations require a loopback Host, an exact
same Origin when supplied, and a bounded JSON body; review-bearing responses
(including errors) are `no-store`. Review reads and writes make zero provider
requests and persist no provider content; mode-C live results get no review
action and no durable reference.

M09A.1 (ADR 0009) adds the opt-in `tailscale-serve` deployment mode. With
`deployment` set, a pure-ASGI boundary middleware
(roleradar.api.private.PrivateBoundaryMiddleware) runs before every route and
static mount: raw loopback socket peer, exactly one `Host` equal to the
configured private authority, exactly one `Tailscale-User-Login` equal to the
configured owner login, no Funnel marker, and — for review writes and live
POSTs — exactly one `Origin` equal to the configured origin, same-origin fetch
metadata when present, and a 16 KiB JSON body cap enforced while streaming
before any parsing. Forwarded headers carry no authority (`proxy_headers` is
disabled), the scope scheme is forced to https so redirects stay on the
configured origin, and private responses are no-store (except hashed assets),
`Referrer-Policy: no-referrer`, and frame-blocked. Local mode is unchanged.

M09 (ADR 0009 follow-up) adds the opt-in private read-boundary exclusions
(`api.private_excluded_namespaces`, validated at config load and valid only in
`tailscale-serve` mode; deployment-specific namespaces stay out of Git). When
set, every read/write surface omits, at one request snapshot, each vacancy
tied to an excluded namespace — by a direct occurrence, by a typed upstream
claim or ATS listing or application link from another provider resolving to that board
(same registry machinery as the planner, ADR 0006), or by an excluded-source
closure fact. The whole vacancy is omitted fail-closed (partial filtering
could leak excluded contributions); unaffected records behave normally.
`GET /jobs` (all views, filters, relevance, totals, pagination, both
availability modes), `GET /jobs/{id}` (direct and aliased handles answer 404),
`GET /catalog/summary`, `GET /ingestion-runs`, `GET /sources[/key]` and the
Review surface (an excluded group is only a content-free, non-actionable
reference; no basis is issued and writes/Undo are refused) all apply the set.
The database is untouched and local mode is unchanged.
"""

from __future__ import annotations

import enum
import json
import os
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast
from urllib.parse import urlsplit

from fastapi import APIRouter, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ValidationError
from sqlalchemy import create_engine, func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, selectinload, sessionmaker
from starlette.responses import FileResponse, HTMLResponse

from roleradar.api.application_guard import guard_application_mutation
from roleradar.api.applications import bind_application_guard
from roleradar.api.private import PrivateBoundaryMiddleware
from roleradar.api.review import ReviewError, ReviewWriter
from roleradar.api.schemas import (
    AvailabilityOut,
    CatalogSummary,
    DecisionActionRequest,
    Health,
    IngestionRunList,
    IngestionRunOut,
    Job,
    JobList,
    LiveBoardList,
    LiveBoardOut,
    LiveLookupItem,
    LiveLookupRequest,
    LiveLookupResult,
    LiveSearchItem,
    LiveSearchRequest,
    LiveSearchResult,
    LiveSearchSourceList,
    LiveSearchSourceOut,
    OccurrenceOut,
    ProviderCredit,
    Ready,
    RelevanceDimensionOut,
    RelevanceOut,
    ReviewActionResult,
    ReviewConflictOut,
    ReviewCounts,
    ReviewList,
    ReviewPersonalOut,
    ReviewReferenceOut,
    ReviewReferenceRow,
    ReviewTab,
    ReviewVacancyRow,
    SourceCount,
    SourceHealth,
    SourceHealthList,
    SourceRetention,
    UndoRequest,
    VacancyActionRequest,
    WorkplaceVerdictOut,
)
from roleradar.applications.identity import CatalogIdentity
from roleradar.applications.service import create_application_service
from roleradar.catalog.availability import (
    OccurrenceAvailability,
    VacancyAvailability,
    occurrence_availability,
    vacancy_availability,
)
from roleradar.catalog.decisions import (
    REFERENCE_LABELS,
    ResolvedDecision,
    group_resolutions,
    is_retention_hidden,
    resolve_all,
)
from roleradar.catalog.lifecycle import count_recheck_due
from roleradar.catalog.policies import restricted_sources
from roleradar.catalog.ranking import (
    EmploymentSignal,
    PreferenceProfile,
    RankingInput,
    RelevanceAssessment,
    RoleFamily,
    SenioritySignal,
    assess_vacancy,
    neutral_profile,
)
from roleradar.catalog.workplace import (
    WorkplaceAssessment,
    assess_workplace,
    workplace_sources_from_config,
)
from roleradar.config import (
    DEFAULT_AREA_MUNICIPALITIES,
    AvailabilityDefaults,
    AvailabilitySettings,
    SourceConfig,
)
from roleradar.deployment import PrivateDeployment
from roleradar.domain import DenmarkEligibility, WorkMode
from roleradar.exclusion import PrivateExclusions, excluded_vacancy_ids
from roleradar.ingestion.service import source_eligibility
from roleradar.live.ranking import assess_live_rows
from roleradar.live.service import (
    LiveLookupService,
    LiveSearchValidationError,
    LiveSourceNotAllowedError,
    UnknownLiveSourceError,
)
from roleradar.models import (
    IngestionRun,
    OccurrenceRemoval,
    RunOutcome,
    SourceOccurrence,
    Vacancy,
    VacancyAlias,
    VacancyClosureFact,
    VacancyState,
)
from roleradar.release import assets_digest

if TYPE_CHECKING:
    from roleradar.catalog.service import Projection

MAX_LIMIT = 100
DEFAULT_LIMIT = 20
MAX_Q_LENGTH = 100

ViewName = Literal["local", "remote", "all", "combined"]
AvailabilityMode = Literal["discoverable", "inspect"]
OrderName = Literal["newest", "relevance"]
PresentationName = Literal["list", "inspect"]


class DiscoveryAge(enum.IntEnum):
    """M05C: the only accepted discovery-age windows (days)."""

    D7 = 7
    D30 = 30


def create_app(
    session_factory: sessionmaker[Session],
    sources: dict[str, SourceConfig],
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    area_municipalities: Sequence[str] = DEFAULT_AREA_MUNICIPALITIES,
    static_dir: Path | None = None,
    availability_defaults: AvailabilityDefaults | None = None,
    live_service: LiveLookupService | None = None,
    profile: PreferenceProfile | None = None,
    deployment: PrivateDeployment | None = None,
    exclusions: PrivateExclusions | None = None,
) -> FastAPI:
    app = FastAPI(
        title="RoleRadar",
        version="0.1.0",
        description=(
            "Read-only inspection API for the local vacancy catalog. "
            "Loopback only. Ingestion runs via the `roleradar ingest` CLI. "
            "M04E adds one explicit user-initiated live lookup action "
            "(POST /live/lookup) for reviewed allowlisted boards; its "
            "responses are transient (no-store) and never touch the catalog."
        ),
    )
    defaults = availability_defaults or AvailabilityDefaults()
    # M06A: the private preference profile for opt-in relevance ordering
    # (order=relevance). Neutral default when not provided. Read-time only.
    ranking_profile = profile or neutral_profile()
    # M06A.1: one shared workplace assessment for the local feed, relevance and
    # the discovery summary. Which source keys map `location_text` /
    # `geography_text` to a (alternate) workplace is decided by the provider
    # adapter kind (see roleradar.catalog.workplace).
    location_workplace_sources, geography_workplace_sources = workplace_sources_from_config(sources)

    # M07A: the review writer (mutations under the shared writer lock). Built
    # from the engine bound to the session factory; reads share the resolution
    # module with the writer so both sides always agree. M09: the writer also
    # enforces the private read-boundary exclusions on every action.
    bind = session_factory.kw.get("bind")
    writer: ReviewWriter | None = None
    if isinstance(bind, Engine):
        writer = ReviewWriter(bind, session_factory, sources, now, exclusions=exclusions)

    # M07B (ADR 0010, task 13 integration): the application workspace. ONE
    # CatalogIdentity instance per configured app serves the entry-context
    # reads, the service's write-time revalidation (creation and the
    # application-bound first-submission validator) and the batch list
    # projection, so bases issued on a read verify on the write. The router is
    # bound to the task-02 mutation guard and registered here — before the SPA
    # fallback mount at the end of this factory. Construction is lazy (no
    # database I/O), so a dead engine still builds the app. The frozen
    # ApplicationRouterFactory protocol returns `object`; the bound factory
    # concretely returns an APIRouter (06's conformance test asserts it), so
    # the integrator casts locally rather than changing the frozen seam.
    if isinstance(bind, Engine):
        application_identity = CatalogIdentity(sources, exclusions)
        application_service = create_application_service(
            engine=bind,
            identity=application_identity,
            project_application_rows=application_identity.project_application_rows,
            validate_target_basis=application_identity.validate_target_basis,
            now=now,
        )
        application_router = bind_application_guard(guard_application_mutation)(
            service=application_service,
            identity=application_identity,
            session_factory=session_factory,
            now=now,
            deployment=deployment,
        )
        app.include_router(cast(APIRouter, application_router))

    # M09A.2 (ADR 0009): `/ready` needs a BOUNDED database check, so it uses
    # its own single-connection engine with a short connect timeout and a 3 s
    # statement timeout (the shared engine's connect is unbounded; a dead
    # database must answer 503, not hang). Non-secret release identifier.
    ready_engine: Engine | None = None
    if isinstance(bind, Engine):
        ready_connect_args: dict[str, Any] = {}
        if bind.url.drivername.startswith("postgresql"):
            ready_connect_args = {
                "connect_timeout": 3,
                "options": "-c statement_timeout=3000",
            }
        ready_engine = create_engine(
            bind.url, pool_size=1, max_overflow=0, connect_args=ready_connect_args
        )
    # M09A.2 closeout: the release identifier combines the package version
    # with a digest of the SERVED frontend build (roleradar.release), so M09B
    # can detect frontend updates even when the package version is unchanged.
    if os.environ.get("ROLERADAR_RELEASE"):
        release_id = os.environ["ROLERADAR_RELEASE"]
        assets = None
    else:
        assets = assets_digest(static_dir)
        release_id = f"{app.version}+{assets}" if assets else app.version

    # M07A: review-bearing responses (personal state + action basis on /jobs,
    # and everything under /review) are never cached, including errors. M07B
    # (task 13): the same holds for the application workspace roots —
    # /applications and /career-profile — including unmatched paths under
    # them (the router also marks its own responses no-store; this middleware
    # is the defense-in-depth backstop). Over-marking a lookalike path is the
    # safe direction for cache headers.
    @app.middleware("http")
    async def _no_store_review_bearing(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        path = request.url.path
        if (
            path.startswith("/jobs")
            or path.startswith("/review")
            or path.startswith("/applications")
            or path.startswith("/career-profile")
        ):
            response.headers["Cache-Control"] = "no-store, max-age=0"
            response.headers["Pragma"] = "no-cache"
        return response

    # M09A.1 (ADR 0009): in `tailscale-serve` mode the fail-closed boundary
    # runs before every route and static mount. add_middleware inserts at the
    # head of the stack, so registering it after the decorator above makes it
    # the outermost middleware.
    if deployment is not None:
        app.add_middleware(PrivateBoundaryMiddleware, deployment=deployment)

        # M09A.2 regression fix: FastAPI's default RequestValidationError
        # handler echoes the raw request input (each error's "input" field),
        # which on the private live endpoints would leak the search query.
        # Private-mode validation errors are sanitized and never echo input;
        # the boundary middleware still adds no-store + security headers.
        @app.exception_handler(RequestValidationError)
        async def _sanitized_private_validation_error(
            request: Request, exc: RequestValidationError
        ) -> JSONResponse:
            return JSONResponse(
                status_code=422,
                content={
                    "detail": {
                        "error": "invalid_request",
                        "message": "the request body failed schema validation",
                    }
                },
            )

    def to_relevance_out(a: RelevanceAssessment, scope: str = "discoverable") -> RelevanceOut:
        return RelevanceOut(
            rules_version=a.rules_version,
            profile_version=a.profile_version,
            profile_source=a.profile_source,
            scope=scope,
            sort_key=list(a.sort_key),
            role_match=a.role_match,
            suitability=a.suitability,
            uncertainty=a.uncertainty,
            reasons=list(a.reasons),
            unknowns=list(a.unknowns),
            dimensions=[
                RelevanceDimensionOut(
                    dimension=d.name,
                    value=d.value,
                    rank=d.rank,
                    evidence=list(d.evidence),
                    unknown=d.unknown,
                )
                for d in a.dimensions
            ],
        )

    def assess(vacancy_id: int, projection: Projection) -> RelevanceAssessment:
        """M06A/M06A.1 read-time assessment from the read projection (built over the
        presented, retention-visible occurrences only — suppressed evidence
        can never contribute)."""
        return assess_vacancy(
            RankingInput(
                vacancy_id=vacancy_id,
                title=projection.title or "",
                employment_type=projection.employment_type,
                work_mode=projection.work_mode,
                location_text=projection.location_text,
                geography_text=projection.geography_text,
                denmark_eligibility=projection.denmark_eligibility,
                field_provenance=projection.field_provenance,
            ),
            ranking_profile,
            area_municipalities,
            location_workplace_sources=location_workplace_sources,
            geography_workplace_sources=geography_workplace_sources,
        )

    def workplace_of(projection: Projection) -> WorkplaceAssessment:
        """The shared workplace verdict for one projection (local feed,
        relevance geography, summary, list/detail rows and live display all
        use this)."""
        return assess_workplace(
            projection.location_text,
            projection.geography_text,
            area_municipalities,
            provenance=projection.field_provenance,
            location_workplace_sources=location_workplace_sources,
            geography_workplace_sources=geography_workplace_sources,
        )

    def to_workplace_out(a: WorkplaceAssessment) -> WorkplaceVerdictOut:
        return WorkplaceVerdictOut(
            verdict=a.verdict,
            municipality=a.municipality,
            field=a.field,
            source_key=a.source_key,
            evidence=a.evidence,
        )

    def _require_local_origin(request: Request) -> None:
        """Regular local-UI origin protection for a user-triggered outbound
        action: when an Origin header is present it must be loopback (the SPA
        is served from the same loopback origin). Absent (same-origin
        fetch/script) is allowed."""
        origin = request.headers.get("origin")
        if origin is None:
            return
        try:
            parts = urlsplit(origin)
            host = (parts.hostname or "").lower()
            port_ok = parts.port is None or 0 <= parts.port <= 65535
        except ValueError:
            raise HTTPException(status_code=403, detail="cross-origin request refused") from None
        if parts.scheme != "http" or host not in ("127.0.0.1", "localhost", "::1") or not port_ok:
            raise HTTPException(status_code=403, detail="cross-origin request refused")

    def _require_write_origin(request: Request) -> None:
        """M09A.1: origin protection for a review write or live POST. In
        private mode exactly one Origin equal to the configured private origin
        is required (missing/null/malformed/duplicate/mismatched fail), and
        Sec-Fetch-Site, when present, must be same-origin — the boundary
        middleware enforces the same before parsing; this re-checks at the
        route. Local mode keeps the loopback origin-if-present rule, so
        Origin-less local CLI clients keep working."""
        if deployment is not None:
            origins = request.headers.getlist("origin")
            if len(origins) != 1 or origins[0] != deployment.origin:
                raise HTTPException(
                    status_code=403,
                    detail={
                        "error": "cross_origin",
                        "message": "private actions require the exact configured origin",
                    },
                )
            sites = request.headers.getlist("sec-fetch-site")
            if any(v.strip().lower() != "same-origin" for v in sites):
                raise HTTPException(
                    status_code=403,
                    detail={
                        "error": "fetch_metadata",
                        "message": "conflicting fetch metadata is refused",
                    },
                )
            return
        _require_local_origin(request)

    def _no_store(response: Response) -> None:
        # Live lookup responses must never enter a browser cache/storage.
        response.headers["Cache-Control"] = "no-store, max-age=0"
        response.headers["Pragma"] = "no-cache"

    def _live_source_error_detail(exc: Exception, *, status: int) -> str:
        """M09A.2 regression fix: in private mode the live-endpoint source
        errors never echo the body-supplied source key; the messages below
        are static. Local mode keeps the detailed (pattern-validated) text."""
        if deployment is not None:
            if status == 404:
                return "unknown live source; no requests were made"
            return "source is not on the reviewed live allowlist; no requests were made"
        return str(exc)

    # ------------------------------------------------------------------
    # M07A review mutation guard: loopback Host, exact same Origin when
    # supplied (malformed/null origins rejected), bounded JSON body with a
    # sanitized schema failure. Local CLI clients without an Origin header
    # still get the Host and body checks and must present a basis or receipt.
    # ------------------------------------------------------------------
    MAX_REVIEW_BODY_BYTES = 16 * 1024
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

    async def _review_guard(request: Request) -> None:
        """Enforce the loopback + same-origin + bounded-body contract for a
        review mutation. Raises a typed HTTPException otherwise.

        M09A.1: in private mode the boundary middleware has already enforced
        peer/Host/identity, the exact private Origin, and the pre-parse body
        cap; `_private_review_guard` re-checks them at the route so the guard
        stays correct independent of middleware ordering."""
        if deployment is not None:
            await _private_review_guard(request)
            return
        host_header = request.headers.get("host", "")
        hostname = _loopback_hostname(host_header)
        if hostname is None:
            raise HTTPException(
                status_code=403,
                detail={
                    "error": "non_loopback_host",
                    "message": "review mutations are only served on a loopback host",
                },
            )
        origin = request.headers.get("origin")
        if origin is not None:
            # Exact same Origin as supplied by the Host (never a cross-site or
            # "null" origin): scheme http, loopback hostname, matching port.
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
                raise HTTPException(
                    status_code=403,
                    detail={
                        "error": "cross_origin",
                        "message": "review mutations require the exact same loopback origin",
                    },
                )
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > MAX_REVIEW_BODY_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail={
                            "error": "body_too_large",
                            "message": "the review request body exceeds the size bound",
                        },
                    )
            except ValueError:
                raise HTTPException(
                    status_code=400,
                    detail={
                        "error": "invalid_request",
                        "message": "malformed Content-Length header",
                    },
                ) from None
        raw = await request.body()
        if len(raw) > MAX_REVIEW_BODY_BYTES:
            raise HTTPException(
                status_code=413,
                detail={
                    "error": "body_too_large",
                    "message": "the review request body exceeds the size bound",
                },
            )
        content_type = request.headers.get("content-type", "")
        if content_type and "application/json" not in content_type.lower():
            raise HTTPException(
                status_code=415,
                detail={
                    "error": "unsupported_media_type",
                    "message": "review mutations require a JSON body",
                },
            )
        try:
            json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "invalid_request",
                    "message": "the request body is not valid JSON",
                },
            ) from None

    async def _private_review_guard(request: Request) -> None:
        """M09A.1 private-mode review mutation guard (defense in depth beside
        the boundary middleware): one Host equal to the private authority, one
        exact private Origin, same-origin fetch metadata when present, a
        single JSON content type, and the 16 KiB cap on the (already
        pre-parsed-capped) body. Typed, sanitized errors only."""
        assert deployment is not None
        hosts = request.headers.getlist("host")
        if len(hosts) != 1 or hosts[0].strip().lower() != deployment.authority:
            raise HTTPException(
                status_code=403,
                detail={
                    "error": "bad_host",
                    "message": "the Host must be the one configured private authority",
                },
            )
        origins = request.headers.getlist("origin")
        if len(origins) != 1 or origins[0] != deployment.origin:
            raise HTTPException(
                status_code=403,
                detail={
                    "error": "cross_origin",
                    "message": "private review actions require the exact configured origin",
                },
            )
        sites = request.headers.getlist("sec-fetch-site")
        if any(v.strip().lower() != "same-origin" for v in sites):
            raise HTTPException(
                status_code=403,
                detail={
                    "error": "fetch_metadata",
                    "message": "conflicting fetch metadata is refused",
                },
            )
        content_types = request.headers.getlist("content-type")
        if len(content_types) != 1 or content_types[0].split(";", 1)[0].strip().lower() != (
            "application/json"
        ):
            raise HTTPException(
                status_code=415,
                detail={
                    "error": "unsupported_media_type",
                    "message": "review mutations require a JSON body",
                },
            )
        lengths = request.headers.getlist("content-length")
        if len(lengths) > 1:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "invalid_request",
                    "message": "malformed Content-Length header",
                },
            )
        if lengths:
            raw_length = lengths[0].strip()
            if not raw_length.isdigit():
                raise HTTPException(
                    status_code=400,
                    detail={
                        "error": "invalid_request",
                        "message": "malformed Content-Length header",
                    },
                )
            if int(raw_length) > MAX_REVIEW_BODY_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail={
                        "error": "body_too_large",
                        "message": "the review request body exceeds the size bound",
                    },
                )
        raw = await request.body()
        if len(raw) > MAX_REVIEW_BODY_BYTES:
            raise HTTPException(
                status_code=413,
                detail={
                    "error": "body_too_large",
                    "message": "the review request body exceeds the size bound",
                },
            )
        try:
            json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "invalid_request",
                    "message": "the request body is not valid JSON",
                },
            ) from None

    async def _parse_review_body[T: BaseModel](request: Request, model_cls: type[T]) -> T:
        """Bounded, sanitized JSON body validation (never echoes input values)."""
        await _review_guard(request)
        raw = await request.body()
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            data = None
        if not isinstance(data, dict):
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "invalid_request",
                    "message": "the request body failed schema validation",
                },
            )
        try:
            return model_cls.model_validate(data)
        except ValidationError:
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "invalid_request",
                    "message": "the request body failed schema validation",
                },
            ) from None

    def _review_http_error(exc: ReviewError) -> HTTPException:
        return HTTPException(
            status_code=exc.status, detail={"error": exc.code, "message": exc.message}
        )

    def credit(source_key: str) -> ProviderCredit:
        cfg = sources.get(source_key)
        return ProviderCredit(
            key=source_key,
            name=cfg.display_name if cfg else source_key,
            url=cfg.site_url if cfg else "",
        )

    def settings_for(source_key: str) -> AvailabilitySettings:
        cfg = sources.get(source_key)
        if cfg is not None:
            return cfg.availability
        return AvailabilitySettings(
            observation_max_age_seconds=defaults.observation_max_age_seconds,
            verification_max_age_seconds=defaults.verification_max_age_seconds,
            status_freshness_budget_seconds=defaults.status_freshness_budget_seconds,
        )

    @contextmanager
    def snapshot() -> Iterator[Session]:
        """One coherent database snapshot (REPEATABLE READ) for a whole request."""
        bind = session_factory.kw.get("bind")
        if isinstance(bind, Engine):
            with bind.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
                yield Session(bind=conn)
        else:
            yield session_factory()

    def visible_occurrence(
        occ: SourceOccurrence, current: datetime, restricted: frozenset[str]
    ) -> bool:
        """Read-time retention visibility constraint (ADR 0004): approved expiry
        must not show restricted content even when cleanup is delayed — an
        occurrence of a remove_expired source whose provider expiry has elapsed
        is hidden in BOTH the discovery feed and inspection mode. The
        restricted set comes from the durable policy store union the config,
        so it also holds for sources removed from configuration. Shared with
        the M07A decision resolution (roleradar.catalog.decisions)."""
        return not is_retention_hidden(occ, current, restricted)

    def excluded_ids(session: Session) -> frozenset[int]:
        """M09 (ADR 0009 follow-up): vacancy handles withheld by the private
        read-boundary exclusion at this one snapshot — an occurrence on an
        excluded namespace, a typed upstream claim / ATS listing identity from
        another provider resolving to one, or an excluded-source closure fact.
        Fail closed: the WHOLE vacancy is omitted (partial filtering could let
        excluded contributions leak). Empty in local mode (no exclusions
        configured), so the ordinary local view is unchanged."""
        return excluded_vacancy_ids(session, exclusions)

    def availability_out(avail: OccurrenceAvailability | VacancyAvailability) -> AvailabilityOut:
        return AvailabilityOut(
            state=avail.state.value,
            reason=avail.reason,
            evidence_at=avail.evidence_at,
            discoverable=avail.discoverable,
            recheck_due=getattr(avail, "recheck_due", False),
        )

    def to_occurrence(occ: SourceOccurrence, avail: OccurrenceAvailability) -> OccurrenceOut:
        return OccurrenceOut(
            source=credit(occ.source_key),
            external_id=occ.external_id,
            title=occ.title,
            employer_label=occ.employer_label,
            location_text=occ.location_text,
            work_mode=occ.work_mode,
            employment_type=occ.employment_type,
            geography_text=occ.geography_text,
            candidate_locations=occ.candidate_locations,
            timezone_restrictions=occ.timezone_restrictions,
            upstream_source=occ.upstream_source,
            upstream_external_id=occ.upstream_external_id,
            listing_url=occ.listing_url,
            apply_url=occ.apply_url,
            published_at=occ.published_at,
            published_at_precision=occ.published_at_precision,  # type: ignore[arg-type]
            expires_at=occ.expires_at,
            first_observed_at=occ.first_observed_at,
            last_observed_at=occ.last_observed_at,
            last_verified_at=occ.last_verified_at,
            availability=availability_out(avail),
        )

    def to_job(
        vacancy: Vacancy,
        presented: list[tuple[SourceOccurrence, OccurrenceAvailability]],
        vac_avail: VacancyAvailability,
        *,
        current: datetime,
        resolved_from: int | None = None,
        relevance: RelevanceOut | None = None,
        personal_state: str | None = None,
        action_basis: str | None = None,
    ) -> Job:
        """Build the read projection from the PRESENTED occurrences only.

        In the normal discovery feed the presented set is the qualifying
        (fresh, non-suppressed) occurrences, so a closed/expired/missing/
        unlisted occurrence never supplies the advertised apply link, a
        qualifying source, or the vacancy's only presentation fields. In
        inspection mode the presented set is every retention-visible
        occurrence, labelled with its availability. When nothing is visible
        the result is an explicit content-free response with no invented
        title.
        """
        from roleradar.catalog.service import resolve_projection

        occurrences = [to_occurrence(o, a) for o, a in presented]
        projection = resolve_projection([o for o, _ in presented])
        visible_values = [o.expires_at for o, _ in presented if o.expires_at is not None]
        expires_at = min(visible_values) if visible_values else None
        stamped = [
            (o.published_at, o.published_at_precision)
            for o, _ in presented
            if o.published_at is not None
        ]
        if stamped:
            earliest = min(stamped, key=lambda pair: pair[0])
            published_at, published_precision = earliest[0], earliest[1]
        else:
            published_at, published_precision = None, None
        content_free = vacancy.state == VacancyState.CONTENT_FREE or not presented
        return Job(
            id=vacancy.id,
            title=None if content_free else projection.title,
            employer_label=None if content_free else projection.employer_label,
            location_text=None if content_free else projection.location_text,
            work_mode=WorkMode.UNKNOWN if content_free else projection.work_mode,
            employment_type=None if content_free else projection.employment_type,
            denmark_eligibility=(
                DenmarkEligibility.UNKNOWN if content_free else projection.denmark_eligibility
            ),
            eligibility_evidence=None if content_free else projection.eligibility_evidence,
            field_provenance=None if content_free else projection.field_provenance,
            geography_text=None if content_free else projection.geography_text,
            # M05A: the typed workplace verdict of the SAME presented
            # projection the headline fields resolve from, so list and detail
            # always agree on the workplace evidence.
            workplace=None if content_free else to_workplace_out(workplace_of(projection)),
            published_at=published_at,
            published_at_precision=published_precision,  # type: ignore[arg-type]
            expires_at=expires_at,
            provider_expiry_elapsed=(expires_at is not None and expires_at < current),
            state=VacancyState.CONTENT_FREE.value if content_free else vacancy.state.value,
            first_discovered_at=None if content_free else projection.first_discovered_at,
            resolved_from=resolved_from,
            created_at=vacancy.created_at,
            occurrences=occurrences,
            availability=availability_out(vac_avail),
            relevance=relevance,
            personal_state=personal_state,
            action_basis=action_basis,
        )

    def project_vacancies(
        session: Session, current: datetime
    ) -> list[
        tuple[Vacancy, list[tuple[SourceOccurrence, OccurrenceAvailability]], VacancyAvailability]
    ]:
        """Load ACTIVE handles with their visible occurrences and projected availability.

        One snapshot, one clock: retention visibility first, then the typed
        availability projection per occurrence and per vacancy.
        """
        restricted = restricted_sources(session, sources)
        vacancies = (
            session.execute(
                select(Vacancy)
                .where(Vacancy.state == VacancyState.ACTIVE)
                .options(selectinload(Vacancy.occurrences))
            )
            .scalars()
            .all()
        )
        closure_rows = session.execute(select(VacancyClosureFact)).scalars().all()
        closure_by_vacancy: dict[int, list[VacancyClosureFact]] = {}
        for fact in closure_rows:
            closure_by_vacancy.setdefault(fact.vacancy_id, []).append(fact)
        result = []
        for vacancy in vacancies:
            visible = [o for o in vacancy.occurrences if visible_occurrence(o, current, restricted)]
            if not visible:
                # No lawful content survives (retention): stays out of both modes.
                continue
            pairs = [
                (o, occurrence_availability(o, current, settings_for(o.source_key)))
                for o in visible
            ]
            vac_avail = vacancy_availability(
                pairs,
                now=current,
                closure_facts=closure_by_vacancy.get(vacancy.id, []),
            )
            result.append((vacancy, pairs, vac_avail))
        return result

    def qualifying_pairs(
        pairs: list[tuple[SourceOccurrence, OccurrenceAvailability]],
    ) -> list[tuple[SourceOccurrence, OccurrenceAvailability]]:
        """Occurrences that may supply the normal discovery feed.

        Board omission/unlisting of an employer-board (tier 0) occurrence
        suppresses mirror/aggregator-only alternatives for that vacancy.
        """
        board_suppressed = any(
            a.state.value in ("missing", "unlisted") and o.authority_tier == 0 for o, a in pairs
        )
        return [
            (o, a)
            for o, a in pairs
            if a.discoverable and (o.authority_tier == 0 or not board_suppressed)
        ]

    @app.get("/health", response_model=Health)
    def health() -> Health:
        return Health(status="ok")

    @app.get("/ready", response_model=Ready)
    def ready(response: Response) -> Ready:
        """M09A.2 (ADR 0009): coarse readiness — process is up AND one bounded
        database check (SELECT 1 plus the installed Alembic revision) succeeds.
        Answers 503 `unavailable` while the database is unreachable or
        unmigrated; on success it carries a non-secret release identifier
        (version + served-frontend digest, so M09B detects frontend updates
        even when the package version is unchanged), the bare `assets`
        digest, and the schema revision. Process-only `/health` is unchanged.
        Both stay under the private boundary and no-store in private mode."""
        if ready_engine is None:
            response.status_code = 503
            return Ready(status="unavailable")
        schema_revision: str | None = None
        try:
            with ready_engine.connect() as conn:
                conn.exec_driver_sql("SELECT 1")
                row = conn.exec_driver_sql("SELECT version_num FROM alembic_version").first()
                schema_revision = row[0] if row is not None else None
        except Exception:
            response.status_code = 503
            return Ready(status="unavailable")
        if schema_revision is None:
            response.status_code = 503
            return Ready(status="unavailable")
        return Ready(
            status="ready",
            release=release_id,
            assets=assets,
            schema_revision=schema_revision,
        )

    @app.get("/jobs", response_model=JobList)
    def list_jobs(
        source: str | None = Query(default=None, description="Filter by source key"),
        q: str | None = Query(
            default=None,
            min_length=1,
            max_length=MAX_Q_LENGTH,
            description=(
                "Case-insensitive literal substring over title, employer_label, "
                "location_text and geography_text of the visible projection "
                "(LIKE wildcards are escaped)"
            ),
        ),
        work_mode: WorkMode | None = Query(
            default=None, description="Filter by canonical work mode"
        ),
        eligibility: DenmarkEligibility | None = Query(
            default=None,
            description="Filter by classified Denmark eligibility (separate from work mode)",
        ),
        role_family: RoleFamily | None = Query(
            default=None,
            description=(
                "M05C: filter by the occupational family derived from the title with the "
                "SAME shared classifier as the relevance assessment (independent of the "
                "profile preference and of the ordering): 'software' | 'ai_ml' | "
                "'data_engineering' | 'adjacent' | 'not_engineering' | 'unknown'. "
                "'unknown' is an explicit selectable value (abstention, not an exclusion)."
            ),
        ),
        seniority_signal: SenioritySignal | None = Query(
            default=None,
            description=(
                "M05C: filter by the title-derived seniority signal from the shared "
                "classifier: 'early' | 'senior' | 'unknown' (no marker is unknown, never "
                "positive junior evidence; conflicting markers abstain to unknown)."
            ),
        ),
        employment_signal: EmploymentSignal | None = Query(
            default=None,
            description=(
                "M05C: filter by the employment signal from the shared classifier: "
                "'full_time' | 'other_known' | 'unknown'. Explicit structured "
                "employment_type provider claims take precedence over title wording; "
                "absent or conflicting evidence is 'unknown' (browsable, never excluded "
                "unless explicitly selected)."
            ),
        ),
        discovered_within_days: DiscoveryAge | None = Query(
            default=None,
            description=(
                "M05C: keep only vacancies whose non-null first RoleRadar discovery "
                "(first_discovered_at of the presented projection) lies in the INCLUSIVE "
                "elapsed interval of 7 or 30 days ending at the request clock. Absent or "
                "future discovery timestamps do not qualify. Publication and later "
                "sightings stay independent facts."
            ),
        ),
        view: ViewName | None = Query(
            default=None,
            description=(
                "Browsing view: 'local' = onsite/hybrid/unknown-mode with a SUPPORTED "
                "workplace matching a configured area entry (shared conservative place "
                "matcher, roleradar.catalog.workplace: whole place components, so street "
                "names like 'Lyngbyvej 20, Aarhus' or 'New Copenhagen, Alaska' never "
                "qualify; supported outside-area workplaces and unresolved locations stay "
                "out and are distinguishable in the summary and the workplace verdict); "
                "'remote' = remote work mode AND not classified ineligible for Denmark "
                "(explicitly excluded remote roles stay inspectable in the all view); "
                "'all' = no restriction; 'combined' (M05B) = the UNION of the local and "
                "remote predicates — onsite/hybrid/unknown-mode with a supported in-area "
                "workplace OR remote with confirmed-or-unknown Denmark eligibility — one "
                "entry per canonical vacancy (unique IDs before count/order/pagination, "
                "like every view). Explicit remote incompatibility and out-of-area or "
                "unresolved workplaces stay out of combined and remain accessible in "
                "'all'. Combines with work_mode (both must hold)"
            ),
        ),
        availability: AvailabilityMode = Query(
            default="discoverable",
            description=(
                "Availability mode, independent of the geographic view: "
                "'discoverable' (default) = normal discovery feed, only vacancies "
                "with a fresh observed or verified-active occurrence; 'inspect' = "
                "all retained entries labelled with availability state, reason and "
                "evidence time"
            ),
        ),
        order: OrderName = Query(
            default="newest",
            description=(
                "M06A opt-in ordering: 'newest' (default) = newest vacancy ID first "
                "(the operational recency proxy); 'relevance' = deterministic "
                "personalized relevance order computed over the qualifying set "
                "BEFORE pagination, with a deterministic tie-break and a compact "
                "read-time explanation attached to each item. Never persisted; "
                "no provider requests."
            ),
        ),
        limit: int = Query(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
        offset: int = Query(default=0, ge=0),
    ) -> JobList:
        from roleradar.catalog.service import resolve_projection

        # ONE clock and ONE coherent snapshot for totals, projected rows and
        # filters; visibility is applied before count, pagination and source
        # filtering.
        current = now()
        with snapshot() as session:
            projected = project_vacancies(session, current)
            # M07A (ADR 0008): resolve personal decisions once at this one
            # clock/snapshot. Effective dismissals (resolved groups whose
            # decisions all say dismissed) are excluded BEFORE filters, total,
            # ordering and pagination in BOTH discoverable and inspect modes.
            # Saved and conflicted vacancies keep their usual position.
            restricted = restricted_sources(session, sources)
            # M09: withheld vacancies leave the feed before decisions,
            # filters, totals, ordering and pagination in BOTH modes.
            excluded = excluded_ids(session)
            review_resolutions = resolve_all(session, current, restricted, excluded=excluded)
            review_groups = group_resolutions(review_resolutions)
            dismissed_ids = review_groups.effective_dismissed_ids()
            matched: list[
                tuple[
                    Vacancy,
                    list[tuple[SourceOccurrence, OccurrenceAvailability]],
                    VacancyAvailability,
                    Projection,
                ]
            ] = []
            for vacancy, pairs, vac_avail in projected:
                if vacancy.id in excluded:
                    continue
                if vacancy.id in dismissed_ids:
                    continue
                presented = qualifying_pairs(pairs) if availability == "discoverable" else pairs
                if availability == "discoverable" and (not presented or not vac_avail.discoverable):
                    # Not discoverable (no qualifying occurrence, or the
                    # canonical availability projection itself withholds the
                    # vacancy, e.g. recheck after a closure conflict): out of
                    # the normal feed entirely.
                    continue
                projection = resolve_projection([o for o, _ in presented])
                if source is not None and not any(o.source_key == source for o, _ in presented):
                    continue
                if q is not None:
                    needle = q.casefold()
                    fields = (
                        projection.title or "",
                        projection.employer_label or "",
                        projection.location_text or "",
                        projection.geography_text or "",
                    )
                    if not any(needle in f.casefold() for f in fields):
                        continue
                if work_mode is not None and projection.work_mode != work_mode:
                    continue
                if eligibility is not None and projection.denmark_eligibility != eligibility:
                    continue
                # M06A.1/M05B: the geographic membership predicates. 'local'
                # admits onsite, hybrid AND unknown-mode vacancies when a
                # SUPPORTED workplace matches the configured area (one shared
                # workplace assessment with relevance and the summary);
                # explicit remote rows stay in the remote path. 'remote'
                # admits remote work mode unless explicitly classified
                # ineligible for Denmark (unknown eligibility stays in).
                # 'combined' is the UNION of the two predicates.
                is_local = (
                    projection.work_mode
                    in (
                        WorkMode.ONSITE,
                        WorkMode.HYBRID,
                        WorkMode.UNKNOWN,
                    )
                    and workplace_of(projection).verdict == "in_area"
                )
                is_remote = (
                    projection.work_mode == WorkMode.REMOTE
                    and projection.denmark_eligibility != DenmarkEligibility.INELIGIBLE
                )
                if view == "local" and not is_local:
                    continue
                if view == "remote" and not is_remote:
                    continue
                if view == "combined" and not (is_local or is_remote):
                    # Explicit remote incompatibility and out-of-area or
                    # unresolved workplaces stay out of combined; they remain
                    # accessible in the all view.
                    continue
                # M05C: discovery-age filter — non-null first_discovered_at of
                # the PRESENTED projection, inclusive in the elapsed interval
                # [now - days, now] at this request clock. Publication and
                # later sightings stay independent; absent or future
                # discovery timestamps do not qualify.
                if discovered_within_days is not None:
                    discovered = projection.first_discovered_at
                    if discovered is None:
                        continue
                    elapsed = (current - discovered).total_seconds()
                    if elapsed < 0 or elapsed > discovered_within_days * 86400:
                        continue
                matched.append((vacancy, presented, vac_avail, projection))
            # M06A/M05C: relevance (and the M05C evidence filters) are computed
            # over the qualifying candidate set AFTER all filters and BEFORE
            # pagination, at this one clock. Ordering: 'newest' (default) =
            # distinct vacancy ids newest first; 'relevance' = deterministic
            # lexicographic key over the classified dimensions with
            # -vacancy_id as the final tie-break, so pagination over a frozen
            # snapshot is stable.
            assessments: dict[int, RelevanceAssessment] = {}
            # M06A.1: the explanation's scope label matches the mode the list
            # was computed in, so the detail can reproduce it (the UI carries
            # the list's availability scope to the detail request).
            list_scope = "inspect" if availability == "inspect" else "discoverable"
            # M05C: the evidence filters reuse the SAME shared classifiers as
            # the relevance assessment. When relevance ordering or an evidence
            # filter needs an assessment anyway, it is computed ONCE per
            # vacancy and reused for both the evidence filters and the
            # ordering; the unfiltered newest-first path computes no
            # assessment at all. The dimension VALUES (not the
            # profile-dependent ranks) are used, so filtering is independent
            # of the profile preference and identical under either order.
            needs_evidence = (
                role_family is not None
                or seniority_signal is not None
                or employment_signal is not None
            )
            if order == "relevance" or needs_evidence:
                for vacancy, _presented, _vac_avail, matched_projection in matched:
                    assessments[vacancy.id] = assess(vacancy.id, matched_projection)
            if needs_evidence:

                def _dimension_value(assessment: RelevanceAssessment, name: str) -> str:
                    return next(d.value for d in assessment.dimensions if d.name == name)

                # (dimension name, selected value) pairs; a vacancy matches when
                # every selected evidence value equals the classifier's value.
                evidence_expectations: list[tuple[str, str]] = []
                if role_family is not None:
                    evidence_expectations.append(("occupation", role_family.value))
                if seniority_signal is not None:
                    evidence_expectations.append(("seniority", seniority_signal.value))
                if employment_signal is not None:
                    evidence_expectations.append(("employment", employment_signal.value))

                def _evidence_match(
                    item: tuple[
                        Vacancy,
                        list[tuple[SourceOccurrence, OccurrenceAvailability]],
                        VacancyAvailability,
                        Projection,
                    ],
                ) -> bool:
                    assessment = assessments[item[0].id]
                    return all(
                        _dimension_value(assessment, name) == value
                        for name, value in evidence_expectations
                    )

                matched = [item for item in matched if _evidence_match(item)]
            if order == "relevance":
                matched.sort(key=lambda item: assessments[item[0].id].sort_key)
            else:
                matched.sort(key=lambda item: item[0].id, reverse=True)
            total = len(matched)
            page = matched[offset : offset + limit]
            items = []
            for vacancy, presented, vac_avail, _projection in page:
                # M07A: personal state of the row's resolved group plus an
                # opaque action basis on retained rows that can take a
                # decision (none when the handle is not currently eligible).
                personal_state = review_groups.state_of(vacancy.id) or "unreviewed"
                action_basis = (
                    writer.issue_vacancy_basis(
                        session,
                        vacancy.id,
                        current,
                        resolutions=review_resolutions,
                        excluded=excluded,
                    )
                    if writer is not None
                    else None
                )
                items.append(
                    to_job(
                        vacancy,
                        presented,
                        vac_avail,
                        current=current,
                        personal_state=personal_state,
                        action_basis=action_basis,
                        relevance=(
                            to_relevance_out(assessments[vacancy.id], scope=list_scope)
                            if order == "relevance"
                            else None
                        ),
                    )
                )
            return JobList(
                items=items,
                limit=limit,
                offset=offset,
                total=total,
                availability=availability,
                order=order,
            )

    @app.get("/catalog/summary", response_model=CatalogSummary)
    def catalog_summary() -> CatalogSummary:
        from roleradar.catalog.service import resolve_projection

        current = now()
        with snapshot() as session:
            # M09: excluded-source counts are derivatives of withheld content;
            # every counter below runs over the non-withheld population only.
            excluded = excluded_ids(session)
            excl_namespaces = exclusions.namespaces if exclusions is not None else frozenset()

            def _vacancy_stmt(stmt: Any) -> Any:
                if excluded:
                    stmt = stmt.where(Vacancy.id.not_in(tuple(excluded)))
                return stmt

            total_vacancies = session.execute(
                _vacancy_stmt(select(func.count(Vacancy.id)))
            ).scalar_one()
            occ_stmt = select(func.count(SourceOccurrence.id))
            if excl_namespaces:
                occ_stmt = occ_stmt.where(
                    SourceOccurrence.source_key.not_in(tuple(excl_namespaces))
                )
            if excluded:
                occ_stmt = occ_stmt.where(SourceOccurrence.vacancy_id.not_in(tuple(excluded)))
            total_occurrences = session.execute(occ_stmt).scalar_one()
            mode_rows = session.execute(
                _vacancy_stmt(
                    select(Vacancy.work_mode, func.count(Vacancy.id)).group_by(Vacancy.work_mode)
                )
            ).all()
            by_work_mode = {mode.value: count for mode, count in mode_rows}
            elig_rows = session.execute(
                _vacancy_stmt(
                    select(Vacancy.denmark_eligibility, func.count(Vacancy.id)).group_by(
                        Vacancy.denmark_eligibility
                    )
                )
            ).all()
            by_eligibility = {elig.value: count for elig, count in elig_rows}
            source_stmt = (
                select(SourceOccurrence.source_key, func.count(SourceOccurrence.id))
                .group_by(SourceOccurrence.source_key)
                .order_by(SourceOccurrence.source_key)
            )
            if excl_namespaces:
                source_stmt = source_stmt.where(
                    SourceOccurrence.source_key.not_in(tuple(excl_namespaces))
                )
            if excluded:
                source_stmt = source_stmt.where(SourceOccurrence.vacancy_id.not_in(tuple(excluded)))
            source_rows = session.execute(source_stmt).all()
            by_source = [
                SourceCount(
                    key=key,
                    name=sources[key].display_name if key in sources else key,
                    url=sources[key].site_url if key in sources else "",
                    occurrences=count,
                )
                for key, count in source_rows
                if key not in excl_namespaces
            ]
            # Availability-aware counts, clearly labelled and computed with the
            # same single clock over the same snapshot.
            projected = project_vacancies(session, current)
            by_availability: dict[str, int] = {}
            discoverable = 0
            # M06A.1: local counts derive from the SAME unfiltered discoverable
            # population and read clock as the feed, using the shared workplace
            # assessment (including the explicit unknown-mode subset), instead
            # of raw stored-field SQL. Only non-remote modes form the local
            # population; remote rows stay in the remote path.
            local_in_area = 0
            local_in_area_mode_unknown = 0
            local_outside = 0
            local_unresolved = 0
            for vacancy, pairs, vac_avail in projected:
                if vacancy.id in excluded:
                    # M09: withheld vacancy — no availability or local counts.
                    continue
                by_availability[vac_avail.state.value] = (
                    by_availability.get(vac_avail.state.value, 0) + 1
                )
                if not vac_avail.discoverable:
                    continue
                discoverable += 1
                presented = qualifying_pairs(pairs)
                if not presented:
                    continue
                projection = resolve_projection([o for o, _ in presented])
                if projection.work_mode == WorkMode.REMOTE:
                    continue
                verdict = workplace_of(projection).verdict
                if verdict == "in_area":
                    if projection.work_mode == WorkMode.UNKNOWN:
                        local_in_area_mode_unknown += 1
                    else:
                        local_in_area += 1
                elif verdict == "outside_area":
                    local_outside += 1
                else:
                    local_unresolved += 1
            return CatalogSummary(
                total_vacancies=total_vacancies,
                total_occurrences=total_occurrences,
                by_work_mode=by_work_mode,
                by_eligibility=by_eligibility,
                by_source=by_source,
                area_municipalities=list(area_municipalities),
                local_discoverable_in_area=local_in_area,
                local_discoverable_in_area_mode_unknown=local_in_area_mode_unknown,
                local_discoverable_outside_area=local_outside,
                local_discoverable_unresolved=local_unresolved,
                by_availability=by_availability,
                discoverable_vacancies=discoverable,
                availability_now=current,
            )

    def _resolve_alias(session: Session, alias: VacancyAlias) -> Vacancy | None:
        """Resolve an absorbed handle (ADR 0004): an ambiguous (review-needed)
        alias never resolves, even if its recorded anchor survives — conflicting
        legacy claims must produce an explicit review-needed result, not an
        arbitrary redirect. Otherwise follow the anchor occurrence when it
        survives, then the recorded current handle; a content-free result stays
        explicit."""
        if alias.state == "review_needed":
            return None
        if alias.anchor_occurrence_id is not None:
            anchor = session.get(SourceOccurrence, alias.anchor_occurrence_id)
            if anchor is not None:
                return session.get(
                    Vacancy, anchor.vacancy_id, options=[selectinload(Vacancy.occurrences)]
                )
        if alias.current_vacancy_id is not None:
            return session.get(
                Vacancy, alias.current_vacancy_id, options=[selectinload(Vacancy.occurrences)]
            )
        return None

    @app.get("/jobs/{job_id}", response_model=Job)
    def get_job(
        job_id: int,
        order: OrderName = Query(
            default="newest",
            description=(
                "M06A opt-in: 'relevance' also attaches the read-time relevance "
                "explanation to this vacancy (never persisted)"
            ),
        ),
        availability: AvailabilityMode = Query(
            default="discoverable",
            description=(
                "M06A.1: carry the list's availability scope so the detail "
                "explanation is computed over the SAME population as the list it "
                "was opened from: 'discoverable' (default) = the qualifying "
                "discovery projection; 'inspect' = all retention-visible "
                "occurrences (labelled scope 'inspect')"
            ),
        ),
        presentation: PresentationName | None = Query(
            default=None,
            description=(
                "M05A opt-in detail presentation. Omitted keeps the legacy detail "
                "inspection contract (all retention-visible occurrences, headline "
                "resolved from them). 'list' reproduces the LIST row at this clock: "
                "the headline, dates, source actions, geography, workplace verdict "
                "and ranking all use the same qualifying projection as the list "
                "('discoverable') or the full retention-visible projection when "
                "availability=inspect; a row that no longer qualifies for the "
                "discovery feed answers 409 with an explicit retained-inspection "
                "path. 'inspect' is the explicit inspection presentation: all "
                "retention-visible evidence, labelled with its scope and "
                "availability. Aliases and content-free handles stay resolvable "
                "in every presentation."
            ),
        ),
    ) -> Job:
        from roleradar.catalog.service import resolve_projection

        current = now()
        with snapshot() as session:
            vacancy = session.get(Vacancy, job_id, options=[selectinload(Vacancy.occurrences)])
            resolved_from: int | None = None
            if vacancy is None:
                # Old detail IDs stay resolvable as aliases where unambiguous.
                alias = session.get(VacancyAlias, job_id)
                if alias is None:
                    raise HTTPException(status_code=404, detail=f"unknown job id: {job_id}")
                vacancy = _resolve_alias(session, alias)
                if vacancy is None:
                    raise HTTPException(
                        status_code=404,
                        detail=(
                            f"job id {job_id} is an absorbed handle that is ambiguous or "
                            "content-free and cannot be resolved without review"
                        ),
                    )
                resolved_from = job_id
            # Detail is the inspection surface: every retention-visible
            # occurrence is shown, labelled with its availability.
            restricted = restricted_sources(session, sources)
            excluded = excluded_ids(session)
            # M09: a handle resolving to a withheld vacancy (directly or via an
            # alias) answers exactly like an unknown id — no content, no
            # resolved_from, no basis.
            if vacancy.id in excluded:
                raise HTTPException(status_code=404, detail=f"unknown job id: {job_id}")
            visible = [o for o in vacancy.occurrences if visible_occurrence(o, current, restricted)]
            pairs = [
                (o, occurrence_availability(o, current, settings_for(o.source_key)))
                for o in visible
            ]
            closure_rows = (
                session.execute(
                    select(VacancyClosureFact).where(VacancyClosureFact.vacancy_id == vacancy.id)
                )
                .scalars()
                .all()
            )
            vac_avail = vacancy_availability(
                pairs,
                now=current,
                closure_facts=list(closure_rows),
            )
            content_free = vacancy.state == VacancyState.CONTENT_FREE or not pairs
            # M05A: presentation selection. The default (None) keeps the legacy
            # inspection contract: the response is built from every
            # retention-visible occurrence. 'list' scopes the response to the
            # SAME projection selection the list used; 'inspect' is the explicit
            # inspection presentation (all retention-visible evidence).
            presented = pairs
            if presentation == "list" and not content_free and availability == "discoverable":
                qualifying = qualifying_pairs(pairs)
                if not qualifying or not vac_avail.discoverable:
                    # A list row that no longer qualifies: clear
                    # unavailable-to-discovery state with an explicit
                    # retained-inspection path (the evidence stays lawful and
                    # inspectable).
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "error": "not_in_discovery_feed",
                            "message": (
                                "This vacancy is not in the current discovery feed at "
                                "this clock (no qualifying occurrence). Retained "
                                "evidence may still be inspectable."
                            ),
                            "inspect_path": f"/jobs/{job_id}?availability=inspect",
                            "inspect_note": (
                                "Open with availability=inspect (presentation=inspect) "
                                "to see the retained evidence labelled with its scope "
                                "and availability."
                            ),
                        },
                    )
                presented = qualifying
            relevance: RelevanceOut | None = None
            if order == "relevance":
                # M06A.1/M05A: at the same snapshot the list and this detail
                # explanation must agree, even when a stale higher-authority
                # occurrence is visible in inspection. The caller carries the
                # list's availability scope and presentation: 'inspect' (or an
                # inspection list with availability=inspect) assesses the full
                # retention-visible projection — the SAME projection the
                # headline and workplace resolve from — also when availability
                # is omitted; 'discoverable' with presentation=list assesses
                # the QUALIFYING projection, so opening a discovery row never
                # changes its explanation. Content-free handles carry no
                # ranking explanation at all.
                qualifying = qualifying_pairs(pairs)
                if content_free:
                    relevance = None
                elif presentation == "inspect" or availability == "inspect":
                    projection = resolve_projection([o for o, _ in pairs])
                    relevance = to_relevance_out(assess(vacancy.id, projection), scope="inspect")
                elif presentation == "list" and availability == "discoverable":
                    projection = resolve_projection([o for o, _ in presented])
                    relevance = to_relevance_out(
                        assess(vacancy.id, projection), scope="discoverable"
                    )
                elif qualifying and vac_avail.discoverable:
                    projection = resolve_projection([o for o, _ in qualifying])
                    relevance = to_relevance_out(
                        assess(vacancy.id, projection), scope="discoverable"
                    )
                else:
                    projection = resolve_projection([o for o, _ in pairs])
                    relevance = to_relevance_out(assess(vacancy.id, projection), scope="inspect")
            # M07A (ADR 0008): personal state of the resolved group, plus an
            # action basis bound to the EXACT requested handle (including when
            # this detail resolved an alias). Dismissed vacancies stay directly
            # accessible here with their decision shown; content-free or
            # ambiguous handles keep the existing catalog contract (no basis —
            # they are managed through Review).
            personal_state: str | None = None
            action_basis: str | None = None
            if writer is not None and vacancy.state == VacancyState.ACTIVE:
                review_resolutions = resolve_all(session, current, restricted, excluded=excluded)
                review_groups = group_resolutions(review_resolutions)
                personal_state = review_groups.state_of(vacancy.id) or "unreviewed"
                action_basis = writer.issue_vacancy_basis(
                    session, job_id, current, resolutions=review_resolutions, excluded=excluded
                )
            return to_job(
                vacancy,
                presented,
                vac_avail,
                current=current,
                resolved_from=resolved_from,
                relevance=relevance,
                personal_state=personal_state,
                action_basis=action_basis,
            )

    # ------------------------------------------------------------------
    # M07A personal vacancy review (ADR 0008). Reads project decisions at one
    # clock/snapshot; mutations go through the locked ReviewWriter with a
    # server-issued basis or undo receipt. Zero provider requests.
    # ------------------------------------------------------------------

    def _review_job(
        session: Session, vacancy: Vacancy, current: datetime, restricted: frozenset[str]
    ) -> Job:
        """Retained inspection presentation of one resolved Review row: all
        retention-visible occurrences, with attribute provenance and the
        existing availability/link projection shared with /jobs and detail."""
        visible = [o for o in vacancy.occurrences if visible_occurrence(o, current, restricted)]
        pairs = [
            (o, occurrence_availability(o, current, settings_for(o.source_key))) for o in visible
        ]
        closure_rows = (
            session.execute(
                select(VacancyClosureFact).where(VacancyClosureFact.vacancy_id == vacancy.id)
            )
            .scalars()
            .all()
        )
        vac_avail = vacancy_availability(pairs, now=current, closure_facts=list(closure_rows))
        return to_job(vacancy, pairs, vac_avail, current=current)

    @app.get("/review", response_model=ReviewList)
    def list_review(
        tab: ReviewTab = Query(
            default="saved",
            description=(
                "M07A Review tab: 'saved' (default) | 'dismissed' | 'conflicts'. Saved and "
                "Dismissed include non-discoverable rows and reference-only decisions; Conflicts "
                "shows one entry per canonical group whose decisions disagree."
            ),
        ),
        limit: int = Query(default=25, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
    ) -> ReviewList:
        current = now()
        with snapshot() as session:
            restricted = restricted_sources(session, sources)
            # M09: withheld groups resolve as content-free EXCLUDED references
            # (unlinked): rendered without catalog content and without a basis.
            excluded = excluded_ids(session)
            resolutions = resolve_all(session, current, restricted, excluded=excluded)
            groups = group_resolutions(resolutions)
            counts = ReviewCounts(**groups.counts())
            # Row key: (latest contributing decision time, kind, id) — sorted
            # by decision time descending with a stable unique tie-breaker.
            rows: list[tuple[datetime, str, int, ReviewVacancyRow | ReviewReferenceRow]] = []

            def add_vacancy_row(vid: int, decs: list[ResolvedDecision]) -> None:
                vacancy = decs[0].vacancy
                assert vacancy is not None
                state = groups.state_of(vid) or "unreviewed"
                latest = max(d.decided_at for d in decs)
                conflict: ReviewConflictOut | None = None
                if state == "conflict":
                    by_state: dict[str, list[datetime]] = {}
                    for d in decs:
                        by_state.setdefault(d.state, []).append(d.decided_at)
                    conflict = ReviewConflictOut(
                        states=sorted(by_state),
                        decided_at=sorted(t for times in by_state.values() for t in times),
                    )
                basis = (
                    writer.issue_vacancy_basis(
                        session, vid, current, resolutions=resolutions, excluded=excluded
                    )
                    if writer is not None
                    else None
                )
                personal = ReviewPersonalOut(
                    state=state,
                    decision_ids=sorted(d.decision.id for d in decs),
                    decided_at=latest,
                    conflict=conflict,
                    basis=basis,
                )
                rows.append(
                    (
                        latest,
                        "vacancy",
                        vid,
                        ReviewVacancyRow(
                            kind="vacancy",
                            job=_review_job(session, vacancy, current, restricted),
                            personal=personal,
                        ),
                    )
                )

            def add_reference_row(r: ResolvedDecision) -> None:
                basis = writer.issue_decision_basis(session, r) if writer is not None else ""
                rows.append(
                    (
                        r.decided_at,
                        "reference",
                        r.decision.id,
                        ReviewReferenceRow(
                            kind="reference",
                            decision_id=r.decision.id,
                            state=r.state,
                            decided_at=r.decided_at,
                            reference=ReviewReferenceOut(
                                vacancy_id=r.decision.vacancy_id,
                                resolution=REFERENCE_LABELS[r.status],
                                reason=r.reason,
                            ),
                            basis=basis,
                        ),
                    )
                )

            if tab == "conflicts":
                for vid in sorted(groups.conflicts):
                    add_vacancy_row(vid, groups.conflicts[vid])
            else:
                for vid in sorted(groups.by_vacancy):
                    if groups.state_of(vid) == tab:
                        add_vacancy_row(vid, groups.by_vacancy[vid])
                for r in groups.unlinked:
                    if r.state == tab:
                        add_reference_row(r)
            rows.sort(key=lambda t: (-t[0].timestamp(), t[1], t[2]))
            page = rows[offset : offset + limit]
            return ReviewList(
                items=[t[3] for t in page],
                tab=tab,
                limit=limit,
                offset=offset,
                total=len(rows),
                counts=counts,
                now=current,
            )

    def _require_writer() -> ReviewWriter:
        if writer is None:
            raise HTTPException(
                status_code=503,
                detail={
                    "error": "review_unavailable",
                    "message": "the review writer is not available in this process",
                },
            )
        return writer

    @app.put("/review/vacancies/{job_id}", response_model=ReviewActionResult)
    async def put_vacancy_review(job_id: int, request: Request) -> ReviewActionResult:
        """Set a requested state on a retained vacancy with the opaque action
        basis issued by a read. `saved`/`dismissed` only on an eligible
        unreviewed vacancy; `unreviewed` clears the resolved group (including an
        explicit conflict restore)."""
        body = await _parse_review_body(request, VacancyActionRequest)
        try:
            return _require_writer().apply_vacancy_action(job_id, body.state, body.basis)
        except ReviewError as exc:
            raise _review_http_error(exc) from None

    @app.put("/review/decisions/{decision_id}", response_model=ReviewActionResult)
    async def put_decision_review(decision_id: int, request: Request) -> ReviewActionResult:
        """Clear one currently reference-only decision (`unreviewed` only). It
        cannot change an association or clear a newly resolved group."""
        body = await _parse_review_body(request, DecisionActionRequest)
        try:
            return _require_writer().apply_decision_action(decision_id, body.basis)
        except ReviewError as exc:
            raise _review_http_error(exc) from None

    @app.post("/review/undo", response_model=ReviewActionResult)
    async def post_review_undo(request: Request) -> ReviewActionResult:
        """Revert exactly the last committed review change while the opaque
        receipt and its preconditions still hold (ten-minute life, in-process
        only)."""
        body = await _parse_review_body(request, UndoRequest)
        try:
            return _require_writer().undo(body.receipt)
        except ReviewError as exc:
            raise _review_http_error(exc) from None

    @app.get("/ingestion-runs", response_model=IngestionRunList)
    def list_runs(
        source: str | None = Query(default=None, description="Filter by source key"),
        limit: int = Query(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
        offset: int = Query(default=0, ge=0),
    ) -> IngestionRunList:
        with snapshot() as session:
            # M09: runs of an excluded namespace (scope tokens, counters) are
            # derivatives of withheld content — omitted entirely, and a direct
            # filter on one answers an empty list.
            if exclusions is not None and source is not None and source in exclusions.namespaces:
                return IngestionRunList(items=[], limit=limit, offset=offset, total=0)
            stmt = select(IngestionRun)
            if exclusions is not None and exclusions.namespaces:
                stmt = stmt.where(IngestionRun.source_key.not_in(tuple(exclusions.namespaces)))
            if source is not None:
                stmt = stmt.where(IngestionRun.source_key == source)
            total = session.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
            stmt = stmt.order_by(IngestionRun.id.desc()).limit(limit).offset(offset)
            runs = session.execute(stmt).scalars().all()
            return IngestionRunList(
                items=[IngestionRunOut.model_validate(r, from_attributes=True) for r in runs],
                limit=limit,
                offset=offset,
                total=total,
            )

    def _source_health(
        session: Session, key: str, cfg: SourceConfig, current: datetime, excluded: frozenset[int]
    ) -> SourceHealth:
        runs = (
            session.execute(
                select(IngestionRun)
                .where(IngestionRun.source_key == key)
                .order_by(IngestionRun.started_at.desc(), IngestionRun.id.desc())
            )
            .scalars()
            .all()
        )
        last_run = runs[0] if runs else None
        last_success = next((r for r in runs if r.outcome is RunOutcome.COMPLETED), None)
        totals: dict[str, int] = {}
        for run in runs:
            if run.outcome is not None:
                totals[run.outcome.value] = totals.get(run.outcome.value, 0) + 1
        inventory = select(
            func.count(SourceOccurrence.id),
            func.count(func.distinct(SourceOccurrence.vacancy_id)),
            func.max(SourceOccurrence.last_observed_at),
        ).where(SourceOccurrence.source_key == key)
        if excluded:
            inventory = inventory.where(SourceOccurrence.vacancy_id.not_in(excluded))
        occurrence_count, vacancy_count, newest_observed = session.execute(inventory).one()
        removals = session.execute(
            select(func.count(OccurrenceRemoval.id), func.max(OccurrenceRemoval.removed_at)).where(
                OccurrenceRemoval.source_key == key
            )
        ).one()
        eligible_now, next_eligible_at = source_eligibility(session_factory, cfg, current)
        last_scope = None
        if last_run is not None and isinstance(last_run.scope, dict):
            scope_value = last_run.scope.get("scope", "default")
            last_scope = str(scope_value)
        # Recheck-due only means something when the source has a status route.
        recheck_due = (
            count_recheck_due(session, key, current, settings_for(key), excluded_vacancies=excluded)
            if settings_for(key).has_status_route
            else 0
        )
        return SourceHealth(
            key=key,
            kind=cfg.provider_kind,
            display_name=cfg.display_name,
            site_url=cfg.site_url,
            enabled=cfg.enabled,
            scopes=sorted(cfg.all_scopes()),
            min_run_interval_seconds=cfg.min_run_interval_seconds,
            min_request_interval_seconds=cfg.min_request_interval_seconds,
            max_requests_in_window=cfg.max_requests_in_window,
            request_window_seconds=cfg.request_window_seconds,
            last_run=(
                IngestionRunOut.model_validate(last_run, from_attributes=True)
                if last_run is not None
                else None
            ),
            last_success=(
                IngestionRunOut.model_validate(last_success, from_attributes=True)
                if last_success is not None
                else None
            ),
            last_scope=last_scope,
            run_totals=totals,
            occurrences=occurrence_count,
            vacancies=vacancy_count,
            newest_observed_at=newest_observed,
            freshness_seconds=(
                (current - newest_observed).total_seconds() if newest_observed else None
            ),
            next_eligible_at=next_eligible_at,
            eligible_now=eligible_now,
            retention=SourceRetention(
                remove_expired=cfg.retention.remove_expired,
                removals=removals[0],
                last_removal_at=removals[1],
            ),
            recheck_due=recheck_due,
        )

    @app.get("/sources", response_model=SourceHealthList)
    def list_sources() -> SourceHealthList:
        current = now()
        with snapshot() as session:
            # M09: excluded sources (health, counts, scopes) are derivatives of
            # withheld content — omitted from the list.
            excluded = excluded_ids(session)
            items = [
                _source_health(session, key, cfg, current, excluded)
                for key, cfg in sorted(sources.items())
                if exclusions is None or key not in exclusions.namespaces
            ]
            return SourceHealthList(items=items, now=current)

    @app.get("/sources/{source_key}", response_model=SourceHealth)
    def get_source(source_key: str) -> SourceHealth:
        cfg = sources.get(source_key)
        if cfg is None or (exclusions is not None and source_key in exclusions.namespaces):
            # M09: an excluded source answers like an unknown one (404).
            raise HTTPException(status_code=404, detail=f"unknown source: {source_key}")
        current = now()
        with snapshot() as session:
            return _source_health(session, source_key, cfg, current, excluded_ids(session))

    # ------------------------------------------------------------------
    # M04E mode-C live lookup (ADR 0007 C): one explicit action per click.
    # Never triggered by page load, filter changes or background refresh —
    # only this POST dispatches, and only for reviewed allowlisted boards.
    # ------------------------------------------------------------------
    if live_service is not None:

        @app.get("/live/boards", response_model=LiveBoardList)
        def live_boards(response: Response) -> LiveBoardList:
            """Server-resolved list configuration: the reviewed allowlisted
            boards (one board per click). Read-only, zero provider requests."""
            _no_store(response)
            return LiveBoardList(
                items=[
                    LiveBoardOut(key=b.key, display_name=b.display_name, site_url=b.site_url)
                    for b in live_service.boards()
                ]
            )

        @app.post("/live/lookup", response_model=LiveLookupResult)
        def live_lookup(
            payload: LiveLookupRequest, request: Request, response: Response
        ) -> LiveLookupResult:
            """One bounded live lookup for one allowlisted board.

            The body carries only a source key (never a URL); the endpoint is
            resolved server-side from registry-validated config. The response
            is transient (`no-store`): results stay in the client's component
            state only and are never persisted, cached or logged with content.
            """
            _no_store(response)
            _require_write_origin(request)
            try:
                outcome = live_service.lookup(payload.source)
            except UnknownLiveSourceError as exc:
                raise HTTPException(
                    status_code=404, detail=_live_source_error_detail(exc, status=404)
                ) from None
            except LiveSourceNotAllowedError as exc:
                # Unapproved board (e.g. SEB): rejected BEFORE network dispatch.
                raise HTTPException(
                    status_code=403, detail=_live_source_error_detail(exc, status=403)
                ) from None
            # M06A.1: transient deterministic assessment of the accepted rows
            # at the API presentation boundary (after provider validation and
            # filtering). In-memory ordinals from the normalized response
            # order are the row keys and final tie-break — no canonical IDs,
            # no persistence, no extra provider requests.
            live_cfg = sources.get(outcome.source_key)
            assessed = assess_live_rows(
                outcome.items,
                source_key=outcome.source_key,
                provider_kind=(
                    live_cfg.provider_kind if live_cfg is not None else outcome.source_key
                ),
                profile=ranking_profile,
                area_municipalities=area_municipalities,
            )
            by_ordinal = {a.ordinal: a.assessment for a in assessed}
            return LiveLookupResult(
                status=outcome.status,  # type: ignore[arg-type]
                source=ProviderCredit(
                    key=outcome.source_key, name=outcome.source_name, url=outcome.source_url
                ),
                looked_up_at=outcome.looked_up_at,
                items=[
                    LiveLookupItem(
                        title=item.title,
                        employer_label=item.employer_label,
                        location_text=item.location_text,
                        geography_text=item.geography_text,
                        work_mode=item.work_mode,
                        employment_type=item.employment_type,
                        listing_url=item.listing_url,
                        apply_url=item.apply_url,
                        ordinal=ordinal,
                        relevance=(
                            to_relevance_out(by_ordinal[ordinal], scope="live")
                            if ordinal in by_ordinal
                            else None
                        ),
                    )
                    for ordinal, item in enumerate(outcome.items)
                ],
                rows_returned=outcome.rows_returned,
                rejected_count=outcome.rejected_count,
                bounded=outcome.bounded,
                error_kind=outcome.error_kind,
                retry_after_seconds=outcome.retry_after_seconds,
                dispatched=outcome.dispatched,
                accounted_attempts=outcome.accounted_attempts,
                http_requests=outcome.http_requests,
                tool_calls=outcome.tool_calls,
                embargo_persistence=outcome.embargo_persistence,
            )

        # --------------------------------------------------------------
        # M04F Careers Denmark live search (ADR 0007 C): one explicit,
        # user-initiated search POST per submission for reviewed search
        # sources only. Never triggered by page load, filter changes or
        # background refresh; the query leaves only with this action.
        # --------------------------------------------------------------

        @app.get("/live/search-sources", response_model=LiveSearchSourceList)
        def live_search_sources(response: Response) -> LiveSearchSourceList:
            """Server-resolved search allowlist (read-only, zero requests)."""
            _no_store(response)
            return LiveSearchSourceList(
                items=[
                    LiveSearchSourceOut(key=s.key, display_name=s.display_name, site_url=s.site_url)
                    for s in live_service.search_sources()
                ]
            )

        @app.post("/live/search", response_model=LiveSearchResult)
        def live_search(
            payload: LiveSearchRequest, request: Request, response: Response
        ) -> LiveSearchResult:
            """One bounded live search for one allowlisted search source.

            The body carries only a source key (never a URL); the endpoint is
            the exact pinned, config-validated URL resolved server-side. The
            response is transient (`no-store`): results stay in the client's
            component state only and are never persisted, cached or logged
            with content — queries, cursors, results and session IDs never
            leave memory."""
            _no_store(response)
            _require_write_origin(request)
            try:
                outcome = live_service.search(
                    payload.source, query=payload.query, area=payload.area, pages=payload.pages
                )
            except UnknownLiveSourceError as exc:
                raise HTTPException(
                    status_code=404, detail=_live_source_error_detail(exc, status=404)
                ) from None
            except LiveSourceNotAllowedError as exc:
                # Unapproved source: rejected BEFORE network dispatch.
                raise HTTPException(
                    status_code=403, detail=_live_source_error_detail(exc, status=403)
                ) from None
            except LiveSearchValidationError as exc:
                # Static, sanitized message (never echoes the query term).
                raise HTTPException(status_code=422, detail=str(exc)) from None
            # M06A.1: same transient assessment for the search result set;
            # ordinals follow the normalized response order across accepted
            # MCP pages. Zero extra provider requests, nothing persisted.
            live_cfg = sources.get(outcome.source_key)
            assessed = assess_live_rows(
                outcome.items,
                source_key=outcome.source_key,
                provider_kind=(
                    live_cfg.provider_kind if live_cfg is not None else outcome.source_key
                ),
                profile=ranking_profile,
                area_municipalities=area_municipalities,
            )
            by_ordinal = {a.ordinal: a.assessment for a in assessed}
            return LiveSearchResult(
                status=outcome.status,  # type: ignore[arg-type]
                source=ProviderCredit(
                    key=outcome.source_key, name=outcome.source_name, url=outcome.source_url
                ),
                looked_up_at=outcome.looked_up_at,
                items=[
                    LiveSearchItem(
                        title=item.title,
                        employer_label=item.employer_label,
                        upstream_source=item.upstream_source,
                        location_text=item.location_text,
                        work_mode=item.work_mode,
                        employment_type=item.employment_type,
                        published_at=item.published_at,
                        listing_url=item.listing_url,
                        apply_url=item.apply_url,
                        area_label=item.area_label,
                        ordinal=ordinal,
                        relevance=(
                            to_relevance_out(by_ordinal[ordinal], scope="live")
                            if ordinal in by_ordinal
                            else None
                        ),
                    )
                    for ordinal, item in enumerate(outcome.items)
                ],
                raw_rows=outcome.raw_rows,
                rows_returned=outcome.rows_returned,
                rejected_count=outcome.rejected_count,
                duplicate_count=outcome.duplicate_count,
                filtered_count=outcome.filtered_count,
                pages_fetched=outcome.pages_fetched,
                capped=outcome.capped,
                later_page_failed=outcome.later_page_failed,
                stop_reason=outcome.stop_reason,
                error_kind=outcome.error_kind,
                retry_after_seconds=outcome.retry_after_seconds,
                accounted_attempts=outcome.accounted_attempts,
                http_requests=outcome.http_requests,
                tool_calls=outcome.tool_calls,
                dispatched=outcome.dispatched,
                embargo_persistence=outcome.embargo_persistence,
            )

    if static_dir is not None and static_dir.is_dir():
        build = static_dir

        @app.get("/manifest.webmanifest", include_in_schema=False)
        def serve_manifest() -> Response:
            path = build / "manifest.webmanifest"
            if not path.is_file():
                raise HTTPException(status_code=404, detail="manifest not found")
            return FileResponse(
                path, media_type="application/manifest+json", headers={"Cache-Control": "no-cache"}
            )

        @app.get("/", include_in_schema=False)
        @app.get("/index.html", include_in_schema=False)
        def serve_index() -> Response:
            path = build / "index.html"
            if not path.is_file():
                raise HTTPException(status_code=404, detail="index.html not found")
            mode = "tailscale-serve" if deployment is not None else "local"
            shell = (
                path.read_text(encoding="utf-8")
                .replace("{{ROLERADAR_RELEASE}}", escape(release_id))
                .replace("{{ROLERADAR_DEPLOYMENT}}", mode)
            )
            return HTMLResponse(shell, headers={"Cache-Control": "no-store, max-age=0"})

        app.mount("/", StaticFiles(directory=build, html=True), name="ui")

    return app
