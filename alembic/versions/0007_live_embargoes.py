"""durable sanitized live-embargo store (M04F, ADR 0007 C follow-up)

Revision ID: 0007_live_embargoes
Revises: 0006_board_bindings
Create Date: 2026-12-04

M04F (docs/milestones/04f-careers-denmark-live-search.md, request boundary 3)
makes provider-enforced embargoes restart-safe: a `Retry-After` seen on a live
lookup scope is persisted so an app restart cannot reopen it.

- `live_embargoes` stores ONLY the configured scope key (shared request-group
  name, host, or source key) as primary key and the absolute UTC expiry —
  never response strings, posting IDs, query text, cursors or session IDs.
- One row per scope; recording keeps the latest active expiry.
- The row is checked under the same writer lock on every path sharing the
  scope (live board lookup, live search, ingestion preflight, `probe-mcp`),
  and pruned once expired. Accounting read/write failures fail closed.
- Nothing else changes: no catalog, occurrence, identity, ledger or binding
  data is touched by this migration.

Run upgrades with the scheduler stopped (see docs/DEVELOPMENT.md).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0007_live_embargoes"
down_revision: str | None = "0006_board_bindings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "live_embargoes",
        sa.Column("scope_key", sa.String(length=100), primary_key=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("live_embargoes")
