"""M02C remote provider adapter tests (synthetic fixtures, mocked HTTP).

Covers himalayas, arbeitnow, remotive, remoteok and weworkremotely: envelope
validation, mapping (including structured geography evidence and preserved
attribution links), pagination/continuation, legal-notice and expired-row
exclusion, plus an end-to-end ingestion run with eligibility classification.
No test makes external calls; no description body is ever mapped or persisted.
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.config import HttpBudgets, SourceConfig, load_config
from roleradar.domain import (
    InvalidResponseError,
    PermanentRequestError,
    SearchScope,
    SourceObservation,
)
from roleradar.ingestion.service import IngestionService
from roleradar.models import SourceOccurrence, Vacancy
from roleradar.providers.arbeitnow import ArbeitnowProvider
from roleradar.providers.base import build_provider
from roleradar.providers.himalayas import HimalayasProvider
from roleradar.providers.remoteok import RemoteOkProvider
from roleradar.providers.remotive import RemotiveProvider
from roleradar.providers.weworkremotely import WeWorkRemotelyProvider
from tests.conftest import FakeClock, load_fixture


def cfg(source_key: str, kind: str, base_url: str, **extra) -> SourceConfig:
    params = dict(
        source_key=source_key,
        enabled=True,
        base_url=base_url,
        page_size=20,
        display_name=source_key,
        site_url=f"https://{source_key}.example",
        scope={},
    )
    params.update(extra)
    return SourceConfig(**params)


def client_with(handler_or_transport) -> httpx.Client:
    transport = (
        handler_or_transport
        if isinstance(handler_or_transport, httpx.MockTransport)
        else httpx.MockTransport(handler_or_transport)
    )
    return httpx.Client(transport=transport)


def scope(key: str, params: dict[str, str] | None = None) -> SearchScope:
    return SearchScope(source_key=key, params=params or {})


# ---------------------------------------------------------------------------
# Himalayas
# ---------------------------------------------------------------------------


def himalayas_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params.get("page", "1")
        if page == "1":
            return httpx.Response(200, text=load_fixture("himalayas", "page1.json"))
        if page == "2":
            return httpx.Response(200, text=load_fixture("himalayas", "page2.json"))
        return httpx.Response(404, json={"error": "unknown page"})

    return httpx.MockTransport(handler)


def test_himalayas_mapping_and_pagination() -> None:
    provider = HimalayasProvider(
        cfg("himalayas", "himalayas", "https://himalayas.example/api/search")
    )
    with client_with(himalayas_transport()) as client:
        page1 = provider.fetch_page(
            client, scope("himalayas", {"country": "DK", "sort": "recent"}), None, 20
        )
    assert page1.next_position == "2"
    assert len(page1.rejected) == 1  # row without guid
    assert len(page1.observations) == 1  # the expired row is excluded, not rejected
    job = page1.observations[0]
    assert job.external_id == "https://himalayas.example/companies/acme/jobs/backend-engineer"
    assert job.title == "Backend Engineer"
    assert job.employer_label == "Acme ApS"
    assert job.work_mode == "remote"
    assert job.candidate_locations == ("Europe",)
    assert job.timezone_restrictions == ("UTC-5", "UTC+0", "UTC+1", "UTC+2")
    assert job.listing_url == job.external_id  # canonical guid URL
    assert (
        job.apply_url
        == "https://himalayas.example/companies/acme/jobs/backend-engineer?utm_source=api"
    )
    assert job.published_at == datetime.fromtimestamp(1796000000, tz=UTC)
    assert job.expires_at == datetime.fromtimestamp(1999999999, tz=UTC)

    with client_with(himalayas_transport()) as client:
        page2 = provider.fetch_page(client, scope("himalayas"), "2", 20)
    assert page2.next_position is None
    assert page2.observations[0].candidate_locations == ("USA", "Canada")
    assert page2.observations[0].timezone_restrictions == ("UTC-8", "UTC-5")


def test_himalayas_empty_location_restrictions_mean_worldwide() -> None:
    payload = (
        '{"totalCount": 1, "offset": 0, "jobs": [{"guid": "https://h.example/jobs/1", '
        '"title": "T", "locationRestrictions": [], "timezoneRestrictions": [], '
        '"pubDate": 1796000000, "expiryDate": 1999999999, '
        '"applicationLink": "https://h.example/apply/1"}]}'
    )
    provider = HimalayasProvider(cfg("himalayas", "himalayas", "https://h.example/api"))
    with client_with(lambda req: httpx.Response(200, text=payload)) as client:
        page = provider.fetch_page(client, scope("himalayas"), None, 20)
    assert page.observations[0].candidate_locations == ("Worldwide",)


def test_himalayas_invalid_envelope() -> None:
    provider = HimalayasProvider(cfg("himalayas", "himalayas", "https://h.example/api"))
    with (
        client_with(
            lambda req: httpx.Response(200, text=load_fixture("himalayas", "invalid_envelope.json"))
        ) as client,
        pytest.raises(InvalidResponseError),
    ):
        provider.fetch_page(client, scope("himalayas"), None, 20)


# ---------------------------------------------------------------------------
# Arbeitnow
# ---------------------------------------------------------------------------


def arbeitnow_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("page", "1") == "1":
            return httpx.Response(200, text=load_fixture("arbeitnow", "page1.json"))
        return httpx.Response(200, text=load_fixture("arbeitnow", "page2.json"))

    return httpx.MockTransport(handler)


def test_arbeitnow_mapping_and_pagination() -> None:
    provider = ArbeitnowProvider(
        cfg("arbeitnow", "arbeitnow", "https://www.arbeitnow.example/api/job-board-api")
    )
    with client_with(arbeitnow_transport()) as client:
        page1 = provider.fetch_page(client, scope("arbeitnow"), None, 100)
        page2 = provider.fetch_page(client, scope("arbeitnow"), page1.next_position, 100)
    assert page1.next_position == "2"
    assert page2.next_position is None and page2.observations == []
    assert len(page1.rejected) == 1
    remote, onsite = page1.observations
    assert remote.external_id == "acme-remote-platform-engineer-1"
    assert remote.work_mode == "remote"
    assert (
        remote.listing_url
        == remote.apply_url
        == "https://www.arbeitnow.example/jobs/acme-remote-platform-engineer-1"
    )
    assert remote.published_at == datetime.fromtimestamp(1796000000, tz=UTC)
    assert remote.employment_type == "full_time"
    assert remote.location_text == "Anywhere"
    assert onsite.work_mode == "unknown"  # remote=false is not proof of onsite
    assert onsite.location_text == "Berlin"
    assert onsite.geography_text == "Berlin"
    assert onsite.employment_type == "full_time, part_time"


# ---------------------------------------------------------------------------
# Remotive
# ---------------------------------------------------------------------------


def test_remotive_single_page_skips_legal_keys() -> None:
    provider = RemotiveProvider(
        cfg("remotive", "remotive", "https://remotive.example/api/remote-jobs")
    )
    with client_with(
        lambda req: httpx.Response(200, text=load_fixture("remotive", "feed.json"))
    ) as client:
        page = provider.fetch_page(client, scope("remotive", {"search": "denmark"}), None, 100)
    assert page.next_position is None
    assert len(page.rejected) == 1
    assert len(page.observations) == 2
    first, second = page.observations
    assert first.external_id == "9000001"
    assert first.work_mode == "remote"
    assert first.candidate_locations == ("Worldwide",)
    assert first.geography_text == "Worldwide"
    assert first.listing_url == first.apply_url
    assert first.published_at == datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    assert second.candidate_locations == ("USA Only",)
    assert second.employment_type == "contract"


def test_remotive_rejects_pagination_position() -> None:
    provider = RemotiveProvider(cfg("remotive", "remotive", "https://remotive.example/api"))
    with (
        client_with(lambda req: httpx.Response(200, text="{}")) as client,
        pytest.raises(PermanentRequestError),
    ):
        provider.fetch_page(client, scope("remotive"), "2", 100)


# ---------------------------------------------------------------------------
# Remote OK
# ---------------------------------------------------------------------------


def test_remoteok_skips_legal_notice_and_sends_browser_ua() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=load_fixture("remoteok", "feed.json"))

    provider = RemoteOkProvider(cfg("remoteok", "remoteok", "https://remoteok.example/api"))
    with client_with(handler) as client:
        page = provider.fetch_page(client, scope("remoteok"), None, 100)
    assert "Mozilla/5.0" in requests[0].headers.get("User-Agent", "")
    assert len(page.observations) == 2  # legal notice element skipped, not rejected
    assert page.rejected == []
    assert page.next_position is None
    first, second = page.observations
    assert first.external_id == "8000001"
    assert first.title == "Backend Engineer"
    assert first.employer_label == "Acme"
    assert first.work_mode == "remote"
    assert first.candidate_locations == ("Worldwide",)
    assert first.apply_url == "https://acme.example/careers/8000001"
    assert (
        first.listing_url
        == "https://remoteok.example/remote-jobs/remote-backend-engineer-acme-8000001"
    )
    assert first.published_at == datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    assert second.candidate_locations == ("US Only",)
    assert second.apply_url == second.listing_url  # falls back to the job url


# ---------------------------------------------------------------------------
# We Work Remotely RSS
# ---------------------------------------------------------------------------


def test_wwr_rss_parsing_and_geo_evidence() -> None:
    provider = WeWorkRemotelyProvider(
        cfg("weworkremotely", "weworkremotely", "https://weworkremotely.example")
    )
    with client_with(
        lambda req: httpx.Response(200, text=load_fixture("weworkremotely", "feed.rss"))
    ) as client:
        page = provider.fetch_page(
            client, scope("weworkremotely", {"feed": "remote-jobs.rss"}), None, 100
        )
    assert page.next_position is None
    assert len(page.rejected) == 1  # item without title
    assert len(page.observations) == 2
    first, second = page.observations
    assert (
        first.external_id
        == first.listing_url
        == first.apply_url
        == ("https://weworkremotely.example/remote-jobs/acme-inc-senior-backend-engineer-1")
    )
    assert first.title == "Acme Inc: Senior Backend Engineer"
    assert first.employer_label == "Acme Inc"
    assert first.work_mode == "remote"
    assert first.candidate_locations == ("Europe",)
    assert first.published_at == datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
    assert first.expires_at == datetime(2027, 1, 1, 10, 0, tzinfo=UTC)
    assert second.candidate_locations == ("USA Only",)
    assert second.expires_at is None


def test_wwr_invalid_xml() -> None:
    provider = WeWorkRemotelyProvider(
        cfg("weworkremotely", "weworkremotely", "https://weworkremotely.example")
    )
    with (
        client_with(
            lambda req: httpx.Response(200, text=load_fixture("weworkremotely", "invalid.xml"))
        ) as client,
        pytest.raises(InvalidResponseError),
    ):
        provider.fetch_page(client, scope("weworkremotely"), None, 100)


# ---------------------------------------------------------------------------
# Structural retention guarantee + registry + end-to-end
# ---------------------------------------------------------------------------


def test_no_description_column_exists_anywhere() -> None:
    # Retention rule: full description bodies are never persisted. The schema
    # has no such column and the domain observation has no such field.
    assert "description" not in SourceOccurrence.__table__.columns
    assert "description" not in Vacancy.__table__.columns
    assert not hasattr(SourceObservation, "description")


def test_registry_resolves_all_m02c_kinds() -> None:
    for key, kind in [
        ("himalayas", "himalayas"),
        ("arbeitnow", "arbeitnow"),
        ("remotive", "remotive"),
        ("remoteok", "remoteok"),
        ("weworkremotely", "weworkremotely"),
    ]:
        provider = build_provider(
            cfg(key, kind, "https://x.example"), sleep=lambda s: None, monotonic=lambda: 0.0
        )
        assert provider.source_key == key


def test_example_config_has_m02c_sources_enabled_with_cadence() -> None:
    from pathlib import Path

    config = load_config(Path(__file__).parent.parent / "config.example.toml")
    expected = {
        "himalayas": (3600, 1.0),
        "arbeitnow": (3600, 2.0),
        "remotive": (21600, 30.0),
        "remoteok": (3600, 5.0),
        "weworkremotely": (3600, 5.0),
    }
    for key, (run_interval, req_interval) in expected.items():
        source = config.source(key)
        assert source.enabled is True
        assert source.provider_kind == key
        assert source.min_run_interval_seconds == run_interval
        assert source.min_request_interval_seconds == req_interval
    assert config.source("ashby-teton").authority_tier == 0


def test_end_to_end_himalayas_run_classifies_eligibility(
    engine: Engine, session_factory: sessionmaker
) -> None:
    clock = FakeClock()
    transport = himalayas_transport()
    service = IngestionService(
        engine,
        HttpBudgets(),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        client_factory=lambda **kw: httpx.Client(transport=transport, **kw),
    )
    source = cfg("himalayas", "himalayas", "https://himalayas.example/api/search", page_size=20)
    result = service.run(
        HimalayasProvider(source, sleep=clock.sleep, monotonic=clock.monotonic),
        source,
        max_pages=2,
        scope_name="default",
    )
    # The malformed row makes the run partial by design (records were dropped);
    # the valid rows are still committed.
    assert result.outcome.value == "partial"
    assert result.stop_reason == "exhausted"
    assert result.rows_inserted == 2 and result.rows_rejected == 1
    with session_factory() as session:
        rows = session.execute(
            select(SourceOccurrence, Vacancy).join(
                Vacancy, SourceOccurrence.vacancy_id == Vacancy.id
            )
        ).all()
        by_loc = {tuple(o.candidate_locations): (o, v) for o, v in rows}
        europe = by_loc[("Europe",)]
        assert europe[1].denmark_eligibility.value == "eligible"  # Europe + UTC+1/+2
        usa = by_loc[("USA", "Canada")]
        assert usa[1].denmark_eligibility.value == "ineligible"  # explicit non-DK restriction
    # Deterministic replay: same pages -> updates, no new rows.
    result2 = service.run(
        HimalayasProvider(source, sleep=clock.sleep, monotonic=clock.monotonic),
        source,
        max_pages=2,
        scope_name="default",
    )
    assert result2.rows_inserted == 0 and result2.rows_updated == 2
    with session_factory() as session:
        assert session.execute(select(SourceOccurrence.id)).scalars().all().__len__() == 2
