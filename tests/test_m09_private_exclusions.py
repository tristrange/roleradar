"""M09 private read-boundary exclusions (ADR 0009 follow-up, "Source use").

Synthetic regression tests for the opt-in private-mode exclusion of retained
board namespaces. All fixtures are synthetic with placeholder namespaces
(`ashby-alpha` / `ashby-beta` stand in for the deployment's real excluded
boards, which live only in the git-ignored deployment config). Disposable
database only; no provider transport.

Covered surfaces (all must withhold excluded provider content and
derivatives while unaffected records behave normally):

- config validation: fail closed on invalid/unknown keys, duplicates, bad
  shapes, local-mode contradiction, and contradictory live allowlists;
- `GET /jobs` (Browse/For You/inspection): excluded vacancies are omitted
  before filters, ranking, totals and pagination — including mixed-source
  vacancies tied through a typed upstream claim or an ATS listing URL;
- `GET /jobs/{id}`: direct and aliased references to an excluded vacancy
  answer 404;
- `GET /catalog/summary`: source/totals/derived counts exclude excluded
  content;
- Review: list shows an excluded group only as a content-free reference with
  no action basis; writes and Undo cannot act on it; unaffected decisions
  keep their full contract;
- `GET /ingestion-runs`, `GET /sources`, `GET /sources/{key}`: excluded
  sources are omitted / 404;
- live allowlists: an excluded namespace can never be listed or dispatched
  (config validation plus a service-level guard);
- local mode (no private exclusions configured) is unchanged: the ordinary
  local view still shows every retained record.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from roleradar.api.app import create_app
from roleradar.config import HttpBudgets, LiveLookupSettings, load_config
from roleradar.deployment import PrivateDeployment
from roleradar.domain import WorkMode
from roleradar.models import (
    IngestionRun,
    SourceOccurrence,
    VacancyAlias,
    VacancyClosureFact,
    VacancyDecision,
)
from roleradar.registry import BoardRef, parse_registry
from tests.conftest import registry_mc
from tests.m07a_helpers import NOW, obs, source_cfg

try:  # base commit without M09: the regression tests must fail, not error
    from roleradar.exclusion import PrivateExclusions
except ImportError:  # pragma: no cover
    PrivateExclusions = None  # type: ignore[assignment]

# Placeholder-only synthetic values (never real hostnames/logins/namespaces).
AUTHORITY = "mac-magic.example.ts.net"
ORIGIN = f"https://{AUTHORITY}"
OWNER = "owner@example.com"
DEPLOYMENT = PrivateDeployment(origin=ORIGIN, authority=AUTHORITY, owner_login=OWNER)

ALPHA = "ashby-alpha"  # synthetic excluded board namespace (placeholder)
BETA = "ashby-beta"  # synthetic excluded board namespace (placeholder)
ALPHA_BOARD = BoardRef(
    namespace=ALPHA,
    employer_key="alpha-co",
    vendor="ashby",
    endpoint_family="posting-api",
    region="global",
    tenant="alpha",
)
BETA_BOARD = BoardRef(
    namespace=BETA,
    employer_key="beta-co",
    vendor="ashby",
    endpoint_family="posting-api",
    region="global",
    tenant="beta",
)
MC = registry_mc(
    hosts=frozenset({"freehire.test", "jobicy.test", "jobs.ashbyhq.com"}),
    boards=(ALPHA_BOARD, BETA_BOARD),
    decoders=("freehire:ashby",),
)

U1 = "11111111-1111-4111-8111-111111111111"
U2 = "22222222-2222-4222-8222-222222222222"
U3 = "33333333-3333-4333-8333-333333333333"
U4 = "44444444-4444-4444-8444-444444444444"

EXCLUDED = frozenset({ALPHA, BETA})


def H(**extra: str) -> dict[str, str]:
    return {"Tailscale-User-Login": OWNER, **extra}


def WH(**extra: str) -> dict[str, str]:
    """Boundary headers plus the exact private Origin required on writes."""
    return {**H(), "Origin": ORIGIN, **extra}


def make_sources() -> dict[str, Any]:
    return {
        "freehire": source_cfg("freehire"),
        ALPHA: source_cfg(ALPHA),
        BETA: source_cfg(BETA),
    }


def make_exclusions() -> Any:
    assert PrivateExclusions is not None, "M09 exclusion module missing on this base"
    return PrivateExclusions(namespaces=EXCLUDED, matching=MC)


def make_client(
    engine: Engine,
    session_factory: sessionmaker,
    *,
    exclusions: Any = None,
    private: bool = True,
) -> TestClient:
    app = create_app(
        session_factory,
        make_sources(),
        now=lambda: NOW,
        deployment=DEPLOYMENT if private else None,
        exclusions=exclusions,
    )
    if private:
        return TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000))
    return TestClient(app, base_url="http://127.0.0.1:8000")


def _apply(session_factory, source_key: str, observations, *, tier: int = 1) -> None:
    from roleradar.catalog.service import apply_page
    from roleradar.domain import ObservationPage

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


@pytest.fixture()
def seeded(session_factory: sessionmaker) -> dict[str, int]:
    """Synthetic catalog with excluded-tied and unaffected vacancies.

    - v_alpha_only: occurrence only on the excluded ALPHA board.
    - v_mixed_claim: freehire mirror merged into ALPHA through a typed
      upstream claim (`ashby` / `alpha:<uuid>`) — mixed-source vacancy.
    - v_mixed_url: freehire mirror merged into BETA through its ATS listing
      URL (`jobs.ashbyhq.com/beta/<uuid>`) — listing-identity reference.
    - v_ok: independent permitted freehire vacancy.
    - v_amb: freehire vacancy whose upstream claim does NOT resolve to a
      registered board (ambiguous access stays independent evidence).
    - v_closure: permitted freehire vacancy carrying a closure fact from the
      excluded ALPHA namespace (closure reference).
    - alias_old: absorbed handle whose alias resolves into the excluded
      ALPHA vacancy v_alias_target (alias reference).
    """
    _apply(
        session_factory,
        ALPHA,
        [
            obs(
                U1,
                "Alpha Only Role",
                employer_label="AlphaCo",
                location_text="Copenhagen",
                work_mode=WorkMode.ONSITE,
                listing_url=f"https://jobs.ashbyhq.com/alpha/{U1}",
                apply_url=f"https://jobs.ashbyhq.com/alpha/{U1}/apply",
            )
        ],
        tier=0,
    )
    _apply(
        session_factory,
        "freehire",
        [
            obs(
                "fh-mix",
                "Mirror Of Alpha Two",
                employer_label="MirrorCo",
                location_text="Copenhagen",
                work_mode=WorkMode.REMOTE,
                upstream_source="ashby",
                upstream_external_id=f"alpha:{U2}",
                listing_url="https://freehire.test/jobs/fh-mix",
            )
        ],
    )
    _apply(
        session_factory,
        ALPHA,
        [
            obs(
                U2,
                "Alpha Two Role",
                employer_label="AlphaCo",
                work_mode=WorkMode.REMOTE,
                listing_url=f"https://jobs.ashbyhq.com/alpha/{U2}",
            )
        ],
        tier=0,
    )
    _apply(
        session_factory,
        "freehire",
        [
            obs(
                "fh-url",
                "Mirror Of Beta Three",
                location_text="Remote",
                work_mode=WorkMode.REMOTE,
                listing_url=f"https://jobs.ashbyhq.com/beta/{U3}",
            )
        ],
    )
    _apply(
        session_factory,
        BETA,
        [
            obs(
                U3,
                "Beta Three Role",
                employer_label="BetaCo",
                work_mode=WorkMode.REMOTE,
                listing_url=f"https://jobs.ashbyhq.com/beta/{U3}",
            )
        ],
        tier=0,
    )
    _apply(
        session_factory,
        "freehire",
        [
            obs(
                "fh-ok",
                "Permitted Hybrid Role",
                employer_label="OkCo",
                location_text="Copenhagen",
                work_mode=WorkMode.HYBRID,
                listing_url="https://okco.example.com/jobs/1",
                apply_url="https://okco.example.com/jobs/1/apply",
            ),
            obs(
                "fh-amb",
                "Ambiguous Claim Role",
                employer_label="AmbCo",
                location_text="Copenhagen",
                work_mode=WorkMode.ONSITE,
                upstream_source="ashby",
                upstream_external_id="alpha:not-a-uuid",
                listing_url="https://ambco.example.com/jobs/9",
            ),
            obs(
                "fh-closure",
                "Closure Tied Role",
                employer_label="ClosureCo",
                location_text="Copenhagen",
                work_mode=WorkMode.HYBRID,
                listing_url="https://closureco.example.com/jobs/3",
            ),
        ],
    )
    # Alias reference: an ALPHA-only vacancy that a freehire upstream claim
    # later merges into (the absorbed handle stays resolvable as an alias).
    _apply(
        session_factory,
        ALPHA,
        [
            obs(
                U4,
                "Alpha Four Role",
                employer_label="AlphaCo",
                work_mode=WorkMode.ONSITE,
                listing_url=f"https://jobs.ashbyhq.com/alpha/{U4}",
            )
        ],
        tier=0,
    )
    _apply(
        session_factory,
        "freehire",
        [
            obs(
                "fh-alias",
                "Mirror Of Alpha Four",
                upstream_source="ashby",
                upstream_external_id=f"alpha:{U4}",
                work_mode=WorkMode.ONSITE,
                listing_url="https://freehire.test/jobs/fh-alias",
            )
        ],
    )
    with session_factory() as session:
        by_ext = {
            (o.source_key, o.external_id): o.vacancy_id
            for o in session.execute(select(SourceOccurrence)).scalars()
        }
        ids = {
            "v_alpha_only": by_ext[(ALPHA, U1)],
            "v_mixed_claim": by_ext[("freehire", "fh-mix")],
            "v_mixed_url": by_ext[("freehire", "fh-url")],
            "v_ok": by_ext[("freehire", "fh-ok")],
            "v_amb": by_ext[("freehire", "fh-amb")],
            "v_closure": by_ext[("freehire", "fh-closure")],
            "v_alias_target": by_ext[(ALPHA, U4)],
        }
        alias_old = (
            session.execute(
                select(VacancyAlias).where(VacancyAlias.current_vacancy_id == ids["v_alias_target"])
            )
            .scalars()
            .first()
        )
        assert alias_old is not None
        ids["alias_old"] = alias_old.old_vacancy_id
        # Closure fact from the excluded namespace on a permitted vacancy.
        session.add(
            VacancyClosureFact(
                vacancy_id=ids["v_closure"],
                source_key=ALPHA,
                rule="synthetic_closure",
                attested_at=NOW,
                received_at=NOW,
                created_at=NOW,
            )
        )
        # Personal decisions: one on an excluded vacancy, one on a permitted one.
        alpha_occ = (
            session.execute(
                select(SourceOccurrence).where(
                    SourceOccurrence.source_key == ALPHA, SourceOccurrence.external_id == U1
                )
            )
            .scalars()
            .one()
        )
        ok_occ = (
            session.execute(
                select(SourceOccurrence).where(
                    SourceOccurrence.source_key == "freehire",
                    SourceOccurrence.external_id == "fh-ok",
                )
            )
            .scalars()
            .one()
        )
        session.add(
            VacancyDecision(
                state="saved",
                decided_at=NOW,
                vacancy_id=ids["v_alpha_only"],
                occurrence_id=alpha_occ.id,
            )
        )
        session.add(
            VacancyDecision(
                state="saved", decided_at=NOW, vacancy_id=ids["v_ok"], occurrence_id=ok_occ.id
            )
        )
        # Ingestion runs: one excluded-source run, one permitted run.
        session.add(
            IngestionRun(
                source_key=ALPHA,
                scope={"board": "alpha", "snapshot": "complete_board"},
                status="finished",
                outcome="completed",
                started_at=NOW,
                finished_at=NOW,
                max_pages=1,
                page_size=50,
                pages_committed=1,
                rows_seen=1,
                rows_inserted=1,
            )
        )
        session.add(
            IngestionRun(
                source_key="freehire",
                scope={"q": "software"},
                status="finished",
                outcome="completed",
                started_at=NOW,
                finished_at=NOW,
                max_pages=1,
                page_size=5,
                pages_committed=1,
                rows_seen=3,
                rows_inserted=3,
            )
        )
        session.commit()
    return ids


# ---------------------------------------------------------------------------
# Config validation (fail closed; no database)
# ---------------------------------------------------------------------------


def _write_config(tmp_path: Path, api_extra: str = "", extra_tables: str = "") -> Path:
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        "[database]\n"
        'url = "postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_test"\n'
        "\n[api]\n"
        'host = "127.0.0.1"\n'
        "port = 8000\n"
        f"{api_extra}\n"
        "\n[sources.freehire]\n"
        "enabled = false\n"
        'base_url = "https://freehire.test/api/v1/jobs/search"\n'
        "page_size = 5\n"
        'display_name = "Freehire"\n'
        'site_url = "https://freehire.test"\n'
        f"{extra_tables}\n"
    )
    return cfg


PRIVATE_API = (
    'deployment_mode = "tailscale-serve"\n'
    f'private_origin = "{ORIGIN}"\n'
    f'tailscale_owner_login = "{OWNER}"\n'
)


def test_exclusion_rejected_in_local_mode(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="tailscale-serve"):
        load_config(_write_config(tmp_path, 'private_excluded_namespaces = ["freehire"]\n'))


def test_exclusion_rejects_unknown_duplicate_and_malformed_keys(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not a configured"):
        load_config(
            _write_config(tmp_path, PRIVATE_API + 'private_excluded_namespaces = ["nope"]\n')
        )
    with pytest.raises(ValueError, match="more than once"):
        load_config(
            _write_config(
                tmp_path, PRIVATE_API + 'private_excluded_namespaces = ["freehire", "freehire"]\n'
            )
        )
    with pytest.raises(ValueError, match="valid namespace"):
        load_config(
            _write_config(tmp_path, PRIVATE_API + 'private_excluded_namespaces = ["Bad_Key"]\n')
        )
    with pytest.raises(ValueError, match="list of namespace strings"):
        load_config(
            _write_config(tmp_path, PRIVATE_API + 'private_excluded_namespaces = "freehire"\n')
        )
    with pytest.raises(ValueError):
        load_config(_write_config(tmp_path, PRIVATE_API + "private_excluded_namespaces = [1]\n"))


def test_exclusion_rejects_contradictory_live_allowlists(tmp_path: Path) -> None:
    tables = (
        "\n[sources.careersdenmark]\n"
        'kind = "careersdenmark"\n'
        "enabled = false\n"
        'base_url = "https://careersdenmark.dk/api/mcp"\n'
        "page_size = 5\n"
        'display_name = "Careers Denmark"\n'
        'site_url = "https://careersdenmark.dk"\n'
        "\n[live_lookup]\n"
        'search_allow = ["careersdenmark"]\n'
    )
    with pytest.raises(ValueError, match="live allowlist"):
        load_config(
            _write_config(
                tmp_path,
                PRIVATE_API + 'private_excluded_namespaces = ["careersdenmark"]\n',
                tables,
            )
        )


def test_exclusion_accepted_in_private_mode(tmp_path: Path) -> None:
    cfg = load_config(
        _write_config(tmp_path, PRIVATE_API + 'private_excluded_namespaces = ["freehire"]\n')
    )
    assert cfg.deployment == DEPLOYMENT
    assert cfg.private_excluded_namespaces == frozenset({"freehire"})


def test_no_exclusion_by_default(tmp_path: Path) -> None:
    assert load_config(_write_config(tmp_path)).private_excluded_namespaces is None
    assert load_config(_write_config(tmp_path, PRIVATE_API)).private_excluded_namespaces is None


# ---------------------------------------------------------------------------
# Catalog reads (private mode with exclusions)
# ---------------------------------------------------------------------------


def test_jobs_list_omits_excluded_before_totals(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    client = make_client(engine, session_factory, exclusions=make_exclusions())
    resp = client.get("/jobs", headers=H())
    assert resp.status_code == 200, resp.text
    body = resp.json()
    ids = {item["id"] for item in body["items"]}
    assert ids == {seeded["v_ok"], seeded["v_amb"]}
    assert body["total"] == 2
    text = resp.text
    for marker in (
        "Alpha",
        "Beta",
        "Mirror",
        "Closure Tied",
        U1,
        U2,
        U3,
        U4,
        "ashby-alpha",
        "ashby-beta",
    ):
        assert marker not in text, marker


def test_jobs_pagination_and_filtered_totals_exclude(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    client = make_client(engine, session_factory, exclusions=make_exclusions())
    page0 = client.get("/jobs?limit=1&offset=0", headers=H()).json()
    page1 = client.get("/jobs?limit=1&offset=1", headers=H()).json()
    assert page0["total"] == 2 and page1["total"] == 2
    assert page0["items"][0]["id"] != page1["items"][0]["id"]
    # Filtered totals never count excluded content.
    assert client.get("/jobs?source=ashby-alpha", headers=H()).json()["total"] == 0
    assert client.get("/jobs?source=ashby-beta", headers=H()).json()["total"] == 0
    free = client.get("/jobs?source=freehire", headers=H()).json()
    assert free["total"] == 2
    assert client.get("/jobs?q=Alpha", headers=H()).json()["total"] == 0
    assert client.get("/jobs?q=Permitted", headers=H()).json()["total"] == 1
    # Views and ranking run over the surviving set only.
    for view in ("all", "local", "remote", "combined"):
        body = client.get(f"/jobs?view={view}", headers=H()).json()
        assert body["total"] == len(body["items"]) <= 2
        assert all(item["id"] in {seeded["v_ok"], seeded["v_amb"]} for item in body["items"])
    rel = client.get("/jobs?order=relevance", headers=H()).json()
    assert rel["total"] == 2
    assert all(item["relevance"] is not None for item in rel["items"])
    # Inspection mode withholds the same vacancies.
    insp = client.get("/jobs?availability=inspect", headers=H()).json()
    assert {item["id"] for item in insp["items"]} == {seeded["v_ok"], seeded["v_amb"]}
    assert insp["total"] == 2


def test_detail_direct_and_aliased_excluded_are_404(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    client = make_client(engine, session_factory, exclusions=make_exclusions())
    for vid in (
        seeded["v_alpha_only"],
        seeded["v_mixed_claim"],
        seeded["v_mixed_url"],
        seeded["v_closure"],
        seeded["v_alias_target"],
        seeded["alias_old"],
    ):
        resp = client.get(f"/jobs/{vid}", headers=H())
        assert resp.status_code == 404, (vid, resp.status_code, resp.text)
        assert "Alpha" not in resp.text and "Beta" not in resp.text
    ok = client.get(f"/jobs/{seeded['v_ok']}", headers=H())
    assert ok.status_code == 200
    assert ok.json()["title"] == "Permitted Hybrid Role"
    # An aliased reference to a PERMITTED vacancy still resolves normally.
    insp = client.get(
        f"/jobs/{seeded['v_ok']}?availability=inspect&presentation=inspect", headers=H()
    )
    assert insp.status_code == 200


def test_typed_apply_link_withholds_a_vacancy_even_without_a_board_listing_link(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    with session_factory.begin() as session:
        permitted = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "fh-ok")
        ).scalar_one()
        permitted.apply_url = f"https://jobs.ashbyhq.com/alpha/{U1}/apply"

    client = make_client(engine, session_factory, exclusions=make_exclusions())
    detail = client.get(f"/jobs/{seeded['v_ok']}", headers=H())
    inventory = client.get("/catalog/summary", headers=H()).json()

    assert detail.status_code == 404
    assert inventory["total_vacancies"] == 1


def test_summary_excludes_excluded_content(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    client = make_client(engine, session_factory, exclusions=make_exclusions())
    resp = client.get("/catalog/summary", headers=H())
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total_vacancies"] == 2
    assert body["total_occurrences"] == 2
    assert [s["key"] for s in body["by_source"]] == ["freehire"]
    assert "Alpha" not in resp.text and "ashby-alpha" not in resp.text
    assert body["discoverable_vacancies"] == 2
    assert sum(body["by_work_mode"].values()) == 2
    assert sum(body["by_eligibility"].values()) == 2
    assert sum(body["by_availability"].values()) == 2


def test_ingestion_runs_and_sources_hide_excluded(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    client = make_client(engine, session_factory, exclusions=make_exclusions())
    runs = client.get("/ingestion-runs", headers=H())
    assert runs.status_code == 200
    keys = [item["source_key"] for item in runs.json()["items"]]
    assert keys == ["freehire"]
    assert runs.json()["total"] == 1
    filtered = client.get("/ingestion-runs?source=ashby-alpha", headers=H()).json()
    assert filtered["total"] == 0 and filtered["items"] == []
    sources = client.get("/sources", headers=H())
    assert sources.status_code == 200
    assert [s["key"] for s in sources.json()["items"]] == ["freehire"]
    assert "ashby-alpha" not in sources.text
    one = client.get("/sources/ashby-alpha", headers=H())
    assert one.status_code == 404
    assert client.get("/sources/freehire", headers=H()).status_code == 200


def test_permitted_source_health_uses_the_visible_inventory(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    client = make_client(engine, session_factory, exclusions=make_exclusions())
    with session_factory.begin() as session:
        mixed = session.execute(
            select(SourceOccurrence).where(SourceOccurrence.external_id == "fh-mix")
        ).scalar_one()
        mixed.last_observed_at = NOW + timedelta(hours=1)

    sources = client.get("/sources", headers=H()).json()["items"]
    one = client.get("/sources/freehire", headers=H()).json()
    assert sources == [one]
    assert one["occurrences"] == one["vacancies"] == 2
    assert datetime.fromisoformat(one["newest_observed_at"]) == NOW


def test_vacancy_page_reuses_its_exclusions_when_issuing_bases(
    engine: Engine, session_factory: sessionmaker, seeded, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0
    original = PrivateExclusions.vacancy_ids

    def counted(self, session):
        nonlocal calls
        calls += 1
        return original(self, session)

    monkeypatch.setattr(PrivateExclusions, "vacancy_ids", counted)
    client = make_client(engine, session_factory, exclusions=make_exclusions())
    result = client.get("/jobs?availability=inspect", headers=H())

    assert result.status_code == 200
    assert len(result.json()["items"]) == 2
    assert all(row["action_basis"] for row in result.json()["items"])
    assert calls == 1


# ---------------------------------------------------------------------------
# Review (list, bases, writes, undo)
# ---------------------------------------------------------------------------


def test_review_list_shows_excluded_only_as_content_free_reference(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    client = make_client(engine, session_factory, exclusions=make_exclusions())
    resp = client.get("/review?tab=saved", headers=H())
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["counts"]["saved"] == 2
    kinds = {item["kind"] for item in body["items"]}
    assert kinds == {"vacancy", "reference"}
    ref = next(item for item in body["items"] if item["kind"] == "reference")
    assert ref["reference"]["vacancy_id"] == seeded["v_alpha_only"]
    assert ref["basis"] == ""  # no action basis can be issued for it
    assert "Alpha" not in resp.text and U1 not in resp.text
    vac = next(item for item in body["items"] if item["kind"] == "vacancy")
    assert vac["job"]["id"] == seeded["v_ok"]
    assert vac["personal"]["basis"]  # unaffected rows keep their basis


def test_review_writes_cannot_act_on_excluded(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    client = make_client(engine, session_factory, exclusions=make_exclusions())
    # No basis is issued for an excluded handle (detail is 404 anyway), and a
    # forged basis is rejected.
    resp = client.put(
        f"/review/vacancies/{seeded['v_alpha_only']}",
        json={"state": "dismissed", "basis": "v1.forged.forged"},
        headers=WH(),
    )
    assert resp.status_code == 409, resp.text
    with session_factory() as session:
        states = {d.vacancy_id: d.state for d in session.execute(select(VacancyDecision)).scalars()}
    assert states[seeded["v_alpha_only"]] == "saved"  # unchanged
    # The aliased handle into the excluded vacancy is equally inert.
    resp = client.put(
        f"/review/vacancies/{seeded['alias_old']}",
        json={"state": "dismissed", "basis": "v1.forged.forged"},
        headers=WH(),
    )
    assert resp.status_code == 409
    # Clearing the withheld reference decision is refused too.
    ref_id = None
    body = client.get("/review?tab=saved", headers=H()).json()
    ref = next(item for item in body["items"] if item["kind"] == "reference")
    ref_id = ref["decision_id"]
    resp = client.put(
        f"/review/decisions/{ref_id}",
        json={"state": "unreviewed", "basis": "v1.forged.forged"},
        headers=WH(),
    )
    assert resp.status_code in (409, 422), resp.text


def test_unaffected_review_contract_and_undo_outcome_unchanged(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    client = make_client(engine, session_factory, exclusions=make_exclusions())
    detail = client.get(f"/jobs/{seeded['v_ok']}", headers=H())
    assert detail.status_code == 200
    basis = detail.json()["action_basis"]
    assert basis
    # The seeded `saved` decision is cleared (restore), then re-decided as
    # dismissed — the full M07A contract still works for unaffected rows.
    resp = client.put(
        f"/review/vacancies/{seeded['v_ok']}",
        json={"state": "unreviewed", "basis": basis},
        headers=WH(),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["changed"] is True and resp.json()["state"] == "unreviewed"
    receipt = resp.json()["undo_receipt"]
    assert receipt
    basis2 = client.get(f"/jobs/{seeded['v_ok']}", headers=H()).json()["action_basis"]
    resp = client.put(
        f"/review/vacancies/{seeded['v_ok']}",
        json={"state": "dismissed", "basis": basis2},
        headers=WH(),
    )
    assert resp.status_code == 200, resp.text
    result = resp.json()
    assert result["changed"] is True and result["state"] == "dismissed"
    receipt2 = result["undo_receipt"]
    assert receipt2 and receipt2 != receipt
    # Effective dismissal leaves the discovery feed (unaffected behavior).
    assert seeded["v_ok"] not in {
        item["id"] for item in client.get("/jobs", headers=H()).json()["items"]
    }
    undo = client.post("/review/undo", json={"receipt": receipt2}, headers=WH())
    assert undo.status_code == 200, undo.text
    assert undo.json()["changed"] is True and undo.json()["state"] == "unreviewed"
    assert seeded["v_ok"] in {
        item["id"] for item in client.get("/jobs", headers=H()).json()["items"]
    }


def test_reference_undo_stays_unavailable_after_its_handle_is_withheld(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    client = make_client(engine, session_factory, exclusions=make_exclusions())
    with session_factory.begin() as session:
        session.execute(
            select(VacancyDecision).where(VacancyDecision.vacancy_id == seeded["v_ok"])
        ).scalar_one().occurrence_id = None
    references = client.get("/review?tab=saved", headers=H()).json()["items"]
    row = next(item for item in references if item["reference"]["vacancy_id"] == seeded["v_ok"])
    action = client.put(
        f"/review/decisions/{row['decision_id']}",
        json={"state": "unreviewed", "basis": row["basis"]},
        headers=WH(),
    )
    assert action.status_code == 200
    receipt = action.json()["undo_receipt"]
    with session_factory.begin() as session:
        session.add(
            VacancyClosureFact(
                vacancy_id=seeded["v_ok"],
                source_key=ALPHA,
                rule="synthetic_board_closure",
                attested_at=NOW,
                received_at=NOW,
                created_at=NOW,
            )
        )

    undo = client.post("/review/undo", json={"receipt": receipt}, headers=WH())

    assert undo.status_code == 409
    with session_factory() as session:
        assert (
            session.execute(
                select(VacancyDecision).where(VacancyDecision.vacancy_id == seeded["v_ok"])
            ).scalar_one_or_none()
            is None
        )


def test_undo_cannot_reattach_excluded_occurrence_reference(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    from roleradar.api.review import ReviewWriter
    from roleradar.catalog.decisions import occurrence_reference_lawful

    exclusions = make_exclusions()
    writer = ReviewWriter(
        engine, session_factory, make_sources(), lambda: NOW, exclusions=exclusions
    )
    with session_factory() as session:
        alpha_occ = (
            session.execute(
                select(SourceOccurrence).where(
                    SourceOccurrence.source_key == ALPHA, SourceOccurrence.external_id == U1
                )
            )
            .scalars()
            .one()
        )
        # No action basis is issued for an excluded handle.
        assert writer.issue_vacancy_basis(session, seeded["v_alpha_only"], NOW) is None
        assert writer.issue_vacancy_basis(session, seeded["alias_old"], NOW) is None
        # Undo recreation of an excluded-tied occurrence reference detaches it.
        withheld = exclusions.occurrence_tied
        mc = exclusions.matching.with_persisted_boards(session)
        assert withheld(alpha_occ, mc)
        from roleradar.catalog.policies import restricted_sources

        restricted = restricted_sources(session, make_sources())
        assert (
            occurrence_reference_lawful(
                session, alpha_occ.id, NOW, restricted, occ_withheld=lambda o: withheld(o, mc)
            )
            is None
        )
        ok_occ = (
            session.execute(
                select(SourceOccurrence).where(
                    SourceOccurrence.source_key == "freehire",
                    SourceOccurrence.external_id == "fh-ok",
                )
            )
            .scalars()
            .one()
        )
        assert (
            occurrence_reference_lawful(
                session, ok_occ.id, NOW, restricted, occ_withheld=lambda o: withheld(o, mc)
            )
            == ok_occ.id
        )


# ---------------------------------------------------------------------------
# Live allowlists
# ---------------------------------------------------------------------------


def _live_registry():
    return parse_registry(
        [
            {
                "key": "alpha-co",
                "display_name": "Alpha Co",
                "evidence": [{"date": "2026-12-01", "kind": "synthetic", "ref": "synthetic"}],
            }
        ],
        [
            {
                "namespace": ALPHA,
                "employer": "alpha-co",
                "vendor": "ashby",
                "endpoint_family": "posting-api",
                "region": "global",
                "tenant": "alpha",
                "state": "enabled",
                "snapshot_capable": True,
                "evidence": [{"date": "2026-12-01", "kind": "synthetic", "ref": "synthetic"}],
            }
        ],
    )


def test_live_service_never_lists_or_dispatches_excluded(engine: Engine) -> None:
    from roleradar.live.service import (
        LiveLookupService,
        LiveSourceNotAllowedError,
    )

    service = LiveLookupService(
        engine,
        sources=make_sources(),
        registry=_live_registry(),
        matching=MC,
        request_groups=(),
        http=HttpBudgets(),
        settings=LiveLookupSettings(allow=[ALPHA]),
        excluded_namespaces=EXCLUDED,
    )
    assert [b.key for b in service.boards()] == []
    assert [s.key for s in service.search_sources()] == []
    with pytest.raises(LiveSourceNotAllowedError):
        service.lookup(ALPHA)
    with pytest.raises(LiveSourceNotAllowedError):
        service.search(ALPHA, query="x", area="", pages=1)


# ---------------------------------------------------------------------------
# Ordinary local view is preserved
# ---------------------------------------------------------------------------


def test_local_mode_without_exclusions_shows_everything(
    engine: Engine, session_factory: sessionmaker, seeded
) -> None:
    client = make_client(engine, session_factory, exclusions=None, private=False)
    body = client.get("/jobs").json()
    ids = {item["id"] for item in body["items"]}
    # The ordinary local view is unchanged: excluded-tied vacancies (here:
    # everything except the two permitted ones) are all visible.
    for key in ("v_alpha_only", "v_mixed_claim", "v_mixed_url", "v_ok", "v_amb"):
        assert seeded[key] in ids, key
    insp = client.get("/jobs?availability=inspect").json()
    assert insp["total"] == 7  # incl. the closure-tied vacancy
    detail = client.get(f"/jobs/{seeded['v_alpha_only']}")
    assert detail.status_code == 200
    assert detail.json()["title"] == "Alpha Only Role"
    # An aliased handle resolves normally in local mode.
    alias_resp = client.get(f"/jobs/{seeded['alias_old']}")
    assert alias_resp.status_code == 200
    assert alias_resp.json()["resolved_from"] == seeded["alias_old"]
    summary = client.get("/catalog/summary").json()
    assert {s["key"] for s in summary["by_source"]} == {"freehire", ALPHA, BETA}
    sources = client.get("/sources").json()
    assert {s["key"] for s in sources["items"]} == {"freehire", ALPHA, BETA}
    runs = client.get("/ingestion-runs").json()
    assert {item["source_key"] for item in runs["items"]} == {"freehire", ALPHA}
