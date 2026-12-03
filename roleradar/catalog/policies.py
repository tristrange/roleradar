"""Durable per-source policy store (M03B follow-up, ADR 0004).

Retention obligations must remain enforceable for already-stored occurrences
even when a source is disabled or REMOVED from the current configuration, so
the active policy is persisted in `source_policies` on every writer pass and
read back by retention enforcement and the read-time visibility constraint.
The store carries policy flags only — never provider content, identifiers or
links.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from roleradar.config import RetentionPolicy, SourceConfig
from roleradar.models import SourcePolicy


def upsert_source_policies(
    session: Session, sources: dict[str, SourceConfig], now: datetime
) -> int:
    """Persist the active policy of every configured source (idempotent)."""
    written = 0
    for key, source in sorted(sources.items()):
        policy: dict[str, object] = {"remove_expired": source.retention.remove_expired}
        row = session.get(SourcePolicy, key)
        if row is None:
            session.add(SourcePolicy(source_key=key, policy=policy, updated_at=now))
            written += 1
        elif row.policy != policy or row.updated_at != now:
            row.policy = dict(policy)
            row.updated_at = now
            written += 1
    session.flush()
    return written


def stored_policies(session: Session) -> dict[str, dict[str, object]]:
    """All persisted policy payloads: source_key -> policy dict."""
    return {
        row.source_key: dict(row.policy)
        for row in session.execute(select(SourcePolicy)).scalars().all()
    }


def effective_policies(
    session: Session, sources: dict[str, SourceConfig]
) -> dict[str, RetentionPolicy]:
    """Effective retention policy per source over the union of config and store.

    Configured sources follow the current configuration (their policy is
    re-persisted on the next writer pass); sources that only exist in the
    store (removed from configuration) keep their persisted obligation.
    """
    stored = stored_policies(session)
    result: dict[str, RetentionPolicy] = {}
    for key in sorted(set(sources) | set(stored)):
        if key in sources:
            result[key] = sources[key].retention
        else:
            payload = stored.get(key, {})
            result[key] = RetentionPolicy(remove_expired=bool(payload.get("remove_expired", False)))
    return result


def restricted_sources(session: Session, sources: dict[str, SourceConfig]) -> frozenset[str]:
    """Sources whose approved expiry is a read-time visibility constraint.

    Conservative union: a source is restricted when EITHER the current config
    OR the persisted policy marks `remove_expired`, so a policy change can
    never expose content that still needs erasure before cleanup runs.
    """
    stored = stored_policies(session)
    restricted = {key for key, source in sources.items() if source.retention.remove_expired}
    for key, payload in stored.items():
        if bool(payload.get("remove_expired", False)):
            restricted.add(key)
    return frozenset(restricted)
