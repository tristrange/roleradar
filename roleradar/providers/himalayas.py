"""Himalayas remote-jobs search adapter.

Keyless `GET {base_url}?country=DK&sort=recent&page=N` (the provider fixes
20/page; `limit` is ignored upstream, so paging is page-based). Identity is
the job `guid` (the canonical Himalayas job URL). The feed is remote-only, so
work mode is a feed-level claim. `locationRestrictions` (empty = worldwide per
the API docs) and `timezoneRestrictions` (UTC offsets) are kept as structured
geography evidence. Terms require the unchanged `applicationLink` for apply and
removal of expired jobs, so rows whose `expiryDate` already elapsed are
excluded (like direct-link-only Ashby rows: not counted as rejected).
Description/excerpt bodies are never mapped or persisted.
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

PAGE_SIZE = 20  # fixed by the provider


def _epoch_to_datetime(value: object) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return datetime.fromtimestamp(value, tz=UTC)


def _format_offset(value: object) -> str | None:
    """Render a numeric UTC offset as a classifier token, e.g. -9.5 -> UTC-9.5."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    sign = "+" if number >= 0 else "-"
    magnitude = abs(number)
    text = f"{magnitude:g}"
    return f"UTC{sign}{text}"


class HimalayasProvider:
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
        return self._parse_page(payload, page=page, now=datetime.now(UTC))

    def _parse_page(self, payload: Any, *, page: int, now: datetime) -> ObservationPage:
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise InvalidResponseError("envelope must be an object with a 'jobs' list")
        jobs: list[Any] = payload["jobs"]
        total = payload.get("totalCount")
        total_count = total if isinstance(total, int) and not isinstance(total, bool) else None

        observations: list[SourceObservation] = []
        rejected: list[RejectedRow] = []
        for index, job in enumerate(jobs):
            observation = self._map_job(job, index, now)
            if observation is None:
                # Already expired on arrival: terms require removal of expired
                # jobs, so the row is excluded without a rejection count.
                continue
            if isinstance(observation, SourceObservation):
                observations.append(observation)
            else:
                rejected.append(RejectedRow(index=index, reason=observation))

        next_position: str | None = None
        raw_offset = payload.get("offset")
        offset = (
            raw_offset
            if isinstance(raw_offset, int) and not isinstance(raw_offset, bool)
            else (page - 1) * PAGE_SIZE
        )
        if jobs and (total_count is None or offset + len(jobs) < total_count):
            next_position = str(page + 1)
        return ObservationPage(
            observations=observations, rejected=rejected, next_position=next_position
        )

    def _map_job(self, job: Any, index: int, now: datetime) -> SourceObservation | str | None:
        if not isinstance(job, dict):
            return "row is not an object"
        external_id = require_str(job.get("guid"))
        if external_id is None:
            return "missing guid"
        title = require_str(job.get("title"))
        if title is None:
            return "missing title"
        apply_url = require_str(job.get("applicationLink"))
        if apply_url is not None and not is_http_url(apply_url):
            return "invalid application link"

        expiry = _epoch_to_datetime(job.get("expiryDate"))
        if expiry is not None and expiry < now:
            return None  # expired on arrival; not persisted (terms)

        raw_locations = job.get("locationRestrictions")
        candidate_locations: tuple[str, ...] | None = None
        if isinstance(raw_locations, list):
            locations = [str(v) for v in raw_locations if isinstance(v, str) and v]
            # The API documents an empty list as "worldwide".
            candidate_locations = tuple(locations) if locations else ("Worldwide",)

        raw_tz = job.get("timezoneRestrictions")
        timezone_restrictions: tuple[str, ...] | None = None
        if isinstance(raw_tz, list):
            offsets = [t for t in (_format_offset(v) for v in raw_tz) if t is not None]
            timezone_restrictions = tuple(offsets) if offsets else None

        published = _epoch_to_datetime(job.get("pubDate"))
        return SourceObservation(
            external_id=external_id,
            title=title,
            employer_label=require_str(job.get("companyName")),
            work_mode=WorkMode.REMOTE,  # feed-level claim: this API serves remote jobs
            employment_type=require_str(job.get("employmentType")),
            geography_text=(
                ", ".join(candidate_locations)
                if candidate_locations and candidate_locations != ("Worldwide",)
                else None
            ),
            candidate_locations=candidate_locations,
            timezone_restrictions=timezone_restrictions,
            # guid is the canonical Himalayas job URL; applicationLink stays
            # the unchanged apply route (terms).
            listing_url=external_id if is_http_url(external_id) else None,
            apply_url=apply_url,
            published_at=published,
            published_at_precision="second" if published else None,
            expires_at=expiry,
            expires_at_precision="second" if expiry else None,
        )
