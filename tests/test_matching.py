"""Adversarial tests for deterministic cross-source identity matching (ADR 0002).

Covers: strong-evidence merges (upstream board ID, canonical listing URL),
reversibility, replay after merging, conflicting metadata, distinct same-title
requisitions, expiry-is-not-closure, field resolution by authority+recency,
and source-filtered pagination over unique vacancy ids.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.api.app import create_app
from roleradar.catalog.matching import reconcile_matches, reverse_match
from roleradar.catalog.service import apply_page, refresh_vacancy
from roleradar.domain import ObservationPage, SourceObservation, WorkMode
from roleradar.models import SourceOccurrence, Vacancy, VacancyMatch
from tests.conftest import make_source_config

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 3, 13, 0, 0, tzinfo=UTC)
HOSTS = frozenset({"freehire.me", "jobicy.com", "himalayas.app", "jobs.ashbyhq.com"})


def obs(external_id: str, title: str, **kwargs) -> SourceObservation:
    return SourceObservation(external_id=external_id, title=title, **kwargs)


def counts(session_factory: sessionmaker) -> tuple[int, int, int]:
    with session_factory() as session:
        v = session.execute(select(func.count(Vacancy.id))).scalar_one()
        o = session.execute(select(func.count(SourceOccurrence.id))).scalar_one()
        m = session.execute(
            select(func.count(VacancyMatch.id)).where(VacancyMatch.reversed_at.is_(None))
        ).scalar_one()
        return v, o, m


def apply(session_factory, source_key, observations, when=NOW, tier=1):
    with session_factory() as session:
        apply_page(
            session,
            source_key,
            ObservationPage(observations=list(observations)),
            when,
            source_tier=tier,
            provider_hosts=HOSTS,
        )
        session.commit()


def ashby_row(**kwargs) -> SourceObservation:
    defaults = dict(
        employer_label="Teton AI",
        location_text="Copenhagen",
        work_mode=WorkMode.ONSITE,
        listing_url="https://jobs.ashbyhq.com/teton/uuid-1",
        apply_url="https://jobs.ashbyhq.com/teton/uuid-1/apply",
    )
    defaults.update(kwargs)
    return obs("uuid-1", "Machine Learning Engineer", **defaults)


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
                upstream_external_id="teton:uuid-1",
                apply_url="https://freehire.me/api/v1/go/fh-1",
                listing_url=None,
            )
        ],
    )
    v, o, m = counts(session_factory)
    assert (v, o, m) == (1, 2, 1)  # merged into ONE vacancy, both occurrences kept
    with session_factory() as session:
        match = session.execute(select(VacancyMatch)).scalar_one()
        assert match.evidence_kind == "upstream_board_id"
        assert match.evidence["board"] == "teton"
        assert match.evidence["target_source_key"] == "ashby-teton"
        vacancy = session.execute(select(Vacancy)).scalar_one()
        # Authority resolution: the employer board (tier 0) wins over the
        # aggregator's conflicting title — not last-write-wins.
        assert vacancy.title == "Machine Learning Engineer"
        assert vacancy.employer_label == "Teton AI"
        occs = {o2.source_key: o2 for o2 in vacancy.occurrences}
        # Conflicting metadata is preserved per occurrence, not overwritten.
        assert occs["freehire"].title == "Machine Learning Engineer (via Freehire)"
        assert occs["freehire"].apply_url == "https://freehire.me/api/v1/go/fh-1"
        assert occs["ashby-teton"].listing_url == "https://jobs.ashbyhq.com/teton/uuid-1"


def test_canonical_listing_url_match(session_factory) -> None:
    url = "https://boards.greenhouse.io/acme/jobs/42"  # posting-level employer ATS URL
    apply(
        session_factory,
        "jobicy",
        [obs("j-1", "Backend Engineer", listing_url=url, apply_url=url, work_mode=WorkMode.REMOTE)],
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
    )
    v, o, m = counts(session_factory)
    assert (v, o, m) == (1, 2, 1)
    with session_factory() as session:
        match = session.execute(select(VacancyMatch)).scalar_one()
        assert match.evidence_kind == "canonical_listing_url"
        assert match.evidence["url"] == url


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


def test_distinct_same_title_requisitions_stay_separate(session_factory) -> None:
    apply(
        session_factory,
        "ashby-teton",
        [
            obs("uuid-1", "Backend Engineer", listing_url="https://jobs.ashbyhq.com/teton/uuid-1"),
            obs(
                "uuid-2",
                "Backend Engineer",  # same title AND employer, different requisition
                employer_label="Teton AI",
                listing_url="https://jobs.ashbyhq.com/teton/uuid-2",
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
            upstream_external_id="teton:uuid-1",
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


def test_reverse_match_restores_separate_vacancy(session_factory) -> None:
    apply(session_factory, "ashby-teton", [ashby_row()], tier=0)
    apply(
        session_factory,
        "freehire",
        [
            obs(
                "fh-1",
                "ML Engineer (freehire)",
                employer_label="Teton AI (aggregator)",
                upstream_source="ashby",
                upstream_external_id="teton:uuid-1",
                apply_url="https://freehire.me/api/v1/go/fh-1",
            )
        ],
    )
    assert counts(session_factory) == (1, 2, 1)
    with session_factory() as session:
        match = session.execute(select(VacancyMatch)).scalar_one()
        source_vacancy_id = match.source_vacancy_id
        absorbed = match.evidence["absorbed_vacancy"]
        assert absorbed is not None and absorbed["title"] == "ML Engineer (freehire)"
        reverse_match(session, match, LATER)
        session.commit()
    v, o, m = counts(session_factory)
    assert (v, o, m) == (2, 2, 0)  # two vacancies again, both occurrences preserved
    with session_factory() as session:
        restored = session.get(Vacancy, source_vacancy_id)
        assert restored is not None
        assert restored.title == "ML Engineer (freehire)"  # snapshot restored exactly
        assert restored.employer_label == "Teton AI (aggregator)"
        occ = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.source_key == "freehire")
        ).scalar_one()
        assert occ.vacancy_id == source_vacancy_id
        match = session.execute(select(VacancyMatch)).scalar_one()
        assert match.reversed_at == LATER
        # Reversing again is refused.
        with pytest.raises(ValueError):
            reverse_match(session, match, LATER)


def test_reconcile_matches_existing_catalog_and_is_idempotent(session_factory) -> None:
    # Simulate a pre-matcher catalog: rows inserted directly, no matching run.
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
                external_id="uuid-1",
                vacancy_id=v1.id,
                title="Backend Engineer",
                authority_tier=0,
                listing_url="https://jobs.ashbyhq.com/teton/uuid-1",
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
                upstream_external_id="teton:uuid-1",
                first_observed_at=NOW,
                last_observed_at=NOW,
            )
        )
        session.commit()
    assert counts(session_factory) == (2, 2, 0)
    with session_factory() as session:
        applied = reconcile_matches(
            session, provider_hosts=HOSTS, now=LATER, refresh=refresh_vacancy
        )
        session.commit()
    assert len(applied) == 1
    assert counts(session_factory) == (1, 2, 1)
    # Second pass: nothing new (idempotent).
    with session_factory() as session:
        again = reconcile_matches(session, provider_hosts=HOSTS, now=LATER, refresh=refresh_vacancy)
        session.commit()
    assert again == []
    assert counts(session_factory) == (1, 2, 1)
    with session_factory() as session:
        vacancy = session.execute(select(Vacancy)).scalar_one()
        assert vacancy.title == "Backend Engineer"  # tier-0 board wins
        # Reconcile also re-resolves eligibility evidence on the merged vacancy.
        assert vacancy.eligibility_evidence is not None
        assert vacancy.eligibility_evidence["basis"] == "none"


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
                "uuid-1",
                "Board Title",
                employer_label=None,  # board has no employer label here
                work_mode=WorkMode.UNKNOWN,  # board says nothing about mode
                location_text="Copenhagen",
                listing_url="https://jobs.ashbyhq.com/teton/uuid-1",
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
                upstream_external_id="teton:uuid-1",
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


def test_reverse_board_lookup_matches_when_board_row_arrives_after_aggregator(
    session_factory,
) -> None:
    """Finding (PR #5): ingestion order must not matter. The freehire row with
    the upstream board claim arrives FIRST; the ashby board row arrives later
    and has no upstream fields — the reverse lookup must still merge them."""
    apply(
        session_factory,
        "freehire",
        [
            obs(
                "fh-1",
                "ML Engineer",
                upstream_source="ashby",
                upstream_external_id="teton:uuid-9",
                apply_url="https://freehire.me/api/v1/go/fh-1",
            )
        ],
    )
    assert counts(session_factory) == (1, 1, 0)
    # Board row arrives later: reverse lookup finds the freehire claim.
    apply(
        session_factory,
        "ashby-teton",
        [obs("uuid-9", "ML Engineer (board)", employer_label="Teton AI")],
        tier=0,
    )
    v, o, m = counts(session_factory)
    assert (v, o, m) == (1, 2, 1)
    with session_factory() as session:
        match = session.execute(select(VacancyMatch)).scalar_one()
        assert match.evidence["lookup"] == "reverse"
        assert match.evidence["board"] == "teton"
        vacancy = session.execute(select(Vacancy)).scalar_one()
        assert vacancy.title == "ML Engineer (board)"  # tier-0 authority wins


def test_third_occurrence_joins_already_matched_vacancy(session_factory) -> None:
    """Finding (PR #5): an active match on the foreign endpoint must not block
    a NEW occurrence from joining the same vacancy via shared canonical URL."""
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
    assert (v, o, m) == (1, 3, 2)  # one vacancy, three occurrences, two match rows
    with session_factory() as session:
        vacancy = session.execute(select(Vacancy)).scalar_one()
        assert len(vacancy.occurrences) == 3
        active = (
            session.execute(select(VacancyMatch).where(VacancyMatch.reversed_at.is_(None)))
            .scalars()
            .all()
        )
        assert len(active) == 2  # one active match per moved occurrence


def test_canonical_field_cleared_when_occurrence_withdraws_value(
    engine: Engine, session_factory: sessionmaker
) -> None:
    """Finding (PR #5): when a replay clears an optional claim (location ->
    None) and no other occurrence supplies it, the canonical field must become
    unknown, not keep the stale value."""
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
    from fastapi.testclient import TestClient

    from roleradar.api.app import create_app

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
    configured provider's own host (aggregator/redirect link)."""
    url = "https://jobicy.com/jobs/9001/9"
    apply(session_factory, "jobicy", [obs("j-1", "Role", listing_url=url)])
    apply(session_factory, "himalayas", [obs("h-1", "Role", listing_url=url)])
    assert counts(session_factory) == (2, 2, 0)


def test_url_matching_disabled_with_empty_patterns(session_factory) -> None:
    """Passing no patterns disables canonical-URL matching entirely; the
    authoritative board-ID rule is unaffected."""
    url = "https://boards.greenhouse.io/acme/jobs/42"
    with session_factory() as session:
        apply_page(
            session,
            "jobicy",
            ObservationPage(observations=[obs("j-1", "Role", listing_url=url)]),
            NOW,
            provider_hosts=HOSTS,
            canonical_url_patterns=(),
        )
        apply_page(
            session,
            "himalayas",
            ObservationPage(observations=[obs("h-1", "Role", listing_url=url)]),
            NOW,
            provider_hosts=HOSTS,
            canonical_url_patterns=(),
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
