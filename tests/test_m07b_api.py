"""M07B API wire tests (task 06, ADR 0010).

These tests exercise the router factory in roleradar/api/applications.py
against a test FastAPI instance with a synthetic in-memory service, a
synthetic identity port and an injected guard double. No database is
touch — the session factory is unbound and the doubles never query — so the
suite runs without PostgreSQL and makes zero provider calls. All data is
synthetic; the shared fixtures in tests/fixtures/m07b/ are examples only.

Covered here: every route's happy path, wire parity with the shared
fixtures, the sanitized error envelope and status mapping for every frozen
error code, no-store on success and error paths, guard wiring (called on
every mutation before parsing, never on reads, deployment passed through,
rejections normalized), omitted-vs-null preservation, identical-retry
passthrough, private field omission in list/detail projections, and
conformance of the bound factory to the frozen ApplicationRouterFactory
protocol.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from roleradar.api.applications import bind_application_guard
from roleradar.applications.contracts import (
    ApplicationDetail,
    ApplicationError,
    ApplicationListOut,
    ApplicationListQuery,
    CareerProfileOut,
    CareerProfilePut,
    CreateApplicationRequest,
    DeleteApplicationRequest,
    DeleteResult,
    EntryContextOut,
    StatusTransitionRequest,
    UpdateApplicationRequest,
)
from roleradar.applications.ports import ApplicationRouterFactory
from roleradar.deployment import PrivateDeployment
from roleradar.models import Application, ApplicationStatus

FIXTURES = Path(__file__).parent / "fixtures" / "m07b"

NOW = datetime(2026, 12, 23, 12, 0, 0, tzinfo=UTC)
LOOPBACK_ORIGIN = "http://127.0.0.1:8000"

# Synthetic placeholder private deployment (never a real hostname/login).
PRIVATE_DEPLOYMENT = PrivateDeployment(
    origin="https://example-machine.example-tailnet.ts.net",
    authority="example-machine.example-tailnet.ts.net",
    owner_login="owner@example.test",
)


def load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text())


def json_bytes(payload: object) -> bytes:
    return json.dumps(payload).encode("utf-8")


def post_json(client: TestClient, path: str, payload: object, **kwargs: Any) -> Any:
    return client.post(
        path, content=json_bytes(payload), headers={"content-type": "application/json"}, **kwargs
    )


def put_json(client: TestClient, path: str, payload: object, **kwargs: Any) -> Any:
    return client.put(
        path, content=json_bytes(payload), headers={"content-type": "application/json"}, **kwargs
    )


class ServiceDouble:
    """Synthetic ApplicationServicePort: records every call, returns
    fixture-built models, or raises a configured ApplicationError per method.
    Never touches a database."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.errors: dict[str, ApplicationError] = {}
        self.profile_out = CareerProfileOut.model_validate(load_fixture("profile_normal.json"))
        self.list_out = ApplicationListOut.model_validate(load_fixture("application_list.json"))
        self.detail_out = ApplicationDetail.model_validate(load_fixture("application_normal.json"))
        self.unlinked_out = ApplicationDetail.model_validate(
            load_fixture("application_unlinked.json")
        )
        self.delete_out = DeleteResult(deleted=True, id=101)

    def _record(self, name: str, *args: Any) -> None:
        self.calls.append((name, args))
        if name in self.errors:
            raise self.errors[name]

    def calls_named(self, name: str) -> list[tuple[Any, ...]]:
        return [args for called, args in self.calls if called == name]

    # -- ApplicationServicePort (synthetic double) --------------------------

    def get_profile(self, session: Session) -> CareerProfileOut:
        self._record("get_profile", session)
        return self.profile_out

    def put_profile(self, session: Session, body: CareerProfilePut) -> CareerProfileOut:
        self._record("put_profile", session, body)
        return self.profile_out

    def list_applications(
        self, session: Session, query: ApplicationListQuery, now: datetime
    ) -> ApplicationListOut:
        self._record("list_applications", session, query, now)
        return self.list_out

    def create_or_resume(
        self, session: Session, body: CreateApplicationRequest, now: datetime
    ) -> ApplicationDetail:
        self._record("create_or_resume", session, body, now)
        return self.detail_out

    def get_application(
        self, session: Session, application_id: int, now: datetime
    ) -> ApplicationDetail:
        self._record("get_application", session, application_id, now)
        return self.detail_out

    def update_application(
        self,
        session: Session,
        application_id: int,
        body: UpdateApplicationRequest,
        now: datetime,
    ) -> ApplicationDetail:
        self._record("update_application", session, application_id, body, now)
        return self.detail_out

    def transition_status(
        self,
        session: Session,
        application_id: int,
        body: StatusTransitionRequest,
        now: datetime,
    ) -> ApplicationDetail:
        self._record("transition_status", session, application_id, body, now)
        return self.detail_out

    def delete_application(
        self, session: Session, application_id: int, body: DeleteApplicationRequest
    ) -> DeleteResult:
        self._record("delete_application", session, application_id, body)
        return self.delete_out


class IdentityDouble:
    """Synthetic IdentityPort. Only entry_context is reachable from the
    router; every other method fails the test if the router calls it (those
    belong to the service, task 05)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.errors: dict[str, ApplicationError] = {}
        self.entry_out = EntryContextOut.model_validate(load_fixture("entry_context.json"))
        self.entry_conflict_out = EntryContextOut.model_validate(
            load_fixture("entry_context_conflict.json")
        )

    def entry_context(self, session: Session, handle_id: int, now: datetime) -> EntryContextOut:
        self.calls.append(("entry_context", (session, handle_id, now)))
        if "entry_context" in self.errors:
            raise self.errors["entry_context"]
        return self.entry_out

    def issue_creation_basis(self, session: Session, handle_id: int, now: datetime) -> str | None:
        raise AssertionError("the router must not call issue_creation_basis")

    def resolve_creation(self, session: Session, handle_id: int, basis: str, now: datetime) -> Any:
        raise AssertionError("the router must not call resolve_creation")

    def revalidate_target(self, session: Session, application: Application, now: datetime) -> Any:
        raise AssertionError("the router must not call revalidate_target")

    def find_resumable(self, session: Session, target: Any, now: datetime) -> Any:
        raise AssertionError("the router must not call find_resumable")

    def current_role_context(
        self, session: Session, application: Application, now: datetime
    ) -> Any:
        raise AssertionError("the router must not call current_role_context")


class GuardDouble:
    """Injected mutation-guard double: records (path, deployment) per call,
    returns the raw body, or raises a configured HTTPException."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, PrivateDeployment | None]] = []
        self.error: HTTPException | None = None

    async def __call__(self, request: Request, deployment: PrivateDeployment | None) -> bytes:
        self.calls.append((request.url.path, deployment))
        if self.error is not None:
            raise self.error
        return await request.body()


def make_client(
    service: ServiceDouble,
    identity: IdentityDouble,
    guard: GuardDouble,
    *,
    deployment: PrivateDeployment | None = None,
) -> TestClient:
    """Build a test FastAPI instance with the bound router factory. The
    session factory is deliberately unbound: the router under test must never
    query, and the doubles never do."""
    factory: ApplicationRouterFactory = bind_application_guard(guard)
    router = factory(
        service=service,  # type: ignore[arg-type]
        identity=identity,  # type: ignore[arg-type]
        session_factory=sessionmaker(),
        now=lambda: NOW,
        deployment=deployment,
    )
    app = FastAPI()
    app.include_router(router)
    return TestClient(app, base_url=LOOPBACK_ORIGIN)


def make_stack(
    *, deployment: PrivateDeployment | None = None
) -> tuple[TestClient, ServiceDouble, IdentityDouble, GuardDouble]:
    service = ServiceDouble()
    identity = IdentityDouble()
    guard = GuardDouble()
    return make_client(service, identity, guard, deployment=deployment), service, identity, guard


def assert_no_store(response: Any) -> None:
    assert "no-store" in response.headers["cache-control"]
    assert response.headers["pragma"] == "no-cache"


def assert_sanitized_error(response: Any, status: int, code: str) -> None:
    assert response.status_code == status
    assert_no_store(response)
    body = response.json()
    assert set(body.keys()) == {"error", "message"}
    assert body["error"] == code
    assert isinstance(body["message"], str) and body["message"]


# --- Happy paths and wire parity with the shared fixtures --------------------


def test_get_career_profile_parity() -> None:
    client, service, _identity, guard = make_stack()
    resp = client.get("/career-profile")
    assert resp.status_code == 200
    assert_no_store(resp)
    assert resp.json() == load_fixture("profile_normal.json")
    assert len(service.calls_named("get_profile")) == 1
    assert guard.calls == []  # reads never run the mutation guard


def test_put_career_profile_happy_path() -> None:
    client, service, _identity, guard = make_stack()
    payload = {
        "revision": 3,
        "display_name": "Ada Example",
        "contact_email": None,
        "contact_phone": None,
        "summary": "Synthetic summary.",
        "education": [],
        "experience": [],
        "skills": [{"fact_id": None, "name": "Python"}],
        "confirmed_clear": False,
    }
    resp = put_json(client, "/career-profile", payload)
    assert resp.status_code == 200
    assert_no_store(resp)
    assert resp.json() == load_fixture("profile_normal.json")
    assert guard.calls == [("/career-profile", None)]
    (_session, body) = service.calls_named("put_profile")[0]
    assert isinstance(body, CareerProfilePut)
    assert body.revision == 3
    assert body.skills[0].fact_id is None


def test_get_entry_context_parity_and_identity_passthrough() -> None:
    client, _service, identity, guard = make_stack()
    resp = client.get("/applications/entry/5001")
    assert resp.status_code == 200
    assert_no_store(resp)
    assert resp.json() == load_fixture("entry_context.json")
    (_session, handle_id, now) = identity.calls[0][1]
    assert handle_id == 5001
    assert now == NOW
    assert guard.calls == []


def test_get_entry_context_conflict_shape() -> None:
    client, _service, identity, _guard = make_stack()
    identity.entry_out = identity.entry_conflict_out
    resp = client.get("/applications/entry/5006")
    assert resp.status_code == 200
    assert resp.json() == load_fixture("entry_context_conflict.json")
    assert resp.json()["conflict"] is True
    assert resp.json()["basis"] is None


def test_list_applications_parity_and_query_passthrough() -> None:
    client, service, _identity, guard = make_stack()
    resp = client.get("/applications", params={"status": "preparing", "limit": 5, "offset": 10})
    assert resp.status_code == 200
    assert_no_store(resp)
    assert resp.json() == load_fixture("application_list.json")
    (_session, query, now) = service.calls_named("list_applications")[0]
    assert isinstance(query, ApplicationListQuery)
    assert query.status == ApplicationStatus.PREPARING
    assert query.limit == 5
    assert query.offset == 10
    assert now == NOW
    assert guard.calls == []


def test_list_applications_defaults() -> None:
    client, service, _identity, _guard = make_stack()
    resp = client.get("/applications")
    assert resp.status_code == 200
    (_session, query, _now) = service.calls_named("list_applications")[0]
    assert query.status is None
    assert query.limit == 20
    assert query.offset == 0


def test_create_application_parity() -> None:
    client, service, _identity, guard = make_stack()
    resp = post_json(client, "/applications", {"target_handle": 5001, "basis": "v1.example"})
    assert resp.status_code == 200
    assert_no_store(resp)
    assert resp.json() == load_fixture("application_normal.json")
    assert guard.calls == [("/applications", None)]
    (_session, body, now) = service.calls_named("create_or_resume")[0]
    assert isinstance(body, CreateApplicationRequest)
    assert body.target_handle == 5001
    assert body.basis == "v1.example"
    assert now == NOW


def test_get_application_parity() -> None:
    client, service, _identity, guard = make_stack()
    resp = client.get("/applications/101")
    assert resp.status_code == 200
    assert_no_store(resp)
    assert resp.json() == load_fixture("application_normal.json")
    (_session, app_id, now) = service.calls_named("get_application")[0]
    assert app_id == 101
    assert now == NOW
    assert guard.calls == []


def test_get_application_unlinked_omits_private_links() -> None:
    """An unlinked record serves no catalog content, links or basis."""
    client, service, _identity, _guard = make_stack()
    service.detail_out = service.unlinked_out
    resp = client.get("/applications/102")
    assert resp.status_code == 200
    assert resp.json() == load_fixture("application_unlinked.json")
    body = resp.json()
    assert body["identity"]["state"] == "unlinked"
    assert body["identity"]["basis"] is None
    assert body["role_context"] is None
    # No provider URL or listing content anywhere in the response.
    assert "http" not in json.dumps(body["identity"])
    assert "http" not in json.dumps(body["role_context"])


def test_update_application_parity() -> None:
    client, service, _identity, guard = make_stack()
    payload = {"revision": 2, "notes": "Synthetic note.", "reminder_date": "2027-01-15"}
    resp = put_json(client, "/applications/101", payload)
    assert resp.status_code == 200
    assert_no_store(resp)
    assert resp.json() == load_fixture("application_normal.json")
    assert guard.calls == [("/applications/101", None)]
    (_session, app_id, body, _now) = service.calls_named("update_application")[0]
    assert app_id == 101
    assert isinstance(body, UpdateApplicationRequest)
    assert body.notes == "Synthetic note."


def test_transition_status_parity() -> None:
    client, service, _identity, guard = make_stack()
    payload = {
        "revision": 2,
        "to_status": "applied",
        "basis": "v1.freshbasis",
        "confirm_submit": True,
        "acknowledge_missing_cv": False,
        "acknowledge_missing_letter": False,
    }
    resp = post_json(client, "/applications/101/status", payload)
    assert resp.status_code == 200
    assert_no_store(resp)
    assert resp.json() == load_fixture("application_normal.json")
    assert guard.calls == [("/applications/101/status", None)]
    (_session, app_id, body, _now) = service.calls_named("transition_status")[0]
    assert app_id == 101
    assert isinstance(body, StatusTransitionRequest)
    assert body.to_status == ApplicationStatus.APPLIED
    assert body.confirm_submit is True


def test_delete_application_parity() -> None:
    client, service, _identity, guard = make_stack()
    resp = post_json(client, "/applications/101/delete", {"revision": 2, "confirm": True})
    assert resp.status_code == 200
    assert_no_store(resp)
    assert resp.json() == {"deleted": True, "id": 101}
    assert guard.calls == [("/applications/101/delete", None)]
    (_session, app_id, body) = service.calls_named("delete_application")[0]
    assert app_id == 101
    assert isinstance(body, DeleteApplicationRequest)
    assert body.confirm is True


# --- Error envelope and status mapping ----------------------------------------


def test_error_mapping_for_every_frozen_code() -> None:
    """Each frozen ApplicationError code maps to its ERROR_STATUS with the
    sanitized top-level envelope, on reads and writes alike."""
    cases = [
        ("not_found", 404),
        ("stale_revision", 409),
        ("stale_target", 409),
        ("stale_basis", 409),
        ("invalid_transition", 409),
        ("conflict", 409),
        ("ambiguous_target", 409),
        ("writer_busy", 503),
        ("unavailable", 503),
        ("validation_error", 422),
    ]
    for code, status in cases:
        client, service, _identity, _guard = make_stack()
        service.errors["get_application"] = ApplicationError(code, f"static {code} message")  # type: ignore[arg-type]
        resp = client.get("/applications/101")
        assert_sanitized_error(resp, status, code)
        assert resp.json()["message"] == f"static {code} message"


def test_error_fixture_parity_stale_revision() -> None:
    client, service, _identity, _guard = make_stack()
    fixture = load_fixture("error_stale_revision.json")
    service.errors["update_application"] = ApplicationError(
        "stale_revision",
        fixture["message"],  # type: ignore[arg-type]
    )
    resp = put_json(client, "/applications/101", {"revision": 1})
    assert resp.status_code == 409
    assert resp.json() == fixture


def test_error_fixture_parity_writer_busy() -> None:
    client, service, _identity, _guard = make_stack()
    fixture = load_fixture("error_writer_busy.json")
    service.errors["create_or_resume"] = ApplicationError(
        "writer_busy",
        fixture["message"],  # type: ignore[arg-type]
    )
    resp = post_json(client, "/applications", {"target_handle": 5001, "basis": "v1.x"})
    assert resp.status_code == 503
    assert resp.json() == fixture


def test_identity_error_maps_on_entry_context() -> None:
    client, _service, identity, _guard = make_stack()
    identity.errors["entry_context"] = ApplicationError(
        "not_found",
        "the requested handle is unknown",  # type: ignore[arg-type]
    )
    resp = client.get("/applications/entry/9999")
    assert_sanitized_error(resp, 404, "not_found")


def test_service_error_on_mutation_reaches_no_other_calls() -> None:
    client, service, _identity, _guard = make_stack()
    service.errors["put_profile"] = ApplicationError(
        "stale_revision",
        "the record changed since it was read; refresh and retry",  # type: ignore[arg-type]
    )
    resp = put_json(client, "/career-profile", {"revision": 1})
    assert resp.status_code == 409
    # Exactly one service call: the failed write itself.
    assert [name for name, _args in service.calls] == ["put_profile"]


def test_error_responses_never_echo_input() -> None:
    """Secret values sent in a failing request never appear in the error."""
    client, service, _identity, _guard = make_stack()
    service.errors["update_application"] = ApplicationError(
        "stale_revision",
        "the record changed since it was read; refresh and retry",  # type: ignore[arg-type]
    )
    secret = "TOPSECRET-NOTES-7f3a"
    resp = put_json(client, "/applications/101", {"revision": 1, "notes": secret})
    assert resp.status_code == 409
    assert secret not in resp.text


# --- Guard wiring --------------------------------------------------------------


def test_guard_runs_on_every_mutation_before_parsing() -> None:
    """The guard runs first: a raising guard wins over a malformed body, and
    the service is never reached."""
    client, service, _identity, guard = make_stack()
    guard.error = HTTPException(
        status_code=403,
        detail={
            "error": "cross_origin",
            "message": "application mutations require the exact same loopback origin",
        },
    )
    # Malformed JSON that would otherwise answer 422 — the guard must win.
    resp = client.post(
        "/applications",
        content=b"{not json",
        headers={"content-type": "application/json", "origin": "https://evil.example"},
    )
    assert_sanitized_error(resp, 403, "cross_origin")
    assert service.calls == []
    assert guard.calls == [("/applications", None)]


def test_guard_rejection_normalized_for_all_mutations() -> None:
    client, service, _identity, guard = make_stack()
    guard.error = HTTPException(
        status_code=403,
        detail={"error": "non_loopback_host", "message": "loopback host required"},
    )
    for method, path, payload in [
        ("put", "/career-profile", {"revision": 1}),
        ("post", "/applications", {"target_handle": 1, "basis": "x"}),
        ("put", "/applications/1", {"revision": 1}),
        ("post", "/applications/1/status", {"revision": 1, "to_status": "applied"}),
        ("post", "/applications/1/delete", {"revision": 1, "confirm": True}),
    ]:
        resp = getattr(client, method)(
            path, content=json_bytes(payload), headers={"content-type": "application/json"}
        )
        assert_sanitized_error(resp, 403, "non_loopback_host")
    assert service.calls == []
    assert len(guard.calls) == 5


def test_guard_nonconforming_detail_replaced_with_static_refusal() -> None:
    """A guard detail that is not the static {error, message} shape — e.g.
    one echoing input — is replaced; nothing is echoed."""
    client, service, _identity, guard = make_stack()
    guard.error = HTTPException(status_code=403, detail="echo of secret input ZZLEAK-ME")
    resp = post_json(client, "/applications", {"target_handle": 1, "basis": "x"})
    assert resp.status_code == 403
    assert resp.json() == {"error": "invalid_request", "message": "the request was refused"}
    assert "ZZLEAK-ME" not in resp.text
    assert service.calls == []


def test_guard_oversized_detail_replaced() -> None:
    client, service, _identity, guard = make_stack()
    guard.error = HTTPException(
        status_code=403, detail={"error": "cross_origin", "message": "x" * 500}
    )
    resp = post_json(client, "/applications", {"target_handle": 1, "basis": "x"})
    assert resp.status_code == 403
    assert resp.json() == {"error": "invalid_request", "message": "the request was refused"}
    assert service.calls == []


def test_deployment_passed_through_to_guard() -> None:
    client, _service, _identity, guard = make_stack(deployment=PRIVATE_DEPLOYMENT)
    resp = post_json(client, "/applications", {"target_handle": 5001, "basis": "v1.x"})
    assert resp.status_code == 200
    assert guard.calls == [("/applications", PRIVATE_DEPLOYMENT)]
    # Reads still do not run the guard in private mode.
    assert client.get("/career-profile").status_code == 200
    assert len(guard.calls) == 1


# --- Omitted vs null, retry semantics -------------------------------------------


def test_omitted_vs_null_fields_are_distinct() -> None:
    """The router preserves pydantic fields_set: an omitted field keeps its
    value, an explicit null clears it — the service distinguishes them."""
    client, service, _identity, _guard = make_stack()
    resp = put_json(client, "/applications/101", {"revision": 2})
    assert resp.status_code == 200
    body = service.calls_named("update_application")[0][2]
    assert body.model_fields_set == {"revision"}

    resp = put_json(client, "/applications/101", {"revision": 2, "notes": None})
    assert resp.status_code == 200
    body = service.calls_named("update_application")[1][2]
    assert body.model_fields_set == {"revision", "notes"}
    assert body.notes is None

    # Explicit null draft vs omitted draft.
    resp = put_json(client, "/applications/101", {"revision": 2, "draft": None})
    assert resp.status_code == 200
    body = service.calls_named("update_application")[2][2]
    assert "draft" in body.model_fields_set
    assert body.draft is None


def test_identical_retry_passes_through_to_service() -> None:
    """The router is stateless: an identical retried mutation reaches the
    service again (idempotency is the service's revision-keyed concern)."""
    client, service, _identity, _guard = make_stack()
    payload = {"target_handle": 5001, "basis": "v1.example"}
    first = post_json(client, "/applications", payload)
    second = post_json(client, "/applications", payload)
    assert first.status_code == 200 and second.status_code == 200
    assert first.json() == second.json()
    assert len(service.calls_named("create_or_resume")) == 2


# --- Private field omission in projections ---------------------------------------


def test_list_items_carry_no_document_or_notes_text() -> None:
    client, _service, _identity, _guard = make_stack()
    resp = client.get("/applications")
    assert resp.status_code == 200
    expected_keys = {
        "id",
        "revision",
        "status",
        "status_updated_at",
        "identity_state",
        "current_title",
        "current_employer",
        "has_draft",
        "progress",
        "notes_present",
        "reminder_date",
        "updated_at",
    }
    for item in resp.json()["items"]:
        assert set(item.keys()) == expected_keys
    serialized = resp.text
    # No CV/letter text, notes text, snapshot or history in a list response.
    assert "cv_text" not in serialized
    assert "letter_text" not in serialized
    assert "snapshot" not in serialized
    assert "Referred by a former colleague" not in serialized


# --- Factory conformance -----------------------------------------------------------


def test_bound_factory_conforms_to_protocol_and_route_order() -> None:
    service = ServiceDouble()
    identity = IdentityDouble()
    guard = GuardDouble()
    factory: ApplicationRouterFactory = bind_application_guard(guard)
    router = factory(
        service=service,  # type: ignore[arg-type]
        identity=identity,  # type: ignore[arg-type]
        session_factory=sessionmaker(),
        now=lambda: NOW,
        deployment=None,
    )
    from fastapi import APIRouter

    assert isinstance(router, APIRouter)
    paths = [route.path for route in router.routes]
    assert paths == [
        "/career-profile",
        "/career-profile",
        "/applications/entry/{handle}",
        "/applications",
        "/applications",
        "/applications/{application_id}",
        "/applications/{application_id}",
        "/applications/{application_id}/status",
        "/applications/{application_id}/delete",
    ]
    # The entry-context read is registered before the generic id paths.
    assert paths.index("/applications/entry/{handle}") < paths.index(
        "/applications/{application_id}"
    )
