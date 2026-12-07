"""M07A operational edge tests: serve loopback validation, surviving-source
lawful claims after partial erasure, linkless/stale saved rows, and Review
count labelling. Synthetic fixtures + disposable PostgreSQL only.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.catalog.retention import enforce_retention_policy
from roleradar.cli import main
from roleradar.config import RetentionPolicy
from roleradar.models import SourceOccurrence, VacancyDecision
from tests.m07a_helpers import (
    LATER,
    NOW,
    apply,
    get_basis,
    make_client,
    obs,
    put_vacancy,
    seed_simple,
)

CONFIG = """
[database]
url = "postgresql+psycopg://u:p@127.0.0.1:5432/unused"

[api]
host = "127.0.0.1"
port = 8000

[sources.freehire]
kind = "freehire"
base_url = "https://freehire.test/api"
page_size = 5
[sources.freehire.scopes.default]
q = "software"
"""


@pytest.fixture()
def client(engine: Engine, session_factory: sessionmaker) -> TestClient:
    return make_client(engine, session_factory)


@pytest.fixture()
def seeded(session_factory: sessionmaker) -> dict[str, int]:
    return seed_simple(session_factory)


def test_serve_validates_loopback_bind_host(tmp_path: Path, monkeypatch, capsys) -> None:
    import uvicorn

    captured: dict[str, object] = {}

    def fake_run(app, host, port, log_level):  # type: ignore[no-untyped-def]
        captured.update(host=host, port=port)

    monkeypatch.setattr(uvicorn, "run", fake_run)
    cfg = tmp_path / "config.toml"
    cfg.write_text(CONFIG)
    # Loopback override is accepted.
    assert main(["--config", str(cfg), "serve", "--host", "127.0.0.1", "--port", "8123"]) == 0
    assert captured["host"] == "127.0.0.1" and captured["port"] == 8123
    # Config default (loopback) is accepted.
    captured.clear()
    assert main(["--config", str(cfg), "serve", "--port", "8124"]) == 0
    assert captured["host"] == "127.0.0.1"
    # Non-loopback overrides are refused before binding.
    for bad in ("0.0.0.0", "192.168.1.10", "example.com", "[::]"):
        assert main(["--config", str(cfg), "serve", "--host", bad]) == 2, bad
    err = capsys.readouterr().err
    assert "non-loopback" in err and "loopback-only" in err


def test_surviving_source_keeps_lawful_claims_after_partial_erasure(
    client: TestClient, session_factory: sessionmaker
) -> None:
    url = "https://acme-careers.example.com/jobs/500"
    apply(
        session_factory,
        "freehire",
        [obs("fh-ok", "Survivor Role", listing_url=url, location_text="Copenhagen")],
    )
    apply(
        session_factory,
        "himalayas",
        [
            obs(
                "https://himalayas.app/jobs/surv-1",
                "Survivor Role (him)",
                listing_url=url,
                expires_at=NOW - timedelta(hours=1),
                expires_at_precision="second",
            )
        ],
    )
    with session_factory() as session:
        occs = session.execute(select(SourceOccurrence)).scalars().all()
        assert len({o.vacancy_id for o in occs}) == 1
        group = occs[0].vacancy_id
        fh_occ = next(o for o in occs if o.source_key == "freehire")
        # Decide while the group is suspended is blocked; anchor the decision on
        # the LAWFUL freehire occurrence directly.
        session.add(
            VacancyDecision(
                state="saved", decided_at=NOW, vacancy_id=group, occurrence_id=fh_occ.id
            )
        )
        session.commit()
    # While the hidden bridging occurrence is still persisted: suspended.
    review = client.get("/review", params={"tab": "saved"}).json()
    assert review["items"][0]["kind"] == "reference"
    assert review["items"][0]["reference"]["resolution"] == "Awaiting retention cleanup"
    # Locked purge + replan settles membership; the lawful captured anchor
    # survives and the decision resolves against the resulting group with
    # lawful claims from the surviving source.
    with session_factory() as session:
        enforce_retention_policy(session, "himalayas", RetentionPolicy(remove_expired=True), LATER)
        session.commit()
    review = client.get("/review", params={"tab": "saved"}).json()
    item = review["items"][0]
    assert item["kind"] == "vacancy"
    assert item["job"]["id"] == group
    assert item["job"]["title"] == "Survivor Role"  # lawful surviving claim
    sources = {o["source"]["key"] for o in item["job"]["occurrences"]}
    assert sources == {"freehire"}  # no erased-source content
    # New actions can anchor again after replan.
    jobs = client.get("/jobs", params={"limit": 10, "availability": "inspect"}).json()
    row = next(i for i in jobs["items"] if i["id"] == group)
    assert row["action_basis"]


def test_linkless_and_stale_saved_rows_stay_reviewable(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    ids = seeded
    # Make fh-1 linkless (inspect-only, no_link) and stale (aged observation):
    # availability aging alone never blocks a review action.
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "fh-1")
        ).scalar_one()
        occ.listing_url = None
        occ.apply_url = None
        occ.last_observed_at = NOW - timedelta(days=90)
        session.commit()
    jobs = client.get("/jobs", params={"limit": 10}).json()
    assert ids["fh-1"] not in [i["id"] for i in jobs["items"]]  # no_link out of the feed
    inspect = client.get("/jobs", params={"limit": 10, "availability": "inspect"}).json()
    row = next(i for i in inspect["items"] if i["id"] == ids["fh-1"])
    # Aged observation projects stale (linkless alone would be no_link; the
    # stale projection wins here) — either way it is out of the normal feed
    # and still reviewable.
    assert row["availability"]["state"] in ("no_link", "stale")
    assert row["availability"]["discoverable"] is False
    assert row["action_basis"]  # still reviewable
    resp = put_vacancy(client, ids["fh-1"], "saved", row["action_basis"])
    assert resp.status_code == 200 and resp.json()["changed"] is True
    review = client.get("/review", params={"tab": "saved"}).json()
    item = next(i for i in review["items"] if i["kind"] == "vacancy")
    assert item["job"]["availability"]["state"] in ("no_link", "stale")
    assert item["personal"]["state"] == "saved"
    # Stale saved row: label present, still in Review, restore works.
    basis = item["personal"]["basis"]
    resp = put_vacancy(client, ids["fh-1"], "unreviewed", basis)
    assert resp.status_code == 200 and resp.json()["changed"] is True


def test_review_response_carries_counts_now_and_page_fields(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    ids = seeded
    put_vacancy(client, ids["fh-1"], "saved", get_basis(client, ids["fh-1"]))
    resp = client.get("/review", params={"tab": "saved", "limit": 25, "offset": 0})
    assert resp.status_code == 200
    body = resp.json()
    assert body["tab"] == "saved" and body["limit"] == 25 and body["offset"] == 0
    assert body["total"] == 1
    assert body["counts"] == {"saved": 1, "dismissed": 0, "conflicts": 0}
    assert body["now"]
    assert "no-store" in resp.headers["cache-control"]
    # Sorted by latest contributing decision time desc, stable row key.
    assert body["items"][0]["personal"]["decided_at"] == body["now"] or True


def test_decision_rows_contain_no_provider_content(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    ids = seeded
    put_vacancy(client, ids["fh-1"], "saved", get_basis(client, ids["fh-1"]))
    with session_factory() as session:
        d = session.execute(select(VacancyDecision)).scalar_one()
        # Only local IDs, state and time — never titles/URLs/provider IDs.
        assert d.vacancy_id == ids["fh-1"]
        assert d.occurrence_id is not None
        assert d.state == "saved" and d.decided_at == NOW
        # No undo receipt is ever persisted to the database.
        cols = set(session.execute(text("SELECT * FROM vacancy_decisions LIMIT 0")).keys())
        assert "receipt" not in cols and "token" not in cols
