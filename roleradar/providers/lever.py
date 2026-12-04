"""Lever public Postings API adapter (global and EU instances).

Keyless `GET {base_url}/{tenant}?skip=N&limit=M&mode=json` on the board's
documented instance (`api.lever.co` global, `api.eu.lever.co` EU). In JSON
mode the list response is a BARE ARRAY of posting objects: there is no
envelope, no total and no stable-ordering or atomic-snapshot guarantee, so
pagination exhaustion alone never establishes a trustworthy snapshot. The
adapter therefore keeps every newly introduced Lever board positive-only:
it never attaches a `BoardSnapshot`, and omission is never derived from a
short or empty page. Forward progress is guarded run-locally: a nonempty page
whose posting-ID set was already returned at an earlier position (a stalled
traversal, e.g. the server ignoring `skip`) fails the page instead of being
committed again behind a fresh cursor.

The list is always fetched ungrouped and unfiltered: scope parameters are
rejected (config validation), and the adapter itself only ever sends
`mode=json`, `skip` and `limit` — never the documented `location`,
`commitment`, `team`, `department`, `level` or `group` filters. Redirects are
never followed: a 3xx response fails the page instead of dispatching
cross-origin. Requests, rows, time and decoded payload size are bounded:
requests/pages by the runner's budgets, rows per page by the validated
`limit`, run time by the run budget, and the decoded payload by
`_MAX_PAYLOAD_BYTES` read through a capped stream before JSON decoding.

M04B1 (ADR 0006): the board binding resolves through the typed registry —
the source namespace must be a registered `[[boards]]` entry, `base_url`
must equal the registry endpoint origin for the board's (vendor, family,
region) and `adapter.board` the registered tenant (both validated at config
load). The occurrence namespace is the registered board namespace because
Lever posting IDs (strict UUIDs) are unique only per site AND per data
plane: the same site string can exist on the global and the EU instance.

M04E identity corrections (the M04E brief's Lever validation requirements):
a strictly typed hosted posting URL whose UUID differs from the response
posting ID is a row contradiction and is rejected with a fixed reason, and
`applyUrl` is validated INDEPENDENTLY against the expected tenant, region
and posting ID (a matching hosted URL cannot mask a foreign apply URL), so
both fields are checked on their own, including when the other is absent.
Untyped routes on a Lever host (non-UUID segment, extra path) and non-Lever
URLs stay non-identity evidence and are never treated as contradictions.
Cross-page observability keeps the repeated-page traversal guard (a whole
repeated valid-UUID set, in any order, fails the page) and additionally
tracks the cross-page ID overlap so a partially overlapping page — an
evolving board — still advances by the raw page length without triggering
the repeat failure; the overlap count is a bare diagnostic number and never
carries identifiers or any inference about closure, absence or completeness.

Field policy (allowed fields only; everything else — description bodies,
lists, additional text, salary text, personal fields — is discarded at the
mapping boundary and never persisted):

- `id` — public posting UUID, strictly validated (verified identifier
  format: lowercase 8-4-4-4-12 hex). Kept separate from any requisition or
  display name.
- `text` — title.
- `hostedUrl` / `applyUrl` — original listing and application links,
  preserved unchanged (the evidenced `/apply` route is part of applyUrl).
- `categories.location` — primary workplace location; `categories.allLocations`
  — primary plus alternate locations, preserved as geography evidence.
- `country` — ISO alpha-2 country code or null, kept as geography evidence.
  Geographic candidate eligibility is independent of workplace location and
  stays unknown unless separately evidenced.
- `workplaceType` — `on-site`/`onsite`, `hybrid`, `remote` map to work
  modes; `unspecified`, a missing value or a conflicting/non-string value
  stay UNKNOWN (never an automatic exclusion).
- `categories.commitment` — employment type, preserved as claimed.
- `createdAt` is a CREATION timestamp and is deliberately NOT mapped to a
  publication date: the documented list response has no publication, update
  or deadline field, so `published_at` stays unknown.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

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
    GateAccounting,
    MinIntervalGate,
    MonotonicFn,
    ProviderAccounting,
    SleepFn,
    is_http_url,
    raise_for_status_safely,
    transport_error,
)
from roleradar.providers.parsing import require_str
from roleradar.registry import VENDOR_PROFILES, BoardRef, PostingHostProfile, parse_posting_url

if TYPE_CHECKING:
    from roleradar.catalog.planner import MatchingConfig

# Verified Lever posting identifier format (bounded live probes 2026-12-04:
# every observed `id` is a lowercase UUID): strict 8-4-4-4-12 hex groups.
LEVER_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

# Conservative page-size cap: the runner already bounds page_size to 1..100;
# the adapter never asks for more than this even if asked.
_MAX_LIMIT = 100

# Decoded-payload cap: the response body is read through a capped stream and
# never decoded past this size (census methodology used a 2-3 MB cap).
_MAX_PAYLOAD_BYTES = 3 * 1024 * 1024

# workplaceType values observed on the live API are lowercase ("onsite",
# "hybrid", "remote"); the docs also spell "on-site". Both map; anything
# else ("unspecified", missing, conflicting) stays UNKNOWN.
_WORKPLACE_TYPES = {
    "on-site": WorkMode.ONSITE,
    "onsite": WorkMode.ONSITE,
    "hybrid": WorkMode.HYBRID,
    "remote": WorkMode.REMOTE,
}


def _host_of(url: str) -> str | None:
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    return host.lower() if host else None


class LeverProvider:
    def __init__(
        self,
        config: SourceConfig,
        *,
        sleep: SleepFn = time.sleep,
        monotonic: MonotonicFn = time.monotonic,
    ) -> None:
        self.source_key = config.source_key
        self._base_url = config.base_url.rstrip("/")
        tenant = config.adapter.get("board", "").strip()
        if not tenant:
            raise ValueError(
                f"source {config.source_key!r}: adapter.board is required for kind 'lever'"
            )
        self._tenant = tenant
        self._employer_label = config.adapter.get("employer_label") or None
        # Typed ATS posting rules (set by the runner via set_matching) used for
        # wrong-tenant / wrong-region evidence on hostedUrl.
        self._mc: MatchingConfig | None = None
        # No documented public GET quota for the postings API; self-throttle
        # per board and share the provider-wide request group across instances.
        self._gate = MinIntervalGate(
            config.min_request_interval_seconds, sleep=sleep, monotonic=monotonic
        )
        # Run-scoped traversal guard (PR #11 review): the provider instance
        # lives for exactly one run, so the set of page identities (posting-ID
        # sets) already returned detects a stalled traversal — e.g. the server
        # repeating a nonempty page because it stops honoring `skip`. Every
        # repeated page would otherwise produce a fresh cursor that the
        # runner's `repeated_cursor` check cannot see.
        self._seen_page_ids: set[frozenset[str]] = set()
        # M04E: cross-page ID overlap tracking. Distinct from a repeated page
        # (the whole ID set seen before, in any order — a failed traversal)
        # and from a duplicate within one page (rejected per row): a page
        # with some previously seen IDs and some new IDs may reflect an
        # evolving board and still advances by the raw page length. Only the
        # bare overlap COUNT is kept (no identifiers, no closure inference).
        self._seen_ids: set[str] = set()
        self.last_page_overlap: int = 0

    def set_matching(self, matching: MatchingConfig | None) -> None:
        """Runner hook: typed ATS rules for region/tenant validation."""
        self._mc = matching

    def set_remaining_budget(self, remaining: Callable[[], float]) -> None:
        """Runner hook: seconds left in the run budget; pacing stays within it."""
        self._gate.set_remaining_budget(remaining)

    @property
    def accounting(self) -> ProviderAccounting:
        """Public accounting contract (M04F): the pacing gate's ledger records
        (each sent request is charged immediately before transmission)."""
        return GateAccounting(self._gate)

    # ------------------------------------------------------------------
    # Registry-resolved board view (ADR 0006)
    # ------------------------------------------------------------------

    def _board_ref(self) -> BoardRef | None:
        if self._mc is not None:
            return self._mc.boards.get(self.source_key)
        return None

    def _expected_tenant(self) -> str:
        ref = self._board_ref()
        return ref.tenant if ref is not None else self._tenant

    def _region(self) -> str:
        ref = self._board_ref()
        if ref is not None:
            return ref.region
        # Fallback without a MatchingConfig: derive the data plane from the
        # configured endpoint origin (registry-validated at config load).
        origins = VENDOR_PROFILES["lever"].families["postings-api"].origins
        for region, origin in origins.items():
            if self._base_url == origin:
                return region
        return "global"

    def _lever_profiles(self) -> tuple[PostingHostProfile, ...]:
        if self._mc is not None:
            profiles = tuple(p for p in self._mc.ats_profiles if p.vendor == "lever")
            if profiles:
                return profiles
        return VENDOR_PROFILES["lever"].posting_hosts

    def _profile(self) -> PostingHostProfile:
        region = self._region()
        for profile in self._lever_profiles():
            if profile.region == region:
                return profile
        # Unreachable when the registry validated base_url; stay conservative.
        return next(p for p in self._lever_profiles() if p.region == "global")

    def _url_drift(self, url: str, external_id: str | None = None) -> str | None:
        """Positive identity-contradiction evidence on a Lever posting URL.

        Only a URL that STRICTLY parses as a Lever posting on a profiled host
        counts; anything else on a Lever host (untyped route) or on a foreign
        host is not positive contradiction evidence. Contradictions, checked
        per field independently: the other data plane ("wrong region"), another
        tenant ("wrong tenant" — even when that tenant is not registered), and
        — when the response row's posting `external_id` is given — a typed
        hosted/apply URL whose UUID differs from the response posting ID
        ("posting url id mismatch"). Reasons are fixed strings; never row
        values. Approved tracking query forms and the canonical `/apply`
        route variant parse per the typed profile and are not drift.
        """
        host = _host_of(url)
        if host is None:
            return None
        expected_region = self._region()
        expected_tenant = self._expected_tenant()
        for profile in self._lever_profiles():
            if host == profile.host:
                parsed = parse_posting_url(profile, url)
                if parsed is None:
                    return None
                tenant, ident = parsed
                if profile.region != expected_region:
                    return "wrong region"
                if tenant != expected_tenant:
                    return "wrong tenant"
                if external_id is not None and ident != external_id:
                    return "posting url id mismatch"
                return None
        return None

    # ------------------------------------------------------------------
    # Fetch
    # ------------------------------------------------------------------

    def fetch_page(
        self,
        client: httpx.Client,
        scope: SearchScope,
        position: str | None,
        page_size: int,
    ) -> ObservationPage:
        if scope.params:
            # The Lever list is collected ungrouped and unfiltered; config
            # validation rejects scope params for lever sources, so this is
            # a defensive stop before any request is sent.
            raise PermanentRequestError(
                "lever postings list is ungrouped and unfiltered; scope filters are "
                "not supported for this source"
            )
        if position is None:
            skip = 0
        else:
            # Canonical decimal only (the runner echoes back exactly what the
            # adapter produced; anything else is not a forward position).
            if not position.isdigit() or (len(position) > 1 and position.startswith("0")):
                raise PermanentRequestError("lever paging position must be a non-negative integer")
            skip = int(position)
        limit = max(1, min(page_size, _MAX_LIMIT))
        self._gate.respect(client)
        url = f"{self._base_url}/{self._tenant}"
        params = {"mode": "json", "skip": str(skip), "limit": str(limit)}
        try:
            with client.stream("GET", url, params=params) as response:
                if response.is_redirect:
                    # Never follow redirects: a 3xx would dispatch cross-origin
                    # to an unapproved target. Fail the page instead.
                    raise PermanentRequestError("redirects are not followed")
                raise_for_status_safely(response)
                body = bytearray()
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > _MAX_PAYLOAD_BYTES:
                        raise InvalidResponseError("response payload exceeds the decoded-size cap")
                    # M04E: enforce the elapsed-time budget between streamed
                    # chunks so a slow-drip response cannot run past the
                    # deadline (the live lookup's 10 s cap must hold during
                    # consumption, not only before dispatch).
                    self._gate.enforce_deadline(client)
        except httpx.HTTPError as exc:
            raise transport_error(exc) from exc
        try:
            payload: Any = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise InvalidResponseError("response is not valid JSON") from exc
        return self._parse_page(payload, skip=skip, limit=limit)

    def _parse_page(self, payload: Any, *, skip: int, limit: int) -> ObservationPage:
        if not isinstance(payload, list):
            raise InvalidResponseError("envelope must be a JSON array of postings")
        if len(payload) > limit:
            # More rows than requested: the response bounds are untrustworthy
            # for paging (the server did not honor `limit`).
            raise InvalidResponseError("page exceeds the requested row limit")
        observations: list[SourceObservation] = []
        rejected: list[RejectedRow] = []
        seen: set[str] = set()
        row_ids: list[str] = []
        for index, row in enumerate(payload):
            if isinstance(row, dict):
                row_id = require_str(row.get("id"))
                if row_id is not None and LEVER_UUID_RE.fullmatch(row_id) is not None:
                    row_ids.append(row_id)
            observation = self._map_posting(row, index)
            if isinstance(observation, SourceObservation):
                if observation.external_id in seen:
                    rejected.append(RejectedRow(index=index, reason="duplicate id"))
                    continue
                seen.add(observation.external_id)
                observations.append(observation)
            else:
                rejected.append(RejectedRow(index=index, reason=observation))
        # Repeated-traversal guard (PR #11 review): a nonempty page whose
        # posting-ID set was already returned at an earlier position means the
        # traversal stalled (e.g. the server stopped honoring `skip`); every
        # such page would otherwise yield a fresh cursor that the runner's
        # `repeated_cursor` check cannot detect. Fail the page (not retried);
        # earlier committed pages stay preserved and the run reports partial.
        # M04E: a whole repeated ID set — even in a different order — remains
        # a failed traversal, while a PARTIAL overlap (some IDs seen before,
        # some new) may reflect an evolving board: it is counted in
        # `last_page_overlap` (a bare number, no identifiers, no closure or
        # completeness inference) and still advances by the raw page length.
        page_identity = frozenset(row_ids)
        if payload and page_identity:
            if page_identity in self._seen_page_ids:
                raise InvalidResponseError("repeated page: posting traversal did not advance")
            self.last_page_overlap = len(page_identity & self._seen_ids)
            self._seen_page_ids.add(page_identity)
            self._seen_ids.update(row_ids)
        # No total and no hasNextPage in the contract: advance by the number
        # of rows actually received (forward progress), and only a fully
        # empty page terminates. A short page therefore triggers exactly one
        # terminal check rather than silently assuming exhaustion.
        next_position: str | None = str(skip + len(payload)) if payload else None
        # Positive-only: pagination exhaustion is NOT a trustworthy atomic
        # snapshot, so no BoardSnapshot is ever attached (ADR 0006).
        return ObservationPage(
            observations=observations, rejected=rejected, next_position=next_position
        )

    def _map_posting(self, row: Any, index: int) -> SourceObservation | str:
        if not isinstance(row, dict):
            return "row is not an object"
        external_id = require_str(row.get("id"))
        if external_id is None:
            return "missing id"
        if LEVER_UUID_RE.fullmatch(external_id) is None:
            return "invalid id"
        title = require_str(row.get("text"))
        if title is None:
            return "missing title"

        listing_url = require_str(row.get("hostedUrl"))
        if listing_url is not None and not is_http_url(listing_url):
            return "invalid listing url"
        apply_url = require_str(row.get("applyUrl"))
        if apply_url is not None and not is_http_url(apply_url):
            return "invalid apply url"
        if listing_url is not None:
            drift = self._url_drift(listing_url, external_id)
            if drift is not None:
                # Strictly parsed posting of another tenant, the other data
                # plane, or a UUID that contradicts the response posting ID:
                # an identity contradiction, quarantined as a row rejection
                # (safe fixed reason, never row content).
                return drift
        if apply_url is not None:
            # M04E: the apply URL is validated independently — a matching
            # hosted URL cannot mask an apply URL with another tenant,
            # region or UUID (checked also when hostedUrl is absent).
            drift = self._url_drift(apply_url, external_id)
            if drift is not None:
                return drift

        categories = row.get("categories")
        location: str | None = None
        commitment: str | None = None
        all_locations: list[str] = []
        if isinstance(categories, dict):
            location = require_str(categories.get("location"))
            commitment = require_str(categories.get("commitment"))
            raw_all = categories.get("allLocations")
            if isinstance(raw_all, list):
                all_locations = [t for t in (require_str(v) for v in raw_all) if t]

        # Geography evidence: alternate locations first (primary also appears
        # there per the docs, but keep it explicitly if it does not), then
        # the country code. Workplace location, work mode and candidate
        # eligibility stay separate facts.
        geo_parts: list[str] = []
        for value in [*all_locations, location or ""]:
            if value and value not in geo_parts:
                geo_parts.append(value)
        country = require_str(row.get("country"))
        if country and country not in geo_parts:
            geo_parts.append(country)

        raw_mode = require_str(row.get("workplaceType"))
        work_mode = (
            _WORKPLACE_TYPES.get(raw_mode.lower()) if raw_mode is not None else None
        ) or WorkMode.UNKNOWN

        # `createdAt` is a creation timestamp, not a publication timestamp,
        # and the documented list shape has no publication/update/deadline
        # field: published_at deliberately stays unknown.
        return SourceObservation(
            external_id=external_id,
            title=title,
            employer_label=self._employer_label,
            location_text=location,
            work_mode=work_mode,
            employment_type=commitment,
            geography_text=", ".join(geo_parts) if geo_parts else None,
            listing_url=listing_url,
            apply_url=apply_url,
        )
