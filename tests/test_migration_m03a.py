"""M03A migration test: a populated 0003_operational_state catalog upgrades to
0004_identity_and_erasure with legacy matches migrated, restricted (URL-shaped)
data scrubbed everywhere, absorbed handles recovered as aliases where uniquely
supported, the removal audit allowlisted, and the valid Himalayas row's key and
link surviving upgrade and replay.

Runs against its own disposable database (created/dropped by the test); the
shared test database is untouched. Mirrors the release-evidence requirement for
a populated synthetic 0003 upgrade.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime

import psycopg
import pytest
from alembic.config import Config as AlembicConfig
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import sessionmaker

from alembic import command
from roleradar.catalog.planner import MatchingConfig, reconcile
from roleradar.catalog.service import apply_page
from roleradar.domain import ObservationPage, SourceObservation, WorkMode
from roleradar.models import (
    MatchEdge,
    OccurrenceRemoval,
    SourceOccurrence,
    Vacancy,
    VacancyAlias,
    VacancyState,
)

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 3, 18, 0, 0, tzinfo=UTC)
TEST_URL = os.environ.get(
    "ROLERADAR_TEST_DATABASE_URL",
    "postgresql+psycopg://roleradar:roleradar@127.0.0.1:5432/roleradar_test",
)
MIG_DB = "roleradar_m03a_migration"
MIG_URL = TEST_URL.rsplit("/", 1)[0] + f"/{MIG_DB}"
# psycopg.connect wants a driverless URL.
ADMIN_URL = (
    TEST_URL.replace("postgresql+psycopg://", "postgresql://").rsplit("/", 1)[0] + "/postgres"
)

HIM_EXPIRED_URL = "https://himalayas.app/job/expired-secret-1"
HIM_VALID_URL = "https://himalayas.app/job/valid-secret-2"
UUID1 = "11111111-1111-4111-8111-111111111111"

pytestmark = pytest.mark.skipif(
    os.environ.get("ROLERADAR_SKIP_MIGRATION_TEST") == "1",
    reason="migration test disabled",
)


def _alembic(url: str) -> AlembicConfig:
    cfg = AlembicConfig("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def _scan_for(engine, needle: str) -> list[str]:
    hits: list[str] = []
    with engine.connect() as conn:
        cols = conn.execute(
            text(
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND data_type IN "
                "('text', 'character varying', 'jsonb')"
            )
        ).fetchall()
        for table, column in cols:
            n = conn.execute(
                text(f'SELECT count(*) FROM "{table}" WHERE "{column}"::text LIKE :n'),
                {"n": f"%{needle}%"},
            ).scalar_one()
            if n:
                hits.append(f"{table}.{column}:{n}")
    return hits


def test_populated_0003_upgrade_scrubs_and_migrates() -> None:
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {MIG_DB} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {MIG_DB}")
    try:
        # 1. Build a 0003-state catalog.
        command.upgrade(_alembic(MIG_URL), "0003_operational_state")
        eng = create_engine(MIG_URL)
        sf = sessionmaker(bind=eng)

        def ins_vacancy(title: str, mode: str) -> int:
            with sf() as s:
                s.execute(
                    text(
                        "INSERT INTO vacancies (title, work_mode, denmark_eligibility, "
                        "created_at, updated_at) VALUES (:t, :m, 'unknown', :now, :now)"
                    ),
                    {"t": title, "m": mode, "now": NOW},
                )
                s.commit()
                return int(s.execute(select(func.max(Vacancy.id))).scalar_one())

        def ins_occ(
            source: str,
            ext: str,
            vac: int,
            *,
            title: str,
            mode: str,
            tier: int = 1,
            url: str | None = None,
            upstream: tuple[str, str] | None = None,
            expires: datetime | None = None,
        ) -> None:
            with sf() as s:
                s.execute(
                    text(
                        "INSERT INTO source_occurrences (source_key, external_id, vacancy_id, "
                        "title, work_mode, authority_tier, first_observed_at, last_observed_at, "
                        "listing_url, upstream_source, upstream_external_id, expires_at, "
                        "expires_at_precision) VALUES (:src, :ext, :v, :t, :m, :tier, :now, "
                        ":now, :url, :us, :ue, :exp, :prec)"
                    ),
                    {
                        "src": source,
                        "ext": ext,
                        "v": vac,
                        "t": title,
                        "m": mode,
                        "tier": tier,
                        "now": NOW,
                        "url": url,
                        "us": upstream[0] if upstream else None,
                        "ue": upstream[1] if upstream else None,
                        "exp": expires,
                        "prec": "second" if expires is not None else None,
                    },
                )
                s.commit()

        def ins_match(
            occ_ext: str, src: int, tgt: int, kind: str, ev: str, *, reversed_: bool
        ) -> None:
            with sf() as s:
                s.execute(
                    text(
                        "INSERT INTO vacancy_matches (occurrence_id, source_vacancy_id, "
                        "target_vacancy_id, evidence_kind, evidence, created_at, reversed_at) "
                        "VALUES ((SELECT id FROM source_occurrences WHERE external_id = :e), "
                        ":src, :tgt, :kind, CAST(:ev AS jsonb), :now, :rev)"
                    ),
                    {
                        "e": occ_ext,
                        "src": src,
                        "tgt": tgt,
                        "kind": kind,
                        "ev": ev,
                        "now": NOW,
                        "rev": NOW if reversed_ else None,
                    },
                )
                s.commit()

        # Multi-occurrence group: ashby board row + freehire mirror absorbed by
        # an M02 match whose snapshot carries a RESTRICTED himalayas URL.
        v1 = ins_vacancy("Board Role", "onsite")
        ins_occ(
            "ashby-teton",
            UUID1,
            v1,
            title="Board Role",
            mode="onsite",
            tier=0,
            url=f"https://jobs.ashbyhq.com/teton/{UUID1}",
        )
        v2 = ins_vacancy("Mirror Role", "remote")
        ins_occ(
            "freehire",
            "fh-1",
            v2,
            title="Mirror Role",
            mode="remote",
            upstream=("ashby", f"teton:{UUID1}"),
        )
        absorbed_ev = (
            '{"rule": "upstream_board_id", "upstream_source": "ashby", "board": "teton", '
            f'"board_external_id": "{UUID1}", "target_source_key": "ashby-teton", '
            f'"foreign_occurrence": "ashby-teton:{UUID1}", '
            f'"absorbed_vacancy": {{"id": {v2}, "title": "Mirror Role", '
            f'"listing_url": "{HIM_EXPIRED_URL}"}}}}'
        )
        ins_match("fh-1", v2, v1, "upstream_board_id", absorbed_ev, reversed_=False)
        # M02 moved the occurrence into the target and deleted the emptied
        # source vacancy (its claims lived on in the absorbed snapshot).
        with sf() as s:
            s.execute(
                text("UPDATE source_occurrences SET vacancy_id = :tgt WHERE external_id = 'fh-1'"),
                {"tgt": v1},
            )
            s.execute(text("DELETE FROM vacancies WHERE id = :v"), {"v": v2})
            s.commit()
        # A reversed match whose evidence references a restricted URL as the
        # foreign endpoint (must be scrubbed, not migrated).
        ins_occ(
            "jobicy", "j-1", v1, title="J Role", mode="remote", url="https://jobicy.com/jobs/9001"
        )
        restricted_ev = (
            f'{{"rule": "canonical_listing_url", "url": "{HIM_EXPIRED_URL}", '
            f'"foreign_occurrence": "himalayas:{HIM_EXPIRED_URL}"}}'
        )
        ins_match("j-1", v1, v1, "canonical_listing_url", restricted_ev, reversed_=True)
        # Legacy removal audit row carrying a restricted payload.
        with sf() as s:
            s.execute(
                text(
                    "INSERT INTO occurrence_removals (source_key, external_id, vacancy_id, "
                    "reason, detail, removed_at) VALUES ('himalayas', :ext, :v, "
                    "'provider_expired', CAST(:d AS jsonb), :now)"
                ),
                {
                    "ext": HIM_EXPIRED_URL,
                    "v": v1,
                    "now": NOW,
                    "d": (
                        f'{{"external_id": "{HIM_EXPIRED_URL}", "listing_url": '
                        f'"{HIM_EXPIRED_URL}", "vacancy_deleted": true, "matches": []}}'
                    ),
                },
            )
            s.commit()
        # One expired and one valid Himalayas row (URL-shaped external IDs).
        for ext, exp in (
            (HIM_EXPIRED_URL, datetime(2026, 11, 1, tzinfo=UTC)),
            (HIM_VALID_URL, datetime(2026, 12, 20, tzinfo=UTC)),
        ):
            hv = ins_vacancy("H Role", "remote")
            ins_occ("himalayas", ext, hv, title="H Role", mode="remote", url=ext, expires=exp)
        assert _scan_for(eng, "expired-secret-1"), "restricted value present before upgrade"

        # 2. Upgrade to head.
        command.upgrade(_alembic(MIG_URL), "head")
        command.upgrade(_alembic(MIG_URL), "head")  # idempotent at head

        mc = MatchingConfig(
            provider_hosts=frozenset(
                {"himalayas.app", "freehire.me", "jobicy.com", "jobs.ashbyhq.com"}
            ),
            matchable_sources=frozenset({"ashby-teton", "freehire", "jobicy"}),
        )
        with sf() as s:
            # The schema migration scrubs restricted values from match evidence
            # and the removal audit (vacancy_matches is dropped entirely); the
            # stored occurrence row itself is removed by retention enforcement
            # (next step), which is the supported purge path.
            assert _scan_for(eng, "expired-secret-1") == [
                "source_occurrences.external_id:1",
                "source_occurrences.listing_url:1",
            ] or all(
                h.startswith(("source_occurrences",)) for h in _scan_for(eng, "expired-secret-1")
            )

            # Legacy active match migrated to a typed edge with explicit endpoints.
            edges = s.execute(select(MatchEdge)).scalars().all()
            assert len(edges) == 1
            assert edges[0].rule == "upstream_board_id"
            assert {edges[0].a_source, edges[0].b_source} == {"ashby-teton", "freehire"}
            assert edges[0].evidence.get("migrated_from") == "vacancy_matches"
            # The reversed URL-endpoint match was scrubbed, not migrated.
            # Absorbed handle recovered as a resolvable alias.
            alias = s.get(VacancyAlias, v2)
            assert (
                alias is not None and alias.state == "resolvable" and alias.current_vacancy_id == v1
            )
            # Removal audit is allowlist-only counts.
            removal = s.execute(select(OccurrenceRemoval)).scalar_one()
            assert removal.source_key == "himalayas" and removal.reason == "provider_expired"
            assert removal.occurrences_removed == 1 and removal.vacancies_emptied == 1
            # The valid Himalayas row's key and link survive the upgrade.
            valid = s.execute(
                select(SourceOccurrence).where(SourceOccurrence.external_id == HIM_VALID_URL)
            ).scalar_one()
            assert valid.listing_url == HIM_VALID_URL
            # Retention purge (remove_expired) erases the expired row and all
            # derived/audit traces of it.
            from roleradar.catalog.retention import enforce_retention
            from roleradar.config import RetentionPolicy, SourceConfig

            him_cfg = SourceConfig(
                source_key="himalayas",
                enabled=True,
                base_url="https://himalayas.app/jobs/api/search",
                page_size=20,
                display_name="Himalayas",
                site_url="https://himalayas.app",
                auto_match=False,
                retention=RetentionPolicy(remove_expired=True),
            )
            report = enforce_retention(s, him_cfg, LATER, matching=mc)
            s.commit()
            assert report.removed == 1
            # Now no restricted value survives ANYWHERE (no hash/snapshot either).
            assert _scan_for(eng, "expired-secret-1") == []
            cols = {
                r[0]
                for r in eng.connect()
                .execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name = 'occurrence_removals'"
                    )
                )
                .fetchall()
            }
            assert "external_id" not in cols and "detail" not in cols and "vacancy_id" not in cols
            # Handles backfilled: anchor + first_discovered_at set, title nullable.
            vac = s.get(Vacancy, v1)
            assert vac.anchor_occurrence_id is not None
            assert vac.first_discovered_at == NOW
            assert vac.state == VacancyState.ACTIVE

        # 3. Reconcile the upgraded catalog under the M03A planner (himalayas
        # excluded): legacy membership recomputed from positive evidence only.
        with sf() as s:
            _stats = reconcile(s, mc, LATER)
            s.commit()
        with sf() as s:
            by_vac: dict[int, set[str]] = {}
            for o in s.execute(select(SourceOccurrence)).scalars():
                by_vac.setdefault(o.vacancy_id, set()).add(f"{o.source_key}:{o.external_id}")
            parts = sorted((frozenset(v) for v in by_vac.values()), key=lambda p: sorted(p))
            # ashby-teton + freehire share the board posting key; jobicy (whose
            # only link was the scrubbed reversed URL match) is its own group;
            # the himalayas rows never auto-match.
            assert frozenset({f"ashby-teton:{UUID1}", "freehire:fh-1"}) in parts
            assert frozenset({"jobicy:j-1"}) in parts
            assert frozenset({"himalayas:" + HIM_VALID_URL}) in parts

        # 4. Replay of the valid himalayas row keeps its key, link and first
        #    observation (no reassignment, no resurrection of the erased one).
        with sf() as s:
            apply_page(
                s,
                "himalayas",
                ObservationPage(
                    observations=[
                        SourceObservation(
                            external_id=HIM_VALID_URL,
                            title="H Role (updated)",
                            work_mode=WorkMode.REMOTE,
                            listing_url=HIM_VALID_URL,
                        )
                    ]
                ),
                LATER,
                matching=mc,
            )
            s.commit()
        with sf() as s:
            occ = s.execute(
                select(SourceOccurrence).where(SourceOccurrence.external_id == HIM_VALID_URL)
            ).scalar_one()
            assert occ.title == "H Role (updated)"
            assert occ.first_observed_at == NOW and occ.last_observed_at == LATER
            assert occ.listing_url == HIM_VALID_URL
            assert (
                s.execute(
                    select(func.count(SourceOccurrence.id)).where(
                        SourceOccurrence.external_id == HIM_EXPIRED_URL
                    )
                ).scalar_one()
                == 0
            )
        eng.dispose()
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {MIG_DB} WITH (FORCE)")
