"""Catalog writes. One page commits as a unit inside the caller's transaction."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from roleradar.domain import DenmarkEligibility, ObservationPage, SourceObservation
from roleradar.models import SourceOccurrence, Vacancy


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
) -> PageCounters:
    """Link new occurrences to new canonical vacancies; refresh re-observations.

    Identity is (source_key, external_id). Replay preserves both IDs and the
    first observation time; mutable source claims (title, links, etc.) update.
    Publication data is filled when evidence arrives and left unknown otherwise.
    Verification is not performed in M01, so last_verified_at stays NULL.
    """
    inserted = 0
    updated = 0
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
                denmark_eligibility=DenmarkEligibility.UNKNOWN,
                created_at=observed_at,
                updated_at=observed_at,
            )
            session.add(vacancy)
            session.flush()
            session.add(
                SourceOccurrence(
                    source_key=source_key,
                    external_id=observation.external_id,
                    vacancy_id=vacancy.id,
                    **_claim_fields(observation),
                    published_at=observation.published_at,
                    published_at_precision=observation.published_at_precision,
                    expires_at=observation.expires_at,
                    expires_at_precision=observation.expires_at_precision,
                    first_observed_at=observed_at,
                    last_observed_at=observed_at,
                    last_verified_at=None,
                )
            )
            inserted += 1
        else:
            _update_claims(occurrence, observation, observed_at)
            _update_claims(occurrence.vacancy, observation, observed_at)
            updated += 1
    return PageCounters(
        rows_seen=len(page.observations) + len(page.rejected),
        rows_rejected=len(page.rejected),
        rows_inserted=inserted,
        rows_updated=updated,
    )


def _claim_fields(observation: SourceObservation) -> dict[str, object]:
    return {
        "title": observation.title,
        "employer_label": observation.employer_label,
        "location_text": observation.location_text,
        "work_mode": observation.work_mode,
        "employment_type": observation.employment_type,
        "geography_text": observation.geography_text,
        "upstream_source": observation.upstream_source,
        "upstream_external_id": observation.upstream_external_id,
        "listing_url": observation.listing_url,
        "apply_url": observation.apply_url,
    }


def _update_claims(
    target: SourceOccurrence | Vacancy, observation: SourceObservation, observed_at: datetime
) -> None:
    for key, value in _claim_fields(observation).items():
        setattr(target, key, value)
    if isinstance(target, SourceOccurrence):
        target.last_observed_at = observed_at
        # Publication is filled when evidence arrives; it is not overwritten by
        # absence of evidence on later observations.
        if target.published_at is None and observation.published_at is not None:
            target.published_at = observation.published_at
            target.published_at_precision = observation.published_at_precision
        if observation.expires_at is not None:
            target.expires_at = observation.expires_at
            target.expires_at_precision = observation.expires_at_precision
    else:
        target.updated_at = observed_at
