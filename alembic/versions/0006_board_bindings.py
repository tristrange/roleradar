"""employer/board registry bindings (ADR 0006, M04A)

Revision ID: 0006_board_bindings
Revises: 0005_availability_ledger
Create Date: 2026-12-03

M04A (ADR 0006, docs/milestones/04a-employer-registry-and-ashby.md):

- `board_bindings` durably persists the typed binding of every source
  namespace that has collected data: namespace (PK), employer key, vendor,
  endpoint family, region/data plane, exact tenant, optional site selector,
  a public non-secret metadata payload, the binding rule version, a
  `populated` flag and the bind time. The (vendor, endpoint_family, region,
  tenant, site_selector) tuple is unique in both directions, so duplicate
  board identities and conflicting reverse mappings are rejected at the
  schema level too.
- The two known live namespaces (`ashby-teton`, `ashby-pandektes`) are seeded
  from an explicit hardcoded allowlist of full reviewed bindings — no
  key-prefix parsing (ADR 0006 compatibility clause).
- Any OTHER populated board-shaped namespace (`<vendor>-...` for a known ATS
  vendor) must have an explicit reviewed binding in the loaded config
  registry; otherwise the migration STOPS with a diagnostic listing the
  namespace and the action required, before any provider request or catalog
  mutation can happen. Populated configuration and reviewed bindings must
  never conflict silently.
- Existing occurrences, handles, aliases, first discovery, evidence,
  coverage, policies, ledger and restrictions are untouched: this migration
  only adds the binding table and seeds it.

Run upgrades with the scheduler stopped (see docs/DEVELOPMENT.md).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa

from alembic import op
from roleradar.registry import (
    BINDING_RULE_VERSION,
    BOARD_VENDOR_PREFIXES,
    KNOWN_LEGACY_BINDINGS,
    BoardEntry,
)

# revision identifiers, used by Alembic.
revision: str = "0006_board_bindings"
down_revision: str | None = "0005_availability_ledger"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _load_registry_boards() -> dict[str, BoardEntry]:
    """Reviewed [[boards]] entries from the loaded project config, if loadable.

    A config that predates the registry (or is invalid) yields no reviewed
    bindings, so any populated board-shaped namespace beyond the hardcoded
    allowlist stops the upgrade with the diagnostic below.
    """
    try:
        from roleradar.config import load_config

        return dict(load_config().registry.boards)
    except Exception:
        return {}


def _populated_board_shaped(bind: sa.engine.Connection) -> list[str]:
    """Distinct populated source keys with a known ATS vendor prefix."""
    prefix_alt = "|".join(p.rstrip("-") for p in BOARD_VENDOR_PREFIXES)
    rows = bind.exec_driver_sql(
        "SELECT DISTINCT source_key FROM source_occurrences "
        f"WHERE source_key ~ '^({prefix_alt})-.' "
        "UNION SELECT DISTINCT source_key FROM ingestion_runs "
        f"WHERE source_key ~ '^({prefix_alt})-.' "
        "UNION SELECT source_key FROM board_coverage "
        f"WHERE source_key ~ '^({prefix_alt})-.' "
        "ORDER BY 1"
    ).fetchall()
    return [str(r[0]) for r in rows]


def _insert_binding(
    bind: sa.engine.Connection, entry: BoardEntry, now: str, populated: bool
) -> None:
    payload = {
        "employer_key": entry.employer,
        "vendor": entry.vendor,
        "endpoint_family": entry.endpoint_family,
        "region": entry.region,
        "tenant": entry.tenant,
        "site_selector": entry.site_selector,
        "state": entry.state,
        "snapshot_capable": entry.snapshot_capable,
        "board_brand": entry.board_brand,
        "display_url": entry.display_url,
    }
    import json

    bind.exec_driver_sql(
        "INSERT INTO board_bindings (namespace, employer_key, vendor, endpoint_family, region, "
        "tenant, site_selector, binding, rule_version, populated, bound_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s::timestamptz) "
        "ON CONFLICT (namespace) DO NOTHING",
        (
            entry.namespace,
            entry.employer,
            entry.vendor,
            entry.endpoint_family,
            entry.region,
            entry.tenant,
            entry.site_selector,
            json.dumps(payload),
            BINDING_RULE_VERSION,
            populated,
            now,
        ),
    )


def upgrade() -> None:
    op.create_table(
        "board_bindings",
        sa.Column("namespace", sa.String(length=50), nullable=False),
        sa.Column("employer_key", sa.String(length=50), nullable=False),
        sa.Column("vendor", sa.String(length=20), nullable=False),
        sa.Column("endpoint_family", sa.String(length=30), nullable=False),
        sa.Column("region", sa.String(length=20), nullable=False),
        sa.Column("tenant", sa.String(length=100), nullable=False),
        sa.Column("site_selector", sa.String(length=100), nullable=False, server_default=""),
        sa.Column("binding", sa.dialects.postgresql.JSONB(), nullable=False),
        sa.Column("rule_version", sa.String(length=20), nullable=False),
        sa.Column("populated", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("bound_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("namespace"),
        sa.UniqueConstraint(
            "vendor",
            "endpoint_family",
            "region",
            "tenant",
            "site_selector",
            name="uq_board_identity",
        ),
    )

    bind = op.get_bind()
    now = datetime.now(UTC).isoformat()
    populated = set(_populated_board_shaped(bind))

    # 1. Deterministic allowlist for the two known live namespaces.
    for entry in KNOWN_LEGACY_BINDINGS:
        _insert_binding(bind, entry, now, entry.namespace in populated)

    # 2. Any other populated board-shaped namespace needs an explicit reviewed
    #    binding in the loaded config registry; otherwise STOP with a
    #    diagnostic (never silently rebind or ignore collected data).
    configured = _load_registry_boards()
    for ns in sorted(populated):
        if ns in {e.namespace for e in KNOWN_LEGACY_BINDINGS}:
            continue
        entry = configured.get(ns)
        if entry is None:
            raise RuntimeError(
                f"migration 0006 diagnostic: namespace {ns!r} has collected data but has no "
                "reviewed binding. Add an explicit [[boards]] entry (namespace, employer, "
                "vendor, endpoint_family, region, tenant, state, dated evidence) to the "
                "project config, or retire the namespace explicitly, then re-run the upgrade. "
                "No provider request or catalog mutation happened."
            )
        _insert_binding(bind, entry, now, True)

    # 3. Mark every existing binding whose namespace has collected data.
    if populated:
        listing = ", ".join(f"'{ns}'" for ns in sorted(populated))
        bind.exec_driver_sql(
            f"UPDATE board_bindings SET populated = true WHERE namespace IN ({listing})"
        )


def downgrade() -> None:
    op.drop_table("board_bindings")
