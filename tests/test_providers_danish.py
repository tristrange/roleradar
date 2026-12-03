"""M02C Danish provider adapter tests (synthetic fixtures, mocked HTTP).

jobdanmark (JSON POST search) and jobbank (RSS) both ship DISABLED
(disabled-pending-approval): adapters exist for lookup-only use, but no
persistent ingestion until approval is recorded in docs/SOURCES.md. Tests
cover mapping (absolutized canonical URLs, day-precision dates), pagination,
attribution-link preservation, disabled-source zero-request behavior, and
the structural no-description-body rule.
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.config import HttpBudgets, SourceConfig, load_config
from roleradar.domain import InvalidResponseError, SearchScope
from roleradar.ingestion.service import IngestionService, SourceDisabledError
from roleradar.models import SourceOccurrence
from roleradar.providers.base import build_provider
from roleradar.providers.jobbank import JobbankProvider
from roleradar.providers.jobdanmark import JobdanmarkProvider
from tests.conftest import load_fixture


def cfg(
    source_key: str, kind: str, base_url: str, *, enabled: bool = True, **extra
) -> SourceConfig:
    params = dict(
        source_key=source_key,
        enabled=enabled,
        base_url=base_url,
        page_size=30,
        display_name=source_key,
        site_url=f"https://{source_key}.example",
        scope={},
    )
    params.update(extra)
    return SourceConfig(**params)


def scope(key: str, params: dict[str, str] | None = None) -> SearchScope:
    return SearchScope(source_key=key, params=params or {})


def test_jobdanmark_post_body_mapping_and_pagination() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/1"):
            return httpx.Response(200, text=load_fixture("jobdanmark", "page1.json"))
        return httpx.Response(200, text=load_fixture("jobdanmark", "page2.json"))

    source = cfg(
        "jobdanmark",
        "jobdanmark",
        "https://jobdanmark.example/api/jobsearch/search",
        site_url="https://jobdanmark.example",
        scopes={"default": {"q": "software"}},
    )
    provider = JobdanmarkProvider(source)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        page1 = provider.fetch_page(client, scope("jobdanmark", source.scope_params()), None, 30)
        page2 = provider.fetch_page(client, scope("jobdanmark"), page1.next_position, 30)

    # POST shape: filters carry the freetext scope param; browser-like headers.
    import json as _json

    body = _json.loads(requests[0].content.decode())
    assert body["filters"] == [{"type": "freetext", "value": "software", "displayText": "software"}]
    assert "Mozilla/5.0" in requests[0].headers.get("User-Agent", "")
    assert page1.next_position == "2" and page2.next_position is None
    assert len(page1.rejected) == 1
    first, second = page1.observations
    assert first.external_id == "softwareudvikler-example-aps-12345"
    assert first.employer_label == "Example ApS"
    assert first.location_text == "Rosenørns Alle 1, 1970 Frederiksberg C"
    assert (
        first.listing_url
        == first.apply_url
        == ("https://jobdanmark.example/job/softwareudvikler-example-aps-12345")
    )
    # DD-MM-YYYY kept at day precision; deadline -> expires_at (day precision).
    assert first.published_at == datetime(2026, 12, 1, tzinfo=UTC)
    assert first.published_at_precision == "day"
    assert first.expires_at == datetime(2026, 12, 16, tzinfo=UTC)
    assert first.expires_at_precision == "day"
    assert first.employment_type == "fuldtid"
    assert second.expires_at is None  # no deadline -> unknown, not invented


def test_jobdanmark_invalid_envelope() -> None:
    provider = JobdanmarkProvider(cfg("jobdanmark", "jobdanmark", "https://jd.example/api/search"))
    with (
        httpx.Client(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, text='{"nope": 1}'))
        ) as client,
        pytest.raises(InvalidResponseError),
    ):
        provider.fetch_page(client, scope("jobdanmark"), None, 30)


def test_jobbank_rss_mapping_and_pagination() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.params.get("page", "1") == "1":
            return httpx.Response(200, text=load_fixture("jobbank", "feed.rss"))
        return httpx.Response(200, text='<rss version="2.0"><channel></channel></rss>')

    provider = JobbankProvider(cfg("jobbank", "jobbank", "https://jobbank.example/job/rss/"))
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        page1 = provider.fetch_page(client, scope("jobbank", {"amt": "100"}), None, 100)
        page2 = provider.fetch_page(client, scope("jobbank"), page1.next_position, 100)
    assert "Mozilla/5.0" in requests[0].headers.get("User-Agent", "")
    assert requests[0].url.params.get("amt") == "100"
    assert page1.next_position == "2" and page2.next_position is None
    assert len(page1.rejected) == 1  # item without title/guid
    first, second = page1.observations
    assert (
        first.external_id
        == "https://jobbank.example/job/3000001/example-styrelsen/datamatikerpraktikant"
    )
    assert first.title == "Datamatikerpraktikant hos Example Styrelsen"
    assert first.listing_url == first.apply_url == first.external_id
    assert first.published_at == datetime(2026, 11, 19, 23, 0, tzinfo=UTC)  # +0100 -> UTC
    assert first.expires_at is None  # deadline is on the HTML page, not the RSS
    assert second.employer_label is None  # RSS carries no employer field


def test_danish_sources_ship_disabled_and_make_zero_requests(
    engine: Engine, session_factory: sessionmaker
) -> None:
    from pathlib import Path

    config = load_config(Path(__file__).parent.parent / "config.example.toml")
    for key in ("jobdanmark", "jobbank"):
        source = config.source(key)
        assert source.enabled is False
        provider = build_provider(source, sleep=lambda s: None, monotonic=lambda: 0.0)
        service = IngestionService(engine, HttpBudgets())
        with pytest.raises(SourceDisabledError):
            service.run(provider, source, max_pages=1)
    with session_factory() as session:
        # Zero requests means zero runs and zero occurrences were created.
        assert session.execute(select(SourceOccurrence.id)).scalars().all() == []


def test_danish_kinds_registered() -> None:
    for key in ("jobdanmark", "jobbank"):
        provider = build_provider(
            cfg(key, key, "https://x.example"), sleep=lambda s: None, monotonic=lambda: 0.0
        )
        assert provider.source_key == key
