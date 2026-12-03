"""We Work Remotely RSS adapter (RSS only — the separate API terms prohibit
storing API data; the RSS feed explicitly permits use with attribution).

Stdlib XML parsing of the public RSS 2.0 feeds. The feed URL is
`{base_url}/{feed}` where `feed` comes from the scope params (default
`remote-jobs.rss`); category feeds are selected the same way. One page per
run: RSS has no pagination. Identity is the item `guid` (the canonical WWR
job URL), which is also kept as the listing/apply link — WWR asks that links
be attributed back unchanged. A browser-like User-Agent is sent because some
automated readers are bot-blocked. The item `description` body is never read
or persisted. `region`/`country`/`state` elements are kept as explicit
candidate-location evidence; `expires_at` maps to provider expiry.
"""

from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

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

BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

DEFAULT_FEED = "remote-jobs.rss"


def _parse_rfc822(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


class WeWorkRemotelyProvider:
    def __init__(
        self,
        config: SourceConfig,
        *,
        sleep: SleepFn = time.sleep,
        monotonic: MonotonicFn = time.monotonic,
    ) -> None:
        self.source_key = config.source_key
        self._base_url = config.base_url.rstrip("/")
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
            raise PermanentRequestError("wwr rss feeds do not paginate")
        self._gate.respect(client)
        feed = scope.params.get("feed", DEFAULT_FEED)
        url = f"{self._base_url}/{feed}"
        try:
            response = client.get(url, headers={"User-Agent": BROWSER_UA})
        except httpx.HTTPError as exc:
            raise transport_error(exc) from exc
        raise_for_status_safely(response)
        try:
            root = ET.fromstring(response.text)
        except ET.ParseError as exc:
            raise InvalidResponseError("response is not valid XML") from exc
        return self._parse_feed(root)

    def _parse_feed(self, root: ET.Element) -> ObservationPage:
        if root.tag != "rss":
            raise InvalidResponseError("root element must be <rss>")
        items = root.findall("./channel/item")
        observations: list[SourceObservation] = []
        rejected: list[RejectedRow] = []
        for index, item in enumerate(items):
            observation = self._map_item(item, index)
            if isinstance(observation, SourceObservation):
                observations.append(observation)
            else:
                rejected.append(RejectedRow(index=index, reason=observation))
        return ObservationPage(observations=observations, rejected=rejected, next_position=None)

    def _map_item(self, item: ET.Element, index: int) -> SourceObservation | str:
        def text(tag: str) -> str | None:
            value = item.findtext(tag)
            return value.strip() if isinstance(value, str) and value.strip() else None

        external_id = text("guid") or text("link")
        if external_id is None:
            return "missing guid"
        title = text("title")
        if title is None:
            return "missing title"
        link = text("link")
        if link is not None and not is_http_url(link):
            return "invalid link"

        # WWR titles are "Company: Role"; keep the raw title and split the
        # employer label at the first ": " when present.
        employer_label: str | None = None
        if ": " in title:
            employer_label = title.split(": ", 1)[0].strip() or None

        geo_parts = [p for p in (text("region"), text("country"), text("state")) if p]
        candidate_locations = tuple(geo_parts) if geo_parts else None
        published = _parse_rfc822(text("pubDate"))
        expires = _parse_rfc822(text("expires_at"))
        return SourceObservation(
            external_id=external_id,
            title=title,
            employer_label=employer_label,
            work_mode=WorkMode.REMOTE,  # feed-level claim: WWR remote feeds
            geography_text=", ".join(geo_parts) if geo_parts else None,
            candidate_locations=candidate_locations,
            listing_url=link,
            apply_url=link,  # original WWR link stays the apply route
            published_at=published,
            published_at_precision="second" if published else None,
            expires_at=expires,
            expires_at_precision="second" if expires else None,
        )
