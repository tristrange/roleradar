"""Deterministic cross-source identity matching (ADR 0002, M02C; ADR 0003, M02D).

Automatic matches happen ONLY on strong identity evidence:

- ``upstream_board_id``: the provider exposes an upstream ATS board identity
  (e.g. Freehire ``source=ashby`` + ``external_id="<board>:<job-id>"``) that
  points at the same board posting our ``<kind>-<board>`` occurrence namespace
  uses. Board-based ATS kinds whose upstream IDs embed ``board:id``.
- ``canonical_listing_url``: two occurrences from different namespaces carry
  the exact same absolute listing URL whose host is NOT one of the configured
  providers' own hosts AND whose URL matches one of the configured
  posting-level patterns (ADR 0003: host-anchored, posting-id-bearing, e.g.
  ``^https://boards\\.greenhouse\\.io/<tenant>/jobs/<id>``). A generic careers
  page, a shared application landing page, or any URL that does not carry
  posting-level identity evidence never drives a merge.

No title-only matching, no fuzzy matching, no embeddings, no LLMs. Every match
is recorded in ``vacancy_matches`` with its evidence and is reversible. All
source occurrences and their provenance are always preserved; distinct
requisitions (different IDs/URLs) are never merged.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from roleradar.config import DEFAULT_CANONICAL_URL_PATTERNS
from roleradar.models import SourceOccurrence, Vacancy, VacancyMatch

# Upstream ATS kinds whose external IDs embed "<board>:<id>" (board-scoped).
BOARD_ATS_KINDS = frozenset({"ashby", "greenhouse", "lever"})

_DEFAULT_URL_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p) for p in DEFAULT_CANONICAL_URL_PATTERNS
)


def host_of(url: str) -> str | None:
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    return host.lower() if host else None


@dataclass(frozen=True)
class MatchCandidate:
    """A strong-evidence identity link from an occurrence to another occurrence."""

    foreign_occurrence_id: int
    evidence_kind: str
    evidence: dict[str, object]


def _upstream_board_candidate(
    session: Session, occurrence: SourceOccurrence
) -> MatchCandidate | None:
    source = occurrence.upstream_source
    external = occurrence.upstream_external_id
    if source not in BOARD_ATS_KINDS or not external or ":" not in external:
        return None
    board, _, board_external_id = external.partition(":")
    board, board_external_id = board.strip(), board_external_id.strip()
    if not board or not board_external_id:
        return None
    target_source_key = f"{source}-{board}"
    foreign = session.execute(
        select(SourceOccurrence)
        .where(
            SourceOccurrence.source_key == target_source_key,
            SourceOccurrence.external_id == board_external_id,
            SourceOccurrence.id != occurrence.id,
        )
        .order_by(SourceOccurrence.id)
        .limit(1)
    ).scalar_one_or_none()
    if foreign is None or foreign.vacancy_id == occurrence.vacancy_id:
        return None
    return MatchCandidate(
        foreign_occurrence_id=foreign.id,
        evidence_kind="upstream_board_id",
        evidence={
            "rule": "upstream_board_id",
            "upstream_source": source,
            "board": board,
            "board_external_id": board_external_id,
            "target_source_key": target_source_key,
            "foreign_occurrence": f"{foreign.source_key}:{foreign.external_id}",
        },
    )


def _canonical_url_candidate(
    session: Session,
    occurrence: SourceOccurrence,
    provider_hosts: frozenset[str],
    patterns: Sequence[re.Pattern[str]],
) -> MatchCandidate | None:
    url = occurrence.listing_url
    if not url:
        return None
    host = host_of(url)
    if host is None or host in provider_hosts:
        # Provider-owned URLs (aggregator/redirect links) are not canonical
        # employer posting URLs and must not drive a merge.
        return None
    if not any(p.match(url) for p in patterns):
        # ADR 0003: only posting-level identity evidence qualifies. A generic
        # careers page or shared application landing page does not uniquely
        # identify one requisition, so it must not merge.
        return None
    foreign = session.execute(
        select(SourceOccurrence)
        .where(SourceOccurrence.listing_url == url, SourceOccurrence.id != occurrence.id)
        .order_by(SourceOccurrence.id)
        .limit(1)
    ).scalar_one_or_none()
    if foreign is None or foreign.vacancy_id == occurrence.vacancy_id:
        return None
    return MatchCandidate(
        foreign_occurrence_id=foreign.id,
        evidence_kind="canonical_listing_url",
        evidence={
            "rule": "canonical_listing_url",
            "url": url,
            "url_host": host,
            "pattern": next(p.pattern for p in patterns if p.match(url)),
            "foreign_occurrence": f"{foreign.source_key}:{foreign.external_id}",
        },
    )


def _reverse_board_candidate(
    session: Session, occurrence: SourceOccurrence
) -> MatchCandidate | None:
    """Reverse lookup: this occurrence IS a board row (source_key `<kind>-<board>`);
    find existing aggregator claims pointing at the same board identity.

    Matches must work in both ingestion orders: an aggregator row that arrived
    before its board row carries the upstream claim, so when the board row
    arrives later we look the claim up from this side.
    """
    source_key = occurrence.source_key
    for kind in sorted(BOARD_ATS_KINDS):
        prefix = f"{kind}-"
        if not source_key.startswith(prefix):
            continue
        board = source_key[len(prefix) :]
        if not board:
            continue
        claimed_id = f"{board}:{occurrence.external_id}"
        foreign = session.execute(
            select(SourceOccurrence)
            .where(
                SourceOccurrence.upstream_source == kind,
                SourceOccurrence.upstream_external_id == claimed_id,
                SourceOccurrence.id != occurrence.id,
            )
            .order_by(SourceOccurrence.id)
            .limit(1)
        ).scalar_one_or_none()
        if foreign is None or foreign.vacancy_id == occurrence.vacancy_id:
            return None
        return MatchCandidate(
            foreign_occurrence_id=foreign.id,
            evidence_kind="upstream_board_id",
            evidence={
                "rule": "upstream_board_id",
                "lookup": "reverse",
                "upstream_source": kind,
                "board": board,
                "board_external_id": occurrence.external_id,
                "target_source_key": source_key,
                "foreign_occurrence": f"{foreign.source_key}:{foreign.external_id}",
            },
        )
    return None


def find_match(
    session: Session,
    occurrence: SourceOccurrence,
    provider_hosts: frozenset[str],
    canonical_url_patterns: Sequence[re.Pattern[str]] | None = None,
) -> MatchCandidate | None:
    """Find strong identity evidence linking this occurrence to another one.

    `canonical_url_patterns` defaults to the built-in posting-level patterns
    (ADR 0003); pass an empty sequence to disable URL-based matching entirely.
    """
    patterns = (
        _DEFAULT_URL_PATTERNS if canonical_url_patterns is None else tuple(canonical_url_patterns)
    )
    return (
        _upstream_board_candidate(session, occurrence)
        or _reverse_board_candidate(session, occurrence)
        or _canonical_url_candidate(session, occurrence, provider_hosts, patterns)
    )


def _min_tier(session: Session, vacancy_id: int) -> int:
    """Lowest authority tier among a vacancy's occurrences (SQL, never stale)."""
    from sqlalchemy import func

    value = session.execute(
        select(func.min(SourceOccurrence.authority_tier)).where(
            SourceOccurrence.vacancy_id == vacancy_id
        )
    ).scalar_one()
    return value if value is not None else 1


def _occurrence_count(session: Session, vacancy_id: int) -> int:
    from sqlalchemy import func

    return session.execute(
        select(func.count(SourceOccurrence.id)).where(SourceOccurrence.vacancy_id == vacancy_id)
    ).scalar_one()


def _vacancy_snapshot(vacancy: Vacancy) -> dict[str, object]:
    return {
        "id": vacancy.id,
        "title": vacancy.title,
        "employer_label": vacancy.employer_label,
        "location_text": vacancy.location_text,
        "work_mode": vacancy.work_mode.value,
        "employment_type": vacancy.employment_type,
        "geography_text": vacancy.geography_text,
        "denmark_eligibility": vacancy.denmark_eligibility.value,
        "eligibility_evidence": vacancy.eligibility_evidence,
        "created_at": vacancy.created_at.isoformat(),
        "updated_at": vacancy.updated_at.isoformat(),
    }


def apply_match(
    session: Session,
    occurrence: SourceOccurrence,
    candidate: MatchCandidate,
    now: datetime,
) -> VacancyMatch | None:
    """Link two occurrences to one canonical vacancy, recording the evidence.

    The surviving vacancy is chosen deterministically: lowest authority tier
    of its occurrences wins; ties go to the older (lower-id) vacancy. The
    occurrence that is not yet in the survivor moves there; if its previous
    vacancy becomes empty it is deleted and snapshotted into the evidence so
    the match stays exactly reversible.
    """
    foreign = session.get(SourceOccurrence, candidate.foreign_occurrence_id)
    if foreign is None:
        return None
    own_vacancy = session.get(Vacancy, occurrence.vacancy_id)
    foreign_vacancy = session.get(Vacancy, foreign.vacancy_id)
    if own_vacancy is None or foreign_vacancy is None:
        return None
    if own_vacancy.id == foreign_vacancy.id:
        return None

    survivor, moved = (
        (own_vacancy, foreign)
        if (_min_tier(session, own_vacancy.id), own_vacancy.id)
        <= (_min_tier(session, foreign_vacancy.id), foreign_vacancy.id)
        else (foreign_vacancy, occurrence)
    )
    # An active match on the moved endpoint only blocks this move when it
    # already links the moved occurrence into the survivor. A stale link to a
    # DIFFERENT vacancy is superseded: it is reversed first (recorded, so the
    # decision stays reversible) and the new evidence wins. This lets a third
    # occurrence join an already-matched vacancy instead of being rejected.
    existing = session.execute(
        select(VacancyMatch).where(
            VacancyMatch.occurrence_id == moved.id,
            VacancyMatch.reversed_at.is_(None),
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.target_vacancy_id == survivor.id:
            return None  # the proposed move is already represented
        reverse_match(session, existing, now)
    source_vacancy_id = moved.vacancy_id
    absorbed: dict[str, object] | None = None
    old_vacancy = session.get(Vacancy, source_vacancy_id)
    if old_vacancy is not None and old_vacancy.id != survivor.id:
        absorbed = _vacancy_snapshot(old_vacancy)
        moved.vacancy_id = survivor.id
        session.flush()
        if _occurrence_count(session, old_vacancy.id) == 0:
            session.delete(old_vacancy)
            session.flush()

    evidence = dict(candidate.evidence)
    evidence["absorbed_vacancy"] = absorbed
    evidence["moved_occurrence"] = f"{moved.source_key}:{moved.external_id}"
    match = VacancyMatch(
        occurrence_id=moved.id,
        source_vacancy_id=source_vacancy_id,
        target_vacancy_id=survivor.id,
        evidence_kind=candidate.evidence_kind,
        evidence=evidence,
        created_at=now,
        reversed_at=None,
    )
    session.add(match)
    session.flush()
    return match


def reverse_match(session: Session, match: VacancyMatch, now: datetime) -> None:
    """Undo a match: repoint the occurrence to its original vacancy, restoring
    the snapshotted vacancy when it was absorbed. Occurrences are never lost."""
    if match.reversed_at is not None:
        raise ValueError(f"match {match.id} is already reversed")
    occurrence = session.get(SourceOccurrence, match.occurrence_id)
    if occurrence is None:
        raise ValueError(f"match {match.id}: occurrence {match.occurrence_id} is gone")
    source_vacancy = session.get(Vacancy, match.source_vacancy_id)
    if source_vacancy is None:
        snapshot = match.evidence.get("absorbed_vacancy")
        if not isinstance(snapshot, dict):
            raise ValueError(f"match {match.id}: no absorbed vacancy snapshot to restore")
        from roleradar.domain import DenmarkEligibility, WorkMode

        source_vacancy = Vacancy(
            id=int(snapshot["id"]),
            title=str(snapshot["title"]),
            employer_label=snapshot.get("employer_label"),
            location_text=snapshot.get("location_text"),
            work_mode=WorkMode(str(snapshot["work_mode"])),
            employment_type=snapshot.get("employment_type"),
            geography_text=snapshot.get("geography_text"),
            denmark_eligibility=DenmarkEligibility(str(snapshot["denmark_eligibility"])),
            eligibility_evidence=snapshot.get("eligibility_evidence"),
            created_at=datetime.fromisoformat(str(snapshot["created_at"])),
            updated_at=datetime.fromisoformat(str(snapshot["updated_at"])),
        )
        session.add(source_vacancy)
        session.flush()
    occurrence.vacancy_id = source_vacancy.id
    match.reversed_at = now
    session.flush()


def reconcile_matches(
    session: Session,
    provider_hosts: frozenset[str],
    now: datetime,
    *,
    refresh: Callable[[Vacancy], None] | None = None,
    canonical_url_patterns: Sequence[re.Pattern[str]] | None = None,
) -> list[VacancyMatch]:
    """Full-catalog deterministic pass: match every occurrence against the rest.

    Used to reconcile existing catalog entries after the matcher lands, and
    safe to re-run (idempotent: already-matched occurrences are skipped).
    When `refresh` is given (roleradar.catalog.service.refresh_vacancy), every
    affected canonical vacancy is re-resolved (fields + eligibility) so the
    merge is reflected immediately.
    """
    applied: list[VacancyMatch] = []
    affected: set[int] = set()
    occurrences = (
        session.execute(select(SourceOccurrence).order_by(SourceOccurrence.id)).scalars().all()
    )
    for occurrence in occurrences:
        candidate = find_match(session, occurrence, provider_hosts, canonical_url_patterns)
        if candidate is None:
            continue
        match = apply_match(session, occurrence, candidate, now)
        if match is not None:
            applied.append(match)
            affected.add(match.target_vacancy_id)
            affected.add(match.source_vacancy_id)
    if refresh is not None:
        # Also re-resolve vacancies that already carry an active match, so a
        # reconcile pass repairs any stale canonical fields even when it adds
        # no new matches.
        already = (
            session.execute(
                select(VacancyMatch.target_vacancy_id).where(VacancyMatch.reversed_at.is_(None))
            )
            .scalars()
            .all()
        )
        affected.update(already)
        for vacancy_id in affected:
            vacancy = session.get(Vacancy, vacancy_id)
            if vacancy is not None:
                session.refresh(vacancy, attribute_names=["occurrences"])
                refresh(vacancy)
        session.flush()
    return applied
