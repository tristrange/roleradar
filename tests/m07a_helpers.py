"""Shared M07A test harness: synthetic catalog seeded through the real catalog
writer + planner, and an app instance with the review writer wired in.

All data is synthetic; no provider transport is involved (review reads/writes
make zero provider requests by construction).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.api.app import create_app
from roleradar.catalog.planner import reconcile
from roleradar.catalog.service import apply_page
from roleradar.config import RetentionPolicy, SourceConfig
from roleradar.domain import ObservationPage, SourceObservation, WorkMode
from roleradar.models import SourceOccurrence, VacancyDecision
from tests.conftest import GREENHOUSE_ACME_BOARD, registry_boards, registry_mc

NOW = datetime(2026, 12, 7, 12, 0, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 7, 14, 0, 0, tzinfo=UTC)

HOSTS = frozenset({"freehire.me", "jobicy.com", "himalayas.app", "jobs.ashbyhq.com"})
CANONICAL = (re.compile(r"^https://acme-careers\.example\.com/jobs/\d+$"),)
MC = registry_mc(
    hosts=HOSTS,
    boards=registry_boards(GREENHOUSE_ACME_BOARD),
    canonical=CANONICAL,
    decoders=("freehire:ashby", "jobicy:ashby"),
)

UUID1 = "11111111-1111-4111-8111-111111111111"
UUID2 = "22222222-2222-4222-8222-222222222222"
UUID3 = "33333333-3333-4333-8333-333333333333"
UUID4 = "44444444-4444-4444-8444-444444444444"


def obs(external_id: str, title: str = "Role", **kwargs: Any) -> SourceObservation:
    return SourceObservation(external_id=external_id, title=title, **kwargs)


def source_cfg(key: str, *, remove_expired: bool = False) -> SourceConfig:
    cfg = SourceConfig(
        source_key=key,
        enabled=True,
        base_url=f"https://{key}.test/api",
        page_size=5,
        display_name=key.capitalize(),
        site_url=f"https://{key}.test",
        scope={"q": "x"},
    )
    object.__setattr__(cfg, "retention", RetentionPolicy(remove_expired=remove_expired))
    return cfg


def make_sources(**overrides: SourceConfig) -> dict[str, SourceConfig]:
    sources = {
        "freehire": source_cfg("freehire"),
        "jobicy": source_cfg("jobicy"),
        "ashby-teton": source_cfg("ashby-teton"),
        "himalayas": source_cfg("himalayas", remove_expired=True),
    }
    sources.update(overrides)
    return sources


def apply(session_factory: sessionmaker, source_key: str, observations, when=NOW, tier=1, mc=MC):
    with session_factory() as session:
        apply_page(
            session,
            source_key,
            ObservationPage(observations=list(observations)),
            when,
            source_tier=tier,
            matching=mc,
        )
        session.commit()


def truncate_all(session_factory) -> None:
    """Reset the catalog + decisions between scenarios in one test."""
    from sqlalchemy import text

    with session_factory() as session:
        session.execute(
            text(
                "TRUNCATE vacancy_decisions, match_edges, match_rejections, "
                "vacancy_aliases, source_occurrences, vacancies RESTART IDENTITY CASCADE"
            )
        )
        session.commit()


def replan(session_factory, when=LATER, mc=MC):
    with session_factory() as session:
        reconcile(session, mc, when)
        session.commit()


LOOPBACK_ORIGIN = "http://127.0.0.1:8000"


def make_client(engine: Engine, session_factory: sessionmaker, sources=None, now=NOW) -> TestClient:
    clock = now if callable(now) else (lambda: now)
    app = create_app(session_factory, sources or make_sources(), now=clock)
    # Loopback base URL so the Host header is loopback (the review mutation
    # guard requires it); tests override Origin/Host explicitly where needed.
    return TestClient(app, base_url=LOOPBACK_ORIGIN)


def seed_simple(session_factory, mc=MC) -> dict[str, int]:
    """Three independent vacancies, each with an eligible listing link."""
    apply(
        session_factory,
        "freehire",
        [
            obs(
                "fh-1",
                "Backend Engineer",
                employer_label="Example ApS",
                location_text="Copenhagen",
                work_mode=WorkMode.HYBRID,
                listing_url="https://acme-careers.example.com/jobs/1",
                apply_url="https://acme-careers.example.com/jobs/1/apply",
            ),
            obs(
                "fh-2",
                "Frontend Engineer",
                employer_label="Example ApS",
                location_text="Copenhagen",
                work_mode=WorkMode.ONSITE,
                listing_url="https://acme-careers.example.com/jobs/2",
            ),
        ],
        mc=mc,
    )
    apply(
        session_factory,
        "jobicy",
        [
            obs(
                "jc-1",
                "Remote Python Developer",
                employer_label="DataWorks",
                location_text="Europe",
                work_mode=WorkMode.REMOTE,
                listing_url="https://acme-careers.example.com/jobs/3",
                apply_url="https://acme-careers.example.com/jobs/3",
            )
        ],
        mc=mc,
    )
    with session_factory() as session:
        ids = {
            o.external_id: o.vacancy_id for o in session.execute(select(SourceOccurrence)).scalars()
        }
    return ids


def decisions(session_factory) -> list[VacancyDecision]:
    with session_factory() as session:
        return list(session.execute(select(VacancyDecision).order_by(VacancyDecision.id)).scalars())


def vacancy_ids(session_factory) -> dict[int, list[str]]:
    with session_factory() as session:
        out: dict[int, list[str]] = {}
        for o in session.execute(select(SourceOccurrence)).scalars():
            out.setdefault(o.vacancy_id, []).append(f"{o.source_key}:{o.external_id}")
        return out


def get_basis(client: TestClient, job_id: int) -> str:
    resp = client.get(f"/jobs/{job_id}")
    assert resp.status_code == 200, resp.text
    basis = resp.json()["action_basis"]
    assert basis, f"no action basis issued for job {job_id}"
    return basis


def put_vacancy(
    client: TestClient,
    job_id: int,
    state: str,
    basis: str,
    *,
    headers: dict[str, str] | None = None,
    origin: str | None = LOOPBACK_ORIGIN,
) -> Any:
    hdrs = dict(headers or {})
    if origin is not None and "Origin" not in hdrs:
        hdrs["Origin"] = origin
    return client.put(
        f"/review/vacancies/{job_id}", json={"state": state, "basis": basis}, headers=hdrs
    )


def undo(client: TestClient, receipt: str):
    return client.post("/review/undo", json={"receipt": receipt})


def future(now=NOW) -> datetime:
    return now + timedelta(days=30)
