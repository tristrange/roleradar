"""Jobicy adapter.

Keyless public feed at `/api/jobs`. Identity is the numeric `id`; paging is
opaque via `nextCursor` passed back as the `cursor` parameter. Jobicy asks for
at most one automated pass per hour; RoleRadar enforces a configurable minimum
interval between requests within a pass (one second by default) and honors
`Retry-After`. The feed is Jobicy's remote-jobs feed, so work mode is a
feed-level claim. The `geo` QUERY filter is a discovery signal only and never
confirms Denmark eligibility. The per-job `jobGeo` field IS the provider-stated
candidate-location restriction: it is mapped to `candidate_locations` so the
deterministic classifier (`roleradar.catalog.geo`) can classify Denmark
eligibility from it. It is also preserved in `location_text`/`geography_text`
for search and display; Jobicy is not in `WORKPLACE_LOCATION_KINDS`, so those
fields never supply a workplace.

M03B adds the documented batch status route `GET {base_url}/status?ids=...`
(1-100 known positive numeric IDs, shared quota with the feed, refreshed
~every 10 min upstream). `fetch_status_batch` validates the envelope, the
EXACT requested ID set, enum values, duplicates and the response time against
the configured freshness budget at receipt; an invalid batch raises and is
never partially applied. `unknown` means recheck. The call goes through the
same pacing gate (source limits + shared request groups), so status checks
only ever run inside the source's own eligible pass — never a parallel
poller — and never follow arbitrary stored links.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import httpx

from roleradar.config import SourceConfig
from roleradar.domain import (
    InvalidResponseError,
    ObservationPage,
    RejectedRow,
    SearchScope,
    SourceObservation,
    StatusBatch,
    StatusResult,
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

_STATUS_VALUES = {"active", "closed", "unknown"}
# Tolerated clock skew when validating the provider-stated response time.
_MAX_CLOCK_SKEW_SECONDS = 300.0


def _cache_age_seconds(headers: Any) -> float | None:
    """Reported HTTP cache age (`Age` header) in seconds, when supplied."""
    try:
        raw = headers.get("age")
    except AttributeError:
        return None
    if raw is None:
        return None
    try:
        age = float(raw)
    except (TypeError, ValueError):
        return None
    return age if age >= 0 else None


class JobicyProvider:
    source_key = "jobicy"

    def __init__(
        self,
        config: SourceConfig,
        *,
        sleep: SleepFn,
        monotonic: MonotonicFn,
    ) -> None:
        self._base_url = config.base_url.rstrip("/")
        self._status_path = config.adapter.get("status_path", "/status")
        self._freshness_budget = config.availability.status_freshness_budget_seconds
        # Source-level request pacing; applies across all named scopes and
        # across the feed/status endpoints (shared request group).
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
        self._gate.respect(client)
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
            raise InvalidResponseError("response is not valid JSON") from exc
        return self._parse_page(payload)

    def fetch_status_batch(
        self,
        client: httpx.Client,
        ids: list[str],
        *,
        now: datetime,
    ) -> StatusBatch:
        """Fetch and validate one batch of direct listing statuses.

        Only known positive numeric IDs from Jobicy's own namespace, at most
        100 per request. The response must carry the exact requested ID set
        with valid enum values, no duplicate/extra rows, and a `checkedAt`
        inside the freshness budget at receipt (and not implausibly in the
        future), judged against the cache-adjusted evidence time when an
        `Age` header is present. Any violation fails the whole batch with
        nothing applied.
        """
        if not ids or len(ids) > 100:
            raise InvalidResponseError("status batch must contain 1-100 IDs")
        for external_id in ids:
            if not external_id.isdigit() or external_id == "0":
                raise InvalidResponseError("status batch IDs must be positive integers")
        self._gate.respect(client)
        url = f"{self._base_url}{self._status_path}"
        try:
            response = client.get(url, params={"ids": ",".join(ids)})
        except httpx.HTTPError as exc:
            raise transport_error(exc) from exc
        raise_for_status_safely(response)
        try:
            payload: Any = response.json()
        except ValueError as exc:
            raise InvalidResponseError("status response is not valid JSON") from exc
        return self._parse_status(payload, ids, receipt_at=now, headers=response.headers)

    def _parse_status(
        self, payload: Any, requested_ids: list[str], *, receipt_at: datetime, headers: Any
    ) -> StatusBatch:
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise InvalidResponseError("status envelope must be an object with a 'jobs' list")
        checked = parse_instant(payload.get("checkedAt"))
        if checked is None or checked[1] != "second":
            raise InvalidResponseError("status response must carry a valid 'checkedAt' instant")
        checked_at = checked[0]
        budget = self._freshness_budget
        # Freshness is judged against the cache-adjusted evidence time: when
        # the response was served from a cache (`Age` header), the statuses
        # were actually produced that many seconds before receipt, so a fresh
        # `checkedAt` on a stale cached body is still stale evidence.
        cache_age = _cache_age_seconds(headers)
        evidence_at = checked_at
        if cache_age is not None:
            evidence_at = min(checked_at, receipt_at - timedelta(seconds=cache_age))
        if evidence_at < receipt_at - timedelta(seconds=budget):
            raise InvalidResponseError("status response is outside the freshness budget at receipt")
        if checked_at > receipt_at + timedelta(seconds=_MAX_CLOCK_SKEW_SECONDS):
            raise InvalidResponseError("status response 'checkedAt' is implausibly in the future")
        requested = set(requested_ids)
        results: list[StatusResult] = []
        seen: set[str] = set()
        for row in payload["jobs"]:
            if not isinstance(row, dict):
                raise InvalidResponseError("status row is not an object")
            raw_id = row.get("id")
            if isinstance(raw_id, bool) or not isinstance(raw_id, (int, str)):
                raise InvalidResponseError("status row has an invalid id")
            external_id = str(raw_id).strip()
            if not external_id.isdigit() or external_id == "0":
                raise InvalidResponseError("status row has a non-positive id")
            status = row.get("status")
            if not isinstance(status, str) or status not in _STATUS_VALUES:
                raise InvalidResponseError("status row has an invalid status enum")
            if external_id in seen:
                raise InvalidResponseError("status response has a duplicate row")
            if external_id not in requested:
                raise InvalidResponseError("status response has an extra row")
            seen.add(external_id)
            results.append(
                StatusResult(
                    external_id=external_id,
                    status=status,  # type: ignore[arg-type]
                    response_at=checked_at,
                    cache_age_seconds=cache_age,
                )
            )
        if seen != requested:
            raise InvalidResponseError("status response is missing requested IDs")
        return StatusBatch(results=tuple(sorted(results, key=lambda r: r.external_id)))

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
            # jobGeo is the provider-stated candidate-location restriction
            # (ARCHITECTURE.md: "Jobicy jobGeo" is a candidate_locations
            # example). The geo query filter remains a discovery signal only;
            # this per-job field is the explicit restriction evidence the
            # deterministic classifier reads.
            candidate_locations=(geo,) if geo else None,
            listing_url=url,
            apply_url=url,
            published_at=published[0] if published else None,
            published_at_precision=published[1] if published else None,
            expires_at=expires[0] if expires else None,
            expires_at_precision=expires[1] if expires else None,
        )
