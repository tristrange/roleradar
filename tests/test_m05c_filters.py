"""M05C tests — bounded evidence and discovery-age filters on `GET /jobs`.

Covers the new validated parameters `role_family`, `seniority_signal`,
`employment_signal` (derived with the SAME shared classifiers as the
relevance assessment, independent of profile and order) and
`discovered_within_days` (7 or 30, inclusive elapsed interval ending at the
request clock, over the non-null first_discovered_at of the presented
projection). Filters apply after the retention/availability projection and
before the canonical total, ordering and pagination at one clock/snapshot;
filtered membership and totals are identical under both orders; pagination
over a frozen snapshot is stable; the unfiltered newest-first path computes
no assessment at all while relevance+evidence filters share one assessment
per vacancy. Also covers the retained literal-search contract (Danish /
English, apostrophes, wildcard-like characters), multi-source canonical rows
under the source filter, retention suppression, inspection mode, invalid
enum/age validation and detail scoping under filtered navigation.

All data is synthetic, seeded through the catalog write path.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

import roleradar.api.app as app_module
from roleradar.api.app import create_app
from roleradar.catalog.policies import upsert_source_policies
from roleradar.catalog.service import apply_page
from roleradar.config import RetentionPolicy, SourceConfig
from roleradar.domain import ObservationPage, SourceObservation, WorkMode
from tests.conftest import make_source_config, registry_mc

NOW = datetime(2026, 12, 6, 12, 0, 0, tzinfo=UTC)
AREA = ["Copenhagen", "København", "Frederiksberg", "Lyngby-Taarbæk", "Lyngby", "Høje-Taastrup"]

U1 = "11111111-1111-4111-8111-111111111111"
MC = registry_mc(hosts=frozenset({"freehire.me", "jobs.ashbyhq.com", "api.ashbyhq.test"}))


def ashby_teton_cfg() -> SourceConfig:
    return SourceConfig(
        source_key="ashby-teton",
        enabled=True,
        base_url="https://api.ashbyhq.test/job-board/teton",
        page_size=50,
        display_name="Ashby — Teton",
        site_url="https://jobs.ashbyhq.test/teton",
        kind="ashby",
        adapter={"board": "teton"},
    )


def himalayas_cfg() -> SourceConfig:
    cfg = make_source_config("freehire")
    return SourceConfig(
        **{
            **cfg.__dict__,
            "source_key": "himalayas",
            "kind": "himalayas",
            "display_name": "Himalayas",
            "site_url": "https://himalayas.test",
            "base_url": "https://himalayas.test/api/search",
            "retention": RetentionPolicy(remove_expired=True),
        }
    )


SOURCES = {
    "freehire": make_source_config("freehire"),
    "ashby-teton": ashby_teton_cfg(),
    "himalayas": himalayas_cfg(),
}


def obs(external_id: str, title: str, **kwargs) -> SourceObservation:
    kwargs.setdefault("listing_url", f"https://ats.example.com/jobs/{external_id}")
    return SourceObservation(external_id=external_id, title=title, **kwargs)


# Discovery-age helpers. A vacancy keeps a fresh last observation (replay)
# while its first observation stays old, so the normal feed includes it and
# only the age filter can exclude it.
D1 = NOW - timedelta(days=1)
AGE7 = NOW - timedelta(days=7)  # boundary: exactly 7 days elapsed
AGE7M = NOW - timedelta(days=7, seconds=1)  # just outside the 7-day interval
AGE30 = NOW - timedelta(days=30)  # boundary: exactly 30 days elapsed
AGE30P = NOW - timedelta(days=30, seconds=1)  # just outside the 30-day interval


def seed_row(
    session_factory: sessionmaker,
    source_key: str,
    row: SourceObservation,
    first_observed: datetime,
    *,
    tier: int = 1,
) -> None:
    """Insert `row` with an old first observation, then replay it now so the
    occurrence stays fresh (discoverable) while first_discovered_at is old."""
    with session_factory() as session:
        apply_page(
            session,
            source_key,
            ObservationPage(observations=[row]),
            first_observed,
            source_tier=tier,
            matching=MC,
        )
        apply_page(
            session,
            source_key,
            ObservationPage(observations=[row]),
            NOW,
            source_tier=tier,
            matching=MC,
        )
        session.commit()


@pytest.fixture()
def seeded(session_factory: sessionmaker) -> None:
    # software / seniority unknown / employment full_time (provider claim),
    # old publication (20d) with recent discovery (1d) -> in the 7-day window.
    seed_row(
        session_factory,
        "freehire",
        obs(
            "m05c-1",
            "Backend Engineer",
            employer_label="Example ApS",
            location_text="Copenhagen, Denmark",
            work_mode=WorkMode.HYBRID,
            employment_type="Full-time",
            published_at=NOW - timedelta(days=20),
            published_at_precision="second",
        ),
        D1,
    )
    # adjacent / early / employment unknown; discovery exactly 7 days ago
    # (inclusive boundary of the 7-day interval).
    seed_row(
        session_factory,
        "freehire",
        obs(
            "m05c-2",
            "Junior Platform Engineer",
            location_text="København",
            work_mode=WorkMode.ONSITE,
        ),
        AGE7,
    )
    # ai_ml / senior / other_known (provider claim); remote, Denmark-eligible;
    # discovery 7d+1s ago (outside 7 days, inside 30); new publication (1h).
    seed_row(
        session_factory,
        "freehire",
        obs(
            "m05c-3",
            "Senior AI Engineer",
            work_mode=WorkMode.REMOTE,
            employment_type="Part-time",
            candidate_locations=["Worldwide", "Denmark"],
            published_at=NOW - timedelta(hours=1),
            published_at_precision="second",
        ),
        AGE7M,
    )
    # family unknown (non-software engineering abstains) / other_known via
    # TITLE wording only; outside-area workplace; discovery exactly 30 days.
    seed_row(
        session_factory,
        "freehire",
        obs(
            "m05c-4",
            "Part-time Mechanical Engineer",
            location_text="Lyngbyvej 20, Aarhus",
            work_mode=WorkMode.ONSITE,
        ),
        AGE30,
    )
    # software / unknown / CONFLICTING employment evidence (title "Part-time"
    # vs claim "Full-time") -> unknown; discovery 30d+1s (outside both).
    seed_row(
        session_factory,
        "freehire",
        obs(
            "m05c-5",
            "Part-time Backend Developer",
            location_text="Frederiksberg",
            work_mode=WorkMode.HYBRID,
            employment_type="Full-time",
        ),
        AGE30P,
    )
    # not_engineering / unknown / unknown; remote but explicitly UK-only
    # (Denmark-ineligible); discovered 1d ago.
    seed_row(
        session_factory,
        "freehire",
        obs(
            "m05c-6",
            "Data Entry Clerk",
            work_mode=WorkMode.REMOTE,
            candidate_locations=["UK"],
        ),
        D1,
    )
    # software / early (graduate) / unknown; FUTURE first discovery (patched
    # below) -> excluded by any age filter, present without one.
    seed_row(
        session_factory,
        "freehire",
        obs(
            "m05c-7",
            "Graduate Software Developer",
            location_text="Copenhagen",
            work_mode=WorkMode.HYBRID,
        ),
        NOW,
    )
    # Danish title for the bilingual literal search; software / unknown /
    # unknown; discovered 1d ago.
    seed_row(
        session_factory,
        "freehire",
        obs(
            "m05c-8",
            "Københavns Finest Udvikler",
            location_text="København K",
            work_mode=WorkMode.HYBRID,
        ),
        D1,
    )
    # Apostrophe and a literal percent sign in the title (wildcard-like q
    # contract); software / unknown / unknown; discovered 1d ago.
    seed_row(
        session_factory,
        "freehire",
        obs(
            "m05c-9",
            "Employer's % Backend Engineer",
            location_text="Copenhagen",
            work_mode=WorkMode.ONSITE,
        ),
        D1,
    )
    # Multi-occurrence canonical vacancy: the freehire row merges onto the
    # registered ashby-teton board posting through the upstream claim.
    with session_factory() as session:
        apply_page(
            session,
            "freehire",
            ObservationPage(
                observations=[
                    obs(
                        "m05c-10",
                        "Merged Board Engineer",
                        location_text="Frederiksberg",
                        work_mode=WorkMode.HYBRID,
                        upstream_source="ashby",
                        upstream_external_id=f"teton:{U1}",
                    )
                ]
            ),
            D1,
            matching=MC,
        )
        apply_page(
            session,
            "ashby-teton",
            ObservationPage(
                observations=[
                    obs(
                        U1,
                        "Merged Board Engineer",
                        location_text="Copenhagen",
                        work_mode=WorkMode.ONSITE,
                        listing_url=f"https://jobs.ashbyhq.com/teton/{U1}",
                    )
                ]
            ),
            NOW,
            source_tier=0,
            matching=MC,
        )
        # Stale (30d) row: retained, inspect-only, first discovered 30d ago.
        apply_page(
            session,
            "freehire",
            ObservationPage(
                observations=[
                    obs(
                        "m05c-11",
                        "Stale Backend Engineer",
                        location_text="Copenhagen",
                        work_mode=WorkMode.HYBRID,
                    )
                ]
            ),
            NOW - timedelta(days=30),
            matching=MC,
        )
        # Retention-suppressed row: remove_expired source with an elapsed
        # provider expiry — hidden in BOTH modes at read time.
        apply_page(
            session,
            "himalayas",
            ObservationPage(
                observations=[
                    obs(
                        "hm-1",
                        "Expired AI Engineer",
                        work_mode=WorkMode.REMOTE,
                        expires_at=NOW - timedelta(hours=1),
                    )
                ]
            ),
            NOW - timedelta(days=2),
            matching=MC,
        )
        upsert_source_policies(session, SOURCES, NOW)
        session.commit()
    # Future discovery timestamp on m05c-7 (first_observed_at only; the last
    # observation stays fresh, so the row is discoverable but its age is
    # negative and outside every elapsed interval).
    with session_factory() as session:
        session.execute(
            text(
                "UPDATE source_occurrences SET first_observed_at = :f WHERE external_id = 'm05c-7'"
            ),
            {"f": NOW + timedelta(hours=1)},
        )
        session.commit()


@pytest.fixture()
def client(engine: Engine, session_factory: sessionmaker) -> TestClient:
    app = create_app(session_factory, dict(SOURCES), now=lambda: NOW, area_municipalities=AREA)
    return TestClient(app)


def body(client: TestClient, **params) -> dict:
    resp = client.get("/jobs", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def titles(resp: dict) -> set[str]:
    return {i["title"] for i in resp["items"]}


def ids(resp: dict) -> list[int]:
    return [i["id"] for i in resp["items"]]


ALL_DISCOVERABLE = {
    "Backend Engineer",
    "Junior Platform Engineer",
    "Senior AI Engineer",
    "Part-time Mechanical Engineer",
    "Part-time Backend Developer",
    "Data Entry Clerk",
    "Graduate Software Developer",
    "Københavns Finest Udvikler",
    "Employer's % Backend Engineer",
    "Merged Board Engineer",
}


# --- retained literal-search contract ---------------------------------------


def test_q_contract_danish_english_apostrophe_and_wildcard_like(client, seeded) -> None:
    # Danish input matches the Danish title; case-insensitive both ways.
    assert titles(body(client, q="udvikler")) == {"Københavns Finest Udvikler"}
    assert titles(body(client, q="KØBENHAVNS")) == {"Københavns Finest Udvikler"}
    assert titles(body(client, q="backend engineer")) == {
        "Backend Engineer",
        "Employer's % Backend Engineer",
    }
    # Apostrophe is a literal character, not a pattern.
    assert titles(body(client, q="employer's")) == {"Employer's % Backend Engineer"}
    # Wildcard-like characters match only themselves, never as wildcards.
    assert titles(body(client, q="%")) == {"Employer's % Backend Engineer"}
    assert body(client, q="employer*s")["total"] == 0
    assert body(client, q="_")["total"] == 0
    assert body(client, q="*")["total"] == 0
    assert body(client, q="\\")["total"] == 0
    # English search over the mixed set.
    assert body(client, q="engineer")["total"] >= 4
    # Bounds unchanged: 1-100 chars.
    assert client.get("/jobs", params={"q": ""}).status_code == 422
    assert client.get("/jobs", params={"q": "x" * 101}).status_code == 422
    assert client.get("/jobs", params={"q": "x" * 100}).status_code == 200


# --- defaults and validation -------------------------------------------------


def test_bare_request_and_defaults_unchanged(client, seeded) -> None:
    resp = body(client, limit=100)
    assert titles(resp) == ALL_DISCOVERABLE
    assert resp["total"] == len(ALL_DISCOVERABLE)
    assert resp["order"] == "newest" and resp["availability"] == "discoverable"
    # The stale and the retention-suppressed rows are not in the normal feed.
    assert "Stale Backend Engineer" not in titles(resp)
    assert "Expired AI Engineer" not in titles(resp)


def test_invalid_enum_and_age_values_are_422(client, seeded) -> None:
    for params in (
        {"role_family": "banana"},
        {"seniority_signal": "junior"},  # valid values are early/senior/unknown
        {"employment_signal": "part_time"},  # valid: full_time/other_known/unknown
        {"discovered_within_days": 14},
        {"discovered_within_days": 0},
        {"discovered_within_days": -7},
        {"discovered_within_days": 365},
    ):
        resp = client.get("/jobs", params=params)
        assert resp.status_code == 422, params
    assert client.get("/jobs", params={"discovered_within_days": 7}).status_code == 200
    assert client.get("/jobs", params={"discovered_within_days": 30}).status_code == 200


# --- each new evidence filter -------------------------------------------------


def test_role_family_filter_including_unknown(client, seeded) -> None:
    assert titles(body(client, role_family="software", limit=100)) == {
        "Backend Engineer",
        "Part-time Backend Developer",
        "Graduate Software Developer",
        "Employer's % Backend Engineer",
    }
    assert titles(body(client, role_family="ai_ml", limit=100)) == {"Senior AI Engineer"}
    # The retention-suppressed expired "Expired AI Engineer" never matches.
    assert "Expired AI Engineer" not in titles(body(client, role_family="ai_ml", limit=100))
    assert titles(body(client, role_family="adjacent", limit=100)) == {"Junior Platform Engineer"}
    assert titles(body(client, role_family="not_engineering", limit=100)) == {"Data Entry Clerk"}
    # Explicit Unknown is a selectable narrowing (abstention), and the default
    # (unset) preserves unknown rows instead of dropping them. m06a.8: bare
    # "engineer"/"udvikler" wording without supported technical context
    # ("Merged Board Engineer", "Københavns Finest Udvikler") abstains here too.
    assert titles(body(client, role_family="unknown", limit=100)) == {
        "Part-time Mechanical Engineer",
        "Københavns Finest Udvikler",
        "Merged Board Engineer",
    }
    assert "Part-time Mechanical Engineer" in titles(body(client, limit=100))


def test_seniority_signal_filter(client, seeded) -> None:
    assert titles(body(client, seniority_signal="early", limit=100)) == {
        "Junior Platform Engineer",
        "Graduate Software Developer",
    }
    assert titles(body(client, seniority_signal="senior", limit=100)) == {"Senior AI Engineer"}
    unknown = titles(body(client, seniority_signal="unknown", limit=100))
    assert "Backend Engineer" in unknown and "Data Entry Clerk" in unknown
    assert "Senior AI Engineer" not in unknown and "Junior Platform Engineer" not in unknown


def test_employment_signal_filter_and_claim_precedence(client, seeded) -> None:
    # Explicit structured claims take precedence under the shared classifier.
    assert titles(body(client, employment_signal="full_time", limit=100)) == {"Backend Engineer"}
    assert titles(body(client, employment_signal="other_known", limit=100)) == {
        "Senior AI Engineer",  # provider claim "Part-time"
        "Part-time Mechanical Engineer",  # title wording only
    }
    # Conflicting claim vs title abstains to unknown (visible by default).
    unknown = titles(body(client, employment_signal="unknown", limit=100))
    assert "Part-time Backend Developer" in unknown
    assert "Backend Engineer" not in unknown
    assert "Part-time Backend Developer" in titles(body(client, limit=100))


# --- discovery-age interval boundaries ----------------------------------------


def test_discovered_within_days_boundaries(client, seeded) -> None:
    age7 = titles(body(client, discovered_within_days=7, limit=100))
    # Inclusive at exactly 7 days; 7d+1s, 30d, 30d+1s and future excluded.
    assert "Junior Platform Engineer" in age7  # exactly 7 days
    assert "Backend Engineer" in age7  # 1 day
    for t in (
        "Senior AI Engineer",  # 7d+1s
        "Part-time Mechanical Engineer",  # exactly 30d
        "Part-time Backend Developer",  # 30d+1s
        "Graduate Software Developer",  # future discovery
    ):
        assert t not in age7
    age30 = titles(body(client, discovered_within_days=30, limit=100))
    assert "Senior AI Engineer" in age30  # 7d+1s
    assert "Part-time Mechanical Engineer" in age30  # exactly 30d, inclusive
    assert "Part-time Backend Developer" not in age30  # 30d+1s
    assert "Graduate Software Developer" not in age30  # future discovery
    # Old publication does not rescue an old discovery, and a new publication
    # does not exclude a recent one: the age filter reads first_discovered_at
    # only.
    assert "Backend Engineer" in age7  # published 20d ago, discovered 1d ago
    pub_new = body(client, discovered_within_days=7, q="senior ai", limit=100)
    assert pub_new["total"] == 0  # published 1h ago but discovered 7d+1s ago


def test_age_filter_uses_presented_projection_first_discovery(client, seeded) -> None:
    # m05c-1 was first discovered 1d ago; its first_discovered_at is exposed
    # and drives the filter.
    resp = body(client, q="backend engineer", discovered_within_days=7, limit=100)
    row = next(i for i in resp["items"] if i["title"] == "Backend Engineer")
    assert row["first_discovered_at"] is not None
    assert row["first_discovered_at"] == (NOW - timedelta(days=1)).isoformat().replace(
        "+00:00", "Z"
    )


# --- combined filters, both orders, pagination --------------------------------


def test_combined_filters_narrow_together(client, seeded) -> None:
    resp = body(
        client,
        role_family="software",
        seniority_signal="unknown",
        discovered_within_days=7,
        limit=100,
    )
    assert titles(resp) == {
        "Backend Engineer",
        "Employer's % Backend Engineer",
    }
    # Combined with view + work_mode. The merged vacancy's canonical work
    # mode resolves from its tier-0 board occurrence (onsite), so it is not
    # in the hybrid subset.
    resp2 = body(
        client,
        view="local",
        work_mode="hybrid",
        role_family="software",
        limit=100,
    )
    assert titles(resp2) == {
        "Backend Engineer",
        "Graduate Software Developer",
        "Part-time Backend Developer",
    }
    resp3 = body(client, view="remote", eligibility="eligible", limit=100)
    assert titles(resp3) == {"Senior AI Engineer"}


def test_identical_filtered_membership_and_totals_under_both_orders(client, seeded) -> None:
    combos = [
        {"role_family": "software", "limit": 100},
        {"discovered_within_days": 30, "limit": 100},
        {"seniority_signal": "unknown", "employment_signal": "unknown", "limit": 100},
        {"view": "combined", "discovered_within_days": 7, "limit": 100},
        {"q": "engineer", "role_family": "software", "limit": 100},
    ]
    for params in combos:
        newest = body(client, order="newest", **params)
        relevance = body(client, order="relevance", **params)
        assert newest["total"] == relevance["total"], params
        assert set(ids(newest)) == set(ids(relevance)), params
        # The two orders may differ in ORDER, never in membership.
        assert len(set(ids(relevance))) == relevance["total"]
        # Relevance rows carry the explanation; newest rows do not.
        assert all(i["relevance"] is not None for i in relevance["items"])
        assert all(i["relevance"] is None for i in newest["items"])


def test_stable_disjoint_pagination_on_frozen_snapshot(client, seeded) -> None:
    base = {"discovered_within_days": 30}
    full = body(client, order="newest", **base, limit=100)
    page_ids: list[int] = []
    for offset in range(0, full["total"], 2):
        page = body(client, order="newest", **base, limit=2, offset=offset)
        assert page["total"] == full["total"]
        page_ids.extend(ids(page))
    assert len(page_ids) == len(set(page_ids)) == full["total"]
    assert set(page_ids) == set(ids(full))
    # Beyond the end: empty page, total unchanged.
    assert body(client, order="newest", **base, limit=2, offset=full["total"])["items"] == []
    # Same under relevance order.
    rel_full = body(client, order="relevance", **base, limit=100)
    rel_ids: list[int] = []
    for offset in range(0, rel_full["total"], 2):
        rel_ids.extend(ids(body(client, order="relevance", **base, limit=2, offset=offset)))
    assert set(rel_ids) == set(ids(rel_full)) and len(rel_ids) == len(set(rel_ids))


# --- source filter with multi-occurrence canonical rows ----------------------


def test_source_filter_matches_presented_set_without_reducing_occurrences(client, seeded) -> None:
    resp = body(client, source="ashby-teton", limit=100)
    assert titles(resp) == {"Merged Board Engineer"}
    merged = resp["items"][0]
    # The vacancy is NOT reduced to the filtered source's occurrence: both
    # presented occurrences stay attached.
    assert len(merged["occurrences"]) == 2
    assert {o["source"]["key"] for o in merged["occurrences"]} == {"ashby-teton", "freehire"}
    # The freehire view of the same vacancy also keeps both occurrences.
    fh = body(client, source="freehire", q="merged board", limit=100)
    assert fh["total"] == 1 and len(fh["items"][0]["occurrences"]) == 2
    # The retention-suppressed source matches nothing, even by source filter.
    assert body(client, source="himalayas", limit=100)["total"] == 0
    assert body(client, source="himalayas", availability="inspect", limit=100)["total"] == 0


# --- retention suppression and inspection mode --------------------------------


def test_retention_suppression_never_feeds_filters(client, seeded) -> None:
    # The expired restricted himalayas row is invisible in both modes, so no
    # evidence filter can match through it.
    for params in (
        {"role_family": "ai_ml"},
        {"availability": "inspect", "role_family": "ai_ml"},
        {"availability": "inspect"},
        {"source": "himalayas"},
    ):
        resp = body(client, limit=100, **params)
        assert "Expired AI Engineer" not in titles(resp), params
    inspect = body(client, availability="inspect", limit=100)
    # Inspection keeps the stale row (labelled) but not the suppressed one.
    assert "Stale Backend Engineer" in titles(inspect)
    assert "Expired AI Engineer" not in titles(inspect)


def test_filters_apply_in_inspect_mode_after_availability_projection(client, seeded) -> None:
    # The stale row is retained and inspectable; the age filter (over the
    # presented projection's first discovery, here exactly 30 days) applies
    # in inspect mode too.
    insp = body(client, availability="inspect", limit=100)
    stale = next(i for i in insp["items"] if i["title"] == "Stale Backend Engineer")
    assert stale["availability"]["discoverable"] is False
    assert stale["availability"]["state"] == "stale"
    # In inspect mode the age filter still applies to the presented
    # projection's first discovery: 7 days keeps only the recently
    # discovered rows (the stale row is 30 days old), 30 days includes it
    # at the inclusive boundary.
    insp7 = body(client, availability="inspect", discovered_within_days=7, limit=100)
    assert insp7["total"] == 6
    assert "Stale Backend Engineer" not in titles(insp7)
    insp30 = body(client, availability="inspect", discovered_within_days=30, limit=100)
    # 8 discoverable rows inside 30 days (excludes 30d+1s and the future
    # discovery) plus the stale row at exactly 30 days.
    assert insp30["total"] == 9
    assert "Stale Backend Engineer" in titles(insp30)


# --- assessment reuse / lightweight newest path -------------------------------


def test_unfiltered_newest_path_computes_no_assessment(
    client, seeded, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []
    real = app_module.assess_vacancy

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(app_module, "assess_vacancy", counting)
    body(client, limit=100)  # bare newest request
    assert calls == []
    body(client, q="engineer", work_mode="hybrid", limit=100)  # non-evidence filters
    assert calls == []
    # Relevance ordering alone: exactly one assessment per matched vacancy.
    calls.clear()
    r_all = body(client, order="relevance", limit=100)
    assert len(calls) == r_all["total"]
    # An evidence filter under newest order assesses the same population once
    # (needed to filter), then narrows.
    calls.clear()
    n_evidence = body(client, role_family="software", limit=100)
    assert len(calls) == r_all["total"]
    assert n_evidence["total"] < r_all["total"]
    # Relevance + coinciding evidence filter share the SAME assessments: still
    # one per matched vacancy, not one per filter and one per ordering.
    calls.clear()
    n_both = body(client, order="relevance", role_family="software", limit=100)
    assert len(calls) == r_all["total"]
    assert n_both["total"] == n_evidence["total"]


# --- detail under filtered navigation -----------------------------------------


def test_detail_scoped_like_the_filtered_list_row(client, seeded) -> None:
    listed = body(client, role_family="software", discovered_within_days=7, limit=100)
    row = next(i for i in listed["items"] if i["title"] == "Backend Engineer")
    detail = client.get(f"/jobs/{row['id']}", params={"presentation": "list"})
    assert detail.status_code == 200
    d = detail.json()
    assert d["title"] == row["title"] == "Backend Engineer"
    assert d["work_mode"] == row["work_mode"] == "hybrid"
    assert d["workplace"]["verdict"] == row["workplace"]["verdict"] == "in_area"
    # With the list's relevance order the detail carries the same explanation.
    detail_rel = client.get(
        f"/jobs/{row['id']}", params={"presentation": "list", "order": "relevance"}
    )
    assert detail_rel.status_code == 200
    assert detail_rel.json()["relevance"]["dimensions"][0]["value"] == "software"
