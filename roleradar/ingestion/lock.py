"""Session-scoped PostgreSQL advisory lock guarding one ingestion invocation.

The lock lives on a dedicated connection and is released when that connection
closes, so a hard interruption cannot leave it held. On the next acquisition,
stale `running` run records are reconciled to a finished, failed state.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from roleradar.models import RunOutcome, RunStatus

# Two-int4 advisory lock key derived from a stable string pair.
_LOCK_A = "hashtext('roleradar')"
_LOCK_B = "hashtext('ingestion')"


class LockBusyError(Exception):
    """Another ingestion invocation holds the lock."""


class IngestionLock:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._conn: Connection | None = None

    def __enter__(self) -> IngestionLock:
        self.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()

    def acquire(self) -> None:
        conn: Connection = self._engine.connect()
        try:
            row = conn.execute(
                text(f"SELECT pg_try_advisory_lock({_LOCK_A}, {_LOCK_B})")
            ).scalar_one()
            if row is not True:
                conn.rollback()
                raise LockBusyError("another ingestion run holds the database lock")
            self._reconcile_stale_runs(conn)
            conn.commit()
        except BaseException:
            conn.close()
            raise
        self._conn = conn

    def _reconcile_stale_runs(self, conn: object) -> None:
        from sqlalchemy.engine import Connection

        assert isinstance(conn, Connection)
        now = datetime.now(UTC)
        conn.execute(
            text(
                "UPDATE ingestion_runs "
                "SET status = :status, outcome = :outcome, stop_reason = :reason, "
                "finished_at = :now, elapsed_ms = COALESCE(elapsed_ms, 0) "
                "WHERE status = :running"
            ),
            {
                "status": RunStatus.FINISHED.value,
                "outcome": RunOutcome.FAILED.value,
                "reason": "interrupted",
                "now": now,
                "running": RunStatus.RUNNING.value,
            },
        )

    def release(self) -> None:
        conn = self._conn
        self._conn = None
        if conn is None:
            return
        try:
            conn.execute(text(f"SELECT pg_advisory_unlock({_LOCK_A}, {_LOCK_B})"))
            conn.commit()
        finally:
            conn.close()
