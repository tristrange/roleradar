"""Arbeitnow job-board API adapter.

Keyless `GET {base_url}?page=N` (300/page, page-based; `links.next`/`meta`
report pagination). No server-side geo/search filter: Denmark relevance is
evaluated read-side on `location` + `remote`. Identity is the `slug`. Terms
require a link back to arbeitnow.com (config site_url provides the credit);
listings vanish after expiry/30 days, so disappearance is not closure.
Description bodies are never mapped or persisted.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx

from roleradar.config import SourceConfig
from roleradar.domain import (
    InvalidResponseError,
    ObservationPage,
    RejectedRow,
    SearchScope,
    SourceObservation,
    WorkMode,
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


class ArbeitnowProvider:
    def __init__(
        self,
        config: SourceConfig,
        *,
        sleep: SleepFn = time.sleep,
        monotonic: MonotonicFn = time.monotonic,
    ) -> None:
        self.source_key = config.source_key
        self._base_url = config.base_url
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
        params: dict[str, str] = dict(scope.params)
        page = int(position) if position else 1
        params["page"] = str(page)
        try:
            response = client.get(self._base_url, params=params)
        except httpx.HTTPError as exc:
            raise transport_error(exc) from exc
        raise_for_status_safely(response)
        try:
            payload: Any = response.json()
        except ValueError as exc:
            raise InvalidResponseError("response is not valid JSON") from exc
        return self._parse_page(payload, page=page)

    def _parse_page(self, payload: Any, *, page: int) -> ObservationPage:
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise InvalidResponseError("envelope must be an object with a 'data' list")
        rows: list[Any] = payload["data"]
        observations: list[SourceObservation] = []
        rejected: list[RejectedRow] = []
        for index, row in enumerate(rows):
            observation = self._map_row(row, index)
            if isinstance(observation, SourceObservation):
                observations.append(observation)
            else:
                rejected.append(RejectedRow(index=index, reason=observation))
        links = payload.get("links")
        has_next = isinstance(links, dict) and isinstance(links.get("next"), str) and links["next"]
        next_position = str(page + 1) if rows and has_next else None
        return ObservationPage(
            observations=observations, rejected=rejected, next_position=next_position
        )

    def _map_row(self, row: Any, index: int) -> SourceObservation | str:
        if not isinstance(row, dict):
            return "row is not an object"
        external_id = require_str(row.get("slug"))
        if external_id is None:
            return "missing slug"
        title = require_str(row.get("title"))
        if title is None:
            return "missing title"
        url = require_str(row.get("url"))
        if url is not None and not is_http_url(url):
            return "invalid url"

        work_mode = WorkMode.REMOTE if row.get("remote") is True else WorkMode.UNKNOWN
        job_types = row.get("job_types")
        employment_type: str | None = None
        if isinstance(job_types, list) and job_types:
            parts = [str(v) for v in job_types if isinstance(v, str) and v]
            employment_type = ", ".join(parts) if parts else None

        created = row.get("created_at")
        published: datetime | None = None
        if isinstance(created, (int, float)) and not isinstance(created, bool):
            published = datetime.fromtimestamp(created, tz=UTC)

        location = require_str(row.get("location"))
        return SourceObservation(
            external_id=external_id,
            title=title,
            employer_label=require_str(row.get("company_name")),
            location_text=location,
            work_mode=work_mode,
            employment_type=employment_type,
            geography_text=location,
            listing_url=url,
            apply_url=url,
            published_at=published,
            published_at_precision="second" if published else None,
        )
