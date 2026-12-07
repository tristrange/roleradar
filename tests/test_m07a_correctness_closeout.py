"""M07A post-merge focused correctness closeout (post-merge review of `97c6961`).

Three concerns, each reproduced before fixing:

1. Undo receipt concurrency — `ReviewWriter.undo()` used to retrieve and
   validate the held receipt BEFORE acquiring the shared writer lock, so an
   interleaved committed review change could replace the receipt (or a
   concurrent duplicate Undo could pass the consumption check) before Undo
   obtained the lock. The receipt's identity, current ownership, consumption
   state and expiration are now revalidated UNDER the lock. The concurrency
   regressions below drive one `ReviewWriter` directly from two threads with
   event gates at the lock-acquisition seam (the single-process `serve` scope
   keeps exactly one writer instance), so the interleaving is deterministic.
2. Identical-request retries — `_apply_vacancy` / `_apply_decision` returned
   cached success for the latest identical committed request based only on
   the displayed desired state, bypassing changed identity/association
   preconditions and receipt expiry/consumption. The recorded post-action
   context is now validated under the lock before any cached success or
   receipt is returned.
3. Reference action bases — `decision_basis_payload()` bound only the coarse
   resolution fields (decision ID, handle, status, reason, state), so an
   interleaved association change that preserved those coarse fields (e.g. a
   move between two content-free groups) allowed a stale reference action.
   The payload now also binds the complete captured occurrence association
   (reusing `decision_association_context`).

Synthetic fixtures and the disposable PostgreSQL only; review reads/writes
make zero provider requests.
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.api.review import ReviewActionResult, ReviewError, ReviewWriter
from roleradar.catalog.planner import OccKey, reconcile, reject_pair
from roleradar.catalog.retention import enforce_retention_policy
from roleradar.config import RetentionPolicy
from roleradar.models import (
    MatchRejection,
    SourceOccurrence,
    Vacancy,
    VacancyState,
)
from tests.m07a_helpers import (
    LATER,
    LOOPBACK_ORIGIN,
    MC,
    NOW,
    UUID1,
    apply,
    decisions,
    future,
    get_basis,
    make_client,
    make_sources,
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


def _occ(session_factory, source_key: str, external_id: str) -> SourceOccurrence:
    with session_factory() as session:
        return session.execute(
            select(SourceOccurrence).where(
                SourceOccurrence.source_key == source_key,
                SourceOccurrence.external_id == external_id,
            )
        ).scalar_one()


def _writer(engine: Engine, session_factory: sessionmaker, now=NOW) -> ReviewWriter:
    return ReviewWriter(engine, session_factory, make_sources(), lambda: now)


def _issue_basis(writer: ReviewWriter, session_factory: sessionmaker, job_id: int) -> str:
    with session_factory() as session:
        basis = writer.issue_vacancy_basis(session, job_id, NOW)
    assert basis
    return basis


def _put_decision(client: TestClient, decision_id: int, basis: str):
    return client.put(
        f"/review/decisions/{decision_id}",
        json={"state": "unreviewed", "basis": basis},
        headers={"Origin": LOOPBACK_ORIGIN},
    )


def _reference_item(client: TestClient, tab: str = "saved") -> dict:
    item = client.get("/review", params={"tab": tab, "limit": 10}).json()["items"][0]
    assert item["kind"] == "reference"
    return item


def _move_occ_to_content_free_group(session_factory, external_id: str, target_group: int) -> None:
    """Move one occurrence into `target_group` and mark that group
    content-free, so a decision anchored on the occurrence resolves
    reference-only ("Details unavailable") with coarse fields that do NOT
    change when the occurrence later moves to another content-free group."""
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == external_id)
        ).scalar_one()
        occ.vacancy_id = target_group
        session.get(Vacancy, target_group).state = VacancyState.CONTENT_FREE
        session.commit()


def _group_of(session_factory, external_id: str) -> int:
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == external_id)
        ).scalar_one()
        return occ.vacancy_id


# ---------------------------------------------------------------------------
# Concern 1: undo receipt concurrency (revalidate under the writer lock)
# ---------------------------------------------------------------------------


def test_undo_rejects_receipt_replaced_by_newer_committed_action(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    """An interleaved committed review change replaces the held receipt while
    an Undo for the old receipt is in flight (paused at lock acquisition).
    The undo must revalidate receipt ownership under the lock and answer a
    typed 409 `unknown_receipt` — it must not apply the replaced receipt's
    undo (which would delete the still-valid first decision)."""
    ids = seeded
    writer = _writer(engine, session_factory)
    basis1 = _issue_basis(writer, session_factory, ids["fh-1"])
    first = writer.apply_vacancy_action(ids["fh-1"], "saved", basis1)
    assert isinstance(first, ReviewActionResult) and first.changed and first.undo_receipt
    receipt = first.undo_receipt

    undo_in_acquire = threading.Event()
    interleaved_done = threading.Event()
    orig_acquire = writer._acquire
    undo_thread: list[threading.Thread] = []

    def patched_acquire():  # gate only the undo thread at the lock seam
        if threading.current_thread() in undo_thread:
            undo_in_acquire.set()
            interleaved_done.wait(timeout=10)
        return orig_acquire()

    writer._acquire = patched_acquire  # type: ignore[method-assign]
    outcome: dict[str, object] = {}

    def run_undo() -> None:
        try:
            outcome["result"] = writer.undo(receipt)
        except ReviewError as exc:
            outcome["error"] = exc

    t = threading.Thread(target=run_undo)
    undo_thread.append(t)
    t.start()
    assert undo_in_acquire.wait(timeout=10)
    # Interleaved committed change on another vacancy: replaces the receipt.
    basis2 = _issue_basis(writer, session_factory, ids["fh-2"])
    second = writer.apply_vacancy_action(ids["fh-2"], "saved", basis2)
    assert isinstance(second, ReviewActionResult) and second.changed
    interleaved_done.set()
    t.join(timeout=10)
    assert not t.is_alive()

    err = outcome.get("error")
    assert isinstance(err, ReviewError)
    assert err.status == 409 and err.code == "unknown_receipt"
    # The undo did NOT run: both committed decisions are intact.
    rows = decisions(session_factory)
    assert {(d.vacancy_id, d.state) for d in rows} == {
        (ids["fh-1"], "saved"),
        (ids["fh-2"], "saved"),
    }


def test_concurrent_duplicate_undo_applies_exactly_once(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    """Two duplicate Undo attempts for the same receipt, the second entering
    the lock path only after the first Undo fully completed. Exactly one undo
    applies; the duplicate is a no-op — the cleared decision is recreated once
    (never duplicated), and the receipt is consumed."""
    ids = seeded
    writer = _writer(engine, session_factory)
    basis = _issue_basis(writer, session_factory, ids["fh-1"])
    saved = writer.apply_vacancy_action(ids["fh-1"], "saved", basis)
    assert isinstance(saved, ReviewActionResult) and saved.changed
    fresh = _issue_basis(writer, session_factory, ids["fh-1"])
    restored = writer.apply_vacancy_action(ids["fh-1"], "unreviewed", fresh)
    assert isinstance(restored, ReviewActionResult) and restored.changed
    receipt = restored.undo_receipt
    assert receipt and decisions(session_factory) == []

    t2_entered = threading.Event()
    t1_done = threading.Event()
    orig_acquire = writer._acquire
    t2: list[threading.Thread] = []

    def patched_acquire():  # the duplicate waits until the first undo finished
        if threading.current_thread() in t2:
            t2_entered.set()
            t1_done.wait(timeout=10)
        return orig_acquire()

    writer._acquire = patched_acquire  # type: ignore[method-assign]
    outcomes: dict[str, object] = {}

    def run(tag: str) -> None:
        try:
            outcomes[tag] = writer.undo(receipt)
        except ReviewError as exc:
            outcomes[tag] = exc
        finally:
            if tag == "t1":
                t1_done.set()

    second = threading.Thread(target=run, args=("t2",))
    t2.append(second)
    second.start()
    assert t2_entered.wait(timeout=10)
    first = threading.Thread(target=run, args=("t1",))
    first.start()
    first.join(timeout=10)
    second.join(timeout=10)
    assert not first.is_alive() and not second.is_alive()

    r1, r2 = outcomes["t1"], outcomes["t2"]
    assert isinstance(r1, ReviewActionResult) and r1.changed is True
    assert isinstance(r2, ReviewActionResult) and r2.changed is False
    # The restore was reverted exactly once: one recreated decision row.
    rows = decisions(session_factory)
    assert len(rows) == 1 and rows[0].state == "saved" and rows[0].vacancy_id == ids["fh-1"]
    # The receipt is consumed: a further undo is a no-op, not a second write.
    again = writer.undo(receipt)
    assert isinstance(again, ReviewActionResult) and again.changed is False
    assert len(decisions(session_factory)) == 1


# ---------------------------------------------------------------------------
# Concern 2: identical-request retries validate the recorded post-action
# context (identity / association) and receipt expiry + consumption
# ---------------------------------------------------------------------------


def _seed_mergeable_pair_then_split_apart(session_factory) -> int:
    """ashby UUID1 + freehire fh-m claiming the same upstream posting; kept
    apart by a durable rejection so the ashby handle can be saved before the
    later merge. Returns the ashby handle."""
    apply(
        session_factory,
        "ashby-teton",
        [obs(UUID1, "Role C", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}")],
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
                upstream_external_id=f"teton:{UUID1}",
                listing_url="https://acme-careers.example.com/jobs/400",
            )
        ],
    )
    with session_factory() as session:
        reject_pair(session, OccKey("ashby-teton", UUID1), OccKey("freehire", "fh-m"), MC, LATER)
        session.commit()
    return _occ(session_factory, "ashby-teton", UUID1).vacancy_id


def test_vacancy_retry_after_interleaved_merge_is_stale_not_cached(
    client: TestClient, session_factory: sessionmaker
) -> None:
    """A lost-response retry of the latest identical committed save must not
    return cached success once an interleaved merge changed the canonical
    membership, even though the displayed desired state (saved) still matches.
    The recorded post-action identity is revalidated under the lock: the retry
    is a typed 409 `stale_basis`, and the replaced-context receipt is stale for
    Undo as well."""
    a_id = _seed_mergeable_pair_then_split_apart(session_factory)
    basis = get_basis(client, a_id)
    first = put_vacancy(client, a_id, "saved", basis)
    assert first.status_code == 200 and first.json()["changed"] is True
    receipt = first.json()["undo_receipt"]
    # Interleaved identity change: remove the rejection, replan (real merge).
    with session_factory() as session:
        session.execute(delete(MatchRejection))
        reconcile(session, MC, LATER)
        session.commit()
    with session_factory() as session:
        occs = session.execute(select(SourceOccurrence)).scalars().all()
        assert len({o.vacancy_id for o in occs}) == 1  # merged
    # Identical retry of the committed save with the pre-merge basis.
    retry = put_vacancy(client, a_id, "saved", basis)
    assert retry.status_code == 409
    assert retry.json()["detail"]["error"] == "stale_basis"
    # No cached receipt was handed out; the decision is untouched.
    rows = decisions(session_factory)
    assert len(rows) == 1 and rows[0].state == "saved"
    # The receipt's recorded identity no longer matches either (Undo is stale).
    u = undo(client, receipt)
    assert u.status_code == 409 and u.json()["detail"]["error"] == "stale_receipt"
    assert len(decisions(session_factory)) == 1
    # Control: a fresh read issues a fresh basis; the no-op repeat succeeds
    # without handing out the stale-context receipt.
    fresh = get_basis(client, a_id)
    again = put_vacancy(client, a_id, "saved", fresh)
    assert again.status_code == 200 and again.json()["changed"] is False
    assert again.json()["undo_receipt"] is None
    assert len(decisions(session_factory)) == 1


def test_vacancy_retry_after_interleaved_split_is_stale_not_cached(
    client: TestClient, session_factory: sessionmaker
) -> None:
    """Same contract after a split: the group membership changed (the split
    kept the anchored occurrence in the original handle), so the identical
    retry of the committed save is a typed 409, not cached success."""
    url = "https://acme-careers.example.com/jobs/200"
    apply(
        session_factory,
        "freehire",
        [obs("fh-s", "Split Role", listing_url=url, location_text="Copenhagen")],
    )
    apply(
        session_factory,
        "jobicy",
        [obs("jc-s", "Split Role", listing_url=url, work_mode="remote")],
    )
    fh_occ = _occ(session_factory, "freehire", "fh-s")
    group = fh_occ.vacancy_id
    # Pin the catalog anchor to the freehire occurrence: the split keeps the
    # active handle with its anchor, so the handle stays resolvable.
    with session_factory() as session:
        session.get(Vacancy, group).anchor_occurrence_id = fh_occ.id
        session.commit()
    basis = get_basis(client, group)
    first = put_vacancy(client, group, "saved", basis)
    assert first.status_code == 200 and first.json()["changed"] is True
    # Interleaved split with the real planner (durable rejection + replan).
    with session_factory() as session:
        reject_pair(session, OccKey("freehire", "fh-s"), OccKey("jobicy", "jc-s"), MC, LATER)
        session.commit()
    with session_factory() as session:
        occs = session.execute(select(SourceOccurrence)).scalars().all()
        assert len({o.vacancy_id for o in occs}) == 2  # split
    retry = put_vacancy(client, group, "saved", basis)
    assert retry.status_code == 409
    assert retry.json()["detail"]["error"] == "stale_basis"
    rows = decisions(session_factory)
    assert len(rows) == 1 and rows[0].state == "saved"
    # Control: fresh basis after the split — no-op repeat succeeds.
    fresh = get_basis(client, group)
    again = put_vacancy(client, group, "saved", fresh)
    assert again.status_code == 200 and again.json()["changed"] is False
    assert len(decisions(session_factory)) == 1


def test_vacancy_retry_after_retention_replan_is_stale_not_cached(
    client: TestClient, session_factory: sessionmaker
) -> None:
    """Same contract after a retention change: an expired member is purged
    (membership settles to the surviving lawful occurrence), so the identical
    retry of the committed save is a typed 409, not cached success."""
    url = "https://acme-careers.example.com/jobs/300"
    apply(
        session_factory,
        "freehire",
        [obs("fh-p", "Purge Role", listing_url=url, location_text="Copenhagen")],
    )
    apply(
        session_factory,
        "himalayas",
        [
            obs(
                "https://himalayas.app/jobs/purge-1",
                "Purge Role (him)",
                listing_url=url,
                expires_at=future(),
                expires_at_precision="day",
            )
        ],
    )
    fh_occ = _occ(session_factory, "freehire", "fh-p")
    group = fh_occ.vacancy_id
    with session_factory() as session:
        occs = session.execute(select(SourceOccurrence)).scalars().all()
        assert len({o.vacancy_id for o in occs}) == 1  # one merged group
        session.get(Vacancy, group).anchor_occurrence_id = fh_occ.id
        session.commit()
    basis = get_basis(client, group)
    first = put_vacancy(client, group, "saved", basis)
    assert first.status_code == 200 and first.json()["changed"] is True
    # Retention change: the himalayas member expires and is purged.
    with session_factory() as session:
        him = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.source_key == "himalayas")
        ).scalar_one()
        him.expires_at = NOW - timedelta(hours=1)
        him.expires_at_precision = "second"
        session.commit()
    with session_factory() as session:
        enforce_retention_policy(session, "himalayas", RetentionPolicy(remove_expired=True), LATER)
        session.commit()
    with session_factory() as session:
        remaining = session.execute(select(SourceOccurrence)).scalars().all()
        assert [o.external_id for o in remaining] == ["fh-p"]
    retry = put_vacancy(client, group, "saved", basis)
    assert retry.status_code == 409
    assert retry.json()["detail"]["error"] == "stale_basis"
    rows = decisions(session_factory)
    assert len(rows) == 1 and rows[0].state == "saved" and rows[0].occurrence_id == fh_occ.id


def test_vacancy_retry_after_receipt_expiry_is_stale_and_receipt_not_returned(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    """Receipt expiry is respected on the retry path: past the ten-minute life
    the latest-identical retry no longer returns cached success with the dead
    receipt (typed 409), and a fresh-basis no-op repeat carries no receipt."""

    class MutableClock:
        def __init__(self, t: datetime) -> None:
            self.t = t

        def __call__(self) -> datetime:
            return self.t

    clock = MutableClock(NOW)
    client = make_client(engine, session_factory, now=clock)
    ids = seeded
    basis = get_basis(client, ids["fh-1"])
    first = put_vacancy(client, ids["fh-1"], "saved", basis).json()
    assert first["changed"] is True and first["undo_receipt"]
    # Legitimate lost-response control: within the receipt life the identical
    # retry returns the prior success and receipt.
    retry_ok = put_vacancy(client, ids["fh-1"], "saved", basis)
    assert retry_ok.status_code == 200
    assert retry_ok.json()["changed"] is False
    assert retry_ok.json()["undo_receipt"] == first["undo_receipt"]
    # Past the ten-minute maximum life the receipt is dead.
    clock.t = NOW + timedelta(minutes=11)
    retry = put_vacancy(client, ids["fh-1"], "saved", basis)
    assert retry.status_code == 409
    assert retry.json()["detail"]["error"] == "stale_basis"
    u = undo(client, first["undo_receipt"])
    assert u.status_code == 409 and u.json()["detail"]["error"] == "receipt_expired"
    # Control: a fresh read at the later clock; the no-op repeat succeeds but
    # hands out no (expired) receipt.
    fresh = get_basis(client, ids["fh-1"])
    again = put_vacancy(client, ids["fh-1"], "saved", fresh)
    assert again.status_code == 200 and again.json()["changed"] is False
    assert again.json()["undo_receipt"] is None
    rows = decisions(session_factory)
    assert len(rows) == 1 and rows[0].state == "saved"


def test_vacancy_replay_after_undo_is_a_fresh_change_never_a_consumed_receipt(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    """Receipt consumption is respected on retries: after a successful Undo
    consumed the receipt, the identical replay is NOT answered with cached
    success + the consumed receipt — the durable state is back to unreviewed,
    so the replay is a fresh committed change with a NEW receipt, and the old
    receipt stays a no-op."""
    ids = seeded
    basis = get_basis(client, ids["fh-1"])
    first = put_vacancy(client, ids["fh-1"], "saved", basis).json()
    assert first["changed"] is True
    receipt = first["undo_receipt"]
    # Lost-response control: identical retry returns the prior success.
    retry = put_vacancy(client, ids["fh-1"], "saved", basis)
    assert retry.status_code == 200 and retry.json()["changed"] is False
    assert retry.json()["undo_receipt"] == receipt
    # Undo consumes the receipt and reverts the save.
    u = undo(client, receipt)
    assert u.status_code == 200 and u.json()["changed"] is True
    assert decisions(session_factory) == []
    assert undo(client, receipt).json()["changed"] is False  # consumed: no-op
    # Replay of the identical request: a fresh committed change with a fresh
    # receipt — never the consumed one.
    replay = put_vacancy(client, ids["fh-1"], "saved", basis)
    assert replay.status_code == 200 and replay.json()["changed"] is True
    assert replay.json()["undo_receipt"] and replay.json()["undo_receipt"] != receipt
    rows = decisions(session_factory)
    assert len(rows) == 1 and rows[0].state == "saved"
    # The consumed receipt is never re-issued; the fresh committed change
    # replaced it, so it is now unknown.
    u = undo(client, receipt)
    assert u.status_code == 409 and u.json()["detail"]["error"] == "unknown_receipt"
    assert len(decisions(session_factory)) == 1


def test_decision_retry_after_association_change_is_rejected(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    """A committed reference clear whose response was lost is recognized on an
    identical retry — but only while the recorded association context still
    matches. After an interleaved association change (the captured occurrence
    moved to another group, coarse handle status unchanged) the retry is
    rejected, and the receipt is stale for Undo."""
    ids = seeded
    put_vacancy(client, ids["fh-1"], "saved", get_basis(client, ids["fh-1"]))
    group_b = _group_of(session_factory, "jc-1")
    _move_occ_to_content_free_group(session_factory, "fh-1", group_b)
    item = _reference_item(client)
    assert item["reference"]["resolution"] == "Details unavailable"
    first = _put_decision(client, item["decision_id"], item["basis"])
    assert first.status_code == 200 and first.json()["changed"] is True
    receipt = first.json()["undo_receipt"]
    assert decisions(session_factory) == []
    # Legitimate lost-response control: identical retry with no interleaved
    # change returns the prior success and receipt.
    retry_ok = _put_decision(client, item["decision_id"], item["basis"])
    assert retry_ok.status_code == 200
    assert retry_ok.json()["changed"] is False
    assert retry_ok.json()["undo_receipt"] == receipt
    # Interleaved association change: move the captured occurrence into a
    # second content-free group (coarse handle status stays "vacancy:active").
    apply(
        session_factory,
        "freehire",
        [obs("fh-3", "Third", listing_url="https://acme-careers.example.com/jobs/500")],
    )
    group_d = _group_of(session_factory, "fh-3")
    _move_occ_to_content_free_group(session_factory, "fh-1", group_d)
    retry = _put_decision(client, item["decision_id"], item["basis"])
    assert retry.status_code == 404
    assert retry.json()["detail"]["error"] == "unknown_target"
    assert decisions(session_factory) == []
    # The receipt no longer applies either (Undo revalidates association).
    u = undo(client, receipt)
    assert u.status_code == 409 and u.json()["detail"]["error"] == "stale_receipt"


def test_decision_retry_after_receipt_expiry_is_rejected(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    """Receipt expiry is respected on the decision retry path as well: past
    ten minutes the identical retry of a committed reference clear is
    rejected instead of returning the dead receipt."""

    class MutableClock:
        def __init__(self, t: datetime) -> None:
            self.t = t

        def __call__(self) -> datetime:
            return self.t

    clock = MutableClock(NOW)
    client = make_client(engine, session_factory, now=clock)
    ids = seeded
    put_vacancy(client, ids["fh-1"], "saved", get_basis(client, ids["fh-1"]))
    group_b = _group_of(session_factory, "jc-1")
    _move_occ_to_content_free_group(session_factory, "fh-1", group_b)
    item = _reference_item(client)
    first = _put_decision(client, item["decision_id"], item["basis"])
    assert first.status_code == 200 and first.json()["changed"] is True
    receipt = first.json()["undo_receipt"]
    clock.t = NOW + timedelta(minutes=11)
    retry = _put_decision(client, item["decision_id"], item["basis"])
    assert retry.status_code == 404
    assert retry.json()["detail"]["error"] == "unknown_target"
    assert decisions(session_factory) == []
    u = undo(client, receipt)
    assert u.status_code == 409 and u.json()["detail"]["error"] == "receipt_expired"


# ---------------------------------------------------------------------------
# Concern 3: reference action bases bind the complete association context
# ---------------------------------------------------------------------------


def test_reference_action_stale_after_association_move_with_same_coarse_status(
    client: TestClient, session_factory: sessionmaker, seeded
) -> None:
    """Changed canonical membership can leave the coarse basis fields
    (decision ID, handle, status `reference_only`, reason, state) unchanged —
    here a move between two content-free groups. The reference action basis
    must bind the complete captured occurrence association, so the stale
    basis is a typed 409 `stale_basis` and the reference is not cleared."""
    ids = seeded
    put_vacancy(client, ids["fh-1"], "saved", get_basis(client, ids["fh-1"]))
    group_c = _group_of(session_factory, "jc-1")
    _move_occ_to_content_free_group(session_factory, "fh-1", group_c)
    item = _reference_item(client)
    assert item["reference"]["resolution"] == "Details unavailable"
    decision_id = item["decision_id"]
    basis = item["basis"]
    # Interleaved association change preserving the coarse resolution status:
    # move the captured occurrence into a second content-free group.
    apply(
        session_factory,
        "freehire",
        [obs("fh-3", "Third", listing_url="https://acme-careers.example.com/jobs/500")],
    )
    group_d = _group_of(session_factory, "fh-3")
    _move_occ_to_content_free_group(session_factory, "fh-1", group_d)
    # The coarse projection is unchanged...
    moved = _reference_item(client)
    assert moved["decision_id"] == decision_id
    assert moved["reference"]["resolution"] == "Details unavailable"
    assert moved["state"] == "saved"
    # ...but the stale basis must not clear the reference.
    resp = _put_decision(client, decision_id, basis)
    assert resp.status_code == 409
    assert resp.json()["detail"]["error"] == "stale_basis"
    rows = decisions(session_factory)
    assert len(rows) == 1 and rows[0].id == decision_id
    # Control: a fresh read issues a basis bound to the new association and
    # clears the reference successfully.
    fresh = _put_decision(client, decision_id, moved["basis"])
    assert fresh.status_code == 200 and fresh.json()["changed"] is True
    assert decisions(session_factory) == []
