"""M03A follow-up regression tests (M03B brief section 3).

1. `_allocate_handle()` must not restore an alias marked `review_needed` —
   the restoration query now explicitly excludes non-resolvable states.
2. A split whose original anchor has disappeared keeps the original handle as
   an unresolved content-free reference when the surviving groups cannot be
   disambiguated.
3. Stored match evidence is refreshed when endpoints and rule remain
   unchanged but the underlying evidence changes.
4. Retention obligations remain enforceable when a source is removed from
   configuration, not merely disabled (covered together with read-time
   visibility in tests/test_m03b_api.py, erasure test).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from roleradar.catalog.planner import (
    OccKey,
    reconcile,
    reject_pair,
)
from roleradar.catalog.retention import purge_occurrences
from roleradar.catalog.service import apply_page
from roleradar.domain import ObservationPage, SourceObservation
from roleradar.models import (
    MatchEdge,
    SourceOccurrence,
    Vacancy,
    VacancyAlias,
    VacancyState,
)
from tests.conftest import GREENHOUSE_ACME_BOARD, make_source_config, registry_boards, registry_mc

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
UUID1 = "11111111-1111-4111-8111-111111111111"
MC = registry_mc(
    boards=registry_boards(GREENHOUSE_ACME_BOARD),
    canonical=(re.compile(r"^https://acme-careers\.example\.com/jobs/\d+$"),),
)


def seed(session_factory: sessionmaker, source_key: str, observations, tier: int = 1) -> None:
    with session_factory() as session:
        apply_page(
            session,
            source_key,
            ObservationPage(observations=list(observations)),
            NOW,
            source_tier=tier,
            matching=MC,
        )
        session.commit()


def occ(external_id: str, title: str, **kwargs) -> SourceObservation:
    return SourceObservation(external_id=external_id, title=title, **kwargs)


def ashby_sources() -> dict[str, object]:
    from roleradar.config import SourceConfig

    return {
        "ashby-teton": SourceConfig(
            source_key="ashby-teton",
            enabled=True,
            base_url="https://ashby.test/posting-api/job-board",
            page_size=100,
            display_name="Ashby — Teton",
            site_url="https://jobs.ashbyhq.com/teton",
            kind="ashby",
            adapter={"board": "teton"},
            authority_tier=0,
        ),
        "freehire": make_source_config("freehire"),
    }


def test_allocate_handle_does_not_restore_review_needed_alias(
    session_factory: sessionmaker,
) -> None:
    # Group {ashby A, freehire mirror B} merges; the absorbed freehire handle
    # becomes a resolvable alias anchored at B.
    seed(
        session_factory,
        "ashby-teton",
        [occ(UUID1, "Board Role", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}")],
        tier=0,
    )
    seed(
        session_factory,
        "freehire",
        [
            occ(
                "fh-1",
                "Mirror Role",
                upstream_source="ashby",
                upstream_external_id=f"teton:{UUID1}",
            )
        ],
    )
    with session_factory() as session:
        aliases = session.execute(select(VacancyAlias)).scalars().all()
        assert len(aliases) == 1
        alias = aliases[0]
        assert alias.state == "resolvable"
        old_id = alias.old_vacancy_id
        # The absorbed handle is now ambiguous: review-needed.
        alias.state = "review_needed"
        session.commit()

    # Split the group by rejecting the pair: the freehire singleton must NOT
    # restore the review-needed alias; it gets a fresh handle instead.
    with session_factory() as session:
        reject_pair(
            session,
            OccKey("ashby-teton", UUID1),
            OccKey("freehire", "fh-1"),
            MC,
            NOW,
        )
        session.commit()
    with session_factory() as session:
        alias = session.get(VacancyAlias, old_id)
        assert alias is not None and alias.state == "review_needed"  # not consumed
        fh_occ = session.execute(
            select(SourceOccurrence).where(
                SourceOccurrence.source_key == "freehire",
                SourceOccurrence.external_id == "fh-1",
            )
        ).scalar_one()
        # The split-off occurrence got a NEW handle, not the review-needed one.
        assert fh_occ.vacancy_id != old_id
        new_vac = session.get(Vacancy, fh_occ.vacancy_id)
        assert new_vac is not None and new_vac.state == VacancyState.ACTIVE


def test_split_with_disappeared_anchor_keeps_original_handle_unresolved(
    session_factory: sessionmaker,
) -> None:
    # Group {A (anchor), B, C}: B and C both claim the same upstream board
    # posting as A, so all three merge; A is the anchor.
    seed(
        session_factory,
        "ashby-teton",
        [occ(UUID1, "Anchored Role", listing_url=f"https://jobs.ashbyhq.com/teton/{UUID1}")],
        tier=0,
    )
    seed(
        session_factory,
        "freehire",
        [
            occ("fh-b", "Mirror B", upstream_source="ashby", upstream_external_id=f"teton:{UUID1}"),
            occ("fh-c", "Mirror C", upstream_source="ashby", upstream_external_id=f"teton:{UUID1}"),
        ],
    )
    with session_factory() as session:
        vac = session.execute(select(Vacancy)).scalars().all()
        assert len(vac) == 1
        original_id = vac[0].id
        assert vac[0].anchor_occurrence_id is not None

    # The anchor's occurrence is removed (erasure): the handle's anchor is
    # gone, the remaining group {B, C} is still intact.
    with session_factory() as session:
        purge_occurrences(session, "ashby-teton", "provider_closed", NOW, matching=MC)
        session.commit()
    with session_factory() as session:
        vac = session.get(Vacancy, original_id)
        assert vac is not None  # handle survives, anchor gone
        assert vac.anchor_occurrence_id is None
        assert len(vac.occurrences) == 2

    # Now the surviving groups cannot be disambiguated (B-C rejected): the
    # original handle must stay as a content-free unresolved reference.
    with session_factory() as session:
        reject_pair(session, OccKey("freehire", "fh-b"), OccKey("freehire", "fh-c"), MC, NOW)
        session.commit()
    with session_factory() as session:
        original = session.get(Vacancy, original_id)
        assert original is not None
        assert original.state == VacancyState.CONTENT_FREE
        assert original.title is None
        occs = session.execute(select(SourceOccurrence)).scalars().all()
        assert len(occs) == 2
        vac_ids = {o.vacancy_id for o in occs}
        # The two survivors are in two distinct NEW handles; the original
        # handle is not reused for either branch.
        assert original_id not in vac_ids
        assert len(vac_ids) == 2


def test_match_evidence_refreshes_when_underlying_evidence_changes(
    session_factory: sessionmaker,
) -> None:
    # Two freehire occurrences linked by an identical canonical listing URL.
    url_v1 = "https://acme-careers.example.com/jobs/111"
    url_v2 = "https://acme-careers.example.com/jobs/222"
    seed(
        session_factory,
        "freehire",
        [
            occ("fh-1", "Role One", listing_url=url_v1, apply_url=url_v1),
            occ("fh-2", "Role Two", listing_url=url_v1, apply_url=url_v1),
        ],
    )
    with session_factory() as session:
        edges = session.execute(select(MatchEdge)).scalars().all()
        assert len(edges) == 1
        assert edges[0].rule == "canonical_listing_url"
        assert edges[0].evidence["url"] == url_v1
        group_id = edges[0].vacancy_id

    # Both listing URLs change (same endpoints, same rule, new evidence).
    with session_factory() as session:
        for ext in ("fh-1", "fh-2"):
            o = session.execute(
                select(SourceOccurrence).where(SourceOccurrence.external_id == ext)
            ).scalar_one()
            o.listing_url = url_v2
            o.apply_url = url_v2
        session.commit()
    with session_factory() as session:
        stats = reconcile(session, MC, NOW)
        session.commit()
    assert stats.merges == 0 and stats.splits == 0  # membership unchanged
    with session_factory() as session:
        edges = session.execute(select(MatchEdge)).scalars().all()
        assert len(edges) == 1
        assert edges[0].vacancy_id == group_id
        assert edges[0].rule == "canonical_listing_url"
        # The stored evidence payload was refreshed to the new URL.
        assert edges[0].evidence["url"] == url_v2
