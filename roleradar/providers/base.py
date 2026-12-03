"""The synchronous provider contract.

An adapter owns its protocol: URLs, pagination, rate limits, envelope
validation, and mapping into :class:`ObservationPage`. The ingestion service
owns paging order, budgets, and retries. HTTP details never cross this
boundary.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Protocol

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


class MinIntervalGate:
    """Enforces a source's minimum delay between requests.

    The interval belongs to the provider instance (one per run), so it paces
    every request of that source regardless of the selected search scope. The
    runner installs a remaining-budget hook (`set_remaining_budget`), and the
    pacing wait is capped by it: pacing never sleeps past the run budget, and
    no request is sent once the budget is exhausted.
    """

    def __init__(
        self,
        min_interval_seconds: float,
        *,
        sleep: SleepFn,
        monotonic: MonotonicFn,
    ) -> None:
        self._min = max(0.0, min_interval_seconds)
        self._sleep = sleep
        self._monotonic = monotonic
        self._last: float | None = None
        self._remaining: Callable[[], float] | None = None

    def set_remaining_budget(self, remaining: Callable[[], float] | None) -> None:
        """Runner hook: seconds left in the run budget, or None if unknown."""
        self._remaining = remaining

    def respect(self, client: httpx.Client | None = None) -> None:
        now = self._monotonic()
        if self._last is not None and self._min > 0:
            wait = self._min - (now - self._last)
            if self._remaining is not None:
                wait = min(wait, max(0.0, self._remaining()))
            if wait > 0:
                self._sleep(wait)
                now = self._monotonic()
            self._last = now
            if self._remaining is not None and self._remaining() <= 0:
                # Recheck after the pacing wait: do not send a request once
                # the run budget is exhausted.
                raise RunBudgetExceededError("run budget exhausted during request pacing")
            if client is not None and self._remaining is not None:
                # The request timeout must account for time already spent in
                # the pacing wait: shrink it to what is left of the run budget.
                remaining = max(0.0, self._remaining())
                current = client.timeout
                client.timeout = httpx.Timeout(
                    min(current.read if current.read is not None else remaining, remaining),
                    connect=min(
                        current.connect if current.connect is not None else remaining, remaining
                    ),
                )
        else:
            self._last = now


ProviderFactory = Callable[..., Provider]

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
