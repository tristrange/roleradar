"""M07A review writer: locked, transactional personal-decision mutations (ADR 0008).

Every review write reuses the existing PostgreSQL advisory writer lock (the
same key as ingestion, retention, reconciliation and live request accounting)
with a NONBLOCKING attempt: when a scheduler pass holds it across provider
calls, review writes answer `503 writer_busy` with a retry message while reads
keep working. The lock is taken WITHOUT ingestion run reconciliation, on its
own dedicated AUTOCOMMIT connection that is closed (never pooled) on release,
and held through commit and receipt publication.

Under the lock, one transaction resolves and validates the target and prior
state against the same retention clock and scope, applies the transition, and
commits before success is sent. Database errors roll the whole change back and
surface as one sanitized `500 database_error` — every failure leaves the
durable state intact. Review reads and writes make zero provider requests.

Semantics are desired-state: a repeat with the current basis when the state
already matches succeeds with no write, no timestamp change, no duplicate and
no fresh undo receipt; a retry of the latest identical committed request
returns the prior success and receipt while the committed state still matches —
but only while the receipt is still live (unconsumed, within its ten-minute
life) and its recorded post-action context (identity, affected set, or the
captured occurrence association) still matches under the lock, so a changed
identity or association is never bypassed by a matching displayed state.
Stale state/identity/invalid transitions answer typed `409`s; unknown targets
`404`; malformed input a sanitized `422`. Only one recent undo receipt is kept
in this local API process (ten-minute maximum life, replaced on the next
committed review change, consumed by Undo, forgotten on restart) — never in
browser storage, the URL or the database. An Undo revalidates the receipt's
identity, current ownership, consumption state and expiration under the writer
lock before applying anything, so an interleaved committed change or a
concurrent duplicate Undo can neither replace nor double-apply it.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from roleradar.api.schemas import ReviewActionResult
from roleradar.catalog.decisions import (
    MAX_RECEIPT_LENGTH,
    UNDO_RECEIPT_MAX_AGE_SECONDS,
    ActionTarget,
    ActionTargetError,
    DecisionStatus,
    ResolvedDecision,
    affected_entries,
    decision_association_context,
    decision_basis_payload,
    handle_status,
    issue_basis,
    new_basis_key,
    new_receipt_token,
    occurrence_reference_lawful,
    parse_basis,
    reference_is_withheld,
    resolve_action_target,
    resolve_all,
    vacancy_basis_payload,
)
from roleradar.catalog.policies import restricted_sources
from roleradar.config import SourceConfig
from roleradar.exclusion import PrivateExclusions
from roleradar.ingestion.lock import InfrastructureError, IngestionLock, LockBusyError
from roleradar.models import VacancyDecision


class ReviewError(Exception):
    """A typed, sanitized review-write failure. `code` never carries payloads."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass
class UndoRecord:
    """One recent committed review change, held in the local API process only.

    Keeps only the affected local IDs, the prior personal state, the decision
    times and the before/after validation context — never provider content.
    """

    token: str
    created_at: datetime
    request_key: str
    action: str  # "vacancy" | "decision"
    handle: int  # exact requested handle
    decision_id: int | None  # for decision-kind actions
    requested_state: str
    # Prior rows of the affected decision set (full snapshots for recreation).
    prior: list[dict[str, Any]]
    created_ids: list[int]
    # Identity context to revalidate at undo time.
    identity: dict[str, Any]
    # Expected affected decision set AFTER the original action.
    post_affected: list[list[Any]]
    consumed: bool = False


def _request_key(action: str, target_id: int, state: str, payload: dict[str, Any]) -> str:
    raw = json.dumps(
        {"action": action, "target": target_id, "state": state, "basis": payload},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _decision_snapshot(r: ResolvedDecision) -> dict[str, Any]:
    d = r.decision
    return {
        "id": d.id,
        "state": d.state,
        "decided_at": d.decided_at.isoformat(),
        "vacancy_id": d.vacancy_id,
        "occurrence_id": d.occurrence_id,
    }


class ReviewWriter:
    """Serializes review mutations under the shared writer lock (single-process
    `serve` scope for the undo receipt)."""

    def __init__(
        self,
        engine: Engine,
        session_factory: sessionmaker[Session],
        sources: dict[str, SourceConfig],
        now: Any,
        exclusions: PrivateExclusions | None = None,
    ) -> None:
        self._engine = engine
        self._factory = session_factory
        self._sources = sources
        self._now = now
        # M09 (ADR 0009 follow-up): private read-boundary exclusions. Withheld
        # vacancies never get an action basis and never accept a write or Undo.
        self._exclusions = exclusions
        # Per-process basis signing key: a restart invalidates outstanding
        # bases, which then answer typed 409 and are refreshed by a fresh read.
        self._key = new_basis_key()
        self._receipt_token: str | None = None
        self._receipt: UndoRecord | None = None
        self._last_request_key: str | None = None

    # -- M09 exclusion helpers ------------------------------------------------

    def _excluded_ids(self, session: Session) -> frozenset[int]:
        """Vacancy handles withheld by the private read boundary at this snapshot."""
        if self._exclusions is None:
            return frozenset()
        return self._exclusions.vacancy_ids(session)

    def _occ_withheld(self, session: Session) -> Any:
        """Predicate marking occurrences tied to an excluded namespace (Undo)."""
        if self._exclusions is None:
            return None
        exclusions = self._exclusions
        mc = exclusions.matching.with_persisted_boards(session)
        return lambda occ: exclusions.occurrence_tied(occ, mc)

    # -- basis issuance (read side; called from app.py) ----------------------

    def issue_vacancy_basis(
        self,
        session: Session,
        handle_id: int,
        now: datetime,
        resolutions: list[ResolvedDecision] | None = None,
        *,
        excluded: frozenset[int] | None = None,
    ) -> str | None:
        """Issue a vacancy action basis for a valid retained target, or None
        when the handle is not currently eligible (no basis is issued then).
        M09: a private-exclusion-withheld handle is never eligible."""
        restricted = restricted_sources(session, self._sources)
        if excluded is None:
            excluded = self._excluded_ids(session)
        try:
            target = resolve_action_target(session, handle_id, now, restricted, excluded=excluded)
        except ActionTargetError:
            return None
        if resolutions is None:
            resolutions = resolve_all(session, now, restricted, excluded=excluded)
        affected = affected_entries(resolutions, target.vacancy.id)
        return issue_basis(self._key, vacancy_basis_payload(target, affected))

    def issue_decision_basis(self, session: Session, resolved: ResolvedDecision) -> str:
        # M09: a withheld (EXCLUDED) reference is retained content-free but
        # never actionable — no basis is issued for it.
        if resolved.status == DecisionStatus.EXCLUDED:
            return ""
        return issue_basis(self._key, decision_basis_payload(session, resolved))

    # -- retry preconditions (under the writer lock) ---------------------------

    def _live_receipt(self, now: datetime) -> UndoRecord | None:
        """The held receipt while it is still owned, unconsumed and unexpired.
        Consumption and the ten-minute life are respected on every path that
        would hand the receipt out again."""
        receipt = self._receipt
        if (
            receipt is None
            or receipt.consumed
            or (now - receipt.created_at).total_seconds() > UNDO_RECEIPT_MAX_AGE_SECONDS
        ):
            return None
        return receipt

    @staticmethod
    def _vacancy_context_intact(
        record: UndoRecord, target: ActionTarget, affected: list[list[Any]]
    ) -> bool:
        """Whether a vacancy-kind receipt's recorded post-action context still
        matches the current committed state: the resolved identity (handle,
        canonical ID, member IDs, action anchor) and the expected affected
        decision set after the original action."""
        identity = {
            "handle": target.handle,
            "canon": target.vacancy.id,
            "members": list(target.member_ids),
            "anchor": target.anchor.id,
        }
        return identity == record.identity and affected == record.post_affected

    def _reference_context_intact(self, session: Session, record: UndoRecord) -> bool:
        """Whether a decision-kind receipt's recorded association context still
        matches the current catalog: the coarse handle status plus the captured
        occurrence's current canonical group and member set (a merge, split or
        retention purge + replan that moved the occurrence changes it even when
        the handle status alone does not)."""
        if not record.prior:
            return False
        p = record.prior[0]
        if reference_is_withheld(
            session, p["vacancy_id"], p.get("occurrence_id"), self._excluded_ids(session)
        ):
            return False
        if handle_status(session, record.handle) != record.identity.get("handle_status"):
            return False
        current = decision_association_context(session, p["vacancy_id"], p.get("occurrence_id"))
        return current == record.identity.get("association")

    # -- lock ----------------------------------------------------------------

    def _acquire(self) -> IngestionLock:
        lock = IngestionLock(self._engine)
        try:
            # Nonblocking attempt, without ingestion run reconciliation.
            lock.acquire(reconcile=False)
        except LockBusyError:
            raise ReviewError(
                503,
                "writer_busy",
                "another catalog writer holds the database lock; retry shortly",
            ) from None
        except InfrastructureError as exc:
            raise ReviewError(
                503,
                "writer_unavailable",
                f"the database writer lock is unavailable ({exc.category})",
            ) from None
        return lock

    # -- mutations ------------------------------------------------------------

    def apply_vacancy_action(self, job_id: int, state: str, basis: str) -> ReviewActionResult:
        payload = parse_basis(self._key, basis)
        if payload is None or payload.get("kind") != "vacancy" or payload.get("handle") != job_id:
            raise ReviewError(409, "invalid_basis", "the action basis is invalid for this target")
        request_key = _request_key("vacancy", job_id, state, payload)
        lock = self._acquire()
        try:
            session = self._factory()
            try:
                session.begin()
                result, record = self._apply_vacancy(session, job_id, state, payload, request_key)
                session.commit()
            except ReviewError:
                session.rollback()
                raise
            except SQLAlchemyError:
                session.rollback()
                raise ReviewError(
                    500, "database_error", "the review change was rolled back; no state changed"
                ) from None
            except Exception:
                # Any other failure also rolls the whole change back and is
                # surfaced as one sanitized error (never the raw exception).
                session.rollback()
                raise ReviewError(
                    500, "review_failed", "the review change was rolled back; no state changed"
                ) from None
            finally:
                session.close()
            # Receipt publication stays under the lock, after commit.
            self._publish(record, request_key, result)
            return result
        finally:
            lock.release()

    def _apply_vacancy(
        self,
        session: Session,
        job_id: int,
        state: str,
        payload: dict[str, Any],
        request_key: str,
    ) -> tuple[ReviewActionResult, UndoRecord | None]:
        now = self._now()
        restricted = restricted_sources(session, self._sources)
        excluded = self._excluded_ids(session)
        try:
            target = resolve_action_target(session, job_id, now, restricted, excluded=excluded)
        except ActionTargetError as exc:
            status = 404 if exc.code == "unknown_target" else 409
            raise ReviewError(status, exc.code, exc.args[0] if exc.args else exc.code) from None
        resolutions = resolve_all(session, now, restricted, excluded=excluded)
        affected = affected_entries(resolutions, target.vacancy.id)
        current = vacancy_basis_payload(target, affected)
        states = {e[1] for e in affected}
        # A retry of the latest IDENTICAL committed request returns the prior
        # success and receipt when the committed state still matches the
        # requested desired state — even though the stored basis predates the
        # change (its affected set no longer matches the current one). The
        # receipt must still be live (unconsumed, unexpired) AND its recorded
        # post-action context must still match under the lock: a changed
        # identity, membership, anchor or affected decision set (merge, split,
        # retention change) is a typed stale, never a cached success.
        receipt = self._live_receipt(now)
        is_latest_retry = request_key == self._last_request_key and receipt is not None
        retry_context_ok = (
            is_latest_retry
            and receipt is not None
            and receipt.action == "vacancy"
            and self._vacancy_context_intact(receipt, target, affected)
        )
        state_matches = (not affected and state == "unreviewed") or (
            bool(affected) and states == {state}
        )
        if current != payload:
            if retry_context_ok and state_matches and receipt is not None:
                return (
                    ReviewActionResult(
                        changed=False,
                        target={"kind": "vacancy", "id": job_id},
                        state=state,
                        decision_id=affected[0][0] if affected else None,
                        undo_receipt=receipt.token,
                    ),
                    None,
                )
            raise ReviewError(
                409,
                "stale_basis",
                "the vacancy identity, membership, anchor or decision set changed; refresh",
            )
        affected_resolutions = [
            r
            for r in resolutions
            if r.status.value == "resolved"
            and r.vacancy is not None
            and r.vacancy.id == target.vacancy.id
        ]
        identity = {
            "handle": job_id,
            "canon": target.vacancy.id,
            "members": list(target.member_ids),
            "anchor": target.anchor.id,
        }
        prior_receipt = self._receipt_token if retry_context_ok else None
        if state == "unreviewed":
            if not affected:
                # Desired state already matches: no write, no fresh receipt.
                return (
                    ReviewActionResult(
                        changed=False,
                        target={"kind": "vacancy", "id": job_id},
                        state="unreviewed",
                        undo_receipt=prior_receipt,
                    ),
                    None,
                )
            # Clear the resolved group atomically (incl. an explicit conflict
            # restore). Unrelated reference-only decisions stay intact.
            prior = [_decision_snapshot(r) for r in affected_resolutions]
            for r in affected_resolutions:
                session.delete(r.decision)
            session.flush()
            record = UndoRecord(
                token="",
                created_at=now,
                request_key=request_key,
                action="vacancy",
                handle=job_id,
                decision_id=None,
                requested_state=state,
                prior=prior,
                created_ids=[],
                identity=identity,
                post_affected=[],
            )
            return (
                ReviewActionResult(
                    changed=True,
                    target={"kind": "vacancy", "id": job_id},
                    state="unreviewed",
                    undo_receipt="",  # published after commit
                ),
                record,
            )
        # saved / dismissed: only on an eligible unreviewed vacancy, or a
        # no-op repeat when the group already has exactly that state.
        if affected:
            if states == {state}:
                return (
                    ReviewActionResult(
                        changed=False,
                        target={"kind": "vacancy", "id": job_id},
                        state=state,
                        decision_id=affected[0][0],
                        decided_at=_parse_dt(affected_resolutions[0].decision.decided_at),
                        undo_receipt=prior_receipt,
                    ),
                    None,
                )
            raise ReviewError(
                409,
                "invalid_transition",
                "the vacancy already has a different decision; restore it first (switching "
                "between saved and dismissed requires a restore)",
            )
        decision = VacancyDecision(
            state=state,
            decided_at=now,
            vacancy_id=job_id,  # the exact requested handle, incl. an alias
            occurrence_id=target.anchor.id,
        )
        session.add(decision)
        session.flush()
        record = UndoRecord(
            token="",
            created_at=now,
            request_key=request_key,
            action="vacancy",
            handle=job_id,
            decision_id=None,
            requested_state=state,
            prior=[],
            created_ids=[decision.id],
            identity=identity,
            post_affected=[[decision.id, state, job_id, target.anchor.id]],
        )
        return (
            ReviewActionResult(
                changed=True,
                target={"kind": "vacancy", "id": job_id},
                state=state,
                decision_id=decision.id,
                decided_at=now,
                undo_receipt="",
            ),
            record,
        )

    def apply_decision_action(self, decision_id: int, basis: str) -> ReviewActionResult:
        """PUT /review/decisions/{decision_id}: only an unreviewed clear of a
        currently reference-only (unlinked) decision."""
        payload = parse_basis(self._key, basis)
        if (
            payload is None
            or payload.get("kind") != "decision"
            or payload.get("did") != decision_id
        ):
            raise ReviewError(409, "invalid_basis", "the action basis is invalid for this decision")
        request_key = _request_key("decision", decision_id, "unreviewed", payload)
        lock = self._acquire()
        try:
            session = self._factory()
            try:
                session.begin()
                result, record = self._apply_decision(session, decision_id, payload, request_key)
                session.commit()
            except ReviewError:
                session.rollback()
                raise
            except SQLAlchemyError:
                session.rollback()
                raise ReviewError(
                    500, "database_error", "the review change was rolled back; no state changed"
                ) from None
            except Exception:
                # Any other failure also rolls the whole change back and is
                # surfaced as one sanitized error (never the raw exception).
                session.rollback()
                raise ReviewError(
                    500, "review_failed", "the review change was rolled back; no state changed"
                ) from None
            finally:
                session.close()
            self._publish(record, request_key, result)
            return result
        finally:
            lock.release()

    def _apply_decision(
        self,
        session: Session,
        decision_id: int,
        payload: dict[str, Any],
        request_key: str,
    ) -> tuple[ReviewActionResult, UndoRecord | None]:
        now = self._now()
        restricted = restricted_sources(session, self._sources)
        decision = session.get(VacancyDecision, decision_id)
        if decision is None:
            # A retry of the latest IDENTICAL committed reference restore: the
            # row was deleted by that very request (e.g. its success response
            # was lost). Return the prior success and its receipt instead of
            # 404 — but only while that receipt is still live (unconsumed,
            # unexpired) AND its recorded association context still matches the
            # current catalog under the lock. After its Undo ran, or after a
            # merge/split/retention change moved the captured occurrence, the
            # stale request is rejected so the caller refreshes.
            receipt = self._live_receipt(now)
            if (
                request_key == self._last_request_key
                and receipt is not None
                and receipt.action == "decision"
                and self._reference_context_intact(session, receipt)
            ):
                return (
                    ReviewActionResult(
                        changed=False,
                        target={"kind": "decision", "id": decision_id},
                        state="unreviewed",
                        undo_receipt=receipt.token,
                    ),
                    None,
                )
            raise ReviewError(404, "unknown_target", f"unknown decision: {decision_id}")
        resolved = resolve_all(session, now, restricted, excluded=self._excluded_ids(session))
        match = next((r for r in resolved if r.decision.id == decision_id), None)
        if match is None or match.status.value == "resolved":
            raise ReviewError(
                409,
                "invalid_transition",
                "this action cannot clear a resolved group; use the vacancy restore action",
            )
        if match.status == DecisionStatus.EXCLUDED:
            # M09: a withheld reference is retained content-free but inert.
            raise ReviewError(
                409,
                "withheld_private_exclusion",
                "this reference is withheld by the private read boundary and cannot be changed",
            )
        current = decision_basis_payload(session, match)
        if current != payload:
            raise ReviewError(
                409,
                "stale_basis",
                "the decision's reference resolution changed; read fresh and retry",
            )
        prior = [_decision_snapshot(match)]
        session.delete(decision)
        session.flush()
        record = UndoRecord(
            token="",
            created_at=now,
            request_key=request_key,
            action="decision",
            handle=decision.vacancy_id,
            decision_id=decision_id,
            requested_state="unreviewed",
            prior=prior,
            created_ids=[],
            identity={
                "handle": decision.vacancy_id,
                "handle_status": handle_status(session, decision.vacancy_id),
                # Full association context: a later merge/split or retention
                # purge + replan can move the captured occurrence's group
                # while the coarse handle status stays the same.
                "association": decision_association_context(
                    session, decision.vacancy_id, decision.occurrence_id
                ),
            },
            post_affected=[],
        )
        return (
            ReviewActionResult(
                changed=True,
                target={"kind": "decision", "id": decision_id},
                state="unreviewed",
                undo_receipt="",
            ),
            record,
        )

    def undo(self, receipt: str) -> ReviewActionResult:
        if not isinstance(receipt, str) or not receipt or len(receipt) > MAX_RECEIPT_LENGTH:
            raise ReviewError(422, "invalid_request", "the undo receipt is malformed")
        lock = self._acquire()
        try:
            # The receipt is revalidated UNDER the lock: an interleaved
            # committed review change may have replaced it, or a concurrent
            # duplicate Undo consumed it, since this request arrived.
            now = self._now()
            record = (
                self._receipt
                if (self._receipt is not None and self._receipt_token == receipt)
                else None
            )
            if record is None:
                raise ReviewError(
                    409,
                    "unknown_receipt",
                    "no undo receipt is held (it expired, was replaced by a newer change, or the "
                    "process restarted); durable Restore stays available in the "
                    "Saved/Dismissed views",
                )
            if record.consumed:
                # A repeated successful undo has no further effect.
                return ReviewActionResult(
                    changed=False,
                    target={"kind": record.action, "id": record.decision_id or record.handle},
                    state="unreviewed",
                    undo_receipt=None,
                )
            if (now - record.created_at).total_seconds() > UNDO_RECEIPT_MAX_AGE_SECONDS:
                raise ReviewError(
                    409,
                    "receipt_expired",
                    "the undo receipt has exceeded its ten-minute life; use Restore in the "
                    "Saved/Dismissed views",
                )
            session = self._factory()
            try:
                session.begin()
                result = self._apply_undo(session, record, now)
                session.commit()
            except ReviewError:
                session.rollback()
                raise
            except SQLAlchemyError:
                session.rollback()
                raise ReviewError(
                    500, "database_error", "the undo was rolled back; no state changed"
                ) from None
            except Exception:
                session.rollback()
                raise ReviewError(
                    500, "review_failed", "the undo was rolled back; no state changed"
                ) from None
            finally:
                session.close()
            # The receipt is consumed by the undo (a repeat is a no-op); no new
            # one is issued. The next committed review change replaces it.
            record.consumed = True
            return result
        finally:
            lock.release()

    def _apply_undo(
        self, session: Session, record: UndoRecord, now: datetime
    ) -> ReviewActionResult:
        restricted = restricted_sources(session, self._sources)
        excluded = self._excluded_ids(session)
        if record.action == "vacancy":
            try:
                target = resolve_action_target(
                    session, record.handle, now, restricted, excluded=excluded
                )
            except ActionTargetError as exc:
                raise ReviewError(
                    409, "stale_receipt", exc.args[0] if exc.args else exc.code
                ) from None
            resolutions = resolve_all(session, now, restricted, excluded=excluded)
            affected = affected_entries(resolutions, target.vacancy.id)
            identity = {
                "handle": record.handle,
                "canon": target.vacancy.id,
                "members": list(target.member_ids),
                "anchor": target.anchor.id,
            }
            if identity != record.identity or affected != record.post_affected:
                raise ReviewError(
                    409,
                    "stale_receipt",
                    "the identity or decision state changed after the original action; the undo "
                    "receipt no longer applies",
                )
            if record.created_ids:
                # Inverse of a create: remove exactly the created decisions.
                for did in record.created_ids:
                    row = session.get(VacancyDecision, did)
                    if row is not None:
                        session.delete(row)
                session.flush()
                return ReviewActionResult(
                    changed=True,
                    target={"kind": "vacancy", "id": record.handle},
                    state="unreviewed",
                    undo_receipt=None,
                )
            # Inverse of a clear: recreate the cleared decisions with FRESH
            # IDs, the original decision times and lawful associations (an
            # erased or now-prohibited occurrence reference is recreated
            # detached).
            for p in record.prior:
                occ_ref = occurrence_reference_lawful(
                    session,
                    p.get("occurrence_id"),
                    now,
                    restricted,
                    occ_withheld=self._occ_withheld(session),
                )
                session.add(
                    VacancyDecision(
                        state=p["state"],
                        decided_at=_parse_dt(p["decided_at"]),
                        vacancy_id=p["vacancy_id"],
                        occurrence_id=occ_ref,
                    )
                )
            session.flush()
            new_state = (
                "conflict"
                if len({p["state"] for p in record.prior}) > 1
                else record.prior[0]["state"]
            )
            return ReviewActionResult(
                changed=True,
                target={"kind": "vacancy", "id": record.handle},
                state=new_state,
                undo_receipt=None,
            )
        # decision-kind undo: recreate the single cleared reference decision.
        existing = session.get(VacancyDecision, record.decision_id)
        if existing is not None:
            raise ReviewError(
                409,
                "stale_receipt",
                "a decision with this ID exists again; the receipt no longer applies",
            )
        if handle_status(session, record.handle) != record.identity.get("handle_status"):
            raise ReviewError(
                409, "stale_receipt", "the handle's identity changed after the original action"
            )
        p = record.prior[0]
        if reference_is_withheld(session, p["vacancy_id"], p.get("occurrence_id"), excluded):
            raise ReviewError(
                409, "stale_receipt", "the reference is withheld by the private read boundary"
            )
        # Revalidate the reference's full catalog association under the lock:
        # recreating against an occurrence whose group has since moved would
        # silently transfer the decision to a different vacancy.
        current_assoc = decision_association_context(
            session, p["vacancy_id"], p.get("occurrence_id")
        )
        if current_assoc != record.identity.get("association"):
            raise ReviewError(
                409,
                "stale_receipt",
                "the reference's catalog association changed after the original action "
                "(merge, split or retention replan); the undo receipt no longer applies",
            )
        occ_ref = occurrence_reference_lawful(
            session,
            p.get("occurrence_id"),
            now,
            restricted,
            occ_withheld=self._occ_withheld(session),
        )
        session.add(
            VacancyDecision(
                state=p["state"],
                decided_at=_parse_dt(p["decided_at"]),
                vacancy_id=p["vacancy_id"],
                occurrence_id=occ_ref,
            )
        )
        session.flush()
        return ReviewActionResult(
            changed=True,
            target={"kind": "decision", "id": record.decision_id},
            state=p["state"],
            undo_receipt=None,
        )

    # -- receipt store ---------------------------------------------------------

    def _publish(
        self, record: UndoRecord | None, request_key: str, result: ReviewActionResult
    ) -> None:
        if record is None:
            return
        record.token = new_receipt_token()
        record.created_at = self._now()
        self._receipt_token = record.token
        self._receipt = record
        self._last_request_key = request_key
        result.undo_receipt = record.token


def _parse_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return datetime.fromisoformat(str(value))
