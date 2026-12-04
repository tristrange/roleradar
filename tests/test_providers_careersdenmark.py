"""Careers Denmark MCP adapter tests: scripted no-LLM bridge over a fake MCP
session (no network, no model). Covers mapping, cursor pagination, session
lifecycle (run-scoped, closed by the runner), the CLI probe, and the
lookup-only disabled state.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.config import HttpBudgets, SourceConfig, load_config
from roleradar.domain import InvalidResponseError, SearchScope
from roleradar.ingestion.service import IngestionService
from roleradar.models import SourceOccurrence
from roleradar.providers.careersdenmark import CareersdenmarkProvider, probe_mcp
from tests.conftest import FakeClock

EXAMPLE_CONFIG = Path(__file__).parent.parent / "config.example.toml"

PAGE1 = {
    "total": 4,
    "total_is_lower_bound": False,
    "next_cursor": "cursor-page-2",
    "jobs": [
        {
            "id": 2488832,
            "title": "Software Engineer III",
            "company": "Trustpilot",
            "location": "Copenhagen",
            "posted_at": "2026-12-01",
            "posted_at_evidence": "source-stated",
            "industry": "Technology & Digital",
            "source": "Trustpilot verified public ATS",
            "source_kind": "direct",
            "original_url": "https://ats.example.com/careers/job/8433892",
            "careers_denmark_url": "https://careersdenmark.example/opportunities/2488832",
            "excerpt": "Synthetic body text that must never be persisted.",
        },
        {
            "id": 2488833,
            "title": "Backend Developer",
            "company": "Acme ApS",
            "location": "Aarhus",
            "posted_at": "2026-11-30",
            "original_url": "https://jobs.example.com/acme/backend-developer",
        },
        {"title": "row without id"},
    ],
}

PAGE2 = {
    "total": 4,
    "total_is_lower_bound": False,
    "next_cursor": None,
    "jobs": [
        {
            "id": 2488900,
            "title": "Data Engineer",
            "company": "Globex",
            "location": "Remote, Denmark",
            "posted_at": "2026-11-29",
            "original_url": "https://jobs.example.com/globex/data-engineer",
        }
    ],
}


class FakeSession:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.initialized = False

    async def initialize(self) -> Any:
        self.initialized = True
        return SimpleNamespace(
            protocol_version="2025-11-25",
            server_info=SimpleNamespace(name="Careers Denmark", version="test"),
        )

    async def list_tools(self) -> Any:
        return SimpleNamespace(
            tools=[
                SimpleNamespace(name=n)
                for n in ("search_jobs", "get_job", "list_filters", "list_partner_jobs")
            ]
        )

    async def call_tool(self, name: str, arguments: dict) -> Any:
        assert name == "search_jobs"
        self.calls.append(dict(arguments))
        page = PAGE2 if "cursor" in arguments else PAGE1
        return SimpleNamespace(structured_content=page, is_error=False)


def fake_session_factory(session: FakeSession):
    def factory(url: str, **kwargs: Any):
        @asynccontextmanager
        async def cm():
            yield session

        return cm()

    return factory


def careers_cfg() -> SourceConfig:
    return SourceConfig(
        source_key="careersdenmark",
        enabled=True,
        base_url="https://careersdenmark.example/api/mcp",
        page_size=25,
        display_name="Careers Denmark (MCP)",
        site_url="https://careersdenmark.example",
        scope={"query": "software", "region": "Hovedstaden"},
    )


def test_mcp_mapping_and_cursor_pagination() -> None:
    session = FakeSession()
    provider = CareersdenmarkProvider(careers_cfg(), session_factory=fake_session_factory(session))
    try:
        with httpx.Client() as client:
            page1 = provider.fetch_page(
                client, SearchScope("careersdenmark", {"query": "software"}), None, 25
            )
            assert page1.next_position == "cursor-page-2"
            assert len(page1.rejected) == 1
            first = page1.observations[0]
            assert first.external_id == "2488832"
            assert first.title == "Software Engineer III"
            assert first.employer_label == "Trustpilot"
            assert first.location_text == "Copenhagen"
            # Original employer LISTING link preserved unchanged; it is not
            # automatically an apply URL (no separate application-link evidence).
            assert first.listing_url == "https://ats.example.com/careers/job/8433892"
            assert first.apply_url is None
            # Date-only posted_at keeps day precision.
            assert first.published_at == datetime(2026, 12, 1, tzinfo=UTC)
            assert first.published_at_precision == "day"
            # Excerpt body is never mapped.
            assert not hasattr(first, "excerpt")
            # limit is capped at the provider's 25.
            page2 = provider.fetch_page(
                client, SearchScope("careersdenmark", {}), page1.next_position, 25
            )
            assert page2.next_position is None
            assert page2.observations[0].external_id == "2488900"
        assert session.calls[0]["limit"] == 25
        assert session.calls[1]["cursor"] == "cursor-page-2"
        assert session.initialized
    finally:
        provider.close()
    assert provider._loop is None


def test_mcp_invalid_result_envelope() -> None:
    class BadSession(FakeSession):
        async def call_tool(self, name: str, arguments: dict) -> Any:
            return SimpleNamespace(structured_content={"unexpected": True}, is_error=False)

    provider = CareersdenmarkProvider(
        careers_cfg(), session_factory=fake_session_factory(BadSession())
    )
    try:
        with httpx.Client() as client, pytest.raises(InvalidResponseError):
            provider.fetch_page(client, SearchScope("careersdenmark", {}), None, 25)
    finally:
        provider.close()


def test_mcp_end_to_end_run_persists_and_closes_session(
    engine: Engine, session_factory: sessionmaker
) -> None:
    clock = FakeClock()
    session = FakeSession()
    provider = CareersdenmarkProvider(careers_cfg(), session_factory=fake_session_factory(session))
    service = IngestionService(engine, HttpBudgets(), sleep=clock.sleep, monotonic=clock.monotonic)
    result = service.run(provider, careers_cfg(), max_pages=2, scope_name="default")
    assert result.outcome.value == "partial"  # one rejected row
    assert result.rows_inserted == 3 and result.rows_rejected == 1
    assert provider._loop is None  # runner closed the run-scoped session
    with session_factory() as db:
        rows = db.execute(select(SourceOccurrence)).scalars().all()
        assert {r.external_id for r in rows} == {"2488832", "2488833", "2488900"}
        assert all(r.source_key == "careersdenmark" for r in rows)
        occ = next(r for r in rows if r.external_id == "2488832")
        assert occ.listing_url == "https://ats.example.com/careers/job/8433892"
        assert occ.published_at_precision == "day"


def test_careersdenmark_ships_lookup_only_disabled() -> None:
    config = load_config(EXAMPLE_CONFIG)
    source = config.source("careersdenmark")
    assert source.enabled is False
    assert source.provider_kind == "careersdenmark"


def test_cli_probe_mcp_scripted_no_llm(monkeypatch, capsys, engine: Engine) -> None:
    import roleradar.providers.careersdenmark as cd
    from roleradar import cli
    from tests.conftest import TEST_DATABASE_URL

    session = FakeSession()
    monkeypatch.setattr(
        cd, "default_mcp_session", lambda url, **kw: fake_session_factory(session)(url, **kw)
    )
    # The probe shares the request boundary with the live search: it runs
    # under the writer lock against the (test) database and records only
    # allowlisted accounting — never provider content.
    monkeypatch.setenv("ROLERADAR_DATABASE_URL", TEST_DATABASE_URL)
    code = cli.main(
        [
            "--config",
            str(EXAMPLE_CONFIG),
            "probe-mcp",
            "--source",
            "careersdenmark",
            "--max-pages",
            "2",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "initialize: protocol=2025-11-25" in out
    # Aggregate-only output: counts and cursor presence, never IDs/titles.
    assert "search_jobs page 1: jobs=3 next_cursor=yes" in out
    assert "search_jobs page 2: jobs=1 next_cursor=no" in out
    assert "2488832" not in out and "Trustpilot" not in out
    assert "accounting: accounted_attempts=" in out
    # Only allowlisted accounting rows may persist from the probe.
    from sqlalchemy import select

    from roleradar.models import ProviderRequest

    with engine.connect() as conn:
        rows = conn.execute(select(ProviderRequest)).all()
    for row in rows:
        assert row[1] == "careersdenmark"  # source_key only; no content columns exist


def test_cli_probe_mcp_rejects_non_mcp_source(capsys) -> None:
    from roleradar import cli

    code = cli.main(["--config", str(EXAMPLE_CONFIG), "probe-mcp", "--source", "freehire"])
    assert code == 2
    assert "not an MCP source" in capsys.readouterr().err


def test_cli_ingest_careersdenmark_disabled_zero_requests(capsys) -> None:
    from roleradar import cli

    code = cli.main(["--config", str(EXAMPLE_CONFIG), "ingest", "--source", "careersdenmark"])
    assert code == 2
    assert "disabled" in capsys.readouterr().err


def test_probe_mcp_returns_sanitized_lines(monkeypatch) -> None:
    import roleradar.providers.careersdenmark as cd

    session = FakeSession()
    monkeypatch.setattr(
        cd, "default_mcp_session", lambda url, **kw: fake_session_factory(session)(url, **kw)
    )
    lines = probe_mcp(careers_cfg(), max_pages=1)
    assert any(line.startswith("initialize:") for line in lines)
    assert lines[-1].startswith("search_jobs page 1:")
    # Aggregate-only, sanitized: no tool list, IDs, titles, cursors or bodies.
    assert not any(line.startswith("tools:") for line in lines)
    assert all("2488832" not in line and "Trustpilot" not in line for line in lines)
    assert all("excerpt" not in line.lower() for line in lines)
