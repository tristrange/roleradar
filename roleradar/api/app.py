"""FastAPI app factory. Read-only views over the catalog; loopback only.

The app makes no network calls on startup and never triggers ingestion;
ingestion is an explicit CLI command.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from fastapi import FastAPI, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from roleradar.api.schemas import (
    Health,
    IngestionRunList,
    IngestionRunOut,
    Job,
    JobList,
    OccurrenceOut,
    ProviderCredit,
)
from roleradar.config import SourceConfig
from roleradar.models import IngestionRun, SourceOccurrence, Vacancy

MAX_LIMIT = 100
DEFAULT_LIMIT = 20


def create_app(
    session_factory: sessionmaker[Session],
    sources: dict[str, SourceConfig],
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> FastAPI:
    app = FastAPI(
        title="RoleRadar",
        version="0.1.0",
        description=(
            "Read-only inspection API for the local vacancy catalog. "
            "Loopback only. Ingestion runs via the `roleradar ingest` CLI."
        ),
    )

    def credit(source_key: str) -> ProviderCredit:
        cfg = sources.get(source_key)
        return ProviderCredit(
            key=source_key,
            name=cfg.display_name if cfg else source_key,
            url=cfg.site_url if cfg else "",
        )

    def to_job(vacancy: Vacancy) -> Job:
        current = now()
        occurrences: list[OccurrenceOut] = []
        for occ in sorted(vacancy.occurrences, key=lambda o: o.id):
            occurrences.append(
                OccurrenceOut(
                    source=credit(occ.source_key),
                    external_id=occ.external_id,
                    title=occ.title,
                    employer_label=occ.employer_label,
                    location_text=occ.location_text,
                    work_mode=occ.work_mode,
                    employment_type=occ.employment_type,
                    geography_text=occ.geography_text,
                    upstream_source=occ.upstream_source,
                    upstream_external_id=occ.upstream_external_id,
                    listing_url=occ.listing_url,
                    apply_url=occ.apply_url,
                    published_at=occ.published_at,
                    published_at_precision=occ.published_at_precision,  # type: ignore[arg-type]
                    expires_at=occ.expires_at,
                    first_observed_at=occ.first_observed_at,
                    last_observed_at=occ.last_observed_at,
                    last_verified_at=occ.last_verified_at,
                )
            )
        expires_at = vacancy_expiry(vacancy)
        return Job(
            id=vacancy.id,
            title=vacancy.title,
            employer_label=vacancy.employer_label,
            location_text=vacancy.location_text,
            work_mode=vacancy.work_mode,
            employment_type=vacancy.employment_type,
            denmark_eligibility=vacancy.denmark_eligibility,
            geography_text=vacancy.geography_text,
            published_at=_earliest_published(vacancy),
            expires_at=expires_at,
            provider_expiry_elapsed=(expires_at is not None and expires_at < current),
            created_at=vacancy.created_at,
            occurrences=occurrences,
        )

    def vacancy_expiry(vacancy: Vacancy) -> datetime | None:
        values = [o.expires_at for o in vacancy.occurrences if o.expires_at is not None]
        return min(values) if values else None

    def _earliest_published(vacancy: Vacancy) -> datetime | None:
        values = [o.published_at for o in vacancy.occurrences if o.published_at is not None]
        return min(values) if values else None

    @app.get("/health", response_model=Health)
    def health() -> Health:
        return Health(status="ok")

    @app.get("/jobs", response_model=JobList)
    def list_jobs(
        source: str | None = Query(default=None, description="Filter by source key"),
        limit: int = Query(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
        offset: int = Query(default=0, ge=0),
    ) -> JobList:
        session = session_factory()
        try:
            stmt = select(Vacancy)
            count_stmt = select(func.count(func.distinct(Vacancy.id)))
            if source is not None:
                stmt = stmt.join(Vacancy.occurrences).where(SourceOccurrence.source_key == source)
                count_stmt = count_stmt.join(Vacancy.occurrences).where(
                    SourceOccurrence.source_key == source
                )
            total = session.execute(count_stmt).scalar_one()
            stmt = stmt.order_by(Vacancy.id.desc()).limit(limit).offset(offset)
            vacancies = session.execute(stmt).scalars().unique().all()
            return JobList(
                items=[to_job(v) for v in vacancies], limit=limit, offset=offset, total=total
            )
        finally:
            session.close()

    @app.get("/jobs/{job_id}", response_model=Job)
    def get_job(job_id: int) -> Job:
        session = session_factory()
        try:
            vacancy = session.get(Vacancy, job_id)
            if vacancy is None:
                raise HTTPException(status_code=404, detail=f"unknown job id: {job_id}")
            return to_job(vacancy)
        finally:
            session.close()

    @app.get("/ingestion-runs", response_model=IngestionRunList)
    def list_runs(
        source: str | None = Query(default=None, description="Filter by source key"),
        limit: int = Query(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
        offset: int = Query(default=0, ge=0),
    ) -> IngestionRunList:
        session = session_factory()
        try:
            stmt = select(IngestionRun)
            if source is not None:
                stmt = stmt.where(IngestionRun.source_key == source)
            total = session.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
            stmt = stmt.order_by(IngestionRun.id.desc()).limit(limit).offset(offset)
            runs = session.execute(stmt).scalars().all()
            return IngestionRunList(
                items=[IngestionRunOut.model_validate(r, from_attributes=True) for r in runs],
                limit=limit,
                offset=offset,
                total=total,
            )
        finally:
            session.close()

    return app
