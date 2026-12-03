"""Catalog writes. One page commits as a unit inside the caller's transaction.

Identity is (source_key, external_id); each new occurrence starts its own
canonical vacancy (ADR 0002). After a page is upserted, the shared partition
planner (roleradar.catalog.planner, ADR 0004) recomputes grouping from
supported posting-level evidence plus durable rejections, and every affected
canonical vacancy is refreshed: canonical fields resolve by field-specific
authority tier and recency (never last-write-wins) with inspectable per-field
provenance, and Denmark eligibility by the deterministic classifier.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from roleradar.catalog.geo import classify_eligibility
from roleradar.catalog.planner import MatchingConfig, apply_plan, plan_catalog
from roleradar.domain import DenmarkEligibility, ObservationPage, SourceObservation, WorkMode
from roleradar.models import SourceOccurrence, Vacancy

# Canonical claim fields resolved onto the vacancy from its occurrences.
_RESOLVED_TEXT_FIELDS = (
    "title",
    "employer_label",
    "location_text",
    "employment_type",
    "geography_text",
)


@dataclass(frozen=True)
class PageCounters:
    rows_seen: int
    rows_rejected: int
    rows_inserted: int
    rows_updated: int


def apply_page(
    session: Session,
    source_key: str,
    page: ObservationPage,
    observed_at: datetime,
    *,
    source_tier: int = 1,
    matching: MatchingConfig | None = None,
) -> PageCounters:
    """Upsert occurrences, replan identity with the shared planner, refresh.

    Identity is (source_key, external_id). Replay preserves both IDs and the
    first observation time; mutable source claims (title, links, etc.) update.
    Publication data is filled when evidence arrives and left unknown
    otherwise. Verification is not performed yet, so last_verified_at stays
    NULL. The shared partition planner (ADR 0004) runs after the upserts, so a
    replayed page after a merge or correction updates in place and produces
    the same memberships as a full reconcile.
    """
    mc = matching or MatchingConfig()
    inserted = 0
    updated = 0
    touched_vacancy_ids: set[int] = set()
    for observation in page.observations:
        occurrence = session.execute(
            select(SourceOccurrence).where(
                SourceOccurrence.source_key == source_key,
                SourceOccurrence.external_id == observation.external_id,
            )
        ).scalar_one_or_none()
        if occurrence is None:
            vacancy = Vacancy(
                title=observation.title,
                employer_label=observation.employer_label,
                location_text=observation.location_text,
                work_mode=observation.work_mode,
                employment_type=observation.employment_type,
                geography_text=observation.geography_text,
                # Recomputed by refresh_vacancy below from all occurrences.
                denmark_eligibility=DenmarkEligibility.UNKNOWN,
                created_at=observed_at,
                updated_at=observed_at,
            )
            session.add(vacancy)
            session.flush()
            occurrence = SourceOccurrence(
                source_key=source_key,
                external_id=observation.external_id,
                vacancy_id=vacancy.id,
                **_claim_fields(observation),
                authority_tier=source_tier,
                published_at=observation.published_at,
                published_at_precision=observation.published_at_precision,
                expires_at=observation.expires_at,
                expires_at_precision=observation.expires_at_precision,
                first_observed_at=observed_at,
                last_observed_at=observed_at,
                last_verified_at=None,
            )
            session.add(occurrence)
            session.flush()
            vacancy.anchor_occurrence_id = occurrence.id
            vacancy.first_discovered_at = observed_at
            inserted += 1
            touched_vacancy_ids.add(vacancy.id)
        else:
            _update_claims(occurrence, observation, observed_at)
            occurrence.authority_tier = source_tier
            updated += 1
            touched_vacancy_ids.add(occurrence.vacancy_id)

    # Shared partition planner: same memberships as a full reconcile (ADR 0004).
    apply_plan(session, plan_catalog(session, mc), mc, observed_at)

    for vacancy_id in touched_vacancy_ids:
        affected = session.get(Vacancy, vacancy_id)
        if affected is not None:
            # Reload the occurrences collection: rows created or moved above
            # via foreign keys are not reflected in a stale in-memory collection.
            session.refresh(affected, attribute_names=["occurrences"])
            refresh_vacancy(affected)
    session.flush()
    return PageCounters(
        rows_seen=len(page.observations) + len(page.rejected),
        rows_rejected=len(page.rejected),
        rows_inserted=inserted,
        rows_updated=updated,
    )


def _provenance(occ: SourceOccurrence) -> dict[str, object]:
    return {
        "source_key": occ.source_key,
        "external_id": occ.external_id,
        "authority_tier": occ.authority_tier,
        "last_observed_at": occ.last_observed_at.isoformat(),
    }


def refresh_vacancy(vacancy: Vacancy) -> None:
    """Resolve canonical fields from occurrences by authority tier, then recency.

    For each field, the value comes from the highest-authority occurrence
    (lowest `authority_tier`) that carries a value for it; ties break to the
    most recently observed occurrence, then lowest occurrence id. This is
    field-specific authority + recency per ADR 0002 — never last-write-wins.
    The winning permitted occurrence for each resolved field is recorded in
    `field_provenance` (derived from this shared resolver). Denmark eligibility
    is recomputed by the deterministic classifier from explicit structured
    restriction evidence only. `first_discovered_at` is the earliest RoleRadar
    first observation among members, kept separate from handle creation time.
    An empty (content-free) handle carries no content fields at all.
    """
    occurrences = sorted(
        vacancy.occurrences,
        key=lambda o: (o.authority_tier, -o.last_observed_at.timestamp(), o.id),
    )
    if not occurrences:
        # Content-free handle: no lawful source content survives.
        vacancy.title = None
        for field in _RESOLVED_TEXT_FIELDS:
            setattr(vacancy, field, None)
        vacancy.work_mode = WorkMode.UNKNOWN
        vacancy.denmark_eligibility = DenmarkEligibility.UNKNOWN
        vacancy.eligibility_evidence = None
        vacancy.field_provenance = None
        vacancy.first_discovered_at = None
        return
    provenance: dict[str, object] = {}
    # Optional fields are cleared first: when no occurrence supplies a value
    # (e.g. a replay withdraws a location), the canonical field must become
    # unknown too instead of keeping a stale value. `title` is NOT NULL on
    # every occurrence, so it is resolved directly without clearing.
    for field in _RESOLVED_TEXT_FIELDS:
        if field == "title":
            continue
        setattr(vacancy, field, None)
        for occ in occurrences:
            value = getattr(occ, field)
            if value is not None:
                setattr(vacancy, field, value)
                provenance[field] = _provenance(occ)
                break
    vacancy.title = occurrences[0].title
    provenance["title"] = _provenance(occurrences[0])
    vacancy.work_mode = WorkMode.UNKNOWN
    for occ in occurrences:
        if occ.work_mode is not WorkMode.UNKNOWN:
            vacancy.work_mode = occ.work_mode
            provenance["work_mode"] = _provenance(occ)
            break
    eligibility, evidence = classify_eligibility(occurrences)
    vacancy.denmark_eligibility = eligibility
    vacancy.eligibility_evidence = evidence
    vacancy.field_provenance = provenance
    vacancy.first_discovered_at = min(o.first_observed_at for o in occurrences)
    latest = max((o.last_observed_at for o in occurrences), default=vacancy.updated_at)
    vacancy.updated_at = max(vacancy.updated_at, latest)


def _claim_fields(observation: SourceObservation) -> dict[str, object]:
    return {
        "title": observation.title,
        "employer_label": observation.employer_label,
        "location_text": observation.location_text,
        "work_mode": observation.work_mode,
        "employment_type": observation.employment_type,
        "geography_text": observation.geography_text,
        "candidate_locations": (
            list(observation.candidate_locations) if observation.candidate_locations else None
        ),
        "timezone_restrictions": (
            list(observation.timezone_restrictions) if observation.timezone_restrictions else None
        ),
        "upstream_source": observation.upstream_source,
        "upstream_external_id": observation.upstream_external_id,
        "listing_url": observation.listing_url,
        "apply_url": observation.apply_url,
    }


def _update_claims(
    occurrence: SourceOccurrence, observation: SourceObservation, observed_at: datetime
) -> None:
    for key, value in _claim_fields(observation).items():
        setattr(occurrence, key, value)
    occurrence.last_observed_at = observed_at
    # Publication is filled when evidence arrives; it is not overwritten by
    # absence of evidence on later observations.
    if occurrence.published_at is None and observation.published_at is not None:
        occurrence.published_at = observation.published_at
        occurrence.published_at_precision = observation.published_at_precision
    if observation.expires_at is not None:
        occurrence.expires_at = observation.expires_at
        occurrence.expires_at_precision = observation.expires_at_precision
