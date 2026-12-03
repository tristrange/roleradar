"""availability evidence, board coverage, closure facts, ledger groups, policies

Revision ID: 0005_availability_ledger
Revises: 0004_identity_and_erasure
Create Date: 2026-12-03

M03B (ADR 0005, docs/milestones/03-identity-and-lifecycle.md):

- `source_occurrences` gains typed occurrence-level availability evidence:
  the latest direct listing status (`last_status`, a LISTING-level fact, never
  canonical closure) with separate local receipt (`last_status_at`), provider
  response time (`status_response_at`) and effective evidence time
  (`status_evidence_at` = earlier of a valid provider response time and local
  receipt minus reported HTTP cache age), attempt health
  (`last_status_attempt_at` / `last_status_attempt_outcome`), and validated
  complete-board omission / unlisting facts with the proving run
  (`missing_since` + `missing_run_id`, `unlisted_since` + `unlisted_run_id`).
  All start NULL: observation evidence is backfilled from the existing stored
  observation times and verification starts unknown. A check constraint keeps
  the status values to active/closed/unknown.
- `board_coverage` keeps the compact trusted coverage baseline per
  complete-board source (last trusted raw membership incl. present-but-
  unlisted IDs, its run) plus the latest snapshot attempt with its outcome
  (validated or quarantined) and counts, so suspicious snapshots stay visible
  for review without ever applying their negatives.
- `vacancy_closure_facts` stores typed explicit closure signals about the
  UNDERLYING vacancy (attested vs received time, attesting source, rule).
  M03 production adapters supply no such signal; the canonical closure path
  is covered with synthetic evidence only.
- `provider_requests` gains `group_key` for shared provider/host request-limit
  groups (`[[request_groups]]`), with a time index. Pre-upgrade requests whose
  host belongs to a configured group are BACKFILLED into that group so they are
  still charged while inside an active window (group hosts are read from the
  project config; when no config is loadable the backfill is skipped and only
  new rows carry group keys).
- `ingestion_runs` gains separate lifecycle counters (`status_batches`,
  `status_ids_checked`, `status_failures`) so Jobicy verification batches are
  never mixed into discovery-run completion denominators.
- `source_policies` persists the active per-source policy (retention flags
  only) so retention obligations remain enforceable for already-stored
  occurrences even when a source is disabled or removed from the current
  configuration. Backfilled from the loaded config; sources stored in the
  catalog but absent from config and from this table are reported for review.

Run upgrades with the scheduler stopped (see docs/DEVELOPMENT.md).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0005_availability_ledger"
down_revision: str | None = "0004_identity_and_erasure"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _configured_group_hosts() -> dict[str, str]:
    """host -> group name for every configured [[request_groups]] entry.

    Read from the project config when loadable (alembic env already loads it
    for the database URL); returns an empty map when unavailable so the
    migration still applies and only skips the group backfill.
    """
    try:
        from roleradar.config import load_config

        config = load_config()
    except Exception:
        return {}
    mapping: dict[str, str] = {}
    for group in config.request_groups:
        for host in group.hosts:
            mapping[host.lower()] = group.name
    return mapping


def _configured_source_policies() -> list[tuple[str, str, str]]:
    """(source_key, policy_json, updated_at) rows from the loaded config."""
    try:
        import json

        from roleradar.config import load_config

        config = load_config()
    except Exception:
        return []
    now = datetime.now(UTC).isoformat()
    rows: list[tuple[str, str, str]] = []
    for key, source in config.sources.items():
        policy = {"remove_expired": source.retention.remove_expired}
        rows.append((key, json.dumps(policy), now))
    return rows


def upgrade() -> None:
    # --- source_occurrences: typed availability evidence --------------------
    op.add_column(
        "source_occurrences",
        sa.Column("last_status", sa.String(length=20), nullable=True),
    )
    op.add_column(
        "source_occurrences", sa.Column("last_status_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "source_occurrences",
        sa.Column("status_response_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "source_occurrences",
        sa.Column("status_evidence_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "source_occurrences",
        sa.Column("last_status_attempt_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "source_occurrences",
        sa.Column("last_status_attempt_outcome", sa.String(length=50), nullable=True),
    )
    op.add_column(
        "source_occurrences", sa.Column("missing_since", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "source_occurrences",
        sa.Column("missing_run_id", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "source_occurrences", sa.Column("unlisted_since", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "source_occurrences",
        sa.Column("unlisted_run_id", sa.BigInteger(), nullable=True),
    )
    op.execute(
        "ALTER TABLE source_occurrences ADD CONSTRAINT ck_occurrence_last_status "
        "CHECK (last_status IN ('active', 'closed', 'unknown') OR last_status IS NULL)"
    )
    op.execute(
        "ALTER TABLE source_occurrences ADD CONSTRAINT fk_occurrence_missing_run "
        "FOREIGN KEY (missing_run_id) REFERENCES ingestion_runs(id) ON DELETE SET NULL"
    )
    op.execute(
        "ALTER TABLE source_occurrences ADD CONSTRAINT fk_occurrence_unlisted_run "
        "FOREIGN KEY (unlisted_run_id) REFERENCES ingestion_runs(id) ON DELETE SET NULL"
    )
    op.create_index(
        "ix_source_occurrence_status_attempt",
        "source_occurrences",
        ["source_key", "last_status_attempt_at"],
    )
    # Observation evidence is already stored (first/last_observed_at); direct
    # status verification starts unknown (all new columns NULL), so no
    # status backfill is needed or permitted.

    # --- ingestion_runs: separate lifecycle counters -------------------------
    for name in ("status_batches", "status_ids_checked", "status_failures"):
        op.add_column(
            "ingestion_runs",
            sa.Column(name, sa.Integer(), nullable=False, server_default="0"),
        )

    # --- provider_requests: shared request-group scope -----------------------
    op.add_column("provider_requests", sa.Column("group_key", sa.String(length=50), nullable=True))
    op.create_index(
        "ix_provider_request_group_time", "provider_requests", ["group_key", "requested_at"]
    )
    # Backfill: charge pre-upgrade requests whose host belongs to a configured
    # group to that group, so they still count while inside an active window.
    host_to_group = _configured_group_hosts()
    if host_to_group:
        for host, group_name in sorted(host_to_group.items()):
            op.get_bind().exec_driver_sql(
                "UPDATE provider_requests SET group_key = %s "
                "WHERE group_key IS NULL AND lower(host) = %s",
                (group_name, host),
            )

    # --- board_coverage: trusted coverage baseline per complete-board source --
    op.create_table(
        "board_coverage",
        sa.Column("source_key", sa.String(length=50), nullable=False),
        sa.Column("trusted_raw_ids", sa.dialects.postgresql.JSONB(), nullable=True),
        sa.Column("trusted_raw_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("trusted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("trusted_run_id", sa.BigInteger(), nullable=True),
        sa.Column("last_snapshot_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_snapshot_run_id", sa.BigInteger(), nullable=True),
        sa.Column("last_snapshot_raw_count", sa.Integer(), nullable=True),
        sa.Column("last_snapshot_listed_count", sa.Integer(), nullable=True),
        sa.Column("last_snapshot_unlisted_count", sa.Integer(), nullable=True),
        sa.Column("last_snapshot_rejected_count", sa.Integer(), nullable=True),
        sa.Column("last_snapshot_outcome", sa.String(length=50), nullable=True),
        sa.Column("quarantine_reason", sa.String(length=100), nullable=True),
        sa.Column("quarantined_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("source_key"),
        sa.ForeignKey("trusted_run_id", "ingestion_runs.id", ondelete="SET NULL"),
        sa.ForeignKey("last_snapshot_run_id", "ingestion_runs.id", ondelete="SET NULL"),
    )

    # --- vacancy_closure_facts: explicit underlying-vacancy closure signals --
    op.create_table(
        "vacancy_closure_facts",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column(
            "vacancy_id",
            sa.BigInteger(),
            sa.ForeignKey("vacancies.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_key", sa.String(length=50), nullable=False),
        sa.Column("rule", sa.String(length=50), nullable=False),
        sa.Column("attested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_vacancy_closure_fact_vacancy", "vacancy_closure_facts", ["vacancy_id", "received_at"]
    )

    # --- source_policies: durable policy store (retention survives config) ----
    op.create_table(
        "source_policies",
        sa.Column("source_key", sa.String(length=50), nullable=False),
        sa.Column("policy", sa.dialects.postgresql.JSONB(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("source_key"),
    )
    bind = op.get_bind()
    for source_key, policy_json, updated_at in _configured_source_policies():
        bind.exec_driver_sql(
            "INSERT INTO source_policies (source_key, policy, updated_at) "
            "VALUES (%s, %s::jsonb, %s::timestamptz) ON CONFLICT (source_key) DO NOTHING",
            (source_key, policy_json, updated_at),
        )


def downgrade() -> None:
    op.drop_table("source_policies")
    op.drop_index("ix_vacancy_closure_fact_vacancy", table_name="vacancy_closure_facts")
    op.drop_table("vacancy_closure_facts")
    op.drop_table("board_coverage")
    op.drop_index("ix_provider_request_group_time", table_name="provider_requests")
    op.drop_column("provider_requests", "group_key")
    for name in ("status_failures", "status_ids_checked", "status_batches"):
        op.drop_column("ingestion_runs", name)
    op.drop_index("ix_source_occurrence_status_attempt", table_name="source_occurrences")
    op.execute("ALTER TABLE source_occurrences DROP CONSTRAINT fk_occurrence_unlisted_run")
    op.execute("ALTER TABLE source_occurrences DROP CONSTRAINT fk_occurrence_missing_run")
    op.execute("ALTER TABLE source_occurrences DROP CONSTRAINT ck_occurrence_last_status")
    for name in (
        "unlisted_run_id",
        "unlisted_since",
        "missing_run_id",
        "missing_since",
        "last_status_attempt_outcome",
        "last_status_attempt_at",
        "status_evidence_at",
        "status_response_at",
        "last_status_at",
        "last_status",
    ):
        op.drop_column("source_occurrences", name)
