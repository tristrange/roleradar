"""Remotive remote-jobs adapter.

Keyless single `GET {base_url}` with scope params (`search`, `category`,
`limit`, ...); the response is an object whose `jobs` list carries the rows
(the `0-legal-notice`/`00-warning` keys are provider metadata, not jobs, and
are never read). No pagination: one page per run. Identity is the numeric
`id`. Terms require a link back + mention (config site_url credit) and advise
at most ~4 requests/day, >2/min blocked — encoded as source-level cadence
(min_run_interval_seconds) and request interval in config.
`candidate_required_location` is kept as explicit candidate-location evidence.
Description bodies are never mapped or persisted.
"""

from __future__ import annotations

import time
from collections.abc import Callable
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
from roleradar.providers.parsing import parse_instant, require_str


class RemotiveProvider:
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
            # Single-shot feed; the runner also rejects repeated positions.
            from roleradar.domain import PermanentRequestError

            raise PermanentRequestError("remotive feed does not paginate")
        self._gate.respect(client)
        params: dict[str, str] = dict(scope.params)
        params.setdefault("limit", str(page_size))
        try:
            response = client.get(self._base_url, params=params)
        except httpx.HTTPError as exc:
            raise transport_error(exc) from exc
        raise_for_status_safely(response)
        try:
            payload: Any = response.json()
        except ValueError as exc:
            raise InvalidResponseError("response is not valid JSON") from exc
        return self._parse_page(payload)

    def _parse_page(self, payload: Any) -> ObservationPage:
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise InvalidResponseError("envelope must be an object with a 'jobs' list")
        observations: list[SourceObservation] = []
        rejected: list[RejectedRow] = []
        for index, job in enumerate(payload["jobs"]):
            observation = self._map_job(job, index)
            if isinstance(observation, SourceObservation):
                observations.append(observation)
            else:
                rejected.append(RejectedRow(index=index, reason=observation))
        # No pagination: the whole (bounded) result is one page.
        return ObservationPage(observations=observations, rejected=rejected, next_position=None)

    def _map_job(self, job: Any, index: int) -> SourceObservation | str:
        if not isinstance(job, dict):
            return "row is not an object"
        raw_id = job.get("id")
        if isinstance(raw_id, bool) or not isinstance(raw_id, (int, str)):
            return "missing id"
        external_id = str(raw_id).strip()
        if not external_id:
            return "missing id"
        title = require_str(job.get("title"))
        if title is None:
            return "missing title"
        url = require_str(job.get("url"))
        if url is not None and not is_http_url(url):
            return "invalid url"

        candidate_location = require_str(job.get("candidate_required_location"))
        published = parse_instant(job.get("publication_date"))
        return SourceObservation(
            external_id=external_id,
            title=title,
            employer_label=require_str(job.get("company_name")),
            work_mode=WorkMode.REMOTE,  # feed-level claim: remote jobs API
            employment_type=require_str(job.get("job_type")),
            geography_text=candidate_location,
            candidate_locations=(candidate_location,) if candidate_location else None,
            listing_url=url,
            apply_url=url,
            published_at=published[0] if published else None,
            published_at_precision=published[1] if published else None,
        )
