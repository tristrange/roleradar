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


def build_provider(
    source_config: SourceConfig,
    *,
    sleep: SleepFn = time.sleep,
    monotonic: MonotonicFn = time.monotonic,
) -> Provider:
    """Construct the adapter for a configured source."""
    if source_config.source_key == "freehire":
        from roleradar.providers.freehire import FreehireProvider

        return FreehireProvider(source_config)
    if source_config.source_key == "jobicy":
        from roleradar.providers.jobicy import JobicyProvider

        return JobicyProvider(source_config, sleep=sleep, monotonic=monotonic)
    raise ValueError(f"no adapter registered for source: {source_config.source_key!r}")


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
