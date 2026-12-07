"""M07A backend tests: daily workflow, mutation semantics, counts/pagination,
access control and mode-C isolation (ADR 0008). Synthetic fixtures and the
disposable PostgreSQL only; review reads/writes make zero provider requests.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.models import VacancyDecision
from tests.m07a_helpers import (
    LOOPBACK_ORIGIN,
    NOW,
    apply,
    decisions,
    get_basis,
    make_client,
    obs,
    put_vacancy,
    seed_simple,
    undo,
)


@pytest.fixture()
def client(engine: Engine, session_factory: sessionmaker) -> TestClient:
    return make_client(engine, session_factory)


@pytest.fixture()
def seeded(session_factory: sessionmaker) -> dict[str, int]:
    return seed_simple(session_factory)


def test_jobs_rows_carry_personal_state_and_basis(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    resp = client.get("/jobs", params={"limit": 10})
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 3
    for item in body["items"]:
        assert item["personal_state"] == "unreviewed"
        assert item["action_basis"]
    # Review-bearing responses are no-store.
    assert "no-store" in resp.headers["cache-control"]
    detail = client.get(f"/jobs/{seeded['fh-1']}")
    assert detail.status_code == 200
    assert detail.json()["personal_state"] == "unreviewed"
    assert detail.json()["action_basis"]
    assert "no-store" in detail.headers["cache-control"]


def test_save_from_row_and_detail_keeps_discovery_position_and_adds_review_row(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    ids = seeded
    before = [i["id"] for i in client.get("/jobs", params={"limit": 10}).json()["items"]]
    # Save fh-1 from its detail (basis bound to the exact requested handle).
    basis = get_basis(client, ids["fh-1"])
    resp = put_vacancy(client, ids["fh-1"], "saved", basis)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["changed"] is True and body["state"] == "saved"
    assert body["decision_id"] and body["undo_receipt"]
    # Saved stays in Browse/For You in its usual order, labelled saved.
    after = client.get("/jobs", params={"limit": 10}).json()
    assert [i["id"] for i in after["items"]] == before
    row = next(i for i in after["items"] if i["id"] == ids["fh-1"])
    assert row["personal_state"] == "saved"
    # ...and appears in Review -> Saved with the same canonical row.
    review = client.get("/review", params={"tab": "saved"}).json()
    assert review["counts"] == {"saved": 1, "dismissed": 0, "conflicts": 0}
    assert review["total"] == 1
    item = review["items"][0]
    assert item["kind"] == "vacancy" and item["job"]["id"] == ids["fh-1"]
    assert item["personal"]["state"] == "saved"
    assert item["personal"]["basis"]
    # Persistence: the decision row is in the database (survives restarts).
    rows = decisions(session_factory)
    assert len(rows) == 1 and rows[0].state == "saved"
    assert rows[0].vacancy_id == ids["fh-1"]


def test_dismiss_hides_from_both_discovery_modes_and_lands_in_dismissed(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    ids = seeded
    basis = get_basis(client, ids["jc-1"])
    resp = put_vacancy(client, ids["jc-1"], "dismissed", basis)
    assert resp.status_code == 200 and resp.json()["changed"] is True
    # Excluded before total/order/pagination in BOTH modes.
    for params in ({"limit": 10}, {"limit": 10, "availability": "inspect"}):
        body = client.get("/jobs", params=params).json()
        assert body["total"] == 2
        assert ids["jc-1"] not in [i["id"] for i in body["items"]]
    # Direct detail route remains accessible with the decision shown.
    detail = client.get(f"/jobs/{ids['jc-1']}")
    assert detail.status_code == 200
    assert detail.json()["personal_state"] == "dismissed"
    assert detail.json()["action_basis"]
    # Dismissed tab shows it; counts cover it.
    review = client.get("/review", params={"tab": "dismissed"}).json()
    assert review["counts"]["dismissed"] == 1 and review["total"] == 1
    assert review["items"][0]["job"]["id"] == ids["jc-1"]
    # Saved tab is empty; conflicts zero.
    assert client.get("/review", params={"tab": "saved"}).json()["total"] == 0
    assert client.get("/review", params={"tab": "conflicts"}).json()["total"] == 0


def test_restore_clears_decision_and_undo_reverts_save_and_dismiss(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    ids = seeded
    # Save then undo.
    basis = get_basis(client, ids["fh-1"])
    saved = put_vacancy(client, ids["fh-1"], "saved", basis).json()
    assert saved["undo_receipt"]
    u = undo(client, saved["undo_receipt"])
    assert u.status_code == 200 and u.json()["changed"] is True
    assert client.get("/jobs", params={"limit": 10}).json()["items"][0]["personal_state"] in (
        "unreviewed",
    )
    rows = decisions(session_factory)
    assert rows == []
    # A repeated successful undo has no further effect.
    u2 = undo(client, saved["undo_receipt"])
    assert u2.status_code == 200 and u2.json()["changed"] is False
    # Dismiss then undo.
    basis2 = get_basis(client, ids["fh-2"])
    dismissed = put_vacancy(client, ids["fh-2"], "dismissed", basis2).json()
    assert ids["fh-2"] not in [
        i["id"] for i in client.get("/jobs", params={"limit": 10}).json()["items"]
    ]
    u3 = undo(client, dismissed["undo_receipt"])
    assert u3.status_code == 200 and u3.json()["changed"] is True
    body = client.get("/jobs", params={"limit": 10}).json()
    assert ids["fh-2"] in [i["id"] for i in body["items"]]
    assert decisions(session_factory) == []
    # Restore (durable) after the receipt is gone: save, then restore via PUT.
    basis3 = get_basis(client, ids["fh-2"])
    put_vacancy(client, ids["fh-2"], "saved", basis3)
    review = client.get("/review", params={"tab": "saved"}).json()
    restore_basis = review["items"][0]["personal"]["basis"]
    restored = put_vacancy(client, ids["fh-2"], "unreviewed", restore_basis)
    assert restored.status_code == 200 and restored.json()["state"] == "unreviewed"
    assert client.get("/review", params={"tab": "saved"}).json()["total"] == 0
    assert decisions(session_factory) == []


def test_desired_state_repeat_is_noop_and_identical_retry_returns_prior_receipt(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    ids = seeded
    basis = get_basis(client, ids["fh-1"])
    first = put_vacancy(client, ids["fh-1"], "saved", basis).json()
    assert first["changed"] is True
    row = decisions(session_factory)[0]
    # Repeat with the current basis: no write, no timestamp change, no fresh
    # receipt, but the latest identical committed request returns the prior one.
    again = put_vacancy(client, ids["fh-1"], "saved", basis)
    assert again.status_code == 200
    body = again.json()
    assert body["changed"] is False and body["undo_receipt"] == first["undo_receipt"]
    rows = decisions(session_factory)
    assert len(rows) == 1 and rows[0].id == row.id and rows[0].decided_at == row.decided_at
    # The pre-save basis is now stale (the affected decision set changed).
    stale = put_vacancy(client, ids["fh-1"], "dismissed", basis)
    assert stale.status_code == 409
    assert stale.json()["detail"]["error"] == "stale_basis"
    # With a FRESH basis, switching saved->dismissed is an invalid transition.
    fresh_basis = get_basis(client, ids["fh-1"])
    switch = put_vacancy(client, ids["fh-1"], "dismissed", fresh_basis)
    assert switch.status_code == 409
    assert switch.json()["detail"]["error"] == "invalid_transition"
    # Restore with a fresh basis clears the decision.
    restore = put_vacancy(client, ids["fh-1"], "unreviewed", fresh_basis).json()
    assert restore["changed"] is True
    # Fresh basis works again (fresh decision gets a fresh ID).
    basis2 = get_basis(client, ids["fh-1"])
    fresh = put_vacancy(client, ids["fh-1"], "saved", basis2).json()
    assert fresh["changed"] is True and fresh["decision_id"] != row.id


def test_undo_does_not_overwrite_a_newer_decision(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    ids = seeded
    first = put_vacancy(client, ids["fh-1"], "saved", get_basis(client, ids["fh-1"])).json()
    receipt = first["undo_receipt"]
    # After the save, restore and save again (fresh decision ID) before undo.
    fresh = get_basis(client, ids["fh-1"])
    restore = put_vacancy(client, ids["fh-1"], "unreviewed", fresh)
    assert restore.status_code == 200 and restore.json()["changed"] is True
    basis2 = get_basis(client, ids["fh-1"])
    second = put_vacancy(client, ids["fh-1"], "saved", basis2).json()
    assert second["decision_id"] != first["decision_id"]
    # The old receipt was replaced by the newer change: unknown now.
    u = undo(client, receipt)
    assert u.status_code == 409
    assert u.json()["detail"]["error"] == "unknown_receipt"
    # The newer decision is intact.
    rows = decisions(session_factory)
    assert [r.id for r in rows] == [second["decision_id"]]


def test_undo_receipt_expiry_and_unknown(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    class MutableClock:
        def __init__(self, t: datetime) -> None:
            self.t = t

        def __call__(self) -> datetime:
            return self.t

    clock = MutableClock(NOW)
    client = make_client(engine, session_factory, now=clock)
    ids = seeded
    assert undo(client, "not-a-receipt").status_code == 409
    basis = get_basis(client, ids["fh-1"])
    first = put_vacancy(client, ids["fh-1"], "saved", basis).json()
    # Within ten minutes the receipt works.
    clock.t = NOW + timedelta(minutes=9)
    assert undo(client, first["undo_receipt"]).status_code == 200
    # Past the ten-minute maximum life the (unconsumed) receipt is stale.
    second = put_vacancy(client, ids["fh-1"], "saved", get_basis(client, ids["fh-1"])).json()
    clock.t = NOW + timedelta(minutes=9) + timedelta(minutes=11)
    u = undo(client, second["undo_receipt"])
    assert u.status_code == 409
    assert u.json()["detail"]["error"] == "receipt_expired"


def test_review_counts_cover_all_decisions_and_pages_are_stable(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    ids = seeded
    # Save fh-1, dismiss jc-1, leave fh-2 unreviewed.
    put_vacancy(client, ids["fh-1"], "saved", get_basis(client, ids["fh-1"]))
    put_vacancy(client, ids["jc-1"], "dismissed", get_basis(client, ids["jc-1"]))
    review = client.get("/review").json()
    assert review["tab"] == "saved" and review["counts"] == {
        "saved": 1,
        "dismissed": 1,
        "conflicts": 0,
    }
    # Default pagination: limit 25, offset 0; cap at 100.
    assert review["limit"] == 25 and review["offset"] == 0
    assert client.get("/review", params={"limit": 101}).status_code == 422
    assert client.get("/review", params={"tab": "bogus"}).status_code == 422
    # Review counts are independent of Browse filters: a q that matches
    # nothing still leaves the Review counts untouched.
    filtered = client.get("/jobs", params={"q": "zzz-no-match", "limit": 5}).json()
    assert filtered["total"] == 0
    assert client.get("/review").json()["counts"]["saved"] == 1
    # Discovery totals count the filtered canonical results AFTER dismissal.
    all_jobs = client.get("/jobs", params={"limit": 10}).json()
    assert all_jobs["total"] == 2
    inspect = client.get("/jobs", params={"availability": "inspect", "limit": 10}).json()
    assert inspect["total"] == 2
    # Stable pagination at a fixed clock: two consecutive reads agree.
    p1 = client.get("/review", params={"limit": 1, "offset": 0}).json()
    p2 = client.get("/review", params={"limit": 1, "offset": 1}).json()
    assert p1["total"] == p2["total"] == 1


def test_dismissal_on_page_boundary_keeps_pagination_consistent(
    client: TestClient, session_factory: sessionmaker
) -> None:
    # Seed 5 vacancies; page size 2 via limit=2.
    apply(
        session_factory,
        "freehire",
        [
            obs(
                f"fh-{i}",
                f"Role {i}",
                location_text="Copenhagen",
                listing_url=f"https://acme-careers.example.com/jobs/{i}",
            )
            for i in range(1, 6)
        ],
    )
    page1 = client.get("/jobs", params={"limit": 2, "offset": 0}).json()
    assert page1["total"] == 5
    first_page_ids = [i["id"] for i in page1["items"]]
    # Dismiss the newest row (first on page 1): total drops BEFORE pagination.
    put_vacancy(client, first_page_ids[0], "dismissed", get_basis(client, first_page_ids[0]))
    page1b = client.get("/jobs", params={"limit": 2, "offset": 0}).json()
    assert page1b["total"] == 4
    assert first_page_ids[0] not in [i["id"] for i in page1b["items"]]
    # The last page clamps server-side: offset beyond the new total is empty.
    last = client.get("/jobs", params={"limit": 2, "offset": 4}).json()
    assert last["total"] == 4 and last["items"] == []


# ---------------------------------------------------------------------------
# Access control and mode-C isolation
# ---------------------------------------------------------------------------


def test_review_mutations_reject_cross_site_null_and_foreign_origins(
    client: TestClient, seeded
) -> None:
    ids = seeded
    basis = get_basis(client, ids["fh-1"])
    for origin in (
        "https://evil.example.com",
        "null",
        "http://127.0.0.1:9999",
        "http://localhost:8000",
    ):
        resp = put_vacancy(client, ids["fh-1"], "saved", basis, origin=origin)
        assert resp.status_code == 403, (origin, resp.status_code)
        assert resp.json()["detail"]["error"] == "cross_origin"
    # Malformed origin header.
    resp = put_vacancy(client, ids["fh-1"], "saved", basis, headers={"Origin": "::::"})
    assert resp.status_code == 403
    # Non-loopback Host.
    resp = client.put(
        f"/review/vacancies/{ids['fh-1']}",
        json={"state": "saved", "basis": basis},
        headers={"Host": "0.0.0.0:8000", "Origin": "http://0.0.0.0:8000"},
    )
    assert resp.status_code == 403
    assert resp.json()["detail"]["error"] == "non_loopback_host"
    # No Origin (CLI client) still works with a loopback Host + valid basis.
    resp = put_vacancy(client, ids["fh-1"], "saved", basis, origin=None)
    assert resp.status_code == 200, resp.text


def test_review_mutation_accepts_matching_loopback_dev_proxy_pair(
    client: TestClient, seeded
) -> None:
    """The local Vite dev proxy forwards the browser's own loopback Host/Origin
    pair unchanged (no changeOrigin rewrite), so Host "localhost:5173" with
    Origin "http://localhost:5173" is a valid same-origin loopback pair — while
    a rewritten Host with the untouched browser Origin stays rejected."""
    ids = seeded
    basis = get_basis(client, ids["fh-1"])
    resp = put_vacancy(
        client,
        ids["fh-1"],
        "saved",
        basis,
        headers={"Host": "localhost:5173", "Origin": "http://localhost:5173"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["changed"] is True
    basis2 = get_basis(client, ids["fh-2"])
    resp2 = put_vacancy(
        client,
        ids["fh-2"],
        "saved",
        basis2,
        headers={"Host": "127.0.0.1:8000", "Origin": "http://localhost:5173"},
    )
    assert resp2.status_code == 403
    assert resp2.json()["detail"]["error"] == "cross_origin"


def test_review_mutations_reject_oversized_and_malformed_bodies(client: TestClient, seeded) -> None:
    ids = seeded
    basis = get_basis(client, ids["fh-1"])
    # Oversized body.
    big = client.put(
        f"/review/vacancies/{ids['fh-1']}",
        content=b'{"state": "saved", "basis": "' + b"x" * (17 * 1024) + b'"}',
        headers={"Content-Type": "application/json", "Origin": LOOPBACK_ORIGIN},
    )
    assert big.status_code == 413
    assert big.json()["detail"]["error"] == "body_too_large"
    # Malformed JSON: sanitized 422 (no echoed input).
    bad = client.put(
        f"/review/vacancies/{ids['fh-1']}",
        content=b'{"state": "saved", "basis": ',
        headers={"Content-Type": "application/json", "Origin": LOOPBACK_ORIGIN},
    )
    assert bad.status_code == 422
    assert bad.json()["detail"] == {
        "error": "invalid_request",
        "message": "the request body is not valid JSON",
    }
    # Schema failure (bad state value) is sanitized too — the invalid value
    # must not be echoed.
    schema_bad = client.put(
        f"/review/vacancies/{ids['fh-1']}",
        json={"state": "exploded-secret-value", "basis": basis},
        headers={"Origin": LOOPBACK_ORIGIN},
    )
    assert schema_bad.status_code == 422
    assert "exploded-secret-value" not in schema_bad.text
    # Wrong content type.
    wrong_ct = client.put(
        f"/review/vacancies/{ids['fh-1']}",
        content=b"state=saved",
        headers={"Content-Type": "text/plain", "Origin": LOOPBACK_ORIGIN},
    )
    assert wrong_ct.status_code == 415


def test_review_mutation_errors_are_no_store_and_forgeries_fail(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    ids = seeded
    # Forged basis (valid shape, wrong signature).
    resp = put_vacancy(client, ids["fh-1"], "saved", "v1.AAAA.BBBB")
    assert resp.status_code == 409
    assert resp.json()["detail"]["error"] == "invalid_basis"
    assert "no-store" in resp.headers["cache-control"]
    # A basis issued for another handle cannot address this target (a live
    # ordinal or provider identifier cannot collide into a review target).
    other_basis = get_basis(client, ids["fh-2"])
    resp = put_vacancy(client, ids["fh-1"], "saved", other_basis)
    assert resp.status_code == 409
    # Unknown target.
    resp = put_vacancy(client, 999999, "saved", other_basis)
    assert resp.status_code in (404, 409)
    # GET /review error responses are no-store as well.
    err = client.get("/review", params={"limit": 0})
    assert err.status_code == 422 and "no-store" in err.headers["cache-control"]
    # Nothing was written.
    assert decisions(session_factory) == []


def test_review_makes_zero_provider_requests_and_persists_no_live_content(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    from roleradar.models import ProviderRequest

    ids = seeded
    put_vacancy(client, ids["fh-1"], "saved", get_basis(client, ids["fh-1"]))
    put_vacancy(client, ids["jc-1"], "dismissed", get_basis(client, ids["jc-1"]))
    client.get("/review")
    client.get("/jobs", params={"limit": 10})
    client.get(f"/jobs/{ids['fh-1']}")
    with session_factory() as session:
        assert session.execute(select(func.count(ProviderRequest.id))).scalar_one() == 0
        # Decision rows carry no provider content: only IDs, state, time.
        for d in session.execute(select(VacancyDecision)).scalars():
            assert set(d.__table__.columns.keys()) == {
                "id",
                "state",
                "decided_at",
                "vacancy_id",
                "occurrence_id",
            }


def test_live_ordinal_cannot_address_a_review_target(client: TestClient, seeded) -> None:
    ids = seeded
    # A live-shaped numeric payload with a colliding ordinal but no valid
    # basis is refused; even with a real basis for another vacancy it 409s.
    resp = client.put(
        "/review/vacancies/0",  # live ordinals start at 0; no vacancy 0 exists
        json={"state": "saved", "basis": "v1.AAAA.BBBB"},
        headers={"Origin": LOOPBACK_ORIGIN},
    )
    assert resp.status_code in (404, 409)
    basis = get_basis(client, ids["fh-1"])
    resp = client.put(
        f"/review/vacancies/{ids['fh-2']}",
        json={"state": "saved", "basis": basis},
        headers={"Origin": LOOPBACK_ORIGIN},
    )
    assert resp.status_code == 409 and resp.json()["detail"]["error"] == "invalid_basis"
