"""identity and erasure: stable handles, planner evidence, rejections, scrubbed audit

Revision ID: 0004_identity_and_erasure
Revises: 0003_operational_state
Create Date: 2026-12-03

M03A (ADR 0004, supersedes the merge/reversal/retention mechanics of ADR 0002
and M02C-M02D):

- `vacancies` gains stable-handle state: `state` (active/content_free),
  `anchor_occurrence_id` (SET NULL), `first_discovered_at` (backfilled from the
  earliest member first-observation), `field_provenance`, and `title` becomes
  nullable so a content-free handle never carries an invented title. Existing
  handles are backfilled in place; no ID is reassigned by title.
- `match_edges` replaces `vacancy_matches`: typed minimal evidence with
  explicit canonically-ordered occurrence endpoints on BOTH sides, rule and
  rule_version. Active legacy match rows are migrated (endpoints reconstructed
  from their evidence; rows whose endpoints are URL-shaped restricted data are
  scrubbed, not migrated). The M02 snapshot-based reversal is retired: the
  `vacancy_matches` table (including absorbed-vacancy snapshots) is dropped.
- `vacancy_aliases` keeps absorbed handles resolvable: recovered from legacy
  absorbed-vacancy snapshots where uniquely supported; ambiguous claims are
  marked review_needed.
- `match_rejections` stores durable unordered occurrence-pair rejections
  (pair or partition cross-pairs).
- `occurrence_removals` is rebuilt around the allowlist (source namespace,
  operation time, reason, counts): legacy rows are converted to scrubbed
  count-only rows and the `external_id` / `vacancy_id` / `detail` columns
  (which carried listing URLs, external IDs and evidence snapshots) are
  dropped.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy import text

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0004_identity_and_erasure"
down_revision: str | None = "0003_operational_state"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _looks_like_url(value: str) -> bool:
    return value.startswith("http://") or value.startswith("https://")


def _canonical_pair(
    a_source: str, a_external_id: str, b_source: str, b_external_id: str
) -> tuple[tuple[str, str], tuple[str, str]]:
    first = (a_source, a_external_id)
    second = (b_source, b_external_id)
    return (first, second) if first <= second else (second, first)


def upgrade() -> None:
    # --- vacancies: stable handle columns ---------------------------------
    op.add_column(
        "vacancies",
        sa.Column("state", sa.String(length=20), nullable=False, server_default="active"),
    )
    op.add_column(
        "vacancies",
        sa.Column("anchor_occurrence_id", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "vacancies", sa.Column("first_discovered_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "vacancies", sa.Column("field_provenance", sa.dialects.postgresql.JSONB(), nullable=True)
    )
    op.execute(
        "ALTER TABLE vacancies ADD CONSTRAINT fk_vacancy_anchor "
        "FOREIGN KEY (anchor_occurrence_id) REFERENCES source_occurrences(id) ON DELETE SET NULL"
    )
    op.alter_column("vacancies", "title", existing_type=sa.Text(), nullable=True)
    op.create_index("ix_vacancy_state", "vacancies", ["state"])

    # Backfill permitted timestamps and anchors in place (no reassignment):
    # first discovery = earliest member first-observation; anchor = earliest
    # observed member (stable tie: lowest occurrence id).
    op.execute(
        text(
            "UPDATE vacancies v SET first_discovered_at = s.min_first FROM ("
            "  SELECT vacancy_id, min(first_observed_at) AS min_first "
            "  FROM source_occurrences GROUP BY vacancy_id"
            ") s WHERE s.vacancy_id = v.id"
        )
    )
    op.execute(
        text(
            "UPDATE vacancies v SET anchor_occurrence_id = s.occ_id FROM ("
            "  SELECT DISTINCT ON (vacancy_id) vacancy_id, id AS occ_id "
            "  FROM source_occurrences ORDER BY vacancy_id, first_observed_at, id"
            ") s WHERE s.vacancy_id = v.id"
        )
    )

    # --- match_edges / match_rejections / vacancy_aliases -------------------
    op.create_table(
        "match_edges",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column(
            "vacancy_id",
            sa.BigInteger(),
            sa.ForeignKey("vacancies.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("a_source", sa.String(length=50), nullable=False),
        sa.Column("a_external_id", sa.Text(), nullable=False),
        sa.Column("b_source", sa.String(length=50), nullable=False),
        sa.Column("b_external_id", sa.Text(), nullable=False),
        sa.Column("rule", sa.String(length=50), nullable=False),
        sa.Column("rule_version", sa.String(length=20), nullable=False),
        sa.Column("evidence", sa.dialects.postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "vacancy_id",
            "a_source",
            "a_external_id",
            "b_source",
            "b_external_id",
            "rule",
            name="uq_match_edge",
        ),
    )
    op.create_index("ix_match_edge_vacancy", "match_edges", ["vacancy_id"])
    op.create_index("ix_match_edge_a", "match_edges", ["a_source", "a_external_id"])
    op.create_index("ix_match_edge_b", "match_edges", ["b_source", "b_external_id"])

    op.create_table(
        "match_rejections",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("a_source", sa.String(length=50), nullable=False),
        sa.Column("a_external_id", sa.Text(), nullable=False),
        sa.Column("b_source", sa.String(length=50), nullable=False),
        sa.Column("b_external_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False, server_default="pair"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "a_source", "a_external_id", "b_source", "b_external_id", name="uq_match_rejection_pair"
        ),
    )
    op.create_index("ix_match_rejection_a", "match_rejections", ["a_source", "a_external_id"])
    op.create_index("ix_match_rejection_b", "match_rejections", ["b_source", "b_external_id"])

    op.create_table(
        "vacancy_aliases",
        sa.Column("old_vacancy_id", sa.BigInteger(), nullable=False),
        sa.Column("current_vacancy_id", sa.BigInteger(), nullable=True),
        sa.Column("anchor_occurrence_id", sa.BigInteger(), nullable=True),
        sa.Column("state", sa.String(length=20), nullable=False, server_default="resolvable"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("old_vacancy_id"),
        sa.ForeignKey("current_vacancy_id", "vacancies.id", ondelete="SET NULL"),
        sa.ForeignKey("anchor_occurrence_id", "source_occurrences.id", ondelete="SET NULL"),
    )

    # --- migrate legacy vacancy_matches into typed edges + aliases ----------
    bind = op.get_bind()
    rows = bind.execute(
        text(
            "SELECT m.id, m.occurrence_id, m.target_vacancy_id, m.evidence_kind, "
            "m.evidence, m.created_at, m.reversed_at, o.source_key, o.external_id "
            "FROM vacancy_matches m JOIN source_occurrences o ON o.id = m.occurrence_id"
        )
    ).fetchall()
    edge_rows: list[tuple] = []
    alias_claims: dict[int, list[tuple[int, int, datetime]]] = {}
    for row in rows:
        (
            _match_id,
            occurrence_id,
            target_vacancy_id,
            evidence_kind,
            evidence,
            created_at,
            reversed_at,
            occ_source,
            occ_external,
        ) = row
        evidence = evidence if isinstance(evidence, dict) else {}
        # Recover an absorbed handle from the legacy snapshot ONLY as an
        # alias claim (the snapshot itself is dropped, never migrated).
        absorbed = evidence.get("absorbed_vacancy")
        if isinstance(absorbed, dict) and isinstance(absorbed.get("id"), int):
            old_id = int(absorbed["id"])
            if old_id != target_vacancy_id:
                alias_claims.setdefault(old_id, []).append(
                    (target_vacancy_id, occurrence_id, created_at)
                )
        if reversed_at is not None:
            continue  # reversed decisions are history; rejections are the M03 mechanism
        # Reconstruct the foreign endpoint from typed evidence fields.
        foreign: tuple[str, str] | None = None
        target_source = evidence.get("target_source_key")
        board_external = evidence.get("board_external_id")
        if isinstance(target_source, str) and isinstance(board_external, str):
            foreign = (target_source, board_external)
        else:
            raw_foreign = evidence.get("foreign_occurrence")
            if isinstance(raw_foreign, str) and ":" in raw_foreign:
                src, _, ext = raw_foreign.partition(":")
                foreign = (src, ext)
        own = (occ_source, occ_external)
        if foreign is None or foreign == own:
            continue
        # Scrub restricted URL-shaped endpoints instead of preserving them.
        if _looks_like_url(own[1]) or _looks_like_url(foreign[1]):
            continue
        (a_source, a_external), (b_source, b_external) = _canonical_pair(
            own[0], own[1], foreign[0], foreign[1]
        )
        rule = str(evidence_kind)
        minimal = {"rule": evidence.get("rule", rule), "migrated_from": "vacancy_matches"}
        edge_rows.append(
            (
                target_vacancy_id,
                a_source,
                a_external,
                b_source,
                b_external,
                rule,
                "0002",
                minimal,
                created_at,
            )
        )
    if edge_rows:
        bind.execute(
            text(
                "INSERT INTO match_edges "
                "(vacancy_id, a_source, a_external_id, b_source, b_external_id, rule, "
                "rule_version, evidence, created_at) "
                "VALUES (:vacancy_id, :a_source, :a_external, :b_source, :b_external, "
                ":rule, :rule_version, CAST(:evidence AS jsonb), :created_at)"
            ),
            [
                {
                    "vacancy_id": r[0],
                    "a_source": r[1],
                    "a_external": r[2],
                    "b_source": r[3],
                    "b_external": r[4],
                    "rule": r[5],
                    "rule_version": r[6],
                    "evidence": json.dumps(r[7]),
                    "created_at": r[8],
                }
                for r in edge_rows
            ],
        )
    # Aliases: only where the old ID no longer exists as a live handle and the
    # claim is unique; multiple claimants -> review_needed.
    live_ids = {r[0] for r in bind.execute(text("SELECT id FROM vacancies")).fetchall()}
    now = datetime.now(UTC)
    for old_id, claims in alias_claims.items():
        if old_id in live_ids:
            continue
        target_vacancy_id, occurrence_id, created_at = claims[0]
        # Uniquely supported = every legacy claim agrees on (target, anchor).
        distinct = {(t, a) for t, a, _ in claims}
        state = "resolvable" if len(distinct) == 1 else "review_needed"
        bind.execute(
            text(
                "INSERT INTO vacancy_aliases "
                "(old_vacancy_id, current_vacancy_id, anchor_occurrence_id, state, created_at) "
                "VALUES (:old, :current, :anchor, :state, :created) "
                "ON CONFLICT (old_vacancy_id) DO UPDATE SET state = 'review_needed'"
            ),
            {
                "old": old_id,
                "current": target_vacancy_id,
                "anchor": occurrence_id,
                "state": state,
                "created": created_at or now,
            },
        )

    op.drop_index("uq_active_match_per_occurrence", table_name="vacancy_matches")
    op.drop_index("ix_vacancy_match_target", table_name="vacancy_matches")
    op.drop_index("ix_vacancy_match_occurrence", table_name="vacancy_matches")
    op.drop_table("vacancy_matches")

    # --- occurrence_removals: allowlist rebuild -----------------------------
    for col in (
        "occurrences_removed",
        "vacancies_emptied",
        "match_edges_removed",
        "rejections_scrubbed",
    ):
        op.add_column(
            "occurrence_removals",
            sa.Column(col, sa.Integer(), nullable=False, server_default="0"),
        )
    legacy = bind.execute(
        text("SELECT id, detail FROM occurrence_removals WHERE detail IS NOT NULL")
    ).fetchall()
    for row_id, detail in legacy:
        detail = detail if isinstance(detail, dict) else {}
        vacancies_emptied = 1 if detail.get("vacancy_deleted") else 0
        matches = detail.get("matches")
        match_edges_removed = len(matches) if isinstance(matches, list) else 0
        bind.execute(
            text(
                "UPDATE occurrence_removals SET occurrences_removed = 1, "
                "vacancies_emptied = :ve, match_edges_removed = :me, rejections_scrubbed = 0 "
                "WHERE id = :id"
            ),
            {"id": row_id, "ve": vacancies_emptied, "me": match_edges_removed},
        )
    # Drop the content-bearing columns: external_id, vacancy_id and the
    # legacy snapshot payload `detail` are scrubbed by this migration.
    op.drop_column("occurrence_removals", "detail")
    op.drop_column("occurrence_removals", "vacancy_id")
    op.drop_column("occurrence_removals", "external_id")


def downgrade() -> None:
    op.add_column("occurrence_removals", sa.Column("external_id", sa.Text(), nullable=True))
    op.add_column("occurrence_removals", sa.Column("vacancy_id", sa.BigInteger(), nullable=True))
    op.add_column(
        "occurrence_removals",
        sa.Column("detail", sa.dialects.postgresql.JSONB(), nullable=True),
    )
    for col in (
        "occurrences_removed",
        "vacancies_emptied",
        "match_edges_removed",
        "rejections_scrubbed",
    ):
        op.drop_column("occurrence_removals", col)
    op.create_table(
        "vacancy_matches",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column(
            "occurrence_id",
            sa.BigInteger(),
            sa.ForeignKey("source_occurrences.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_vacancy_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "target_vacancy_id",
            sa.BigInteger(),
            sa.ForeignKey("vacancies.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("evidence_kind", sa.String(length=50), nullable=False),
        sa.Column("evidence", sa.dialects.postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reversed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_vacancy_match_occurrence", "vacancy_matches", ["occurrence_id"])
    op.create_index("ix_vacancy_match_target", "vacancy_matches", ["target_vacancy_id"])
    op.create_index(
        "uq_active_match_per_occurrence",
        "vacancy_matches",
        ["occurrence_id"],
        unique=True,
        postgresql_where=sa.text("reversed_at IS NULL"),
    )
    op.drop_table("vacancy_aliases")
    op.drop_index("ix_match_rejection_b", table_name="match_rejections")
    op.drop_index("ix_match_rejection_a", table_name="match_rejections")
    op.drop_table("match_rejections")
    op.drop_index("ix_match_edge_b", table_name="match_edges")
    op.drop_index("ix_match_edge_a", table_name="match_edges")
    op.drop_index("ix_match_edge_vacancy", table_name="match_edges")
    op.drop_table("match_edges")
    op.drop_index("ix_vacancy_state", table_name="vacancies")
    op.execute("ALTER TABLE vacancies DROP CONSTRAINT fk_vacancy_anchor")
    op.drop_column("vacancies", "field_provenance")
    op.drop_column("vacancies", "first_discovered_at")
    op.drop_column("vacancies", "anchor_occurrence_id")
    op.drop_column("vacancies", "state")
    op.alter_column("vacancies", "title", existing_type=sa.Text(), nullable=False)
