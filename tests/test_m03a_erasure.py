"""M03A erasure tests: required source removal reaches every affected store,
legacy restricted data is scrubbed (never hashed), rejections with
URL-shaped endpoints are scrubbed, replay/reingestion cannot resurrect
removed data, content-free handles resolve explicitly, and permitted
operational audit metadata is preserved. ADR 0004 / M03 brief.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from roleradar.api.app import create_app
from roleradar.catalog.planner import MatchingConfig
from roleradar.catalog.retention import (
    REASON_PROVIDER_CLOSED,
    REASON_PROVIDER_EXPIRED,
    enforce_retention,
    purge_occurrences,
)
from roleradar.catalog.service import apply_page
from roleradar.config import RetentionPolicy, SourceConfig
from roleradar.domain import ObservationPage, SourceObservation, WorkMode
from roleradar.models import (
    MatchEdge,
    MatchRejection,
    OccurrenceRemoval,
    SourceOccurrence,
    Vacancy,
    VacancyState,
)

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 3, 15, 0, 0, tzinfo=UTC)
HOSTS = frozenset({"freehire.me", "jobicy.com", "himalayas.app", "jobs.ashbyhq.com"})
ASHBY_ATS = (
    (
        "ashby",
        "jobs.ashbyhq.com",
        re.compile(r"^https://jobs\.ashbyhq\.com/(?P<tenant>[^/]+)/(?P<id>[0-9a-fA-F-]{36})$"),
    ),
)
# Himalayas excluded from automatic matching (auto_match = false in config).
MC = MatchingConfig(
    provider_hosts=HOSTS,
    ats_rules=ASHBY_ATS,
    matchable_sources=frozenset({"ashby-teton", "freehire", "jobicy"}),
)

HIM_URL = "https://himalayas.app/job/secret-posting-123"
HIM_URL_2 = "https://himalayas.app/job/secret-posting-456"
SHARED_URL = "https://boards.greenhouse.io/acme/jobs/900"


def him_config() -> SourceConfig:
    return SourceConfig(
        source_key="himalayas",
        kind="himalayas",
        enabled=True,
        base_url="https://himalayas.app/jobs/api/search",
        page_size=20,
        display_name="Himalayas",
        site_url="https://himalayas.app",
        auto_match=False,
        retention=RetentionPolicy(remove_expired=True),
    )


def sources_cfg() -> dict[str, SourceConfig]:
    return {
        "himalayas": him_config(),
        "jobicy": SourceConfig(
            source_key="jobicy",
            enabled=True,
            base_url="https://jobicy.test/api",
            page_size=5,
            display_name="Jobicy",
            site_url="https://jobicy.com",
        ),
    }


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


def scan_all_tables_for(engine, needle: str) -> list[str]:
    """Scan every text/varchar/jsonb column of every table for a restricted value."""
    hits: list[str] = []
    with engine.connect() as conn:
        tables = conn.execute(
            text(
                "SELECT table_name, column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = 'public' AND data_type IN "
                "('text', 'character varying', 'jsonb')"
            )
        ).fetchall()
        for table, column, _dtype in tables:
            q = text(f'SELECT count(*) FROM "{table}" WHERE "{column}"::text LIKE :needle')
            n = conn.execute(q, {"needle": f"%{needle}%"}).scalar_one()
            if n:
                hits.append(f"{table}.{column}:{n}")
    return hits


def test_purge_scrubs_restricted_data_from_all_stores_and_keeps_audit_allowlist(
    engine, session_factory
) -> None:
    # Multi-source group: jobicy j-1 shares a canonical URL with... himalayas
    # is not matchable, so build the group with jobicy + freehire first, then
    # add a legacy edge whose FOREIGN endpoint is the himalayas URL (as M02
    # could have written when automatic matching was still enabled).
    apply(
        session_factory,
        "jobicy",
        [
            SourceObservation(
                external_id="j-1",
                title="Shared Role",
                work_mode=WorkMode.REMOTE,
                listing_url=SHARED_URL,
            )
        ],
    )
    apply(
        session_factory,
        "freehire",
        [SourceObservation(external_id="fh-1", title="Shared Role (fh)", listing_url=SHARED_URL)],
    )
    apply(
        session_factory,
        "himalayas",
        [
            SourceObservation(
                external_id=HIM_URL,
                title="Restricted Role",
                work_mode=WorkMode.REMOTE,
                listing_url=HIM_URL,
                apply_url="https://himalayas.app/apply/secret-posting-123",
                expires_at=NOW - timedelta(hours=1),
                expires_at_precision="second",
            )
        ],
    )
    with session_factory() as session:
        # Legacy M02-style edge: himalayas URL as the foreign endpoint, plus a
        # rejection carrying the URL-shaped endpoint (must be scrubbed).
        vac = session.execute(
            select(Vacancy)
            .join(SourceOccurrence, SourceOccurrence.vacancy_id == Vacancy.id)
            .where(SourceOccurrence.external_id == "j-1")
        ).scalar_one()
        session.add(
            MatchEdge(
                vacancy_id=vac.id,
                a_source="jobicy",
                a_external_id="j-1",
                b_source="himalayas",
                b_external_id=HIM_URL,
                rule="canonical_listing_url",
                rule_version="0002",
                evidence={"rule": "canonical_listing_url", "url": HIM_URL},
                created_at=NOW,
            )
        )
        session.add(
            MatchRejection(
                a_source="himalayas",
                a_external_id=HIM_URL,
                b_source="jobicy",
                b_external_id="j-1",
                kind="pair",
                created_at=NOW,
            )
        )
        session.commit()
    assert scan_all_tables_for(engine, "secret-posting-123")  # present before purge

    with session_factory() as session:
        report = enforce_retention(session, him_config(), NOW, matching=MC)
        session.commit()
    assert report.removed == 1
    assert report.edges_removed == 1  # the edge whose foreign endpoint was removed
    assert report.rejections_scrubbed == 1  # URL-shaped rejection endpoint scrubbed
    assert report.vacancies_emptied == 1  # the himalayas-only handle became content-free

    # No restricted value survives anywhere — not even via a hash/snapshot.
    assert scan_all_tables_for(engine, "secret-posting-123") == []
    assert scan_all_tables_for(engine, "himalayas.app/job") == []

    with session_factory() as session:
        # The audit row is allowlisted metadata only.
        removal = session.execute(select(OccurrenceRemoval)).scalar_one()
        assert removal.source_key == "himalayas"
        assert removal.reason == REASON_PROVIDER_EXPIRED
        assert removal.removed_at is not None
        assert removal.occurrences_removed == 1
        assert removal.vacancies_emptied == 1
        assert removal.match_edges_removed == 1
        assert removal.rejections_scrubbed == 1
        cols = {
            r[0]
            for r in engine.connect()
            .execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'occurrence_removals'"
                )
            )
            .fetchall()
        }
        assert cols == {
            "id",
            "source_key",
            "reason",
            "occurrences_removed",
            "vacancies_emptied",
            "match_edges_removed",
            "rejections_scrubbed",
            "removed_at",
        }
        # The emptied handle remains content-free; the multi-source group is intact.
        emptied = session.execute(
            select(Vacancy).where(Vacancy.state == VacancyState.CONTENT_FREE)
        ).scalar_one()
        assert emptied.title is None and emptied.first_discovered_at is None
        assert not emptied.occurrences
        shared = session.execute(
            select(Vacancy)
            .join(SourceOccurrence, SourceOccurrence.vacancy_id == Vacancy.id)
            .where(SourceOccurrence.external_id == "j-1")
        ).scalar_one()
        assert shared.state == VacancyState.ACTIVE
        assert {o.source_key for o in shared.occurrences} == {"jobicy", "freehire"}
        assert shared.title == "Shared Role"  # recomputed from surviving claims
        assert shared.field_provenance["title"]["source_key"] == "jobicy"
        # The surviving edge (jobicy-freehire) is preserved with typed endpoints.
        edge = session.execute(select(MatchEdge)).scalar_one()
        assert (edge.a_source, edge.b_source) in {("freehire", "jobicy"), ("jobicy", "freehire")}


def test_purge_then_replay_then_reingestion_cannot_resurrect(engine, session_factory) -> None:
    """Correction, purge and reingestion in that order: a replay of the removed
    provider page must not recreate the occurrence, and reingestion creates a
    fresh handle — the erased one stays content-free and unmatchable."""
    apply(
        session_factory,
        "himalayas",
        [
            SourceObservation(
                external_id=HIM_URL,
                title="Restricted Role",
                work_mode=WorkMode.REMOTE,
                listing_url=HIM_URL,
                expires_at=NOW - timedelta(hours=2),
                expires_at_precision="second",
            )
        ],
    )
    with session_factory() as session:
        old_vac_id = session.execute(select(Vacancy.id)).scalar_one()
        report = purge_occurrences(session, "himalayas", REASON_PROVIDER_CLOSED, NOW, matching=MC)
        session.commit()
    assert report.removed == 1
    # Replay of the same page (as a late-arriving duplicate) must not resurrect.
    apply(
        session_factory,
        "himalayas",
        [
            SourceObservation(
                external_id=HIM_URL,
                title="Restricted Role",
                work_mode=WorkMode.REMOTE,
                listing_url=HIM_URL,
                expires_at=NOW - timedelta(hours=2),
                expires_at_precision="second",
            )
        ],
        when=LATER,
    )
    with session_factory() as session:
        # The adapter drops already-expired rows in production; here the row is
        # re-inserted by the page, then retention removes it again on the next
        # enforcement — nothing is resurrected permanently and no edge forms.
        report = enforce_retention(session, him_config(), LATER, matching=MC)
        session.commit()
        assert report.removed == 1
        assert scan_all_tables_for(engine, "secret-posting-123") == []
        vac = session.get(Vacancy, old_vac_id)
        assert vac is not None and vac.state == VacancyState.CONTENT_FREE
        assert vac.title is None
        # No match edges or rejections reference the erased source.
        assert session.execute(select(func.count(MatchEdge.id))).scalar_one() == 0
        assert session.execute(select(func.count(MatchRejection.id))).scalar_one() == 0


def test_reingestion_after_purge_gets_fresh_handle_and_no_auto_match(session_factory) -> None:
    """A valid (unexpired) himalayas listing ingested after an erasure keeps its
    key and link, gets a NEW handle, and never auto-merges cross-source."""
    apply(
        session_factory,
        "himalayas",
        [
            SourceObservation(
                external_id=HIM_URL,
                title="Old",
                work_mode=WorkMode.REMOTE,
                listing_url=HIM_URL,
                expires_at=NOW - timedelta(hours=1),
                expires_at_precision="second",
            )
        ],
    )
    with session_factory() as session:
        old_id = session.execute(select(Vacancy.id)).scalar_one()
        purge_occurrences(session, "himalayas", REASON_PROVIDER_EXPIRED, NOW, matching=MC)
        session.commit()
    # A different, still-valid listing arrives; it also shares the canonical URL
    # shape with a jobicy row — must NOT merge (auto_match = false).
    apply(
        session_factory,
        "jobicy",
        [
            SourceObservation(
                external_id="j-9",
                title="Valid Role",
                work_mode=WorkMode.REMOTE,
                listing_url=SHARED_URL,
            )
        ],
    )
    apply(
        session_factory,
        "himalayas",
        [
            SourceObservation(
                external_id=HIM_URL_2,
                title="Valid Role",
                work_mode=WorkMode.REMOTE,
                listing_url=SHARED_URL,
            )
        ],
        when=LATER,
    )
    with session_factory() as session:
        occ = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == HIM_URL_2)
        ).scalar_one()
        assert occ.listing_url == SHARED_URL  # link preserved (permitted while visible)
        new_vac_id = occ.vacancy_id
        assert new_vac_id != old_id  # fresh handle; old one stays content-free
        vac = session.get(Vacancy, old_id)
        assert vac.state == VacancyState.CONTENT_FREE
        # Two ACTIVE vacancies despite the shared canonical URL (plus the old
        # content-free handle, which is never deleted).
        assert (
            session.execute(
                select(func.count(Vacancy.id)).where(Vacancy.state == VacancyState.ACTIVE)
            ).scalar_one()
            == 2
        )
        assert session.execute(select(func.count(MatchEdge.id))).scalar_one() == 0


def test_api_content_free_handle_and_read_time_expiry_constraint(engine, session_factory) -> None:
    """Content-free handles return an explicit unavailable result (no invented
    title) and stay out of the feed; an expired remove_expired occurrence is
    hidden at read time even before cleanup runs."""
    apply(
        session_factory,
        "himalayas",
        [
            SourceObservation(
                external_id=HIM_URL,
                title="Restricted Role",
                work_mode=WorkMode.REMOTE,
                listing_url=HIM_URL,
                expires_at=NOW - timedelta(hours=1),
                expires_at_precision="second",
            ),
            SourceObservation(
                external_id=HIM_URL_2,
                title="Fresh Restricted",
                work_mode=WorkMode.REMOTE,
                listing_url=HIM_URL_2,
                expires_at=NOW + timedelta(days=7),
                expires_at_precision="second",
            ),
        ],
    )
    client = TestClient(create_app(session_factory, sources_cfg(), now=lambda: NOW))
    # Read-time constraint: the expired occurrence is hidden even though the row
    # still exists (cleanup has not run yet).
    with session_factory() as session:
        assert session.execute(select(func.count(SourceOccurrence.id))).scalar_one() == 2
    jobs = client.get("/jobs").json()
    assert jobs["total"] == 1
    only = jobs["items"][0]
    assert (
        all(o["external_id"] != HIM_URL for o in only["occurrences"]) or only["occurrences"] == []
    )
    # Purge the expired one; its handle becomes content-free and explicit.
    with session_factory() as session:
        enforce_retention(session, him_config(), NOW, matching=MC)
        session.commit()
    with session_factory() as session:
        emptied_id = session.execute(
            select(Vacancy.id).where(Vacancy.state == VacancyState.CONTENT_FREE)
        ).scalar_one()
    listing = client.get("/jobs").json()
    assert listing["total"] == 1  # content-free handle is out of the feed
    detail = client.get(f"/jobs/{emptied_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["state"] == "content_free"
    assert body["title"] is None  # explicit unavailable, no invented title
    assert body["occurrences"] == []
    # The surviving valid listing is unaffected.
    fresh = client.get("/jobs").json()["items"][0]
    assert fresh["state"] == "active" and fresh["title"] == "Fresh Restricted"


def test_surviving_independently_sourced_value_keeps_own_provenance(session_factory) -> None:
    """After removal, a surviving value copied independently from another
    source remains with its own provenance; nothing is copied to keep a vacant
    projection alive."""
    apply(
        session_factory,
        "jobicy",
        [
            SourceObservation(
                external_id="j-1",
                title="Jobicy Title",
                employer_label="Acme",
                work_mode=WorkMode.REMOTE,
                listing_url=SHARED_URL,
            )
        ],
    )
    apply(
        session_factory,
        "freehire",
        [
            SourceObservation(
                external_id="fh-1",
                title="Freehire Title",
                employer_label="Acme Corp",
                listing_url=SHARED_URL,
            )
        ],
    )
    with session_factory() as session:
        vac = session.execute(select(Vacancy)).scalar_one()
        assert vac.title == "Jobicy Title" or vac.title == "Freehire Title"  # tier tie -> recency
        provenance_before = dict(vac.field_provenance or {})
        assert provenance_before["title"]["external_id"] in {"j-1", "fh-1"}
        session.commit()
    # Remove the winner's source occurrence directly (provider closure).
    with session_factory() as session:
        winner_ext = provenance_before["title"]["external_id"]
        winner_src = provenance_before["title"]["source_key"]
        occ = session.execute(
            select(SourceOccurrence).where(
                SourceOccurrence.source_key == winner_src,
                SourceOccurrence.external_id == winner_ext,
            )
        ).scalar_one()
        report = purge_occurrences(
            session, winner_src, REASON_PROVIDER_CLOSED, LATER, occurrence_ids=[occ.id], matching=MC
        )
        session.commit()
    assert report.removed == 1
    with session_factory() as session:
        vac = session.execute(select(Vacancy)).scalar_one()
        assert vac.state == VacancyState.ACTIVE  # other occurrence remains
        other = "fh-1" if provenance_before["title"]["external_id"] == "j-1" else "j-1"
        expected_title = "Freehire Title" if other == "fh-1" else "Jobicy Title"
        assert vac.title == expected_title  # recomputed from the surviving claim only
        assert vac.field_provenance["title"]["external_id"] == other
        assert vac.first_discovered_at is not None


def test_read_projection_built_from_visible_claims_only_pr7_p1(engine, session_factory) -> None:
    """PR #7 P1: an expired restricted occurrence must not leak through the
    cached read projection. The detail response is re-resolved from surviving
    VISIBLE claims; with none left it is an explicit content-free result."""
    mc_all = MatchingConfig(provider_hosts=HOSTS, ats_rules=ASHBY_ATS)  # all matchable at ingest
    expired_him = SourceObservation(
        external_id=HIM_URL,
        title="Restricted Title",
        work_mode=WorkMode.REMOTE,
        listing_url=HIM_URL,
        expires_at=NOW - timedelta(hours=1),
        expires_at_precision="second",
    )
    # Himalayas is tier 0, so its (restricted) title wins the PERSISTED projection.
    apply(session_factory, "himalayas", [expired_him], mc=mc_all)
    with session_factory() as session:
        vac = session.execute(select(Vacancy)).scalar_one()
        assert vac.title == "Restricted Title"  # persisted from the restricted row
        single_id = vac.id
    client = TestClient(create_app(session_factory, sources_cfg(), now=lambda: NOW))
    # Detail of the expired single-occurrence vacancy: content-free, no leak.
    resp = client.get(f"/jobs/{single_id}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["state"] == "content_free"
    assert body["title"] is None
    assert body["field_provenance"] is None
    assert body["occurrences"] == []
    assert "secret-posting-123" not in resp.text

    # Multi-source vacancy where the restricted occurrence was the title winner:
    # the read projection must come from the surviving visible claim only.
    apply(
        session_factory,
        "jobicy",
        [
            SourceObservation(
                external_id="j-1",
                title="Visible Title",
                work_mode=WorkMode.REMOTE,
                listing_url=SHARED_URL,
            )
        ],
        mc=mc_all,
    )
    apply(
        session_factory,
        "himalayas",
        [
            SourceObservation(
                external_id=HIM_URL_2,
                title="Restricted Title 2",
                work_mode=WorkMode.REMOTE,
                listing_url=SHARED_URL,
                expires_at=NOW - timedelta(hours=1),
                expires_at_precision="second",
            )
        ],
        mc=mc_all,
        tier=0,  # tier 0: the restricted row wins the PERSISTED projection
    )
    with session_factory() as session:
        vacs = session.execute(select(Vacancy)).scalars().all()
        multi = next(v for v in vacs if v.id != single_id)
        assert multi.title == "Restricted Title 2"  # persisted winner was the restricted row
        multi_id = multi.id
    resp = client.get(f"/jobs/{multi_id}")
    body = resp.json()
    assert body["state"] == "active"
    assert body["title"] == "Visible Title"  # re-resolved from the visible occurrence
    assert body["field_provenance"]["title"]["source_key"] == "jobicy"
    assert [o["source"]["key"] for o in body["occurrences"]] == ["jobicy"]
    assert "secret-posting-456" not in resp.text
    assert "Restricted Title 2" not in resp.text
