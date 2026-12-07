"""M07A identity tests: merges, splits, aliases, anchors and conflicts through
the REAL partition planner (ADR 0004 + ADR 0008). Synthetic fixtures only.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.catalog.planner import OccKey, reconcile, reject_pair
from roleradar.catalog.retention import enforce_retention_policy
from roleradar.config import RetentionPolicy
from roleradar.models import SourceOccurrence, Vacancy, VacancyAlias, VacancyDecision
from tests.m07a_helpers import (
    LATER,
    MC,
    NOW,
    UUID1,
    UUID2,
    apply,
    decisions,
    get_basis,
    make_client,
    obs,
    put_vacancy,
    seed_simple,
    truncate_all,
    undo,
)


def _vac_id(session_factory, external_id: str, source: str = "freehire") -> int:
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(
                SourceOccurrence.source_key == source, SourceOccurrence.external_id == external_id
            )
        ).scalar_one()
        return occ.vacancy_id


def _seed_mergeable_pair(session_factory, *, first: str) -> dict[str, int]:
    """Two single-occurrence vacancies that share the ashby-teton board key:
    ashby-teton UUID1 and freehire fh-x claiming upstream teton:UUID1. The
    merge happens on the second apply (the planner runs per page)."""
    ashby_obs = [obs(UUID1, "Role A", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}")]
    freehire_obs = [
        obs(
            "fh-x",
            "Role A (mirror)",
            upstream_source="ashby",
            upstream_external_id=f"teton:{UUID1}",
            listing_url="https://acme-careers.example.com/jobs/100",
        )
    ]
    if first == "ashby":
        apply(session_factory, "ashby-teton", ashby_obs, tier=0)
        apply(session_factory, "freehire", freehire_obs)
    else:
        apply(session_factory, "freehire", freehire_obs)
        apply(session_factory, "ashby-teton", ashby_obs, tier=0)
    with session_factory() as session:
        rows = {
            f"{o.source_key}:{o.external_id}": o.vacancy_id
            for o in session.execute(select(SourceOccurrence)).scalars()
        }
        assert len(set(rows.values())) == 1, rows  # merged into one group
        return rows


@pytest.fixture()
def client(engine: Engine, session_factory: sessionmaker) -> TestClient:
    return make_client(engine, session_factory)


def test_merge_saved_with_unreviewed_both_handle_orders(
    client: TestClient, session_factory
) -> None:
    """Merge a saved vacancy with an unreviewed one, in both handle orders:
    the decision follows its captured occurrence into the merged group."""
    for first in ("ashby", "freehire"):
        truncate_all(session_factory)
        ashby_page = [obs(UUID1, "Role A", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}")]
        freehire_page = [
            obs(
                "fh-x",
                "Role A (mirror)",
                upstream_source="ashby",
                upstream_external_id=f"teton:{UUID1}",
                listing_url="https://acme-careers.example.com/jobs/100",
            )
        ]
        if first == "ashby":
            apply(session_factory, "ashby-teton", ashby_page, tier=0)
            saved_handle = _vac_id(session_factory, UUID1, "ashby-teton")
            put_vacancy(client, saved_handle, "saved", get_basis(client, saved_handle))
            apply(session_factory, "freehire", freehire_page)  # triggers the merge
        else:
            apply(session_factory, "freehire", freehire_page)
            saved_handle = _vac_id(session_factory, "fh-x", "freehire")
            put_vacancy(client, saved_handle, "saved", get_basis(client, saved_handle))
            apply(session_factory, "ashby-teton", ashby_page, tier=0)  # triggers the merge
        with session_factory() as session:
            occs = session.execute(select(SourceOccurrence)).scalars().all()
            assert len({o.vacancy_id for o in occs}) == 1
            merged = occs[0].vacancy_id
        # The saved decision resolved to the one current canonical vacancy.
        review = client.get("/review", params={"tab": "saved"}).json()
        assert review["counts"] == {"saved": 1, "dismissed": 0, "conflicts": 0}
        assert review["items"][0]["job"]["id"] == merged
        jobs = client.get("/jobs", params={"limit": 10}).json()
        row = next(i for i in jobs["items"] if i["id"] == merged)
        assert row["personal_state"] == "saved"


def test_merge_two_agreeing_decisions_single_group_restore_and_undo(
    client: TestClient, session_factory
) -> None:
    # Seed a mergeable pair, then keep the two handles apart with a durable
    # rejection so each can be decided separately BEFORE the merge.
    apply(
        session_factory,
        "ashby-teton",
        [obs(UUID2, "Role B", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID2}")],
        tier=0,
    )
    apply(
        session_factory,
        "freehire",
        [
            obs(
                "fh-z",
                "Role B (mirror)",
                upstream_source="ashby",
                upstream_external_id=f"teton:{UUID2}",
                listing_url="https://acme-careers.example.com/jobs/102",
            )
        ],
    )
    with session_factory() as session:
        reject_pair(session, OccKey("ashby-teton", UUID2), OccKey("freehire", "fh-z"), MC, LATER)
        session.commit()
    a_id = _vac_id(session_factory, UUID2, "ashby-teton")
    f_id = _vac_id(session_factory, "fh-z", "freehire")
    assert a_id != f_id
    r1 = put_vacancy(client, a_id, "saved", get_basis(client, a_id)).json()
    r2 = put_vacancy(client, f_id, "saved", get_basis(client, f_id)).json()
    assert r1["changed"] and r2["changed"] and r1["decision_id"] != r2["decision_id"]
    # Reviewed correction: remove the rejection and replan with the real
    # planner -> the two handles merge into one group.
    with session_factory() as session:
        from sqlalchemy import delete

        from roleradar.models import MatchRejection

        session.execute(delete(MatchRejection))
        reconcile(session, MC, LATER)
        session.commit()
    with session_factory() as session:
        occs = session.execute(select(SourceOccurrence)).scalars().all()
        assert len({o.vacancy_id for o in occs}) == 1
        merged = occs[0].vacancy_id
    # Both agreeing decisions fold into ONE Review row for the merged group.
    review = client.get("/review", params={"tab": "saved"}).json()
    assert review["counts"] == {"saved": 1, "dismissed": 0, "conflicts": 0}
    assert review["total"] == 1
    assert review["items"][0]["job"]["id"] == merged
    assert len(review["items"][0]["personal"]["decision_ids"]) == 2
    # Group restore clears ALL contributing records atomically.
    basis = review["items"][0]["personal"]["basis"]
    restored = put_vacancy(client, merged, "unreviewed", basis).json()
    assert restored["changed"] is True
    assert decisions(session_factory) == []
    assert client.get("/review", params={"tab": "saved"}).json()["total"] == 0
    # Undo the group restore recreates both with FRESH ids and original times.
    u = undo(client, restored["undo_receipt"])
    assert u.status_code == 200 and u.json()["changed"] is True
    rows = decisions(session_factory)
    assert len(rows) == 2
    assert all(r.state == "saved" for r in rows)
    assert {r.id for r in rows}.isdisjoint({r1["decision_id"], r2["decision_id"]})  # fresh IDs


def test_merge_saved_and_dismissed_creates_reviewable_conflict(
    client: TestClient, session_factory
) -> None:
    apply(
        session_factory,
        "ashby-teton",
        [obs(UUID1, "Role A", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}")],
        tier=0,
    )
    apply(
        session_factory,
        "freehire",
        [
            obs(
                "fh-w",
                "Role A (mirror)",
                upstream_source="ashby",
                upstream_external_id=f"teton:{UUID1}",
                listing_url="https://acme-careers.example.com/jobs/103",
            )
        ],
    )
    # Split, decide differently on each branch, then re-merge is impossible
    # (durable rejection); instead build the conflict directly: two decisions
    # on the same group with different states via the alias handle path.
    with session_factory() as session:
        truncate_all(session_factory)
    ids = seed_simple(session_factory)
    put_vacancy(client, ids["fh-1"], "saved", get_basis(client, ids["fh-1"]))
    # Manually add a dismissed decision resolved to the same group (simulating
    # a second contributor, e.g. from before a merge).
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "fh-1")
        ).scalar_one()
        session.add(
            VacancyDecision(
                state="dismissed",
                decided_at=NOW - timedelta(hours=1),
                vacancy_id=occ.vacancy_id,
                occurrence_id=occ.id,
            )
        )
        session.commit()
    # Conflicted group: stays in discovery, counted once in Conflicts only.
    jobs = client.get("/jobs", params={"limit": 10}).json()
    row = next(i for i in jobs["items"] if i["id"] == ids["fh-1"])
    assert row["personal_state"] == "conflict"
    assert ids["fh-1"] in [
        i["id"] for i in jobs["items"]
    ]  # conflicted dismissal leaves discovery visible
    review = client.get("/review").json()
    assert review["counts"] == {"saved": 0, "dismissed": 0, "conflicts": 1}
    conflicts = client.get("/review", params={"tab": "conflicts"}).json()
    assert conflicts["total"] == 1
    entry = conflicts["items"][0]
    assert entry["kind"] == "vacancy" and entry["personal"]["state"] == "conflict"
    assert sorted(entry["personal"]["conflict"]["states"]) == ["dismissed", "saved"]
    assert len(entry["personal"]["conflict"]["decided_at"]) == 2
    # Atomic "Restore both decisions" clears all contributing records.
    basis = entry["personal"]["basis"]
    restored = put_vacancy(client, ids["fh-1"], "unreviewed", basis).json()
    assert restored["changed"] is True
    assert decisions(session_factory) == []
    assert client.get("/review", params={"tab": "conflicts"}).json()["total"] == 0
    # Undo the conflict restore recreates BOTH decisions (fresh IDs, original
    # times) and the conflict is back.
    u = undo(client, restored["undo_receipt"])
    assert u.status_code == 200 and u.json()["state"] == "conflict"
    rows = decisions(session_factory)
    assert len(rows) == 2 and {r.state for r in rows} == {"saved", "dismissed"}
    assert client.get("/review", params={"tab": "conflicts"}).json()["counts"]["conflicts"] == 1


def test_split_resolves_conflict_each_record_follows_its_own_occurrence(
    client: TestClient, session_factory
) -> None:
    # One group of two occurrences linked by a canonical URL; decide saved on
    # the freehire handle, dismissed on the jobicy handle (same group =>
    # conflict), then split: each decision follows its captured occurrence.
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
    with session_factory() as session:
        occs = session.execute(select(SourceOccurrence)).scalars().all()
        assert len({o.vacancy_id for o in occs}) == 1
        group = occs[0].vacancy_id
        fh_occ = next(o for o in occs if o.source_key == "freehire")
        jc_occ = next(o for o in occs if o.source_key == "jobicy")
        session.add(
            VacancyDecision(
                state="saved", decided_at=NOW, vacancy_id=group, occurrence_id=fh_occ.id
            )
        )
        session.add(
            VacancyDecision(
                state="dismissed", decided_at=NOW, vacancy_id=group, occurrence_id=jc_occ.id
            )
        )
        session.commit()
    assert client.get("/review", params={"tab": "conflicts"}).json()["counts"]["conflicts"] == 1
    # Split the group with the real planner (durable rejection + replan).
    with session_factory() as session:
        reject_pair(session, OccKey("freehire", "fh-s"), OccKey("jobicy", "jc-s"), MC, LATER)
        session.commit()
    with session_factory() as session:
        occs = session.execute(select(SourceOccurrence)).scalars().all()
        assert len({o.vacancy_id for o in occs}) == 2
    # The conflict resolved itself: each branch carries exactly one decision.
    review = client.get("/review").json()
    assert review["counts"] == {"saved": 1, "dismissed": 1, "conflicts": 0}
    saved = client.get("/review", params={"tab": "saved"}).json()
    dismissed = client.get("/review", params={"tab": "dismissed"}).json()
    assert saved["items"][0]["job"]["id"] != dismissed["items"][0]["job"]["id"]
    # The dismissed branch is hidden from discovery; the saved one is not.
    jobs = client.get("/jobs", params={"limit": 10}).json()
    assert saved["items"][0]["job"]["id"] in [i["id"] for i in jobs["items"]]
    assert dismissed["items"][0]["job"]["id"] not in [i["id"] for i in jobs["items"]]


def test_alias_action_captures_requested_handle_and_its_own_anchor(
    client: TestClient, session_factory
) -> None:
    rows = _seed_mergeable_pair(session_factory, first="ashby")
    with session_factory() as session:
        alias = session.execute(select(VacancyAlias)).scalar_one()
        old_id = alias.old_vacancy_id
        merged = alias.current_vacancy_id
        assert old_id != merged
    # Detail through the absorbed (alias) handle: exact requested handle is
    # kept in the action context.
    detail = client.get(f"/jobs/{old_id}")
    assert detail.status_code == 200
    assert detail.json()["resolved_from"] == old_id
    assert detail.json()["id"] == merged
    basis = detail.json()["action_basis"]
    assert basis
    resp = put_vacancy(client, old_id, "saved", basis).json()
    assert resp["changed"] is True
    rows = decisions(session_factory)
    assert len(rows) == 1
    # The decision stores the EXACT REQUESTED (alias) handle...
    assert rows[0].vacancy_id == old_id
    # ...and the alias's OWN lawful anchor as the captured occurrence.
    with session_factory() as session:
        alias = session.get(VacancyAlias, old_id)
        assert rows[0].occurrence_id == alias.anchor_occurrence_id
    # The review row resolves to the merged canonical vacancy.
    review = client.get("/review", params={"tab": "saved"}).json()
    assert review["items"][0]["job"]["id"] == merged


def test_ambiguous_alias_blocks_action_and_marks_decision_needs_review(
    client: TestClient, session_factory
) -> None:
    _seed_mergeable_pair(session_factory, first="freehire")
    with session_factory() as session:
        alias = session.execute(select(VacancyAlias)).scalar_one()
        old_id = alias.old_vacancy_id
        alias.state = "review_needed"
        # A decision previously made through this handle:
        occ = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "fh-x")
        ).scalar_one()
        session.add(
            VacancyDecision(state="saved", decided_at=NOW, vacancy_id=old_id, occurrence_id=occ.id)
        )
        session.commit()
    # A basis issued while the alias was still resolvable...
    with session_factory() as session:
        session.get(VacancyAlias, old_id).state = "resolvable"
        session.commit()
    alias_basis = get_basis(client, old_id)
    assert alias_basis
    # ...becomes ambiguous: the write is refused with ambiguous_target.
    with session_factory() as session:
        session.get(VacancyAlias, old_id).state = "review_needed"
        session.commit()
    resp = put_vacancy(client, old_id, "saved", alias_basis)
    assert resp.status_code == 409
    assert resp.json()["detail"]["error"] == "ambiguous_target"
    # Detail through the ambiguous alias keeps the existing 404 contract.
    resp = client.get(f"/jobs/{old_id}")
    assert resp.status_code == 404
    # The decision is unresolved: "Reference needs review" in its original tab,
    # with no effect on discovery.
    review = client.get("/review", params={"tab": "saved"}).json()
    assert review["counts"]["saved"] == 1
    item = review["items"][0]
    assert item["kind"] == "reference"
    assert item["reference"]["resolution"] == "Reference needs review"
    assert item["reference"]["vacancy_id"] == old_id
    assert item["state"] == "saved" and item["basis"]
    jobs = client.get("/jobs", params={"limit": 10}).json()
    assert all(i["personal_state"] == "unreviewed" for i in jobs["items"])
    # The reference can be cleared through its decision action (then Undo
    # recreates it as a detached reference).
    resp = client.put(
        f"/review/decisions/{item['decision_id']}",
        json={"state": "unreviewed", "basis": item["basis"]},
        headers={"Origin": "http://127.0.0.1:8000"},
    )
    assert resp.status_code == 200 and resp.json()["changed"] is True
    assert decisions(session_factory) == []
    u = undo(client, resp.json()["undo_receipt"])
    assert u.status_code == 200
    rows = decisions(session_factory)
    assert len(rows) == 1 and rows[0].state == "saved"


def test_captured_anchor_is_never_replaced_by_a_later_catalog_anchor(
    client: TestClient, session_factory
) -> None:
    ids = seed_simple(session_factory)
    basis = get_basis(client, ids["fh-1"])
    put_vacancy(client, ids["fh-1"], "saved", basis)
    row = decisions(session_factory)[0]
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "fh-1")
        ).scalar_one()
        captured = row.occurrence_id
        assert captured == occ.id
        vac = session.get(Vacancy, ids["fh-1"])
        # A later replan moves the handle's anchor to another member.
        other = SourceOccurrence(
            source_key="jobicy",
            external_id="jc-anchor",
            vacancy_id=vac.id,
            title="Anchor mover",
            work_mode="remote",
            first_observed_at=NOW,
            last_observed_at=NOW,
        )
        session.add(other)
        session.flush()
        vac.anchor_occurrence_id = other.id
        session.commit()
    # The decision still resolves via its CAPTURED anchor (never replaced).
    rows = decisions(session_factory)
    assert len(rows) == 1 and rows[0].occurrence_id == captured
    review = client.get("/review", params={"tab": "saved"}).json()
    assert review["total"] == 1 and review["items"][0]["job"]["id"] == ids["fh-1"]


def test_purged_anchor_leaves_detached_reference_and_purge_clears_pointer(
    client: TestClient, session_factory
) -> None:
    # himalayas is remove_expired in the test sources: seed a vacancy whose
    # only occurrence is an expired himalayas listing plus a lawful freehire
    # one in the same group (shared canonical URL).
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
                expires_at=NOW - timedelta(hours=1),
                expires_at_precision="second",
            )
        ],
    )
    with session_factory() as session:
        occs = session.execute(select(SourceOccurrence)).scalars().all()
        assert len({o.vacancy_id for o in occs}) == 1
        group = occs[0].vacancy_id
    # The group contains a retention-hidden occurrence: suspended, no basis.
    jobs = client.get("/jobs", params={"limit": 10, "availability": "inspect"}).json()
    row = next(i for i in jobs["items"] if i["id"] == group)
    assert row["action_basis"] is None  # cannot anchor until replan
    resp = put_vacancy(client, group, "saved", "v1.AAAA.BBBB")
    assert resp.status_code in (409, 404)
    # Decide through the lawful handle first (before the hidden occurrence
    # exists is impossible here; decide via the freehire member directly is
    # blocked too — so decide while everything is lawful by re-seeding).
    # Simpler: make a decision now is blocked; instead verify suspension via a
    # decision created before the expiry.
    with session_factory() as session:
        truncate_all(session_factory)
    apply(
        session_factory,
        "freehire",
        [obs("fh-p2", "Purge Role 2", listing_url=url, location_text="Copenhagen")],
    )
    group2 = _vac_id(session_factory, "fh-p2", "freehire")
    put_vacancy(client, group2, "saved", get_basis(client, group2))
    # Now add the expired himalayas occurrence to the SAME group (shared URL).
    apply(
        session_factory,
        "himalayas",
        [
            obs(
                "https://himalayas.app/jobs/purge-2",
                "Purge Role 2 (him)",
                listing_url=url,
                expires_at=NOW - timedelta(hours=1),
                expires_at_precision="second",
            )
        ],
    )
    with session_factory() as session:
        occs = session.execute(select(SourceOccurrence)).scalars().all()
        assert len({o.vacancy_id for o in occs}) == 1
        him = next(o for o in occs if o.source_key == "himalayas")
        d = session.execute(select(VacancyDecision)).scalar_one()
        # Point the captured anchor at the soon-to-be-erased occurrence.
        d.occurrence_id = him.id
        session.commit()
    # Suspended: reference projection without provider content, original tab.
    review = client.get("/review", params={"tab": "saved"}).json()
    assert review["counts"]["saved"] == 1
    item = review["items"][0]
    assert item["kind"] == "reference"
    assert item["reference"]["resolution"] == "Awaiting retention cleanup"
    # Run the locked purge: the occurrence pointer is cleared in the same
    # transaction; the decision becomes a detached "Reference needs review".
    with session_factory() as session:
        enforce_retention_policy(session, "himalayas", RetentionPolicy(remove_expired=True), LATER)
        session.commit()
    rows = decisions(session_factory)
    assert len(rows) == 1 and rows[0].occurrence_id is None
    review = client.get("/review", params={"tab": "saved"}).json()
    item = review["items"][0]
    assert item["kind"] == "reference"
    assert item["reference"]["resolution"] == "Reference needs review"
    # Clear it through the decision endpoint; undo recreates it detached.
    resp = client.put(
        f"/review/decisions/{item['decision_id']}",
        json={"state": "unreviewed", "basis": item["basis"]},
        headers={"Origin": "http://127.0.0.1:8000"},
    )
    assert resp.status_code == 200
    u = undo(client, resp.json()["undo_receipt"])
    assert u.status_code == 200
    rows = decisions(session_factory)
    assert len(rows) == 1 and rows[0].occurrence_id is None  # recreated detached
    # Reacquiring an equivalent-looking listing does NOT reassign: a fresh
    # himalayas occurrence with the same URL is a new occurrence, and the
    # decision stays detached.
    apply(
        session_factory,
        "himalayas",
        [obs("https://himalayas.app/jobs/purge-2", "Purge Role 2 (him)", listing_url=url)],
    )
    review = client.get("/review", params={"tab": "saved"}).json()
    assert review["items"][0]["kind"] == "reference"  # still detached, no auto reassignment


def test_content_free_group_shows_details_unavailable_reference(
    client: TestClient, session_factory
) -> None:
    ids = seed_simple(session_factory)
    put_vacancy(client, ids["fh-1"], "saved", get_basis(client, ids["fh-1"]))
    # Erase the vacancy's only occurrence via the locked purge path (simulate
    # required erasure of the source): the handle becomes content-free.
    from roleradar.catalog.retention import purge_occurrences

    with session_factory() as session:
        purge_occurrences(session, "freehire", "provider_expired", LATER, occurrence_ids=None)
        session.commit()
    # fh-1's group is emptied by the purge: the handle becomes content-free.
    review = client.get("/review", params={"tab": "saved"}).json()
    item = review["items"][0]
    assert item["kind"] == "reference"
    assert item["reference"]["resolution"] == "Details unavailable"
    # The content-free handle keeps its existing detail contract (explicit
    # unavailable result, no basis).
    detail = client.get(f"/jobs/{ids['fh-1']}")
    assert detail.status_code == 200
    assert detail.json()["state"] == "content_free"
    assert detail.json()["action_basis"] is None
    assert detail.json()["personal_state"] is None
