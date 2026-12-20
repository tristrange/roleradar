"""M04E mode-C live lookup service (ADR 0007 C, docs/milestones/04e brief).

One narrow, explicitly user-initiated loopback action per click, for the
reviewed allowlist only (`[live_lookup].allow`, validated at config load):

- **Bounded dispatch.** One list-page attempt per click (position None,
  at most `page_limit` rows inside the adapter's own caps — 100 rows / 3 MB
  decoded payload), no terminal request, no detail fetch, no retry, and a
  hard end-to-end cap of `dispatch_timeout_seconds` (10 s pilot default) via
  a remaining-budget hook on the provider's pacing gate plus a shrunk client
  timeout. A capped (full) page is reported as `bounded`; a short page never
  certifies complete traversal.
- **Shared accounting boundary.** The lookup runs under the same PostgreSQL
  writer lock as ingestion and installs the same persistent request-ledger
  pacing hooks (source interval/window plus the shared request group, e.g.
  `lever-postings-api` across both Lever boards and both API hosts), so one
  concurrent dispatch is allowed across clients and ingestion, repeated
  clicks share the source and group limits, and each DISPATCHED attempt —
  success or failure — is charged exactly once (the gate records just before
  sending). Cooldowns return promptly with ZERO dispatch and a sanitized
  retry time. A ledger/pacing database failure is a CLOSED GATE: the lookup
  is refused with a sanitized kind, never dispatched blind.
- **Provider-enforced embargo (M04F: restart-safe when durable storage works).**
  A 429 with a valid `Retry-After` (seconds or HTTP-date) sets an embargo on
  the scope (shared request-group name, else host, else source key), shared
  across every board or source of that scope. The embargo is persisted in
  `live_embargoes` as ONLY the scope key and the absolute UTC expiry — so an
  app restart cannot reopen it — and is checked under the same writer lock on
  every path sharing the scope (board lookup, Careers Denmark search,
  ingestion preflight, `probe-mcp`). Recording preserves the latest active
  expiry; store failures fail closed. Durability ladder (see
  `roleradar/ingestion/embargo.py`): a successful database write is restart-
  safe ("durable"); a failed database write falls back to a fail-closed
  recovery marker on disk (still restart-safe, "recovery_marker", flushed
  into the DB on later locked paths); if BOTH durable mechanisms fail, the
  embargo is held in process memory only (fail closed for this runtime) and
  the outcome reports `embargo_persistence="unresolved"` — an operational
  failure requiring intervention that is NOT restart-safe and is never
  claimed as such. An unreadable recovery marker is quarantined, never
  discarded, and fails every scope closed (`embargo_recovery_unreadable`)
  until resolved. Later clicks within an active embargo return cooldown with
  zero dispatch. No response strings or IDs are persisted for pacing; only the
  allowlisted `provider_requests` rows (source, host, group, time) and the
  sanitized embargo row are retained.
- **Nothing durable about content.** No ingestion run record, no catalog
  mutation, no identity evidence, no cache, no browser storage, no logs with
  provider content/IDs/queries/exceptions: the page is parsed by the existing
  adapter and normalized IN MEMORY only (`normalize_page`). Live results keep
  their own short-lived view identity and never acquire a canonical vacancy
  handle. Only validated, actionable original HTTPS posting/apply links
  (strictly typed under the board's posting-host profile, matching tenant and
  posting UUID) are offered; untyped or external URLs are not offered.
- **Refusals before dispatch.** Unknown source keys and non-allowlisted
  boards (e.g. SEB) are rejected before any network dispatch; the caller
  supplies only a source key — URLs are resolved server-side from the
  registry-validated config (base_url origin + registered tenant), so
  caller-supplied URLs, cross-origin dispatch and unapproved redirects are
  impossible (the adapter also refuses to follow redirects). The configured
  board is additionally validated against its DURABLE board binding (read-only
  `verify_board_bindings`, ADR 0006) before dispatch: a conflicting namespace
  is rejected with zero requests, and a transient lookup never creates or
  modifies board bindings.
- **Sanitized refusals vs accounted attempts.** Every outcome carries a
  `dispatched` COMPATIBILITY flag meaning exactly "at least one physical
  attempt was ACCOUNTED for (charged to the shared request ledger)" — the
  flag is read from the adapter's PUBLIC accounting contract
  (`provider_accounting(...).last_attempt_recorded()`), never from private
  `_gate` state and never inferred from the exception type, and an adapter
  without accounting reports zero accounted attempts (no assumed charge). So
  a `RunBudgetExceededError` raised during pacing (budget consumed before
  recording/sending) is correctly a refusal with zero dispatch. Accounted
  attempts are reported SEPARATELY from logical tool calls (MCP
  `search_jobs` invocations) and from observed HTTP requests (physical
  requests seen at the transport) via `accounted_attempts` / `tool_calls` /
  `http_requests`. Preflight pacing reads (`pacing_wait`) are inside the same
  closed-gate handling as the dispatch itself: a ledger failure at any point
  returns a sanitized `accounting_unavailable` with zero dispatch.
- **M04F Careers Denmark search (`search()`).** A source-specific search
  action beside the board action, for the server-approved `careersdenmark`
  source and its exact pinned endpoint only: a trimmed 1-120 character
  Danish/English keyword term, an area choice and a one- or two-page limit,
  sent only on Search. The SDK session is initialized once per action and
  `search_jobs` is called directly (no tool discovery, details, filter
  refresh, prefetch or retry); a valid opaque `next_cursor` is followed only
  within the action with the same arguments, stopping at exhaustion, an
  empty page, a malformed/repeated cursor, a repeated page or a bound, with
  in-memory dedupe by provider namespace + ID. Physical traffic is bounded
  at the transport (POST-only to the pinned endpoint, no redirects, no
  background GET/DELETE, ≤4 HTTP attempts, 3 MiB aggregate decoded cap, the
  action deadline, 2 s spacing and the shared host quota of ≤2,000 attempts
  per rolling 24 h). Outcomes distinguish genuinely empty (validated response
  with zero raw postings) from all-rejected, partial and locally filtered
  results; a later-page failure keeps the earlier pages as an explicit
  partial outcome with a sanitized reason and never requests further pages.
  `original_url` is preserved as the validated original LISTING link only
  (safe public HTTPS, non-aggregator, non-generic, public host); `apply_url`
  stays absent unless separate supported application-link evidence exists,
  and listing URLs are never fetched to establish link liveness. Results are
  transient and in-memory only.
"""

from __future__ import annotations

import ipaddress
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import httpx2
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from roleradar.catalog.planner import MatchingConfig
from roleradar.config import (
    Config,
    HttpBudgets,
    LiveLookupSettings,
    RequestGroup,
    SourceConfig,
    embargo_marker_dir,
    matching_config,
)
from roleradar.domain import (
    FetchError,
    InvalidResponseError,
    ObservationPage,
    PermanentRequestError,
    RunBudgetExceededError,
    SearchScope,
    ThrottledError,
    TransportError,
    WorkMode,
)
from roleradar.ingestion.embargo import (
    EmbargoPersistence,
    EmbargoRecoveryUnreadableError,
    EmbargoStorageError,
    EmbargoStore,
    embargo_scope,
)
from roleradar.ingestion.ledger import RequestLedger, host_of_url
from roleradar.ingestion.lock import InfrastructureError, IngestionLock, LockBusyError
from roleradar.live.geo import (
    area_match,
    danish_evidence,
    workplace_excludes_denmark,
)
from roleradar.live.mcp import McpLiveBoundary
from roleradar.providers.base import (
    Provider,
    build_provider,
    install_pacing_hooks,
    is_http_url,
    pacing_wait,
    provider_accounting,
)
from roleradar.providers.careersdenmark import (
    AREA_REGION,
    LIVE_MAX_PAGES,
    LIVE_MAX_ROWS,
    LIVE_PAGE_ROWS,
    CareersdenmarkProvider,
    McpTransportAccounting,
)
from roleradar.registry import (
    VENDOR_PROFILES,
    BoardEntry,
    BoardRef,
    BoardRegistry,
    parse_posting_url,
    verify_board_bindings,
)

__all__ = [
    "LiveBoardView",
    "LiveItem",
    "LiveLookupOutcome",
    "LiveLookupService",
    "LiveSearchItem",
    "LiveSearchOutcome",
    "LiveSearchValidationError",
    "LiveSourceNotAllowedError",
    "UnknownLiveSourceError",
    "build_live_lookup_service",
    "normalize_page",
]

SleepFn = Callable[[float], None]
MonotonicFn = Callable[[], float]
NowFn = Callable[[], datetime]


class UnknownLiveSourceError(Exception):
    """The requested source key is not configured. Zero requests are made."""


class LiveSourceNotAllowedError(Exception):
    """The source is configured but not on the reviewed live allowlist.

    Rejected BEFORE any network dispatch (SEB and any unapproved board).
    """


@dataclass(frozen=True)
class LiveBoardView:
    """Server-resolved allowlisted board for the UI control (one per click)."""

    key: str
    display_name: str
    site_url: str


@dataclass(frozen=True)
class LiveItem:
    """One transient, in-memory normalized live result row.

    Same display fields as the catalog read projection (so a future
    deterministic ranking can reuse this normalization where permitted),
    but no provider external ID, no durable identity, and only validated
    original links. Never persisted anywhere.
    """

    title: str
    employer_label: str | None
    location_text: str | None
    geography_text: str | None
    work_mode: WorkMode
    employment_type: str | None
    listing_url: str | None
    apply_url: str | None


@dataclass(frozen=True)
class LiveLookupOutcome:
    """One board-lookup outcome. `status` is one of:

    - "ok"          — a page was fetched with at least one accepted row
                      (rejections are counted separately in `rejected_count`)
    - "empty"       — a VALIDATED provider response with ZERO RAW postings
    - "all_rejected" — raw rows were returned but every row was rejected
    - "error"       — sanitized `error_kind` (never messages/payloads/IDs)
    - "cooldown"    — pacing or a provider embargo: zero dispatch,
                      `retry_after_seconds` is a sanitized retry time
    - "busy"        — another writer (lookup or ingestion) holds the lock

    `dispatched` is a COMPATIBILITY flag meaning exactly "at least one
    physical attempt was ACCOUNTED for": False for every outcome that sent
    zero requests (cooldown, busy, and the error kinds
    `accounting_unavailable` / `binding_conflict`, plus any failure raised
    before the accounting boundary recorded the attempt), True when the page
    attempt was actually sent and charged to the shared request ledger
    exactly once (success, empty, all_rejected, and accounted failure kinds).
    The flag is read from the adapter's PUBLIC accounting contract — never
    inferred from the exception type. Accounted attempts are also reported
    as `accounted_attempts`, separately from observed `http_requests` and
    logical `tool_calls` (M04F request-accounting terminology).
    """

    status: str
    source_key: str
    source_name: str
    source_url: str
    looked_up_at: datetime | None
    items: tuple[LiveItem, ...]
    rows_returned: int
    rejected_count: int
    bounded: bool
    error_kind: str | None
    retry_after_seconds: float | None
    dispatched: bool = False
    accounted_attempts: int = 0
    http_requests: int = 0
    tool_calls: int = 0
    # How a recorded provider embargo was persisted — see EmbargoPersistence;
    # None when no embargo was recorded.
    embargo_persistence: EmbargoPersistence | None = None


class LiveSearchValidationError(ValueError):
    """The search request failed validation; nothing is dispatched (422)."""


# Search areas accepted by the dashboard form.
SEARCH_AREAS = ("copenhagen", "denmark")
QUERY_MIN = 1
QUERY_MAX = 120


@dataclass(frozen=True)
class LiveSearchItem:
    """One transient, in-memory normalized live search row.

    Allowed display fields only (title, employer + upstream source credit,
    observed workplace, explicit employment type when present, upstream
    posting date) plus only validated actionable original HTTPS listing
    links. Work mode, Denmark eligibility and seniority have no documented
    search-result evidence and stay unknown. Never persisted anywhere."""

    title: str
    employer_label: str | None
    upstream_source: str | None
    location_text: str | None
    work_mode: WorkMode
    employment_type: str | None
    published_at: datetime | None
    listing_url: str | None
    apply_url: str | None
    # "area" (municipality match) | "denmark" (explicit Danish evidence) |
    # "unresolved" (no recognized workplace evidence — labelled, kept)
    area_label: str


@dataclass(frozen=True)
class LiveSearchOutcome:
    """One Careers Denmark search outcome. `status` is one of:

    - "ok"             — accepted rows, none rejected/duplicated/filtered
    - "partial"        — accepted rows plus rejected/duplicate/filtered rows
                         OR a later page failed after earlier pages were
                         accepted (previously accepted rows are kept)
    - "empty"          — a VALIDATED provider response with ZERO RAW postings
    - "all_rejected"   — raw rows were returned but every row was rejected
    - "filtered_empty" — rows were accepted but the owner's local area filter
                         (or explicit-mismatch exclusion) displayed none
    - "error"          — sanitized `error_kind`
    - "cooldown"       — pacing or provider embargo; zero dispatch
    - "busy"           — another writer holds the shared lock

    `dispatched` is the compatibility flag "at least one physical attempt was
    accounted for"; `accounted_attempts` (ledger-charged physical attempts),
    `tool_calls` (logical `search_jobs` invocations) and `http_requests`
    (physical requests observed at the transport) are reported separately.
    """

    status: str
    source_key: str
    source_name: str
    source_url: str
    looked_up_at: datetime | None
    items: tuple[LiveSearchItem, ...]
    raw_rows: int
    rows_returned: int
    rejected_count: int
    duplicate_count: int
    filtered_count: int
    pages_fetched: int
    capped: bool
    later_page_failed: bool
    stop_reason: str | None
    error_kind: str | None
    retry_after_seconds: float | None
    accounted_attempts: int
    tool_calls: int
    http_requests: int
    dispatched: bool = False
    # Persistence of a recorded provider embargo — see LiveLookupOutcome.
    embargo_persistence: EmbargoPersistence | None = None


def normalize_page(
    page: ObservationPage, *, link_ok: Callable[[str | None, str], str | None]
) -> tuple[LiveItem, ...]:
    """Transient in-memory normalization of one accepted page.

    Maps the adapter's allowed-field observations into the live item shape
    (title, employer label, observed workplace + geography evidence, work
    mode, explicit commitment) and keeps only links that `link_ok` validates
    as actionable original posting/apply URLs. Descriptions and personal
    fields were already discarded at the adapter mapping boundary. The result
    lives only in the caller's memory (component state); nothing here is
    persisted, logged or cached.
    """
    return tuple(
        LiveItem(
            title=obs.title,
            employer_label=obs.employer_label,
            location_text=obs.location_text,
            geography_text=obs.geography_text,
            work_mode=obs.work_mode,
            employment_type=obs.employment_type,
            listing_url=link_ok(obs.listing_url, obs.external_id),
            apply_url=link_ok(obs.apply_url, obs.external_id),
        )
        for obs in page.observations
    )


def _groups_for_host(
    request_groups: tuple[RequestGroup, ...], host: str | None
) -> tuple[tuple[str, int, float, float], ...]:
    """Configured shared request groups containing `host`, as gate tuples."""
    if not host:
        return ()
    wanted = host.lower()
    return tuple(
        (g.name, g.max_requests_in_window, g.request_window_seconds, g.min_request_interval_seconds)
        for g in request_groups
        if wanted in {h.lower() for h in g.hosts}
    )


# Local hostnames that never identify a public employer site.
_LOCAL_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa", ".lan")


def _is_public_host(hostname: str) -> bool:
    """True only for a host that can be a public employer site: not a local
    name and, when it is an IP literal, globally routable (never loopback,
    private, link-local, reserved, multicast or unspecified)."""
    host = hostname.lower().rstrip(".")
    if host == "localhost" or host.endswith(_LOCAL_HOST_SUFFIXES):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return True  # a DNS name, not an IP literal
    return bool(
        ip.is_global and not ip.is_multicast and not ip.is_reserved and not ip.is_unspecified
    )


# Path segments that make up a generic career-page URL rather than a specific
# listing (compared lowercase, ignoring case and a trailing slash).
_GENERIC_CAREER_SEGMENTS = frozenset(
    {
        "careers",
        "jobs",
        "job",
        "opportunities",
        "vacancies",
        "vacatures",
        "stillinger",
        "openings",
        "positions",
        "en",
        "da",
        "dk",
    }
)


def _is_generic_career_path(path: str) -> bool:
    """True when the path is a bare career-page root (or only language/section
    segments), not a specific posting path like `/jobs/123`."""
    segments = [s for s in path.lower().strip("/").split("/") if s]
    if not segments:
        return True
    return all(s in _GENERIC_CAREER_SEGMENTS for s in segments)


class LiveLookupService:
    def __init__(
        self,
        engine: Engine,
        *,
        sources: Mapping[str, SourceConfig],
        registry: BoardRegistry,
        matching: MatchingConfig,
        request_groups: tuple[RequestGroup, ...],
        http: HttpBudgets,
        settings: LiveLookupSettings,
        area_municipalities: Sequence[str] = (),
        sleep: SleepFn = time.sleep,
        monotonic: MonotonicFn = time.monotonic,
        now: NowFn | None = None,
        client_factory: Callable[..., httpx.Client] = httpx.Client,
        provider_factory: Callable[..., Provider] = build_provider,
        search_provider_factory: Callable[..., CareersdenmarkProvider] | None = None,
        mcp_inner_transport: httpx2.AsyncBaseTransport | None = None,
        embargo_marker_dir: Path | None = None,
        excluded_namespaces: frozenset[str] = frozenset(),
    ) -> None:
        self._engine = engine
        self._sources = dict(sources)
        self._registry = registry
        self._matching = matching
        self._request_groups = request_groups
        self._http = http
        self._settings = settings
        self._allow = frozenset(settings.allow)
        self._search_allow = frozenset(settings.search_allow)
        # M09C (ADR 0009 follow-up): private read-boundary exclusions. Config
        # validation already rejects an excluded namespace on either allowlist;
        # this runtime guard fails closed again before any listing or dispatch.
        self._excluded = frozenset(excluded_namespaces)
        self._area = tuple(area_municipalities)
        self._sleep = sleep
        self._monotonic = monotonic
        self._now: NowFn = now or (lambda: datetime.now(UTC))
        self._client_factory = client_factory
        self._provider_factory = provider_factory
        self._search_provider_factory = search_provider_factory or (
            lambda cfg, **kw: CareersdenmarkProvider(cfg, **kw)
        )
        self._mcp_inner_transport = mcp_inner_transport
        self._ledger = RequestLedger(engine, now=self._now)
        self._embargo_store = EmbargoStore(engine, now=self._now, marker_dir=embargo_marker_dir)
        # Provider-enforced embargo (Retry-After), keyed by scope (shared
        # request-group name, else host, else source key) so it is shared
        # across all boards/sources of the scope. The DURABLE row in
        # `live_embargoes` (scope key + absolute UTC expiry only) makes the
        # embargo restart-safe; the in-memory mirror covers the current
        # runtime and any write failure; `_pending_embargo` holds embargo
        # writes that failed to persist and are retried (fail closed) on
        # every later locked path. A failed write ALSO persists a fail-closed
        # recovery marker on disk before the boundary is released, and the
        # markers are reloaded here at startup, so even an immediate restart
        # cannot reopen an unresolved embargo. See the module docstring.
        self._embargo_memory: dict[str, datetime] = {}
        self._pending_embargo: dict[str, datetime] = dict(
            self._embargo_store.load_recovery_markers()
        )

    # ------------------------------------------------------------------
    # Server-resolved list configuration
    # ------------------------------------------------------------------

    def boards(self) -> list[LiveBoardView]:
        """The allowlisted boards, resolved server-side from config+registry.
        M09C: never lists a private-excluded namespace."""
        views: list[LiveBoardView] = []
        for key in sorted(self._allow):
            if key in self._excluded:
                continue
            cfg = self._sources.get(key)
            if cfg is None:
                continue  # config load already rejected unknown keys
            views.append(
                LiveBoardView(key=key, display_name=cfg.display_name, site_url=cfg.site_url)
            )
        return views

    def search_sources(self) -> list[LiveBoardView]:
        """The allowlisted SEARCH sources (M04F), server-resolved from config.

        Distinct from the board allowlist: these are reviewed lookup-only
        sources (e.g. `careersdenmark`) whose exact pinned endpoint was
        validated at config load; `enabled = false` still blocks all
        ingest/scheduler requests for them."""
        views: list[LiveBoardView] = []
        for key in sorted(self._search_allow):
            if key in self._excluded:
                continue  # M09C: never list a private-excluded namespace
            cfg = self._sources.get(key)
            if cfg is None:
                continue  # config load already rejected unknown keys
            views.append(
                LiveBoardView(key=key, display_name=cfg.display_name, site_url=cfg.site_url)
            )
        return views

    # ------------------------------------------------------------------
    # One bounded lookup
    # ------------------------------------------------------------------

    def lookup(self, source_key: str) -> LiveLookupOutcome:
        """Run one bounded live lookup for an allowlisted source.

        Raises UnknownLiveSourceError / LiveSourceNotAllowedError before any
        network dispatch for anything not on the reviewed allowlist.
        """
        cfg = self._sources.get(source_key)
        if cfg is None:
            raise UnknownLiveSourceError(f"unknown source: {source_key!r}")
        if source_key in self._excluded:
            # M09C: private-excluded namespace — refused before any dispatch.
            raise LiveSourceNotAllowedError(
                f"source {source_key!r} is withheld by the private read boundary; "
                "no requests were made"
            )
        board = self._registry.boards.get(source_key)
        if source_key not in self._allow or board is None or board.state in ("blocked", "retired"):
            raise LiveSourceNotAllowedError(
                f"source {source_key!r} is not on the reviewed live lookup allowlist; "
                "no requests were made"
            )
        credit = (cfg.source_key, cfg.display_name, cfg.site_url)
        try:
            with IngestionLock(self._engine):
                return self._lookup_locked(cfg, board, credit)
        except LockBusyError:
            # One concurrent dispatch only: another lookup or an ingestion
            # pass holds the shared lock. Zero dispatch.
            return self._outcome(
                "busy", credit, looked_up_at=None, error_kind=None, retry_after=None
            )
        except InfrastructureError:
            # The lock/ledger database is unreachable: closed gate, zero dispatch.
            return self._outcome(
                "error", credit, looked_up_at=None, error_kind="accounting_unavailable"
            )

    # ------------------------------------------------------------------
    # Durable embargo helpers (checked under the writer lock on every path)
    # ------------------------------------------------------------------

    def _flush_pending_embargo_locked(self, scope: str) -> bool:
        """Retry a pending (failed) embargo write for `scope`. Returns False
        when the write still fails (database AND marker) — the caller then
        fails closed for that scope, so an unresolved embargo is never
        dispatched past."""
        expiry = self._pending_embargo.get(scope)
        if expiry is None:
            return True
        try:
            landed = self._embargo_store.record_or_marker(scope, expiry)
        except EmbargoStorageError:
            return False
        if not landed:
            return False
        del self._pending_embargo[scope]
        return True

    def _embargo_wait_locked(self, scope: str) -> float | None:
        """Seconds until the scope's embargo expires (0 when none), or None
        when the accounting layer fails (fail closed). Flushes pending
        recovery writes for the scope first; reads the durable row and the
        in-memory mirror. When the durable write is still unresolved, the
        IN-PROCESS embargo still counts (cooldown, fail closed). Raises
        EmbargoRecoveryUnreadableError when an unreadable recovery marker
        exists (every scope fails closed until an operator resolves it)."""
        now0 = self._now()
        if not self._flush_pending_embargo_locked(scope):
            # Storage still unresolved: fail closed, but the in-process
            # fail-closed embargo for this scope still applies.
            memory = self._embargo_memory.get(scope)
            if memory is not None and memory > now0:
                return (memory - now0).total_seconds()
            return None
        durable = self._embargo_store.active_expiry(scope)  # raises -> fail closed
        memory = self._embargo_memory.get(scope)
        wait = 0.0
        for expiry in (durable, memory):
            if expiry is not None and expiry > now0:
                wait = max(wait, (expiry - now0).total_seconds())
        return wait

    def _record_embargo(self, scope: str, retry_after: float) -> EmbargoPersistence:
        """Record a provider Retry-After embargo. Returns how it was persisted:
        "durable" (database row — restart-safe), "recovery_marker" (fail-closed
        marker on disk — still restart-safe, retried into the DB on later
        locked paths), or "unresolved" (both durable mechanisms failed: kept
        in process memory + the pending-recovery set ONLY, fail closed for
        this runtime but NOT restart-safe — surfaced for intervention).
        The in-memory embargo is ALWAYS set (in-process fail closed)."""
        expiry = self._now() + timedelta(seconds=max(0.0, retry_after))
        current = self._embargo_memory.get(scope)
        if current is not None and current > expiry:
            expiry = current  # preserve the latest active expiry
        self._embargo_memory[scope] = expiry
        try:
            durable = self._embargo_store.record_or_marker(scope, expiry)
        except EmbargoStorageError:
            # Unresolved storage failure: in-process fail-closed embargo plus
            # the pending-recovery retry on every later locked path; the
            # caller surfaces the sanitized operational failure.
            self._pending_embargo[scope] = expiry
            return "unresolved"
        if not durable:
            # The marker is on disk (restart-safe); retry the DB write on
            # later locked paths until it lands (fail closed meanwhile).
            self._pending_embargo[scope] = expiry
            return "recovery_marker"
        self._pending_embargo.pop(scope, None)
        return "durable"

    def _lookup_locked(
        self, cfg: SourceConfig, board: BoardEntry, credit: tuple[str, str, str]
    ) -> LiveLookupOutcome:
        # Refusal before any network dispatch: the configured live board must
        # agree with its durable binding (read-only registry verification,
        # ADR 0006). A transient lookup NEVER creates or modifies bindings;
        # a conflicting namespace is rejected with zero requests.
        try:
            if not self._binding_consistent(cfg, board):
                return self._outcome(
                    "error", credit, looked_up_at=None, error_kind="binding_conflict"
                )
        except SQLAlchemyError:
            # The durable bindings cannot be verified: closed gate, zero dispatch.
            return self._outcome(
                "error", credit, looked_up_at=None, error_kind="accounting_unavailable"
            )

        host = host_of_url(cfg.base_url)
        groups = _groups_for_host(self._request_groups, host)
        embargo_key = embargo_scope(host, groups, cfg.source_key)
        try:
            embargo_wait = self._embargo_wait_locked(embargo_key)
        except EmbargoRecoveryUnreadableError:
            # An unreadable recovery marker exists: the affected scope is
            # unknown, so this path fails closed with a sanitized operational
            # failure requiring intervention (zero dispatch).
            return self._outcome(
                "error", credit, looked_up_at=None, error_kind="embargo_recovery_unreadable"
            )
        except SQLAlchemyError:
            # Embargo store unreadable: fail closed, zero dispatch.
            return self._outcome(
                "error", credit, looked_up_at=None, error_kind="accounting_unavailable"
            )
        if embargo_wait is None:
            return self._outcome(
                "error", credit, looked_up_at=None, error_kind="accounting_unavailable"
            )
        if embargo_wait > 0:
            # Provider-enforced embargo (429 Retry-After), shared across the
            # scope's boards and durable across restarts: cooldown, zero
            # dispatch, sanitized retry time.
            return self._outcome(
                "cooldown",
                credit,
                looked_up_at=None,
                retry_after=embargo_wait,
            )

        provider = self._provider_factory(cfg, sleep=self._sleep, monotonic=self._monotonic)
        set_matching = getattr(provider, "set_matching", None)
        if callable(set_matching):
            set_matching(self._matching)
        # Same persistent-ledger pacing boundary as ingestion: source
        # interval/window plus every shared request group the host belongs to.
        install_pacing_hooks(
            provider,
            ledger=self._ledger,
            source_key=cfg.source_key,
            window_cap=cfg.max_requests_in_window,
            window_seconds=cfg.request_window_seconds,
            host=host,
            now=self._now,
            groups=groups,
        )
        # Hard end-to-end cap for the dispatched lookup (10 s pilot default):
        # the pacing gate sees the remaining budget and the client timeout is
        # shrunk to it, so no request runs past the cap.
        deadline = self._monotonic() + self._settings.dispatch_timeout_seconds
        set_budget = getattr(provider, "set_remaining_budget", None)
        if callable(set_budget):
            set_budget(lambda: deadline - self._monotonic())

        try:
            # Preflight pacing read (ledger-backed): inside the same
            # closed-gate handling as the dispatch — a ledger failure here
            # returns a sanitized accounting_unavailable with ZERO dispatch.
            wait = pacing_wait(provider)
        except SQLAlchemyError:
            return self._outcome(
                "error", credit, looked_up_at=None, error_kind="accounting_unavailable"
            )
        if wait > 0:
            # Cooldown (source interval, rolling window or shared group):
            # return promptly with ZERO dispatch and a sanitized retry time.
            return self._outcome("cooldown", credit, looked_up_at=None, retry_after=wait)

        page_limit = max(1, min(self._settings.page_limit, 100))
        cap = self._settings.dispatch_timeout_seconds
        timeout = httpx.Timeout(
            min(self._http.read_timeout_seconds, cap),
            connect=min(self._http.connect_timeout_seconds, cap),
        )
        scope = SearchScope(source_key=cfg.source_key, params={})
        try:
            with self._client_factory(timeout=timeout) as client:
                # Exactly one list-page attempt (position None); the adapter
                # records the attempt in the ledger just before sending, so a
                # dispatched attempt is charged once — including on failure.
                page = provider.fetch_page(client, scope, None, page_limit)
        except SQLAlchemyError:
            # Ledger/pacing database failure: a CLOSED GATE. Refuse with a
            # sanitized kind; the gate records before sending, so no request
            # is dispatched unaccounted.
            return self._outcome(
                "error", credit, looked_up_at=self._now(), error_kind="accounting_unavailable"
            )
        except ThrottledError as exc:
            persistence = None
            if exc.retry_after is not None:
                # Honor Retry-After on the scope (shared across the group's
                # boards). The return value says how the embargo was persisted
                # ("durable" / "recovery_marker" / "unresolved") and is surfaced
                # on the outcome; "unresolved" is NOT restart-safe.
                persistence = self._record_embargo(embargo_key, exc.retry_after)
            return self._outcome(
                "error",
                credit,
                looked_up_at=self._now(),
                error_kind="throttled",
                retry_after=exc.retry_after,
                dispatched=self._dispatch_reached(provider),
                provider=provider,
                embargo_persistence=persistence,
            )
        except RunBudgetExceededError:
            # Raised both during pacing (BEFORE the accounting boundary
            # records/sends — a refusal with zero dispatch) and while
            # consuming the response (after record/send — accounted). The
            # public accounting contract distinguishes the two.
            return self._outcome(
                "error",
                credit,
                looked_up_at=self._now(),
                error_kind="timeout",
                dispatched=self._dispatch_reached(provider),
                provider=provider,
            )
        except PermanentRequestError:
            return self._outcome(
                "error",
                credit,
                looked_up_at=self._now(),
                error_kind="permanent_request",
                dispatched=self._dispatch_reached(provider),
                provider=provider,
            )
        except InvalidResponseError:
            return self._outcome(
                "error",
                credit,
                looked_up_at=self._now(),
                error_kind="invalid_response",
                dispatched=self._dispatch_reached(provider),
                provider=provider,
            )
        except TransportError:
            return self._outcome(
                "error",
                credit,
                looked_up_at=self._now(),
                error_kind="transport",
                dispatched=self._dispatch_reached(provider),
                provider=provider,
            )
        except FetchError as exc:
            return self._outcome(
                "error",
                credit,
                looked_up_at=self._now(),
                error_kind=exc.kind[:50],
                dispatched=self._dispatch_reached(provider),
                provider=provider,
            )
        except Exception as exc:
            # Unexpected adapter error, contained at the provider boundary:
            # sanitized category (exception type name only, never the message
            # or payload).
            return self._outcome(
                "error",
                credit,
                looked_up_at=self._now(),
                error_kind=f"adapter_error:{type(exc).__name__}"[:50],
                dispatched=self._dispatch_reached(provider),
                provider=provider,
            )
        finally:
            # Operational ledger retention also runs while scheduled
            # ingestion is stopped. Housekeeping only: a prune failure never
            # masks a completed lookup's outcome.
            with suppress(SQLAlchemyError):
                self._ledger.prune()
            with suppress(SQLAlchemyError):
                self._embargo_store.prune_expired()

        items = normalize_page(page, link_ok=self._link_validator(board))
        raw_rows = len(page.observations) + len(page.rejected)
        # A full page (hit the requested row limit) is presented as bounded;
        # a short page is still NOT a certificate of complete traversal.
        bounded = raw_rows >= page_limit
        # Outcome integrity (M04F): "empty" is reserved for a validated
        # response with ZERO RAW postings; a page whose rows were all
        # rejected is distinctly "all_rejected".
        if raw_rows == 0:
            status = "empty"
        elif items:
            status = "ok"
        else:
            status = "all_rejected"
        return LiveLookupOutcome(
            status=status,
            source_key=credit[0],
            source_name=credit[1],
            source_url=credit[2],
            looked_up_at=self._now(),
            items=items,
            rows_returned=len(items),
            rejected_count=len(page.rejected),
            bounded=bounded,
            error_kind=None,
            retry_after_seconds=None,
            dispatched=self._dispatch_reached(provider),
            accounted_attempts=self._accounted(provider),
            http_requests=self._accounted(provider),
            tool_calls=0,
        )

    def _accounting_counts(self, provider: Provider) -> tuple[int, int, int]:
        """(accounted_attempts, http_requests, tool_calls) from the adapter's
        PUBLIC accounting contract. An adapter without accounting reports
        zeros — never an assumed charge. For HTTP adapters without transport
        observation, accounted attempts are also the conservative observed
        HTTP request count."""
        acc = provider_accounting(provider)
        if acc is None:
            return 0, 0, 0
        accounted = acc.attempts_recorded()
        extra_http = getattr(acc, "http_requests", None)
        extra_tools = getattr(acc, "tool_calls", None)
        return (
            accounted,
            int(extra_http) if isinstance(extra_http, int) else accounted,
            int(extra_tools) if isinstance(extra_tools, int) else 0,
        )

    def _accounted(self, provider: Provider) -> int:
        return self._accounting_counts(provider)[0]

    def _dispatch_reached(self, provider: Provider) -> bool:
        """Whether the accounting boundary recorded the most recent physical
        attempt (charged immediately before sending). Read from the adapter's
        PUBLIC accounting contract — never from private `_gate` state, never
        inferred from the exception type, and never assumed for an adapter
        without accounting (that reports False / zero). A
        `RunBudgetExceededError` raised during pacing (budget consumed before
        recording) leaves the flag False — a refusal with zero dispatch."""
        acc = provider_accounting(provider)
        if acc is None:
            return False
        return acc.last_attempt_recorded()

    # ------------------------------------------------------------------
    # M04F Careers Denmark live search (source-specific action beside the
    # board action). Explicitly user-initiated, bounded and transient.
    # ------------------------------------------------------------------

    def search(self, source_key: str, *, query: str, area: str, pages: int) -> LiveSearchOutcome:
        """Run one bounded live search for an allowlisted search source.

        Raises UnknownLiveSourceError / LiveSourceNotAllowedError before any
        dispatch for anything not on the reviewed search allowlist, and
        LiveSearchValidationError for an invalid query/area/pages — all with
        zero requests."""
        cfg = self._sources.get(source_key)
        if cfg is None:
            raise UnknownLiveSourceError(f"unknown source: {source_key!r}")
        if source_key in self._excluded:
            # M09C: private-excluded namespace — refused before any dispatch.
            raise LiveSourceNotAllowedError(
                f"source {source_key!r} is withheld by the private read boundary; "
                "no requests were made"
            )
        if source_key not in self._search_allow or cfg.provider_kind != "careersdenmark":
            raise LiveSourceNotAllowedError(
                f"source {source_key!r} is not on the reviewed live search allowlist; "
                "no requests were made"
            )
        term = query.strip() if isinstance(query, str) else ""
        if not QUERY_MIN <= len(term) <= QUERY_MAX or any(
            ord(ch) < 32 and ch != "\t" for ch in term
        ):
            raise LiveSearchValidationError(
                f"query must be a trimmed {QUERY_MIN}-{QUERY_MAX} character search term"
            )
        if area not in SEARCH_AREAS:
            raise LiveSearchValidationError(f"area must be one of {SEARCH_AREAS}")
        try:
            pages_n = int(pages)
        except (TypeError, ValueError):
            raise LiveSearchValidationError("pages must be 1 or 2") from None
        if not 1 <= pages_n <= LIVE_MAX_PAGES:
            raise LiveSearchValidationError("pages must be 1 or 2")
        credit = (cfg.source_key, cfg.display_name, cfg.site_url)
        try:
            with IngestionLock(self._engine):
                return self._search_locked(cfg, credit, term, area, pages_n)
        except LockBusyError:
            # One concurrent dispatch only: another lookup/search or an
            # ingestion pass holds the shared lock. Zero dispatch.
            return self._search_error("busy", credit, None, None)
        except InfrastructureError:
            # The lock/ledger database is unreachable: closed gate, zero dispatch.
            return self._search_error("error", credit, "accounting_unavailable", None)

    def _search_locked(
        self,
        cfg: SourceConfig,
        credit: tuple[str, str, str],
        term: str,
        area: str,
        pages: int,
    ) -> LiveSearchOutcome:
        host = host_of_url(cfg.base_url)
        groups = _groups_for_host(self._request_groups, host)
        scope = embargo_scope(host, groups, cfg.source_key)
        try:
            embargo_wait = self._embargo_wait_locked(scope)
        except EmbargoRecoveryUnreadableError:
            return self._search_error("error", credit, "embargo_recovery_unreadable", None)
        except SQLAlchemyError:
            return self._search_error("error", credit, "accounting_unavailable", None)
        if embargo_wait is None:
            return self._search_error("error", credit, "accounting_unavailable", None)
        if embargo_wait > 0:
            # Durable provider-enforced embargo on the scope: cooldown, zero
            # dispatch, sanitized retry time.
            return self._search_error("cooldown", credit, None, embargo_wait)

        # The shared MCP boundary: same ledger pacing, host quota, durable
        # embargo and per-attempt accounting as every other path (the
        # probe-mcp diagnostic reuses it too).
        boundary = McpLiveBoundary(
            ledger=self._ledger,
            embargo=self._embargo_store,
            source_key=cfg.source_key,
            host=host,
            endpoint_url=cfg.base_url,
            groups=groups,
            min_interval_seconds=cfg.min_request_interval_seconds,
            window_cap=cfg.max_requests_in_window,
            window_seconds=cfg.request_window_seconds,
            now=self._now,
            sleep=self._sleep,
        )
        try:
            pacing = boundary.pacing_wait()
        except SQLAlchemyError:
            return self._search_error("error", credit, "accounting_unavailable", None)
        if pacing > 0:
            # Cooldown (source interval, rolling window, shared host quota):
            # return promptly with ZERO dispatch and a sanitized retry time.
            return self._search_error("cooldown", credit, None, pacing)

        # Hard wall-clock action deadline (10 s default) across setup,
        # pacing, reading, parsing and cleanup.
        deadline = self._monotonic() + self._settings.dispatch_timeout_seconds
        cap = self._settings.dispatch_timeout_seconds
        accounting = McpTransportAccounting()
        timeout = httpx2.Timeout(
            min(self._http.read_timeout_seconds, cap),
            connect=min(self._http.connect_timeout_seconds, cap),
        )
        http_client = boundary.build_http_client(
            accounting,
            timeout=timeout,
            remaining_budget=lambda: deadline - self._monotonic(),
            inner_transport=self._mcp_inner_transport,
        )
        provider = self._search_provider_factory(
            cfg,
            sleep=self._sleep,
            monotonic=self._monotonic,
            http_client=http_client,
            accounting=accounting,
            remaining_budget=lambda: deadline - self._monotonic(),
        )
        # Only documented search arguments needed for the action; a
        # documented upstream region narrows retrieval when it covers the
        # selected area. No profile or CV data is ever sent.
        params: dict[str, str] = {"query": term}
        region = AREA_REGION.get(area)
        if region:
            params["region"] = region
        page_rows = max(1, min(self._settings.search_page_rows, LIVE_PAGE_ROWS))
        max_pages = max(1, min(pages, self._settings.search_max_pages, LIVE_MAX_PAGES))
        max_rows = max(1, min(self._settings.search_max_rows, LIVE_MAX_ROWS))
        try:
            result = provider.search(
                params, max_pages=max_pages, page_rows=page_rows, max_rows=max_rows
            )
        except SQLAlchemyError:
            # Ledger/embargo charge failure before transmission: CLOSED GATE.
            return self._search_error("error", credit, "accounting_unavailable", None, provider)
        except ThrottledError as exc:
            persistence = None
            if exc.retry_after is not None:
                persistence = self._record_embargo(scope, exc.retry_after)
            return self._search_error(
                "error",
                credit,
                "throttled",
                exc.retry_after,
                provider,
                embargo_persistence=persistence,
            )
        except RunBudgetExceededError:
            return self._search_error("error", credit, "timeout", None, provider)
        except PermanentRequestError:
            return self._search_error("error", credit, "permanent_request", None, provider)
        except InvalidResponseError:
            return self._search_error("error", credit, "invalid_response", None, provider)
        except TransportError:
            return self._search_error("error", credit, "transport", None, provider)
        except FetchError as exc:
            return self._search_error("error", credit, exc.kind[:50], None, provider)
        except Exception as exc:
            return self._search_error(
                "error", credit, f"adapter_error:{type(exc).__name__}"[:50], None, provider
            )
        finally:
            # Release the session and its client on success, timeout or
            # cancellation; the writer lock is released by the context
            # manager. Housekeeping prunes never mask the outcome.
            with suppress(Exception):
                provider.close()
            with suppress(SQLAlchemyError):
                self._ledger.prune()
            with suppress(SQLAlchemyError):
                self._embargo_store.prune_expired()

        items, filtered = self._map_search_result(result, area, cfg)
        raw = result.raw_rows
        accepted = len(result.observations)
        displayed = len(items)
        # Outcome integrity (M04F): reserve "empty" for a validated provider
        # response with ZERO RAW postings; distinguish all-rejected, partial
        # (some provider rows rejected/duplicated) and locally filtered
        # (the owner's area filter displayed none) outcomes.
        if raw == 0:
            status = "empty"
        elif accepted == 0:
            status = "all_rejected"
        elif displayed == 0:
            status = "filtered_empty"
        elif result.rejected or result.page_failures:
            # partial: some provider rows were rejected, or a later page
            # failed after earlier pages were accepted (kept as a partial
            # outcome with a sanitized stop reason, never silently "ok").
            status = "partial"
        else:
            status = "ok"
        accounted, http_requests, tool_calls = self._accounting_counts(provider)
        return LiveSearchOutcome(
            status=status,
            source_key=credit[0],
            source_name=credit[1],
            source_url=credit[2],
            looked_up_at=self._now(),
            items=items,
            raw_rows=raw,
            rows_returned=displayed,
            rejected_count=len(result.rejected),
            duplicate_count=result.duplicate_count,
            filtered_count=filtered,
            pages_fetched=result.pages_fetched,
            capped=result.capped,
            later_page_failed=bool(result.page_failures),
            stop_reason=result.stop_reason,
            error_kind=None,
            retry_after_seconds=None,
            accounted_attempts=accounted,
            tool_calls=tool_calls,
            http_requests=http_requests,
            dispatched=accounted > 0,
        )

    def _map_search_result(
        self, result: Any, area: str, cfg: SourceConfig
    ) -> tuple[tuple[LiveSearchItem, ...], int]:
        """Transient in-memory mapping of one search action to display rows.

        The owner's local filter applies the editable municipality list to the
        workplace evidence for the Copenhagen area; the broader Danish view
        excludes only workplace evidence that is EXPLICITLY non-Danish with no
        verified Danish alternative (multiple valid workplace locations are
        alternatives, so "Copenhagen / Stockholm" stays) and labels unresolved
        rows. A regional hit, Danish address or bare `Remote` leaves remote
        eligibility unknown — a Danish workplace or a regional search is
        never read as Denmark eligibility. Missing/conflicting workplace, work
        mode, Denmark eligibility, employment type and seniority stay unknown."""
        aggregator_hosts = {
            h.lower()
            for h in (
                host_of_url(cfg.base_url),
                host_of_url(cfg.site_url),
                "careersdenmark.dk",
                "www.careersdenmark.dk",
            )
            if h
        }
        items: list[LiveSearchItem] = []
        filtered = 0
        for obs in result.observations:
            is_area = area_match(obs.location_text, obs.geography_text, self._area)
            has_danish = danish_evidence(obs.location_text) or danish_evidence(obs.geography_text)
            if area == "copenhagen":
                if not is_area:
                    filtered += 1
                    continue
                label = "area"
            else:
                if workplace_excludes_denmark(obs.location_text, obs.geography_text, self._area):
                    filtered += 1
                    continue
                if is_area:
                    label = "area"
                elif has_danish:
                    label = "denmark"
                else:
                    label = "unresolved"
            link = self._search_link_ok(obs.listing_url, aggregator_hosts)
            items.append(
                LiveSearchItem(
                    title=obs.title,
                    employer_label=obs.employer_label,
                    upstream_source=obs.upstream_source,
                    location_text=obs.location_text,
                    work_mode=obs.work_mode,
                    employment_type=obs.employment_type,
                    published_at=obs.published_at,
                    listing_url=link,
                    # `original_url` is evidence of the original LISTING link,
                    # not a direct application URL: apply_url stays absent
                    # unless separate supported application-link evidence exists
                    # (none is documented for search results).
                    apply_url=None,
                    area_label=label,
                )
            )
        return tuple(items), filtered

    def _search_link_ok(self, url: str | None, aggregator_hosts: set[str]) -> str | None:
        """Offer the UNCHANGED `original_url` only when it validates as a safe
        PUBLIC HTTPS listing link under the accepted link-validation contract:
        absolute https, no credentials, a public host (never the aggregator
        itself, a loopback/private/link-local IP or a local name), and a
        non-generic path (a bare career-page root is not a listing link).
        Missing, unsafe or generic links are non-actionable (None) and never
        fetched during search — link liveness is never probed."""
        if not url or not is_http_url(url):
            return None
        try:
            parts = urlsplit(url)
        except ValueError:
            return None
        if parts.scheme != "https" or not parts.hostname:
            return None
        if parts.username or parts.password:
            return None
        host = parts.hostname.lower()
        if host in aggregator_hosts:
            return None  # generic aggregator link: non-actionable
        if not _is_public_host(host):
            return None  # non-public host (localhost / private IP / .local): refused
        if _is_generic_career_path(parts.path):
            return None  # generic career page: non-actionable
        return url

    def _search_error(
        self,
        status: str,
        credit: tuple[str, str, str],
        error_kind: str | None,
        retry_after: float | None,
        provider: CareersdenmarkProvider | None = None,
        embargo_persistence: EmbargoPersistence | None = None,
    ) -> LiveSearchOutcome:
        accounted = http_requests = tool_calls = 0
        dispatched = False
        if provider is not None:
            accounted, http_requests, tool_calls = self._accounting_counts(provider)
            dispatched = accounted > 0
        return LiveSearchOutcome(
            status=status,
            source_key=credit[0],
            source_name=credit[1],
            source_url=credit[2],
            looked_up_at=self._now() if status == "error" else None,
            items=(),
            raw_rows=0,
            rows_returned=0,
            rejected_count=0,
            duplicate_count=0,
            filtered_count=0,
            pages_fetched=0,
            capped=False,
            later_page_failed=False,
            stop_reason=None,
            error_kind=error_kind,
            retry_after_seconds=retry_after,
            accounted_attempts=accounted,
            tool_calls=tool_calls,
            http_requests=http_requests,
            dispatched=dispatched,
            embargo_persistence=embargo_persistence,
        )

    def _binding_consistent(self, cfg: SourceConfig, board: BoardEntry) -> bool:
        """Read-only check that the configured live board agrees with its
        durable binding (ADR 0006): the registry entry for the source's
        namespace must match the persisted `board_bindings` row (when one
        exists), the namespace must not carry collected data without a
        binding, and no durable binding for another provider may sit on the
        namespace. Never writes: the session is only read and rolled back.
        """
        namespace = board.namespace
        ref = BoardRef.from_entry(board)
        source_vendor = self._matching.source_vendors.get(cfg.source_key)
        with Session(self._engine) as session:
            conflicts = verify_board_bindings(
                session, {namespace: ref}, {cfg.source_key: source_vendor}
            )
            session.rollback()  # read-only verification: nothing is written
        return not any(conflict[0] == namespace for conflict in conflicts)

    def _link_validator(self, board: BoardEntry) -> Callable[[str | None, str], str | None]:
        """Only validated, actionable original HTTPS posting/apply links.

        A link is offered only when it strictly parses under the board's
        posting-host profile (exact host, https, allowed route incl. the
        evidenced `/apply` variant, tracking queries canonicalized) with the
        board's tenant AND the row's posting UUID. Untyped routes on a Lever
        host and unrelated external URLs are never offered as actions.
        """
        profile = next(
            p for p in VENDOR_PROFILES[board.vendor].posting_hosts if p.region == board.region
        )
        tenant = board.tenant

        def link_ok(url: str | None, external_id: str) -> str | None:
            if url is None or not is_http_url(url):
                return None
            parsed = parse_posting_url(profile, url)
            if parsed is None:
                return None
            parsed_tenant, parsed_id = parsed
            if parsed_tenant != tenant or parsed_id != external_id:
                return None
            return url

        return link_ok

    def _outcome(
        self,
        status: str,
        credit: tuple[str, str, str],
        *,
        looked_up_at: datetime | None,
        error_kind: str | None = None,
        retry_after: float | None = None,
        dispatched: bool = False,
        provider: Provider | None = None,
        embargo_persistence: EmbargoPersistence | None = None,
    ) -> LiveLookupOutcome:
        accounted = http_requests = tool_calls = 0
        if provider is not None:
            accounted, http_requests, tool_calls = self._accounting_counts(provider)
        return LiveLookupOutcome(
            status=status,
            source_key=credit[0],
            source_name=credit[1],
            source_url=credit[2],
            looked_up_at=looked_up_at,
            items=(),
            rows_returned=0,
            rejected_count=0,
            bounded=False,
            error_kind=error_kind,
            retry_after_seconds=retry_after,
            dispatched=dispatched,
            accounted_attempts=accounted,
            http_requests=http_requests,
            tool_calls=tool_calls,
            embargo_persistence=embargo_persistence,
        )


def build_live_lookup_service(
    config: Config,
    engine: Engine,
    *,
    sleep: SleepFn = time.sleep,
    monotonic: MonotonicFn = time.monotonic,
    now: NowFn | None = None,
    client_factory: Callable[..., httpx.Client] | None = None,
    search_provider_factory: Callable[..., CareersdenmarkProvider] | None = None,
    mcp_inner_transport: httpx2.AsyncBaseTransport | None = None,
) -> LiveLookupService:
    """Assemble the mode-C live lookup/search service from the loaded config."""
    return LiveLookupService(
        engine,
        sources=config.sources,
        registry=config.registry,
        matching=matching_config(config),
        request_groups=config.request_groups,
        http=config.http,
        settings=config.live_lookup,
        area_municipalities=config.area.municipalities,
        sleep=sleep,
        monotonic=monotonic,
        now=now,
        client_factory=client_factory or httpx.Client,
        search_provider_factory=search_provider_factory,
        mcp_inner_transport=mcp_inner_transport,
        embargo_marker_dir=embargo_marker_dir(config),
        # M09C: private read-boundary exclusions guard the live surface too.
        excluded_namespaces=frozenset(config.private_excluded_namespaces or ()),
    )
