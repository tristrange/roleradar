"""cross-source matching + structured geography evidence

Revision ID: 0002_identity_and_geo
Revises: 0001_initial
Create Date: 2026-12-03

ADR 0002 deterministic cross-source matching: a `vacancy_matches` table records
each reversible match decision with its evidence. Occurrences gain structured
candidate-location / timezone restriction columns and a per-source authority
tier; vacancies gain the eligibility classifier's evidence. Indexes support
matching lookups on listing_url and upstream board identity.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0002_identity_and_geo"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "source_occurrences",
        sa.Column("candidate_locations", sa.dialects.postgresql.JSONB(), nullable=True),
    )
    op.add_column(
        "source_occurrences",
        sa.Column("timezone_restrictions", sa.dialects.postgresql.JSONB(), nullable=True),
    )
    op.add_column(
        "source_occurrences",
        sa.Column("authority_tier", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column(
        "vacancies",
        sa.Column("eligibility_evidence", sa.dialects.postgresql.JSONB(), nullable=True),
    )
    op.create_index("ix_source_occurrence_listing_url", "source_occurrences", ["listing_url"])
    op.create_index(
        "ix_source_occurrence_upstream",
        "source_occurrences",
        ["upstream_source", "upstream_external_id"],
    )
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


def downgrade() -> None:
    op.drop_index("uq_active_match_per_occurrence", table_name="vacancy_matches")
    op.drop_index("ix_vacancy_match_target", table_name="vacancy_matches")
    op.drop_index("ix_vacancy_match_occurrence", table_name="vacancy_matches")
    op.drop_table("vacancy_matches")
    op.drop_index("ix_source_occurrence_upstream", table_name="source_occurrences")
    op.drop_index("ix_source_occurrence_listing_url", table_name="source_occurrences")
    op.drop_column("vacancies", "eligibility_evidence")
    op.drop_column("source_occurrences", "authority_tier")
    op.drop_column("source_occurrences", "timezone_restrictions")
    op.drop_column("source_occurrences", "candidate_locations")
