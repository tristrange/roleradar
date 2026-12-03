"""operational state: request ledger, retention removals, run counter

Revision ID: 0003_operational_state
Revises: 0002_identity_and_geo
Create Date: 2026-12-03

M02D operational ingestion:
- `provider_requests`: persistent per-source request ledger so source-level
  request limits (minimum interval, rolling window cap) hold across separate
  ingestion invocations, not only within one run.
- `occurrence_removals`: audit log of provider-content removals performed by
  retention enforcement (distinct from canonical closure, which is M03).
- `ingestion_runs.retention_removed`: per-run counter of retention removals.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003_operational_state"
down_revision: str | None = "0002_identity_and_geo"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "provider_requests",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("source_key", sa.String(length=50), nullable=False),
        sa.Column("host", sa.Text(), nullable=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_provider_request_source_time",
        "provider_requests",
        ["source_key", "requested_at"],
    )
    op.create_table(
        "occurrence_removals",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("source_key", sa.String(length=50), nullable=False),
        sa.Column("external_id", sa.Text(), nullable=False),
        sa.Column("vacancy_id", sa.BigInteger(), nullable=True),
        sa.Column("reason", sa.String(length=50), nullable=False),
        sa.Column("detail", sa.dialects.postgresql.JSONB(), nullable=False),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_occurrence_removal_source_time",
        "occurrence_removals",
        ["source_key", "removed_at"],
    )
    op.add_column(
        "ingestion_runs",
        sa.Column("retention_removed", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("ingestion_runs", "retention_removed")
    op.drop_index("ix_occurrence_removal_source_time", table_name="occurrence_removals")
    op.drop_table("occurrence_removals")
    op.drop_index("ix_provider_request_source_time", table_name="provider_requests")
    op.drop_table("provider_requests")
