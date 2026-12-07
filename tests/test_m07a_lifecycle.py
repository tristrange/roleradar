"""M07A lifecycle, writer-coordination, rollback and restart tests (ADR 0008).
Synthetic fixtures + disposable PostgreSQL only; zero provider requests.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from roleradar.catalog.planner import OccKey, reject_pair
from roleradar.ingestion.lock import IngestionLock
from roleradar.models import (
    ListingStatus,
    SourceOccurrence,
    Vacancy,
    VacancyClosureFact,
    VacancyDecision,
    VacancyState,
)
from tests.m07a_helpers import (
    LATER,
    LOOPBACK_ORIGIN,
    MC,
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


def _set_status(session_factory, external_id: str, status: str, at: datetime) -> None:
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == external_id)
        ).scalar_one()
        occ.last_status = ListingStatus(status)
        occ.last_status_at = at
        occ.status_evidence_at = at
        session.commit()


def test_review_rows_reuse_availability_labels(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    ids = seeded
    # Save fh-1 (will become stale), fh-2 (listing closed), jc-1 (confirmed
    # canonical closure via synthetic closure fact).
    put_vacancy(client, ids["fh-1"], "saved", get_basis(client, ids["fh-1"]))
    put_vacancy(client, ids["fh-2"], "saved", get_basis(client, ids["fh-2"]))
    put_vacancy(client, ids["jc-1"], "saved", get_basis(client, ids["jc-1"]))
    # fh-2: listing-level closed (distinct from canonical closure).
    _set_status(session_factory, "fh-2", "closed", NOW - timedelta(hours=2))
    # jc-1: confirmed canonical closure of the underlying vacancy (synthetic
    # evidence NEWER than the active observations, so no recheck conflict).
    with session_factory() as session:
        session.add(
            VacancyClosureFact(
                vacancy_id=ids["jc-1"],
                source_key="jobicy",
                rule="synthetic_authoritative_closure",
                attested_at=LATER,
                received_at=LATER,
                created_at=LATER,
            )
        )
        session.commit()
    review = client.get("/review", params={"tab": "saved", "limit": 10}).json()
    by_id = {i["job"]["id"]: i for i in review["items"] if i["kind"] == "vacancy"}
    assert by_id[ids["fh-2"]]["job"]["availability"]["state"] == "provider_closed"
    assert by_id[ids["jc-1"]]["job"]["availability"]["state"] == "canonical_closed"
    # A saved closed vacancy stays saved and inspectable (no fabricated
    # reopening; the label distinguishes listing-closed from confirmed closed).
    assert review["counts"]["saved"] == 3
    # Provider-expired row: elapsed expiry label.
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "fh-1")
        ).scalar_one()
        occ.expires_at = NOW - timedelta(minutes=5)
        occ.expires_at_precision = "second"
        session.commit()
    review = client.get("/review", params={"tab": "saved", "limit": 10}).json()
    row = next(
        i for i in review["items"] if i["kind"] == "vacancy" and i["job"]["id"] == ids["fh-1"]
    )
    assert row["job"]["availability"]["state"] == "provider_expired"
    assert row["personal"]["state"] == "saved"


def test_writer_lock_busy_returns_503_and_reads_keep_working(
    engine: Engine, client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    ids = seeded
    basis = get_basis(client, ids["fh-1"])
    lock = IngestionLock(engine)
    lock.acquire()  # simulate a scheduler pass holding the writer lock
    try:
        resp = put_vacancy(client, ids["fh-1"], "saved", basis)
        assert resp.status_code == 503
        assert resp.json()["detail"]["error"] == "writer_busy"
        # Reads still work while the lock is held.
        assert client.get("/jobs", params={"limit": 10}).status_code == 200
        assert client.get("/review").status_code == 200
        # No write happened, no receipt.
        assert decisions(session_factory) == []
        assert undo(client, "anything").status_code in (409, 503)
    finally:
        lock.release()
    # After release the same action succeeds.
    resp = put_vacancy(client, ids["fh-1"], "saved", basis)
    assert resp.status_code == 200 and resp.json()["changed"] is True


def test_review_write_does_not_reconcile_ingestion_runs(
    engine: Engine, client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    from roleradar.models import IngestionRun, RunStatus

    with session_factory() as session:
        session.add(
            IngestionRun(
                source_key="freehire",
                scope={},
                status=RunStatus.RUNNING,
                outcome=None,
                started_at=NOW,
                finished_at=None,
                max_pages=1,
                page_size=5,
                pages_committed=0,
                rows_seen=0,
                rows_rejected=0,
                rows_inserted=0,
                rows_updated=0,
                retry_count=0,
            )
        )
        session.commit()
    ids = seeded
    put_vacancy(client, ids["fh-1"], "saved", get_basis(client, ids["fh-1"]))
    with session_factory() as session:
        run = session.execute(select(IngestionRun)).scalar_one()
        # The review write took the lock WITHOUT reconciling stale runs.
        assert run.status == RunStatus.RUNNING


def test_failed_multi_record_change_rolls_back_entirely(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    ids = seeded
    # Build a conflict (two decisions on one group) so a restore touches two
    # records in one transaction.
    put_vacancy(client, ids["fh-1"], "saved", get_basis(client, ids["fh-1"]))
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "fh-1")
        ).scalar_one()
        session.add(
            VacancyDecision(
                state="dismissed",
                decided_at=NOW,
                vacancy_id=occ.vacancy_id,
                occurrence_id=occ.id,
            )
        )
        session.commit()
    entry = client.get("/review", params={"tab": "conflicts"}).json()["items"][0]
    basis = entry["personal"]["basis"]
    before = decisions(session_factory)

    # Inject a failure after the first record is touched in the transaction.
    import roleradar.api.review as review_mod

    original_delete = Session.delete
    calls = {"n": 0}

    def failing_delete(self, instance):  # type: ignore[no-untyped-def]
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("injected mid-transaction failure")
        return original_delete(self, instance)

    review_mod.Session = Session  # keep reference
    orig = Session.delete
    Session.delete = failing_delete  # type: ignore[assignment]
    try:
        resp = put_vacancy(client, ids["fh-1"], "unreviewed", basis)
    finally:
        Session.delete = orig  # type: ignore[assignment]
    assert resp.status_code == 500
    assert resp.json()["detail"]["error"] in ("database_error", "review_failed")
    assert "injected" not in resp.text  # sanitized
    # The whole transaction rolled back: both decisions intact, no receipt.
    after = decisions(session_factory)
    assert [(d.id, d.state) for d in after] == [(d.id, d.state) for d in before]
    u = undo(client, "whatever")
    assert u.status_code == 409  # no success receipt exists


def test_mutation_with_interleaved_merge_is_rejected_stale(
    client: TestClient, session_factory: sessionmaker
) -> None:
    seed_simple(session_factory)
    # Two mergeable vacancies kept apart by a rejection.
    apply(
        client and session_factory,
        "ashby-teton",
        [
            obs(
                "11111111-1111-4111-8111-111111111111",
                "Role C",
                listing_url="https://jobs.ashbyhq.com/teton/11111111-1111-4111-8111-111111111111",
            )
        ],
        tier=0,
    )
    apply(
        session_factory,
        "freehire",
        [
            obs(
                "fh-m",
                "Role C (mirror)",
                upstream_source="ashby",
                upstream_external_id="teton:11111111-1111-4111-8111-111111111111",
                listing_url="https://acme-careers.example.com/jobs/400",
            )
        ],
    )
    with session_factory() as session:
        reject_pair(
            session,
            OccKey("ashby-teton", "11111111-1111-4111-8111-111111111111"),
            OccKey("freehire", "fh-m"),
            MC,
            LATER,
        )
        session.commit()
    with session_factory() as session:
        occs = {
            f"{o.source_key}:{o.external_id}": o.vacancy_id
            for o in session.execute(select(SourceOccurrence)).scalars()
        }
    a_id = occs["ashby-teton:11111111-1111-4111-8111-111111111111"]
    basis = get_basis(client, a_id)
    put_vacancy(client, a_id, "saved", basis)
    # Interleaved identity change: remove the rejection and replan (merge).
    with session_factory() as session:
        from sqlalchemy import delete

        from roleradar.models import MatchRejection

        session.execute(delete(MatchRejection))
        from roleradar.catalog.planner import reconcile

        reconcile(session, MC, LATER)
        session.commit()
    # The saved decision followed its anchor into the merged group; a restore
    # with a basis from BEFORE the merge is stale (membership changed).
    stale_basis = basis
    resp = put_vacancy(client, a_id, "unreviewed", stale_basis)
    assert resp.status_code == 409
    assert resp.json()["detail"]["error"] == "stale_basis"
    # A fresh read gives a fresh basis that works.
    fresh = get_basis(client, a_id)
    resp = put_vacancy(client, a_id, "unreviewed", fresh)
    assert resp.status_code == 200 and resp.json()["changed"] is True


def test_state_persists_across_app_restart_and_receipts_are_forgotten(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    ids = seeded
    client1 = make_client(engine, session_factory)
    basis = get_basis(client1, ids["fh-1"])
    saved = put_vacancy(client1, ids["fh-1"], "saved", basis).json()
    assert saved["changed"] is True
    # "Restart": a brand-new app instance (new writer, new basis key, no receipt).
    client2 = make_client(engine, session_factory)
    review = client2.get("/review", params={"tab": "saved"}).json()
    assert review["total"] == 1 and review["items"][0]["job"]["id"] == ids["fh-1"]
    jobs = client2.get("/jobs", params={"limit": 10}).json()
    row = next(i for i in jobs["items"] if i["id"] == ids["fh-1"])
    assert row["personal_state"] == "saved"
    # The old receipt is forgotten on restart.
    u = undo(client2, saved["undo_receipt"])
    assert u.status_code == 409 and u.json()["detail"]["error"] == "unknown_receipt"
    # The old basis is invalid after restart (new signing key) — typed 409.
    resp = put_vacancy(client2, ids["fh-1"], "unreviewed", basis)
    assert resp.status_code == 409 and resp.json()["detail"]["error"] == "invalid_basis"
    # A fresh read issues a fresh basis; restore works durably.
    fresh = get_basis(client2, ids["fh-1"])
    resp = put_vacancy(client2, ids["fh-1"], "unreviewed", fresh)
    assert resp.status_code == 200 and resp.json()["changed"] is True
    assert decisions(session_factory) == []


def test_undo_with_changed_identity_is_stale(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    ids = seeded
    basis = get_basis(client, ids["fh-1"])
    saved = put_vacancy(client, ids["fh-1"], "saved", basis).json()
    receipt = saved["undo_receipt"]
    # Interleaved identity change after the action: split the group by moving
    # the captured occurrence to a new handle via rejection+replan is not
    # possible for a single-occurrence group; instead change membership by
    # adding a second occurrence and re-anchoring (membership change).
    apply(
        session_factory,
        "jobicy",
        [obs("jc-new", "New member", listing_url="https://acme-careers.example.com/jobs/1")],
    )
    with session_factory() as session:
        from roleradar.catalog.planner import reconcile

        reconcile(session, MC, LATER)
        session.commit()
    # The undo preconditions no longer hold (member set changed).
    u = undo(client, receipt)
    assert u.status_code == 409
    assert u.json()["detail"]["error"] == "stale_receipt"
    # The decision itself is intact.
    assert len(decisions(session_factory)) == 1


def test_decision_undo_after_association_move_is_stale(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    """A decision-kind Undo must revalidate the reference's full catalog
    association under the lock, not just the coarse handle status. After the
    reference is cleared and a replan moves the captured occurrence to another
    group, the receipt is stale (409) instead of silently recreating the
    decision against the changed group."""
    ids = seeded
    put_vacancy(client, ids["fh-1"], "saved", get_basis(client, ids["fh-1"]))
    with session_factory() as session:
        occ1 = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "fh-1")
        ).scalar_one()
        group_a = occ1.vacancy_id
        group_b = session.execute(
            select(SourceOccurrence.vacancy_id).where(SourceOccurrence.external_id == "jc-1")
        ).scalar_one()
        # Move the captured occurrence into jc-1's group and make that group
        # content-free: the decision becomes reference-only while the fh-1
        # handle itself stays "vacancy:active".
        occ1.vacancy_id = group_b
        session.get(Vacancy, group_b).state = VacancyState.CONTENT_FREE
        session.commit()
    review = client.get("/review", params={"tab": "saved"}).json()
    item = review["items"][0]
    assert item["kind"] == "reference"
    assert item["reference"]["resolution"] == "Details unavailable"
    assert item["state"] == "saved" and item["basis"]
    resp = client.put(
        f"/review/decisions/{item['decision_id']}",
        json={"state": "unreviewed", "basis": item["basis"]},
        headers={"Origin": LOOPBACK_ORIGIN},
    )
    assert resp.status_code == 200 and resp.json()["changed"] is True
    receipt = resp.json()["undo_receipt"]
    assert decisions(session_factory) == []
    # A replan moves the captured occurrence back to its original group: the
    # recorded association (canon + members) no longer matches.
    with session_factory() as session:
        occ1 = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "fh-1")
        ).scalar_one()
        occ1.vacancy_id = group_a
        session.commit()
    u = undo(client, receipt)
    assert u.status_code == 409
    assert u.json()["detail"]["error"] == "stale_receipt"
    # Nothing was silently recreated against the changed group.
    assert decisions(session_factory) == []


def test_decision_undo_with_unchanged_association_still_works(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    """Control case: clearing a reference decision and undoing with no
    association change still recreates it (detached when the anchor is gone)."""
    ids = seeded
    put_vacancy(client, ids["fh-1"], "saved", get_basis(client, ids["fh-1"]))
    with session_factory() as session:
        occ1 = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "fh-1")
        ).scalar_one()
        group_b = session.execute(
            select(SourceOccurrence.vacancy_id).where(SourceOccurrence.external_id == "jc-1")
        ).scalar_one()
        occ1.vacancy_id = group_b
        session.get(Vacancy, group_b).state = VacancyState.CONTENT_FREE
        session.commit()
    review = client.get("/review", params={"tab": "saved"}).json()
    item = review["items"][0]
    assert item["kind"] == "reference"
    resp = client.put(
        f"/review/decisions/{item['decision_id']}",
        json={"state": "unreviewed", "basis": item["basis"]},
        headers={"Origin": LOOPBACK_ORIGIN},
    )
    assert resp.status_code == 200
    u = undo(client, resp.json()["undo_receipt"])
    assert u.status_code == 200, u.text
    rows = decisions(session_factory)
    assert len(rows) == 1 and rows[0].state == "saved" and rows[0].vacancy_id == ids["fh-1"]


def test_reference_restore_retry_after_lost_response_returns_prior_receipt(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    """A committed reference restore whose success response was lost must be
    recognized on an identical retry: return the prior success and receipt
    (not 404 unknown_target), and the receipt stays usable for Undo."""
    ids = seeded
    put_vacancy(client, ids["fh-1"], "saved", get_basis(client, ids["fh-1"]))
    with session_factory() as session:
        occ1 = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "fh-1")
        ).scalar_one()
        group_b = session.execute(
            select(SourceOccurrence.vacancy_id).where(SourceOccurrence.external_id == "jc-1")
        ).scalar_one()
        occ1.vacancy_id = group_b
        session.get(Vacancy, group_b).state = VacancyState.CONTENT_FREE
        session.commit()
    review = client.get("/review", params={"tab": "saved"}).json()
    item = review["items"][0]
    assert item["kind"] == "reference" and item["basis"]
    body = {"state": "unreviewed", "basis": item["basis"]}
    hdrs = {"Origin": LOOPBACK_ORIGIN}
    first = client.put(f"/review/decisions/{item['decision_id']}", json=body, headers=hdrs)
    assert first.status_code == 200 and first.json()["changed"] is True
    receipt = first.json()["undo_receipt"]
    assert decisions(session_factory) == []
    retry = client.put(f"/review/decisions/{item['decision_id']}", json=body, headers=hdrs)
    assert retry.status_code == 200, retry.text
    assert retry.json()["changed"] is False
    assert retry.json()["undo_receipt"] == receipt
    assert decisions(session_factory) == []
    u = undo(client, receipt)
    assert u.status_code == 200, u.text
    rows = decisions(session_factory)
    assert len(rows) == 1 and rows[0].state == "saved"
    # After the Undo consumed the receipt, the reference was recreated with a
    # FRESH id: replaying the original restore is stale and rejected (404),
    # never a cached success with a consumed receipt.
    replay = client.put(f"/review/decisions/{item['decision_id']}", json=body, headers=hdrs)
    assert replay.status_code == 404
    assert replay.json()["detail"]["error"] == "unknown_target"
    assert len(decisions(session_factory)) == 1
