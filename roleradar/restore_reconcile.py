"""M09A.2 restore reconciliation (ADR 0004, ADR 0009).

After a backup is loaded into an isolated database, the ORIGINAL database may
have recorded newer durable state: tightened source policies, completed
removals, request-ledger rows (the high-water mark) and live embargoes. Rolling
that state backward could resurrect erased content or let dispatch exceed a
rolling quota / run during an outstanding embargo after cutover.

`reconcile(original_url, target_url, after)` copies the newer durable state
from the original into the restored copy:

- source policies newer than the backup are upserted (newer wins),
- for every source with a removal audit row newer than the backup, the exact
  erased rows cannot be re-established (the audit allowlist never carries
  identifiers), so the affected source namespace is PURGED in the restored
  copy and the audit rows are copied — per the reviewed procedure ("if exact
  removal cannot be established, purge the affected source in the restored
  copy or hold it offline"),
- request-ledger rows newer than the backup are recovered (id-offset insert,
  so the high-water mark never rolls back),
- live embargoes active or recorded after the backup are upserted by scope
  with the greatest expiry.

Counts only are reported — never identifiers, content or cursors.
`ops/restore.sh` drives this via `python -m roleradar.restore_reconcile` after
loading the dump and before the retention/purge and replan passes.
"""

from __future__ import annotations

import argparse
from datetime import datetime
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine


def _engine(url: str) -> Engine:
    connect_args: dict[str, Any] = {}
    if url.startswith("postgresql"):
        connect_args = {"connect_timeout": 10}
    return create_engine(url, connect_args=connect_args)


def reconcile(original_url: str, target_url: str, after: datetime) -> dict[str, object]:
    """Copy the original's durable state newer than `after` into the target.

    Returns a counts-only summary: policies upserted, sources purged, removal
    audit rows copied, ledger rows recovered, embargoes recovered.
    """
    orig = _engine(original_url)
    targ = _engine(target_url)
    try:
        with orig.connect() as oc, targ.connect() as tc:
            # 1. Newer durable source policies (tightened after the backup).
            policies = oc.execute(
                text(
                    "SELECT source_key, policy::text, updated_at FROM source_policies "
                    "WHERE updated_at > :after"
                ),
                {"after": after},
            ).all()
            for source_key, policy_json, updated in policies:
                tc.execute(
                    text(
                        "INSERT INTO source_policies (source_key, policy, updated_at) "
                        "VALUES (:k, CAST(:p AS jsonb), :u) "
                        "ON CONFLICT (source_key) DO UPDATE SET policy = EXCLUDED.policy, "
                        "updated_at = EXCLUDED.updated_at "
                        "WHERE source_policies.updated_at < EXCLUDED.updated_at"
                    ),
                    {"k": source_key, "p": policy_json, "u": updated},
                )

            # 2. Newer removal audit rows -> purge those source namespaces in
            # the restored copy (exact erased rows cannot be re-established).
            newer_removals = oc.execute(
                text(
                    "SELECT source_key, count(*), max(removed_at) FROM occurrence_removals "
                    "WHERE removed_at > :after GROUP BY source_key ORDER BY source_key"
                ),
                {"after": after},
            ).all()
            purged: list[str] = []
            copied_removals = 0
            for source_key, _count, _max in newer_removals:
                result = tc.execute(
                    text("DELETE FROM source_occurrences WHERE source_key = :k"),
                    {"k": source_key},
                )
                tc.execute(
                    text(
                        "INSERT INTO occurrence_removals "
                        "(source_key, reason, removed_at, occurrences_removed, "
                        " vacancies_emptied, match_edges_removed, rejections_scrubbed) "
                        "VALUES (:k, 'restore_reconciled', :now, :n, 0, 0, 0)"
                    ),
                    {"k": source_key, "now": after, "n": result.rowcount or 0},
                )
                purged.append(source_key)
            # Copy the original's newer audit rows too (id-offset to avoid PK
            # collisions with rows restored from the dump).
            rows = oc.execute(
                text(
                    "SELECT source_key, reason, removed_at, occurrences_removed, "
                    "vacancies_emptied, match_edges_removed, rejections_scrubbed "
                    "FROM occurrence_removals WHERE removed_at > :after ORDER BY removed_at"
                ),
                {"after": after},
            ).all()
            if rows:
                tc.execute(
                    text(
                        "INSERT INTO occurrence_removals (id, source_key, reason, removed_at, "
                        "occurrences_removed, vacancies_emptied, match_edges_removed, "
                        "rejections_scrubbed) "
                        "SELECT (SELECT coalesce(max(id), 0) FROM occurrence_removals) "
                        "+ row_number() OVER (ORDER BY removed_at), "
                        "source_key, reason, removed_at, occurrences_removed, "
                        "vacancies_emptied, match_edges_removed, rejections_scrubbed "
                        "FROM (VALUES "
                        + ", ".join(
                            f"(:k{i}, :r{i}, :t{i}, :a{i}, :b{i}, :c{i}, :d{i})"
                            for i in range(len(rows))
                        )
                        + ") AS v(source_key, reason, removed_at, occurrences_removed, "
                        "vacancies_emptied, match_edges_removed, rejections_scrubbed)"
                    ),
                    {
                        **{
                            f"{col}{i}": val
                            for i, row in enumerate(rows)
                            for col, val in zip(
                                ("k", "r", "t", "a", "b", "c", "d"), row, strict=True
                            )
                        }
                    },
                )
                copied_removals = len(rows)

            # 3. Request-ledger high-water state newer than the backup.
            ledger = oc.execute(
                text(
                    "SELECT source_key, host, group_key, requested_at FROM provider_requests "
                    "WHERE requested_at > :after ORDER BY requested_at"
                ),
                {"after": after},
            ).all()
            recovered_ledger = 0
            if ledger:
                tc.execute(
                    text(
                        "INSERT INTO provider_requests "
                        "(id, source_key, host, group_key, requested_at) "
                        "SELECT (SELECT coalesce(max(id), 0) FROM provider_requests) "
                        "+ row_number() OVER (ORDER BY requested_at), "
                        "source_key, host, group_key, requested_at "
                        "FROM (VALUES "
                        + ", ".join(f"(:k{i}, :h{i}, :g{i}, :t{i})" for i in range(len(ledger)))
                        + ") AS v(source_key, host, group_key, requested_at)"
                    ),
                    {
                        **{
                            f"{col}{i}": val
                            for i, row in enumerate(ledger)
                            for col, val in zip(("k", "h", "g", "t"), row, strict=True)
                        }
                    },
                )
                recovered_ledger = len(ledger)

            # 4. Live embargoes recorded/active after the backup (greatest expiry wins).
            emb = oc.execute(
                text(
                    "SELECT scope_key, expires_at FROM live_embargoes "
                    "WHERE expires_at > :after ORDER BY scope_key"
                ),
                {"after": after},
            ).all()
            for scope_key, expires_at in emb:
                tc.execute(
                    text(
                        "INSERT INTO live_embargoes (scope_key, expires_at) VALUES (:k, :e) "
                        "ON CONFLICT (scope_key) DO UPDATE SET "
                        "expires_at = GREATEST(live_embargoes.expires_at, EXCLUDED.expires_at)"
                    ),
                    {"k": scope_key, "e": expires_at},
                )

            # Explicit-id inserts above must advance the sequences, or the next
            # ORM insert (e.g. the retention purge) collides with them.
            tc.execute(
                text(
                    "SELECT setval('occurrence_removals_id_seq', "
                    "(SELECT coalesce(max(id), 1) FROM occurrence_removals))"
                )
            )
            tc.execute(
                text(
                    "SELECT setval('provider_requests_id_seq', "
                    "(SELECT coalesce(max(id), 1) FROM provider_requests))"
                )
            )
            tc.commit()
            oc.rollback()  # the original is only ever read
        return {
            "policies_upserted": len(policies),
            "sources_purged": purged,
            "removal_audit_rows_copied": copied_removals,
            "ledger_rows_recovered": recovered_ledger,
            "embargoes_recovered": len(emb),
        }
    finally:
        orig.dispose()
        targ.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="roleradar.restore_reconcile",
        description="M09A.2: reconcile the original database's durable state newer "
        "than a backup into an isolated restored copy (counts-only output)",
    )
    parser.add_argument("--original", required=True, help="SQLAlchemy URL of the ORIGINAL database")
    parser.add_argument("--target", required=True, help="SQLAlchemy URL of the RESTORED copy")
    parser.add_argument("--after", required=True, help="ISO-8601 backup creation time (UTC)")
    args = parser.parse_args(argv)
    after = datetime.fromisoformat(args.after)
    if after.tzinfo is None:
        from datetime import UTC

        after = after.replace(tzinfo=UTC)
    summary = reconcile(args.original, args.target, after)
    print(
        "reconcile: policies_upserted={policies_upserted} sources_purged={sources_purged} "
        "removal_audit_rows_copied={removal_audit_rows_copied} "
        "ledger_rows_recovered={ledger_rows_recovered} "
        "embargoes_recovered={embargoes_recovered}".format(**summary)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
