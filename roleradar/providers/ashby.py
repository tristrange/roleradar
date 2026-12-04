"""Ashby public job-board adapter.

Keyless `GET {base_url}/{board}` returns the whole board in one response, so
one `fetch_page` returns the entire board as a single page with no continuation.
M04A (ADR 0006): the board binding is resolved through the typed registry —
the source namespace must be a registered `[[boards]]` entry, `base_url` must
equal the registry endpoint origin for the board's (vendor, family, region)
and `adapter.board` must equal the registered tenant (both validated at config
load); the occurrence namespace is the registered board namespace (e.g.
`ashby-teton`) because Ashby job IDs are unique only per board.
`isListed=false` postings are direct-link-only: they are
excluded from the feed without counting as rejected rows, so a healthy board
run stays `completed`, but their IDs stay in the snapshot's raw membership for
coverage accounting (M03B).

When the run scope declares `snapshot=complete_board`, the parsed page carries
a `BoardSnapshot` with the RAW membership (listed + unlisted IDs), duplicate-
ID drift and wrong-tenant/foreign-host evidence. The scope parameter declares
intent alone: completeness requires the validated envelope AND a committed
page, so absence from a snapshot only becomes a missing/recheck fact after the
lifecycle writer validates coverage against the trusted baseline (ADR 0005).
Absence is never closure.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx

from roleradar.config import SourceConfig
from roleradar.domain import (
    BoardSnapshot,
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
from roleradar.registry import PostingHostProfile, parse_posting_url

if TYPE_CHECKING:
    from roleradar.catalog.planner import MatchingConfig

_WORKPLACE_TYPES = {
    "onsite": WorkMode.ONSITE,
    "hybrid": WorkMode.HYBRID,
    "remote": WorkMode.REMOTE,
}

# Fallback when the runner has not installed a MatchingConfig: the built-in
# typed Ashby posting-host profile (same as the registry's ashby profile).
_DEFAULT_ASHBY_PROFILE = PostingHostProfile(
    vendor="ashby",
    host="jobs.ashbyhq.com",
    region="global",
    pattern=re.compile(
        r"^https://jobs\.ashbyhq\.com/(?P<tenant>[a-z0-9][a-z0-9-]*)"
        r"/(?P<id>[0-9a-fA-F-]{36})(?:/apply)?$"
    ),
)


def _host_of(url: str) -> str | None:
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    return host.lower() if host else None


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
        # Typed ATS posting rules (set by the runner via set_matching) used for
        # wrong-tenant evidence on jobUrl.
        self._mc: MatchingConfig | None = None
        # No published rate limit for the posting API; self-throttle per board.
        self._gate = MinIntervalGate(
            config.min_request_interval_seconds, sleep=sleep, monotonic=monotonic
        )

    def set_matching(self, matching: MatchingConfig | None) -> None:
        """Runner hook: typed ATS rules for snapshot tenant validation."""
        self._mc = matching

    def set_remaining_budget(self, remaining: Callable[[], float]) -> None:
        """Runner hook: seconds left in the run budget; pacing stays within it."""
        self._gate.set_remaining_budget(remaining)

    def _ashby_profile(self) -> PostingHostProfile:
        if self._mc is not None:
            for profile in self._mc.ats_profiles:
                if profile.vendor == "ashby":
                    return profile
        return _DEFAULT_ASHBY_PROFILE

    def _expected_tenant(self) -> str:
        """The registered board's tenant for this namespace (ADR 0006)."""
        if self._mc is not None:
            binding = self._mc.boards.get(self.source_key)
            if binding is not None:
                return binding.tenant
        return self._board

    def _url_drift(self, job: dict[str, Any]) -> str | None:
        """Wrong-tenant / foreign-host evidence on one row's posting URL."""
        url = require_str(job.get("jobUrl"))
        if url is None or not is_http_url(url):
            return None  # row-level validation handles malformed URLs
        profile = self._ashby_profile()
        host = _host_of(url)
        if host == profile.host:
            parsed = parse_posting_url(profile, url)
            # Only POSITIVE evidence counts: a URL that strictly parses as a
            # posting of a different registered tenant is wrong-tenant
            # evidence; a non-posting path on the vendor host is not.
            if parsed is not None and parsed[0] != self._expected_tenant():
                return "wrong_tenant"
            return None
        return "foreign_listing_host"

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
        return self._parse_page(payload, scope)

    def _parse_page(self, payload: Any, scope: SearchScope) -> ObservationPage:
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise InvalidResponseError("envelope must be an object with a 'jobs' list")
        observations: list[SourceObservation] = []
        rejected: list[RejectedRow] = []
        raw_ids: list[str] = []
        unlisted_ids: list[str] = []
        drift: set[str] = set()
        seen: set[str] = set()
        for index, job in enumerate(payload["jobs"]):
            # Direct-link-only postings are not part of the public feed. They
            # are excluded without a rejection count so a healthy board run
            # is not marked partial, but their IDs stay in the raw membership.
            if isinstance(job, dict) and job.get("isListed") is False:
                external_id = require_str(job.get("id"))
                if external_id is None:
                    rejected.append(RejectedRow(index=index, reason="missing id"))
                    continue
                if external_id in seen:
                    drift.add("duplicate_id")
                seen.add(external_id)
                raw_ids.append(external_id)
                unlisted_ids.append(external_id)
                url_drift = self._url_drift(job)
                if url_drift:
                    drift.add(url_drift)
                continue
            observation = self._map_job(job, index)
            if isinstance(observation, SourceObservation):
                if observation.external_id in seen:
                    drift.add("duplicate_id")
                seen.add(observation.external_id)
                raw_ids.append(observation.external_id)
                observations.append(observation)
                if isinstance(job, dict):
                    url_drift = self._url_drift(job)
                    if url_drift:
                        drift.add(url_drift)
            else:
                rejected.append(RejectedRow(index=index, reason=observation))
        if rejected:
            # Present-but-unmappable rows mean the raw membership cannot be
            # trusted as complete: the snapshot is quarantined downstream so
            # no omission/closure negatives are derived from it.
            drift.add("dropped_rows")
        # Whole board in one page: no continuation.
        page = ObservationPage(observations=observations, rejected=rejected, next_position=None)
        if scope.params.get("snapshot") == "complete_board":
            page = ObservationPage(
                observations=observations,
                rejected=rejected,
                next_position=None,
                snapshot=BoardSnapshot(
                    scope="complete_board",
                    raw_ids=tuple(sorted(raw_ids)),
                    unlisted_ids=tuple(sorted(unlisted_ids)),
                    drift=tuple(sorted(drift)),
                    rejected_count=len(rejected),
                ),
            )
        return page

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
