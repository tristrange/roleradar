"""M04A identity tests (ADR 0006): registry-resolved posting keys through the
shared partition planner. Covers both arrival orders, replay/reconcile
idempotence, typed URL variants and malformed URLs, unrelated boards sharing
a post ID, mismatched claim/URL, unsupported aggregator claims, unregistered
namespaces, regional tenant separation, persisted-binding survival, and a
legacy-vs-new partition comparison with real overlap counts (zero false links).

Synthetic fixtures only; no network.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

from sqlalchemy import select

from roleradar.catalog.planner import plan_catalog, reconcile
from roleradar.catalog.service import apply_page
from roleradar.domain import ObservationPage, SourceObservation, WorkMode
from roleradar.models import MatchEdge, SourceOccurrence, Vacancy
from roleradar.registry import BoardRef
from tests.conftest import (
    GREENHOUSE_ACME_BOARD,
    LEVER_ACME_BOARD,
    LEVER_EU_ACME_BOARD,
    registry_boards,
    registry_mc,
)
from tests.legacy_planner_m03 import MatchingConfig as LegacyMC
from tests.legacy_planner_m03 import plan_catalog as legacy_plan_catalog

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 3, 15, 0, 0, tzinfo=UTC)
HOSTS = frozenset({"freehire.me", "jobicy.com", "himalayas.app", "jobs.ashbyhq.com"})

U1 = "11111111-1111-4111-8111-111111111111"
U2 = "22222222-2222-4222-8222-222222222222"
U9 = "99999999-9999-4999-8999-999999999999"

MC = registry_mc(hosts=HOSTS, boards=registry_boards(GREENHOUSE_ACME_BOARD))


def obs(external_id: str, title: str, **kwargs) -> SourceObservation:
    link = kwargs.pop("listing_url", f"https://ats.example.com/jobs/{external_id}")
    kwargs.setdefault("apply_url", link)
    return SourceObservation(external_id=external_id, title=title, listing_url=link, **kwargs)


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
        rows = session.execute(select(SourceOccurrence)).scalars().all()
        by_vac: dict[int, set[str]] = {}
        for o in rows:
            by_vac.setdefault(o.vacancy_id, set()).add(f"{o.source_key}:{o.external_id}")
        return sorted(frozenset(v) for v in by_vac.values())


def counts(session_factory) -> tuple[int, int, int]:
    from sqlalchemy import func

    with session_factory() as session:
        v = session.execute(select(func.count(Vacancy.id))).scalar_one()
        o = session.execute(select(func.count(SourceOccurrence.id))).scalar_one()
        m = session.execute(select(func.count(MatchEdge.id))).scalar_one()
        return v, o, m


# ---------------------------------------------------------------------------
# Supported evidence: both arrival orders, replay, reconcile idempotence
# ---------------------------------------------------------------------------


def test_freehire_ashby_match_both_orders_and_replay(session_factory) -> None:
    """The observed Freehire-Ashby match path (M02C) still works through the
    registry: upstream claim AND typed ATS URL corroborate the registered
    board, in either arrival order, and replay/reconcile is idempotent."""
    board = obs(U1, "ML Engineer", listing_url=f"https://jobs.ashbyhq.com/teton/{U1}")
    mirror_claim = obs(
        "fh-1",
        "ML Engineer (Freehire)",
        upstream_source="ashby",
        upstream_external_id=f"teton:{U1}",
        listing_url="https://freehire.me/api/v1/go/fh-1",
    )
    mirror_url = obs(
        "fh-2",
        "ML Engineer (Freehire URL)",
        listing_url=f"https://jobs.ashbyhq.com/teton/{U1}",
    )
    for order in (("ashby-teton", "freehire"), ("freehire", "ashby-teton")):
        with session_factory() as session:
            from sqlalchemy import text

            session.execute(
                text(
                    "TRUNCATE ingestion_runs, provider_requests, occurrence_removals, "
                    "match_edges, match_rejections, vacancy_aliases, board_coverage, "
                    "vacancy_closure_facts, source_policies, board_bindings, "
                    "source_occurrences, vacancies RESTART IDENTITY CASCADE"
                )
            )
            session.commit()
        rows = {"ashby-teton": [board], "freehire": [mirror_claim, mirror_url]}
        for source_key in order:
            apply(
                session_factory,
                source_key,
                rows[source_key],
                tier=0 if source_key.startswith("ashby") else 1,
            )
        v, o, m = counts(session_factory)
        assert (v, o, m) == (1, 3, 3)  # one group, clique of three edges
        with session_factory() as session:
            edges = session.execute(select(MatchEdge)).scalars().all()
            assert {e.rule for e in edges} == {"upstream_board_id"}
            assert {e.evidence["key_scope"] for e in edges} == {"ashby-teton"}
        # replay the same pages: nothing changes
        for source_key in order:
            apply(
                session_factory,
                source_key,
                rows[source_key],
                when=LATER,
                tier=0 if source_key.startswith("ashby") else 1,
            )
        assert counts(session_factory) == (1, 3, 3)
        with session_factory() as session:
            stats = reconcile(session, MC, LATER)
            session.commit()
        assert stats.merges == 0 and stats.splits == 0 and stats.occurrences_moved == 0


def test_typed_url_variants_merge_and_malformed_do_not(session_factory) -> None:
    apply(
        session_factory,
        "ashby-teton",
        [obs(U1, "R", listing_url=f"https://jobs.ashbyhq.com/teton/{U1}")],
        tier=0,
    )
    # tracking query and the evidenced /apply variant canonicalize to the same posting
    apply(
        session_factory,
        "freehire",
        [obs("fh-q", "R", listing_url=f"https://jobs.ashbyhq.com/teton/{U1}?utm_source=mail")],
    )
    apply(
        session_factory,
        "jobicy",
        [
            obs(
                "j-a",
                "R",
                listing_url=f"https://jobs.ashbyhq.com/teton/{U1}/apply",
                work_mode=WorkMode.REMOTE,
            )
        ],
    )
    assert counts(session_factory) == (1, 3, 3)
    # malformed / no-ID / wrong-shape variants assert nothing
    for i, bad in enumerate(
        [
            f"https://jobs.ashbyhq.com/teton/{U1}/",  # trailing slash
            f"https://jobs.ashbyhq.com/teton/{U1}/apply/x",  # extra segment
            f"https://jobs.ashbyhq.com:8443/teton/{U1}",  # port
            f"https://user@jobs.ashbyhq.com/teton/{U1}",  # credentials
            f"http://jobs.ashbyhq.com/teton/{U1}",  # not https
            f"https://www.jobs.ashbyhq.com/teton/{U1}",  # subdomain
            "https://jobs.ashbyhq.com/teton",  # no ID
            f"https://jobs.ashbyhq.com/teton/{U1[:-1]}x",  # bad ID charset
        ]
    ):
        apply(
            session_factory,
            "jobicy",
            [obs(f"bad-{i}", "R", listing_url=bad, work_mode=WorkMode.REMOTE)],
        )
    v, o, m = counts(session_factory)
    assert (v, o, m) == (9, 11, 3)  # the 8 malformed rows stay singletons


def test_unrelated_board_sharing_post_id_never_merges(session_factory) -> None:
    apply(
        session_factory,
        "ashby-teton",
        [obs(U1, "R", listing_url=f"https://jobs.ashbyhq.com/teton/{U1}")],
        tier=0,
    )
    apply(
        session_factory,
        "ashby-pandektes",
        [obs(U1, "R", listing_url=f"https://jobs.ashbyhq.com/pandektes/{U1}")],
        tier=0,
    )
    assert counts(session_factory) == (2, 2, 0)


def test_mismatched_claim_and_url_abstains(session_factory) -> None:
    # claim says teton:U1, URL says pandektes:U1 -> contradictory strong keys
    apply(
        session_factory,
        "ashby-teton",
        [obs(U1, "R", listing_url=f"https://jobs.ashbyhq.com/teton/{U1}")],
        tier=0,
    )
    apply(
        session_factory,
        "ashby-pandektes",
        [obs(U1, "R", listing_url=f"https://jobs.ashbyhq.com/pandektes/{U1}")],
        tier=0,
    )
    apply(
        session_factory,
        "freehire",
        [
            obs(
                "fh-1",
                "R",
                upstream_source="ashby",
                upstream_external_id=f"teton:{U1}",
                listing_url=f"https://jobs.ashbyhq.com/pandektes/{U1}",
            )
        ],
    )
    v, o, m = counts(session_factory)
    assert (v, o, m) == (3, 3, 0)  # the mirror abstains, no links at all
    with session_factory() as session:
        plan = plan_catalog(session, MC)
        abstained = [g for g in plan.groups if g.abstained]
        # the whole component abstains: one abstained group per member
        assert len(abstained) == 3 and all(g.reason == "incompatible_keys" for g in abstained)


def test_unregistered_namespace_and_claims_assert_no_identity(session_factory) -> None:
    # A similar-looking UNREGISTERED source key asserts no board identity.
    apply(
        session_factory,
        "ashby-rogue",
        [obs(U1, "R", listing_url=f"https://jobs.ashbyhq.com/rogue/{U1}")],
        tier=0,
    )
    apply(
        session_factory,
        "ashby-teton",
        [obs(U1, "R", listing_url=f"https://jobs.ashbyhq.com/teton/{U1}")],
        tier=0,
    )
    assert counts(session_factory) == (2, 2, 0)
    # an upstream claim for an unregistered tenant resolves to nothing
    apply(
        session_factory,
        "freehire",
        [obs("fh-1", "R", upstream_source="ashby", upstream_external_id=f"rogue:{U1}")],
    )
    assert counts(session_factory) == (3, 3, 0)
    # Greenhouse/Lever upstream claims have no decoder and stay inert.
    apply(
        session_factory,
        "freehire",
        [obs("fh-2", "R", upstream_source="greenhouse", upstream_external_id="acme:42")],
    )
    apply(
        session_factory,
        "freehire",
        [obs("fh-3", "R", upstream_source="lever", upstream_external_id=f"acme:{U1}")],
    )
    apply(
        session_factory,
        "jobicy",
        [
            obs(
                "j-1",
                "R",
                listing_url="https://boards.greenhouse.io/acme/jobs/42",
                work_mode=WorkMode.REMOTE,
            )
        ],
    )
    # j-1 DOES resolve (greenhouse-acme is registered); the claims do not link anything.
    v, o, m = counts(session_factory)
    assert (v, o, m) == (6, 6, 0)


def test_regionless_lever_claim_is_ambiguous_with_two_regions(session_factory) -> None:
    # Same tenant string in global and EU: never merged automatically, and a
    # regionless upstream claim is ambiguous (stays inspection evidence).
    mc = registry_mc(
        hosts=HOSTS,
        boards=registry_boards(LEVER_ACME_BOARD, LEVER_EU_ACME_BOARD),
        decoders=("freehire:lever",),
    )
    apply(
        session_factory,
        "lever-acme",
        [obs(U1, "R", listing_url=f"https://jobs.lever.co/acme/{U1}")],
        tier=0,
        mc=mc,
    )
    apply(
        session_factory,
        "lever-eu-acme",
        [obs(U1, "R", listing_url=f"https://jobs.eu.lever.co/acme/{U1}")],
        tier=0,
        mc=mc,
    )
    # regionless claim: two candidate boards -> unresolved
    apply(
        session_factory,
        "freehire",
        [obs("fh-1", "R", upstream_source="lever", upstream_external_id=f"acme:{U1}")],
        mc=mc,
    )
    assert counts(session_factory) == (3, 3, 0)
    # but the typed URLs resolve to their exact region board
    apply(
        session_factory,
        "jobicy",
        [
            obs(
                "j-1",
                "R",
                listing_url=f"https://jobs.eu.lever.co/acme/{U1}",
                work_mode=WorkMode.REMOTE,
            )
        ],
        mc=mc,
    )
    v, o, m = counts(session_factory)
    assert (v, o, m) == (3, 4, 1)  # j-1 joined lever-eu-acme only
    parts = partition(session_factory)
    assert frozenset({"lever-eu-acme:" + U1, "jobicy:j-1"}) in parts
    assert frozenset({"lever-acme:" + U1}) in parts


def test_two_brands_one_employer_never_merge(session_factory) -> None:
    # Two boards of the same employer (different tenants) sharing a post ID
    # and even a title never merge.
    from roleradar.registry import BoardRef

    brand_b = BoardRef(
        namespace="ashby-teton-labs",
        employer_key="teton-ai",
        vendor="ashby",
        endpoint_family="posting-api",
        region="global",
        tenant="teton-labs",
    )
    mc = registry_mc(hosts=HOSTS, boards=registry_boards(brand_b))
    apply(
        session_factory,
        "ashby-teton",
        [obs(U1, "R", listing_url=f"https://jobs.ashbyhq.com/teton/{U1}")],
        tier=0,
        mc=mc,
    )
    apply(
        session_factory,
        "ashby-teton-labs",
        [obs(U1, "R", listing_url=f"https://jobs.ashbyhq.com/teton-labs/{U1}")],
        tier=0,
        mc=mc,
    )
    assert counts(session_factory) == (2, 2, 0)


def test_misleading_namespace_resolves_through_registry(session_factory) -> None:
    # A board whose namespace does not parse as <vendor>-<tenant> still
    # resolves (registry lookup by namespace, not by key prefix).
    weird = BoardRef(
        namespace="acme-main-board",
        employer_key="acme",
        vendor="ashby",
        endpoint_family="posting-api",
        region="global",
        tenant="acme",
    )
    mc = registry_mc(hosts=HOSTS, boards=(weird,))
    apply(
        session_factory,
        "acme-main-board",
        [obs(U1, "R", listing_url=f"https://jobs.ashbyhq.com/acme/{U1}")],
        tier=0,
        mc=mc,
    )
    apply(
        session_factory,
        "freehire",
        [obs("fh-1", "R", listing_url=f"https://jobs.ashbyhq.com/acme/{U1}")],
        mc=mc,
    )
    apply(
        session_factory,
        "freehire",
        [obs("fh-2", "R", upstream_source="ashby", upstream_external_id=f"acme:{U1}")],
        mc=mc,
    )
    v, o, m = counts(session_factory)
    assert (v, o, m) == (1, 3, 3)
    with session_factory() as session:
        edges = session.execute(select(MatchEdge)).scalars().all()
        assert {e.evidence["key_scope"] for e in edges} == {"acme-main-board"}


def test_persisted_binding_survives_config_removal(session_factory) -> None:
    """Turning off / removing a board's fetch config preserves its lawful match
    evidence: the durable binding keeps resolving the namespace."""
    from roleradar.registry import sync_board_bindings

    with session_factory() as session:
        sync_board_bindings(session, MC.boards, NOW)
        session.commit()
    apply(
        session_factory,
        "ashby-teton",
        [obs(U1, "R", listing_url=f"https://jobs.ashbyhq.com/teton/{U1}")],
        tier=0,
    )
    apply(
        session_factory,
        "freehire",
        [obs("fh-1", "R", upstream_source="ashby", upstream_external_id=f"teton:{U1}")],
    )
    assert counts(session_factory) == (1, 2, 1)
    # Config now has NO boards (removed): the persisted binding still resolves.
    empty_mc = registry_mc(hosts=HOSTS, boards=(), decoders=("freehire:ashby",))
    apply(
        session_factory,
        "jobicy",
        [
            obs(
                "j-1",
                "R",
                listing_url=f"https://jobs.ashbyhq.com/teton/{U1}",
                work_mode=WorkMode.REMOTE,
            )
        ],
        mc=empty_mc,
    )
    v, o, m = counts(session_factory)
    assert (v, o, m) == (1, 3, 3)  # j-1 joined through the persisted binding


def test_rejected_edge_replay_and_old_handle_resolution(session_factory) -> None:
    apply(
        session_factory,
        "ashby-teton",
        [obs(U1, "R", listing_url=f"https://jobs.ashbyhq.com/teton/{U1}")],
        tier=0,
    )
    apply(
        session_factory,
        "freehire",
        [obs("fh-1", "R", upstream_source="ashby", upstream_external_id=f"teton:{U1}")],
    )
    assert counts(session_factory) == (1, 2, 1)
    with session_factory() as session:
        edge = session.execute(select(MatchEdge)).scalar_one()
        handle = edge.vacancy_id
        from roleradar.catalog.planner import reverse_edge

        reverse_edge(session, edge.id, MC, LATER)
        session.commit()
    assert counts(session_factory) == (2, 2, 0)
    # replay both pages: the durable rejection blocks re-application
    apply(
        session_factory,
        "ashby-teton",
        [obs(U1, "R", listing_url=f"https://jobs.ashbyhq.com/teton/{U1}")],
        when=LATER,
        tier=0,
    )
    apply(
        session_factory,
        "freehire",
        [obs("fh-1", "R", upstream_source="ashby", upstream_external_id=f"teton:{U1}")],
        when=LATER,
    )
    assert counts(session_factory) == (2, 2, 0)
    # old handle stays resolvable through the alias
    with session_factory() as session:
        from roleradar.models import VacancyAlias

        # old-handle resolution: the pre-merge handle survives the split
        # (restored as the split branch), and any absorbed alias resolves.
        assert session.get(Vacancy, handle) is not None
        aliases = session.execute(select(VacancyAlias)).scalars().all()
        for a in aliases:
            assert session.get(Vacancy, a.old_vacancy_id) is not None or a.current_vacancy_id


# ---------------------------------------------------------------------------
# Legacy (M03A) vs M04A partition comparison on a representative synthetic set
# ---------------------------------------------------------------------------


def _legacy_mc() -> LegacyMC:
    return LegacyMC(
        provider_hosts=HOSTS,
        ats_rules=(
            (
                "ashby",
                "jobs.ashbyhq.com",
                re.compile(
                    r"^https://jobs\.ashbyhq\.com/(?P<tenant>[^/]+)/(?P<id>[0-9a-fA-F-]{36})$"
                ),
            ),
        ),
    )


def test_legacy_vs_new_partition_comparison(session_factory) -> None:
    """Dry-run comparison on a representative synthetic set: the supported
    evidence produces identical links; only unsupported claims (unverified
    aggregator contract, unregistered ATS tenant) stop linking. Zero false
    automatic links in the new planner. Counts are reported, not just asserted.
    """
    mc = registry_mc(hosts=HOSTS, boards=registry_boards(GREENHOUSE_ACME_BOARD))
    rows: list[tuple[str, SourceObservation, int]] = [
        ("ashby-teton", obs(U1, "Board", listing_url=f"https://jobs.ashbyhq.com/teton/{U1}"), 0),
        (
            "ashby-pandektes",
            obs(U1, "Board B", listing_url=f"https://jobs.ashbyhq.com/pandektes/{U1}"),
            0,
        ),
        (
            "freehire",
            obs(
                "fh-1", "Mirror claim", upstream_source="ashby", upstream_external_id=f"teton:{U1}"
            ),
            1,
        ),
        (
            "freehire",
            obs("fh-2", "Mirror URL", listing_url=f"https://jobs.ashbyhq.com/teton/{U1}"),
            1,
        ),
        (
            "jobicy",
            obs(
                "j-1",
                "GH registered",
                listing_url="https://boards.greenhouse.io/acme/jobs/42",
                work_mode=WorkMode.REMOTE,
            ),
            1,
        ),
        (
            "freehire",
            obs(
                "fh-3", "GH registered URL", listing_url="https://boards.greenhouse.io/acme/jobs/42"
            ),
            1,
        ),
        # unregistered greenhouse tenant: legacy canonical-fallback merges these
        (
            "jobicy",
            obs(
                "j-2",
                "Ghost A",
                listing_url="https://boards.greenhouse.io/ghost/jobs/7",
                work_mode=WorkMode.REMOTE,
            ),
            1,
        ),
        (
            "freehire",
            obs("fh-4", "Ghost B", listing_url="https://boards.greenhouse.io/ghost/jobs/7"),
            1,
        ),
        # unsupported upstream claims (no decoder / unregistered tenant)
        (
            "freehire",
            obs("fh-5", "Rogue claim", upstream_source="ashby", upstream_external_id=f"rogue:{U9}"),
            1,
        ),
        (
            "freehire",
            obs("fh-6", "Lever claim", upstream_source="lever", upstream_external_id=f"acme:{U9}"),
            1,
        ),
        # careersdenmark's ashby claim has NO verified decoder: legacy merged it
        (
            "careersdenmark",
            obs("c-1", "CD claim", upstream_source="ashby", upstream_external_id=f"teton:{U1}"),
            1,
        ),
    ]
    for source_key, observation, tier in rows:
        apply(session_factory, source_key, [observation], tier=tier, mc=mc)

    new_groups = partition(session_factory)
    with session_factory() as session:
        legacy_plan = legacy_plan_catalog(session, _legacy_mc())
    legacy_groups = sorted(frozenset(str(m) for m in g.members) for g in legacy_plan.groups)

    # --- reported overlap counts ---
    legacy_multi = [g for g in legacy_groups if len(g) > 1]
    new_multi = [g for g in new_groups if len(g) > 1]
    legacy_edges = sum(len(g) * (len(g) - 1) // 2 for g in legacy_multi)
    new_edges = sum(len(g) * (len(g) - 1) // 2 for g in new_multi)
    print(
        f"\nlegacy groups={len(legacy_groups)} multi={len(legacy_multi)} edges={legacy_edges}; "
        f"new groups={len(new_groups)} multi={len(new_multi)} edges={new_edges}"
    )

    # supported groups are identical: {ashby-teton:U1, fh-1, fh-2} and {j-1, fh-3}
    assert frozenset({f"ashby-teton:{U1}", "freehire:fh-1", "freehire:fh-2"}) in new_groups
    assert frozenset({"jobicy:j-1", "freehire:fh-3"}) in new_groups
    assert frozenset({f"ashby-pandektes:{U1}"}) in new_groups
    # unsupported: legacy merged {j-2, fh-4} (unregistered tenant URL) and
    # {c-1 with the teton group} (unverified aggregator claim); new refuses both.
    assert frozenset({"jobicy:j-2", "freehire:fh-4"}) in legacy_groups
    assert frozenset({"jobicy:j-2", "freehire:fh-4"}) not in new_groups
    legacy_teton = next(g for g in legacy_groups if f"ashby-teton:{U1}" in g)
    assert "careersdenmark:c-1" in legacy_teton  # legacy linked the unverified claim
    new_teton = next(g for g in new_groups if f"ashby-teton:{U1}" in g)
    assert "careersdenmark:c-1" not in new_teton
    # zero false links: every new multi-member group is a subset of a legacy one
    for g in new_multi:
        assert any(g <= lg for lg in legacy_groups), f"new false link: {g}"
    # every supported legacy link survives: each legacy multi group minus the
    # unsupported members is contained in one new group
    for lg in legacy_multi:
        supported = lg - {"careersdenmark:c-1", "jobicy:j-2", "freehire:fh-4"}
        if supported:
            assert any(supported <= ng for ng in new_groups), f"supported link lost: {lg}"
    # exact counts: legacy 6 groups / 8 clique edges (teton group of 4 = 6
    # edges, greenhouse pair = 1, ghost pair = 1); new 8 groups / 4 edges.
    assert (len(legacy_groups), legacy_edges) == (6, 8)
    assert (len(new_groups), new_edges) == (8, 4)
