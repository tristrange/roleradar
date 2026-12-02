"""initial schema: vacancies, source occurrences, ingestion runs

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-02

One unique source occurrence per (source_key, external_id); one canonical
vacancy per new occurrence in milestone 01. Provider claims, RoleRadar
observation times, and publication/expiry data are separate columns.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # native_enum=False with create_constraint=False: plain VARCHAR columns.
    work_mode = sa.Enum(
        "remote",
        "hybrid",
        "onsite",
        "unknown",
        name="work_mode",
        native_enum=False,
        create_constraint=False,
    )
    eligibility = sa.Enum(
        "eligible",
        "ineligible",
        "unknown",
        name="denmark_eligibility",
        native_enum=False,
        create_constraint=False,
    )
    run_status = sa.Enum(
        "running", "finished", name="run_status", native_enum=False, create_constraint=False
    )
    run_outcome = sa.Enum(
        "completed",
        "partial",
        "failed",
        name="run_outcome",
        native_enum=False,
        create_constraint=False,
    )

    op.create_table(
        "vacancies",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("employer_label", sa.Text(), nullable=True),
        sa.Column("location_text", sa.Text(), nullable=True),
        sa.Column("work_mode", work_mode, nullable=False),
        sa.Column("employment_type", sa.Text(), nullable=True),
        sa.Column("geography_text", sa.Text(), nullable=True),
        sa.Column("denmark_eligibility", eligibility, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "source_occurrences",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("source_key", sa.String(length=50), nullable=False),
        sa.Column("external_id", sa.Text(), nullable=False),
        sa.Column(
            "vacancy_id",
            sa.BigInteger(),
            sa.ForeignKey("vacancies.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("employer_label", sa.Text(), nullable=True),
        sa.Column("location_text", sa.Text(), nullable=True),
        sa.Column("work_mode", work_mode, nullable=False),
        sa.Column("employment_type", sa.Text(), nullable=True),
        sa.Column("geography_text", sa.Text(), nullable=True),
        sa.Column("upstream_source", sa.Text(), nullable=True),
        sa.Column("upstream_external_id", sa.Text(), nullable=True),
        sa.Column("listing_url", sa.Text(), nullable=True),
        sa.Column("apply_url", sa.Text(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_at_precision", sa.String(length=10), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at_precision", sa.String(length=10), nullable=True),
        sa.Column("first_observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source_key", "external_id", name="uq_source_occurrence"),
        sa.CheckConstraint(
            "published_at_precision IN ('second', 'day') OR published_at_precision IS NULL",
            name="ck_occurrence_published_precision",
        ),
        sa.CheckConstraint(
            "expires_at_precision IN ('second', 'day') OR expires_at_precision IS NULL",
            name="ck_occurrence_expires_precision",
        ),
        sa.CheckConstraint(
            "published_at IS NOT NULL OR published_at_precision IS NULL",
            name="ck_occurrence_published_pair",
        ),
        sa.CheckConstraint(
            "expires_at IS NOT NULL OR expires_at_precision IS NULL",
            name="ck_occurrence_expires_pair",
        ),
    )
    op.create_index("ix_source_occurrence_vacancy", "source_occurrences", ["vacancy_id"])

    op.create_table(
        "ingestion_runs",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("source_key", sa.String(length=50), nullable=False),
        sa.Column("scope", sa.dialects.postgresql.JSONB(), nullable=False),
        sa.Column("status", run_status, nullable=False),
        sa.Column("outcome", run_outcome, nullable=True),
        sa.Column("stop_reason", sa.String(length=50), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("elapsed_ms", sa.Integer(), nullable=True),
        sa.Column("max_pages", sa.Integer(), nullable=False),
        sa.Column("page_size", sa.Integer(), nullable=False),
        sa.Column("pages_committed", sa.Integer(), nullable=False),
        sa.Column("rows_seen", sa.Integer(), nullable=False),
        sa.Column("rows_rejected", sa.Integer(), nullable=False),
        sa.Column("rows_inserted", sa.Integer(), nullable=False),
        sa.Column("rows_updated", sa.Integer(), nullable=False),
        sa.Column("retry_count", sa.Integer(), nullable=False),
        sa.Column("failure_summary", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_ingestion_run_source_started", "ingestion_runs", ["source_key", "started_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_ingestion_run_source_started", table_name="ingestion_runs")
    op.drop_table("ingestion_runs")
    op.drop_index("ix_source_occurrence_vacancy", table_name="source_occurrences")
    op.drop_table("source_occurrences")
    op.drop_table("vacancies")
