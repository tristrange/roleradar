"""Adversarial tests for the deterministic partition planner (ADR 0002/0003/0004).

Covers: strong-evidence merges (upstream board ID, canonical listing URL,
typed ATS posting URL), durable rejection + reversal, replay after merging,
conflicting metadata, distinct same-title requisitions, expiry-is-not-closure,
field resolution by authority+recency with provenance, source-filtered
pagination over unique vacancy ids, and the ADR 0003 guards (generic careers
URL, shared apply landing, provider-host URLs, empty pattern list).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.api.app import create_app
from roleradar.catalog.planner import (
    OccKey,
    plan_catalog,
    reconcile,
    reject_pair,
    reverse_edge,
)
from roleradar.catalog.service import apply_page
from roleradar.domain import ObservationPage, SourceObservation, WorkMode
from roleradar.models import MatchEdge, MatchRejection, SourceOccurrence, Vacancy
from tests.conftest import (
    GREENHOUSE_ACME_BOARD,
    LEVER_ACME_BOARD,
    make_source_config,
    registry_boards,
    registry_mc,
)

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 3, 13, 0, 0, tzinfo=UTC)
HOSTS = frozenset({"freehire.me", "jobicy.com", "himalayas.app", "jobs.ashbyhq.com"})
MC = registry_mc(hosts=HOSTS, boards=registry_boards(GREENHOUSE_ACME_BOARD, LEVER_ACME_BOARD))


def obs(external_id: str, title: str, **kwargs) -> SourceObservation:
    # Default eligible link per occurrence (M03C: linkless vacancies leave the
    # normal discovery feed); unique per external_id so no accidental matches.
    link = f"https://ats.example.com/jobs/{external_id}"
    kwargs.setdefault("listing_url", link)
    kwargs.setdefault("apply_url", link)
    return SourceObservation(external_id=external_id, title=title, **kwargs)


def counts(session_factory: sessionmaker) -> tuple[int, int, int]:
    with session_factory() as session:
        v = session.execute(select(func.count(Vacancy.id))).scalar_one()
        o = session.execute(select(func.count(SourceOccurrence.id))).scalar_one()
        m = session.execute(select(func.count(MatchEdge.id))).scalar_one()
        return v, o, m


def groups(session_factory: sessionmaker) -> list[frozenset[str]]:
    """Current partition as a sorted list of member-key sets."""
    with session_factory() as session:
        rows = session.execute(select(SourceOccurrence)).scalars().all()
        by_vac: dict[int, set[str]] = {}
        for o in rows:
            by_vac.setdefault(o.vacancy_id, set()).add(f"{o.source_key}:{o.external_id}")
        return sorted(frozenset(v) for v in by_vac.values())


def apply(session_factory, source_key, observations, when=NOW, tier=1, mc=MC):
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


def ashby_row(**kwargs) -> SourceObservation:
    defaults = dict(
        employer_label="Teton AI",
        location_text="Copenhagen",
        work_mode=WorkMode.ONSITE,
        listing_url="https://jobs.ashbyhq.com/teton/11111111-1111-4111-8111-111111111111",
        apply_url="https://jobs.ashbyhq.com/teton/11111111-1111-4111-8111-111111111111/apply",
    )
    defaults.update(kwargs)
    return obs("11111111-1111-4111-8111-111111111111", "Machine Learning Engineer", **defaults)


def test_upstream_board_id_match_merges_and_records_evidence(session_factory) -> None:
    # ashby-teton occurrence exists (tier 0 = authoritative employer board).
    apply(session_factory, "ashby-teton", [ashby_row()], tier=0)
    # freehire row points at the same authoritative Ashby board posting.
    apply(
        session_factory,
        "freehire",
        [
            obs(
                "fh-1",
                "Machine Learning Engineer (via Freehire)",
                employer_label="Teton AI",
                upstream_source="ashby",
                upstream_external_id="teton:11111111-1111-4111-8111-111111111111",
                apply_url="https://freehire.me/api/v1/go/fh-1",
                listing_url=None,
            )
        ],
    )
    v, o, m = counts(session_factory)
    assert (v, o, m) == (1, 2, 1)  # merged into ONE vacancy, both occurrences kept
    with session_factory() as session:
        edge = session.execute(select(MatchEdge)).scalar_one()
        assert edge.rule == "upstream_board_id"
        assert edge.rule_version
        assert edge.evidence["key_scope"] == "ashby-teton"
        vacancy = session.execute(select(Vacancy)).scalar_one()
        # Authority resolution: the employer board (tier 0) wins over the
        # aggregator's conflicting title — not last-write-wins.
        assert vacancy.title == "Machine Learning Engineer"
        assert vacancy.employer_label == "Teton AI"
        assert vacancy.field_provenance is not None
        assert vacancy.field_provenance["title"]["source_key"] == "ashby-teton"
        assert vacancy.first_discovered_at == NOW
        occs = {o2.source_key: o2 for o2 in vacancy.occurrences}
        # Conflicting metadata is preserved per occurrence, not overwritten.
        assert occs["freehire"].title == "Machine Learning Engineer (via Freehire)"
        assert occs["freehire"].apply_url == "https://freehire.me/api/v1/go/fh-1"
        assert (
            occs["ashby-teton"].listing_url
            == "https://jobs.ashbyhq.com/teton/11111111-1111-4111-8111-111111111111"
        )


def test_canonical_listing_url_match(session_factory) -> None:
    # ADR 0003: a posting-level employer URL on a NON-ATS host merges only when
    # it passes an explicit canonical_url_patterns entry (ATS hosts are
    # typed-only through the registry since M04A, ADR 0006).
    url = "https://acme-careers.example.com/jobs/42"
    mc = registry_mc(
        hosts=HOSTS,
        boards=registry_boards(GREENHOUSE_ACME_BOARD, LEVER_ACME_BOARD),
        canonical=(re.compile(r"^https://acme-careers\.example\.com/jobs/\d+$"),),
    )
    apply(
        session_factory,
        "jobicy",
        [obs("j-1", "Backend Engineer", listing_url=url, apply_url=url, work_mode=WorkMode.REMOTE)],
        mc=mc,
    )
    apply(
        session_factory,
        "himalayas",
        [
            obs(
                "h-1",
                "Backend Engineer",
                listing_url=url,
                apply_url="https://ats.example.com/apply/42",
            )
        ],
        mc=mc,
    )
    v, o, m = counts(session_factory)
    assert (v, o, m) == (1, 2, 1)
    with session_factory() as session:
        edge = session.execute(select(MatchEdge)).scalar_one()
        assert edge.rule == "canonical_listing_url"
        assert edge.evidence["url"] == url


def test_provider_owned_urls_never_drive_a_match(session_factory) -> None:
    # Same URL but on a provider's own host (aggregator link) is NOT canonical
    # employer evidence.
    url = "https://jobicy.com/jobs/9001"
    apply(
        session_factory,
        "jobicy",
        [obs("j-1", "Role A", listing_url=url, work_mode=WorkMode.REMOTE)],
    )
    apply(session_factory, "himalayas", [obs("h-1", "Role A", listing_url=url)])
    v, o, m = counts(session_factory)
    assert (v, o, m) == (2, 2, 0)


def test_typed_ats_posting_url_corroborates_board_identity(session_factory) -> None:
    """ADR 0004: the configured Ashby posting host is allowlisted through the
    typed vendor/tenant/ID rule even though an enabled board credits the same
    host — an aggregator row carrying the employer's jobUrl merges with the
    board occurrence."""
    apply(session_factory, "ashby-teton", [ashby_row()], tier=0)
    apply(
        session_factory,
        "freehire",
        [
            obs(
                "fh-2",
                "ML Engineer (mirror)",
                listing_url="https://jobs.ashbyhq.com/teton/11111111-1111-4111-8111-111111111111",
            )
        ],
    )
    v, o, m = counts(session_factory)
    assert (v, o, m) == (1, 2, 1)
    with session_factory() as session:
        edge = session.execute(select(MatchEdge)).scalar_one()
        assert edge.rule == "upstream_board_id"  # normalized to the board posting key
        assert edge.evidence["key_scope"] == "ashby-teton"


def test_distinct_same_title_requisitions_stay_separate(session_factory) -> None:
    apply(
        session_factory,
        "ashby-teton",
        [
            obs(
                "11111111-1111-4111-8111-111111111111",
                "Backend Engineer",
                listing_url="https://jobs.ashbyhq.com/teton/11111111-1111-4111-8111-111111111111",
            ),
            obs(
                "22222222-2222-4222-8222-222222222222",
                "Backend Engineer",  # same title AND employer, different requisition
                employer_label="Teton AI",
                listing_url="https://jobs.ashbyhq.com/teton/22222222-2222-4222-8222-222222222222",
            ),
        ],
        tier=0,
    )
    v, o, m = counts(session_factory)
    assert (v, o, m) == (2, 2, 0)  # no automatic merge


def test_replay_after_merge_is_idempotent(session_factory) -> None:
    apply(session_factory, "ashby-teton", [ashby_row()], tier=0)
    freehire_page = [
        obs(
            "fh-1",
            "ML Engineer",
            upstream_source="ashby",
            upstream_external_id="teton:11111111-1111-4111-8111-111111111111",
            apply_url="https://freehire.me/api/v1/go/fh-1",
        )
    ]
    apply(session_factory, "freehire", freehire_page)
    assert counts(session_factory) == (1, 2, 1)
    # Replay the same page later: update in place, no duplicate, no un-merge,
    # first observation preserved.
    apply(session_factory, "freehire", freehire_page, when=LATER)
    assert counts(session_factory) == (1, 2, 1)
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.source_key == "freehire")
        ).scalar_one()
        assert occ.first_observed_at == NOW
        assert occ.last_observed_at == LATER
        assert occ.vacancy_id == session.execute(select(Vacancy.id)).scalar_one()


def test_reverse_match_records_durable_rejection_and_replay_cannot_reapply(
    session_factory,
) -> None:
    """M03A: reversal records a durable rejection and replans; a page replay
    afterwards must NOT re-apply the reversed match."""
    apply(session_factory, "ashby-teton", [ashby_row()], tier=0)
    freehire_page = [
        obs(
            "fh-1",
            "ML Engineer (freehire)",
            employer_label="Teton AI (aggregator)",
            upstream_source="ashby",
            upstream_external_id="teton:11111111-1111-4111-8111-111111111111",
            apply_url="https://freehire.me/api/v1/go/fh-1",
        )
    ]
    apply(session_factory, "freehire", freehire_page)
    assert counts(session_factory) == (1, 2, 1)
    with session_factory() as session:
        edge = session.execute(select(MatchEdge)).scalar_one()
        edge_id = edge.id
        # The merge absorbed freehire's original handle into the survivor; the
        # alias records the absorbed id with the freehire occurrence as anchor.
        from roleradar.models import VacancyAlias

        alias = session.execute(select(VacancyAlias)).scalar_one()
        absorbed_id = alias.old_vacancy_id
        rejection, _stats = reverse_edge(session, edge_id, MC, LATER)
        session.commit()
    assert rejection is not None
    v, o, m = counts(session_factory)
    assert (v, o, m) == (2, 2, 0)  # split again, both occurrences preserved
    with session_factory() as session:
        # The split keeps the anchor's handle active and RESTORES the eligible
        # absorbed handle for the freehire side.
        fh_vac = session.execute(
            select(SourceOccurrence.vacancy_id).where(SourceOccurrence.source_key == "freehire")
        ).scalar_one()
        assert fh_vac == absorbed_id  # eligible absorbed handle restored
        ashby_vac = session.execute(
            select(SourceOccurrence.vacancy_id).where(SourceOccurrence.source_key == "ashby-teton")
        ).scalar_one()
        assert ashby_vac != fh_vac
        assert session.execute(select(func.count(MatchRejection.id))).scalar_one() == 1
    # Replaying the freehire page must not re-apply the rejected match.
    apply(session_factory, "freehire", freehire_page, when=LATER)
    assert counts(session_factory) == (2, 2, 0)
    # Reconcile must not re-apply it either.
    with session_factory() as session:
        reconcile(session, MC, LATER)
        session.commit()
    assert counts(session_factory) == (2, 2, 0)


def test_reject_pair_preview_and_persistence(session_factory) -> None:
    apply(session_factory, "ashby-teton", [ashby_row()], tier=0)
    apply(
        session_factory,
        "freehire",
        [
            obs(
                "fh-1",
                "ML Engineer",
                upstream_source="ashby",
                upstream_external_id="teton:11111111-1111-4111-8111-111111111111",
            )
        ],
    )
    assert counts(session_factory) == (1, 2, 1)
    with session_factory() as session:
        # Rejecting before the merge would have prevented it; rejecting now
        # splits. Idempotent: repeating the same correction is safe.
        a = OccKey("freehire", "fh-1")
        b = OccKey("ashby-teton", "11111111-1111-4111-8111-111111111111")
        rejection, _stats = reject_pair(session, a, b, MC, LATER)
        rejection2, _ = reject_pair(session, a, b, MC, LATER)
        assert rejection.id == rejection2.id
        session.commit()
    assert counts(session_factory) == (2, 2, 0)
    with session_factory() as session:
        assert session.execute(select(func.count(MatchRejection.id))).scalar_one() == 1


def test_reconcile_matches_existing_catalog_and_is_idempotent(session_factory) -> None:
    # Simulate a pre-planner catalog: rows inserted directly, no matching run.
    with session_factory() as session:
        v1 = Vacancy(
            title="Backend Engineer",
            employer_label="Teton AI",
            work_mode=WorkMode.ONSITE,
            created_at=NOW,
            updated_at=NOW,
        )
        session.add(v1)
        session.flush()
        session.add(
            SourceOccurrence(
                source_key="ashby-teton",
                external_id="11111111-1111-4111-8111-111111111111",
                vacancy_id=v1.id,
                title="Backend Engineer",
                authority_tier=0,
                listing_url="https://jobs.ashbyhq.com/teton/11111111-1111-4111-8111-111111111111",
                first_observed_at=NOW,
                last_observed_at=NOW,
            )
        )
        v2 = Vacancy(
            title="Backend Engineer (aggregator)",
            work_mode=WorkMode.ONSITE,
            created_at=NOW,
            updated_at=NOW,
        )
        session.add(v2)
        session.flush()
        session.add(
            SourceOccurrence(
                source_key="freehire",
                external_id="fh-9",
                vacancy_id=v2.id,
                title="Backend Engineer (aggregator)",
                authority_tier=1,
                upstream_source="ashby",
                upstream_external_id="teton:11111111-1111-4111-8111-111111111111",
                first_observed_at=NOW,
                last_observed_at=NOW,
            )
        )
        session.commit()
    assert counts(session_factory) == (2, 2, 0)
    with session_factory() as session:
        stats = reconcile(session, MC, LATER)
        session.commit()
    assert stats.merges == 1
    assert counts(session_factory) == (1, 2, 1)
    # Second pass: nothing new (idempotent).
    with session_factory() as session:
        stats = reconcile(session, MC, LATER)
        session.commit()
    assert stats.merges == 0 and stats.unchanged == 1
    assert counts(session_factory) == (1, 2, 1)
    with session_factory() as session:
        vacancy = session.execute(select(Vacancy)).scalar_one()
        assert vacancy.title == "Backend Engineer"  # tier-0 board wins
        assert vacancy.eligibility_evidence is not None
        assert vacancy.eligibility_evidence["basis"] == "none"
        assert vacancy.first_discovered_at == NOW


def test_reconcile_is_deterministic_across_ingestion_orders(session_factory) -> None:
    """Same current evidence must produce the same grouping regardless of the
    order pages were ingested in (stable keys, never insertion order)."""
    pages = {
        "ashby-teton": [ashby_row()],
        "freehire": [
            obs(
                "fh-1",
                "ML Engineer (fh)",
                upstream_source="ashby",
                upstream_external_id="teton:11111111-1111-4111-8111-111111111111",
            )
        ],
        "jobicy": [
            obs(
                "j-1",
                "ML Engineer (jobicy)",
                listing_url="https://jobs.ashbyhq.com/teton/11111111-1111-4111-8111-111111111111",
            )
        ],
    }
    for key in ("ashby-teton", "freehire", "jobicy"):
        apply(session_factory, key, pages[key], tier=0 if key == "ashby-teton" else 1)
    first = groups(session_factory)
    assert first == [
        frozenset(
            {"ashby-teton:11111111-1111-4111-8111-111111111111", "freehire:fh-1", "jobicy:j-1"}
        )
    ]
    # Reconcile produces the same partition (idempotent, order-independent).
    with session_factory() as session:
        plan = plan_catalog(session, MC)
        session.commit()
    assert [frozenset(str(m) for m in g.members) for g in plan.groups if len(g.members) > 1] == [
        frozenset(str(m) for m in first[0])
    ]


def test_expiry_of_one_occurrence_is_not_canonical_closure(session_factory) -> None:
    apply(
        session_factory,
        "jobicy",
        [
            obs(
                "j-1",
                "ML Engineer",
                work_mode=WorkMode.REMOTE,
                listing_url="https://boards.greenhouse.io/acme/jobs/9",
            )
        ],
    )
    apply(
        session_factory,
        "himalayas",
        [
            obs(
                "h-1",
                "ML Engineer",
                listing_url="https://boards.greenhouse.io/acme/jobs/9",  # canonical URL match
                expires_at=datetime(2026, 11, 1, tzinfo=UTC),  # provider expiry elapsed
                expires_at_precision="second",
            )
        ],
    )
    v, o, m = counts(session_factory)
    assert (v, o, m) == (1, 2, 1)  # matched, and expiry did NOT close/remove anything
    with session_factory() as session:
        vacancy = session.execute(select(Vacancy)).scalar_one()
        # No closure transition exists; the vacancy and both occurrences remain.
        assert len(vacancy.occurrences) == 2
        himalayas_occ = next(o2 for o2 in vacancy.occurrences if o2.source_key == "himalayas")
        assert himalayas_occ.expires_at is not None  # expiry kept as provider data only


def test_field_resolution_uses_authority_then_recency(session_factory) -> None:
    # Tier-0 board observed FIRST, tier-1 aggregator observed LATER: authority
    # (tier) beats recency for fields the board carries.
    apply(
        session_factory,
        "ashby-teton",
        [
            obs(
                "11111111-1111-4111-8111-111111111111",
                "Board Title",
                employer_label=None,  # board has no employer label here
                work_mode=WorkMode.UNKNOWN,  # board says nothing about mode
                location_text="Copenhagen",
                listing_url="https://jobs.ashbyhq.com/teton/11111111-1111-4111-8111-111111111111",
            )
        ],
        when=NOW,
        tier=0,
    )
    apply(
        session_factory,
        "freehire",
        [
            obs(
                "fh-1",
                "Aggregator Title (newer)",
                employer_label="Teton AI",
                work_mode=WorkMode.HYBRID,
                upstream_source="ashby",
                upstream_external_id="teton:11111111-1111-4111-8111-111111111111",
            )
        ],
        when=LATER,
        tier=1,
    )
    with session_factory() as session:
        vacancy = session.execute(select(Vacancy)).scalar_one()
        assert vacancy.title == "Board Title"  # authority beats recency
        assert vacancy.employer_label == "Teton AI"  # board lacks it -> falls through
        assert vacancy.work_mode == WorkMode.HYBRID  # UNKNOWN carries no evidence
        assert vacancy.location_text == "Copenhagen"
        assert vacancy.field_provenance["title"]["authority_tier"] == 0


def test_recency_breaks_ties_within_same_tier(session_factory) -> None:
    apply(
        session_factory,
        "jobicy",
        [
            obs(
                "j-1",
                "Old Title",
                work_mode=WorkMode.REMOTE,
                listing_url="https://boards.greenhouse.io/acme/jobs/1",
            )
        ],
        when=NOW,
    )
    apply(
        session_factory,
        "himalayas",
        [obs("h-1", "New Title", listing_url="https://boards.greenhouse.io/acme/jobs/1")],
        when=LATER,
    )
    with session_factory() as session:
        vacancy = session.execute(select(Vacancy)).scalar_one()
        # Same tier (1): the most recent observation wins.
        assert vacancy.title == "New Title"
        assert vacancy.field_provenance["title"]["source_key"] == "himalayas"


def test_source_filtered_pagination_uses_unique_vacancy_ids(
    engine: Engine, session_factory
) -> None:
    # One vacancy with TWO occurrences from source "jobicy" + three more
    # single-occurrence jobicy vacancies: source filter must page 4 distinct
    # vacancies, never duplicate rows of the merged vacancy.
    apply(
        session_factory,
        "jobicy",
        [
            obs(
                "j-1",
                "Shared Role",
                work_mode=WorkMode.REMOTE,
                listing_url="https://boards.greenhouse.io/acme/jobs/1",
            )
        ],
        when=NOW,
    )
    apply(
        session_factory,
        "himalayas",
        [obs("h-1", "Shared Role", listing_url="https://boards.greenhouse.io/acme/jobs/1")],
        when=NOW,
    )
    apply(
        session_factory,
        "jobicy",
        [obs(f"j-{i}", f"Solo Role {i}", work_mode=WorkMode.REMOTE) for i in (2, 3, 4)],
        when=NOW,
    )
    sources = {key: make_source_config(key) for key in ("jobicy", "himalayas")}
    # make_source_config only knows freehire/jobicy shapes; build himalayas by hand.
    from roleradar.config import SourceConfig

    sources["himalayas"] = SourceConfig(
        source_key="himalayas",
        enabled=True,
        base_url="https://himalayas.test/api",
        page_size=5,
        display_name="Himalayas",
        site_url="https://himalayas.test",
    )
    client = TestClient(create_app(session_factory, sources, now=lambda: NOW))
    page1 = client.get("/jobs", params={"source": "jobicy", "limit": 2, "offset": 0}).json()
    page2 = client.get("/jobs", params={"source": "jobicy", "limit": 2, "offset": 2}).json()
    page3 = client.get("/jobs", params={"source": "jobicy", "limit": 2, "offset": 4}).json()
    assert page1["total"] == 4  # distinct vacancies, not 5 occurrence rows
    assert len(page1["items"]) == 2 and len(page2["items"]) == 2 and page3["items"] == []
    ids = [i["id"] for i in page1["items"]] + [i["id"] for i in page2["items"]]
    assert len(set(ids)) == 4  # no vacancy appears twice across pages
    assert ids == sorted(ids, reverse=True)  # stable id desc
    merged = [i for i in page1["items"] + page2["items"] if i["title"] == "Shared Role"]
    assert len(merged) == 1 and len(merged[0]["occurrences"]) == 2
    assert merged[0]["state"] == "active"
    assert merged[0]["first_discovered_at"] is not None


def test_reverse_board_lookup_matches_when_board_row_arrives_after_aggregator(
    session_factory,
) -> None:
    """Ingestion order must not matter. The freehire row with the upstream
    board claim arrives FIRST; the ashby board row arrives later and has no
    upstream fields — the planner must still merge them."""
    apply(
        session_factory,
        "freehire",
        [
            obs(
                "fh-1",
                "ML Engineer",
                upstream_source="ashby",
                upstream_external_id="teton:99999999-9999-4999-8999-999999999999",
                apply_url="https://freehire.me/api/v1/go/fh-1",
            )
        ],
    )
    assert counts(session_factory) == (1, 1, 0)
    # Board row arrives later: the shared board posting key still merges them.
    apply(
        session_factory,
        "ashby-teton",
        [
            obs(
                "99999999-9999-4999-8999-999999999999",
                "ML Engineer (board)",
                employer_label="Teton AI",
                listing_url="https://jobs.ashbyhq.com/teton/99999999-9999-4999-8999-999999999999",
            )
        ],
        tier=0,
    )
    v, o, m = counts(session_factory)
    assert (v, o, m) == (1, 2, 1)
    with session_factory() as session:
        edge = session.execute(select(MatchEdge)).scalar_one()
        assert edge.evidence["key_scope"] == "ashby-teton"
        vacancy = session.execute(select(Vacancy)).scalar_one()
        assert vacancy.title == "ML Engineer (board)"  # tier-0 authority wins


def test_third_occurrence_joins_already_matched_vacancy(session_factory) -> None:
    """An in-group hit must not hide an eligible external candidate: a third
    source arriving with the same canonical URL joins the same group."""
    url = "https://boards.greenhouse.io/acme/jobs/77"
    apply(
        session_factory,
        "jobicy",
        [obs("j-1", "Shared Role", work_mode=WorkMode.REMOTE, listing_url=url)],
    )
    apply(session_factory, "himalayas", [obs("h-1", "Shared Role", listing_url=url)])
    assert counts(session_factory) == (1, 2, 1)  # first two merged
    # A third source arrives with the same canonical URL: joins the vacancy.
    apply(session_factory, "careersdenmark", [obs("c-1", "Shared Role", listing_url=url)])
    v, o, m = counts(session_factory)
    assert (v, o, m) == (1, 3, 3)  # one vacancy, three occurrences, clique edges
    with session_factory() as session:
        vacancy = session.execute(select(Vacancy)).scalar_one()
        assert len(vacancy.occurrences) == 3


def test_canonical_field_cleared_when_occurrence_withdraws_value(
    engine: Engine, session_factory: sessionmaker
) -> None:
    """When a replay clears an optional claim (location -> None) and no other
    occurrence supplies it, the canonical field must become unknown."""
    from roleradar.config import SourceConfig

    with session_factory() as session:
        apply_page(
            session,
            "jobicy",
            ObservationPage(
                observations=[
                    obs("j-1", "Role", work_mode=WorkMode.ONSITE, location_text="Copenhagen")
                ]
            ),
            NOW,
            matching=MC,
        )
        session.commit()
    with session_factory() as session:
        v = session.execute(select(Vacancy)).scalar_one()
        assert v.location_text == "Copenhagen"
    # Replay: same occurrence, location withdrawn.
    with session_factory() as session:
        apply_page(
            session,
            "jobicy",
            ObservationPage(
                observations=[obs("j-1", "Role", work_mode=WorkMode.ONSITE, location_text=None)]
            ),
            LATER,
            matching=MC,
        )
        session.commit()
    with session_factory() as session:
        v = session.execute(select(Vacancy)).scalar_one()
        assert v.location_text is None  # cleared, not stale
    sources = {
        "jobicy": SourceConfig(
            source_key="jobicy",
            enabled=True,
            base_url="https://jobicy.test/api",
            page_size=5,
            display_name="Jobicy",
            site_url="https://jobicy.test",
        )
    }
    client = TestClient(
        create_app(session_factory, sources, now=lambda: LATER, area_municipalities=["Copenhagen"])
    )
    # No location evidence -> out of the local view, still in all.
    assert client.get("/jobs", params={"view": "local"}).json()["total"] == 0
    assert client.get("/jobs", params={"view": "all"}).json()["total"] == 1


# ---------------------------------------------------------------------------
# ADR 0003: canonical-URL merges require posting-level identity evidence
# ---------------------------------------------------------------------------


def test_generic_careers_page_url_never_merges(session_factory) -> None:
    """A generic careers URL (no posting id) does not uniquely identify one
    requisition — two sources sharing it must stay separate."""
    url = "https://acme.example.com/careers"
    apply(session_factory, "jobicy", [obs("j-1", "Engineer", listing_url=url)])
    apply(session_factory, "himalayas", [obs("h-1", "Engineer", listing_url=url)])
    assert counts(session_factory) == (2, 2, 0)


def test_shared_application_landing_page_never_merges(session_factory) -> None:
    """A shared apply landing page used by many requisitions is not identity."""
    url = "https://acme.example.com/apply"
    apply(session_factory, "jobicy", [obs("j-1", "Engineer A", listing_url=url)])
    apply(session_factory, "himalayas", [obs("h-1", "Engineer B", listing_url=url)])
    assert counts(session_factory) == (2, 2, 0)


def test_distinct_requisitions_with_posting_urls_stay_separate(session_factory) -> None:
    """Posting-level URLs that differ (different requisition ids) never merge,
    even with identical title and employer."""
    apply(
        session_factory,
        "jobicy",
        [
            obs(
                "j-1",
                "Backend Engineer",
                employer_label="Acme",
                listing_url="https://boards.greenhouse.io/acme/jobs/1",
            )
        ],
    )
    apply(
        session_factory,
        "himalayas",
        [
            obs(
                "h-1",
                "Backend Engineer",
                employer_label="Acme",
                listing_url="https://boards.greenhouse.io/acme/jobs/2",
            )
        ],
    )
    assert counts(session_factory) == (2, 2, 0)


def test_posting_level_url_on_provider_host_never_merges(session_factory) -> None:
    """Even a URL shaped like a posting URL must not merge when its host is a
    configured provider's own host (aggregator/redirect link) and no typed ATS
    rule covers it."""
    url = "https://jobicy.com/jobs/9001/9"
    apply(session_factory, "jobicy", [obs("j-1", "Role", listing_url=url)])
    apply(session_factory, "himalayas", [obs("h-1", "Role", listing_url=url)])
    assert counts(session_factory) == (2, 2, 0)


def test_url_matching_disabled_with_empty_patterns(session_factory) -> None:
    """Passing no patterns disables canonical-URL matching entirely; the typed
    ATS registry rule is unaffected (an ATS posting URL still resolves through
    a registered board)."""
    url = "https://acme-careers.example.com/jobs/42"
    mc = registry_mc(hosts=HOSTS, canonical=())
    with session_factory() as session:
        apply_page(
            session,
            "jobicy",
            ObservationPage(observations=[obs("j-1", "Role", listing_url=url)]),
            NOW,
            matching=mc,
        )
        apply_page(
            session,
            "himalayas",
            ObservationPage(observations=[obs("h-1", "Role", listing_url=url)]),
            NOW,
            matching=mc,
        )
        session.commit()
    assert counts(session_factory) == (2, 2, 0)


def test_canonical_url_patterns_config_compiles_and_validates(tmp_path) -> None:
    from pathlib import Path

    from roleradar.config import canonical_url_patterns, load_config

    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        """
[database]
url = "postgresql+psycopg://u:p@127.0.0.1:5432/unused"
[matching]
canonical_url_patterns = ["^https://boards\\\\.greenhouse\\\\.io/[^/]+/jobs/\\\\d+"]
[sources.freehire]
base_url = "https://freehire.test/api"
page_size = 5
"""
    )
    cfg = load_config(Path(cfg_path))
    patterns = canonical_url_patterns(cfg)
    assert len(patterns) == 1
    assert patterns[0].match("https://boards.greenhouse.io/acme/jobs/7")
    assert not patterns[0].match("https://acme.example.com/careers")

    bad = tmp_path / "bad.toml"
    bad.write_text(
        """
[database]
url = "postgresql+psycopg://u:p@127.0.0.1:5432/unused"
[matching]
canonical_url_patterns = ["([unclosed"]
[sources.freehire]
base_url = "https://freehire.test/api"
"""
    )
    with pytest.raises(ValueError, match="invalid canonical_url_patterns"):
        canonical_url_patterns(load_config(bad))


def test_legacy_ats_posting_rules_superseded_by_registry(tmp_path) -> None:
    """M04A (ADR 0006): matching.ats_posting_rules is superseded by the
    [[boards]] registry. A legacy entry identical to the old built-in Ashby
    rule is accepted and ignored; any custom rule is a config error because
    typed ATS URL profiles now come from the registered vendor profiles."""
    from pathlib import Path

    from roleradar.config import load_config

    ok = tmp_path / "ok.toml"
    ok.write_text(
        """
[database]
url = "postgresql+psycopg://u:p@127.0.0.1:5432/unused"
[[matching.ats_posting_rules]]
vendor = "ashby"
host = "jobs.ashbyhq.com"
pattern = "^https://jobs\\\\.ashbyhq\\\\.com/(?P<tenant>[^/]+)/(?P<id>[0-9a-fA-F-]{36})$"
[sources.freehire]
base_url = "https://freehire.test/api"
page_size = 5
"""
    )
    assert load_config(Path(ok)).matching.upstream_claims  # loads fine

    bad = tmp_path / "bad.toml"
    bad.write_text(
        """
[database]
url = "postgresql+psycopg://u:p@127.0.0.1:5432/unused"
[[matching.ats_posting_rules]]
vendor = "ashby"
host = "jobs.ashbyhq.com"
pattern = "^https://jobs\\\\.ashbyhq\\\\.com/(?P<board>[^/]+)/(?P<posting>[0-9a-f-]+)$"
[sources.freehire]
base_url = "https://freehire.test/api"
page_size = 5
"""
    )
    with pytest.raises(ValueError, match=r"superseded by the .*boards.* registry"):
        load_config(Path(bad))
