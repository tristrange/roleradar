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
- **Provider-enforced embargo.** A 429 with `Retry-After` sets an in-memory
  embargo shared across all boards of the same request group for the rest of
  the process runtime; later clicks within it return cooldown with zero
  dispatch. Restart behavior (documented): the embargo does NOT survive a
  restart — after a restart the durable ledger pacing (minimum interval +
  rolling window) still applies across restarts, and a fresh 429
  re-establishes the embargo. No response strings or IDs are persisted for
  pacing; only the allowlisted `provider_requests` rows (source, host, group,
  time) are retained, pruned by the operational ledger retention.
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
- **Sanitized refusals vs dispatched attempts.** Every outcome carries a
  `dispatched` flag: refusals (cooldown, busy, `accounting_unavailable`,
  `binding_conflict`) send zero requests; a dispatched attempt is one the
  pacing gate actually RECORDED in the ledger just before sending, charged
  exactly once — the flag is read from the gate (`last_attempt_recorded()`),
  never inferred from the exception type, so a `RunBudgetExceededError`
  raised during pacing (budget consumed before recording/sending) is
  correctly a refusal with zero dispatch. Preflight pacing reads
  (`pacing_wait`) are inside the same closed-gate handling as the dispatch
  itself: a ledger failure at any point returns a sanitized
  `accounting_unavailable` with zero dispatch.
- **Retry-After embargo persistence (reviewed, deliberately unchanged).** The
  in-memory embargo is runtime-only by design: after a restart the durable
  ledger pacing (minimum interval + rolling window, shared request group)
  still holds across restarts, and a fresh 429 re-establishes the embargo.
  Before broader live-source adoption, decide whether a SANITIZED durable
  embargo (group key + embargo-until timestamp only — never response strings
  or IDs) is needed; this pilot does not persist it, to avoid expanding
  persistence for a single-group pilot.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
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
from roleradar.ingestion.ledger import RequestLedger, host_of_url
from roleradar.ingestion.lock import InfrastructureError, IngestionLock, LockBusyError
from roleradar.providers.base import (
    MinIntervalGate,
    Provider,
    build_provider,
    install_pacing_hooks,
    is_http_url,
    pacing_wait,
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
    """One lookup outcome. `status` is one of:

    - "ok"       — a page was fetched; `items` may still be empty of rows
                   only when `rejected_count` shows rows were dropped
    - "empty"    — a well-formed page with zero accepted rows
    - "error"    — sanitized `error_kind` (never messages/payloads/IDs)
    - "cooldown" — pacing or a provider embargo: zero dispatch,
                   `retry_after_seconds` is a sanitized retry time
    - "busy"     — another writer (lookup or ingestion) holds the lock

    `dispatched` distinguishes refusals from dispatched attempts: False for
    every outcome that sent zero requests (cooldown, busy, and the error
    kinds `accounting_unavailable` / `binding_conflict`, plus any failure
    raised before the pacing gate recorded the attempt), True when the one
    page attempt was actually sent and charged to the shared request ledger
    exactly once (success, empty, and all dispatched failure kinds). The
    flag is tracked via the gate's ledger record — not inferred from the
    exception type.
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
        sleep: SleepFn = time.sleep,
        monotonic: MonotonicFn = time.monotonic,
        now: NowFn | None = None,
        client_factory: Callable[..., httpx.Client] = httpx.Client,
        provider_factory: Callable[..., Provider] = build_provider,
    ) -> None:
        self._engine = engine
        self._sources = dict(sources)
        self._registry = registry
        self._matching = matching
        self._request_groups = request_groups
        self._http = http
        self._settings = settings
        self._allow = frozenset(settings.allow)
        self._sleep = sleep
        self._monotonic = monotonic
        self._now: NowFn = now or (lambda: datetime.now(UTC))
        self._client_factory = client_factory
        self._provider_factory = provider_factory
        self._ledger = RequestLedger(engine, now=self._now)
        # In-memory provider-enforced embargo (Retry-After), keyed by shared
        # request group (or host / source when ungrouped) so it is shared
        # across all boards of the group. Runtime-only by design — see the
        # module docstring for the restart behavior.
        self._embargo: dict[str, datetime] = {}

    # ------------------------------------------------------------------
    # Server-resolved list configuration
    # ------------------------------------------------------------------

    def boards(self) -> list[LiveBoardView]:
        """The allowlisted boards, resolved server-side from config+registry."""
        views: list[LiveBoardView] = []
        for key in sorted(self._allow):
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

        now0 = self._now()
        host = host_of_url(cfg.base_url)
        groups = _groups_for_host(self._request_groups, host)
        embargo_key = groups[0][0] if groups else (host or cfg.source_key)
        embargo_until = self._embargo.get(embargo_key)
        if embargo_until is not None and embargo_until > now0:
            # Provider-enforced embargo (429 Retry-After), shared across the
            # group's boards: cooldown, zero dispatch, sanitized retry time.
            return self._outcome(
                "cooldown",
                credit,
                looked_up_at=None,
                retry_after=(embargo_until - now0).total_seconds(),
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
            if exc.retry_after is not None:
                # Honor Retry-After for the rest of this runtime, shared
                # across the group's boards (in-memory; see module docstring).
                self._embargo[embargo_key] = self._now() + timedelta(seconds=exc.retry_after)
            return self._outcome(
                "error",
                credit,
                looked_up_at=self._now(),
                error_kind="throttled",
                retry_after=exc.retry_after,
                dispatched=self._dispatch_reached(provider),
            )
        except RunBudgetExceededError:
            # Raised both during pacing (BEFORE the gate records/sends — a
            # refusal with zero dispatch) and while consuming the response
            # (after record/send — dispatched and charged). The gate's
            # recorded flag distinguishes the two.
            return self._outcome(
                "error",
                credit,
                looked_up_at=self._now(),
                error_kind="timeout",
                dispatched=self._dispatch_reached(provider),
            )
        except PermanentRequestError:
            return self._outcome(
                "error",
                credit,
                looked_up_at=self._now(),
                error_kind="permanent_request",
                dispatched=self._dispatch_reached(provider),
            )
        except InvalidResponseError:
            return self._outcome(
                "error",
                credit,
                looked_up_at=self._now(),
                error_kind="invalid_response",
                dispatched=self._dispatch_reached(provider),
            )
        except TransportError:
            return self._outcome(
                "error",
                credit,
                looked_up_at=self._now(),
                error_kind="transport",
                dispatched=self._dispatch_reached(provider),
            )
        except FetchError as exc:
            return self._outcome(
                "error",
                credit,
                looked_up_at=self._now(),
                error_kind=exc.kind[:50],
                dispatched=self._dispatch_reached(provider),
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
            )
        finally:
            # Operational ledger retention also runs while scheduled
            # ingestion is stopped. Housekeeping only: a prune failure never
            # masks a completed lookup's outcome.
            with suppress(SQLAlchemyError):
                self._ledger.prune()

        items = normalize_page(page, link_ok=self._link_validator(board))
        raw_rows = len(page.observations) + len(page.rejected)
        # A full page (hit the requested row limit) is presented as bounded;
        # a short page is still NOT a certificate of complete traversal.
        bounded = raw_rows >= page_limit
        status = "ok" if items else "empty"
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
        )

    def _dispatch_reached(self, provider: Provider) -> bool:
        """Whether the accounting/dispatch boundary was actually reached for
        the attempt: the pacing gate records in the ledger JUST BEFORE
        sending, so a recorded attempt is exactly a dispatched-and-accounted
        one. A `RunBudgetExceededError` raised during pacing (budget consumed
        before recording) or any other pre-send adapter failure leaves the
        flag False — a refusal with zero dispatch, never reported as charged.
        Providers without a pacing gate: any fetch error means an attempt was
        made."""
        gate = getattr(provider, "_gate", None)
        if isinstance(gate, MinIntervalGate):
            return gate.last_attempt_recorded()
        return True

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
    ) -> LiveLookupOutcome:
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
        )


def build_live_lookup_service(
    config: Config,
    engine: Engine,
    *,
    sleep: SleepFn = time.sleep,
    monotonic: MonotonicFn = time.monotonic,
    now: NowFn | None = None,
    client_factory: Callable[..., httpx.Client] | None = None,
) -> LiveLookupService:
    """Assemble the M04E live lookup service from the loaded configuration."""
    return LiveLookupService(
        engine,
        sources=config.sources,
        registry=config.registry,
        matching=matching_config(config),
        request_groups=config.request_groups,
        http=config.http,
        settings=config.live_lookup,
        sleep=sleep,
        monotonic=monotonic,
        now=now,
        client_factory=client_factory or httpx.Client,
    )
