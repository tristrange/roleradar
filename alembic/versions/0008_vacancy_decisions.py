"""personal vacancy decisions (M07A, ADR 0008)

Revision ID: 0008_vacancy_decisions
Revises: 0007_live_embargoes
Create Date: 2026-12-07

M07A (docs/milestones/07a-personal-vacancy-review.md, ADR 0008) adds one
decision table for the personal save/dismiss/restore workflow:

- `vacancy_decisions` stores ONE row per personal decision: a unique
  never-reused ID, `state` in ('saved', 'dismissed') enforced by a database
  CHECK constraint, the UTC `decided_at` decision time, the original
  RoleRadar vacancy HANDLE (`vacancy_id`, polymorphic — active, content-free
  or aliased — so deliberately NO foreign key to `vacancies`, which a merge
  would break; it is validated at creation), and the captured occurrence
  anchor (`occurrence_id`, an INDEXED NULLABLE foreign key to
  `source_occurrences` with ON DELETE SET NULL, so a retention purge clears
  the pointer in the same transaction as the erasure).
- No provider content is stored: no title, employer, provider identifier,
  URL, description, rank, eligibility or availability (ADR 0008).
- An upgrade from `0007_live_embargoes` starts with an EMPTY decision table;
  nothing else changes — grouping and the display projection stay
  independent of personal decisions.

Run upgrades with the scheduler stopped (see docs/DEVELOPMENT.md).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0008_vacancy_decisions"
down_revision: str | None = "0007_live_embargoes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "vacancy_decisions",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column("state", sa.String(length=20), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        # Polymorphic handle reference (active / content-free / aliased
        # handle): no FK to vacancies — a merge deletes the absorbed handle
        # row and leaves a vacancy_aliases row instead.
        sa.Column("vacancy_id", sa.BigInteger(), nullable=False),
        # Captured occurrence anchor; cleared by ON DELETE SET NULL when the
        # anchoring occurrence is erased by the retention purge.
        sa.Column(
            "occurrence_id",
            sa.BigInteger(),
            sa.ForeignKey("source_occurrences.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.CheckConstraint("state IN ('saved', 'dismissed')", name="ck_vacancy_decision_state"),
        sa.Index("ix_vacancy_decision_vacancy", "vacancy_id"),
        sa.Index("ix_vacancy_decision_occurrence", "occurrence_id"),
    )


def downgrade() -> None:
    op.drop_table("vacancy_decisions")
