"""application tracking and career profile (M07B task 01, ADR 0010)

Revision ID: 0009_applications
Revises: 0008_vacancy_decisions
Create Date: 2026-12-23

M07B task 01 freezes the shared contracts and PostgreSQL schema for the
application workspace. This migration is strictly ADDITIVE over
`0008_vacancy_decisions`; it changes no existing table. Four new tables:

- `career_profile` — the SINGLETON editable master profile (enforced by
  CHECK id = 1). One row holds the owner's independently authored material:
  display name, contact lines, summary, and the ordered education /
  experience / skill facts as JSONB documents whose entries carry
  server-assigned stable `fact_id` values. `revision` is the optimistic
  concurrency token; `cleared_at` records an explicit confirmed clear (the
  content columns are nulled by the service in the same revisioned write).
  No catalog field is ever stored here.

- `applications` — the independent application aggregate, keyed by its own
  stable private ID. `target_handle` is the originally requested retained
  vacancy HANDLE: a POLYMORPHIC reference (active, content-free or aliased)
  with deliberately NO foreign key to `vacancies`, exactly like
  `vacancy_decisions.vacancy_id` (ADR 0008) — a merge deletes the absorbed
  handle row and leaves a `vacancy_aliases` row, which would break such a
  key. `anchor_occurrence_id` is the captured occurrence anchor: an INDEXED
  NULLABLE foreign key to `source_occurrences` with ON DELETE SET NULL, so a
  retention purge or required erasure clears the pointer in the same
  transaction WITHOUT cascading loss of the owner's personal record (ADR
  0004/0007). `status` is the current status (CHECK-constrained);
  `notes` and `reminder_date` stay editable in every status.

- `application_drafts` — the revisioned draft, one row per application
  (PK/FK to `applications` ON DELETE CASCADE: deleting the owner's own
  application record removes its draft — that is the explicit owner delete,
  never a catalog cascade). Holds the profile evidence SNAPSHOT (an
  independent copy of selected user-authored profile facts with their
  stable fact IDs, PLUS the captured profile identity — name, contact,
  summary — so a submitted document stays reconstructable after profile edit
  or clear; never catalog fields), per-fact overrides, the selected
  order, CV text, letter text/template, and draft progress. Profile setup is
  a SEPARATE workspace root; draft progress tracks only the four application
  steps (fit, cv, letter, apply). Once the application leaves `preparing`,
  the service freezes this row as the submitted snapshot; it is never
  regressed into an editable draft. `selection_revision` /
  `letter_selection_revision` are the durable letter-staleness pair added by
  task 05 (pre-release, in-place): staleness derives from real selection
  changes (evidence refresh, ordering, overrides), never from `updated_at`,
  so it survives reloads, restarts and restores.

- `application_status_events` — the APPEND-ONLY transition history. One row
  per recorded transition with UTC `recorded_at`; `from_status` is NULL only
  on the initial creation event. Corrections among submitted statuses append
  a new event; an idempotent retry of the current status appends nothing.
  Rows cascade only with the owner's explicit application delete.

Uniqueness strategy (transaction-level, NOT a database constraint): one
application per unambiguous resolved target is enforced at CREATION time
under the shared advisory writer lock — the service resolves the requested
handle to its current canonical target and resumes an existing application
when one already resolves there. No unique index backs this because a later
catalog merge can legitimately make two previously separate applications
resolve to the same current vacancy; both must remain independently visible
(ADR 0004: no automatic merge of personal records). Deterministic order is
provided by indexes: newest-activity-first listing
(`ix_applications_updated` on (updated_at DESC, id DESC)), status filtering
(`ix_applications_status`), and append-only history order
(`ix_application_status_events_application` on (application_id, recorded_at,
id)).

Downgrade drops only these four new tables and REFUSES when any of them is
populated — no destructive downgrade of populated tables. Run upgrades with
the scheduler stopped (see docs/DEVELOPMENT.md).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0009_applications"
down_revision: str | None = "0008_vacancy_decisions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APPLICATION_STATUSES = ("preparing", "applied", "interview", "offer", "rejected", "withdrawn")
# Workspace steps (task 12 four-step layout). Profile setup is a SEPARATE
# workspace root, not a draft step — the draft progress tracks only the four
# application steps: fit, cv, letter, apply.
_DRAFT_PROGRESS = ("fit", "cv", "letter", "apply")

_NEW_TABLES = (
    "application_status_events",
    "application_drafts",
    "applications",
    "career_profile",
)


def upgrade() -> None:
    # --- Singleton editable career profile ---------------------------------
    op.create_table(
        "career_profile",
        sa.Column("id", sa.BigInteger(), autoincrement=False, primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        # Owner-authored content only. None of these columns ever carries a
        # catalog field (title, employer, URL, provider ID or inferred skill).
        sa.Column("display_name", sa.Text(), nullable=True),
        sa.Column("contact_email", sa.Text(), nullable=True),
        sa.Column("contact_phone", sa.Text(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        # Ordered fact documents; each entry carries a stable server-assigned
        # `fact_id`. Skills are first-class facts ({"fact_id", "name"}) so
        # drafts select them by stable ID. JSONB keeps the singleton profile
        # one revisioned row.
        sa.Column("education", sa.dialects.postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column(
            "experience", sa.dialects.postgresql.JSONB(), nullable=False, server_default="[]"
        ),
        sa.Column("skills", sa.dialects.postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        # Set by an explicit confirmed clear (part of the revisioned write).
        sa.Column("cleared_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("id = 1", name="ck_career_profile_singleton"),
    )

    # --- Independent application aggregate ----------------------------------
    op.create_table(
        "applications",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("status_updated_at", sa.DateTime(timezone=True), nullable=False),
        # Originally requested retained vacancy HANDLE (polymorphic: active /
        # content-free / aliased). Deliberately NO foreign key — a merge
        # deletes the absorbed handle row and leaves a vacancy_aliases row.
        sa.Column("target_handle", sa.BigInteger(), nullable=False),
        # Captured occurrence anchor; cleared by ON DELETE SET NULL when the
        # anchoring occurrence is erased, without touching this record.
        sa.Column(
            "anchor_occurrence_id",
            sa.BigInteger(),
            sa.ForeignKey("source_occurrences.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("identity_captured_at", sa.DateTime(timezone=True), nullable=False),
        # Editable in every status; date-only reminder, no notifications.
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("reminder_date", sa.Date(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            f"status IN {tuple(_APPLICATION_STATUSES)}", name="ck_application_status"
        ),
        sa.Index("ix_applications_anchor", "anchor_occurrence_id"),
        sa.Index("ix_applications_status", "status"),
        # Deterministic newest-activity-first listing with stable ties (a
        # plain btree scans in either direction for ORDER BY ... DESC).
        sa.Index("ix_applications_updated", "updated_at", "id"),
    )

    # --- Revisioned draft (one per application) -----------------------------
    op.create_table(
        "application_drafts",
        sa.Column(
            "application_id",
            sa.BigInteger(),
            sa.ForeignKey("applications.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        # Durable letter-staleness pair (task 05, pre-release in-place
        # adjustment of this never-deployed migration). selection_revision
        # increments on every real selection change (evidence refresh,
        # ordering, overrides) — never on notes or step changes and never
        # derived from updated_at. letter_selection_revision is the selection
        # revision at which letter_text was last deliberately saved; NULL
        # while no letter is stored. The served letter_stale flag derives
        # from this pair, so staleness survives reloads, restarts and
        # restores deterministically.
        sa.Column("selection_revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("letter_selection_revision", sa.Integer(), nullable=True),
        # Profile revision validated at capture; NULL when no profile evidence
        # has been captured into this draft.
        sa.Column("profile_revision", sa.Integer(), nullable=True),
        # Independent snapshot of selected user-authored profile facts (with
        # stable fact IDs). NEVER catalog fields. NULL until first capture.
        sa.Column("evidence_snapshot", sa.dialects.postgresql.JSONB(), nullable=True),
        # Per-fact owner overrides keyed by stable fact ID.
        sa.Column("overrides", sa.dialects.postgresql.JSONB(), nullable=False, server_default="{}"),
        # Owner-chosen presentation order of selected fact IDs.
        sa.Column(
            "selected_order", sa.dialects.postgresql.JSONB(), nullable=False, server_default="[]"
        ),
        sa.Column("cv_text", sa.Text(), nullable=True),
        sa.Column("letter_text", sa.Text(), nullable=True),
        sa.Column("letter_template", sa.String(length=50), nullable=True),
        sa.Column("progress", sa.String(length=20), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            f"progress IN {tuple(_DRAFT_PROGRESS)} OR progress IS NULL",
            name="ck_application_draft_progress",
        ),
    )

    # --- Append-only status transition history ------------------------------
    op.create_table(
        "application_status_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column(
            "application_id",
            sa.BigInteger(),
            sa.ForeignKey("applications.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # NULL only on the initial creation event (no prior status).
        sa.Column("from_status", sa.String(length=20), nullable=True),
        sa.Column("to_status", sa.String(length=20), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            f"from_status IN {tuple(_APPLICATION_STATUSES)} OR from_status IS NULL",
            name="ck_application_event_from_status",
        ),
        sa.CheckConstraint(
            f"to_status IN {tuple(_APPLICATION_STATUSES)}", name="ck_application_event_to_status"
        ),
        # Deterministic append-only order per application.
        sa.Index(
            "ix_application_status_events_application",
            "application_id",
            "recorded_at",
            "id",
        ),
    )


def downgrade() -> None:
    # No destructive downgrade of populated tables: refuse when any new table
    # holds rows, so an populated application workspace is never silently
    # destroyed by a downgrade.
    conn = op.get_bind()
    for table in _NEW_TABLES:
        count = conn.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar_one()
        if count:
            raise RuntimeError(
                f"refusing to downgrade 0009_applications: {table} holds {count} row(s); "
                "export or explicitly delete the owner's records first"
            )
    for table in _NEW_TABLES:
        op.drop_table(table)
