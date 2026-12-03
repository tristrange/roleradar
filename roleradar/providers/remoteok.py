"""Remote OK adapter.

Keyless single `GET {base_url}` returning the newest ~100 jobs as a JSON array
whose FIRST element is the embedded legal notice (it carries no `id`); notice
elements are skipped, not counted as rejected. No pagination/search. Identity
is the numeric `id`. The API's legal notice requires a do-follow link back to
the Remote OK job URL plus a "Remote OK" source mention — the config site_url
credit and the preserved per-job `url`/`apply_url` provide both. `location`
("Worldwide", "US Only", country names, ...) is kept as explicit
candidate-location evidence. A browser-like User-Agent is sent. Description
bodies are never mapped or persisted.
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
    PermanentRequestError,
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
from roleradar.providers.parsing import parse_instant, require_str

BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)


class RemoteOkProvider:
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
        if position is not None:
            raise PermanentRequestError("remote ok feed does not paginate")
        self._gate.respect(client)
        try:
            response = client.get(
                self._base_url, params=dict(scope.params), headers={"User-Agent": BROWSER_UA}
            )
        except httpx.HTTPError as exc:
            raise transport_error(exc) from exc
        raise_for_status_safely(response)
        try:
            payload: Any = response.json()
        except ValueError as exc:
            raise InvalidResponseError("response is not valid JSON") from exc
        return self._parse_page(payload)

    def _parse_page(self, payload: Any) -> ObservationPage:
        if not isinstance(payload, list):
            raise InvalidResponseError("envelope must be a JSON array")
        observations: list[SourceObservation] = []
        rejected: list[RejectedRow] = []
        for index, row in enumerate(payload):
            if isinstance(row, dict) and row.get("id") is None:
                # Embedded legal-notice element: not a job, not a rejection.
                continue
            observation = self._map_row(row, index)
            if isinstance(observation, SourceObservation):
                observations.append(observation)
            else:
                rejected.append(RejectedRow(index=index, reason=observation))
        return ObservationPage(observations=observations, rejected=rejected, next_position=None)

    def _map_row(self, row: Any, index: int) -> SourceObservation | str:
        if not isinstance(row, dict):
            return "row is not an object"
        raw_id = row.get("id")
        if isinstance(raw_id, bool) or not isinstance(raw_id, (int, str)):
            return "missing id"
        external_id = str(raw_id).strip()
        if not external_id:
            return "missing id"
        title = require_str(row.get("position"))
        if title is None:
            return "missing position"
        url = require_str(row.get("url"))
        if url is not None and not is_http_url(url):
            return "invalid url"
        apply_url = require_str(row.get("apply_url"))
        if apply_url is not None and not is_http_url(apply_url):
            return "invalid apply url"

        location = require_str(row.get("location"))
        published = parse_instant(row.get("date"))
        if published is None:
            epoch = row.get("epoch")
            if isinstance(epoch, (int, float)) and not isinstance(epoch, bool):
                published = (datetime.fromtimestamp(epoch, tz=UTC), "second")
        return SourceObservation(
            external_id=external_id,
            title=title,
            employer_label=require_str(row.get("company")),
            work_mode=WorkMode.REMOTE,  # feed-level claim: Remote OK serves remote jobs
            geography_text=location,
            candidate_locations=(location,) if location else None,
            listing_url=url,
            apply_url=apply_url or url,
            published_at=published[0] if published else None,
            published_at_precision=published[1] if published else None,
        )
