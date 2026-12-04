"""The synchronous provider contract.

An adapter owns its protocol: URLs, pagination, rate limits, envelope
validation, and mapping into :class:`ObservationPage`. The ingestion service
owns paging order, budgets, and retries. HTTP details never cross this
boundary.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Protocol, runtime_checkable

import httpx

from roleradar.config import SourceConfig
from roleradar.domain import (
    ObservationPage,
    PermanentRequestError,
    RunBudgetExceededError,
    SearchScope,
    ThrottledError,
    TransportError,
)

if TYPE_CHECKING:
    from roleradar.ingestion.ledger import RequestLedger


class Provider(Protocol):
    """One page at a time. `position` is opaque and scoped to a single run."""

    source_key: str

    def fetch_page(
        self,
        client: httpx.Client,
        scope: SearchScope,
        position: str | None,
        page_size: int,
    ) -> ObservationPage: ...


SleepFn = Callable[[float], None]
MonotonicFn = Callable[[], float]


@dataclass(frozen=True)
class GroupPacing:
    """One shared request group's pacing hooks for a provider's gate.

    `name` is recorded as the ledger `group_key`; `min_interval_seconds` and
    the rolling-window wait come from the configured `[[request_groups]]`.
    """

    name: str
    min_interval_seconds: float
    persisted_last: Callable[[], datetime | None]
    window_wait: Callable[[], float]


class MinIntervalGate:
    """Enforces a source's minimum delay between requests.

    The interval belongs to the provider instance (one per run), so it paces
    every request of that source regardless of the selected search scope. The
    runner installs a remaining-budget hook (`set_remaining_budget`), and the
    pacing wait is capped by it: pacing never sleeps past the run budget, and
    no request is sent once the budget is exhausted.

    Cross-invocation limits (M02D): the ingestion service additionally installs
    ledger hooks (`set_pacing_hooks`) backed by the persistent request ledger.
    The effective wait before each request is the maximum of the in-memory
    interval, the persisted last-request interval (wall clock, so it holds
    across separate invocations), and the rolling-window wait; the request is
    recorded in the ledger only when it is actually sent.

    M03B adds shared request GROUPS: for every configured group the called
    host belongs to, the group's minimum interval and rolling-window wait are
    enforced on top of the source's own limits, and the request is recorded
    under the group key as well (one ledger row per attempt).
    """

    def __init__(
        self,
        min_interval_seconds: float,
        *,
        sleep: SleepFn,
        monotonic: MonotonicFn,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._min = max(0.0, min_interval_seconds)
        self._sleep = sleep
        self._monotonic = monotonic
        self._now: Callable[[], datetime] = now or (lambda: datetime.now(UTC))
        self._last: float | None = None
        self._remaining: Callable[[], float] | None = None
        self._persisted_last: Callable[[], datetime | None] | None = None
        self._window_wait: Callable[[], float] | None = None
        self._record: Callable[[], None] | None = None
        self._last_recorded = False
        self._recorded_count = 0
        self._groups: tuple[GroupPacing, ...] = ()

    def set_remaining_budget(self, remaining: Callable[[], float] | None) -> None:
        """Runner hook: seconds left in the run budget, or None if unknown."""
        self._remaining = remaining

    def set_pacing_hooks(
        self,
        *,
        persisted_last: Callable[[], datetime | None],
        window_wait: Callable[[], float],
        record: Callable[[], None],
        now: Callable[[], datetime],
        groups: tuple[GroupPacing, ...] = (),
    ) -> None:
        """Install the persistent-ledger hooks (cross-invocation limits)."""
        self._persisted_last = persisted_last
        self._window_wait = window_wait
        self._record = record
        self._now = now
        self._groups = groups

    def required_wait(self) -> float:
        """Seconds of pacing wait required before the next request.

        Pure computation, no side effects (no sleep, no ledger read mutation,
        no budget clamp): the maximum of the in-memory interval, the
        persisted last-request interval, the rolling-window wait and every
        shared group's interval/window wait. The live lookup surface uses it
        to answer a cooldown promptly with zero dispatch.
        """
        now = self._monotonic()
        wait = 0.0
        if self._last is not None and self._min > 0:
            wait = max(wait, self._min - (now - self._last))
        if self._persisted_last is not None and self._min > 0:
            # Cross-invocation spacing: the persisted last request may be from
            # an earlier ingestion invocation, so pace from the wall clock.
            last_wall = self._persisted_last()
            if last_wall is not None:
                wait = max(wait, self._min - (self._now() - last_wall).total_seconds())
        if self._window_wait is not None:
            wait = max(wait, self._window_wait())
        for group in self._groups:
            # Shared provider/host request group: its minimum interval paces
            # from the group's persisted last request, and its rolling window
            # caps the group across all member sources and endpoints.
            last_wall = group.persisted_last()
            if last_wall is not None and group.min_interval_seconds > 0:
                wait = max(
                    wait, group.min_interval_seconds - (self._now() - last_wall).total_seconds()
                )
            wait = max(wait, group.window_wait())
        return wait

    def last_attempt_recorded(self) -> bool:
        """True when the most recent `respect()` actually recorded the outgoing
        request in the ledger. The record happens JUST BEFORE sending, so a
        recorded attempt is exactly a dispatched-and-accounted one; a
        `RunBudgetExceededError` raised during pacing is raised BEFORE
        recording and leaves this False (a refusal with zero dispatch).
        Pure read, no side effects."""
        return self._last_recorded

    def attempts_recorded(self) -> int:
        """How many outgoing attempts this gate has ACCOUNTED (charged to the
        ledger) so far. Pure read, no side effects."""
        return self._recorded_count

    def remaining_budget(self) -> float | None:
        """Seconds left of the runner-installed budget, or None when unknown."""
        if self._remaining is None:
            return None
        return self._remaining()

    def enforce_deadline(self, client: httpx.Client | None = None) -> None:
        """Enforce the elapsed-time budget while a response is being consumed.

        Raises RunBudgetExceededError once the remaining budget is exhausted,
        and shrinks the client's per-read timeout to what is left, so a
        slow-drip response (chunks arriving often enough to avoid the read
        timeout) cannot run past the deadline. Adapters call this between
        streamed chunks (M04E: the live lookup's 10 s cap must hold during
        response consumption, not only before dispatch — otherwise the shared
        writer lock is held past the deadline).
        """
        if self._remaining is None:
            return
        remaining = max(0.0, self._remaining())
        if remaining <= 0:
            raise RunBudgetExceededError("budget exhausted while reading the response")
        if client is not None:
            current = client.timeout
            client.timeout = httpx.Timeout(
                min(current.read if current.read is not None else remaining, remaining),
                connect=min(
                    current.connect if current.connect is not None else remaining, remaining
                ),
            )

    def respect(self, client: httpx.Client | None = None) -> None:
        self._last_recorded = False
        wait = self.required_wait()
        if self._remaining is not None:
            wait = min(wait, max(0.0, self._remaining()))
        if wait > 0:
            self._sleep(wait)
        self._last = self._monotonic()
        if self._remaining is not None and self._remaining() <= 0:
            # Recheck after the pacing wait: do not send a request once
            # the run budget is exhausted.
            raise RunBudgetExceededError("run budget exhausted during request pacing")
        if self._record is not None:
            # The request is sent now: record it in the persistent ledger.
            self._record()
            self._last_recorded = True
            self._recorded_count += 1
        if client is not None and self._remaining is not None:
            # The request timeout must account for time already spent in the
            # pacing wait (in-memory OR persisted cross-invocation pacing):
            # shrink it to what is left of the run budget, including on the
            # first request of a fresh provider.
            remaining = max(0.0, self._remaining())
            current = client.timeout
            client.timeout = httpx.Timeout(
                min(current.read if current.read is not None else remaining, remaining),
                connect=min(
                    current.connect if current.connect is not None else remaining, remaining
                ),
            )


ProviderFactory = Callable[..., Provider]


@runtime_checkable
class ProviderAccounting(Protocol):
    """The PUBLIC, testable accounting contract of a live adapter (M04F).

    Every adapter usable from a live (mode-C) surface exposes its accounting
    through a public `accounting` attribute returning this contract — the live
    service never reaches into private `_gate` state and NEVER assumes a
    charge for an adapter without accounting (`provider_accounting` returns
    None then, and the outcome reports zero accounted attempts).

    "Accounted attempt" means: the attempt was charged to the shared request
    ledger immediately BEFORE the physical outbound request was transmitted.
    An accounted attempt can still fail before transmission; a failure before
    the charge point costs zero. Accounted attempts are reported separately
    from logical tool calls (e.g. MCP `search_jobs` invocations) and from
    observed HTTP requests (physical requests seen at the transport).
    """

    def attempts_recorded(self) -> int:
        """Total attempts accounted (charged) for the current action."""
        ...

    def last_attempt_recorded(self) -> bool:
        """Whether the most recent physical attempt was accounted (charged)."""
        ...


@dataclass(frozen=True)
class GateAccounting:
    """`ProviderAccounting` view over a provider's MinIntervalGate."""

    gate: MinIntervalGate

    def attempts_recorded(self) -> int:
        return self.gate.attempts_recorded()

    def last_attempt_recorded(self) -> bool:
        return self.gate.last_attempt_recorded()


def provider_accounting(provider: Provider) -> ProviderAccounting | None:
    """The provider's public accounting contract, or None when the adapter has
    no accounting (the caller must then report ZERO accounted attempts — never
    an assumed charge)."""
    acc = getattr(provider, "accounting", None)
    if isinstance(acc, ProviderAccounting):
        return acc
    if isinstance(acc, MinIntervalGate):
        return GateAccounting(acc)
    return None


_PROVIDER_FACTORIES: dict[str, ProviderFactory] = {}


def register_provider(kind: str) -> Callable[[ProviderFactory], ProviderFactory]:
    """Register an adapter factory under a provider kind."""

    def decorator(factory: ProviderFactory) -> ProviderFactory:
        _PROVIDER_FACTORIES[kind] = factory
        return factory

    return decorator


@register_provider("freehire")
def _freehire_factory(
    source_config: SourceConfig, *, sleep: SleepFn, monotonic: MonotonicFn
) -> Provider:
    from roleradar.providers.freehire import FreehireProvider

    return FreehireProvider(source_config, sleep=sleep, monotonic=monotonic)


@register_provider("jobicy")
def _jobicy_factory(
    source_config: SourceConfig, *, sleep: SleepFn, monotonic: MonotonicFn
) -> Provider:
    from roleradar.providers.jobicy import JobicyProvider

    return JobicyProvider(source_config, sleep=sleep, monotonic=monotonic)


@register_provider("ashby")
def _ashby_factory(
    source_config: SourceConfig, *, sleep: SleepFn, monotonic: MonotonicFn
) -> Provider:
    from roleradar.providers.ashby import AshbyProvider

    return AshbyProvider(source_config, sleep=sleep, monotonic=monotonic)


@register_provider("lever")
def _lever_factory(
    source_config: SourceConfig, *, sleep: SleepFn, monotonic: MonotonicFn
) -> Provider:
    from roleradar.providers.lever import LeverProvider

    return LeverProvider(source_config, sleep=sleep, monotonic=monotonic)


@register_provider("himalayas")
def _himalayas_factory(
    source_config: SourceConfig, *, sleep: SleepFn, monotonic: MonotonicFn
) -> Provider:
    from roleradar.providers.himalayas import HimalayasProvider

    return HimalayasProvider(source_config, sleep=sleep, monotonic=monotonic)


@register_provider("arbeitnow")
def _arbeitnow_factory(
    source_config: SourceConfig, *, sleep: SleepFn, monotonic: MonotonicFn
) -> Provider:
    from roleradar.providers.arbeitnow import ArbeitnowProvider

    return ArbeitnowProvider(source_config, sleep=sleep, monotonic=monotonic)


@register_provider("remotive")
def _remotive_factory(
    source_config: SourceConfig, *, sleep: SleepFn, monotonic: MonotonicFn
) -> Provider:
    from roleradar.providers.remotive import RemotiveProvider

    return RemotiveProvider(source_config, sleep=sleep, monotonic=monotonic)


@register_provider("remoteok")
def _remoteok_factory(
    source_config: SourceConfig, *, sleep: SleepFn, monotonic: MonotonicFn
) -> Provider:
    from roleradar.providers.remoteok import RemoteOkProvider

    return RemoteOkProvider(source_config, sleep=sleep, monotonic=monotonic)


@register_provider("weworkremotely")
def _wwr_factory(
    source_config: SourceConfig, *, sleep: SleepFn, monotonic: MonotonicFn
) -> Provider:
    from roleradar.providers.weworkremotely import WeWorkRemotelyProvider

    return WeWorkRemotelyProvider(source_config, sleep=sleep, monotonic=monotonic)


@register_provider("jobdanmark")
def _jobdanmark_factory(
    source_config: SourceConfig, *, sleep: SleepFn, monotonic: MonotonicFn
) -> Provider:
    from roleradar.providers.jobdanmark import JobdanmarkProvider

    return JobdanmarkProvider(source_config, sleep=sleep, monotonic=monotonic)


@register_provider("jobbank")
def _jobbank_factory(
    source_config: SourceConfig, *, sleep: SleepFn, monotonic: MonotonicFn
) -> Provider:
    from roleradar.providers.jobbank import JobbankProvider

    return JobbankProvider(source_config, sleep=sleep, monotonic=monotonic)


@register_provider("careersdenmark")
def _careersdenmark_factory(
    source_config: SourceConfig, *, sleep: SleepFn, monotonic: MonotonicFn
) -> Provider:
    from roleradar.providers.careersdenmark import CareersdenmarkProvider

    return CareersdenmarkProvider(source_config, sleep=sleep, monotonic=monotonic)


def build_provider(
    source_config: SourceConfig,
    *,
    sleep: SleepFn = time.sleep,
    monotonic: MonotonicFn = time.monotonic,
) -> Provider:
    """Construct the adapter for a configured source via the kind registry."""
    kind = source_config.provider_kind
    try:
        factory = _PROVIDER_FACTORIES[kind]
    except KeyError:
        raise ValueError(
            f"no adapter registered for kind {kind!r} (source {source_config.source_key!r})"
        ) from None
    return factory(source_config, sleep=sleep, monotonic=monotonic)


def install_pacing_hooks(
    provider: Provider,
    *,
    ledger: RequestLedger,
    source_key: str,
    window_cap: int,
    window_seconds: float,
    host: str | None,
    now: Callable[[], datetime],
    groups: Sequence[tuple[str, int, float, float]] | None = None,
) -> None:
    """Wire a provider's pacing gate to the persistent request ledger.

    After this, the source's minimum request interval and rolling window cap
    are enforced across separate ingestion invocations (M02D), and every sent
    request is recorded. M03B: `groups` carries the configured shared
    request groups (name, window cap, window seconds, min interval) whose
    member hosts include this source's host; their interval and window are
    enforced on top of the source's own limits and the request is recorded
    under the group key too. Providers without a MinIntervalGate (e.g. MCP)
    are left untouched.
    """
    gate = getattr(provider, "_gate", None)
    if not isinstance(gate, MinIntervalGate):
        return

    def persisted_last() -> datetime | None:
        return ledger.last_request_at(source_key)

    def window_wait() -> float:
        return ledger.window_wait(source_key, window_cap, window_seconds)

    group_pacing: list[GroupPacing] = []
    for name, cap, group_window, min_interval in groups or ():

        def make_persisted_last(group_name: str) -> Callable[[], datetime | None]:
            def persisted_last() -> datetime | None:
                return ledger.last_request_at_group(group_name)

            return persisted_last

        def make_window_wait(
            group_name: str, window_cap: int, window_secs: float
        ) -> Callable[[], float]:
            def window_wait() -> float:
                return ledger.window_wait_group(group_name, window_cap, window_secs)

            return window_wait

        group_pacing.append(
            GroupPacing(
                name=name,
                min_interval_seconds=min_interval,
                persisted_last=make_persisted_last(name),
                window_wait=make_window_wait(name, cap, group_window),
            )
        )

    def record() -> None:
        # One ledger row per actual outgoing attempt; the group key marks the
        # shared request group the called host belongs to (hosts are disjoint
        # across groups, so at most one group applies).
        group_key = group_pacing[0].name if group_pacing else None
        ledger.record(source_key, host, group_key=group_key)

    gate.set_pacing_hooks(
        persisted_last=persisted_last,
        window_wait=window_wait,
        record=record,
        now=now,
        groups=tuple(group_pacing),
    )


def pacing_wait(provider: Provider) -> float:
    """The provider gate's currently required pacing wait in seconds (0 when
    the provider has no MinIntervalGate). Pure read: no sleep, no ledger
    write. Used by the M04E live lookup surface to answer cooldowns promptly
    with zero dispatch."""
    gate = getattr(provider, "_gate", None)
    if isinstance(gate, MinIntervalGate):
        return gate.required_wait()
    return 0.0


def is_http_url(value: object) -> bool:
    """Only absolute HTTP(S) links are valid provider links."""
    if not isinstance(value, str) or not value:
        return False
    return value.startswith("http://") or value.startswith("https://")


def raise_for_status_safely(response: httpx.Response) -> None:
    """Map HTTP failures onto the fetch-error taxonomy without logging bodies."""
    if response.status_code < 400:
        return
    if response.status_code == 429:
        retry_after: float | None = None
        header = response.headers.get("retry-after")
        if header is not None:
            try:
                retry_after = max(0.0, float(header))
            except ValueError:
                retry_after = None
        raise ThrottledError("HTTP 429 from provider", retry_after=retry_after)
    if 400 <= response.status_code < 500:
        raise PermanentRequestError(f"HTTP {response.status_code} from provider")
    raise TransportError(f"HTTP {response.status_code} from provider")


def transport_error(exc: httpx.HTTPError) -> TransportError:
    name = type(exc).__name__
    return TransportError(f"transport error: {name}")
