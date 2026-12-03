"""Freehire adapter.

Keyless GET search API. Identity is `public_slug`; paging is offset-based
(the provider ignores `page`, so RoleRadar always uses `offset`). Search
filters are run scope. `meta.ignored_params` is surfaced by the provider when
it drops parameters; RoleRadar does not rely on ignored parameters.
"""

from __future__ import annotations

import time
from collections.abc import Callable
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
    MinIntervalGate,
    MonotonicFn,
    SleepFn,
    is_http_url,
    raise_for_status_safely,
    transport_error,
)
from roleradar.providers.parsing import parse_instant, require_str

_WORK_MODES = {
    "remote": WorkMode.REMOTE,
    "hybrid": WorkMode.HYBRID,
    "onsite": WorkMode.ONSITE,
}


class FreehireProvider:
    source_key = "freehire"

    def __init__(
        self,
        config: SourceConfig,
        *,
        sleep: SleepFn = time.sleep,
        monotonic: MonotonicFn = time.monotonic,
    ) -> None:
        self._base_url = config.base_url
        # Source-level request pacing (e.g. nginx 2 req/s on offset requests);
        # applies across all named scopes of this source.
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
        offset = int(position) if position else 0
        params: dict[str, str] = dict(scope.params)
        params["limit"] = str(page_size)
        params["offset"] = str(offset)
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
        return self._parse_page(
            payload, scope_params=scope.params, offset=offset, page_size=page_size
        )

    def _parse_page(
        self, payload: Any, *, scope_params: dict[str, str], offset: int, page_size: int
    ) -> ObservationPage:
        from roleradar.domain import InvalidResponseError

        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise InvalidResponseError("envelope must be an object with a 'data' list")
        rows: list[Any] = payload["data"]
        meta = payload.get("meta")
        total: int | None = None
        if isinstance(meta, dict) and isinstance(meta.get("total"), int):
            total = meta["total"]
        self._reject_ignored_scope_params(meta, scope_params)

        observations: list[SourceObservation] = []
        rejected: list[RejectedRow] = []
        for index, row in enumerate(rows):
            observation = self._map_row(row, index)
            if isinstance(observation, SourceObservation):
                observations.append(observation)
            else:
                rejected.append(RejectedRow(index=index, reason=observation))

        next_position: str | None = None
        if rows and (total is None or offset + len(rows) < total):
            next_position = str(offset + page_size)
        return ObservationPage(
            observations=observations, rejected=rejected, next_position=next_position
        )

    def _reject_ignored_scope_params(self, meta: Any, scope_params: dict[str, str]) -> None:
        """Fail the page when the provider dropped a configured scope parameter.

        The register notes that Freehire ignores some parameters (e.g. `page`);
        if a parameter RoleRadar configured was ignored, the response is not an
        observation of the requested scope and must not be persisted as one.
        """
        from roleradar.domain import InvalidResponseError

        if not isinstance(meta, dict):
            return
        ignored = meta.get("ignored_params")
        names: set[str] = set()
        if isinstance(ignored, list):
            names = {str(item) for item in ignored}
        elif isinstance(ignored, dict):
            names = {str(key) for key in ignored}
        dropped = sorted(names & set(scope_params))
        if dropped:
            raise InvalidResponseError(
                f"provider ignored configured scope parameters: {', '.join(dropped)}"
            )

    def _map_row(self, row: Any, index: int) -> SourceObservation | str:
        if not isinstance(row, dict):
            return "row is not an object"
        external_id = require_str(row.get("public_slug"))
        if external_id is None:
            return "missing public_slug"
        title = require_str(row.get("title"))
        if title is None:
            return "missing title"

        listing_url = require_str(row.get("url"))
        if listing_url is not None and not is_http_url(listing_url):
            return "invalid listing url"
        apply_url = require_str(row.get("apply_url"))
        if apply_url is not None and not is_http_url(apply_url):
            return "invalid apply url"

        raw_mode = require_str(row.get("work_mode"))
        if raw_mode is not None and raw_mode.lower() in _WORK_MODES:
            work_mode = _WORK_MODES[raw_mode.lower()]
        elif row.get("remote") is True:
            work_mode = WorkMode.REMOTE
        else:
            work_mode = WorkMode.UNKNOWN

        engagement = row.get("engagement")
        employment_type = None
        if isinstance(engagement, list):
            employment_type = require_str(engagement[0]) if engagement else None

        geo_parts: list[str] = []
        for key in ("cities", "metros", "countries", "regions"):
            values = row.get(key)
            if isinstance(values, list):
                geo_parts.extend(str(v) for v in values if isinstance(v, str) and v)

        published = parse_instant(row.get("posted_at"))
        # Provider-side created_at/last_seen_at stay provider claims and are not
        # RoleRadar observations; only publication data is persisted.
        return SourceObservation(
            external_id=external_id,
            title=title,
            employer_label=require_str(row.get("company")),
            location_text=require_str(row.get("location")),
            work_mode=work_mode,
            employment_type=employment_type,
            geography_text=", ".join(geo_parts) if geo_parts else None,
            upstream_source=require_str(row.get("source")),
            upstream_external_id=require_str(row.get("external_id")),
            listing_url=listing_url,
            apply_url=apply_url,
            published_at=published[0] if published else None,
            published_at_precision=published[1] if published else None,
        )
