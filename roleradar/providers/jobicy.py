"""Jobicy adapter.

Keyless public feed at `/api/jobs`. Identity is the numeric `id`; paging is
opaque via `nextCursor` passed back as the `cursor` parameter. Jobicy asks for
at most one automated pass per hour; RoleRadar enforces a configurable minimum
interval between requests within a pass (one second by default) and honors
`Retry-After`. The feed is Jobicy's remote-jobs feed, so work mode is a
feed-level claim; the `geo` filter is a discovery signal only and never
confirms Denmark eligibility.
"""

from __future__ import annotations

from typing import Any

import httpx

from roleradar.config import SourceConfig
from roleradar.domain import (
    ObservationPage,
    RejectedRow,
    SearchScope,
    SourceObservation,
    WorkMode,
)
from roleradar.providers.base import (
    MonotonicFn,
    SleepFn,
    is_http_url,
    raise_for_status_safely,
    transport_error,
)
from roleradar.providers.parsing import parse_instant, require_str


class JobicyProvider:
    source_key = "jobicy"

    def __init__(
        self,
        config: SourceConfig,
        *,
        sleep: SleepFn,
        monotonic: MonotonicFn,
    ) -> None:
        self._base_url = config.base_url
        self._min_interval = max(0.0, config.min_request_interval_seconds)
        self._sleep = sleep
        self._monotonic = monotonic
        self._last_request_at: float | None = None

    def fetch_page(
        self,
        client: httpx.Client,
        scope: SearchScope,
        position: str | None,
        page_size: int,
    ) -> ObservationPage:
        self._respect_min_interval()
        params: dict[str, str] = dict(scope.params)
        params["count"] = str(page_size)
        if position:
            params["cursor"] = position
        try:
            response = client.get(self._base_url, params=params)
        except httpx.HTTPError as exc:
            raise transport_error(exc) from exc
        raise_for_status_safely(response)
        try:
            payload: Any = response.json()
        except ValueError as exc:
            from roleradar.domain import InvalidResponseError

            raise InvalidResponseError("response is not valid JSON") from exc
        return self._parse_page(payload)

    def _respect_min_interval(self) -> None:
        now = self._monotonic()
        if self._last_request_at is not None and self._min_interval > 0:
            wait = self._min_interval - (now - self._last_request_at)
            if wait > 0:
                self._sleep(wait)
                now = self._monotonic()
        self._last_request_at = now

    def _parse_page(self, payload: Any) -> ObservationPage:
        from roleradar.domain import InvalidResponseError

        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise InvalidResponseError("envelope must be an object with a 'jobs' list")
        jobs: list[Any] = payload["jobs"]

        observations: list[SourceObservation] = []
        rejected: list[RejectedRow] = []
        for index, job in enumerate(jobs):
            observation = self._map_job(job, index)
            if isinstance(observation, SourceObservation):
                observations.append(observation)
            else:
                rejected.append(RejectedRow(index=index, reason=observation))

        has_more = payload.get("hasMore") is True
        next_cursor = require_str(payload.get("nextCursor"))
        next_position: str | None = None
        if jobs and has_more and next_cursor is not None:
            next_position = next_cursor
        return ObservationPage(
            observations=observations, rejected=rejected, next_position=next_position
        )

    def _map_job(self, job: Any, index: int) -> SourceObservation | str:
        if not isinstance(job, dict):
            return "row is not an object"
        raw_id = job.get("id")
        if isinstance(raw_id, bool) or not isinstance(raw_id, (int, str)):
            return "missing id"
        external_id = str(raw_id).strip()
        if not external_id or (isinstance(raw_id, str) and not external_id.isdigit()):
            return "invalid id"
        title = require_str(job.get("jobTitle"))
        if title is None:
            return "missing title"

        url = require_str(job.get("url"))
        if url is not None and not is_http_url(url):
            return "invalid listing url"

        job_types = job.get("jobType")
        employment_type: str | None = None
        if isinstance(job_types, list) and job_types:
            parts = [str(v) for v in job_types if isinstance(v, str) and v]
            employment_type = ", ".join(parts) if parts else None

        published = parse_instant(job.get("pubDate"))
        expires = parse_instant(job.get("expiryDate"))
        geo = require_str(job.get("jobGeo"))
        return SourceObservation(
            external_id=external_id,
            title=title,
            employer_label=require_str(job.get("companyName")),
            location_text=geo,
            # Feed-level claim: this endpoint serves remote roles. Per-listing
            # work mode is not stated, and the geo filter is not eligibility.
            work_mode=WorkMode.REMOTE,
            employment_type=employment_type,
            geography_text=geo,
            listing_url=url,
            apply_url=url,
            published_at=published[0] if published else None,
            published_at_precision=published[1] if published else None,
            expires_at=expires[0] if expires else None,
            expires_at_precision=expires[1] if expires else None,
        )
