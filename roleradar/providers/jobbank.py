"""Akademikernes Jobbank RSS adapter (ships DISABLED — `disabled-pending-approval`
in the source register; interim lookup-only).

Public filtered RSS 2.0 at `GET {base_url}?{scope params}` (params such as
`key`, `amt`, `udd`, `erf`, `branche`, `virk`, `fjernarbejde`, `oprettet`;
`page` is the pagination position supplied by the runner). Items carry
`title, description, link, guid, pubDate`; the description body is never read
or persisted. Identity is the `guid` (the canonical `/job/{id}/{slug}` URL),
which is also the listing/apply link. The application deadline (`validThrough`)
lives on the HTML job page, not in the RSS — `expires_at` stays unknown here
(documented follow-up). Browser-like User-Agent.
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
    RejectedRow,
    SearchScope,
    SourceObservation,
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


class JobbankProvider:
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
        params["page"] = position or "1"
        try:
            response = client.get(self._base_url, params=params, headers={"User-Agent": BROWSER_UA})
        except httpx.HTTPError as exc:
            raise transport_error(exc) from exc
        raise_for_status_safely(response)
        try:
            root = ET.fromstring(response.text)
        except ET.ParseError as exc:
            raise InvalidResponseError("response is not valid XML") from exc
        page = int(position) if position else 1
        return self._parse_feed(root, page=page)

    def _parse_feed(self, root: ET.Element, *, page: int) -> ObservationPage:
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
        # RSS pages are finite; an empty page ends the feed.
        return ObservationPage(
            observations=observations,
            rejected=rejected,
            next_position=str(page + 1) if items else None,
        )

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
        link = text("link") or external_id
        if not is_http_url(link):
            return "invalid link"
        published = _parse_rfc822(text("pubDate"))
        return SourceObservation(
            external_id=external_id,
            title=title,
            listing_url=link,
            apply_url=link,
            published_at=published,
            published_at_precision="second" if published else None,
        )
