"""Ashby public job-board adapter.

Keyless `GET {base_url}/{board}` returns the whole board in one response, so
one `fetch_page` returns the entire board as a single page with no continuation.
The board name comes from `[sources.<key>.adapter] board = "..."`; the config
key (e.g. `ashby-teton`) is the occurrence namespace because Ashby job IDs are
unique only per board. `isListed=false` postings are direct-link-only: they are
excluded from the feed without counting as rejected rows, so a healthy board
run stays `completed`. A complete successful snapshot records
`snapshot=complete_board` in the run scope; absence from it is NOT closure —
missing/recheck and closure transitions are M03 lifecycle work (ADR 0002).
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

_WORKPLACE_TYPES = {
    "onsite": WorkMode.ONSITE,
    "hybrid": WorkMode.HYBRID,
    "remote": WorkMode.REMOTE,
}


class AshbyProvider:
    def __init__(
        self,
        config: SourceConfig,
        *,
        sleep: SleepFn = time.sleep,
        monotonic: MonotonicFn = time.monotonic,
    ) -> None:
        self.source_key = config.source_key
        self._base_url = config.base_url.rstrip("/")
        board = config.adapter.get("board", "").strip()
        if not board:
            raise ValueError(
                f"source {config.source_key!r}: adapter.board is required for kind 'ashby'"
            )
        self._board = board
        self._employer_label = config.adapter.get("employer_label") or None
        # No published rate limit for the posting API; self-throttle per board.
        self._gate = MinIntervalGate(
            config.min_request_interval_seconds, sleep=sleep, monotonic=monotonic
        )

    def set_remaining_budget(self, remaining: Callable[[], float]) -> None:
        """Runner hook: seconds left in the run budget; pacing stays within it."""
        self._gate.set_remaining_budget(remaining)

    def fetch_page(
        self,
        client: httpx.Client,
        scope: SearchScope,
        position: str | None,
        page_size: int,
    ) -> ObservationPage:
        if position is not None:
            # Boards are single-shot; the runner also rejects repeated positions.
            raise PermanentRequestError("ashby board pages do not paginate")
        self._gate.respect(client)
        url = f"{self._base_url}/{self._board}"
        try:
            response = client.get(url)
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
            # Direct-link-only postings are not part of the public feed. They
            # are excluded without a rejection count so a healthy board run
            # is not marked partial.
            if isinstance(job, dict) and job.get("isListed") is False:
                continue
            observation = self._map_job(job, index)
            if isinstance(observation, SourceObservation):
                observations.append(observation)
            else:
                rejected.append(RejectedRow(index=index, reason=observation))
        # Whole board in one page: no continuation.
        return ObservationPage(observations=observations, rejected=rejected, next_position=None)

    def _map_job(self, job: Any, index: int) -> SourceObservation | str:
        if not isinstance(job, dict):
            return "row is not an object"
        external_id = require_str(job.get("id"))
        if external_id is None:
            return "missing id"
        title = require_str(job.get("title"))
        if title is None:
            return "missing title"

        listing_url = require_str(job.get("jobUrl"))
        if listing_url is not None and not is_http_url(listing_url):
            return "invalid listing url"
        apply_url = require_str(job.get("applyUrl"))
        if apply_url is not None and not is_http_url(apply_url):
            return "invalid apply url"

        raw_type = require_str(job.get("workplaceType"))
        if raw_type is not None and raw_type.lower() in _WORKPLACE_TYPES:
            work_mode = _WORKPLACE_TYPES[raw_type.lower()]
        elif job.get("isRemote") is True:
            work_mode = WorkMode.REMOTE
        else:
            work_mode = WorkMode.UNKNOWN

        geo_parts: list[str] = []
        address = job.get("address")
        if isinstance(address, dict):
            postal = address.get("postalAddress")
            if isinstance(postal, dict):
                for key in ("addressLocality", "addressRegion", "addressCountry"):
                    value = require_str(postal.get(key))
                    if value:
                        geo_parts.append(value)
        # Secondary locations on multi-location postings are preserved as
        # geography evidence alongside the primary address.
        secondary = job.get("secondaryLocations")
        if isinstance(secondary, list):
            for value in secondary:
                text = require_str(value)
                if text:
                    geo_parts.append(text)

        published = parse_instant(job.get("publishedAt"))
        return SourceObservation(
            external_id=external_id,
            title=title,
            employer_label=self._employer_label,
            location_text=require_str(job.get("location")),
            work_mode=work_mode,
            employment_type=require_str(job.get("employmentType")),
            geography_text=", ".join(geo_parts) if geo_parts else None,
            listing_url=listing_url,
            apply_url=apply_url,
            published_at=published[0] if published else None,
            published_at_precision=published[1] if published else None,
        )
