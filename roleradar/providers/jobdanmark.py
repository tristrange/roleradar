"""Jobdanmark adapter (undocumented frontend JSON API — ships DISABLED,
`disabled-pending-approval` in the source register; interim lookup-only).

`POST {base_url}/{page}` with a JSON body `{locationMode, distance, jobTypes,
filters}` where a free-text scope param `q` becomes a `freetext` filter. The
response carries `items[]` (`title, companyName, companyAddress, jobTypes,
publishedDate, applicationDeadline, url`) plus `totalPages`. Identity is the
slug in the relative `url` (`/job/{slug}`), absolutized against the site
origin for the canonical listing/apply link. Dates are DD-MM-YYYY and keep
day precision. Browser-like headers are sent. Description bodies are never
mapped or persisted.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin

import httpx

from roleradar.config import SourceConfig
from roleradar.domain import (
    PRECISION_DAY,
    InvalidResponseError,
    ObservationPage,
    RejectedRow,
    SearchScope,
    SourceObservation,
    TimestampPrecision,
)
from roleradar.providers.base import (
    MinIntervalGate,
    MonotonicFn,
    SleepFn,
    is_http_url,
    raise_for_status_safely,
    transport_error,
)
from roleradar.providers.parsing import require_str

BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)


def _parse_dd_mm_yyyy(value: object) -> tuple[datetime, TimestampPrecision] | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.strptime(value.strip(), "%d-%m-%Y").replace(tzinfo=UTC)
    except ValueError:
        return None
    return parsed, PRECISION_DAY


class JobdanmarkProvider:
    def __init__(
        self,
        config: SourceConfig,
        *,
        sleep: SleepFn = time.sleep,
        monotonic: MonotonicFn = time.monotonic,
    ) -> None:
        self.source_key = config.source_key
        self._base_url = config.base_url.rstrip("/")
        self._site_origin = config.site_url.rstrip("/") or config.base_url
        self._gate = MinIntervalGate(
            config.min_request_interval_seconds, sleep=sleep, monotonic=monotonic
        )

    def set_remaining_budget(self, remaining: Callable[[], float]) -> None:
        self._gate.set_remaining_budget(remaining)

    def fetch_page(
        self,
        client: httpx.Client,
        scope: SearchScope,
        position: str | None,
        page_size: int,
    ) -> ObservationPage:
        self._gate.respect(client)
        page = int(position) if position else 1
        query = scope.params.get("q", "").strip()
        filters: list[dict[str, object]] = []
        if query:
            filters.append({"type": "freetext", "value": query, "displayText": query})
        body = {"locationMode": "Text", "distance": 50, "jobTypes": [], "filters": filters}
        headers = {"User-Agent": BROWSER_UA, "Referer": f"{self._site_origin}/"}
        try:
            response = client.post(f"{self._base_url}/{page}", json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise transport_error(exc) from exc
        raise_for_status_safely(response)
        try:
            payload: Any = response.json()
        except ValueError as exc:
            raise InvalidResponseError("response is not valid JSON") from exc
        return self._parse_page(payload, page=page)

    def _parse_page(self, payload: Any, *, page: int) -> ObservationPage:
        if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
            raise InvalidResponseError("envelope must be an object with an 'items' list")
        items: list[Any] = payload["items"]
        total_pages = payload.get("totalPages")
        total_pages = (
            total_pages
            if isinstance(total_pages, int) and not isinstance(total_pages, bool)
            else None
        )
        observations: list[SourceObservation] = []
        rejected: list[RejectedRow] = []
        for index, item in enumerate(items):
            observation = self._map_item(item, index)
            if isinstance(observation, SourceObservation):
                observations.append(observation)
            else:
                rejected.append(RejectedRow(index=index, reason=observation))
        next_position = (
            str(page + 1) if items and (total_pages is None or page < total_pages) else None
        )
        return ObservationPage(
            observations=observations, rejected=rejected, next_position=next_position
        )

    def _map_item(self, item: Any, index: int) -> SourceObservation | str:
        if not isinstance(item, dict):
            return "row is not an object"
        raw_url = require_str(item.get("url"))
        if raw_url is None:
            return "missing url"
        slug = raw_url.rstrip("/").rsplit("/", 1)[-1] if "/job/" in raw_url else None
        if not slug:
            return "url is not a /job/ listing"
        title = require_str(item.get("title"))
        if title is None:
            return "missing title"
        canonical = urljoin(self._site_origin + "/", raw_url)
        if not is_http_url(canonical):
            return "invalid listing url"

        job_types = item.get("jobTypes")
        employment_type: str | None = None
        if isinstance(job_types, list) and job_types:
            parts = [str(v) for v in job_types if isinstance(v, str) and v]
            employment_type = ", ".join(parts) if parts else None

        published = _parse_dd_mm_yyyy(item.get("publishedDate"))
        deadline = _parse_dd_mm_yyyy(item.get("applicationDeadline"))
        address = require_str(item.get("companyAddress"))
        return SourceObservation(
            external_id=slug,
            title=title,
            employer_label=require_str(item.get("companyName")),
            location_text=address,
            employment_type=employment_type,
            geography_text=address,
            listing_url=canonical,
            apply_url=canonical,
            published_at=published[0] if published else None,
            published_at_precision=published[1] if published else None,
            expires_at=deadline[0] if deadline else None,
            expires_at_precision=deadline[1] if deadline else None,
        )
