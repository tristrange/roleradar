"""FastAPI app factory. Read-only views over the catalog; loopback only.

The app makes no network calls on startup and never triggers ingestion;
ingestion is an explicit CLI command. When `static_dir` points at a built
frontend, the SPA is served from the same loopback origin; API routes take
precedence and the frontend only talks to the JSON API.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.staticfiles import StaticFiles
from sqlalchemy import false, func, or_, select
from sqlalchemy.orm import Session, selectinload, sessionmaker
from sqlalchemy.sql.elements import ColumnElement

from roleradar.api.schemas import (
    CatalogSummary,
    Health,
    IngestionRunList,
    IngestionRunOut,
    Job,
    JobList,
    OccurrenceOut,
    ProviderCredit,
    SourceCount,
    SourceHealth,
    SourceHealthList,
    SourceRetention,
)
from roleradar.config import DEFAULT_AREA_MUNICIPALITIES, SourceConfig
from roleradar.domain import DenmarkEligibility, WorkMode
from roleradar.ingestion.service import source_eligibility
from roleradar.models import (
    IngestionRun,
    OccurrenceRemoval,
    RunOutcome,
    SourceOccurrence,
    Vacancy,
    VacancyAlias,
    VacancyState,
)

MAX_LIMIT = 100
DEFAULT_LIMIT = 20
MAX_Q_LENGTH = 100

ViewName = Literal["local", "remote", "all"]


def escape_like(value: str) -> str:
    """Escape LIKE wildcards so `q` is a literal substring, never a pattern."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def area_match(municipalities: Sequence[str]) -> ColumnElement[bool]:
    """Case-insensitive substring match of the raw location/geography evidence
    against any configured area entry. Unresolved locations simply do not
    match; they stay visible in the all view."""
    clauses = []
    for municipality in municipalities:
        pattern = f"%{escape_like(municipality)}%"
        clauses.append(func.coalesce(Vacancy.location_text, "").ilike(pattern, escape="\\"))
        clauses.append(func.coalesce(Vacancy.geography_text, "").ilike(pattern, escape="\\"))
    # sqlalchemy.false() renders the boolean literal `false`; func.false()
    # would render `false()`, which PostgreSQL rejects.
    return or_(*clauses) if clauses else false()


def create_app(
    session_factory: sessionmaker[Session],
    sources: dict[str, SourceConfig],
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    area_municipalities: Sequence[str] = DEFAULT_AREA_MUNICIPALITIES,
    static_dir: Path | None = None,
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

    # Sources whose approved expiry is a read-time visibility constraint.
    restricted_sources = frozenset(
        key for key, cfg in sources.items() if cfg.retention.remove_expired
    )

    def visible_occurrence(occ: SourceOccurrence, current: datetime) -> bool:
        """Read-time visibility constraint (ADR 0004): approved expiry must not
        show restricted content even when cleanup is delayed — an occurrence of
        a remove_expired source whose provider expiry has elapsed is hidden."""
        restricted = occ.source_key in restricted_sources
        expired = occ.expires_at is not None and occ.expires_at < current
        return not (restricted and expired)

    def visible_occurrence_sql(current: datetime) -> ColumnElement[bool]:
        """SQL form of the read-time constraint, used to keep vacancies whose
        every occurrence is hidden-expired out of the feed entirely."""
        restricted_expired = (
            SourceOccurrence.source_key.in_(sorted(restricted_sources))
            & SourceOccurrence.expires_at.is_not(None)
            & (SourceOccurrence.expires_at < current)
        )
        return ~restricted_expired

    def to_job(vacancy: Vacancy, *, resolved_from: int | None = None) -> Job:
        """Build the read projection from SURVIVING VISIBLE claims only.

        The read-time visibility constraint (ADR 0004) hides expired
        remove_expired occurrences; the canonical claims, field provenance and
        discovery date must then be re-resolved from the visible members, so a
        delayed cleanup can never disclose expired restricted content (e.g. a
        Himalayas URL-shaped external ID) through the cached projection. When
        no visible occurrence remains, the result is an explicit content-free
        response with no invented title.
        """
        from roleradar.catalog.service import resolve_projection

        current = now()
        visible = sorted(
            (o for o in vacancy.occurrences if visible_occurrence(o, current)),
            key=lambda o: o.id,
        )
        occurrences: list[OccurrenceOut] = []
        for occ in visible:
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
                    candidate_locations=occ.candidate_locations,
                    timezone_restrictions=occ.timezone_restrictions,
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
        projection = resolve_projection(visible)
        expires_at = _visible_expiry(visible)
        published_at, published_precision = _earliest_published(visible)
        content_free = vacancy.state == VacancyState.CONTENT_FREE or not visible
        return Job(
            id=vacancy.id,
            title=None if content_free else projection.title,
            employer_label=None if content_free else projection.employer_label,
            location_text=None if content_free else projection.location_text,
            work_mode=WorkMode.UNKNOWN if content_free else projection.work_mode,
            employment_type=None if content_free else projection.employment_type,
            denmark_eligibility=(
                DenmarkEligibility.UNKNOWN if content_free else projection.denmark_eligibility
            ),
            eligibility_evidence=None if content_free else projection.eligibility_evidence,
            field_provenance=None if content_free else projection.field_provenance,
            geography_text=None if content_free else projection.geography_text,
            published_at=published_at,
            published_at_precision=published_precision,  # type: ignore[arg-type]
            expires_at=expires_at,
            provider_expiry_elapsed=(expires_at is not None and expires_at < current),
            state=VacancyState.CONTENT_FREE.value if content_free else vacancy.state.value,
            first_discovered_at=None if content_free else projection.first_discovered_at,
            resolved_from=resolved_from,
            created_at=vacancy.created_at,
            occurrences=occurrences,
        )

    def _visible_expiry(visible: list[SourceOccurrence]) -> datetime | None:
        values = [o.expires_at for o in visible if o.expires_at is not None]
        return min(values) if values else None

    def _earliest_published(
        visible: list[SourceOccurrence],
    ) -> tuple[datetime | None, str | None]:
        """(earliest published_at, its precision) across visible occurrences.

        The precision travels with the value so a date-only source stamp is
        never presented as a precise midnight UTC instant.
        """
        stamped = [
            (o.published_at, o.published_at_precision)
            for o in visible
            if o.published_at is not None
        ]
        if not stamped:
            return None, None
        earliest = min(stamped, key=lambda pair: pair[0])
        return earliest[0], earliest[1]

    @app.get("/health", response_model=Health)
    def health() -> Health:
        return Health(status="ok")

    @app.get("/jobs", response_model=JobList)
    def list_jobs(
        source: str | None = Query(default=None, description="Filter by source key"),
        q: str | None = Query(
            default=None,
            min_length=1,
            max_length=MAX_Q_LENGTH,
            description=(
                "Case-insensitive literal substring over title, employer_label, "
                "location_text and geography_text (LIKE wildcards are escaped)"
            ),
        ),
        work_mode: WorkMode | None = Query(
            default=None, description="Filter by canonical work mode"
        ),
        eligibility: DenmarkEligibility | None = Query(
            default=None,
            description="Filter by classified Denmark eligibility (separate from work mode)",
        ),
        view: ViewName | None = Query(
            default=None,
            description=(
                "Browsing view: 'local' = onsite/hybrid with location evidence in the "
                "configured area; 'remote' = remote work mode AND not classified "
                "ineligible for Denmark (explicitly excluded remote roles stay "
                "inspectable in the all view); 'all' = no restriction. "
                "Combines with work_mode (both must hold)"
            ),
        ),
        limit: int = Query(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
        offset: int = Query(default=0, ge=0),
    ) -> JobList:
        session = session_factory()
        try:
            # Filter to UNIQUE ACTIVE vacancy ids first; only then apply
            # limit/offset, so a source filter over multi-occurrence vacancies
            # pages distinct vacancies, never duplicate rows of one vacancy.
            # Content-free handles carry no lawful content and stay out of the
            # feed; they resolve explicitly via GET /jobs/{id}. A vacancy whose
            # every occurrence is hidden by the read-time expiry constraint is
            # likewise out of the feed (delayed cleanup must not show expired
            # restricted content).
            id_stmt = (
                select(Vacancy.id)
                .distinct()
                .where(Vacancy.state == VacancyState.ACTIVE)
                .where(
                    Vacancy.id.in_(
                        select(SourceOccurrence.vacancy_id).where(visible_occurrence_sql(now()))
                    )
                )
            )
            if source is not None:
                id_stmt = id_stmt.join(Vacancy.occurrences).where(
                    SourceOccurrence.source_key == source
                )
            if q is not None:
                pattern = f"%{escape_like(q)}%"
                text_filter = or_(
                    Vacancy.title.ilike(pattern, escape="\\"),
                    func.coalesce(Vacancy.employer_label, "").ilike(pattern, escape="\\"),
                    func.coalesce(Vacancy.location_text, "").ilike(pattern, escape="\\"),
                    func.coalesce(Vacancy.geography_text, "").ilike(pattern, escape="\\"),
                )
                id_stmt = id_stmt.where(text_filter)
            if work_mode is not None:
                id_stmt = id_stmt.where(Vacancy.work_mode == work_mode)
            if eligibility is not None:
                id_stmt = id_stmt.where(Vacancy.denmark_eligibility == eligibility)
            if view == "local":
                # Workplace mode is not geographic eligibility: the local view
                # additionally requires area-matching location evidence.
                local_filter = (Vacancy.work_mode.in_([WorkMode.ONSITE, WorkMode.HYBRID])) & (
                    area_match(area_municipalities)
                )
                id_stmt = id_stmt.where(local_filter)
            elif view == "remote":
                # The normal remote feed excludes roles whose explicit source
                # restrictions establish they cannot be performed from Denmark;
                # uncertain ones stay. Excluded/uncertain roles remain in All.
                id_stmt = id_stmt.where(
                    (Vacancy.work_mode == WorkMode.REMOTE)
                    & (Vacancy.denmark_eligibility != DenmarkEligibility.INELIGIBLE)
                )
            total = session.execute(
                select(func.count()).select_from(id_stmt.subquery())
            ).scalar_one()
            page_ids = id_stmt.order_by(Vacancy.id.desc()).limit(limit).offset(offset).subquery()
            stmt = (
                select(Vacancy)
                .where(Vacancy.id.in_(select(page_ids.c.id)))
                .order_by(Vacancy.id.desc())
                # Eager-load occurrences once per page instead of one lazy
                # query per row (avoids N+1 occurrence loads).
                .options(selectinload(Vacancy.occurrences))
            )
            vacancies = session.execute(stmt).scalars().all()
            return JobList(
                items=[to_job(v) for v in vacancies], limit=limit, offset=offset, total=total
            )
        finally:
            session.close()

    @app.get("/catalog/summary", response_model=CatalogSummary)
    def catalog_summary() -> CatalogSummary:
        session = session_factory()
        try:
            total_vacancies = session.execute(select(func.count(Vacancy.id))).scalar_one()
            total_occurrences = session.execute(
                select(func.count(SourceOccurrence.id))
            ).scalar_one()
            mode_rows = session.execute(
                select(Vacancy.work_mode, func.count(Vacancy.id)).group_by(Vacancy.work_mode)
            ).all()
            by_work_mode = {mode.value: count for mode, count in mode_rows}
            elig_rows = session.execute(
                select(Vacancy.denmark_eligibility, func.count(Vacancy.id)).group_by(
                    Vacancy.denmark_eligibility
                )
            ).all()
            by_eligibility = {elig.value: count for elig, count in elig_rows}
            source_rows = session.execute(
                select(SourceOccurrence.source_key, func.count(SourceOccurrence.id))
                .group_by(SourceOccurrence.source_key)
                .order_by(SourceOccurrence.source_key)
            ).all()
            by_source = [
                SourceCount(
                    key=key,
                    name=sources[key].display_name if key in sources else key,
                    url=sources[key].site_url if key in sources else "",
                    occurrences=count,
                )
                for key, count in source_rows
            ]
            unresolved = session.execute(
                select(func.count(func.distinct(Vacancy.id))).where(
                    Vacancy.work_mode.in_([WorkMode.ONSITE, WorkMode.HYBRID]),
                    ~area_match(area_municipalities),
                )
            ).scalar_one()
            # Of the non-area onsite/hybrid rows, those that carry any location
            # or geography evidence are "outside area"; the rest are genuinely
            # unresolved (no evidence). The two labels are reported separately.
            outside = session.execute(
                select(func.count(func.distinct(Vacancy.id))).where(
                    Vacancy.work_mode.in_([WorkMode.ONSITE, WorkMode.HYBRID]),
                    ~area_match(area_municipalities),
                    or_(
                        Vacancy.location_text.is_not(None),
                        Vacancy.geography_text.is_not(None),
                    ),
                )
            ).scalar_one()
            return CatalogSummary(
                total_vacancies=total_vacancies,
                total_occurrences=total_occurrences,
                by_work_mode=by_work_mode,
                by_eligibility=by_eligibility,
                by_source=by_source,
                area_municipalities=list(area_municipalities),
                local_unresolved_area=unresolved,
                local_outside_area=outside,
            )
        finally:
            session.close()

    def _resolve_alias(session: Session, alias: VacancyAlias) -> Vacancy | None:
        """Resolve an absorbed handle (ADR 0004): an ambiguous (review-needed)
        alias never resolves, even if its recorded anchor survives — conflicting
        legacy claims must produce an explicit review-needed result, not an
        arbitrary redirect. Otherwise follow the anchor occurrence when it
        survives, then the recorded current handle; a content-free result stays
        explicit."""
        if alias.state == "review_needed":
            return None
        if alias.anchor_occurrence_id is not None:
            anchor = session.get(SourceOccurrence, alias.anchor_occurrence_id)
            if anchor is not None:
                return session.get(
                    Vacancy, anchor.vacancy_id, options=[selectinload(Vacancy.occurrences)]
                )
        if alias.current_vacancy_id is not None:
            return session.get(
                Vacancy, alias.current_vacancy_id, options=[selectinload(Vacancy.occurrences)]
            )
        return None

    @app.get("/jobs/{job_id}", response_model=Job)
    def get_job(job_id: int) -> Job:
        session = session_factory()
        try:
            vacancy = session.get(Vacancy, job_id, options=[selectinload(Vacancy.occurrences)])
            resolved_from: int | None = None
            if vacancy is None:
                # Old detail IDs stay resolvable as aliases where unambiguous.
                alias = session.get(VacancyAlias, job_id)
                if alias is None:
                    raise HTTPException(status_code=404, detail=f"unknown job id: {job_id}")
                vacancy = _resolve_alias(session, alias)
                if vacancy is None:
                    raise HTTPException(
                        status_code=404,
                        detail=(
                            f"job id {job_id} is an absorbed handle that is ambiguous or "
                            "content-free and cannot be resolved without review"
                        ),
                    )
                resolved_from = job_id
            return to_job(vacancy, resolved_from=resolved_from)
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

    def _source_health(session: Session, key: str, cfg: SourceConfig) -> SourceHealth:
        current = now()
        runs = (
            session.execute(
                select(IngestionRun)
                .where(IngestionRun.source_key == key)
                .order_by(IngestionRun.started_at.desc(), IngestionRun.id.desc())
            )
            .scalars()
            .all()
        )
        last_run = runs[0] if runs else None
        last_success = next((r for r in runs if r.outcome is RunOutcome.COMPLETED), None)
        totals: dict[str, int] = {}
        for run in runs:
            if run.outcome is not None:
                totals[run.outcome.value] = totals.get(run.outcome.value, 0) + 1
        occurrence_count = session.execute(
            select(func.count(SourceOccurrence.id)).where(SourceOccurrence.source_key == key)
        ).scalar_one()
        vacancy_count = session.execute(
            select(func.count(func.distinct(SourceOccurrence.vacancy_id))).where(
                SourceOccurrence.source_key == key
            )
        ).scalar_one()
        newest_observed = session.execute(
            select(func.max(SourceOccurrence.last_observed_at)).where(
                SourceOccurrence.source_key == key
            )
        ).scalar_one()
        removals = session.execute(
            select(func.count(OccurrenceRemoval.id), func.max(OccurrenceRemoval.removed_at)).where(
                OccurrenceRemoval.source_key == key
            )
        ).one()
        eligible_now, next_eligible_at = source_eligibility(session_factory, cfg, current)
        last_scope = None
        if last_run is not None and isinstance(last_run.scope, dict):
            scope_value = last_run.scope.get("scope", "default")
            last_scope = str(scope_value)
        return SourceHealth(
            key=key,
            kind=cfg.provider_kind,
            display_name=cfg.display_name,
            site_url=cfg.site_url,
            enabled=cfg.enabled,
            scopes=sorted(cfg.all_scopes()),
            min_run_interval_seconds=cfg.min_run_interval_seconds,
            min_request_interval_seconds=cfg.min_request_interval_seconds,
            max_requests_in_window=cfg.max_requests_in_window,
            request_window_seconds=cfg.request_window_seconds,
            last_run=(
                IngestionRunOut.model_validate(last_run, from_attributes=True)
                if last_run is not None
                else None
            ),
            last_success=(
                IngestionRunOut.model_validate(last_success, from_attributes=True)
                if last_success is not None
                else None
            ),
            last_scope=last_scope,
            run_totals=totals,
            occurrences=occurrence_count,
            vacancies=vacancy_count,
            newest_observed_at=newest_observed,
            freshness_seconds=(
                (current - newest_observed).total_seconds() if newest_observed else None
            ),
            next_eligible_at=next_eligible_at,
            eligible_now=eligible_now,
            retention=SourceRetention(
                remove_expired=cfg.retention.remove_expired,
                removals=removals[0],
                last_removal_at=removals[1],
            ),
        )

    @app.get("/sources", response_model=SourceHealthList)
    def list_sources() -> SourceHealthList:
        session = session_factory()
        try:
            items = [_source_health(session, key, cfg) for key, cfg in sorted(sources.items())]
            return SourceHealthList(items=items, now=now())
        finally:
            session.close()

    @app.get("/sources/{source_key}", response_model=SourceHealth)
    def get_source(source_key: str) -> SourceHealth:
        cfg = sources.get(source_key)
        if cfg is None:
            raise HTTPException(status_code=404, detail=f"unknown source: {source_key}")
        session = session_factory()
        try:
            return _source_health(session, source_key, cfg)
        finally:
            session.close()

    # Serve a built frontend SPA from the same loopback origin when present.
    # Mounted last so every API route above keeps precedence.
    if static_dir is not None and static_dir.is_dir():
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="ui")

    return app
