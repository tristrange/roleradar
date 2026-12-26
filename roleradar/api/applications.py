"""M07B application workspace HTTP surface (task 06, ADR 0010).

This module implements the frozen `ApplicationRouterFactory` port
(roleradar/applications/ports.py) as a FastAPI router factory over the
injected `ApplicationServicePort` (task 05) and `IdentityPort` (task 04). It
constructs no engine, reads no global config and makes no provider calls;
task 13 registers the returned router on the app.

Wiring for task 13
------------------
Task 02 owns the mutation guard (`roleradar/api/application_guard.py`,
`guard_application_mutation`). Bind it with the higher-order binder, then
include the returned router (no prefix — routes are absolute)::

    from roleradar.api.application_guard import guard_application_mutation
    from roleradar.api.applications import bind_application_guard

    router_factory = bind_application_guard(guard_application_mutation)
    app.include_router(
        router_factory(
            service=application_service,   # task 05 ApplicationServicePort
            identity=identity_adapter,     # task 04 IdentityPort
            session_factory=session_factory,
            now=now,
            deployment=deployment,         # PrivateDeployment | None
        )
    )

The bound factory satisfies the frozen `ApplicationRouterFactory` protocol
and returns a concrete `APIRouter`. Routes (every response no-store,
including errors):

  GET  /career-profile                 -> CareerProfileOut
  PUT  /career-profile                 -> CareerProfileOut   (guarded mutation)
  GET  /applications/entry/{handle}    -> EntryContextOut     (identity read)
  GET  /applications                   -> ApplicationListOut
  POST /applications                   -> ApplicationDetail   (guarded mutation)
  GET  /applications/{id}              -> ApplicationDetail
  PUT  /applications/{id}              -> ApplicationDetail   (guarded mutation)
  POST /applications/{id}/status       -> ApplicationDetail   (guarded mutation)
  POST /applications/{id}/delete       -> DeleteResult        (guarded mutation)

Conventions:
- Every mutation runs the injected async guard `(request, deployment)`
  BEFORE any body parsing; the guard returns the raw body bytes or raises
  HTTPException. The router re-enforces the `MAX_REQUEST_BYTES` budget on
  the returned bytes (413 `body_too_large`) and validates with
  `model_validate_json` against the strict frozen input models (422
  `validation_error`, sanitized — input is never echoed).
- URL path IDs and query integers are parsed explicitly (plain ASCII digits,
  positive and bounded) so malformed values answer a sanitized 422 and never
  reach FastAPI's default validation handler, which echoes input.
- Errors use the frozen sanitized envelope `{"error", "message"}` at the top
  level (matching `ApplicationErrorBody` and the shared fixtures) with the
  status mapped from `ERROR_STATUS`. Guard rejections are normalized into
  the same envelope; non-conforming guard details are replaced with a generic
  static refusal. Documents, notes, tokens, provider content and SQL details
  are never echoed.
- Router-level structural checks (defense in depth before the service):
  blank/oversized fact IDs, cross-kind duplicate fact IDs, duplicate capture
  IDs, `draft.revision == outer revision`, and route-ID validity. Malformed
  requests never reach the service. Transaction-dependent checks (foreign
  IDs, ownership, writer lock, missing-document acknowledgments) belong to
  the service (task 05) and surface here only as mapped `ApplicationError`s.
- Reads open one session per request (a REPEATABLE READ snapshot when the
  session factory is engine-bound, mirroring roleradar/api/app.py). Mutations
  hand a plain session to the service, which owns the writer lock,
  transaction and commit; the router never commits.
- Omitted vs explicit-null fields are preserved (pydantic `fields_set`), and
  identical retries pass straight through to the service — idempotency is a
  service concern keyed on the revision token, not a router concern.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import TypeVar

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ValidationError
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from roleradar.applications.contracts import (
    MAX_LIST_LIMIT,
    MAX_REQUEST_BYTES,
    ApplicationDetail,
    ApplicationError,
    ApplicationListOut,
    ApplicationListQuery,
    CareerProfileOut,
    CareerProfilePut,
    CreateApplicationRequest,
    DeleteApplicationRequest,
    DeleteResult,
    DraftPut,
    EntryContextOut,
    StatusTransitionRequest,
    UpdateApplicationRequest,
)
from roleradar.applications.ports import (
    ApplicationRouterFactory,
    ApplicationServicePort,
    IdentityPort,
)
from roleradar.deployment import PrivateDeployment
from roleradar.models import ApplicationStatus

__all__ = ["ApplicationMutationGuard", "bind_application_guard"]

# The injected mutation guard (task 02 owns the real implementation):
# async (request, deployment) -> raw body bytes, or raises HTTPException.
ApplicationMutationGuard = Callable[[Request, PrivateDeployment | None], Awaitable[bytes]]

ModelT = TypeVar("ModelT", bound=BaseModel)

_NO_STORE_HEADERS = {"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache"}

# Signed bigint maximum: route IDs beyond this cannot exist in the catalog.
_MAX_ROUTE_ID = 9_223_372_036_854_775_807

# Digit strings longer than this are refused BEFORE int() conversion: CPython
# raises ValueError beyond its int-max-str-digits limit (default 4300), which
# would otherwise surface as an unhandled 500. 19 digits cover the signed
# bigint maximum, so no legitimate value is refused.
_MAX_INT_DIGITS = 19

# Safe upper bound for the list OFFSET: far beyond any realistic page depth
# of a single-owner application list, well inside the bigint range PostgreSQL
# accepts, and cheap to scan with the listing index. The frozen contract
# model leaves offset unbounded (ge=0 only); the router caps it here before
# the value reaches the database.
_MAX_LIST_OFFSET = 1_000_000

# Stable fact IDs are 1-64 characters. roleradar/applications/contracts.py
# owns the bound; it is repeated here because the shared contract file is
# frozen and the router re-checks list items the models do not bound.
_MAX_FACT_ID = 64

_LIST_QUERY_KEYS = frozenset({"status", "limit", "offset"})

_DEFAULT_LIST_LIMIT = 20


def _no_store(response: Response) -> None:
    """Mark a success response no-store (error responses set headers
    directly — a returned Response bypasses the injected one)."""
    response.headers["Cache-Control"] = _NO_STORE_HEADERS["Cache-Control"]
    response.headers["Pragma"] = _NO_STORE_HEADERS["Pragma"]


def _error_response(exc: ApplicationError) -> JSONResponse:
    """The frozen sanitized error envelope; never echoes input."""
    return JSONResponse(
        status_code=exc.status,
        content={"error": exc.code, "message": exc.message},
        headers=_NO_STORE_HEADERS,
    )


def _validation_error(message: str) -> JSONResponse:
    return _error_response(ApplicationError("validation_error", message))


def _guard_error_response(exc: HTTPException) -> JSONResponse:
    """Normalize a guard rejection into the sanitized M07B envelope.

    The guard's detail carries static codes/messages; anything
    non-conforming (or oversized) is replaced with a generic static refusal
    so a misbehaving guard can never echo input through this surface.
    """
    detail = exc.detail
    if isinstance(detail, dict):
        error = detail.get("error")
        message = detail.get("message")
        if (
            isinstance(error, str)
            and isinstance(message, str)
            and len(error) <= 64
            and len(message) <= 300
        ):
            content = {"error": error, "message": message}
            return JSONResponse(
                status_code=exc.status_code, content=content, headers=_NO_STORE_HEADERS
            )
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": "invalid_request", "message": "the request was refused"},
        headers=_NO_STORE_HEADERS,
    )


def _parse_route_id(raw: str) -> int | None:
    """Explicit strict route-ID parsing: plain ASCII digits, positive,
    bounded. Returns None for blank, signed, non-numeric, non-positive or
    oversized values. The digit count is bounded BEFORE int() so an
    arbitrarily long digit string answers a sanitized 422, never a 500."""
    if not raw or not raw.isascii() or not raw.isdigit() or len(raw) > _MAX_INT_DIGITS:
        return None
    value = int(raw)
    if value < 1 or value > _MAX_ROUTE_ID:
        return None
    return value


def _parse_query_int(
    raw: str | None, *, default: int, minimum: int, maximum: int | None
) -> int | JSONResponse:
    """Explicit strict query-integer parsing (no coercion, no signs). The
    digit count is bounded BEFORE int() for the same reason as route IDs."""
    if raw is None:
        return default
    if not raw or not raw.isascii() or not raw.isdigit() or len(raw) > _MAX_INT_DIGITS:
        return _validation_error("the query parameter must be a plain non-negative integer")
    value = int(raw)
    if value < minimum or (maximum is not None and value > maximum):
        return _validation_error("the query parameter is outside the accepted range")
    return value


def _parse_list_query(request: Request) -> ApplicationListQuery | JSONResponse:
    """Parse GET /applications query parameters explicitly and strictly."""
    params = request.query_params
    if any(key not in _LIST_QUERY_KEYS for key in params):
        return _validation_error("unknown query parameters are not accepted")
    for key in _LIST_QUERY_KEYS:
        if len(params.getlist(key)) > 1:
            return _validation_error("duplicate query parameters are not accepted")
    status: ApplicationStatus | None = None
    raw_status = params.get("status")
    if raw_status is not None:
        try:
            status = ApplicationStatus(raw_status)
        except ValueError:
            return _validation_error("the status filter is not a valid application status")
    limit = _parse_query_int(
        params.get("limit"), default=_DEFAULT_LIST_LIMIT, minimum=1, maximum=MAX_LIST_LIMIT
    )
    if isinstance(limit, JSONResponse):
        return limit
    offset = _parse_query_int(params.get("offset"), default=0, minimum=0, maximum=_MAX_LIST_OFFSET)
    if isinstance(offset, JSONResponse):
        return offset
    return ApplicationListQuery(status=status, limit=limit, offset=offset)


def _fact_id_problem(fact_id: str) -> bool:
    """True when a client-supplied fact ID is blank or oversized."""
    return not fact_id.strip() or len(fact_id) > _MAX_FACT_ID


def _validate_profile_put(body: CareerProfilePut) -> JSONResponse | None:
    """Router-level structural checks for PUT /career-profile: blank fact
    IDs and cross-kind duplicate fact IDs (within-collection duplicates and
    field bounds are already enforced by the frozen contract models)."""
    seen: set[str] = set()
    for facts in (body.education, body.experience, body.skills):
        for fact in facts:
            fact_id = fact.fact_id
            if fact_id is None:
                continue
            if _fact_id_problem(fact_id):
                return _validation_error("fact IDs must be 1-64 non-blank characters")
            if fact_id in seen:
                return _validation_error("fact IDs must be unique across all fact kinds")
            seen.add(fact_id)
    return None


def _validate_draft_put(draft: DraftPut) -> JSONResponse | None:
    """Router-level structural checks for a nested draft write: blank or
    oversized fact IDs in selections, captures and override keys, and
    duplicate capture IDs (selection duplicates are contract-enforced)."""
    for fact_id in draft.selected_order or []:
        if _fact_id_problem(fact_id):
            return _validation_error("fact IDs must be 1-64 non-blank characters")
    capture_ids = draft.capture_fact_ids
    if capture_ids is not None:
        if len(capture_ids) != len(set(capture_ids)):
            return _validation_error("capture fact IDs must not contain duplicates")
        for fact_id in capture_ids:
            if _fact_id_problem(fact_id):
                return _validation_error("fact IDs must be 1-64 non-blank characters")
    for key in draft.overrides or {}:
        if _fact_id_problem(key):
            return _validation_error("fact IDs must be 1-64 non-blank characters")
    return None


def _validate_update_body(body: UpdateApplicationRequest) -> JSONResponse | None:
    """Router-level structural checks for PUT /applications/{id}: the nested
    draft revision must equal the outer application revision (one token for
    the whole aggregate), plus the draft fact-ID checks."""
    draft = body.draft
    if draft is None:
        return None
    if draft.revision != body.revision:
        return _validation_error("the draft revision must match the application revision")
    return _validate_draft_put(draft)


def bind_application_guard(guard: ApplicationMutationGuard) -> ApplicationRouterFactory:
    """Higher-order binder: inject the task-02 mutation guard and return the
    router factory. The guard is an injectable callable so task 13 can bind
    the real `guard_application_mutation` without this module importing an
    unmerged module, and tests can inject a double. The public
    `ApplicationRouterFactory` protocol is unchanged."""

    def create_application_router(
        *,
        service: ApplicationServicePort,
        identity: IdentityPort,
        session_factory: sessionmaker[Session],
        now: Callable[[], datetime],
        deployment: PrivateDeployment | None,
    ) -> APIRouter:
        router = APIRouter()

        @contextmanager
        def snapshot() -> Iterator[Session]:
            """One coherent read snapshot per request (REPEATABLE READ when
            the factory is engine-bound), mirroring roleradar/api/app.py.
            The Session lifetime is explicit: it closes on success AND on
            exception (the context managers unwind in order), so no request
            leaks a session or a connection."""
            bind = session_factory.kw.get("bind")
            if isinstance(bind, Engine):
                with (
                    bind.connect().execution_options(isolation_level="REPEATABLE READ") as conn,
                    Session(bind=conn) as session,
                ):
                    yield session
            else:
                with session_factory() as session:
                    yield session

        async def run_guard(request: Request) -> bytes | JSONResponse:
            """Run the injected guard before any body parsing; re-enforce
            the request byte budget on the returned bytes."""
            try:
                raw = await guard(request, deployment)
            except HTTPException as exc:
                return _guard_error_response(exc)
            if len(raw) > MAX_REQUEST_BYTES:
                return _error_response(
                    ApplicationError("body_too_large", "the request body exceeds the size bound")
                )
            return raw

        def parse_body(raw: bytes, model_cls: type[ModelT]) -> ModelT | JSONResponse:
            """Strict bounded JSON validation; sanitized on any failure."""
            try:
                return model_cls.model_validate_json(raw)
            except ValidationError:
                return _validation_error("the request body failed schema validation")

        @router.get("/career-profile", response_model=CareerProfileOut)
        def get_career_profile(response: Response) -> CareerProfileOut | JSONResponse:
            _no_store(response)
            with snapshot() as session:
                try:
                    return service.get_profile(session)
                except ApplicationError as exc:
                    return _error_response(exc)

        @router.put("/career-profile", response_model=CareerProfileOut)
        async def put_career_profile(
            request: Request, response: Response
        ) -> CareerProfileOut | JSONResponse:
            _no_store(response)
            raw = await run_guard(request)
            if isinstance(raw, JSONResponse):
                return raw
            body = parse_body(raw, CareerProfilePut)
            if isinstance(body, JSONResponse):
                return body
            structural = _validate_profile_put(body)
            if structural is not None:
                return structural
            # The service owns the writer lock, transaction and commit.
            with session_factory() as session:
                try:
                    return service.put_profile(session, body)
                except ApplicationError as exc:
                    return _error_response(exc)

        # Registered before the generic /applications/{id} paths.
        @router.get("/applications/entry/{handle}", response_model=EntryContextOut)
        def get_entry_context(handle: str, response: Response) -> EntryContextOut | JSONResponse:
            _no_store(response)
            handle_id = _parse_route_id(handle)
            if handle_id is None:
                return _validation_error("the route ID must be a positive integer")
            with snapshot() as session:
                try:
                    return identity.entry_context(session, handle_id, now())
                except ApplicationError as exc:
                    return _error_response(exc)

        @router.get("/applications", response_model=ApplicationListOut)
        def list_applications(
            request: Request, response: Response
        ) -> ApplicationListOut | JSONResponse:
            _no_store(response)
            query = _parse_list_query(request)
            if isinstance(query, JSONResponse):
                return query
            with snapshot() as session:
                try:
                    return service.list_applications(session, query, now())
                except ApplicationError as exc:
                    return _error_response(exc)

        @router.post("/applications", response_model=ApplicationDetail)
        async def create_application(
            request: Request, response: Response
        ) -> ApplicationDetail | JSONResponse:
            _no_store(response)
            raw = await run_guard(request)
            if isinstance(raw, JSONResponse):
                return raw
            body = parse_body(raw, CreateApplicationRequest)
            if isinstance(body, JSONResponse):
                return body
            with session_factory() as session:
                try:
                    return service.create_or_resume(session, body, now())
                except ApplicationError as exc:
                    return _error_response(exc)

        @router.get("/applications/{application_id}", response_model=ApplicationDetail)
        def get_application(
            application_id: str, response: Response
        ) -> ApplicationDetail | JSONResponse:
            _no_store(response)
            app_id = _parse_route_id(application_id)
            if app_id is None:
                return _validation_error("the route ID must be a positive integer")
            with snapshot() as session:
                try:
                    return service.get_application(session, app_id, now())
                except ApplicationError as exc:
                    return _error_response(exc)

        @router.put("/applications/{application_id}", response_model=ApplicationDetail)
        async def update_application(
            application_id: str, request: Request, response: Response
        ) -> ApplicationDetail | JSONResponse:
            _no_store(response)
            raw = await run_guard(request)
            if isinstance(raw, JSONResponse):
                return raw
            app_id = _parse_route_id(application_id)
            if app_id is None:
                return _validation_error("the route ID must be a positive integer")
            body = parse_body(raw, UpdateApplicationRequest)
            if isinstance(body, JSONResponse):
                return body
            structural = _validate_update_body(body)
            if structural is not None:
                return structural
            with session_factory() as session:
                try:
                    return service.update_application(session, app_id, body, now())
                except ApplicationError as exc:
                    return _error_response(exc)

        @router.post("/applications/{application_id}/status", response_model=ApplicationDetail)
        async def transition_status(
            application_id: str, request: Request, response: Response
        ) -> ApplicationDetail | JSONResponse:
            _no_store(response)
            raw = await run_guard(request)
            if isinstance(raw, JSONResponse):
                return raw
            app_id = _parse_route_id(application_id)
            if app_id is None:
                return _validation_error("the route ID must be a positive integer")
            body = parse_body(raw, StatusTransitionRequest)
            if isinstance(body, JSONResponse):
                return body
            with session_factory() as session:
                try:
                    return service.transition_status(session, app_id, body, now())
                except ApplicationError as exc:
                    return _error_response(exc)

        @router.post("/applications/{application_id}/delete", response_model=DeleteResult)
        async def delete_application(
            application_id: str, request: Request, response: Response
        ) -> DeleteResult | JSONResponse:
            _no_store(response)
            raw = await run_guard(request)
            if isinstance(raw, JSONResponse):
                return raw
            app_id = _parse_route_id(application_id)
            if app_id is None:
                return _validation_error("the route ID must be a positive integer")
            body = parse_body(raw, DeleteApplicationRequest)
            if isinstance(body, JSONResponse):
                return body
            with session_factory() as session:
                try:
                    return service.delete_application(session, app_id, body)
                except ApplicationError as exc:
                    return _error_response(exc)

        return router

    return create_application_router
