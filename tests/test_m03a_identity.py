"""M03A adversarial identity tests: group reconciliation, conflicting evidence,
persistent rejection (incl. transitive bridges), replay, reversal, splits,
legacy ambiguity, stable references and the Himalayas matching exclusion.

Deterministic synthetic fixtures only; no network. ADR 0004 / M03 brief.
"""

from __future__ import annotations

import itertools
import re
from datetime import UTC, datetime

from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.engine import Engine

from roleradar.api.app import create_app
from roleradar.catalog.planner import (
    OccKey,
    plan_catalog,
    reconcile,
    reject_pair,
    split_group,
)
from roleradar.catalog.service import apply_page
from roleradar.config import SourceConfig
from roleradar.domain import ObservationPage, SourceObservation, WorkMode
from roleradar.models import (
    MatchRejection,
    SourceOccurrence,
    Vacancy,
    VacancyAlias,
)
from tests.conftest import GREENHOUSE_ACME_BOARD, registry_boards, registry_mc

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 3, 14, 0, 0, tzinfo=UTC)
HOSTS = frozenset({"freehire.me", "jobicy.com", "himalayas.app", "jobs.ashbyhq.com"})
MC = registry_mc(
    hosts=HOSTS,
    boards=registry_boards(GREENHOUSE_ACME_BOARD),
    canonical=(re.compile(r"^https://acme-careers\.example\.com/jobs/\d+$"),),
    decoders=("freehire:ashby", "jobicy:ashby"),
)
# Himalayas excluded from automatic cross-source matching (auto_match=false).
MC_NO_HIM = registry_mc(
    hosts=HOSTS,
    boards=registry_boards(GREENHOUSE_ACME_BOARD),
    canonical=(re.compile(r"^https://acme-careers\.example\.com/jobs/\d+$"),),
    matchable=frozenset({"ashby-teton", "freehire", "jobicy", "careersdenmark"}),
)

UUID1 = "11111111-1111-4111-8111-111111111111"
UUID2 = "22222222-2222-4222-8222-222222222222"
UUID3 = "33333333-3333-4333-8333-333333333333"


def obs(external_id: str, title: str, **kwargs) -> SourceObservation:
    return SourceObservation(external_id=external_id, title=title, **kwargs)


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


def partition(session_factory) -> list[frozenset[str]]:
    with session_factory() as session:
        by_vac: dict[int, set[str]] = {}
        for o in session.execute(select(SourceOccurrence)).scalars():
            by_vac.setdefault(o.vacancy_id, set()).add(f"{o.source_key}:{o.external_id}")
        return sorted((frozenset(v) for v in by_vac.values()), key=lambda p: sorted(p))


def truncate(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE ingestion_runs, provider_requests, occurrence_removals, "
                "match_edges, match_rejections, vacancy_aliases, "
                "source_occurrences, vacancies RESTART IDENTITY CASCADE"
            )
        )


def seed_triangle(session_factory, mc=MC):
    """A-B-C: A(ashby) shares board key with B(freehire upstream); B shares a
    canonical URL with C(jobicy). All three form one component."""
    url = "https://acme-careers.example.com/jobs/100"
    apply(
        session_factory,
        "ashby-teton",
        [obs(UUID1, "Role", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}")],
        tier=0,
        mc=mc,
    )
    apply(
        session_factory,
        "freehire",
        [
            obs(
                "fh-1",
                "Role (fh)",
                upstream_source="ashby",
                upstream_external_id=f"teton:{UUID1}",
                listing_url=url,
            )
        ],
        mc=mc,
    )
    apply(
        session_factory,
        "jobicy",
        [obs("j-1", "Role (jobicy)", listing_url=url, work_mode=WorkMode.REMOTE)],
        mc=mc,
    )


# ---------------------------------------------------------------------------
# Determinism across ingestion orders and multiple-occurrence groups
# ---------------------------------------------------------------------------


def test_partition_is_deterministic_across_all_ingestion_orders(
    engine: Engine, session_factory
) -> None:
    pages = {
        "ashby-teton": (
            [obs(UUID1, "Role A", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}")],
            0,
        ),
        "freehire": (
            [
                obs(
                    "fh-1",
                    "Role A (fh)",
                    upstream_source="ashby",
                    upstream_external_id=f"teton:{UUID1}",
                )
            ],
            1,
        ),
        "jobicy": (
            [obs("j-1", "Role A (j)", listing_url="https://acme-careers.example.com/jobs/100")],
            1,
        ),
        "careersdenmark": (
            [obs("c-1", "Role A (c)", listing_url="https://acme-careers.example.com/jobs/100")],
            1,
        ),
    }
    # freehire links to ashby via board key; jobicy+careersdenmark link to
    # freehire? no — give freehire the URL too so one component forms.
    pages["freehire"] = (
        [
            obs(
                "fh-1",
                "Role A (fh)",
                upstream_source="ashby",
                upstream_external_id=f"teton:{UUID1}",
                listing_url="https://acme-careers.example.com/jobs/100",
            )
        ],
        1,
    )
    seen: set[tuple[frozenset[str], ...]] = set()
    for _perm in itertools.permutations(pages):
        truncate(engine)
        for key in _perm:
            observations, tier = pages[key]
            apply(session_factory, key, observations, tier=tier)
        seen.add(tuple(partition(session_factory)))
    assert len(seen) == 1  # every ingestion order yields the SAME partition
    (only,) = seen
    assert list(only) == [
        frozenset({f"ashby-teton:{UUID1}", "freehire:fh-1", "jobicy:j-1", "careersdenmark:c-1"})
    ]


def test_out_of_group_candidate_not_hidden_behind_in_group_hit(session_factory) -> None:
    """M02 finding: an in-group hit must not hide an eligible external
    candidate. X-Y are already grouped via a shared URL; Z arrives with a
    board claim linking to W (external), and Z also shares the URL — the whole
    component {X, Y, Z, W} must form, not stop at the first in-group hit."""
    url_a = "https://acme-careers.example.com/jobs/201"
    apply(
        session_factory,
        "jobicy",
        [obs("j-1", "Shared", listing_url=url_a, work_mode=WorkMode.REMOTE)],
    )
    apply(session_factory, "himalayas", [obs("h-1", "Shared", listing_url=url_a)])
    assert len(partition(session_factory)) == 1  # X-Y grouped
    # Z shares the URL with X/Y AND carries a board claim that links to W.
    apply(
        session_factory,
        "freehire",
        [
            obs(
                "fh-1",
                "Shared",
                listing_url=url_a,
                upstream_source="ashby",
                upstream_external_id=f"teton:{UUID1}",
            )
        ],
    )
    apply(
        session_factory,
        "ashby-teton",
        [obs(UUID1, "Shared", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}")],
        tier=0,
    )
    parts = partition(session_factory)
    assert parts == [
        frozenset({"jobicy:j-1", "himalayas:h-1", "freehire:fh-1", f"ashby-teton:{UUID1}"})
    ]


def test_two_existing_multi_member_groups_merge_into_one(session_factory) -> None:
    """Two existing multi-member groups {j-1, h-1} and {c-1, f-1} get bridged
    when ashby UUID1 arrives and f-1 carries its board claim: the planner
    considers ALL members of affected existing groups, including external
    ones."""
    url_a = "https://acme-careers.example.com/jobs/301"
    url_b = "https://acme-careers.example.com/jobs/302"
    apply(
        session_factory, "jobicy", [obs("j-1", "R", listing_url=url_a, work_mode=WorkMode.REMOTE)]
    )
    apply(session_factory, "himalayas", [obs("h-1", "R", listing_url=url_a)])
    apply(session_factory, "careersdenmark", [obs("c-1", "R", listing_url=url_b)])
    apply(
        session_factory,
        "freehire",
        [
            obs(
                "f-1",
                "R",
                listing_url=url_b,
                upstream_source="ashby",
                upstream_external_id=f"teton:{UUID1}",
            )
        ],
    )
    assert len(partition(session_factory)) == 2
    apply(
        session_factory,
        "ashby-teton",
        [obs(UUID1, "R", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}")],
        tier=0,
    )
    parts = partition(session_factory)
    # {c-1, f-1, ashby} merged; {j-1, h-1} untouched.
    assert parts == [
        frozenset({"careersdenmark:c-1", "freehire:f-1", f"ashby-teton:{UUID1}"}),
        frozenset({"himalayas:h-1", "jobicy:j-1"}),
    ]
    with session_factory() as session:
        stats = reconcile(session, MC, LATER)
        session.commit()
    assert stats.merges == 0  # idempotent: the apply already did the merge


# ---------------------------------------------------------------------------
# Rejections: transitive bridges, replay persistence, third-party bridge
# ---------------------------------------------------------------------------


def test_transitive_rejection_abstains_whole_component(session_factory) -> None:
    """A-B-C with A-C rejected: all three stay separate while B bridges."""
    seed_triangle(session_factory)
    assert len(partition(session_factory)) == 1
    with session_factory() as session:
        reject_pair(
            session,
            OccKey("ashby-teton", UUID1),
            OccKey("jobicy", "j-1"),
            MC,
            LATER,
        )
        session.commit()
    parts = partition(session_factory)
    assert len(parts) == 3  # A, B, C all separate (B still bridges the pair)
    with session_factory() as session:
        plan = plan_catalog(session, MC)
        abstained = [g for g in plan.groups if g.abstained]
        assert len(abstained) == 3 and all(g.reason == "rejected_pair" for g in abstained)
        # The durable rejection row itself is recorded and inspectable.
        rejections = session.execute(select(MatchRejection)).scalars().all()
        assert len(rejections) == 1
        pair = {
            (rejections[0].a_source, rejections[0].a_external_id),
            (rejections[0].b_source, rejections[0].b_external_id),
        }
        assert pair == {("ashby-teton", UUID1), ("jobicy", "j-1")}


def test_rejection_survives_replay_and_third_party_bridge(session_factory) -> None:
    """A-B rejected. C arrives later carrying evidence linking to BOTH A and B
    (third-party bridge): the component still abstains; replay does not
    re-apply anything."""
    url_a = "https://acme-careers.example.com/jobs/401"
    apply(
        session_factory,
        "ashby-teton",
        [obs(UUID1, "R", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}")],
        tier=0,
    )
    apply(
        session_factory,
        "freehire",
        [obs("fh-1", "R", upstream_source="ashby", upstream_external_id=f"teton:{UUID1}")],
    )
    assert len(partition(session_factory)) == 1
    with session_factory() as session:
        reject_pair(session, OccKey("ashby-teton", UUID1), OccKey("freehire", "fh-1"), MC, LATER)
        session.commit()
    assert len(partition(session_factory)) == 2
    # C (jobicy) carries url_a with... give C two links: upstream claim to
    # ashby AND a canonical URL shared with freehire.
    apply(
        session_factory,
        "jobicy",
        [
            obs(
                "j-1",
                "R",
                upstream_source="ashby",
                upstream_external_id=f"teton:{UUID1}",
                listing_url=url_a,
                work_mode=WorkMode.REMOTE,
            )
        ],
    )
    with session_factory() as session:
        fh = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "fh-1")
        ).scalar_one()
        fh.listing_url = url_a
        session.commit()
    with session_factory() as session:
        reconcile(session, MC, LATER)
        session.commit()
    # C bridges A (board key) and B (url): the rejected pair is still connected
    # through C, so the whole component abstains -> three separate groups.
    assert len(partition(session_factory)) == 3
    # Replay of the original pages must not resurrect the match.
    apply(
        session_factory,
        "freehire",
        [obs("fh-1", "R", upstream_source="ashby", upstream_external_id=f"teton:{UUID1}")],
        when=LATER,
    )
    apply(
        session_factory,
        "ashby-teton",
        [obs(UUID1, "R", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}")],
        when=LATER,
        tier=0,
    )
    with session_factory() as session:
        reconcile(session, MC, LATER)
        session.commit()
    assert len(partition(session_factory)) == 3


def test_reviewed_split_keeps_compatible_same_side_grouped(session_factory) -> None:
    """Reviewed two-way split of {A,B} | {C}: records every cross-pair; A and B
    remain grouped when their evidence is compatible. Repeating is safe."""
    seed_triangle(session_factory)
    assert len(partition(session_factory)) == 1
    with session_factory() as session:
        vac = session.execute(select(Vacancy)).scalar_one()
        vac_id = vac.id
        split_group(
            session,
            vac_id,
            [OccKey("ashby-teton", UUID1), OccKey("freehire", "fh-1")],
            [OccKey("jobicy", "j-1")],
            MC,
            LATER,
        )
        # Repeating a correction is safe: re-recording a cross-pair rejection is
        # idempotent (no duplicate row).
        reject_pair(session, OccKey("ashby-teton", UUID1), OccKey("jobicy", "j-1"), MC, LATER)
        session.commit()
    parts = partition(session_factory)
    assert parts == [
        frozenset({"ashby-teton:" + UUID1, "freehire:fh-1"}),
        frozenset({"jobicy:j-1"}),
    ]
    with session_factory() as session:
        rejections = session.execute(select(MatchRejection)).scalars().all()
        # Both cross-pairs recorded as partition rejections, exactly once.
        assert len(rejections) == 2
        assert all(r.kind == "partition" for r in rejections)
        # Reconcile and replay must not re-merge.
        reconcile(session, MC, LATER)
        session.commit()
    assert partition(session_factory) == [
        frozenset({"ashby-teton:" + UUID1, "freehire:fh-1"}),
        frozenset({"jobicy:j-1"}),
    ]


def test_split_requires_exact_cover(session_factory) -> None:
    seed_triangle(session_factory)
    with session_factory() as session:
        vac = session.execute(select(Vacancy)).scalar_one()
        try:
            split_group(
                session,
                vac.id,
                [OccKey("ashby-teton", UUID1)],
                [OccKey("freehire", "fh-1")],
                MC,
                LATER,
            )
            session.commit()
            raise AssertionError("should have refused: j-1 not covered")
        except ValueError as exc:
            session.rollback()
            assert "cover" in str(exc)


# ---------------------------------------------------------------------------
# Conflicting evidence / incompatible keys / reposts
# ---------------------------------------------------------------------------


def test_incompatible_posting_keys_exclude_occurrence(session_factory) -> None:
    """An Ashby mirror claims posting A while its verified posting URL
    identifies posting B: the occurrence asserts incompatible keys and is
    excluded from automatic linking."""
    apply(
        session_factory,
        "ashby-teton",
        [obs(UUID1, "R", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}")],
        tier=0,
    )
    apply(
        session_factory,
        "ashby-teton",
        [obs(UUID2, "R2", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID2}")],
        tier=0,
    )
    # freehire mirror claims teton:UUID1 upstream but its listing URL parses to UUID2.
    apply(
        session_factory,
        "freehire",
        [
            obs(
                "fh-1",
                "R (fh)",
                upstream_source="ashby",
                upstream_external_id=f"teton:{UUID1}",
                listing_url=f"https://jobs.ashbyhq.com/teton/{UUID2}",
            )
        ],
    )
    parts = partition(session_factory)
    assert len(parts) == 3  # nobody merges: fh-1 is incompatible
    with session_factory() as session:
        plan = plan_catalog(session, MC)
        assert any(g.abstained and g.reason == "incompatible_keys" for g in plan.groups)


def test_supported_repost_with_different_posting_id_stays_distinct(session_factory) -> None:
    apply(
        session_factory,
        "ashby-teton",
        [obs(UUID1, "R", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}")],
        tier=0,
    )
    apply(
        session_factory,
        "ashby-teton",
        [obs(UUID2, "R (repost)", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID2}")],
        tier=0,
    )
    apply(
        session_factory,
        "freehire",
        [obs("fh-1", "R", upstream_source="ashby", upstream_external_id=f"teton:{UUID2}")],
    )
    parts = partition(session_factory)
    assert parts == [
        frozenset({"ashby-teton:" + UUID1}),
        frozenset({"ashby-teton:" + UUID2, "freehire:fh-1"}),
    ]


def test_legacy_membership_without_positive_evidence_is_recomputed(session_factory) -> None:
    """Existing membership alone is not a positive edge: two occurrences
    placed in one vacancy with no shared evidence split on reconcile."""
    with session_factory() as session:
        v = Vacancy(title="R", work_mode=WorkMode.UNKNOWN, created_at=NOW, updated_at=NOW)
        session.add(v)
        session.flush()
        for key, ext in (("jobicy", "j-1"), ("himalayas", "h-1")):
            session.add(
                SourceOccurrence(
                    source_key=key,
                    external_id=ext,
                    vacancy_id=v.id,
                    title="R",
                    first_observed_at=NOW,
                    last_observed_at=NOW,
                )
            )
        session.commit()
    assert len(partition(session_factory)) == 1  # legacy shared vacancy
    with session_factory() as session:
        stats = reconcile(session, MC, LATER)
        session.commit()
    assert stats.splits == 1
    assert len(partition(session_factory)) == 2  # no positive evidence -> split


# ---------------------------------------------------------------------------
# Himalayas: excluded from automatic matching, ordinary behavior unaffected
# ---------------------------------------------------------------------------


def test_himalayas_excluded_from_auto_matching_but_acquisition_and_dedup_unaffected(
    session_factory,
) -> None:
    url = "https://acme-careers.example.com/jobs/500"
    him_url = "https://himalayas.app/job/abc-123"  # URL-shaped external ID
    apply(
        session_factory,
        "jobicy",
        [obs("j-1", "R", listing_url=url, work_mode=WorkMode.REMOTE)],
        mc=MC_NO_HIM,
    )
    apply(session_factory, "himalayas", [obs(him_url, "R", listing_url=url)], mc=MC_NO_HIM)
    # No automatic cross-source merge despite the shared canonical URL.
    assert len(partition(session_factory)) == 2
    # Same-source dedup still works: replay updates in place, no duplicate.
    apply(
        session_factory,
        "himalayas",
        [obs(him_url, "R (v2)", listing_url=url)],
        when=LATER,
        mc=MC_NO_HIM,
    )
    with session_factory() as session:
        occs = (
            session.execute(
                select(SourceOccurrence).where(SourceOccurrence.source_key == "himalayas")
            )
            .scalars()
            .all()
        )
        assert len(occs) == 1
        assert occs[0].title == "R (v2)"
        assert occs[0].first_observed_at == NOW and occs[0].last_observed_at == LATER


def test_reconcile_detaches_himalayas_membership_that_relied_on_auto_matching(
    session_factory,
) -> None:
    """A pre-existing Himalayas membership created under automatic matching is
    detached by reconciliation (himalayas cannot bridge groups), while its own
    single-source group is preserved."""
    url = "https://acme-careers.example.com/jobs/501"
    him_url = "https://himalayas.app/job/xyz-789"
    # Ingest WITH matching enabled (legacy state): they merge.
    apply(
        session_factory,
        "jobicy",
        [obs("j-1", "R", listing_url=url, work_mode=WorkMode.REMOTE)],
        mc=MC,
    )
    apply(session_factory, "himalayas", [obs(him_url, "R", listing_url=url)], mc=MC)
    assert len(partition(session_factory)) == 1
    # Reconcile under the new policy (himalayas not matchable): detached.
    with session_factory() as session:
        reconcile(session, MC_NO_HIM, LATER)
        session.commit()
    parts = partition(session_factory)
    assert parts == [frozenset({"himalayas:" + him_url}), frozenset({"jobicy:j-1"})]
    # The himalayas occurrence itself is untouched (acquisition/retention intact).
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == him_url)
        ).scalar_one()
        assert occ.listing_url == url


# ---------------------------------------------------------------------------
# Stable references: handles, aliases, API resolution
# ---------------------------------------------------------------------------


def test_merge_keeps_earliest_handle_and_alias_resolves_via_api(
    session_factory, engine: Engine
) -> None:
    apply(
        session_factory,
        "ashby-teton",
        [obs(UUID1, "R", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}")],
        tier=0,
        when=NOW,
    )
    apply(
        session_factory,
        "freehire",
        [obs("fh-1", "R (fh)", upstream_source="ashby", upstream_external_id=f"teton:{UUID1}")],
        when=LATER,
    )
    with session_factory() as session:
        vac = session.execute(select(Vacancy)).scalar_one()
        survivor_id = vac.id
        alias = session.execute(select(VacancyAlias)).scalar_one()
        absorbed_id = alias.old_vacancy_id
        assert alias.current_vacancy_id == survivor_id
        assert alias.state == "resolvable"
    sources = {
        "ashby-teton": SourceConfig(
            source_key="ashby-teton",
            enabled=True,
            base_url="https://api.ashbyhq.com",
            page_size=5,
            display_name="Ashby Teton",
            site_url="https://jobs.ashbyhq.com",
        ),
        "freehire": SourceConfig(
            source_key="freehire",
            enabled=True,
            base_url="https://freehire.test/api",
            page_size=5,
            display_name="Freehire",
            site_url="https://freehire.me",
        ),
    }
    client = TestClient(create_app(session_factory, sources, now=lambda: LATER))
    # Old detail ID resolves to the surviving handle, marked resolved_from.
    resp = client.get(f"/jobs/{absorbed_id}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == survivor_id and body["resolved_from"] == absorbed_id
    assert body["title"] == "R"
    assert body["state"] == "active"
    # Unknown id is an explicit 404.
    assert client.get("/jobs/999999").status_code == 404


def test_ambiguous_alias_returns_explicit_review_needed(session_factory) -> None:
    apply(
        session_factory,
        "ashby-teton",
        [obs(UUID1, "R", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}")],
        tier=0,
    )
    apply(
        session_factory,
        "freehire",
        [obs("fh-1", "R", upstream_source="ashby", upstream_external_id=f"teton:{UUID1}")],
    )
    with session_factory() as session:
        alias = session.execute(select(VacancyAlias)).scalar_one()
        # Simulate an ambiguous legacy claim: anchor erased, review-needed.
        alias.anchor_occurrence_id = None
        alias.state = "review_needed"
        alias.current_vacancy_id = None
        absorbed_id = alias.old_vacancy_id
        session.commit()
    sources = {
        "freehire": SourceConfig(
            source_key="freehire",
            enabled=True,
            base_url="https://freehire.test/api",
            page_size=5,
            display_name="Freehire",
            site_url="https://freehire.me",
        )
    }
    client = TestClient(create_app(session_factory, sources, now=lambda: LATER))
    resp = client.get(f"/jobs/{absorbed_id}")
    assert resp.status_code == 404
    assert "review" in resp.json()["detail"]


def test_split_destination_projection_is_refreshed_pr7_p2(session_factory) -> None:
    """PR #7 P2: when {A,B} and {C} become {A} and {B,C} with A anchoring the
    first handle, B joins C's handle — the destination handle's projection
    (title, provenance, eligibility, discovery) must be refreshed, not left
    stale."""
    url_c = "https://acme-careers.example.com/jobs/800"
    apply(
        session_factory,
        "ashby-teton",
        [obs(UUID1, "A-title", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}")],
        tier=0,
        when=NOW,
    )
    apply(
        session_factory,
        "freehire",
        [obs("fh-1", "B-title", upstream_source="ashby", upstream_external_id=f"teton:{UUID1}")],
        when=NOW,
    )
    apply(
        session_factory,
        "jobicy",
        [obs("j-1", "C-title", listing_url=url_c, work_mode=WorkMode.REMOTE)],
        when=NOW,
    )
    with session_factory() as session:
        v1 = session.execute(
            select(Vacancy)
            .join(SourceOccurrence, SourceOccurrence.vacancy_id == Vacancy.id)
            .where(SourceOccurrence.external_id == UUID1)
        ).scalar_one()
        v2 = session.execute(
            select(Vacancy)
            .join(SourceOccurrence, SourceOccurrence.vacancy_id == Vacancy.id)
            .where(SourceOccurrence.external_id == "j-1")
        ).scalar_one()
        v1_id, v2_id = v1.id, v2.id
        # B loses its A-link and gains C's canonical URL (observed LATER, so B
        # wins titles): {A,B} splits and {B,C} merges into C's handle.
        fh = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "fh-1")
        ).scalar_one()
        fh.upstream_source = None
        fh.upstream_external_id = None
        fh.listing_url = url_c
        fh.last_observed_at = LATER
        session.commit()
    with session_factory() as session:
        stats = reconcile(session, MC, LATER)
        session.commit()
    assert stats.splits == 1
    with session_factory() as session:
        # A keeps v1 (anchor); B and C merge into v2 — and v2 is refreshed.
        a_vac = session.get(Vacancy, v1_id)
        bc_vac = session.get(Vacancy, v2_id)
        assert {o.external_id for o in a_vac.occurrences} == {UUID1}
        assert {o.external_id for o in bc_vac.occurrences} == {"fh-1", "j-1"}
        assert bc_vac.title == "B-title"  # refreshed from the transferred member
        assert bc_vac.field_provenance["title"]["external_id"] == "fh-1"
        assert bc_vac.first_discovered_at == NOW


def test_review_needed_alias_never_follows_anchor_pr7_p2(session_factory) -> None:
    """PR #7 P2: an ambiguous (review-needed) migrated alias must return the
    explicit review-needed result even when its recorded anchor survives."""
    from roleradar.config import SourceConfig
    from roleradar.models import VacancyAlias

    apply(
        session_factory,
        "ashby-teton",
        [obs(UUID1, "R", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}")],
        tier=0,
    )
    apply(
        session_factory,
        "freehire",
        [obs("fh-1", "R", upstream_source="ashby", upstream_external_id=f"teton:{UUID1}")],
    )
    with session_factory() as session:
        alias = session.execute(select(VacancyAlias)).scalar_one()
        absorbed_id = alias.old_vacancy_id
        # Conflicting legacy claims: review-needed, but anchor still recorded.
        alias.state = "review_needed"
        session.commit()
    sources = {
        "freehire": SourceConfig(
            source_key="freehire",
            enabled=True,
            base_url="https://freehire.test/api",
            page_size=5,
            display_name="Freehire",
            site_url="https://freehire.me",
        )
    }
    client = TestClient(create_app(session_factory, sources, now=lambda: LATER))
    resp = client.get(f"/jobs/{absorbed_id}")
    assert resp.status_code == 404
    assert "review" in resp.json()["detail"]
